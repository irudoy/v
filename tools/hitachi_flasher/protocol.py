"""Hitachi SH7058 / SH7059 Native CAN Flashing Suite protocol state machine.

Implements the silicon-verified and bench-verified native protocols of Hitachi
CAN ECUs (``JK08A``, ``JK00C``, ``JK00D``, ``JK78C``, ``1ME3B``, ``1ND0A``):

1. Identification and ROM size detection (``10 C0`` + ``21 xx`` + ``10 FB`` +
   ``0x23`` tail magic ``NHU\\xF9`` probe), including automatic detection of an
   ECU stuck in low-ROM bootloader after an interrupted flash.
2. Full ROM and Serial EEPROM read without RAM kernel or ``0x27`` unlock
   (``10 FB`` -> ``SID 0x23``, max 63 bytes per request, flash + ``0xFFFE0000``
   EEPROM mirror).
3. Full flash write (``34 82``, ``[0x008200..ROM_END)``) and fast
   calibrations-only write (``34 81``, ``[0x008200..0x01FFFF)``) via the
   built-in low-ROM NERS bootloader (``10 85`` -> ``27 81/82`` -> ``31 81`` ->
   ``34 81/82`` with 2-round Feistel + CRC-16 ``0xF0B8`` -> ``31 82`` dual
   ``SUM16`` -> optional ``34 83`` -> ``10 81`` WDT reboot).
4. Recovery of an ECU stuck in low-ROM bootloader (``in_bootloader=True`` where
   ``0x23`` is unavailable) using security keys extracted from a local backup
   or target image.
5. Native CAN RAM-kernel upload and launch (``10 FA`` -> ``27 FA/FB`` ->
   ``34 80`` into ``0xFFFF8500..0xFFFFBD00`` -> ``31 82`` RIPEMD-160 +
   ``trapa #62``).
"""

from __future__ import annotations

import contextlib
import struct
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

from tools.hitachi_flasher.crypto import (
    CAL_END,
    EMBEDDED_ROM_ID_BLOCK_END,
    EMBEDDED_ROM_ID_START,
    LOW_ROM_IMMUTABLE_END,
    RAM_KERNEL_BASE,
    RAM_KERNEL_END,
    append_crc16_f0b8,
    derive_key_27,
    verify_ram_kernel_image,
)
from tools.hitachi_flasher.isotp import (
    PduTransport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)
from tools.hitachi_flasher.protocol_ners import _HitachiNersMixin, _NersProgramOptions
from tools.hitachi_flasher.protocol_probe import _HitachiProbeMixin
from tools.hitachi_flasher.protocol_read import _HitachiReadMixin
from tools.hitachi_flasher.protocol_types import (
    BATTERY_VOLTAGE_SCALE,
    CODE_FINGERPRINT_PROBE_LEN,
    DID_BATTERY_VOLTAGE,
    DID_ENGINE_SPEED,
    EEPROM_VIRTUAL_BASE,
    EEPROM_VIRTUAL_BASE_SH7058,
    EEPROM_VIRTUAL_BASE_SH7059,
    EEPROM_VIRTUAL_SIZE,
    ENGINE_SPEED_SCALE,
    MAX_EXTRA_PATCH_PROBES,
    MAX_READ_CHUNK_SIZE,
    NRC_ROUTINE_NOT_COMPLETE,
    PATCH_CONFIG_MAGICS,
    SESSION_DEFAULT,
    SESSION_ENGINEERING,
    SESSION_NERS_PROG,
    SESSION_RAM_KERNEL,
    SH7058_CANONICAL_MSCF_ADDRS,
    SH7059_CANONICAL_MSCF_ADDRS,
    SID_DOWNLOAD,
    SID_READ_LOCAL_ID,
    SID_READ_MEM,
    SID_ROUTINE,
    SID_SECURITY,
    SID_SESSION,
    STOCK_CAN_RPM_ID,
    STOCK_CAN_RPM_SCALE,
    CancelCheck,
    ChecksumValidator,
    EcuIdentity,
    EngineRunningError,
    FlashCancelledError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    FlashWriteInterruptedError,
    FlashWriteReport,
    HitachiFlasherConfig,
    ProgressCallback,
    VoltageCallback,
    VoltageReader,
    WriteMode,
    log,
    save_atomic_backup,
    validate_write_image,
)


