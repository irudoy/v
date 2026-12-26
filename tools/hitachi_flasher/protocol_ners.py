"""Low-ROM NERS flash erase, transfer, verify, and programming mixin for ``HitachiCanFlasher``."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .crypto import (
    CAL_END,
    CAL_START,
    TRANSFER_BLOCK_SIZE,
    append_crc16_f0b8,
    feistel_encrypt,
)
from .isotp import (
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)
from .protocol_types import (
    NRC_CONDITIONS_NOT_CORRECT,
    NRC_INCORRECT_LENGTH,
    NRC_SECURITY_ACCESS_DENIED,
    NRC_SERVICE_NOT_SUPPORTED,
    NRC_SUBFUNCTION_NOT_SUPPORTED,
    SESSION_DEFAULT,
    SESSION_NERS_PROG,
    SID_DOWNLOAD,
    SID_ROUTINE,
    CancelCheck,
    ChecksumValidator,
    EcuIdentity,
    FlashCancelledError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    FlashWriteInterruptedError,
    FlashWriteReport,
    ProgressCallback,
    WriteMode,
    is_synthetic_donor_prefix,
    log,
    validate_write_image,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .isotp import PduTransport
    from .protocol_types import (
        HitachiFlasherConfig,
        VoltageCallback,
        VoltageReader,
    )


@dataclass(frozen=True)
class _NersTransferPlan:
    start_addr: int
    end_addr: int
    subfunc: int
    key32: int
    on_progress: ProgressCallback | None = None


@dataclass(frozen=True)
class _NersProgramOptions:
    reference_image: bytes | bytearray | None = None
    extra_checksum_validator: ChecksumValidator | None = None
    on_progress: ProgressCallback | None = None
    cancel_check: CancelCheck | None = None
    allow_engine_running: bool = False
    engine_checked: bool = False
    ident: EcuIdentity | None = None
    cal_only_live_verified: bool = False
    rom_checksum_layout: object = None


@dataclass(frozen=True)
class _NersPreflightResult:
    sha256_hex: str
    key32: int
    a_val: int
    c_val: int
    v_start: float | None


def _format_vbat_suffix(v_start: float | None, v_min: float | None, v_end: float | None) -> str:
    if v_start is not None and v_end is not None:
        v_str = f"{v_start:.2f}V" if v_end == v_start else f"{v_start:.2f}V->{v_end:.2f}V"
        if v_min is not None and v_min < min(v_start, v_end):
            v_str += f" min={v_min:.2f}V"
        return f", vbat={v_str}"
    base_v = v_start if v_start is not None else v_end
    if base_v is None:
        return ""
    v_str = f"{base_v:.2f}V"
    if v_min is not None and v_min < base_v:
        v_str += f" min={v_min:.2f}V"
    return f", vbat={v_str}"


class _HitachiNersMixin:
    """Low-ROM NERS erase, block transfer, dual-SUM16 verify, finalize, and orchestration."""

    if TYPE_CHECKING:
        transport: PduTransport
        config: HitachiFlasherConfig
        _clock: Callable[[], float]
        _sleep: Callable[[float], None]
        _voltage_reader: VoltageReader | None
        _on_voltage: VoltageCallback | None

        def _req(
            self, pdu: bytes, *, context: str = "", timeout_s: float | None = None
        ) -> bytes: ...

        def _enter_session(self, session: int, *, quiet: bool = False) -> None: ...

        def _verify_live_cal_only_match(
            self, raw: bytes, *, rom_checksum_layout: object = None
        ) -> None: ...

        def _unlock_security(
            self, *, seed_sub: int, key_sub: int, a_val: int, c_val: int
        ) -> None: ...

        def _record_voltage(self, voltage: float | None, stage: str) -> float | None: ...

        def _read_external_voltage(self) -> float | None: ...

        def _check_battery_voltage_for_write(self, voltage: float | None) -> None: ...

        def _check_engine_off(
            self,
            *,
            allow_engine_running: bool = False,
            ident: EcuIdentity | None = None,
            check_passive: bool = True,
            query_sid22: bool = True,
        ) -> None: ...

        def _identify_once(self, *, abort_if_engine_running: bool = False) -> EcuIdentity: ...

        def identify(self, *, abort_if_engine_running: bool = False) -> EcuIdentity: ...

    def _start_erase_routine(self, *, cal_only: bool) -> bool:
        erase_sub = 0x81 if cal_only else 0x82
        log.info(
            "Starting flash erase: 31 81 %02X (%s)", erase_sub, "Cal-Only" if cal_only else "Full"
        )
        try:
            start_resp = self._req(
                bytes((SID_ROUTINE, 0x81, erase_sub, 0xF0, 0x5A)),
                context=f"31 81 {erase_sub:02X} F0 5A",
            )
        except FlashNegativeResponseError as exc:
            if exc.nrc in (
                NRC_SERVICE_NOT_SUPPORTED,
                NRC_SUBFUNCTION_NOT_SUPPORTED,
                NRC_INCORRECT_LENGTH,
                NRC_CONDITIONS_NOT_CORRECT,
                NRC_SECURITY_ACCESS_DENIED,
            ):
                raise
            raise FlashWriteInterruptedError(
                f"31 81 erase start failed: {exc}",
                phase="erase",
            ) from exc
        except (TransportError, FlashProtocolError) as exc:
            raise FlashWriteInterruptedError(
                f"31 81 erase start interrupted (flash may already be erasing): {exc}",
                phase="erase",
            ) from exc
        if len(start_resp) < 3 or start_resp[1] != 0x81:
            raise FlashWriteInterruptedError(
                f"unexpected 31 81 start response: {start_resp.hex()}",
                phase="erase",
            )
        if start_resp[2] == 0x02:
            log.info("Flash erase complete immediately (0 polls)")
            return True
        if start_resp[2] != 0x01:
            raise FlashWriteInterruptedError(
                f"31 81 erase rejected with status 0x{start_resp[2]:02X}",
                phase="erase",
            )
        return False

    def _handle_erase_poll_response(
        self,
        poll_resp: bytes,
        *,
        polls: int,
        on_progress: ProgressCallback | None,
    ) -> bool:
        if len(poll_resp) < 3 or poll_resp[1] != 0x81:
            raise FlashWriteInterruptedError(
                f"malformed 31 81 poll response: {poll_resp.hex()}",
                phase="erase",
            )
        status = poll_resp[2]
        if on_progress is not None:
            on_progress(0, 1, f"Erasing flash (poll {polls}, status=0x{status:02X})")
        if status == 0x02:
            log.info("Flash erase complete (%d polls)", polls)
            return True
        if self._voltage_reader is not None:
            self._record_voltage(self._read_external_voltage(), "erase")
        if status != 0x01:
            raise FlashWriteInterruptedError(
                f"flash erase failed with status 0x{status:02X}",
                phase="erase",
            )
        return False

    def _erase_flash(
        self,
        *,
        cal_only: bool,
        on_progress: ProgressCallback | None = None,
    ) -> int:
        if self._start_erase_routine(cal_only=cal_only):
            return 0

        deadline = self._clock() + self.config.erase_timeout_s
        polls = 0
        consecutive_timeouts = 0
        while True:
            if self._clock() >= deadline:
                raise FlashWriteInterruptedError(
                    f"erase polling timed out after {self.config.erase_timeout_s:.1f}s "
                    f"({polls} polls)",
                    phase="erase",
                )
            if self.config.erase_poll_interval_s > 0:
                self._sleep(self.config.erase_poll_interval_s)
            polls += 1
            try:
                poll_resp = self._req(bytes((SID_ROUTINE, 0x81, 0x01)), context="31 81 01")
                consecutive_timeouts = 0
            except TransportDisconnectedError as exc:
                raise FlashWriteInterruptedError(
                    f"bus disconnected during flash erase: {exc}",
                    phase="erase",
                ) from exc
            except TransportTimeoutError as exc:
                consecutive_timeouts += 1
                log.warning(
                    "Erase poll timeout (%d/%d): %s",
                    consecutive_timeouts,
                    self.config.max_erase_poll_timeouts,
                    exc,
                )
                if consecutive_timeouts > self.config.max_erase_poll_timeouts:
                    raise FlashWriteInterruptedError(
                        f"erase poll lost contact after {consecutive_timeouts} timeouts: {exc}",
                        phase="erase",
                    ) from exc
                self.transport.flush()
                continue
            except (TransportError, FlashProtocolError) as exc:
                raise FlashWriteInterruptedError(
                    f"erase poll failed: {exc}",
                    phase="erase",
                ) from exc

            if self._handle_erase_poll_response(poll_resp, polls=polls, on_progress=on_progress):
                return polls

    def _send_ners_block(
        self,
        pdu: bytes,
        *,
        addr: int,
        subfunc: int,
        bytes_written: int,
    ) -> int:
        retries = 0
        last_err: Exception | None = None
        for attempt in range(self.config.max_block_retries + 1):
            try:
                resp = self._req(pdu, context=f"34 {subfunc:02X} 0x{addr:06X}")
            except TransportDisconnectedError as exc:
                raise FlashWriteInterruptedError(
                    f"CAN bus disconnected at 0x{addr:06X}: {exc}",
                    phase="write",
                    bytes_written=bytes_written,
                    last_address=addr,
                ) from exc
            except (TransportTimeoutError, TransportError, FlashProtocolError) as exc:
                last_err = exc
                if attempt >= self.config.max_block_retries:
                    break
                retries += 1
                log.warning("Block write retry %d at 0x%06X: %s", attempt + 1, addr, exc)
                self.transport.flush()
                # Re-sending the exact same address is idempotent in low-ROM (0x000017C6).
                continue

            if len(resp) >= 2 and resp[1] == 0x02:
                return retries
            if len(resp) >= 2 and resp[1] == 0x0A:
                # CRC mismatch on wire -> safe to retry the exact same block.
                last_err = FlashProtocolError(f"ECU reported CRC error (74 0A) at 0x{addr:06X}")
                if attempt >= self.config.max_block_retries:
                    break
                retries += 1
                log.warning("Block CRC retry %d (74 0A) at 0x%06X", attempt + 1, addr)
                self.transport.flush()
                continue
            if len(resp) >= 2 and resp[1] == 0x04:
                log.error("ECU flash write error (74 04) at 0x%06X", addr)
                raise FlashWriteInterruptedError(
                    f"ECU reported flash write error (74 04) at 0x{addr:06X}",
                    phase="write",
                    bytes_written=bytes_written,
                    last_address=addr,
                )
            raise FlashWriteInterruptedError(
                f"unexpected 34 {subfunc:02X} response at 0x{addr:06X}: {resp.hex()}",
                phase="write",
                bytes_written=bytes_written,
                last_address=addr,
            )

        raise FlashWriteInterruptedError(
            f"block write at 0x{addr:06X} failed after "
            f"{self.config.max_block_retries + 1} attempts: {last_err}",
            phase="write",
            bytes_written=bytes_written,
            last_address=addr,
        ) from last_err

    def _transfer_ners_blocks(
        self,
        image: bytes,
        plan: _NersTransferPlan,
    ) -> tuple[int, int]:
        total_bytes = plan.end_addr - plan.start_addr
        bytes_written = 0
        blocks_written = 0
        total_retries = 0
        log.info(
            "Starting flash transfer: 34 %02X (%s) 0x%06X..0x%06X (%d B, %d blocks)",
            plan.subfunc,
            "Cal-Only" if plan.subfunc == 0x81 else "Full",
            plan.start_addr,
            plan.end_addr,
            total_bytes,
            total_bytes // TRANSFER_BLOCK_SIZE,
        )
        vbat_interval = max(0.0, float(self.config.voltage_poll_interval_s))
        last_vbat_poll = self._clock()
        bulk_session_fn = getattr(self.transport, "bulk_transfer_session", None)
        bulk_ctx = bulk_session_fn() if callable(bulk_session_fn) else contextlib.nullcontext()

        with bulk_ctx:
            for addr in range(plan.start_addr, plan.end_addr, TRANSFER_BLOCK_SIZE):
                if (
                    self._voltage_reader is not None
                    and vbat_interval > 0.0
                    and (self._clock() - last_vbat_poll) >= vbat_interval
                ):
                    self._record_voltage(self._read_external_voltage(), "write")
                    last_vbat_poll = self._clock()
                chunk = image[addr : addr + TRANSFER_BLOCK_SIZE]
                if len(chunk) != TRANSFER_BLOCK_SIZE:
                    raise FlashWriteInterruptedError(
                        f"misaligned block at 0x{addr:06X}: {len(chunk)} bytes",
                        phase="write",
                        bytes_written=bytes_written,
                        last_address=addr,
                    )
                enc = feistel_encrypt(chunk, plan.key32)
                header = bytes(
                    (
                        SID_DOWNLOAD,
                        plan.subfunc,
                        (addr >> 16) & 0xFF,
                        (addr >> 8) & 0xFF,
                        addr & 0xFF,
                        TRANSFER_BLOCK_SIZE,
                    )
                )
                pdu = append_crc16_f0b8(header + enc)
                total_retries += self._send_ners_block(
                    pdu, addr=addr, subfunc=plan.subfunc, bytes_written=bytes_written
                )
                bytes_written += TRANSFER_BLOCK_SIZE
                blocks_written += 1
                log.debug("Wrote block 0x%06X (%d/%d B)", addr, bytes_written, total_bytes)
                if plan.on_progress is not None:
                    plan.on_progress(bytes_written, total_bytes, f"Writing 0x{addr:06X}")

        log.info(
            "Flash transfer complete: 34 %02X (%d blocks, %d B, %d retries)",
            plan.subfunc,
            blocks_written,
            bytes_written,
            total_retries,
        )
        return blocks_written, total_retries

    def _start_sum16_routine(self, *, bytes_written: int) -> bool:
        try:
            resp = self._req(bytes((SID_ROUTINE, 0x82, 0x00)), context="31 82 00")
        except (TransportError, FlashProtocolError) as exc:
            raise FlashWriteInterruptedError(
                f"31 82 00 checksum verification start failed: {exc}",
                phase="verify",
                bytes_written=bytes_written,
            ) from exc
        if len(resp) < 3 or resp[1] != 0x82:
            raise FlashWriteInterruptedError(
                f"unexpected 31 82 00 response: {resp.hex()}",
                phase="verify",
                bytes_written=bytes_written,
            )
        if resp[2] == 0x02:
            log.info("ECU 31 82 dual-SUM16 verified immediately")
            return True
        if resp[2] != 0x01:
            raise FlashWriteInterruptedError(
                f"ECU checksum verification 31 82 failed immediately with status 0x{resp[2]:02X}",
                phase="verify",
                bytes_written=bytes_written,
            )
        return False

    def _handle_sum16_poll_response(self, poll: bytes, *, bytes_written: int) -> bool:
        if len(poll) < 3 or poll[1] != 0x82:
            raise FlashWriteInterruptedError(
                f"malformed 31 82 01 poll response: {poll.hex()}",
                phase="verify",
                bytes_written=bytes_written,
            )
        st = poll[2]
        if st == 0x02:
            log.info("ECU 31 82 dual-SUM16 verified")
            return True
        if st == 0x01:
            return False
        reason = {
            0x04: "calibration SUM16 mismatch (0x008200)",
            0x08: "main code SUM16 mismatch (0x020000)",
        }.get(st, f"status 0x{st:02X}")
        log.error("ECU 31 82 checksum verification failed: %s", reason)
        raise FlashWriteInterruptedError(
            f"ECU 31 82 checksum verification failed: {reason}",
            phase="verify",
            bytes_written=bytes_written,
        )

    def _verify_sum16_routine(self, *, bytes_written: int) -> None:
        if self._start_sum16_routine(bytes_written=bytes_written):
            return

        deadline = self._clock() + self.config.verify_timeout_s
        consecutive_timeouts = 0
        while True:
            if self._clock() >= deadline:
                raise FlashWriteInterruptedError(
                    f"31 82 checksum verification timed out after "
                    f"{self.config.verify_timeout_s:.1f}s",
                    phase="verify",
                    bytes_written=bytes_written,
                )
            if self.config.verify_poll_interval_s > 0:
                self._sleep(self.config.verify_poll_interval_s)
            try:
                poll = self._req(bytes((SID_ROUTINE, 0x82, 0x01)), context="31 82 01")
                consecutive_timeouts = 0
            except TransportDisconnectedError as exc:
                raise FlashWriteInterruptedError(
                    f"bus disconnected during 31 82 checksum verification: {exc}",
                    phase="verify",
                    bytes_written=bytes_written,
                ) from exc
            except TransportTimeoutError as exc:
                consecutive_timeouts += 1
                if consecutive_timeouts > self.config.max_verify_poll_timeouts:
                    raise FlashWriteInterruptedError(
                        f"31 82 poll lost contact after {consecutive_timeouts} timeouts: {exc}",
                        phase="verify",
                        bytes_written=bytes_written,
                    ) from exc
                self.transport.flush()
                continue
            except (TransportError, FlashProtocolError) as exc:
                raise FlashWriteInterruptedError(
                    f"31 82 checksum verification poll failed: {exc}",
                    phase="verify",
                    bytes_written=bytes_written,
                ) from exc

            if self._handle_sum16_poll_response(poll, bytes_written=bytes_written):
                return

    def _write_history_noop(self, *, bytes_written: int) -> bool:
        if not self.config.write_history_log:
            return False
        pdu = append_crc16_f0b8(
            bytes((SID_DOWNLOAD, 0x83, 0x00, 0x00, 0x00, 0x30)) + (b"\xff" * 48)
        )
        last_err: Exception | None = None
        for attempt in range(self.config.max_block_retries + 1):
            try:
                resp = self._req(pdu, context="34 83")
            except TransportDisconnectedError as exc:
                raise FlashWriteInterruptedError(
                    f"CAN bus disconnected during 34 83 finalize: {exc}",
                    phase="finalize",
                    bytes_written=bytes_written,
                ) from exc
            except (TransportTimeoutError, TransportError, FlashProtocolError) as exc:
                last_err = exc
                if attempt >= self.config.max_block_retries:
                    break
                self.transport.flush()
                continue
            if len(resp) >= 2 and resp[1] == 0x02:
                return True
            if len(resp) >= 2 and resp[1] == 0x0A:
                last_err = FlashProtocolError("ECU reported CRC error (74 0A) on 34 83")
                if attempt >= self.config.max_block_retries:
                    break
                self.transport.flush()
                continue
            raise FlashWriteInterruptedError(
                f"34 83 history write returned unexpected status: {resp.hex()}",
                phase="finalize",
                bytes_written=bytes_written,
            )
        raise FlashWriteInterruptedError(
            f"34 83 history write failed after "
            f"{self.config.max_block_retries + 1} attempts: {last_err}",
            phase="finalize",
            bytes_written=bytes_written,
        ) from last_err

    def _preflight_ners_program(
        self,
        raw: bytes,
        mode: WriteMode,
        options: _NersProgramOptions,
    ) -> _NersPreflightResult:
        if options.cancel_check is not None and options.cancel_check():
            raise FlashCancelledError("write cancelled before preflight")

        sha256_hex, img_key32, img_a, img_c_ners = validate_write_image(
            raw,
            expected_size=None,
            mode=mode,
            reference_image=options.reference_image,
            extra_checksum_validator=options.extra_checksum_validator,
        )

        enforce_koeo = (not options.allow_engine_running) and self.config.check_engine_off
        if not options.engine_checked:
            # Check passive CAN 0x180 ONCE before identify() so transport.flush()
            # cannot drain a live RPM frame.
            self._check_engine_off(
                allow_engine_running=options.allow_engine_running,
                check_passive=True,
                query_sid22=False,
            )

        ident = (
            options.ident
            if options.ident is not None
            else self.identify(abort_if_engine_running=enforce_koeo and not options.engine_checked)
        )
        if mode == "cal_only" and ident.in_bootloader:
            raise FlashSafetyViolationError(
                "ECU is in low-ROM bootloader mode; calibration-only write (34 81) is forbidden "
                "for recovery - use recover_ecu() for full flash restoration"
            )
        if mode != "recovery" and ident.in_bootloader:
            raise FlashSafetyViolationError(
                "ECU is already in low-ROM bootloader mode (previous flash likely interrupted); "
                "use recover_ecu() with a known-good backup image"
            )
        if ident.rom_size > 0 and len(raw) != ident.rom_size:
            raise FlashSafetyViolationError(
                f"image size 0x{len(raw):X} does not match expected ECU ROM size "
                f"0x{ident.rom_size:X}"
            )

        v_start = ident.battery_voltage_v
        if v_start is None:
            v_start = self._record_voltage(self._read_external_voltage(), "preflight")
        self._check_battery_voltage_for_write(v_start)

        if mode == "cal_only" and not options.cal_only_live_verified:
            self._verify_live_cal_only_match(raw, rom_checksum_layout=options.rom_checksum_layout)

        key32, a_val, c_val = self._resolve_ners_keys(
            raw, mode, ident, (img_key32, img_a, img_c_ners)
        )

        if options.cancel_check is not None and options.cancel_check():
            raise FlashCancelledError("write cancelled after preflight")

        return _NersPreflightResult(
            sha256_hex=sha256_hex,
            key32=key32,
            a_val=a_val,
            c_val=c_val,
            v_start=v_start,
        )

    @staticmethod
    def _resolve_ners_keys(
        raw: bytes,
        mode: WriteMode,
        ident: EcuIdentity,
        img_keys: tuple[int, int, int],
    ) -> tuple[int, int, int]:
        img_key32, img_a, img_c_ners = img_keys
        if ident.key32_5fe0 is None and is_synthetic_donor_prefix(raw):
            raise FlashSafetyViolationError(
                "live ECU did not return low-ROM key32@0x5FE0 and target image carries "
                "synthetic 1PN5A/1UX0A donor prefix; refusing fallback to synthetic image keys"
            )
        if ident.key32_5fe0 is not None and ident.key32_5fe0 != img_key32:
            log.warning(
                "Target image Feistel key 0x%08X differs from live ECU low-ROM key 0x%08X; "
                "low-ROM [0x0000..0x81FF] is immutable, encrypting %s blocks with live ECU key",
                img_key32,
                ident.key32_5fe0,
                "34 81" if mode == "cal_only" else "34 82",
            )
        return (
            ident.key32_5fe0 if ident.key32_5fe0 is not None else img_key32,
            ident.sec27_a_6f2e if ident.sec27_a_6f2e is not None else img_a,
            ident.sec27_c_ners if ident.sec27_c_ners is not None else img_c_ners,
        )

    def _enter_and_unlock_ners(
        self,
        *,
        a_val: int,
        c_val: int,
        cancel_check: CancelCheck | None,
    ) -> None:
        self.transport.flush()
        self._enter_session(SESSION_NERS_PROG)
        try:
            self._unlock_security(seed_sub=0x81, key_sub=0x82, a_val=a_val, c_val=c_val)
        except Exception as exc:
            if not isinstance(exc, TransportDisconnectedError):
                with contextlib.suppress(FlashProtocolError, TransportError):
                    self._enter_session(SESSION_DEFAULT)
            raise

        if cancel_check is not None and cancel_check():
            with contextlib.suppress(FlashProtocolError, TransportError):
                self._enter_session(SESSION_DEFAULT)
            raise FlashCancelledError("write cancelled after security unlock (before erase)")

    def _identify_post_reset(self, *, bytes_written: int) -> EcuIdentity:
        attempts = max(1, int(self.config.post_reset_attempts))
        last_post_err: Exception | None = None
        for attempt in range(attempts):
            try:
                return self._identify_once()
            except TransportDisconnectedError as exc:
                raise FlashWriteInterruptedError(
                    f"bus disconnected while verifying post-reset application boot: {exc}",
                    phase="post_reset",
                    ecu_in_bootloader=False,
                    bytes_written=bytes_written,
                ) from exc
            except (TransportTimeoutError, TransportError, FlashProtocolError) as exc:
                last_post_err = exc
                if attempt + 1 >= attempts:
                    break
                if self.config.post_reset_delay_s > 0:
                    self._sleep(self.config.post_reset_delay_s)
                self.transport.flush()
        raise FlashWriteInterruptedError(
            f"ECU did not respond after 10 81 reset ({attempts} attempts): {last_post_err}",
            phase="post_reset",
            ecu_in_bootloader=False,
            bytes_written=bytes_written,
        ) from last_post_err

    def _reset_and_verify_post_boot(self, *, bytes_written: int) -> EcuIdentity | None:
        try:
            self._enter_session(SESSION_DEFAULT)
        except (TransportError, FlashProtocolError) as exc:
            raise FlashWriteInterruptedError(
                f"10 81 post-write reset command failed: {exc}",
                phase="reset",
                ecu_in_bootloader=True,
                bytes_written=bytes_written,
            ) from exc
        if self.config.post_reset_delay_s > 0:
            self._sleep(self.config.post_reset_delay_s)

        if not self.config.verify_boot_after_reset:
            return None

        post_ident = self._identify_post_reset(bytes_written=bytes_written)
        if post_ident.in_bootloader:
            raise FlashWriteInterruptedError(
                "ECU remained in low-ROM bootloader after 10 81 reset; application did not boot",
                phase="post_reset",
                ecu_in_bootloader=True,
                bytes_written=bytes_written,
            )
        return post_ident

    def _program_ners(
        self,
        image: bytes | bytearray,
        *,
        mode: WriteMode,
        options: _NersProgramOptions | None = None,
    ) -> FlashWriteReport:
        opts = options if options is not None else _NersProgramOptions()
        raw = bytes(image)
        pre = self._preflight_ners_program(raw, mode, opts)
        v_min: float | None = pre.v_start

        def _track_min_v(v: float | None) -> None:
            nonlocal v_min
            if v is not None and (v_min is None or v < v_min):
                v_min = v

        self._enter_and_unlock_ners(
            a_val=pre.a_val, c_val=pre.c_val, cancel_check=opts.cancel_check
        )

        cal_only = mode == "cal_only"
        plan = _NersTransferPlan(
            start_addr=CAL_START,
            end_addr=CAL_END if cal_only else len(raw),
            subfunc=0x81 if cal_only else 0x82,
            key32=pre.key32,
            on_progress=opts.on_progress,
        )

        orig_on_voltage = self._on_voltage

        def _wrapped_on_voltage(v: float, stage: str) -> None:
            _track_min_v(v)
            if orig_on_voltage is not None:
                orig_on_voltage(v, stage)

        self._on_voltage = _wrapped_on_voltage
        try:
            try:
                erase_polls = self._erase_flash(cal_only=cal_only, on_progress=opts.on_progress)
            except FlashNegativeResponseError:
                with contextlib.suppress(FlashProtocolError, TransportError):
                    self._enter_session(SESSION_DEFAULT)
                raise
            blocks_written, retries = self._transfer_ners_blocks(raw, plan)
            bytes_written = blocks_written * TRANSFER_BLOCK_SIZE
            self._verify_sum16_routine(bytes_written=bytes_written)
            wrote_history = self._write_history_noop(bytes_written=bytes_written)
            post_ident = self._reset_and_verify_post_boot(bytes_written=bytes_written)
        finally:
            self._on_voltage = orig_on_voltage

        v_end = (
            post_ident.battery_voltage_v
            if post_ident is not None and post_ident.battery_voltage_v is not None
            else self._record_voltage(self._read_external_voltage(), "post_reset")
        )
        _track_min_v(v_end)
        vbat_suffix = _format_vbat_suffix(pre.v_start, v_min, v_end)

        return FlashWriteReport(
            ok=True,
            mode=mode,
            bytes_written=bytes_written,
            blocks_written=blocks_written,
            block_retries=retries,
            erase_polls=erase_polls,
            sha256=pre.sha256_hex,
            verified_sum16=True,
            wrote_history_log=wrote_history,
            rebooted=True,
            post_reset_identity=post_ident,
            battery_voltage_start_v=pre.v_start,
            battery_voltage_min_v=v_min,
            battery_voltage_end_v=v_end,
            detail=(
                f"{mode} write complete: {bytes_written} bytes ({blocks_written} blocks, "
                f"{retries} retries, {erase_polls} erase polls, "
                f"sha256={pre.sha256_hex[:12]}{vbat_suffix})"
            ),
        )
