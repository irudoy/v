"""Battery voltage, engine-off KOEO preflight, and ECU identification mixin for ``HitachiCanFlasher``."""

from __future__ import annotations

import math
import struct

from tools.hitachi_flasher.crypto import (
    FEISTEL_KEY_OFFSET,
    KNOWN_ROM_SIZES,
    SEC27_A_OFFSET,
    SEC27_FA_SLOT_OFFSET,
    SEC27_NERS_SLOT_OFFSETS,
    TAIL_MAGIC,
    TAIL_MAGIC_FROM_END,
)
from tools.hitachi_flasher.isotp import (
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)
from tools.hitachi_flasher.protocol_types import (
    BATTERY_VOLTAGE_SCALE,
    DID_BATTERY_VOLTAGE,
    DID_ENGINE_SPEED,
    ENGINE_SPEED_SCALE,
    NRC_REQUEST_OUT_OF_RANGE,
    NRC_SERVICE_NOT_SUPPORTED,
    SESSION_DEFAULT,
    SESSION_ENGINEERING,
    SESSION_EXTENDED,
    SID_READ_DID,
    SID_READ_MEM,
    STOCK_CAN_RPM_ID,
    STOCK_CAN_RPM_SCALE,
    EcuIdentity,
    EngineRunningError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    _decode_ascii_clean,
    _mcu_for_rom_size,
    log,
)