class HitachiCanFlasher(_HitachiProbeMixin, _HitachiReadMixin, _HitachiNersMixin):
    """High-level native CAN flasher for Hitachi SH7058 and SH7059 ECUs."""

    def __init__(  # noqa: PLR0913
        self,
        transport: PduTransport,
        *,
        config: HitachiFlasherConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        voltage_reader: VoltageReader | None = None,
        on_voltage: VoltageCallback | None = None,
    ) -> None:
        self.transport = transport
        self.config = config if config is not None else HitachiFlasherConfig()
        self._clock = clock
        self._sleep = sleep
        self._voltage_reader = voltage_reader
        self._on_voltage = on_voltage
        self.last_battery_voltage_v: float | None = None
        self.last_identity: EcuIdentity | None = None
        self._can_vbat_supported: bool = True

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @property
    def sleep(self) -> Callable[[float], None]:
        return self._sleep

    # ------------------------------------------------------------------
    # Low-level PDU helpers
    # ------------------------------------------------------------------

    def _req(self, pdu: bytes, *, context: str = "", timeout_s: float | None = None) -> bytes:
        t = self.config.request_timeout_s if timeout_s is None else timeout_s
        resp = self.transport.request(pdu, timeout_s=t)
        if not resp:
            raise FlashProtocolError(f"{context}: empty response from ECU")
        if resp[0] == 0x7F and len(resp) >= 3:
            raise FlashNegativeResponseError(resp[1], resp[2], resp, context=context)
        expected_sid = (pdu[0] + 0x40) & 0xFF
        if resp[0] != expected_sid:
            raise FlashProtocolError(
                f"{context}: unexpected response SID 0x{resp[0]:02X} "
                f"(expected 0x{expected_sid:02X}): {resp.hex()}"
            )
        return resp

    def enter_session(self, session: int, *, quiet: bool = False) -> None:
        self._enter_session(session, quiet=quiet)

    def _enter_session(self, session: int, *, quiet: bool = False) -> None:
        resp = self._req(bytes((SID_SESSION, session & 0xFF)), context=f"10 {session:02X}")
        if len(resp) < 2 or resp[1] != (session & 0xFF):
            raise FlashProtocolError(f"10 {session:02X}: unexpected session echo: {resp.hex()}")
        if not quiet and session in (
            SESSION_NERS_PROG,
            SESSION_RAM_KERNEL,
            SESSION_ENGINEERING,
            SESSION_DEFAULT,
        ):
            log.info("Session entered: 10 %02X", session & 0xFF)
        else:
            log.debug("Session entered: 10 %02X", session & 0xFF)

    def _read_21(self, lid: int) -> bytes | None:
        try:
            resp = self._req(bytes((SID_READ_LOCAL_ID, lid & 0xFF)), context=f"21 {lid:02X}")
        except FlashNegativeResponseError:
            return None
        if len(resp) >= 2 and resp[1] == (lid & 0xFF):
            return resp[2:]
        return None

    def _read_mem_once(self, address: int, length: int) -> bytes:
        if not (1 <= length <= MAX_READ_CHUNK_SIZE):
            raise ValueError(
                f"SID 0x23 chunk length must be in 1..{MAX_READ_CHUNK_SIZE}, got {length}"
            )
        req = struct.pack(">BIH", SID_READ_MEM, address & 0xFFFFFFFF, length)
        ctx = f"23 0x{address:08X}[{length}]"
        deadline = self._clock() + max(0.0, self.config.eeprom_chunk_timeout_s)
        while True:
            try:
                resp = self._req(req, context=ctx)
                break
            except FlashNegativeResponseError as exc:
                if exc.sid == SID_READ_MEM and exc.nrc == NRC_ROUTINE_NOT_COMPLETE:
                    # Async Serial EEPROM read FSM (can_diag_eeprom_block_read_fsm)
                    # returns 7F 23 23 while clocking bytes over SPI; repeat same request.
                    if self._clock() >= deadline:
                        raise FlashProtocolError(
                            f"{ctx}: async EEPROM read stayed in NRC 0x23 beyond "
                            f"{self.config.eeprom_chunk_timeout_s:.1f}s"
                        ) from exc
                    if self.config.eeprom_poll_interval_s > 0:
                        self._sleep(self.config.eeprom_poll_interval_s)
                    continue
                raise
        data = resp[1:]
        if len(data) != length:
            raise FlashProtocolError(f"{ctx}: short/mismatched response length {len(data)}")
        return data

    def _unlock_security(self, *, seed_sub: int, key_sub: int, a_val: int, c_val: int) -> None:
        seed_resp = self._req(bytes((SID_SECURITY, seed_sub)), context=f"27 {seed_sub:02X}")
        if len(seed_resp) != 6 or seed_resp[1] != seed_sub:
            raise FlashProtocolError(
                f"27 {seed_sub:02X}: expected 6-byte seed response, got {seed_resp.hex()}"
            )
        seed4 = seed_resp[2:6]
        eff_c = self.config.default_sec27_c if c_val == 0xFFFF else c_val
        key4 = derive_key_27(seed4, a=a_val, c=eff_c)
        key_resp = self._req(bytes((SID_SECURITY, key_sub)) + key4, context=f"27 {key_sub:02X}")
        if len(key_resp) < 2 or key_resp[1] != key_sub:
            raise FlashProtocolError(f"27 {key_sub:02X}: unexpected key response {key_resp.hex()}")
        log.info(
            "SecurityAccess 27 %02X/%02X unlocked (a=0x%04X c=0x%04X)",
            seed_sub,
            key_sub,
            a_val,
            eff_c,
        )

    # ------------------------------------------------------------------
    # Public write / recovery entry points
    # ------------------------------------------------------------------

    def write_rom(  # noqa: PLR0913
        self,
        image: bytes | bytearray,
        *,
        reference_image: bytes | bytearray | None = None,
        extra_checksum_validator: ChecksumValidator | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        auto_cal_only: bool = False,
        baseline_image: bytes | bytearray | None = None,
        rom_checksum_layout: object = None,
        allow_engine_running: bool = False,
    ) -> FlashWriteReport:
        """Flash ROM via ``34 82`` (or auto-selected ``34 81`` Cal-Only when ``auto_cal_only``).

        When ``auto_cal_only=True`` and ``reference_image is None``, fast
        code-region probing (``probe_cal_only_eligible()``) is only performed
        when ``baseline_image`` (the previously opened/known base ROM image
        before user edits) is provided. Without ``reference_image`` or
        ``baseline_image``, fails closed to full ``34 82`` flash.
        """
        selected_mode: WriteMode = "full"
        effective_reference: bytes | bytearray | None = reference_image
        engine_checked = False
        pre_ident: EcuIdentity | None = None
        if auto_cal_only:
            raw = bytes(image)
            validate_write_image(
                raw,
                expected_size=None,
                mode="full",
                reference_image=reference_image,
                extra_checksum_validator=extra_checksum_validator,
            )
            if reference_image is not None:
                ref = bytes(reference_image)
                if (
                    len(ref) == len(raw)
                    and ref[:LOW_ROM_IMMUTABLE_END] == raw[:LOW_ROM_IMMUTABLE_END]
                    and ref[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
                    == raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
                    and ref[CAL_END:] == raw[CAL_END:]
                ):
                    log.info(
                        "Reference image matches at >= 0x020000 -> selecting fast 34 81 Cal-Only"
                    )
                    selected_mode = "cal_only"
                else:
                    log.info(
                        "Reference image differs in low-ROM, embedded ROM ID, or >= 0x020000 "
                        "-> selecting 34 82 Full Flash"
                    )
            elif baseline_image is not None:
                base = bytes(baseline_image)
                if (
                    len(base) == len(raw)
                    and base[:LOW_ROM_IMMUTABLE_END] == raw[:LOW_ROM_IMMUTABLE_END]
                    and base[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
                    == raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
                    and base[CAL_END:] == raw[CAL_END:]
                ):
                    enforce_koeo = (not allow_engine_running) and self.config.check_engine_off
                    self._check_engine_off(
                        allow_engine_running=allow_engine_running,
                        check_passive=True,
                        query_sid22=False,
                    )
                    pre_ident = self.identify(abort_if_engine_running=enforce_koeo)
                    engine_checked = True
                    if not pre_ident.in_bootloader and self.probe_cal_only_eligible(
                        raw,
                        baseline_image=base,
                        rom_checksum_layout=rom_checksum_layout,
                    ):
                        selected_mode = "cal_only"
                        effective_reference = base
                else:
                    log.info(
                        "Baseline image differs in low-ROM, embedded ROM ID, or >= 0x020000 "
                        "-> selecting 34 82 Full Flash"
                    )
            else:
                log.info(
                    "auto_cal_only requested without reference_image or baseline_image "
                    "-> fail-closed 34 82 Full Flash"
                )
        return self._program_ners(
            image,
            mode=selected_mode,
            options=_NersProgramOptions(
                reference_image=effective_reference,
                extra_checksum_validator=extra_checksum_validator,
                on_progress=on_progress,
                cancel_check=cancel_check,
                allow_engine_running=allow_engine_running,
                engine_checked=engine_checked,
                ident=pre_ident,
            ),
        )

    def write_calibrations(  # noqa: PLR0913
        self,
        image: bytes | bytearray,
        *,
        reference_image: bytes | bytearray,
        extra_checksum_validator: ChecksumValidator | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        allow_engine_running: bool = False,
    ) -> FlashWriteReport:
        """Fast calibrations-only write ``[0x008200..0x01FFFF)`` via native low-ROM ``34 81``.

        Requires ``reference_image`` so any accidental diff at or above
        ``0x020000`` is rejected fail-closed.
        """
        return self._program_ners(
            image,
            mode="cal_only",
            options=_NersProgramOptions(
                reference_image=reference_image,
                extra_checksum_validator=extra_checksum_validator,
                on_progress=on_progress,
                cancel_check=cancel_check,
                allow_engine_running=allow_engine_running,
            ),
        )

    def recover_ecu(
        self,
        backup_image: bytes | bytearray,
        *,
        extra_checksum_validator: ChecksumValidator | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        allow_engine_running: bool = False,
    ) -> FlashWriteReport:
        """Recover an ECU stuck in low-ROM bootloader (or normal mode) with a full ``34 82`` write.

        When the ECU is stuck in low-ROM after an interrupted flash, ``SID 0x23``
        is unavailable; ``recover_ecu()`` extracts ``key32@0x5FE0`` and ``0x27``
        parameters directly from ``backup_image`` (whose low-ROM matches the
        unmodified low-ROM still resident in the ECU).
        """
        return self._program_ners(
            backup_image,
            mode="recovery",
            options=_NersProgramOptions(
                reference_image=None,
                extra_checksum_validator=extra_checksum_validator,
                on_progress=on_progress,
                cancel_check=cancel_check,
                allow_engine_running=allow_engine_running,
            ),
        )

    # ------------------------------------------------------------------
    # Native CAN RAM-kernel upload & launch (10 FA -> 34 80 -> 31 82)
    # ------------------------------------------------------------------

    def _upload_ram_kernel_chunk(self, addr: int, chunk: bytes) -> None:
        step = len(chunk)
        pdu = append_crc16_f0b8(
            bytes(
                (
                    SID_DOWNLOAD,
                    0x80,
                    (addr >> 16) & 0xFF,
                    (addr >> 8) & 0xFF,
                    addr & 0xFF,
                    step,
                )
            )
            + chunk
        )
        last_err: Exception | None = None
        for attempt in range(self.config.max_block_retries + 1):
            try:
                resp = self._req(pdu, context=f"34 80 0x{addr:08X}[{step}]")
            except TransportDisconnectedError:
                raise
            except (TransportTimeoutError, TransportError, FlashProtocolError) as exc:
                last_err = exc
                if attempt >= self.config.max_block_retries:
                    break
                self.transport.flush()
                continue
            if len(resp) >= 2 and resp[1] == 0x02:
                return
            if len(resp) >= 2 and resp[1] == 0x0A:
                last_err = FlashProtocolError(f"34 80 CRC error (74 0A) at 0x{addr:08X}")
                if attempt >= self.config.max_block_retries:
                    break
                self.transport.flush()
                continue
            raise FlashProtocolError(f"34 80 failed at 0x{addr:08X}: {resp.hex()}")
        raise FlashProtocolError(f"34 80 upload failed at 0x{addr:08X}: {last_err}") from last_err

    def _poll_ram_kernel_launch(self, entry_vector: int) -> int:
        deadline = self._clock() + self.config.verify_timeout_s
        consecutive_timeouts = 0
        while True:
            if self._clock() >= deadline:
                raise FlashProtocolError("31 82 RAM-kernel RIPEMD-160 check timed out")
            if self.config.verify_poll_interval_s > 0:
                self._sleep(self.config.verify_poll_interval_s)
            try:
                poll = self._req(bytes((SID_ROUTINE, 0x82, 0x01)), context="31 82 01 (launch)")
                consecutive_timeouts = 0
            except TransportDisconnectedError:
                raise
            except TransportTimeoutError as exc:
                consecutive_timeouts += 1
                if consecutive_timeouts > self.config.max_verify_poll_timeouts:
                    raise FlashProtocolError(
                        f"31 82 01 RAM-kernel launch lost contact after "
                        f"{consecutive_timeouts} timeouts: {exc}"
                    ) from exc
                self.transport.flush()
                continue
            if len(poll) < 3 or poll[1] != 0x82:
                raise FlashProtocolError(f"malformed 31 82 01 response: {poll.hex()}")
            if poll[2] == 0x02:
                log.info(
                    "RAM-kernel RIPEMD-160 verified and launched (entry=0x%08X)",
                    entry_vector,
                )
                return entry_vector
            if poll[2] == 0x01:
                continue
            log.error("RAM-kernel RIPEMD-160 rejected (status=0x%02X)", poll[2])
            raise FlashProtocolError(
                f"ECU rejected RAM-kernel RIPEMD-160 with status 0x{poll[2]:02X}"
            )

    def _verify_and_launch_ram_kernel(self, entry_vector: int) -> int:
        start_resp = self._req(bytes((SID_ROUTINE, 0x82, 0x00)), context="31 82 00 (RIPEMD-160)")
        if len(start_resp) < 3 or start_resp[1] != 0x82:
            raise FlashProtocolError(f"malformed 31 82 00 response: {start_resp.hex()}")
        if start_resp[2] == 0x02:
            return entry_vector
        if start_resp[2] != 0x01:
            raise FlashProtocolError(
                f"ECU rejected RAM-kernel RIPEMD-160 immediately with status 0x{start_resp[2]:02X}"
            )
        return self._poll_ram_kernel_launch(entry_vector)

    def _upload_ram_kernel_body(
        self,
        raw: bytes,
        *,
        on_progress: ProgressCallback | None,
        cancel_check: CancelCheck | None,
    ) -> None:
        chunk_max = max(1, min(0xF0, int(self.config.ram_kernel_chunk_size)))
        done = 0
        total = len(raw)
        while done < total:
            if cancel_check is not None and cancel_check():
                raise FlashCancelledError(f"RAM-kernel upload cancelled at offset 0x{done:X}")
            step = min(chunk_max, total - done)
            addr = RAM_KERNEL_BASE + done
            self._upload_ram_kernel_chunk(addr, raw[done : done + step])
            done += step
            if on_progress is not None:
                on_progress(done, total, f"Uploading RAM kernel 0x{addr:08X}")

    def upload_ram_kernel(  # noqa: PLR0913
        self,
        kernel_image: bytes | bytearray,
        *,
        a_val: int = 0xFFFF,
        c_val: int = 0xFFFF,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        allow_engine_running: bool = False,
        ident: EcuIdentity | None = None,
        _engine_checked: bool = False,
    ) -> int:
        """Upload a ``0xFFFF8500`` RAM-kernel image via ``10 FA -> 27 FA/FB -> 34 80 -> 31 82``.

        Validates the RIPEMD-160 trailer locally before transmission, uploads
        unencrypted chunks with CRC-16 ``0xF0B8``, triggers ECU RIPEMD-160
        verification (``31 82 00``), and launches via ``31 82 01`` (``trapa #62``).
        Returns the launched entry vector ``*(u32*)0xFFFF85FC``.
        """
        raw = bytes(kernel_image)
        ok, entry_vector = verify_ram_kernel_image(raw)
        if not ok:
            raise FlashSafetyViolationError(
                "RAM-kernel image failed local length/RIPEMD-160 verification"
            )
        if RAM_KERNEL_BASE + len(raw) > RAM_KERNEL_END:
            raise FlashSafetyViolationError(
                f"RAM-kernel size {len(raw)} exceeds window "
                f"0x{RAM_KERNEL_BASE:08X}..0x{RAM_KERNEL_END:08X}"
            )
        if cancel_check is not None and cancel_check():
            raise FlashCancelledError("RAM-kernel upload cancelled before session entry")

        if not _engine_checked:
            self._check_engine_off(allow_engine_running=allow_engine_running, ident=ident)
        log.info("Uploading 10 FA RAM-kernel (%d B, entry=0x%08X)", len(raw), entry_vector)

        self.transport.flush()
        self._enter_session(SESSION_RAM_KERNEL)
        try:
            self._unlock_security(seed_sub=0xFA, key_sub=0xFB, a_val=a_val, c_val=c_val)
            self._upload_ram_kernel_body(raw, on_progress=on_progress, cancel_check=cancel_check)
            return self._verify_and_launch_ram_kernel(entry_vector)
        except Exception as exc:
            # RAM-kernel upload does not modify flash; exit 10 FA cleanly via WDT reset.
            if not isinstance(exc, TransportDisconnectedError):
                with contextlib.suppress(FlashProtocolError, TransportError):
                    self._enter_session(SESSION_DEFAULT)
            raise


__all__ = [
    "BATTERY_VOLTAGE_SCALE",
    "CODE_FINGERPRINT_PROBE_LEN",
    "DID_BATTERY_VOLTAGE",
    "DID_ENGINE_SPEED",
    "EEPROM_VIRTUAL_BASE",
    "EEPROM_VIRTUAL_BASE_SH7058",
    "EEPROM_VIRTUAL_BASE_SH7059",
    "EEPROM_VIRTUAL_SIZE",
    "ENGINE_SPEED_SCALE",
    "MAX_EXTRA_PATCH_PROBES",
    "MAX_READ_CHUNK_SIZE",
    "PATCH_CONFIG_MAGICS",
    "SH7058_CANONICAL_MSCF_ADDRS",
    "SH7059_CANONICAL_MSCF_ADDRS",
    "STOCK_CAN_RPM_ID",
    "STOCK_CAN_RPM_SCALE",
    "EcuIdentity",
    "EngineRunningError",
    "FlashCancelledError",
    "FlashNegativeResponseError",
    "FlashProtocolError",
    "FlashSafetyViolationError",
    "FlashWriteInterruptedError",
    "FlashWriteReport",
    "HitachiCanFlasher",
    "HitachiFlasherConfig",
    "VoltageCallback",
    "VoltageReader",
    "WriteMode",
    "save_atomic_backup",
    "validate_write_image",
]
