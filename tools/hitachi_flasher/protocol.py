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

from dataclasses import dataclass, field
import hashlib
import logging
import math
import os
from pathlib import Path
import struct
import tempfile
import time
from typing import Any, Callable, Literal

from tools.hitachi_flasher.crypto import (
    CAL_END,
    CAL_START,
    CODE_START,
    EMBEDDED_ROM_ID_BLOCK_END,
    EMBEDDED_ROM_ID_END,
    EMBEDDED_ROM_ID_START,
    FEISTEL_KEY_OFFSET,
    KNOWN_ROM_SIZES,
    LOW_ROM_END,
    LOW_ROM_IMMUTABLE_END,
    RAM_KERNEL_BASE,
    RAM_KERNEL_END,
    SEC27_A_OFFSET,
    SEC27_DEFAULT_C,
    SEC27_FA_SLOT_OFFSET,
    SEC27_NERS_SLOT_OFFSETS,
    TAIL_MAGIC,
    TAIL_MAGIC_FROM_END,
    TRANSFER_BLOCK_SIZE,
    append_crc16_f0b8,
    derive_key_27,
    extract_rom_security_params,
    feistel_encrypt,
    has_valid_boot_header_flags,
    has_valid_tail_magic,
    verify_dual_sum16,
    verify_ram_kernel_image,
)
from tools.hitachi_flasher.isotp import (
    PduTransport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)

SID_SESSION = 0x10
SID_READ_LOCAL_ID = 0x21
SID_READ_DID = 0x22
SID_READ_MEM = 0x23
SID_SECURITY = 0x27
SID_ROUTINE = 0x31
SID_DOWNLOAD = 0x34
SID_TESTER_PRESENT = 0x3E

DID_BATTERY_VOLTAGE = 0x1103  # Nissan CAN App BATTERY VOLT: 0.08 V / LSB (active in 10 C0)
BATTERY_VOLTAGE_SCALE = 0.08
DID_ENGINE_SPEED = 0x1201  # Nissan CAN App ENG SPEED: 12.5 RPM / LSB (u16 BE, active in 10 C0)
ENGINE_SPEED_SCALE = 12.5
STOCK_CAN_RPM_ID = 0x180  # Universal Nissan stock CAN engine speed frame: u16 BE [0..1] * 0.125 RPM
STOCK_CAN_RPM_SCALE = 0.125

CODE_FINGERPRINT_PROBE_LEN = 16
SH7058_CANONICAL_MSCF_ADDRS: tuple[int, ...] = (0x000D6800, 0x000E2800, 0x000FEC00)
SH7059_CANONICAL_MSCF_ADDRS: tuple[int, ...] = (0x00136000, 0x0013F000, 0x00166000)
PATCH_CONFIG_MAGICS: tuple[tuple[bytes, int, str], ...] = (
    (b"MSCF", 32, "MSCF"),
    (b"LTCF", 32, "LTCF"),
    (b"MSPE", 16, "MSPE"),
    (b"LCCF", 16, "LCCF"),
    (b"RICF", 16, "RICF"),
)
MAX_EXTRA_PATCH_PROBES = 8

log = logging.getLogger("hitachi_flasher.protocol")

SESSION_DEFAULT = 0x81
SESSION_NERS_PROG = 0x85
SESSION_EXTENDED = 0xC0
SESSION_RAM_KERNEL = 0xFA
SESSION_ENGINEERING = 0xFB

NRC_SERVICE_NOT_SUPPORTED = 0x11
NRC_SUBFUNCTION_NOT_SUPPORTED = 0x12
NRC_INCORRECT_LENGTH = 0x13
NRC_CONDITIONS_NOT_CORRECT = 0x22
NRC_ROUTINE_NOT_COMPLETE = 0x23
NRC_REQUEST_OUT_OF_RANGE = 0x31
NRC_SECURITY_ACCESS_DENIED = 0x33
NRC_INVALID_KEY = 0x35

MAX_READ_CHUNK_SIZE = 0x3F  # 63 bytes hard limit in CAN App 0x23 (0x000C8D50 / 0x00129570)
EEPROM_VIRTUAL_BASE_SH7058 = 0xFFFE0000  # SH7058 (1 MiB, 48 KiB RAM at 0xFFFF0000)
EEPROM_VIRTUAL_BASE_SH7059 = 0xFFF50000  # SH7059 (1.5 MiB, 96 KiB RAM at 0xFFFE8000)
EEPROM_VIRTUAL_BASE = EEPROM_VIRTUAL_BASE_SH7058
EEPROM_VIRTUAL_SIZE = 0x1000  # 4 KiB virtual mirror

WriteMode = Literal["full", "cal_only", "recovery"]
ProgressCallback = Callable[[int, int, str], None]
CancelCheck = Callable[[], bool]
ChecksumValidator = Callable[[bytes], None]
VoltageReader = Callable[[], float | None]
VoltageCallback = Callable[[float, str], None]


class FlashProtocolError(RuntimeError):
    """Base protocol failure during Hitachi CAN flashing."""


class FlashSafetyViolationError(FlashProtocolError):
    """Raised before erase/write when a fail-closed preflight safety check fails."""


class EngineRunningError(FlashSafetyViolationError):
    """Raised during KOEO preflight when engine RPM > 0 is detected."""


class FlashCancelledError(FlashProtocolError):
    """Raised when an operation is cancelled before the point of no return."""


class FlashNegativeResponseError(FlashProtocolError):
    """Raised when the ECU returns a KWP/UDS Negative Response (0x7F)."""

    def __init__(self, sid: int, nrc: int, raw: bytes, context: str = "") -> None:
        self.sid = sid
        self.nrc = nrc
        self.raw = raw
        prefix = f"{context}: " if context else ""
        super().__init__(
            f"{prefix}ECU negative response for SID 0x{sid:02X}: NRC 0x{nrc:02X} ({raw.hex()})"
        )


