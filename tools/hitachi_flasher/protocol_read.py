"""Memory, ROM, EEPROM read, and Cal-Only eligibility probe mixin for ``HitachiCanFlasher``."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, cast

from .crypto import (
    CAL_END,
    CAL_START,
    CODE_START,
    EMBEDDED_ROM_ID_BLOCK_END,
    EMBEDDED_ROM_ID_START,
    KNOWN_ROM_SIZES,
)
from .isotp import (
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)
from .protocol_types import (
    CODE_FINGERPRINT_PROBE_LEN,
    EEPROM_VIRTUAL_BASE_SH7058,
    EEPROM_VIRTUAL_BASE_SH7059,
    EEPROM_VIRTUAL_SIZE,
    MAX_EXTRA_PATCH_PROBES,
    MAX_READ_CHUNK_SIZE,
    NRC_INCORRECT_LENGTH,
    NRC_REQUEST_OUT_OF_RANGE,
    NRC_SERVICE_NOT_SUPPORTED,
    NRC_SUBFUNCTION_NOT_SUPPORTED,
    PATCH_CONFIG_MAGICS,
    SESSION_DEFAULT,
    SESSION_ENGINEERING,
    SH7058_CANONICAL_MSCF_ADDRS,
    SH7059_CANONICAL_MSCF_ADDRS,
    CancelCheck,
    EcuIdentity,
    FlashCancelledError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    ProgressCallback,
    log,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .isotp import PduTransport
    from .protocol import HitachiCanFlasher
    from .protocol_types import HitachiFlasherConfig


def _is_probe_covered(addr: int, length: int, regions: list[tuple[int, int, str]]) -> bool:
    return any(p_addr <= addr and addr + length <= p_addr + p_len for p_addr, p_len, _ in regions)


def _baseline_matches_cal_only(raw: bytes, baseline_image: bytes | bytearray | None) -> bool:
    if len(raw) not in KNOWN_ROM_SIZES:
        log.info(
            "Code-region probe skipped (unsupported size 0x%X) -> selecting 34 82 Full Flash",
            len(raw),
        )
        return False
    if baseline_image is None:
        log.info(
            "Code-region probe skipped (baseline_image is None; cannot prove [0x020000..end) "
            "unmodified) -> selecting 34 82 Full Flash"
        )
        return False

    base = bytes(baseline_image)
    if len(base) != len(raw) or base[CAL_END:] != raw[CAL_END:]:
        log.info(
            "Code-region probe mismatch (baseline_image differs at >= 0x020000) "
            "-> selecting 34 82 Full Flash"
        )
        return False
    if (
        base[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
        != raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
    ):
        log.info(
            "Code-region probe mismatch (embedded ROM ID [0x008204..0x00821A) differs) "
            "-> selecting 34 82 Full Flash"
        )
        return False
    return True


def _append_runtime32_probes(
    raw: bytes,
    rom_checksum_layout: object,
    code_probes: list[tuple[int, int, str]],
) -> None:
    if rom_checksum_layout is None:
        return
    rt_domains = getattr(rom_checksum_layout, "runtime32_domains", None)
    if rt_domains is None and isinstance(rom_checksum_layout, dict):
        rt_domains = rom_checksum_layout.get("runtime32")
    for dom in rt_domains or ():
        if isinstance(dom, dict):
            key = str(dom.get("key", "rt32"))
            xor_f = dom.get("xor_field")
            sum_f = dom.get("sum_field")
        else:
            key = str(getattr(dom, "key", "rt32"))
            xor_f = getattr(dom, "xor_field", None)
            sum_f = getattr(dom, "sum_field", None)
        for field_label, addr in ((f"{key}_xor", xor_f), (f"{key}_sum", sum_f)):
            if (
                isinstance(addr, int)
                and addr >= CAL_END
                and addr + 4 <= len(raw)
                and not _is_probe_covered(addr, 4, code_probes)
            ):
                code_probes.append((addr, 4, field_label))


def _collect_cal_only_code_probes(
    raw: bytes,
    rom_checksum_layout: object,
) -> list[tuple[int, int, str]]:
    code_probes: list[tuple[int, int, str]] = [
        (CODE_START, CODE_FINGERPRINT_PROBE_LEN, "SUM16_B+code_head"),
    ]

    # Dynamically scan target_image[CAL_END:] at 16-byte aligned offsets for patch config magics.
    scanned_probes: list[tuple[int, int, str]] = []
    for magic, probe_len, tag in PATCH_CONFIG_MAGICS:
        pos = CAL_END
        while len(scanned_probes) < MAX_EXTRA_PATCH_PROBES:
            idx = raw.find(magic, pos)
            if idx < 0:
                break
            if (idx & 0xF) == 0:
                eff_len = min(probe_len, len(raw) - idx)
                if (
                    eff_len >= 4
                    and not _is_probe_covered(idx, eff_len, code_probes)
                    and not _is_probe_covered(idx, eff_len, scanned_probes)
                ):
                    scanned_probes.append((idx, eff_len, f"{tag}@0x{idx:06X}"))
                pos = idx + 16
            else:
                pos = (idx + 15) & ~0xF
    code_probes.extend(scanned_probes)

    # Reverse direction: probe canonical MCU MSCF addresses so a stock target_image
    # compared against a patched ECU mismatches on the ECU's MSCF bytes.
    canonical_mscf: tuple[int, ...] = ()
    if len(raw) == 0x100000:
        canonical_mscf = SH7058_CANONICAL_MSCF_ADDRS
    elif len(raw) == 0x180000:
        canonical_mscf = SH7059_CANONICAL_MSCF_ADDRS
    for addr in canonical_mscf:
        if addr + CODE_FINGERPRINT_PROBE_LEN <= len(raw) and not _is_probe_covered(
            addr, CODE_FINGERPRINT_PROBE_LEN, code_probes
        ):
            code_probes.append((addr, CODE_FINGERPRINT_PROBE_LEN, f"MSCF_canon@0x{addr:06X}"))

    _append_runtime32_probes(raw, rom_checksum_layout, code_probes)
    return code_probes


class _HitachiReadMixin:
    """Memory/ROM/EEPROM read and fast Cal-Only eligibility probing for ``HitachiCanFlasher``."""

    if TYPE_CHECKING:
        transport: PduTransport
        config: HitachiFlasherConfig
        last_battery_voltage_v: float | None
        _clock: Callable[[], float]
        _sleep: Callable[[float], None]

        def _enter_session(self, session: int, *, quiet: bool = False) -> None: ...

        def _read_mem_once(self, address: int, length: int) -> bytes: ...

        def _sample_voltage_in_read_session(self, stage: str) -> float | None: ...

        def _check_engine_off(
            self,
            *,
            allow_engine_running: bool = False,
            ident: EcuIdentity | None = None,
            check_passive: bool = True,
            query_sid22: bool = True,
        ) -> None: ...

        def identify(self, *, abort_if_engine_running: bool = False) -> EcuIdentity: ...

    # ------------------------------------------------------------------
    # Memory / ROM / EEPROM read (10 FB -> SID 0x23, no RAM kernel)
    # ------------------------------------------------------------------

    def _read_chunk_with_retries(self, addr: int, step: int) -> tuple[bytes, int]:
        retries = 0
        last_exc: Exception | None = None
        for attempt in range(self.config.max_read_retries + 1):
            try:
                return self._read_mem_once(addr, step), retries
            except TransportDisconnectedError:
                raise
            except (TransportTimeoutError, TransportError, FlashProtocolError) as exc:
                if isinstance(exc, FlashNegativeResponseError) and exc.nrc in (
                    NRC_SERVICE_NOT_SUPPORTED,
                    NRC_SUBFUNCTION_NOT_SUPPORTED,
                    NRC_INCORRECT_LENGTH,
                    NRC_REQUEST_OUT_OF_RANGE,
                ):
                    raise
                last_exc = exc
                if attempt >= self.config.max_read_retries:
                    break
                retries += 1
                log.warning(
                    "Read retry %d/%d at 0x%08X: %s",
                    attempt + 1,
                    self.config.max_read_retries,
                    addr,
                    exc,
                )
                self.transport.flush()
                with contextlib.suppress(FlashProtocolError, TransportError):
                    self._enter_session(SESSION_ENGINEERING, quiet=True)
        log.error("Memory read failed at 0x%08X: %s", addr, last_exc)
        raise FlashProtocolError(
            f"read failed at 0x{addr:08X} after {self.config.max_read_retries + 1} "
            f"attempts: {last_exc}"
        ) from last_exc

    def read_memory(
        self,
        start_address: int,
        length: int,
        *,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
    ) -> bytes:
        """Read ``length`` bytes starting at ``start_address`` via ``10 FB`` + ``SID 0x23``."""
        if length <= 0:
            raise ValueError(f"read length must be positive, got {length}")
        chunk_max = max(1, min(MAX_READ_CHUNK_SIZE, int(self.config.read_chunk_size)))
        log.info(
            "Starting memory read: 0x%08X..0x%08X (%d B, chunk=%d)",
            start_address,
            start_address + length,
            length,
            chunk_max,
        )
        self.transport.flush()
        self._enter_session(SESSION_ENGINEERING)

        out = bytearray(length)
        done = 0
        read_retries = 0
        vbat_interval = max(0.0, float(self.config.voltage_poll_interval_s))
        last_vbat_poll = self._clock()
        if vbat_interval > 0.0 and self.last_battery_voltage_v is None:
            self._sample_voltage_in_read_session("read")
            last_vbat_poll = self._clock()
        bulk_session_fn = getattr(self.transport, "bulk_transfer_session", None)
        bulk_ctx = bulk_session_fn() if callable(bulk_session_fn) else contextlib.nullcontext()
        try:
            with bulk_ctx:
                while done < length:
                    if cancel_check is not None and cancel_check():
                        raise FlashCancelledError(f"read cancelled at 0x{start_address + done:08X}")
                    if vbat_interval > 0.0 and (self._clock() - last_vbat_poll) >= vbat_interval:
                        self._sample_voltage_in_read_session("read")
                        last_vbat_poll = self._clock()
                    step = min(chunk_max, length - done)
                    addr = start_address + done
                    chunk, chunk_retries = self._read_chunk_with_retries(addr, step)
                    read_retries += chunk_retries
                    log.debug("Read 0x%08X [%d B]", addr, step)
                    out[done : done + step] = chunk
                    done += step
                    if on_progress is not None:
                        on_progress(done, length, f"Reading 0x{addr:08X}")
        finally:
            with contextlib.suppress(FlashProtocolError, TransportError):
                self._enter_session(SESSION_DEFAULT)
        log.info(
            "Memory read complete: 0x%08X..0x%08X (%d B, %d retries)",
            start_address,
            start_address + length,
            length,
            read_retries,
        )
        return bytes(out)

    def read_rom(
        self,
        *,
        rom_size: int | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        allow_engine_running: bool = False,
        use_ram_kernel: bool | None = None,
    ) -> bytes:
        """Read full internal flash ``[0x00000000 .. rom_size)``.

        When ``use_ram_kernel`` (default: ``config.fast_read_ram_kernel``) is
        enabled and ``allow_engine_running=False``, uploads the verified ``10 FA``
        RAM-kernel v1.1 to stream internal ROM over ISO-TP Multi-Frame ``0xA8``
        with full ``0xA9`` CRC-16 verification (~40x faster than stock ``0x23``
        on SH7058). Falls back cleanly to native ``10 FB -> 0x23`` only if
        ``10 FA`` upload/entry is rejected before kernel launch (or if an older
        v1.0 kernel without ``0xA8`` is rebooted).
        """
        want_kernel = (
            self.config.fast_read_ram_kernel if use_ram_kernel is None else bool(use_ram_kernel)
        ) and not allow_engine_running
        target_size = rom_size
        enforce_koeo = (not allow_engine_running) and self.config.check_engine_off
        ident: EcuIdentity | None = None

        if target_size is None or target_size <= 0 or want_kernel:
            self._check_engine_off(
                allow_engine_running=allow_engine_running,
                check_passive=True,
                query_sid22=False,
            )
            ident = self.identify(abort_if_engine_running=enforce_koeo)
            if ident.in_bootloader:
                raise FlashSafetyViolationError(
                    "ECU is currently in low-ROM bootloader mode where SID 0x23 read is "
                    "unavailable; run recover_ecu() with a known-good backup image"
                )
            if target_size is None or target_size <= 0:
                if ident.rom_size <= 0:
                    raise FlashProtocolError(
                        "unable to auto-detect ECU ROM size via NHU\\xF9 tail signature"
                    )
                target_size = ident.rom_size
        else:
            self._check_engine_off(
                allow_engine_running=allow_engine_running,
                check_passive=True,
                query_sid22=True,
            )

        if want_kernel:
            from .eep_kernel_client import (  # noqa: PLC0415
                RamKernelUnavailableError,
                run_flash_kernel_read,
            )

            try:
                report = run_flash_kernel_read(
                    cast("HitachiCanFlasher", self),
                    rom_size=target_size,
                    ident=ident,
                    _engine_checked=True,
                    on_progress=on_progress,
                    cancel_check=cancel_check,
                    auto_reboot=True,
                    verify_reboot=self.config.verify_boot_after_reset,
                )
            except RamKernelUnavailableError as exc:
                log.warning(
                    "Fast 10 FA RAM-kernel ROM read unavailable (%s); falling back to "
                    "native 10 FB -> 0x23",
                    exc,
                )
                if exc.needs_reset_delay and self.config.post_reset_delay_s > 0:
                    self._sleep(self.config.post_reset_delay_s)
                self.transport.flush()
            else:
                return report.data

        return self.read_memory(
            0x00000000, target_size, on_progress=on_progress, cancel_check=cancel_check
        )

    def read_eeprom(
        self,
        *,
        base_address: int | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        allow_engine_running: bool = False,
    ) -> bytes:
        """Read full 4 KiB Serial EEPROM mirror via ``10 FB -> 0x23`` (async SPI FSM).

        Auto-selects ``0xFFFE0000`` on SH7058 (1 MiB) and ``0xFFF50000`` on
        SH7059 (1.5 MiB) when ``base_address`` is omitted.
        """
        enforce_koeo = (not allow_engine_running) and self.config.check_engine_off
        if base_address is None:
            self._check_engine_off(
                allow_engine_running=allow_engine_running,
                check_passive=True,
                query_sid22=False,
            )
            ident = self.identify(abort_if_engine_running=enforce_koeo)
            if ident.in_bootloader:
                raise FlashSafetyViolationError(
                    "ECU is currently in low-ROM bootloader mode where SID 0x23 EEPROM read "
                    "is unavailable"
                )
            base_address = (
                EEPROM_VIRTUAL_BASE_SH7059
                if (ident.rom_size >= 0x180000 or ident.mcu == "SH7059")
                else EEPROM_VIRTUAL_BASE_SH7058
            )
        else:
            self._check_engine_off(
                allow_engine_running=allow_engine_running,
                check_passive=True,
                query_sid22=True,
            )
        return self.read_memory(
            base_address,
            EEPROM_VIRTUAL_SIZE,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )

    # ------------------------------------------------------------------
    # Fast ~20-40 ms SUM16_B + code-region header probe for Cal-Only auto-detect
    # ------------------------------------------------------------------

    def probe_cal_only_eligible(
        self,
        target_image: bytes | bytearray,
        *,
        baseline_image: bytes | bytearray | None = None,
        rom_checksum_layout: object = None,
    ) -> bool:
        """Fail-closed ~20-40 ms ``10 FB -> SID 0x23`` probe for ``34 81`` Cal-Only eligibility.

        ``baseline_image`` is the previously opened/known base ROM image before
        user edits (not necessarily an unpatched stock ROM). When
        ``baseline_image is None``, this probe fails closed to ``False`` because
        a ``SUM16 B`` collision in ``[0x020000..end)`` (e.g., Map 2..5 tables or
        code edits) cannot be ruled out locally and could trigger ``P0605``.

        When ``baseline_image`` matches ``target_image`` across
        ``[0x020000..end)``, probes the live ECU at:
        - ``0x020000`` (16 B: ``SUM16 B`` + code base header),
        - ``0x008200`` (16 B: ``SUM16 A`` + calibration base header bytes ``+2..+15``),
        - dynamically scanned 16-byte aligned patch config blocks in
          ``target_image[0x020000:]`` (``MSCF`` 32 B, ``LTCF`` 32 B,
          ``MSPE``/``LCCF``/``RICF`` 16 B, capped at ``MAX_EXTRA_PATCH_PROBES``),
        - canonical MCU ``MSCF`` addresses (16 B each, deduplicated) to catch the
          reverse direction where the ECU has a patch installed and
          ``target_image`` is stock, and
        - optional ``rom_checksum_layout`` ``runtime32`` fields at ``>= 0x020000``.

        Returns ``True`` ONLY when ``baseline_image`` proves zero edits at
        ``>= 0x020000`` AND every probed ECU byte matches ``target_image``.
        Any mismatch or rejected probe fails closed to ``False`` (full ``34 82``).
        """
        raw = bytes(target_image)
        if not _baseline_matches_cal_only(raw, baseline_image):
            return False

        code_probes = _collect_cal_only_code_probes(raw, rom_checksum_layout)
        cal_hdr_probe_len = max(CODE_FINGERPRINT_PROBE_LEN, EMBEDDED_ROM_ID_BLOCK_END - CAL_START)
        total_bytes = sum(length for _addr, length, _label in code_probes) + cal_hdr_probe_len

        try:
            self.transport.flush()
            self._enter_session(SESSION_ENGINEERING, quiet=True)
            try:
                # Always probe 0x008200..0x00821A (SUM16 A + cal base header + embedded ROM ID).
                ecu_cal_hdr = self._read_mem_once(CAL_START, cal_hdr_probe_len)
                if ecu_cal_hdr[2:] != raw[CAL_START + 2 : CAL_START + cal_hdr_probe_len]:
                    log.info(
                        "Code-region probe mismatch at cal base header / embedded ROM ID "
                        "(0x%06X+2..+%d) -> selecting 34 82 Full Flash",
                        CAL_START,
                        cal_hdr_probe_len - 1,
                    )
                    return False

                for addr, length, label in code_probes:
                    ecu_bytes = self._read_mem_once(addr, length)
                    target_slice = raw[addr : addr + length]
                    if ecu_bytes != target_slice:
                        log.info(
                            "Code-region probe mismatch at %s (0x%06X, %d B) "
                            "-> selecting 34 82 Full Flash",
                            label,
                            addr,
                            length,
                        )
                        return False
            finally:
                with contextlib.suppress(FlashProtocolError, TransportError):
                    self._enter_session(SESSION_DEFAULT, quiet=True)
        except (FlashProtocolError, TransportError) as exc:
            log.warning(
                "Code-region probe unavailable (%s) -> selecting 34 82 Full Flash",
                exc,
            )
            return False

        log.info(
            "Fast code-region probe matched SUM16_B + %d region(s) (%d B) "
            "-> selecting fast 34 81 Cal-Only",
            len(code_probes),
            total_bytes,
        )
        return True

    def _verify_live_cal_only_match(
        self, raw: bytes, *, rom_checksum_layout: object = None
    ) -> None:
        """Fail-closed live ``10 FB -> 0x23`` check of cal header, ROM ID, and code probes."""
        code_probes = _collect_cal_only_code_probes(raw, rom_checksum_layout)
        cal_hdr_probe_len = max(CODE_FINGERPRINT_PROBE_LEN, EMBEDDED_ROM_ID_BLOCK_END - CAL_START)
        rom_id_slice_start = EMBEDDED_ROM_ID_START - CAL_START
        rom_id_slice_end = EMBEDDED_ROM_ID_BLOCK_END - CAL_START
        try:
            self.transport.flush()
            self._enter_session(SESSION_ENGINEERING, quiet=True)
            try:
                ecu_cal_hdr = self._read_mem_once(CAL_START, cal_hdr_probe_len)
                if (
                    ecu_cal_hdr[rom_id_slice_start:rom_id_slice_end]
                    != raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
                ):
                    raise FlashSafetyViolationError(
                        "live ECU embedded ROM ID [0x008204..0x008219] differs from target image; "
                        "calibration-only mode (34 81) cannot change ROM ID - "
                        "use full write (34 82)"
                    )
                if ecu_cal_hdr[2:] != raw[CAL_START + 2 : CAL_START + cal_hdr_probe_len]:
                    raise FlashSafetyViolationError(
                        "live ECU calibration header [0x008202..0x008219] differs from target "
                        "image; calibration-only mode (34 81) requires matching header - "
                        "use full write (34 82)"
                    )
                for addr, length, label in code_probes:
                    ecu_bytes = self._read_mem_once(addr, length)
                    if ecu_bytes != raw[addr : addr + length]:
                        raise FlashSafetyViolationError(
                            f"live ECU code region {label} "
                            f"[0x{addr:06X}..0x{addr + length - 1:06X}] differs from target image; "
                            "calibration-only mode (34 81) only writes [0x008200..0x01FFFF] - "
                            "use full write (34 82)"
                        )
            finally:
                with contextlib.suppress(FlashProtocolError, TransportError):
                    self._enter_session(SESSION_DEFAULT, quiet=True)
        except (FlashSafetyViolationError, TransportDisconnectedError):
            raise
        except (FlashProtocolError, TransportError) as exc:
            raise FlashSafetyViolationError(
                "unable to verify live ECU ROM ID and code region via 10 FB -> 0x23 before "
                f"calibration-only write ({exc}); use full write (34 82)"
            ) from exc