class _HitachiProbeMixin:
    """Voltage monitoring, KOEO engine-off safety checks, and ECU identification."""

    # ------------------------------------------------------------------
    # Battery voltage monitoring (external adapter or CAN SID 0x22 1103)
    # ------------------------------------------------------------------

    def _record_voltage(self, voltage: float | None, stage: str) -> float | None:
        if voltage is None:
            return None
        try:
            val = float(voltage)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(val) or val <= 0.0:
            return None
        val = round(val, 2)
        self.last_battery_voltage_v = val
        if self._on_voltage is not None:
            try:
                self._on_voltage(val, stage)
            except Exception:
                pass
        return val

    def _read_external_voltage(self) -> float | None:
        if self._voltage_reader is None:
            return None
        try:
            return self._voltage_reader()
        except Exception:
            return None

    def _read_battery_voltage_22(self) -> float | None:
        """Read ECU battery voltage via ``22 11 03`` in active ``10 C0`` session."""
        if not self._can_vbat_supported:
            return None
        try:
            resp = self._req(
                bytes(
                    (SID_READ_DID, (DID_BATTERY_VOLTAGE >> 8) & 0xFF, DID_BATTERY_VOLTAGE & 0xFF)
                ),
                context="22 11 03 (VBAT)",
            )
        except TransportDisconnectedError:
            raise
        except FlashNegativeResponseError as exc:
            # In low-ROM bootloader (NRC 0x11) or unsupported ECU, SID 0x22 1103 is absent.
            if exc.nrc in (NRC_SERVICE_NOT_SUPPORTED, NRC_REQUEST_OUT_OF_RANGE):
                return None
            return None
        except (FlashProtocolError, TransportError):
            return None
        if (
            len(resp) >= 4
            and resp[1] == ((DID_BATTERY_VOLTAGE >> 8) & 0xFF)
            and resp[2] == (DID_BATTERY_VOLTAGE & 0xFF)
        ):
            return round(resp[3] * BATTERY_VOLTAGE_SCALE, 2)
        return None

    def read_battery_voltage(self, *, stage: str = "probe") -> float | None:
        """Read ECU battery voltage from external adapter (if provided) or CAN ``10 C0 -> 22 11 03``."""
        ext = self._read_external_voltage()
        if ext is not None:
            return self._record_voltage(ext, stage)
        entered = False
        try:
            self._enter_session(SESSION_EXTENDED)
            entered = True
            v = self._read_battery_voltage_22()
        except TransportDisconnectedError:
            raise
        except (FlashProtocolError, TransportError):
            v = None
        finally:
            if entered:
                try:
                    self._enter_session(SESSION_DEFAULT)
                except (FlashProtocolError, TransportError):
                    pass
        return self._record_voltage(v, stage)

    def _sample_voltage_in_read_session(self, stage: str) -> float | None:
        """Sample VBAT during active ``10 FB`` read without aborting on unsupported DID."""
        ext = self._read_external_voltage()
        if ext is not None:
            return self._record_voltage(ext, stage)
        if not self._can_vbat_supported:
            return None
        v: float | None = None
        try:
            self._enter_session(SESSION_EXTENDED, quiet=True)
            v = self._read_battery_voltage_22()
            if v is None:
                self._can_vbat_supported = False
        except TransportDisconnectedError:
            raise
        except (FlashProtocolError, TransportError):
            pass
        finally:
            self._enter_session(SESSION_ENGINEERING, quiet=True)
        return self._record_voltage(v, stage)

    def _check_battery_voltage_for_write(self, voltage: float | None) -> None:
        if voltage is None:
            return
        min_v = self.config.min_battery_voltage_v
        max_v = self.config.max_battery_voltage_v
        if min_v is not None and voltage < min_v:
            log.error("VBAT check failed: %.2fV < min %.2fV", voltage, min_v)
            raise FlashSafetyViolationError(
                f"ECU battery voltage {voltage:.2f}V is below minimum safe write threshold {min_v:.2f}V "
                "(stabilize power supply before flashing)"
            )
        if max_v is not None and voltage > max_v:
            log.error("VBAT check failed: %.2fV > max %.2fV", voltage, max_v)
            raise FlashSafetyViolationError(
                f"ECU battery voltage {voltage:.2f}V exceeds maximum safe write threshold {max_v:.2f}V"
            )
        log.info("VBAT check passed: %.2fV", voltage)

    # ------------------------------------------------------------------
    # Engine-off (RPM == 0 / KOEO) preflight safety check
    # ------------------------------------------------------------------

    def _probe_passive_can_rpm(self) -> float | None:
        """Sniff raw CAN bus briefly for universal Nissan stock CAN ``0x180`` RPM frame."""
        sniff_s = max(0.0, float(self.config.engine_off_sniff_s))
        if sniff_s <= 0.0:
            return None

        sniff_fn = getattr(self.transport, "sniff_can_frame", None)
        if callable(sniff_fn):
            try:
                data = sniff_fn(STOCK_CAN_RPM_ID, sniff_s)
            except (TransportDisconnectedError, TransportError):
                raise
            except Exception:
                data = None
            if data is not None and len(data) >= 2:
                raw_rpm = (data[0] << 8) | data[1]
                if raw_rpm != 0xFFFF:
                    return round(raw_rpm * STOCK_CAN_RPM_SCALE, 1)
            return None

        bus = getattr(self.transport, "bus", None)
        recv_fn = getattr(bus, "recv", None)
        if not callable(recv_fn):
            return None

        # Flush stale queued frames before sniffing fresh 0x180 traffic so
        # pre-shutdown RPM > 0 frames in the OS/driver RX ring never falsely block KOEO.
        if getattr(bus, "supports_nonblocking_flush", True):
            flush_fn = getattr(self.transport, "flush", None)
            if callable(flush_fn):
                try:
                    flush_fn()
                except (TransportDisconnectedError, TransportError):
                    raise
                except Exception:
                    pass

        bus_sniff = getattr(bus, "sniff_can_frame", None)
        if callable(bus_sniff):
            try:
                data = bus_sniff(STOCK_CAN_RPM_ID, sniff_s)
            except (TransportDisconnectedError, TransportError):
                raise
            except Exception:
                data = None
            if data is not None and len(data) >= 2:
                raw_rpm = (data[0] << 8) | data[1]
                if raw_rpm != 0xFFFF:
                    return round(raw_rpm * STOCK_CAN_RPM_SCALE, 1)
            return None

        now = self._clock()
        deadline = now + sniff_s
        empty_reads = 0
        for _ in range(2048):
            rem = deadline - now
            if rem <= 0.0:
                break
            t_before = now
            try:
                frame = recv_fn(min(rem, 0.02))
            except (TransportDisconnectedError, TransportError):
                raise
            except Exception:
                return None
            now = self._clock()
            if frame is None:
                if now <= t_before:
                    break
                empty_reads += 1
                if empty_reads >= 4:
                    break
                continue
            empty_reads = 0
            if (
                getattr(frame, "arbitration_id", None) == STOCK_CAN_RPM_ID
                and not bool(getattr(frame, "is_extended_id", False))
                and len(getattr(frame, "data", b"")) >= 2
            ):
                fdata = frame.data
                raw_rpm = (fdata[0] << 8) | fdata[1]
                if raw_rpm != 0xFFFF:
                    return round(raw_rpm * STOCK_CAN_RPM_SCALE, 1)
        return None

    def _read_engine_speed_22(self) -> float | None:
        """Read ECU engine speed via ``22 12 01`` (12.5 RPM/LSB) in active ``10 C0`` session."""
        try:
            resp = self._req(
                bytes((SID_READ_DID, (DID_ENGINE_SPEED >> 8) & 0xFF, DID_ENGINE_SPEED & 0xFF)),
                context="22 12 01 (ENG SPEED)",
            )
        except TransportDisconnectedError:
            raise
        except FlashNegativeResponseError:
            return None
        except (FlashProtocolError, TransportError):
            return None
        if (
            len(resp) >= 5
            and resp[1] == ((DID_ENGINE_SPEED >> 8) & 0xFF)
            and resp[2] == (DID_ENGINE_SPEED & 0xFF)
        ):
            raw_rpm = (resp[3] << 8) | resp[4]
            return round(raw_rpm * ENGINE_SPEED_SCALE, 1)
        return None

    def read_engine_speed(self) -> float | None:
        """Read ECU engine speed via ``10 C0 -> 22 12 01 -> 10 81``."""
        entered = False
        try:
            self._enter_session(SESSION_EXTENDED, quiet=True)
            entered = True
            return self._read_engine_speed_22()
        except TransportDisconnectedError:
            raise
        except (FlashProtocolError, TransportError):
            return None
        finally:
            if entered:
                try:
                    self._enter_session(SESSION_DEFAULT, quiet=True)
                except (FlashProtocolError, TransportError):
                    pass

    def _check_engine_off(
        self,
        *,
        allow_engine_running: bool = False,
        ident: EcuIdentity | None = None,
        check_passive: bool = True,
        query_sid22: bool = True,
    ) -> None:
        """Fail-closed KOEO preflight: reject reading/flashing if RPM > 0 on CAN 0x180 or SID 0x22."""
        if allow_engine_running or not self.config.check_engine_off:
            return

        rpm_180 = self._probe_passive_can_rpm() if check_passive else None
        if rpm_180 is not None and rpm_180 > 0.0:
            msg = (
                f"Engine is running ({rpm_180:.0f} RPM). "
                "Stop the engine (KOEO) before reading or flashing."
            )
            log.error("Engine-off check failed (CAN 0x180): %s", msg)
            raise EngineRunningError(msg)

        rpm_22: float | None
        if ident is not None:
            rpm_22 = ident.engine_rpm
        elif query_sid22:
            rpm_22 = self.read_engine_speed()
        else:
            rpm_22 = None

        if rpm_22 is not None and rpm_22 > 0.0:
            msg = (
                f"Engine is running ({rpm_22:.0f} RPM). "
                "Stop the engine (KOEO) before reading or flashing."
            )
            log.error("Engine-off check failed (SID 0x22 1201): %s", msg)
            raise EngineRunningError(msg)

        if rpm_180 == 0.0 or rpm_22 == 0.0:
            log.info(
                "Engine-off check passed (RPM=0; can180=%s sid22=%s)",
                rpm_180,
                rpm_22,
            )
        else:
            log.debug("Engine-off check passed (bench/KOEO; no running RPM observed)")

    # ------------------------------------------------------------------
    # Identification (application + stuck-in-bootloader detection)
    # ------------------------------------------------------------------

    def _identify_once(self, *, abort_if_engine_running: bool = False) -> EcuIdentity:
        self.transport.flush()
        raw_21: dict[int, bytes] = {}
        part_number = ""
        cal_id = ""
        hw_id = ""

        # Enter 10 C0 if possible (accepted by both CAN App and low-ROM).
        # Note: in low-ROM, if the ECU was still in active 10 85 or 10 FA
        # session (e.g. after an interrupted write without power cycle), 10 C0
        # triggers a WDT reset (0x0000047A) immediately after 50 C0.
        entered_session = False
        try:
            self._enter_session(SESSION_EXTENDED)
            entered_session = True
        except FlashProtocolError:
            pass

        for lid in (0x10, 0x81, 0xFE, 0x83, 0xF1):
            val = self._read_21(lid)
            if val is not None:
                raw_21[lid] = val

        if 0x10 in raw_21:
            part_number = _decode_ascii_clean(raw_21[0x10])
        if 0xFE in raw_21:
            cal_id = _decode_ascii_clean(raw_21[0xFE][9:18]) or _decode_ascii_clean(raw_21[0xFE])
        elif 0x83 in raw_21:
            cal_id = _decode_ascii_clean(raw_21[0x83][:5])
        if 0xF1 in raw_21:
            hw_id = _decode_ascii_clean(raw_21[0xF1][5:15])

        # Read ECU battery voltage & engine speed while already in 10 C0 (zero extra session switch).
        vbat = self._read_external_voltage()
        if vbat is None and entered_session:
            vbat = self._read_battery_voltage_22()
        vbat = self._record_voltage(vbat, "ident")
        engine_rpm = self._read_engine_speed_22() if entered_session else None

        if abort_if_engine_running and engine_rpm is not None and engine_rpm > 0.0:
            if entered_session:
                try:
                    self._enter_session(SESSION_DEFAULT, quiet=True)
                except (FlashProtocolError, TransportError):
                    pass
            msg = (
                f"Engine is running ({engine_rpm:.0f} RPM). "
                "Stop the engine (KOEO) before reading or flashing."
            )
            log.error("Engine-off check failed during identify (SID 0x22 1201): %s", msg)
            raise EngineRunningError(msg)

        # Probe engineering session 10 FB + SID 0x23.
        # In low-ROM bootloader, 0x23 is NOT in the service table -> returns NRC 0x11.
        in_bootloader = False
        transport_broken = False
        rom_size = 0
        key32: int | None = None
        a_val: int | None = None
        c_fa: int | None = None
        c_ners: int | None = None

        try:
            self._enter_session(SESSION_ENGINEERING, quiet=True)
            entered_session = True
            key_bytes = self._read_mem_once(FEISTEL_KEY_OFFSET, 4)
            key32 = struct.unpack(">I", key_bytes)[0]
            a_val = struct.unpack(">H", self._read_mem_once(SEC27_A_OFFSET, 2))[0]
            c_fa = struct.unpack(">H", self._read_mem_once(SEC27_FA_SLOT_OFFSET, 2))[0]
            c_ners = 0xFFFF
            for off in SEC27_NERS_SLOT_OFFSETS:
                slot_val = struct.unpack(">H", self._read_mem_once(off, 2))[0]
                if slot_val == 0xFFFF:
                    break
                c_ners = slot_val

            for candidate_size in KNOWN_ROM_SIZES:
                probe_addr = candidate_size - TAIL_MAGIC_FROM_END
                try:
                    magic = self._read_mem_once(probe_addr, 4)
                except FlashNegativeResponseError:
                    continue
                if magic == TAIL_MAGIC:
                    rom_size = candidate_size
                    break
        except FlashNegativeResponseError as exc:
            if exc.sid == SID_READ_MEM and exc.nrc == NRC_SERVICE_NOT_SUPPORTED:
                in_bootloader = True
                # Extract `a` from 21 F1 response if present (bytes 22..23)
                if 0xF1 in raw_21 and len(raw_21[0xF1]) >= 24:
                    a_val = struct.unpack_from(">H", raw_21[0xF1], 22)[0]
            else:
                raise
        except TransportDisconnectedError:
            transport_broken = True
            raise
        finally:
            if entered_session and not in_bootloader and not transport_broken:
                try:
                    self._enter_session(SESSION_DEFAULT, quiet=True)
                except (FlashProtocolError, TransportError):
                    pass

        ident = EcuIdentity(
            part_number=part_number,
            cal_id=cal_id,
            hw_id=hw_id,
            mcu=_mcu_for_rom_size(rom_size),
            rom_size=rom_size,
            in_bootloader=in_bootloader,
            battery_voltage_v=vbat,
            engine_rpm=engine_rpm,
            key32_5fe0=key32,
            sec27_a_6f2e=a_val,
            sec27_c_fa=c_fa,
            sec27_c_ners=c_ners,
            raw_21=raw_21,
        )
        log.info(
            "Identify: rom_id=%s mcu=%s size=0x%X in_bootloader=%s vbat=%s rpm=%s key32=%s",
            ident.rom_id or "?",
            ident.mcu or "?",
            ident.rom_size,
            ident.in_bootloader,
            f"{vbat:.2f}V" if vbat is not None else "n/a",
            f"{engine_rpm:.0f}" if engine_rpm is not None else "n/a",
            f"0x{key32:08X}" if key32 is not None else "n/a",
        )
        return ident

    def identify(self, *, abort_if_engine_running: bool = False) -> EcuIdentity:
        """Probe ECU identity, ROM size, security words, and bootloader state.

        Handles the low-ROM silicon rule (``0x00004038`` / ``0x00004198``) where
        sending ``10 C0`` or ``10 FB`` while the ECU is still in an active
        ``10 85`` or ``10 FA`` programming session triggers a ~250 ms WDT reset:
        if the first probe hits a transient timeout mid-probe, waits
        ``post_reset_delay_s`` and retries once against the freshly reset ECU.

        When ``abort_if_engine_running=True``, checks ``22 12 01`` engine speed
        in ``10 C0`` and immediately returns to ``10 81`` and raises
        ``EngineRunningError`` before entering ``10 FB`` or issuing any
        ``SID 0x23`` reads.
        """
        attempts = max(2, int(self.config.post_reset_attempts))
        last_exc: TransportTimeoutError | None = None
        for attempt in range(attempts):
            try:
                return self._identify_once(abort_if_engine_running=abort_if_engine_running)
            except TransportTimeoutError as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                log.warning(
                    "Identify transient timeout (attempt %d/%d): %s", attempt + 1, attempts, exc
                )
                if self.config.post_reset_delay_s > 0:
                    self._sleep(self.config.post_reset_delay_s)
                self.transport.flush()
        assert last_exc is not None
        raise last_exc