class FlashWriteInterruptedError(FlashProtocolError):
    """Raised when erase, write, or verify fails after flash contents may have been modified."""

    def __init__(
        self,
        message: str,
        *,
        phase: str,
        ecu_in_bootloader: bool = True,
        bytes_written: int = 0,
        last_address: int = 0,
    ) -> None:
        super().__init__(message)
        self.phase = phase
        self.ecu_in_bootloader = ecu_in_bootloader
        self.bytes_written = bytes_written
        self.last_address = last_address


@dataclass(frozen=True)
class HitachiFlasherConfig:
    """Timing, retry, and safety configuration for ``HitachiCanFlasher``."""

    request_timeout_s: float = 2.0
    read_chunk_size: int = MAX_READ_CHUNK_SIZE
    max_read_retries: int = 4
    eeprom_poll_interval_s: float = 0.05
    eeprom_chunk_timeout_s: float = 5.0
    max_block_retries: int = 4
    erase_poll_interval_s: float = 0.30
    erase_timeout_s: float = 45.0
    max_erase_poll_timeouts: int = 3
    verify_poll_interval_s: float = 0.25
    verify_timeout_s: float = 15.0
    max_verify_poll_timeouts: int = 3
    post_reset_delay_s: float = 0.50
    post_reset_attempts: int = 4
    write_history_log: bool = True
    verify_boot_after_reset: bool = True
    ram_kernel_chunk_size: int = 0x80
    default_sec27_c: int = SEC27_DEFAULT_C
    min_battery_voltage_v: float | None = 11.0  # ECU silicon 27 81 floor is ~10.48 V (0x83 * 0.08)
    max_battery_voltage_v: float | None = 15.5
    warn_battery_voltage_v: float = 11.8
    voltage_poll_interval_s: float = 10.0  # periodic VBAT poll during long read/write (0 disables)
    check_engine_off: bool = True  # fail-closed KOEO (RPM == 0) check before read/write/kernel
    engine_off_sniff_s: float = 0.10  # passive CAN 0x180 sniff window (0 disables passive sniff)
    fast_read_ram_kernel: bool = True  # use 10 FA RAM-kernel ISO-TP MF read (fallback to 10 FB -> 0x23 if rejected)


@dataclass(frozen=True)
class EcuIdentity:
    """Probed ECU identity, memory geometry, and low-ROM security parameters."""

    part_number: str = ""
    cal_id: str = ""
    hw_id: str = ""
    mcu: str = ""
    rom_size: int = 0
    in_bootloader: bool = False
    battery_voltage_v: float | None = None
    engine_rpm: float | None = None
    key32_5fe0: int | None = None
    sec27_a_6f2e: int | None = None
    sec27_c_fa: int | None = None
    sec27_c_ners: int | None = None
    raw_21: dict[int, bytes] = field(default_factory=dict)

    @property
    def rom_id(self) -> str:
        # 21 10 returns e.g. "11ME3B00000" -> strip leading "1" + trailing "00000" if standard
        pn = self.part_number.strip()
        if len(pn) >= 6 and pn.startswith("1") and pn[6:].strip("0") == "":
            return pn[1:6]
        return pn or self.cal_id


@dataclass(frozen=True)
class FlashWriteReport:
    """Structured summary returned after ``write_rom``, ``write_calibrations``, or ``recover_ecu``."""

    ok: bool
    mode: WriteMode
    bytes_written: int
    blocks_written: int
    block_retries: int
    erase_polls: int
    sha256: str
    verified_sum16: bool
    wrote_history_log: bool
    rebooted: bool
    post_reset_identity: EcuIdentity | None = None
    battery_voltage_start_v: float | None = None
    battery_voltage_min_v: float | None = None
    battery_voltage_end_v: float | None = None
    detail: str = ""


def _mcu_for_rom_size(rom_size: int) -> str:
    if rom_size == 0x080000:
        return "SH7055"
    if rom_size == 0x100000:
        return "SH7058"
    if rom_size in (0x140000, 0x180000):
        return "SH7059"
    return ""


def _decode_ascii_clean(raw: bytes) -> str:
    return "".join(chr(b) for b in raw if 32 <= b < 127).strip()


def _fsync_dir(directory: Path) -> None:
    if not hasattr(os, "O_RDONLY"):
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        dir_fd = os.open(str(directory), flags)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            pass


