"""Protocol constants, errors, dataclasses, backup, and preflight checks for Hitachi flasher."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .crypto import (
    CAL_END,
    EMBEDDED_ROM_ID_BLOCK_END,
    EMBEDDED_ROM_ID_START,
    KNOWN_ROM_SIZES,
    LOW_ROM_END,
    LOW_ROM_IMMUTABLE_END,
    SEC27_DEFAULT_C,
    TAIL_MAGIC_FROM_END,
    extract_rom_security_params,
    has_valid_boot_header_flags,
    has_valid_tail_magic,
    verify_dual_sum16,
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

# Donor 1PN5A / 1UX0A synthetic low-ROM prefix shared by CONSULT .dat-converted
# SH7059 reference images for static analysis and definition generation.
DONOR_1UX0A_PREFIX_SHA256 = "a260abb3de9907b916ea9f856006c71133743ca3fda3ac6e3e2e374df2666f5a"
DONOR_1UX0A_OWNER_CAL_PREFIX = b"11PN5A"
UNQUALIFIED_1UX0E_CAL_PREFIX = b"16GG"
DONOR_1UX0A_HW_TAG = b"1UX0A"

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
    fast_read_ram_kernel: bool = (
        True  # use 10 FA RAM-kernel ISO-TP MF read (fallback to 10 FB -> 0x23 if rejected)
    )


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
    """Summary returned after ``write_rom``, ``write_calibrations``, or ``recover_ecu``."""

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
        with contextlib.suppress(OSError):
            os.fsync(dir_fd)
    finally:
        with contextlib.suppress(OSError):
            os.close(dir_fd)


def _write_fd_and_fsync(fd: int, payload: bytes) -> None:
    fd_owned = True
    try:
        handle_ctx = os.fdopen(fd, "wb")
        fd_owned = False
        with handle_ctx as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd_owned:
            with contextlib.suppress(OSError):
                os.close(fd)
        raise


def _write_exclusive_copy(target: Path, payload: bytes) -> None:
    ex_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    ex_fd = os.open(str(target), ex_flags, 0o600)
    try:
        _write_fd_and_fsync(ex_fd, payload)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def save_atomic_backup(
    data: bytes | bytearray,
    dest: Path,
    *,
    overwrite: bool = True,
) -> tuple[Path, str]:
    """Atomically write ``data`` to ``dest``, fsync file and directory, and verify SHA-256.

    When ``overwrite=False``, refuses to overwrite an existing file or symlink
    (raises ``FileExistsError``).
    """
    payload = bytes(data)
    expected_sha = hashlib.sha256(payload).hexdigest()
    target = Path(dest)
    if not overwrite and (target.exists() or target.is_symlink()):
        raise FileExistsError(f"backup destination already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        _write_fd_and_fsync(fd, payload)
        if overwrite:
            tmp_path.replace(target)
        else:
            try:
                os.link(tmp_path, target)
            except FileExistsError:
                raise
            except OSError:
                _write_exclusive_copy(target, payload)
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        _fsync_dir(target.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual_sha != expected_sha:
        raise FlashSafetyViolationError(
            f"backup SHA-256 verification failed for {target}: {actual_sha} != {expected_sha}"
        )
    return target, actual_sha


def _validate_reference_image(
    raw: bytes,
    reference_image: bytes | bytearray,
    *,
    mode: WriteMode,
) -> None:
    ref = bytes(reference_image)
    if len(ref) < LOW_ROM_END:
        raise FlashSafetyViolationError("reference image shorter than low-ROM boundary 0x8200")
    if raw[:LOW_ROM_IMMUTABLE_END] != ref[:LOW_ROM_IMMUTABLE_END]:
        log.warning(
            "Target image differs from ECU/reference immutable low-ROM [0x0000..0x6FFF]; "
            "low-ROM is never erased or written by 34 81/82 and will remain unchanged on the ECU"
        )
    if mode != "cal_only":
        return
    if len(ref) != len(raw):
        raise FlashSafetyViolationError(
            f"calibration-only write requires reference size match "
            f"(ref=0x{len(ref):X}, target=0x{len(raw):X})"
        )
    if (
        raw[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
        != ref[EMBEDDED_ROM_ID_START:EMBEDDED_ROM_ID_BLOCK_END]
    ):
        raise FlashSafetyViolationError(
            "target image embedded ROM ID block [0x008204..0x008219] differs from reference "
            "image; calibration-only mode (34 81) cannot change ROM ID - use full write (34 82)"
        )
    if raw[CAL_END:] != ref[CAL_END:]:
        raise FlashSafetyViolationError(
            "target image modifies bytes at or above 0x020000; calibration-only mode (34 81) "
            "only writes [0x008200..0x01FFFF] - use full write (34 82)"
        )


def is_synthetic_donor_prefix(raw: bytes | bytearray) -> bool:
    """Return True when ``raw`` carries the synthetic 1PN5A/1UX0A ``.dat`` low-ROM prefix."""
    if len(raw) < LOW_ROM_END + 10:
        return False
    cal_prefix = bytes(raw[EMBEDDED_ROM_ID_START : EMBEDDED_ROM_ID_START + 6])
    if cal_prefix == DONOR_1UX0A_OWNER_CAL_PREFIX:
        return False
    return hashlib.sha256(bytes(raw[:LOW_ROM_END])).hexdigest() == DONOR_1UX0A_PREFIX_SHA256


def is_unqualified_1ux0e_image(raw: bytes | bytearray) -> bool:
    """Return True for 2018 MY ``6GG*`` images carrying a synthetic/1UX0A low-ROM prefix."""
    if len(raw) < LOW_ROM_END + 10:
        return False
    cal_prefix = bytes(raw[EMBEDDED_ROM_ID_START : EMBEDDED_ROM_ID_START + 4])
    if cal_prefix != UNQUALIFIED_1UX0E_CAL_PREFIX:
        return False
    return is_synthetic_donor_prefix(raw) or bytes(raw[0x6F00:0x6F05]) == DONOR_1UX0A_HW_TAG


def _validate_synthetic_prefix_guards(
    raw: bytes,
    *,
    mode: WriteMode,
    reference_image: bytes | bytearray | None,
) -> None:
    if is_unqualified_1ux0e_image(raw):
        raise FlashSafetyViolationError(
            "target 6GG* image carries synthetic/1UX0A low-ROM prefix for blank 23710-1UX0E "
            "hardware; flashing is blocked until a physical 23710-1UX0E full dump is verified"
        )
    if not is_synthetic_donor_prefix(raw):
        return
    if mode == "recovery":
        raise FlashSafetyViolationError(
            "bootloader recovery cannot use a synthetic 1PN5A/1UX0A donor low-ROM prefix; "
            "splice the physical ECU backup [:0x8200] first"
        )
    if reference_image is None:
        raise FlashSafetyViolationError(
            "target image carries synthetic 1PN5A/1UX0A donor low-ROM prefix; supply a verified "
            "ECU reference_image (or splice ECU [:0x8200] onto target [0x8200:]) before flashing"
        )
    if is_synthetic_donor_prefix(reference_image):
        raise FlashSafetyViolationError(
            "reference_image also carries the synthetic 1PN5A/1UX0A donor low-ROM prefix; "
            "supply a physical ECU backup read before flashing a .dat-converted image"
        )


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

    _validate_synthetic_prefix_guards(raw, mode=mode, reference_image=reference_image)

    if extra_checksum_validator is not None:
        extra_checksum_validator(raw)

    if mode == "cal_only" and reference_image is None:
        raise FlashSafetyViolationError(
            "calibration-only mode (34 81) requires reference_image to verify "
            "low-ROM, embedded ROM ID [0x008204..0x008219], and code region [0x020000..end]"
        )

    if reference_image is not None:
        _validate_reference_image(raw, reference_image, mode=mode)

    key32, a_val, _c_fa, c_ners = extract_rom_security_params(raw)
    return hashlib.sha256(raw).hexdigest(), key32, a_val, c_ners