def save_atomic_backup(
    data: bytes | bytearray,
    dest: Path,
    *,
    overwrite: bool = True,
) -> tuple[Path, str]:
    """Atomically write ``data`` to ``dest``, fsync file and directory, and verify SHA-256 on read-back.

    When ``overwrite=False``, refuses to overwrite an existing file or symlink
    (raises ``FileExistsError``).
    """
    payload = bytes(data)
    expected_sha = hashlib.sha256(payload).hexdigest()
    target = Path(dest)
    if not overwrite and (target.exists() or target.is_symlink()):
        raise FileExistsError(f"backup destination already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    fd_owned = True
    try:
        handle_ctx = os.fdopen(fd, "wb")
        fd_owned = False
        with handle_ctx as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(tmp_path, target)
        else:
            try:
                os.link(tmp_path, target)
            except FileExistsError:
                raise
            except OSError:
                ex_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
                ex_fd = os.open(str(target), ex_flags, 0o600)
                ex_owned = True
                try:
                    ex_ctx = os.fdopen(ex_fd, "wb")
                    ex_owned = False
                    with ex_ctx as efh:
                        efh.write(payload)
                        efh.flush()
                        os.fsync(efh.fileno())
                except BaseException:
                    if ex_owned:
                        try:
                            os.close(ex_fd)
                        except OSError:
                            pass
                    target.unlink(missing_ok=True)
                    raise
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        _fsync_dir(target.parent)
    except BaseException:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual_sha != expected_sha:
        raise FlashSafetyViolationError(
            f"backup SHA-256 verification failed for {target}: {actual_sha} != {expected_sha}"
        )
    return target, actual_sha


def validate_write_image(
    image: bytes | bytearray,
    *,
    expected_size: int | None = None,
    mode: WriteMode = "full",
    reference_image: bytes | bytearray | None = None,
    extra_checksum_validator: ChecksumValidator | None = None,
) -> tuple[str, int, int, int]:
    """Fail-closed validation of a candidate ROM image before any erase or write.

    Returns ``(sha256_hex, key32_5fe0, sec27_a_6f2e, sec27_c_ners)``.
    """
    raw = bytes(image)
    if len(raw) not in KNOWN_ROM_SIZES:
        allowed = ", ".join(f"0x{s:X}" for s in KNOWN_ROM_SIZES)
        raise FlashSafetyViolationError(
            f"unsupported ROM image size 0x{len(raw):X} (expected one of {allowed})"
        )
    if expected_size is not None and expected_size > 0 and len(raw) != expected_size:
        raise FlashSafetyViolationError(
            f"image size 0x{len(raw):X} does not match expected ECU ROM size 0x{expected_size:X}"
        )

    if not has_valid_boot_header_flags(raw):
        b0 = raw[0x8000] if len(raw) > 0x8000 else 0xFF
        b1 = raw[0x8080] if len(raw) > 0x8080 else 0xFF
        raise FlashSafetyViolationError(
            f"ROM low-ROM boot header flags invalid (0x8000=0x{b0:02X}, 0x8080=0x{b1:02X}); "
            "image does not look like a valid Hitachi SH7058/SH7059 ROM"
        )

    if not has_valid_tail_magic(raw):
        off = len(raw) - TAIL_MAGIC_FROM_END
        actual = raw[off : off + 4].hex() if len(raw) >= TAIL_MAGIC_FROM_END + 4 else ""
        raise FlashSafetyViolationError(
            f"ROM tail magic NHU\\xF9 (4e4855f9) missing at 0x{off:06X} (got {actual!r}); "
            "flashing this image would prevent application boot"
        )

    sum16 = verify_dual_sum16(raw)
    if not sum16.ok:
        raise FlashSafetyViolationError(
            f"ROM dual-SUM16 invalid (cal 0x8200 stored=0x{sum16.cal_stored:04X} "
            f"calc=0x{sum16.cal_calculated:04X}; code 0x20000 stored=0x{sum16.code_stored:04X} "
            f"calc=0x{sum16.code_calculated:04X}); low-ROM 31 82 would reject this image"
        )

    if extra_checksum_validator is not None:
        extra_checksum_validator(raw)

    if mode == "cal_only" and reference_image is None:
        raise FlashSafetyViolationError(
            "calibration-only mode (34 81) requires reference_image to verify "
            "low-ROM, embedded ROM ID [0x008204..0x008219], and code region [0x020000..end]"
        )

    if reference_image is not None:
        ref = bytes(reference_image)
        if len(ref) < LOW_ROM_END:
            raise FlashSafetyViolationError("reference image shorter than low-ROM boundary 0x8200")
        if raw[:LOW_ROM_IMMUTABLE_END] != ref[:LOW_ROM_IMMUTABLE_END]:
            raise FlashSafetyViolationError(
                "target image differs from ECU/reference immutable low-ROM [0x0000..0x6FFF]; "
                "low-ROM is never erased by 34 81/82 and mismatch indicates wrong ROM family or corrupted header"
            )
        if mode == "cal_only":
            if len(ref) != len(raw):
                raise FlashSafetyViolationError(
                    f"calibration-only write requires reference size match (ref=0x{len(ref):X}, target=0x{len(raw):X})"
                )
            if (
                raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
                != ref[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
            ):
                raise FlashSafetyViolationError(
                    "target image embedded ROM ID block [0x008204..0x008219] differs from reference image; "
                    "calibration-only mode (34 81) cannot change ROM ID - use full write (34 82)"
                )
            if raw[CAL_END:] != ref[CAL_END:]:
                raise FlashSafetyViolationError(
                    "target image modifies bytes at or above 0x020000; "
                    "calibration-only mode (34 81) only writes [0x008200..0x01FFFF] - use full write (34 82)"
                )

    key32, a_val, _c_fa, c_ners = extract_rom_security_params(raw)
    return hashlib.sha256(raw).hexdigest(), key32, a_val, c_ners


class HitachiCanFlasher:
    """High-level native CAN flasher for Hitachi SH7058 and SH7059 ECUs."""

    def __init__(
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
        self._can_vbat_supported: bool = True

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
                f"{context}: unexpected response SID 0x{resp[0]:02X} (expected 0x{expected_sid:02X}): {resp.hex()}"
            )
        return resp

    def _enter_session(self, session: int, *, quiet: bool = False) -> None:
        resp = self._req(bytes((SID_SESSION, session & 0xFF)), context=f"10 {session:02X}")
        if len(resp) < 2 or resp[1] != (session & 0xFF):
            raise FlashProtocolError(
                f"10 {session:02X}: unexpected session echo: {resp.hex()}"
            )
        if not quiet and session in (SESSION_NERS_PROG, SESSION_RAM_KERNEL, SESSION_ENGINEERING, SESSION_DEFAULT):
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
            raise ValueError(f"SID 0x23 chunk length must be in 1..{MAX_READ_CHUNK_SIZE}, got {length}")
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
            raise FlashProtocolError(
                f"{ctx}: short/mismatched response length {len(data)}"
            )
        return data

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
                bytes((SID_READ_DID, (DID_BATTERY_VOLTAGE >> 8) & 0xFF, DID_BATTERY_VOLTAGE & 0xFF)),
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
                log.warning("Identify transient timeout (attempt %d/%d): %s", attempt + 1, attempts, exc)
                if self.config.post_reset_delay_s > 0:
                    self._sleep(self.config.post_reset_delay_s)
                self.transport.flush()
        assert last_exc is not None
        raise last_exc

    # ------------------------------------------------------------------
    # Memory / ROM / EEPROM read (10 FB -> SID 0x23, no RAM kernel)
    # ------------------------------------------------------------------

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
        log.info("Starting memory read: 0x%08X..0x%08X (%d B, chunk=%d)", start_address, start_address + length, length, chunk_max)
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
        try:
            while done < length:
                if cancel_check is not None and cancel_check():
                    raise FlashCancelledError(f"read cancelled at 0x{start_address + done:08X}")
                if vbat_interval > 0.0 and (self._clock() - last_vbat_poll) >= vbat_interval:
                    self._sample_voltage_in_read_session("read")
                    last_vbat_poll = self._clock()
                step = min(chunk_max, length - done)
                addr = start_address + done
                chunk: bytes | None = None
                last_exc: Exception | None = None
                for attempt in range(self.config.max_read_retries + 1):
                    try:
                        chunk = self._read_mem_once(addr, step)
                        break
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
                        read_retries += 1
                        log.warning(
                            "Read retry %d/%d at 0x%08X: %s",
                            attempt + 1,
                            self.config.max_read_retries,
                            addr,
                            exc,
                        )
                        self.transport.flush()
                        try:
                            self._enter_session(SESSION_ENGINEERING, quiet=True)
                        except (FlashProtocolError, TransportError):
                            pass
                if chunk is None:
                    log.error("Memory read failed at 0x%08X: %s", addr, last_exc)
                    raise FlashProtocolError(
                        f"read failed at 0x{addr:08X} after {self.config.max_read_retries + 1} attempts: {last_exc}"
                    ) from last_exc
                log.debug("Read 0x%08X [%d B]", addr, step)
                out[done : done + step] = chunk
                done += step
                if on_progress is not None:
                    on_progress(done, length, f"Reading 0x{addr:08X}")
        finally:
            try:
                self._enter_session(SESSION_DEFAULT)
            except (FlashProtocolError, TransportError):
                pass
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
                    "ECU is currently in low-ROM bootloader mode where SID 0x23 read is unavailable; "
                    "run recover_ecu() with a known-good backup image"
                )
            if target_size is None or target_size <= 0:
                if ident.rom_size <= 0:
                    raise FlashProtocolError("unable to auto-detect ECU ROM size via NHU\\xF9 tail signature")
                target_size = ident.rom_size
        else:
            self._check_engine_off(
                allow_engine_running=allow_engine_running,
                check_passive=True,
                query_sid22=True,
            )

        if want_kernel:
            from tools.hitachi_flasher.eep_kernel_client import (
                RamKernelUnavailableError,
                run_flash_kernel_read,
            )

            try:
                report = run_flash_kernel_read(
                    self,
                    rom_size=target_size,
                    ident=ident,
                    _engine_checked=True,
                    on_progress=on_progress,
                    cancel_check=cancel_check,
                    auto_reboot=True,
                    verify_reboot=self.config.verify_boot_after_reset,
                )
                return report.data
            except RamKernelUnavailableError as exc:
                log.warning(
                    "Fast 10 FA RAM-kernel ROM read unavailable (%s); falling back to native 10 FB -> 0x23",
                    exc,
                )
                if exc.needs_reset_delay and self.config.post_reset_delay_s > 0:
                    self._sleep(self.config.post_reset_delay_s)
                self.transport.flush()

        return self.read_memory(0x00000000, target_size, on_progress=on_progress, cancel_check=cancel_check)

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
                    "ECU is currently in low-ROM bootloader mode where SID 0x23 EEPROM read is unavailable"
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
        rom_checksum_layout: Any = None,
    ) -> bool:
        """Fail-closed ~20-40 ms ``10 FB -> SID 0x23`` code-region probe for ``34 81`` Cal-Only eligibility.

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
          ``target_image[0x020000:]`` (``MSCF`` 32 B, ``LTCF`` 32 B, ``MSPE``/``LCCF``/``RICF`` 16 B,
          capped at ``MAX_EXTRA_PATCH_PROBES``),
        - canonical MCU ``MSCF`` addresses (16 B each, deduplicated) to catch the
          reverse direction where the ECU has a patch installed and
          ``target_image`` is stock, and
        - optional ``rom_checksum_layout`` ``runtime32`` fields at ``>= 0x020000``.

        Returns ``True`` ONLY when ``baseline_image`` proves zero edits at
        ``>= 0x020000`` AND every probed ECU byte matches ``target_image``.
        Any mismatch or rejected probe fails closed to ``False`` (full ``34 82``).
        """
        raw = bytes(target_image)
        if len(raw) not in KNOWN_ROM_SIZES:
            log.info(
                "Code-region probe skipped (unsupported size 0x%X) -> selecting 34 82 Full Flash",
                len(raw),
            )
            return False

        if baseline_image is None:
            log.info(
                "Code-region probe skipped (baseline_image is None; cannot prove [0x020000..end) unmodified) "
                "-> selecting 34 82 Full Flash"
            )
            return False

        base = bytes(baseline_image)
        if len(base) != len(raw) or base[CAL_END:] != raw[CAL_END:]:
            log.info(
                "Code-region probe mismatch (baseline_image differs at >= 0x020000) "
                "-> selecting 34 82 Full Flash"
            )
            return False
        if base[:LOW_ROM_IMMUTABLE_END] != raw[:LOW_ROM_IMMUTABLE_END]:
            log.info(
                "Code-region probe mismatch (baseline_image differs in low-ROM < 0x007000) "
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

        code_probes: list[tuple[int, int, str]] = [
            (CODE_START, CODE_FINGERPRINT_PROBE_LEN, "SUM16_B+code_head"),
        ]

        def _is_covered(addr: int, length: int, regions: list[tuple[int, int, str]]) -> bool:
            return any(p_addr <= addr and addr + length <= p_addr + p_len for p_addr, p_len, _ in regions)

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
                        and not _is_covered(idx, eff_len, code_probes)
                        and not _is_covered(idx, eff_len, scanned_probes)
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
            if addr + CODE_FINGERPRINT_PROBE_LEN <= len(raw) and not _is_covered(
                addr, CODE_FINGERPRINT_PROBE_LEN, code_probes
            ):
                code_probes.append((addr, CODE_FINGERPRINT_PROBE_LEN, f"MSCF_canon@0x{addr:06X}"))

        # Include code-region runtime32 checksum fields (>= CAL_END) from rom_checksum_layout.
        if rom_checksum_layout is not None:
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
                        and not _is_covered(addr, 4, code_probes)
                    ):
                        code_probes.append((addr, 4, field_label))

        cal_hdr_probe_len = max(
            CODE_FINGERPRINT_PROBE_LEN, EMBEDDED_ROM_ID_BLOCK_END - CAL_START
        )
        total_bytes = sum(length for _addr, length, _label in code_probes) + cal_hdr_probe_len

        entered = False
        try:
            self.transport.flush()
            self._enter_session(SESSION_ENGINEERING, quiet=True)
            entered = True

            # Always probe 0x008200..0x00821A (SUM16 A + calibration base header + dual embedded ROM ID).
            ecu_cal_hdr = self._read_mem_once(CAL_START, cal_hdr_probe_len)
            if ecu_cal_hdr[2:] != raw[CAL_START + 2 : CAL_START + cal_hdr_probe_len]:
                log.info(
                    "Code-region probe mismatch at cal base header / embedded ROM ID (0x%06X+2..+%d) "
                    "-> selecting 34 82 Full Flash",
                    CAL_START,
                    cal_hdr_probe_len - 1,
                )
                return False

            for addr, length, label in code_probes:
                ecu_bytes = self._read_mem_once(addr, length)
                target_slice = raw[addr : addr + length]
                if ecu_bytes != target_slice:
                    log.info(
                        "Code-region probe mismatch at %s (0x%06X, %d B) -> selecting 34 82 Full Flash",
                        label,
                        addr,
                        length,
                    )
                    return False
        except (FlashProtocolError, TransportError) as exc:
            log.warning(
                "Code-region probe unavailable (%s) -> selecting 34 82 Full Flash",
                exc,
            )
            return False
        finally:
            if entered:
                try:
                    self._enter_session(SESSION_DEFAULT, quiet=True)
                except (FlashProtocolError, TransportError):
                    pass

        log.info(
            "Fast code-region probe matched SUM16_B + %d region(s) (%d B) -> selecting fast 34 81 Cal-Only",
            len(code_probes),
            total_bytes,
        )
        return True

    # ------------------------------------------------------------------
    # Low-ROM NERS Write (34 82 full / 34 81 cal-only) & Recovery
    # ------------------------------------------------------------------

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
            raise FlashProtocolError(
                f"27 {key_sub:02X}: unexpected key response {key_resp.hex()}"
            )
        log.info("SecurityAccess 27 %02X/%02X unlocked (a=0x%04X c=0x%04X)", seed_sub, key_sub, a_val, eff_c)

    def _erase_flash(
        self,
        *,
        cal_only: bool,
        on_progress: ProgressCallback | None = None,
    ) -> int:
        erase_sub = 0x81 if cal_only else 0x82
        log.info("Starting flash erase: 31 81 %02X (%s)", erase_sub, "Cal-Only" if cal_only else "Full")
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
            return 0
        if start_resp[2] != 0x01:
            raise FlashWriteInterruptedError(
                f"31 81 erase rejected with status 0x{start_resp[2]:02X}",
                phase="erase",
            )

        deadline = self._clock() + self.config.erase_timeout_s
        polls = 0
        consecutive_timeouts = 0
        while True:
            if self._clock() >= deadline:
                raise FlashWriteInterruptedError(
                    f"erase polling timed out after {self.config.erase_timeout_s:.1f}s ({polls} polls)",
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
                log.warning("Erase poll timeout (%d/%d): %s", consecutive_timeouts, self.config.max_erase_poll_timeouts, exc)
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
                return polls
            if self._voltage_reader is not None:
                self._record_voltage(self._read_external_voltage(), "erase")
            if status != 0x01:
                raise FlashWriteInterruptedError(
                    f"flash erase failed with status 0x{status:02X}",
                    phase="erase",
                )

    def _transfer_ners_blocks(
        self,
        image: bytes,
        *,
        start_addr: int,
        end_addr: int,
        subfunc: int,
        key32: int,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[int, int]:
        total_bytes = end_addr - start_addr
        bytes_written = 0
        blocks_written = 0
        total_retries = 0
        log.info(
            "Starting flash transfer: 34 %02X (%s) 0x%06X..0x%06X (%d B, %d blocks)",
            subfunc,
            "Cal-Only" if subfunc == 0x81 else "Full",
            start_addr,
            end_addr,
            total_bytes,
            total_bytes // TRANSFER_BLOCK_SIZE,
        )
        vbat_interval = max(0.0, float(self.config.voltage_poll_interval_s))
        last_vbat_poll = self._clock()

        for addr in range(start_addr, end_addr, TRANSFER_BLOCK_SIZE):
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
            enc = feistel_encrypt(chunk, key32)
            header = bytes(
                (
                    SID_DOWNLOAD,
                    subfunc,
                    (addr >> 16) & 0xFF,
                    (addr >> 8) & 0xFF,
                    addr & 0xFF,
                    TRANSFER_BLOCK_SIZE,
                )
            )
            pdu = append_crc16_f0b8(header + enc)

            block_ok = False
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
                    total_retries += 1
                    log.warning("Block write retry %d at 0x%06X: %s", attempt + 1, addr, exc)
                    self.transport.flush()
                    # Re-sending the exact same address is idempotent in low-ROM (0x000017C6).
                    continue

                if len(resp) >= 2 and resp[1] == 0x02:
                    block_ok = True
                    break
                if len(resp) >= 2 and resp[1] == 0x0A:
                    # CRC mismatch on wire -> safe to retry the exact same block.
                    last_err = FlashProtocolError(f"ECU reported CRC error (74 0A) at 0x{addr:06X}")
                    if attempt >= self.config.max_block_retries:
                        break
                    total_retries += 1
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

            if not block_ok:
                raise FlashWriteInterruptedError(
                    f"block write at 0x{addr:06X} failed after {self.config.max_block_retries + 1} attempts: {last_err}",
                    phase="write",
                    bytes_written=bytes_written,
                    last_address=addr,
                ) from last_err

            bytes_written += TRANSFER_BLOCK_SIZE
            blocks_written += 1
            log.debug("Wrote block 0x%06X (%d/%d B)", addr, bytes_written, total_bytes)
            if on_progress is not None:
                on_progress(bytes_written, total_bytes, f"Writing 0x{addr:06X}")

        log.info(
            "Flash transfer complete: 34 %02X (%d blocks, %d B, %d retries)",
            subfunc,
            blocks_written,
            bytes_written,
            total_retries,
        )
        return blocks_written, total_retries

    def _verify_sum16_routine(self, *, bytes_written: int) -> None:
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
            return
        if resp[2] != 0x01:
            raise FlashWriteInterruptedError(
                f"ECU checksum verification 31 82 failed immediately with status 0x{resp[2]:02X}",
                phase="verify",
                bytes_written=bytes_written,
            )

        deadline = self._clock() + self.config.verify_timeout_s
        consecutive_timeouts = 0
        while True:
            if self._clock() >= deadline:
                raise FlashWriteInterruptedError(
                    f"31 82 checksum verification timed out after {self.config.verify_timeout_s:.1f}s",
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

            if len(poll) < 3 or poll[1] != 0x82:
                raise FlashWriteInterruptedError(
                    f"malformed 31 82 01 poll response: {poll.hex()}",
                    phase="verify",
                    bytes_written=bytes_written,
                )
            st = poll[2]
            if st == 0x02:
                log.info("ECU 31 82 dual-SUM16 verified")
                return
            if st == 0x01:
                continue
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

    def _write_history_noop(self, *, bytes_written: int) -> bool:
        if not self.config.write_history_log:
            return False
        pdu = append_crc16_f0b8(bytes((SID_DOWNLOAD, 0x83, 0x00, 0x00, 0x00, 0x30)) + (b"\xFF" * 48))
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
            f"34 83 history write failed after {self.config.max_block_retries + 1} attempts: {last_err}",
            phase="finalize",
            bytes_written=bytes_written,
        ) from last_err

    def _program_ners(
        self,
        image: bytes | bytearray,
        *,
        mode: WriteMode,
        reference_image: bytes | bytearray | None = None,
        extra_checksum_validator: ChecksumValidator | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        allow_engine_running: bool = False,
        _engine_checked: bool = False,
        _ident: EcuIdentity | None = None,
    ) -> FlashWriteReport:
        raw = bytes(image)
        if cancel_check is not None and cancel_check():
            raise FlashCancelledError("write cancelled before preflight")

        # Validate target image locally before touching the CAN bus.
        sha256_hex, img_key32, img_a, img_c_ners = validate_write_image(
            raw,
            expected_size=None,
            mode=mode,
            reference_image=reference_image,
            extra_checksum_validator=extra_checksum_validator,
        )

        enforce_koeo = (not allow_engine_running) and self.config.check_engine_off
        if not _engine_checked:
            # Check passive CAN 0x180 ONCE before identify() so transport.flush() cannot drain a live RPM frame.
            self._check_engine_off(
                allow_engine_running=allow_engine_running,
                check_passive=True,
                query_sid22=False,
            )

        # Probe current ECU state (application vs already stuck in low-ROM),
        # aborting right after 22 12 01 before 10 FB / SID 0x23 if RPM > 0.
        ident = (
            _ident
            if _ident is not None
            else self.identify(abort_if_engine_running=enforce_koeo and not _engine_checked)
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
                f"image size 0x{len(raw):X} does not match expected ECU ROM size 0x{ident.rom_size:X}"
            )

        v_start = ident.battery_voltage_v
        if v_start is None:
            v_start = self._record_voltage(self._read_external_voltage(), "preflight")
        self._check_battery_voltage_for_write(v_start)
        v_min: float | None = v_start

        def _track_min_v(v: float | None) -> None:
            nonlocal v_min
            if v is not None and (v_min is None or v < v_min):
                v_min = v

        # Cross-check security parameters against live ECU when available.
        if ident.key32_5fe0 is not None and ident.key32_5fe0 != img_key32:
            raise FlashSafetyViolationError(
                f"target image Feistel key 0x{img_key32:08X} does not match ECU low-ROM key "
                f"0x{ident.key32_5fe0:08X}; refusing to flash mismatched low-ROM image"
            )
        key32 = ident.key32_5fe0 if ident.key32_5fe0 is not None else img_key32
        a_val = ident.sec27_a_6f2e if ident.sec27_a_6f2e is not None else img_a
        c_val = ident.sec27_c_ners if ident.sec27_c_ners is not None else img_c_ners

        if cancel_check is not None and cancel_check():
            raise FlashCancelledError("write cancelled after preflight")

        # Enter programming session 10 85 and unlock 27 81 / 27 82.
        # Still BEFORE point of no return (flash is untouched if 27 81 fails NRC 0x22,
        # 27 82 fails NRC 0x35, or 31 81 rejects before starting erase).
        self.transport.flush()
        self._enter_session(SESSION_NERS_PROG)
        try:
            self._unlock_security(seed_sub=0x81, key_sub=0x82, a_val=a_val, c_val=c_val)
        except Exception as exc:
            if not isinstance(exc, TransportDisconnectedError):
                try:
                    self._enter_session(SESSION_DEFAULT)
                except (FlashProtocolError, TransportError):
                    pass
            raise

        if cancel_check is not None and cancel_check():
            # Cleanly exit bootloader via WDT reset without erasing flash.
            try:
                self._enter_session(SESSION_DEFAULT)
            except (FlashProtocolError, TransportError):
                pass
            raise FlashCancelledError("write cancelled after security unlock (before erase)")

        cal_only = mode == "cal_only"
        start_addr = CAL_START
        end_addr = CAL_END if cal_only else len(raw)
        subfunc = 0x81 if cal_only else 0x82

        orig_on_voltage = self._on_voltage

        def _wrapped_on_voltage(v: float, stage: str) -> None:
            _track_min_v(v)
            if orig_on_voltage is not None:
                orig_on_voltage(v, stage)

        self._on_voltage = _wrapped_on_voltage
        try:
            # Point of no return: erase -> program -> verify -> optional 34 83 -> 10 81 reboot.
            try:
                erase_polls = self._erase_flash(cal_only=cal_only, on_progress=on_progress)
            except FlashNegativeResponseError:
                # Pre-erase NRC rejection means flash was not modified; exit low-ROM cleanly.
                try:
                    self._enter_session(SESSION_DEFAULT)
                except (FlashProtocolError, TransportError):
                    pass
                raise
            blocks_written, retries = self._transfer_ners_blocks(
                raw,
                start_addr=start_addr,
                end_addr=end_addr,
                subfunc=subfunc,
                key32=key32,
                on_progress=on_progress,
            )
            bytes_written = blocks_written * TRANSFER_BLOCK_SIZE
            self._verify_sum16_routine(bytes_written=bytes_written)
            wrote_history = self._write_history_noop(bytes_written=bytes_written)

            # Reboot ECU out of low-ROM bootloader.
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

            post_ident: EcuIdentity | None = None
            if self.config.verify_boot_after_reset:
                attempts = max(1, int(self.config.post_reset_attempts))
                last_post_err: Exception | None = None
                for attempt in range(attempts):
                    try:
                        post_ident = self._identify_once()
                        break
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
                if post_ident is None:
                    raise FlashWriteInterruptedError(
                        f"ECU did not respond after 10 81 reset ({attempts} attempts): {last_post_err}",
                        phase="post_reset",
                        ecu_in_bootloader=False,
                        bytes_written=bytes_written,
                    ) from last_post_err
                if post_ident.in_bootloader:
                    raise FlashWriteInterruptedError(
                        "ECU remained in low-ROM bootloader after 10 81 reset; application did not boot",
                        phase="post_reset",
                        ecu_in_bootloader=True,
                        bytes_written=bytes_written,
                    )
        finally:
            self._on_voltage = orig_on_voltage

        v_end = (
            post_ident.battery_voltage_v
            if post_ident is not None and post_ident.battery_voltage_v is not None
            else self._record_voltage(self._read_external_voltage(), "post_reset")
        )
        _track_min_v(v_end)
        vbat_suffix = ""
        if v_start is not None and v_end is not None:
            v_str = f"{v_start:.2f}V" if v_end == v_start else f"{v_start:.2f}V->{v_end:.2f}V"
            if v_min is not None and v_min < min(v_start, v_end):
                v_str += f" min={v_min:.2f}V"
            vbat_suffix = f", vbat={v_str}"
        elif v_start is not None:
            v_str = f"{v_start:.2f}V"
            if v_min is not None and v_min < v_start:
                v_str += f" min={v_min:.2f}V"
            vbat_suffix = f", vbat={v_str}"
        elif v_end is not None:
            v_str = f"{v_end:.2f}V"
            if v_min is not None and v_min < v_end:
                v_str += f" min={v_min:.2f}V"
            vbat_suffix = f", vbat={v_str}"

        return FlashWriteReport(
            ok=True,
            mode=mode,
            bytes_written=bytes_written,
            blocks_written=blocks_written,
            block_retries=retries,
            erase_polls=erase_polls,
            sha256=sha256_hex,
            verified_sum16=True,
            wrote_history_log=wrote_history,
            rebooted=True,
            post_reset_identity=post_ident,
            battery_voltage_start_v=v_start,
            battery_voltage_min_v=v_min,
            battery_voltage_end_v=v_end,
            detail=(
                f"{mode} write complete: {bytes_written} bytes ({blocks_written} blocks, "
                f"{retries} retries, {erase_polls} erase polls, sha256={sha256_hex[:12]}{vbat_suffix})"
            ),
        )

    def write_rom(
        self,
        image: bytes | bytearray,
        *,
        reference_image: bytes | bytearray | None = None,
        extra_checksum_validator: ChecksumValidator | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: CancelCheck | None = None,
        auto_cal_only: bool = False,
        baseline_image: bytes | bytearray | None = None,
        rom_checksum_layout: Any = None,
        allow_engine_running: bool = False,
    ) -> FlashWriteReport:
        """Flash ROM via native low-ROM ``34 82`` (or auto-selected ``34 81`` Cal-Only when ``auto_cal_only=True``).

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
                    log.info("Reference image matches at >= 0x020000 -> selecting fast 34 81 Cal-Only")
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
            reference_image=effective_reference,
            extra_checksum_validator=extra_checksum_validator,
            on_progress=on_progress,
            cancel_check=cancel_check,
            allow_engine_running=allow_engine_running,
            _engine_checked=engine_checked,
            _ident=pre_ident,
        )

    def write_calibrations(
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
            reference_image=reference_image,
            extra_checksum_validator=extra_checksum_validator,
            on_progress=on_progress,
            cancel_check=cancel_check,
            allow_engine_running=allow_engine_running,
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
            reference_image=None,
            extra_checksum_validator=extra_checksum_validator,
            on_progress=on_progress,
            cancel_check=cancel_check,
            allow_engine_running=allow_engine_running,
        )

    # ------------------------------------------------------------------
    # Native CAN RAM-kernel upload & launch (10 FA -> 34 80 -> 31 82)
    # Foundation for issue #279 (Serial EEPROM RAM-kernel) & fast dump.
    # ------------------------------------------------------------------

    def upload_ram_kernel(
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
                f"RAM-kernel size {len(raw)} exceeds window 0x{RAM_KERNEL_BASE:08X}..0x{RAM_KERNEL_END:08X}"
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

            chunk_max = max(1, min(0xF0, int(self.config.ram_kernel_chunk_size)))
            done = 0
            total = len(raw)
            while done < total:
                if cancel_check is not None and cancel_check():
                    raise FlashCancelledError(f"RAM-kernel upload cancelled at offset 0x{done:X}")
                step = min(chunk_max, total - done)
                addr = RAM_KERNEL_BASE + done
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
                    + raw[done : done + step]
                )
                ok_chunk = False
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
                        ok_chunk = True
                        break
                    if len(resp) >= 2 and resp[1] == 0x0A:
                        last_err = FlashProtocolError(f"34 80 CRC error (74 0A) at 0x{addr:08X}")
                        if attempt >= self.config.max_block_retries:
                            break
                        self.transport.flush()
                        continue
                    raise FlashProtocolError(f"34 80 failed at 0x{addr:08X}: {resp.hex()}")
                if not ok_chunk:
                    raise FlashProtocolError(f"34 80 upload failed at 0x{addr:08X}: {last_err}") from last_err
                done += step
                if on_progress is not None:
                    on_progress(done, total, f"Uploading RAM kernel 0x{addr:08X}")

            # Trigger RIPEMD-160 check and jump (31 82 00 -> 31 82 01).
            start_resp = self._req(bytes((SID_ROUTINE, 0x82, 0x00)), context="31 82 00 (RIPEMD-160)")
            if len(start_resp) < 3 or start_resp[1] != 0x82:
                raise FlashProtocolError(f"malformed 31 82 00 response: {start_resp.hex()}")
            if start_resp[2] == 0x02:
                return entry_vector
            if start_resp[2] != 0x01:
                raise FlashProtocolError(
                    f"ECU rejected RAM-kernel RIPEMD-160 immediately with status 0x{start_resp[2]:02X}"
                )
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
                            f"31 82 01 RAM-kernel launch lost contact after {consecutive_timeouts} timeouts: {exc}"
                        ) from exc
                    self.transport.flush()
                    continue
                if len(poll) >= 3 and poll[1] == 0x82:
                    if poll[2] == 0x02:
                        log.info("RAM-kernel RIPEMD-160 verified and launched (entry=0x%08X)", entry_vector)
                        return entry_vector
                    if poll[2] == 0x01:
                        continue
                    log.error("RAM-kernel RIPEMD-160 rejected (status=0x%02X)", poll[2])
                    raise FlashProtocolError(
                        f"ECU rejected RAM-kernel RIPEMD-160 with status 0x{poll[2]:02X}"
                    )
                raise FlashProtocolError(f"malformed 31 82 01 response: {poll.hex()}")
        except Exception as exc:
            # RAM-kernel upload does not modify flash; exit 10 FA cleanly via WDT reset.
            if not isinstance(exc, TransportDisconnectedError):
                try:
                    self._enter_session(SESSION_DEFAULT)
                except (FlashProtocolError, TransportError):
                    pass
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
    "MAX_EXTRA_PATCH_PROBES",
    "MAX_READ_CHUNK_SIZE",
    "PATCH_CONFIG_MAGICS",
    "SH7058_CANONICAL_MSCF_ADDRS",
    "SH7059_CANONICAL_MSCF_ADDRS",
    "STOCK_CAN_RPM_ID",
    "STOCK_CAN_RPM_SCALE",
    "VoltageCallback",
    "VoltageReader",
    "WriteMode",
    "save_atomic_backup",
    "validate_write_image",
]
