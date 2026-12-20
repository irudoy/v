"""Configuration model and reference runtime oracle for Live Tuning (`LTCF` v1).

Mirrors the exact binary `LTCF v1` configuration record (`0x000DBF00`), the
direct-scalar descriptor table (`0x000DBF80`), and the complete `0x20..0x2C`
wire command state machine specified in `patches/live-tuning.md`.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import struct

from tools.logs.live_tuning_protocol import (
    CAP_AXIS_MONO_CHECK,
    CAP_DUAL_MAF,
    CAP_MSCF_PRESENT,
    CAP_VALID_MASK,
    COMMIT_MODE_PING_PONG,
    COMMIT_MODE_STAGING,
    COMMIT_MODE_VERIFY_ONLY,
    MAP_FLAG_AXIS_U16_MONO,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_COPY_FLASH,
    MAP_FLAG_VALID_MASK,
    MAX_SLOT_LENGTH,
    MAX_SLOTS,
    Opcode,
    PROTOCOL_VERSION,
    READ_REGION_MS_LIMITERS,
    READ_REGION_POOL,
    READ_REGION_REDIRECT_TABLE,
    READ_REGION_SCALARS,
    SCALAR_REVERT_ALL,
    SLOT_NONE,
    STAGING_SIZE,
    STREAM_MODE_INACTIVE_POOL,
    STREAM_MODE_STAGING,
    Status,
    UNLOCK_MODE_LOCK_KEEP_RAM,
    UNLOCK_MODE_UNLOCK,
    crc16_ccitt_false_update,
    decode_request,
    encode_hello_page0,
    encode_hello_page1,
    encode_hello_page2,
    encode_response,
)


CONFIG_MAGIC = b"LTCF"
CONFIG_INTEGRITY = b"LT01"
CONFIG_SIZE = 128
SCALAR_TABLE_SIZE = 128
SCALAR_RECORD_SIZE = 8
MAX_SCALAR_RECORDS = 16
SCALAR_FLAG_REJECT_ZERO = 0x01
MAX_WINDOWS = 10

SCALAR_SHADOW_SIZE = 64
REDIRECT_TABLE_SIZE = MAX_SLOTS * 8
REDIRECT_META_SIZE = MAX_SLOTS * 4

JK08A_CONFIG_ADDR = 0x000DBF00
JK08A_SCALAR_TABLE_ADDR = 0x000DBF80

JK08A_STATE_BASE = 0xFFFF6280
JK08A_SCALAR_SHADOW_BASE = 0xFFFF62C0
JK08A_SCALAR_SHADOW_SIZE = SCALAR_SHADOW_SIZE
JK08A_REDIRECT_TABLE_BASE = 0xFFFF6300
JK08A_REDIRECT_TABLE_SIZE = REDIRECT_TABLE_SIZE
JK08A_REDIRECT_META_BASE = 0xFFFF6380
JK08A_REDIRECT_META_SIZE = REDIRECT_META_SIZE
JK08A_STAGING_BASE = 0xFFFF63C0
JK08A_POOL_BASE = 0xFFFF6400
JK08A_POOL_SIZE = 3008

JK08A_MS_LIMITER_SHADOW_BASE = 0xFFFF5D10
JK08A_MS_LIMITER_SHADOW_SIZE = 44
JK08A_MS_THROTTLE_SHADOW_OFFSET = 0x10
JK08A_MS_THROTTLE_MIRROR_ADDR = 0xFFFF1796
JK08A_MS_SLOT_COUNT = 5

JK08A_ALLOWED_WINDOWS: tuple[tuple[int, int], ...] = (
    (0x00008200, 0x00020000),
    (0x000D2400, 0x000D2480),
    (0x000D2500, 0x000D3500),
    (0x000D3F80, 0x000D4000),
    (0x000D4080, 0x000D40C0),
)

# Deterministic build fingerprint invariant to calibration-byte edits ("7MFK").
JK08A_DEFAULT_BUILD_FINGERPRINT = 0x374D464B

# Exact 1ME3B (SH7059, 1.5 MiB) ROM/RAM contract shifted to 0xFFFF1000.
ME3B_CONFIG_ADDRESS = 0x00142300
ME3B_CONFIG_ADDR = ME3B_CONFIG_ADDRESS
ME3B_SCALAR_TABLE_ADDRESS = 0x00142380
ME3B_SCALAR_TABLE_ADDR = ME3B_SCALAR_TABLE_ADDRESS

ME3B_STATE_BASE = 0xFFFF1000
ME3B_SCALAR_SHADOW_BASE = 0xFFFF1040
ME3B_SCALAR_SHADOW_SIZE = SCALAR_SHADOW_SIZE
ME3B_REDIRECT_TABLE_BASE = 0xFFFF1080
ME3B_REDIRECT_TABLE_SIZE = REDIRECT_TABLE_SIZE
ME3B_REDIRECT_META_BASE = 0xFFFF1100
ME3B_REDIRECT_META_SIZE = REDIRECT_META_SIZE
ME3B_STAGING_BASE = 0xFFFF1140
ME3B_POOL_BASE = 0xFFFF1180
ME3B_POOL_SIZE = 16384

ME3B_MS_LIMITER_SHADOW_BASE = 0xFFFF0C10
ME3B_MS_LIMITER_SHADOW_SIZE = 44
ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET = 0x00
ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET = 0x04
ME3B_MS_THROTTLE_SHADOW_OFFSET = 0x28
ME3B_MS_SLOT_COUNT = 5

ME3B_ALLOWED_WINDOWS: tuple[tuple[int, int], ...] = (
    (0x00008200, 0x00020000),
    (0x0013B400, 0x0013B480),
    (0x0013B500, 0x0013C520),
    (0x0013CF80, 0x0013D000),
    (0x0013D080, 0x0013D0C0),
    (0x0013E180, 0x0013E580),
)

# Deterministic build fingerprint invariant to calibration-byte edits ("1ME3").
ME3B_DEFAULT_BUILD_FINGERPRINT = 0x314D4533

JK08A_COMPAT_ROMS = frozenset(("JK08A", "JK00A", "JK03A", "JK03B"))
SUPPORTED_LIVE_TUNING_ROMS = frozenset((*JK08A_COMPAT_ROMS, "1ME3B"))


@dataclass(frozen=True)
class DirectScalarSpec:
    """Descriptor for one direct-shadowed scalar or Map Switching limiter."""

    scalar_id: int
    name: str
    rom_addr: int | None
    shadow_off: int
    width: int
    allowed_sub_offs: tuple[int, ...] = (0,)
    reject_zero: bool = False
    total_bytes: int | None = None
    requires_mscf: bool = False

    def __post_init__(self) -> None:
        if self.total_bytes is None:
            object.__setattr__(self, "total_bytes", self.width)
        total_bytes = self.total_bytes
        if (
            not self.requires_mscf
            and self.width in (1, 2)
            and total_bytes is not None
            and total_bytes >= self.width
            and (total_bytes % self.width) == 0
        ):
            expected_sub_offs = tuple(range(0, total_bytes, self.width))
            if self.allowed_sub_offs != expected_sub_offs:
                raise ValueError(
                    f"direct scalar {self.name!r} allowed_sub_offs="
                    f"{self.allowed_sub_offs} must equal {expected_sub_offs}"
                )


JK08A_DIRECT_SCALARS: tuple[DirectScalarSpec, ...] = (
    DirectScalarSpec(
        scalar_id=0,
        name="maf_fuel_k_value",
        rom_addr=0x00009284,
        shadow_off=0x00,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
    ),
    DirectScalarSpec(
        scalar_id=1,
        name="maf_scaling_factor",
        rom_addr=0x00008A27,
        shadow_off=0x02,
        width=1,
        allowed_sub_offs=(0,),
        reject_zero=True,
    ),
    DirectScalarSpec(
        scalar_id=2,
        name="base_fuel_schedule_reference",
        rom_addr=0x00009534,
        shadow_off=0x04,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
    ),
    DirectScalarSpec(
        scalar_id=3,
        name="injector_latency_14v",
        rom_addr=0x00008C9E,
        shadow_off=0x06,
        width=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
    ),
    DirectScalarSpec(
        scalar_id=4,
        name="injector_latency_voltage_slope",
        rom_addr=0x000084F6,
        shadow_off=0x07,
        width=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
    ),
    DirectScalarSpec(
        scalar_id=5,
        name="injector_min_pulse_precursor",
        rom_addr=0x000094E8,
        shadow_off=0x08,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
    ),
    DirectScalarSpec(
        scalar_id=6,
        name="injector_min_pulse_affine_floor",
        rom_addr=0x000091DA,
        shadow_off=0x0A,
        width=2,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        total_bytes=8,
    ),
    DirectScalarSpec(
        scalar_id=7,
        name="rev_limit_fuel_cut",
        rom_addr=None,
        shadow_off=0x00,
        width=2,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        total_bytes=8,
        requires_mscf=True,
    ),
    DirectScalarSpec(
        scalar_id=8,
        name="rev_limit_throttle_cut",
        rom_addr=None,
        shadow_off=JK08A_MS_THROTTLE_SHADOW_OFFSET,
        width=2,
        allowed_sub_offs=(8,),
        reject_zero=False,
        total_bytes=2,
        requires_mscf=True,
    ),
)

JK08A_STATIC_SCALAR_COUNT = 7

ME3B_DIRECT_SCALARS: tuple[DirectScalarSpec, ...] = (
    DirectScalarSpec(
        scalar_id=0,
        name="maf_fuel_k_value",
        rom_addr=0x00009170,
        shadow_off=0x00,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        total_bytes=2,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=1,
        name="maf_scaling_factor",
        rom_addr=0x00008965,
        shadow_off=0x02,
        width=1,
        allowed_sub_offs=(0,),
        reject_zero=True,
        total_bytes=1,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=2,
        name="base_fuel_schedule_reference",
        rom_addr=0x000094D4,
        shadow_off=0x04,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        total_bytes=2,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=3,
        name="injector_latency_14v",
        rom_addr=0x00008B79,
        shadow_off=0x06,
        width=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        total_bytes=1,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=4,
        name="injector_latency_voltage_slope",
        rom_addr=0x00008493,
        shadow_off=0x07,
        width=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        total_bytes=1,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=5,
        name="injector_min_pulse_precursor",
        rom_addr=0x00009492,
        shadow_off=0x08,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        total_bytes=2,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=6,
        name="injector_min_pulse_affine_floor",
        rom_addr=0x00009096,
        shadow_off=0x0A,
        width=2,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        total_bytes=8,
        requires_mscf=False,
    ),
    DirectScalarSpec(
        scalar_id=7,
        name="rev_limit_fuel_cut_caps",
        rom_addr=None,
        shadow_off=ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET,
        width=2,
        allowed_sub_offs=(0, 2),
        reject_zero=False,
        total_bytes=4,
        requires_mscf=True,
    ),
    DirectScalarSpec(
        scalar_id=8,
        name="rev_limit_throttle_cut",
        rom_addr=None,
        shadow_off=ME3B_MS_THROTTLE_SHADOW_OFFSET,
        width=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        total_bytes=2,
        requires_mscf=True,
    ),
    DirectScalarSpec(
        scalar_id=9,
        name="rev_limit_fuel_cut_curves",
        rom_addr=None,
        shadow_off=ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET,
        width=2,
        allowed_sub_offs=tuple(range(0, 32, 2)),
        reject_zero=False,
        total_bytes=32,
        requires_mscf=True,
    ),
)

ME3B_STATIC_SCALAR_COUNT = 7
ME3B_SCALAR_COUNT = len(ME3B_DIRECT_SCALARS)


def _normalize_rom(rom: str) -> str:
    key = str(rom).upper()
    if key in JK08A_COMPAT_ROMS:
        return "JK08A"
    if key == "1ME3B":
        return "1ME3B"
    raise ValueError(f"unsupported Live Tuning ROM {rom!r}")


def scalars_for_rom(rom: str) -> tuple[DirectScalarSpec, ...]:
    """Return the complete DirectScalarSpec tuple (direct + MSCF) for ``rom``."""
    canonical = _normalize_rom(rom)
    if canonical == "JK08A":
        return JK08A_DIRECT_SCALARS
    return ME3B_DIRECT_SCALARS


def static_scalars_for_rom(rom: str) -> tuple[DirectScalarSpec, ...]:
    """Return the Flash-backed static direct scalar prefix for ``rom``."""
    canonical = _normalize_rom(rom)
    if canonical == "JK08A":
        return JK08A_DIRECT_SCALARS[:JK08A_STATIC_SCALAR_COUNT]
    return ME3B_DIRECT_SCALARS[:ME3B_STATIC_SCALAR_COUNT]


def derive_session_key(fingerprint: int) -> int:
    """Derive a deterministic, non-zero 32-bit session key from a build fingerprint."""
    if type(fingerprint) is not int or not (0 <= fingerprint <= 0xFFFFFFFF):
        raise ValueError(f"build fingerprint must be u32, got {fingerprint!r}")
    digest = hashlib.sha256(
        b"VQ-LIVE-TUNING-KEY-V1:" + struct.pack(">I", fingerprint)
    ).digest()
    key = int.from_bytes(digest[:4], "big")
    return key if key != 0 else 0xA55A5AA5


@dataclass(frozen=True)
class LiveTuningConfig:
    """Binary ``LTCF v1`` ROM configuration record (`0x000DBF00`, 128 bytes)."""

    protocol_version: int = PROTOCOL_VERSION
    max_slots: int = MAX_SLOTS
    scalar_count: int = JK08A_STATIC_SCALAR_COUNT
    pool_size: int = JK08A_POOL_SIZE
    cap_flags: int = CAP_MSCF_PRESENT | CAP_DUAL_MAF | CAP_AXIS_MONO_CHECK
    build_fingerprint: int = JK08A_DEFAULT_BUILD_FINGERPRINT
    session_key: int = derive_session_key(JK08A_DEFAULT_BUILD_FINGERPRINT)
    allowed_windows: tuple[tuple[int, int], ...] = JK08A_ALLOWED_WINDOWS

    @property
    def window_count(self) -> int:
        return len(self.allowed_windows)

    @property
    def mscf_present(self) -> bool:
        return bool(self.cap_flags & CAP_MSCF_PRESENT)


def default_jk08a_config(
    *,
    mscf_present: bool = True,
    dual_maf: bool = True,
    build_fingerprint: int = JK08A_DEFAULT_BUILD_FINGERPRINT,
    session_key: int | None = None,
) -> LiveTuningConfig:
    """Return the canonical ``JK08A`` (`7MFK`) ``LTCF v1`` configuration."""
    cap_flags = CAP_AXIS_MONO_CHECK
    if mscf_present:
        cap_flags |= CAP_MSCF_PRESENT
    if dual_maf:
        cap_flags |= CAP_DUAL_MAF
    key = derive_session_key(build_fingerprint) if session_key is None else session_key
    cfg = LiveTuningConfig(
        protocol_version=PROTOCOL_VERSION,
        max_slots=MAX_SLOTS,
        scalar_count=JK08A_STATIC_SCALAR_COUNT,
        pool_size=JK08A_POOL_SIZE,
        cap_flags=cap_flags,
        build_fingerprint=build_fingerprint,
        session_key=key,
        allowed_windows=JK08A_ALLOWED_WINDOWS,
    )
    validate_config(cfg)
    return cfg


def require_jk08a_structural_config(cfg: LiveTuningConfig) -> LiveTuningConfig:
    """Pin ``LTCF v1`` structural fields to the exact ``JK08A`` (`7MFK`) contract.

    Only ``build_fingerprint`` and ``session_key`` may vary across ``JK08A``
    images; ``protocol_version``, ``max_slots``, ``scalar_count``,
    ``pool_size``, ``cap_flags``, and ``allowed_windows`` must match the
    canonical ``JK08A`` layout contract.
    """
    validate_config(cfg)
    expected = default_jk08a_config(
        build_fingerprint=cfg.build_fingerprint,
        session_key=cfg.session_key,
    )
    if cfg != expected:
        mismatched = [
            field
            for field in (
                "protocol_version",
                "max_slots",
                "scalar_count",
                "pool_size",
                "cap_flags",
                "allowed_windows",
            )
            if getattr(cfg, field) != getattr(expected, field)
        ]
        raise ValueError(
            "LTCF structural fields differ from the JK08A contract: "
            + ", ".join(mismatched)
        )
    return cfg


def default_1me3b_config(
    *,
    mscf_present: bool = True,
    dual_maf: bool = True,
    build_fingerprint: int = ME3B_DEFAULT_BUILD_FINGERPRINT,
    session_key: int | None = None,
) -> LiveTuningConfig:
    """Return the canonical ``1ME3B`` (`SH7059`) ``LTCF v1`` configuration."""
    cap_flags = CAP_AXIS_MONO_CHECK
    if mscf_present:
        cap_flags |= CAP_MSCF_PRESENT
    if dual_maf:
        cap_flags |= CAP_DUAL_MAF
    key = derive_session_key(build_fingerprint) if session_key is None else session_key
    cfg = LiveTuningConfig(
        protocol_version=PROTOCOL_VERSION,
        max_slots=MAX_SLOTS,
        scalar_count=ME3B_STATIC_SCALAR_COUNT,
        pool_size=ME3B_POOL_SIZE,
        cap_flags=cap_flags,
        build_fingerprint=build_fingerprint,
        session_key=key,
        allowed_windows=ME3B_ALLOWED_WINDOWS,
    )
    validate_config(cfg)
    return cfg


def require_1me3b_structural_config(cfg: LiveTuningConfig) -> LiveTuningConfig:
    """Pin ``LTCF v1`` structural fields to the exact ``1ME3B`` contract."""
    validate_config(cfg)
    expected = default_1me3b_config(
        build_fingerprint=cfg.build_fingerprint,
        session_key=cfg.session_key,
    )
    if cfg != expected:
        mismatched = [
            field
            for field in (
                "protocol_version",
                "max_slots",
                "scalar_count",
                "pool_size",
                "cap_flags",
                "allowed_windows",
            )
            if getattr(cfg, field) != getattr(expected, field)
        ]
        raise ValueError(
            "LTCF structural fields differ from the 1ME3B contract: "
            + ", ".join(mismatched)
        )
    return cfg


def default_config_for_rom(
    rom: str,
    *,
    mscf_present: bool = True,
    dual_maf: bool = True,
    build_fingerprint: int | None = None,
    session_key: int | None = None,
) -> LiveTuningConfig:
    """Return the canonical ``LTCF v1`` configuration for ``rom``."""
    canonical = _normalize_rom(rom)
    if canonical == "JK08A":
        fp = (
            JK08A_DEFAULT_BUILD_FINGERPRINT
            if build_fingerprint is None
            else build_fingerprint
        )
        return default_jk08a_config(
            mscf_present=mscf_present,
            dual_maf=dual_maf,
            build_fingerprint=fp,
            session_key=session_key,
        )
    fp = (
        ME3B_DEFAULT_BUILD_FINGERPRINT
        if build_fingerprint is None
        else build_fingerprint
    )
    return default_1me3b_config(
        mscf_present=mscf_present,
        dual_maf=dual_maf,
        build_fingerprint=fp,
        session_key=session_key,
    )


def require_structural_config_for_rom(
    rom: str,
    cfg: LiveTuningConfig,
) -> LiveTuningConfig:
    """Validate that ``cfg`` matches the pinned structural contract for ``rom``."""
    canonical = _normalize_rom(rom)
    if canonical == "JK08A":
        return require_jk08a_structural_config(cfg)
    return require_1me3b_structural_config(cfg)


def validate_config(cfg: LiveTuningConfig) -> None:
    """Validate all ``LTCF v1`` structural and fail-closed bounds invariants."""
    if cfg.protocol_version != PROTOCOL_VERSION:
        raise ValueError(
            f"protocol_version must be {PROTOCOL_VERSION}, got {cfg.protocol_version}"
        )
    if not (1 <= cfg.max_slots <= MAX_SLOTS):
        raise ValueError(f"max_slots must be 1..{MAX_SLOTS}, got {cfg.max_slots}")
    if not (0 <= cfg.scalar_count <= MAX_SCALAR_RECORDS):
        raise ValueError(
            f"scalar_count must be 0..{MAX_SCALAR_RECORDS}, got {cfg.scalar_count}"
        )
    if (cfg.cap_flags & CAP_MSCF_PRESENT) and cfg.scalar_count > 7:
        raise ValueError(
            f"scalar_count cannot exceed 7 when MSCF limiters occupy IDs 7+, "
            f"got {cfg.scalar_count}"
        )
    if not (4 <= cfg.pool_size <= 0x8000) or (cfg.pool_size & 3) != 0:
        raise ValueError(
            f"pool_size must be a 4-byte-aligned value in 4..32768, got {cfg.pool_size}"
        )
    if (cfg.cap_flags & ~CAP_VALID_MASK) != 0:
        raise ValueError(f"unknown cap_flags bits set: {cfg.cap_flags:#06x}")
    if not (1 <= cfg.build_fingerprint <= 0xFFFFFFFF):
        raise ValueError(
            f"build_fingerprint must be non-zero u32, got {cfg.build_fingerprint:#x}"
        )
    if not (1 <= cfg.session_key <= 0xFFFFFFFF):
        raise ValueError(
            f"session_key must be non-zero u32, got {cfg.session_key:#x}"
        )
    if not (1 <= len(cfg.allowed_windows) <= MAX_WINDOWS):
        raise ValueError(
            f"allowed_windows must contain 1..{MAX_WINDOWS} entries, "
            f"got {len(cfg.allowed_windows)}"
        )
    prev_end = 0
    for idx, window in enumerate(cfg.allowed_windows):
        if len(window) != 2:
            raise ValueError(f"window[{idx}] must be (start, end)")
        start, end = window
        if not (0 < start < end <= 0x01000000):
            raise ValueError(
                f"window[{idx}] [{start:#x}, {end:#x}) outside valid 24-bit ROM range"
            )
        if start < prev_end:
            raise ValueError(
                f"window[{idx}] [{start:#x}, {end:#x}) is not sorted/disjoint "
                f"after {prev_end:#x}"
            )
        prev_end = end


def encode_config(cfg: LiveTuningConfig) -> bytes:
    """Serialize ``LiveTuningConfig`` to the exact 128-byte ``LTCF v1`` record."""
    validate_config(cfg)
    header = struct.pack(
        ">4sBBBBHHII4s8x",
        CONFIG_MAGIC,
        cfg.protocol_version,
        cfg.max_slots,
        cfg.scalar_count,
        len(cfg.allowed_windows),
        cfg.pool_size,
        cfg.cap_flags,
        cfg.build_fingerprint,
        cfg.session_key,
        CONFIG_INTEGRITY,
    )
    windows = bytearray()
    for start, end in cfg.allowed_windows:
        windows.extend(struct.pack(">II", start, end))
    for _ in range(MAX_WINDOWS - len(cfg.allowed_windows)):
        windows.extend(b"\x00" * 8)
    raw = header + bytes(windows) + (b"\x00" * 16)
    assert len(raw) == CONFIG_SIZE
    return raw


def decode_config(data: bytes) -> LiveTuningConfig:
    """Deserialize and validate a 128-byte ``LTCF v1`` ROM configuration record."""
    raw = bytes(data)
    if len(raw) != CONFIG_SIZE:
        raise ValueError(
            f"LTCF config record must be {CONFIG_SIZE} bytes, got {len(raw)}"
        )
    (
        magic,
        protocol_version,
        max_slots,
        scalar_count,
        window_count,
        pool_size,
        cap_flags,
        build_fingerprint,
        session_key,
        integrity,
        reserved0,
    ) = struct.unpack(">4sBBBBHHII4s8s", raw[:0x20])
    if magic != CONFIG_MAGIC:
        raise ValueError(f"invalid LTCF magic: {magic!r}")
    if integrity != CONFIG_INTEGRITY:
        raise ValueError(f"invalid LTCF integrity tag: {integrity!r}")
    if any(reserved0):
        raise ValueError("LTCF header reserved bytes +0x18..+0x1F must be zero")
    if any(raw[0x70:0x80]):
        raise ValueError("LTCF trailing reserved bytes +0x70..+0x7F must be zero")
    if not (1 <= window_count <= MAX_WINDOWS):
        raise ValueError(f"invalid LTCF window_count: {window_count}")
    windows: list[tuple[int, int]] = []
    for idx in range(MAX_WINDOWS):
        start, end = struct.unpack_from(">II", raw, 0x20 + idx * 8)
        if idx < window_count:
            windows.append((start, end))
        elif start != 0 or end != 0:
            raise ValueError(
                f"unused LTCF window slot {idx} must be zero, got ({start:#x}, {end:#x})"
            )
    cfg = LiveTuningConfig(
        protocol_version=protocol_version,
        max_slots=max_slots,
        scalar_count=scalar_count,
        pool_size=pool_size,
        cap_flags=cap_flags,
        build_fingerprint=build_fingerprint,
        session_key=session_key,
        allowed_windows=tuple(windows),
    )
    validate_config(cfg)
    return cfg


def encode_scalar_table(
    scalars: tuple[DirectScalarSpec, ...] = JK08A_DIRECT_SCALARS[:JK08A_STATIC_SCALAR_COUNT],
) -> bytes:
    """Encode the 128-byte direct-scalar descriptor table at ``0x000DBF80``.

    Each record is 8 bytes (4-byte aligned for ``u32 rom_addr``):
    ``{u32 rom_addr, u8 shadow_off, u8 total_bytes, u8 elem_width, u8 flags}``
    where ``flags bit0 = reject_zero``. Unused trailing bytes are zero-padded.
    """
    if len(scalars) > MAX_SCALAR_RECORDS:
        raise ValueError(
            f"scalar table supports at most {MAX_SCALAR_RECORDS} records, "
            f"got {len(scalars)}"
        )
    out = bytearray()
    for expected_id, spec in enumerate(scalars):
        if spec.requires_mscf or spec.rom_addr is None:
            raise ValueError(
                f"scalar {spec.name!r} is MSCF-backed and does not belong in the "
                "ROM direct-scalar descriptor table"
            )
        if spec.scalar_id != expected_id:
            raise ValueError(
                f"direct scalar table entries must be contiguous from 0; "
                f"expected id {expected_id}, got {spec.scalar_id}"
            )
        if not (0 < spec.rom_addr <= 0xFFFFFFFF):
            raise ValueError(f"invalid rom_addr for scalar {spec.name!r}")
        total_bytes = spec.total_bytes if spec.total_bytes is not None else spec.width
        if spec.width not in (1, 2):
            raise ValueError(f"scalar {spec.name!r} width must be 1 or 2")
        if total_bytes < spec.width or (total_bytes % spec.width) != 0:
            raise ValueError(
                f"scalar {spec.name!r} total_bytes={total_bytes} incompatible "
                f"with width={spec.width}"
            )
        expected_sub_offs = tuple(range(0, total_bytes, spec.width))
        if spec.allowed_sub_offs != expected_sub_offs:
            raise ValueError(
                f"scalar {spec.name!r} allowed_sub_offs={spec.allowed_sub_offs} "
                f"must equal {expected_sub_offs}"
            )
        if spec.shadow_off + total_bytes > SCALAR_SHADOW_SIZE:
            raise ValueError(
                f"scalar {spec.name!r} exceeds {SCALAR_SHADOW_SIZE}-byte shadow block"
            )
        if spec.width == 2 and (spec.shadow_off & 1) != 0:
            raise ValueError(
                f"u16 scalar {spec.name!r} shadow_off {spec.shadow_off:#x} must be 2-byte aligned"
            )
        flags = SCALAR_FLAG_REJECT_ZERO if spec.reject_zero else 0
        out.extend(
            struct.pack(
                ">IBBBB",
                spec.rom_addr,
                spec.shadow_off,
                total_bytes,
                spec.width,
                flags,
            )
        )
    out.extend(b"\x00" * (SCALAR_TABLE_SIZE - len(out)))
    assert len(out) == SCALAR_TABLE_SIZE
    return bytes(out)


def decode_scalar_table(
    data: bytes,
    count: int,
) -> tuple[tuple[int, int, int, int, int], ...]:
    """Decode ``count`` 8-byte records ``(rom_addr, shadow_off, total_bytes, width, flags)``."""
    raw = bytes(data)
    if len(raw) != SCALAR_TABLE_SIZE:
        raise ValueError(
            f"scalar descriptor table must be {SCALAR_TABLE_SIZE} bytes, got {len(raw)}"
        )
    if not (0 <= count <= MAX_SCALAR_RECORDS):
        raise ValueError(f"scalar count out of range: {count}")
    records: list[tuple[int, int, int, int, int]] = []
    for idx in range(count):
        rom_addr, shadow_off, total_bytes, elem_width, flags = struct.unpack_from(
            ">IBBBB", raw, idx * SCALAR_RECORD_SIZE
        )
        records.append((rom_addr, shadow_off, total_bytes, elem_width, flags))
    if any(raw[count * SCALAR_RECORD_SIZE :]):
        raise ValueError("unused trailing scalar table bytes must be zero")
    return tuple(records)


def _check_axis_monotonic(data: bytes | bytearray, flags: int) -> bool:
    if flags & MAP_FLAG_AXIS_U8_MONO:
        if len(data) < 2:
            return False
        return all(data[i] <= data[i + 1] for i in range(len(data) - 1))
    if flags & MAP_FLAG_AXIS_U16_MONO:
        if len(data) < 4 or (len(data) & 1) != 0:
            return False
        values = struct.unpack(f">{len(data) // 2}H", data)
        return all(values[i] <= values[i + 1] for i in range(len(values) - 1))
    return True


def _ranges_overlap(a_start: int, a_len: int, b_start: int, b_len: int) -> bool:
    return a_start < (b_start + b_len) and b_start < (a_start + a_len)


class LiveTuningModel:
    """Pure-Python reference oracle for the SH-2E Live Tuning runtime."""

    def __init__(
        self,
        config: LiveTuningConfig | None = None,
        *,
        rom: str = "JK08A",
        rom_bytes: bytes | bytearray | None = None,
        pool_base: int | None = None,
        scalars: tuple[DirectScalarSpec, ...] | None = None,
        ms_fuel_cut_tables: tuple[bytes, ...] | None = None,
        ms_fuel_cut_stock_tail: bytes = b"\x00" * 4,
        ms_throttle_stock_cluster: bytes = b"\x00" * 28,
        ms_throttle_values: tuple[int, ...] | None = None,
        ms_fuel_cut_caps: tuple[bytes, ...] | None = None,
        ms_fuel_cut_curves: tuple[bytes, ...] | None = None,
        active_map_slot: int = 0,
    ) -> None:
        self.rom = _normalize_rom(rom)
        if config is None:
            self.config = default_config_for_rom(self.rom)
        else:
            self.config = config
        validate_config(self.config)
        if pool_base is None:
            self.pool_base = (
                JK08A_POOL_BASE if self.rom == "JK08A" else ME3B_POOL_BASE
            )
        else:
            self.pool_base = pool_base
        resolved_scalars = (
            scalars_for_rom(self.rom) if scalars is None else scalars
        )
        self._rom: bytes | None = bytes(rom_bytes) if rom_bytes is not None else None
        self._sparse_rom: dict[int, int] = {}

        self._direct_scalars: dict[int, DirectScalarSpec] = {}
        for spec in resolved_scalars:
            if not spec.requires_mscf:
                self._direct_scalars[spec.scalar_id] = spec
        for sid in range(self.config.scalar_count):
            if sid not in self._direct_scalars:
                raise ValueError(f"missing DirectScalarSpec for scalar_id {sid}")

        self.ms_slot_count = (
            JK08A_MS_SLOT_COUNT if self.rom == "JK08A" else ME3B_MS_SLOT_COUNT
        )
        slot_count = self.ms_slot_count
        if ms_fuel_cut_tables is None:
            self.ms_fuel_cut_tables = tuple(
                b"\x00" * 8 for _ in range(slot_count)
            )
        else:
            if len(ms_fuel_cut_tables) != slot_count or any(
                len(tbl) != 8 for tbl in ms_fuel_cut_tables
            ):
                raise ValueError("ms_fuel_cut_tables must be 5 x 8-byte entries")
            self.ms_fuel_cut_tables = tuple(bytes(tbl) for tbl in ms_fuel_cut_tables)

        if ms_fuel_cut_caps is None:
            self.ms_fuel_cut_caps = tuple(
                b"\x00" * 4 for _ in range(slot_count)
            )
        else:
            if len(ms_fuel_cut_caps) != slot_count or any(
                len(tbl) != 4 for tbl in ms_fuel_cut_caps
            ):
                raise ValueError("ms_fuel_cut_caps must be 5 x 4-byte entries")
            self.ms_fuel_cut_caps = tuple(bytes(tbl) for tbl in ms_fuel_cut_caps)

        if ms_fuel_cut_curves is None:
            self.ms_fuel_cut_curves = tuple(
                b"\x00" * 32 for _ in range(slot_count)
            )
        else:
            if len(ms_fuel_cut_curves) != slot_count or any(
                len(tbl) != 32 for tbl in ms_fuel_cut_curves
            ):
                raise ValueError("ms_fuel_cut_curves must be 5 x 32-byte entries")
            self.ms_fuel_cut_curves = tuple(bytes(tbl) for tbl in ms_fuel_cut_curves)

        if len(ms_fuel_cut_stock_tail) != 4:
            raise ValueError("ms_fuel_cut_stock_tail must be 4 bytes")
        self.ms_fuel_cut_stock_tail = bytes(ms_fuel_cut_stock_tail)

        if len(ms_throttle_stock_cluster) != 28:
            raise ValueError("ms_throttle_stock_cluster must be 28 bytes")
        self.ms_throttle_stock_cluster = bytes(ms_throttle_stock_cluster)

        if ms_throttle_values is None:
            self.ms_throttle_values = (0,) * slot_count
        else:
            if len(ms_throttle_values) != slot_count or any(
                not (0 <= val <= 0xFFFF) for val in ms_throttle_values
            ):
                raise ValueError("ms_throttle_values must be 5 u16 values")
            self.ms_throttle_values = tuple(ms_throttle_values)

        self.active_map_slot: int = active_map_slot
        self.limiter_commit_calls: int = 0

        ms_limiter_size = (
            JK08A_MS_LIMITER_SHADOW_SIZE
            if self.rom == "JK08A"
            else ME3B_MS_LIMITER_SHADOW_SIZE
        )
        self.pool = bytearray(self.config.pool_size)
        self.scalar_shadow = bytearray(SCALAR_SHADOW_SIZE)
        self.redirect_table = bytearray(REDIRECT_TABLE_SIZE)
        self.redirect_meta = bytearray(REDIRECT_META_SIZE)
        self.staging = bytearray(STAGING_SIZE)
        self.ms_limiter_shadow = bytearray(ms_limiter_size)
        self.throttle_runtime_mirror = bytearray(2)

        self.locked = True
        self.scan_limit = 0
        self.active_count = 0
        self.resp_overrun = False

        self.prep_valid = False
        self.prep_slot = 0
        self.prep_rom_addr = 0
        self.prep_flags = 0

        self.stream_active = False
        self.stream_mode = 0
        self.stream_pool_off = 0
        self.stream_length = 0
        self.stream_pos = 0
        self.stream_seq = 0
        self.stream_crc = 0xFFFF

        self.startup_reset()

    @property
    def mscf_present(self) -> bool:
        return self.config.mscf_present

    def set_rom_bytes(self, addr: int, data: bytes) -> None:
        """Populate synthetic ROM bytes when no full ROM image was supplied."""
        if self._rom is not None:
            buf = bytearray(self._rom)
            buf[addr : addr + len(data)] = data
            self._rom = bytes(buf)
        else:
            for offset, byte in enumerate(bytes(data)):
                self._sparse_rom[addr + offset] = byte

    def _read_rom(self, addr: int, length: int) -> bytes:
        if self._rom is not None:
            if addr < 0 or addr + length > len(self._rom):
                raise IndexError(
                    f"ROM read [{addr:#x}, {addr + length:#x}) out of image bounds"
                )
            return self._rom[addr : addr + length]
        return bytes(self._sparse_rom.get(addr + i, 0) for i in range(length))

    def _restore_direct_scalar(self, scalar_id: int) -> None:
        spec = self._direct_scalars[scalar_id]
        assert spec.rom_addr is not None
        total = spec.total_bytes if spec.total_bytes is not None else spec.width
        flash_bytes = self._read_rom(spec.rom_addr, total)
        self.scalar_shadow[spec.shadow_off : spec.shadow_off + total] = flash_bytes

    def _restore_all_direct_scalars(self) -> None:
        for sid in range(self.config.scalar_count):
            self._restore_direct_scalar(sid)

    def _normalized_ms_slot(self, slot: int | None = None) -> int:
        raw = self.active_map_slot if slot is None else slot
        idx = raw & 0xFF
        return idx if idx < self.ms_slot_count else 0

    def limiter_commit(self, slot: int | None = None, *, _record_call: bool = True) -> int:
        """Mirror ``limiter_commit`` with fail-closed slot clamp."""
        normalized = self._normalized_ms_slot(slot)
        if self.rom == "1ME3B":
            self.ms_limiter_shadow[0:4] = self.ms_fuel_cut_caps[normalized]
            self.ms_limiter_shadow[4:36] = self.ms_fuel_cut_curves[normalized]
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[normalized])
            self.ms_limiter_shadow[40:42] = throttle_bytes
        else:
            self.ms_limiter_shadow[0:8] = self.ms_fuel_cut_tables[normalized]
            self.ms_limiter_shadow[8:12] = self.ms_fuel_cut_stock_tail
            self.ms_limiter_shadow[16:44] = self.ms_throttle_stock_cluster
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[normalized])
            self.ms_limiter_shadow[24:26] = throttle_bytes
            self.throttle_runtime_mirror[0:2] = throttle_bytes
        self.active_map_slot = normalized
        if _record_call:
            self.limiter_commit_calls += 1
        return normalized

    def startup_reset(self) -> None:
        """Reset all Live Tuning RAM and reload direct scalars from Flash."""
        self.pool[:] = b"\x00" * len(self.pool)
        self.scalar_shadow[:] = b"\x00" * len(self.scalar_shadow)
        self.redirect_table[:] = b"\x00" * len(self.redirect_table)
        self.redirect_meta[:] = b"\x00" * len(self.redirect_meta)
        self.staging[:] = b"\x00" * len(self.staging)

        self.locked = True
        self.scan_limit = 0
        self.active_count = 0
        self.resp_overrun = False
        self.prep_valid = False
        self.prep_slot = 0
        self.prep_rom_addr = 0
        self.prep_flags = 0
        self.stream_active = False
        self.stream_mode = 0
        self.stream_pool_off = 0
        self.stream_length = 0
        self.stream_pos = 0
        self.stream_seq = 0
        self.stream_crc = 0xFFFF

        self._restore_all_direct_scalars()
        if self.mscf_present:
            self.limiter_commit(self.active_map_slot, _record_call=False)

    def slot_info(self, slot: int) -> tuple[int, int, int, int, int]:
        """Return ``(rom_addr, ram_addr, length, flags, gen)`` for ``slot``."""
        if not (0 <= slot < MAX_SLOTS):
            raise ValueError(f"slot out of range: {slot}")
        rom_addr, ram_addr = struct.unpack_from(">II", self.redirect_table, slot * 8)
        length, flags, gen = struct.unpack_from(">HBB", self.redirect_meta, slot * 4)
        return rom_addr, ram_addr, length, flags, gen

    def _active_slots(self) -> list[tuple[int, int, int, int, int]]:
        out: list[tuple[int, int, int, int, int]] = []
        for slot in range(self.config.max_slots):
            rom_addr, ram_addr, length, flags, _ = self.slot_info(slot)
            if rom_addr != 0:
                out.append((slot, rom_addr, ram_addr - self.pool_base, length, flags))
        return out

    def _overlaps_active_slot(self, pool_off: int, length: int) -> bool:
        for _, _, s_off, s_len, _ in self._active_slots():
            if _ranges_overlap(pool_off, length, s_off, s_len):
                return True
        return False

    def _within_allowed_window(self, rom_addr: int, length: int) -> bool:
        end = rom_addr + length
        for win_start, win_end in self.config.allowed_windows:
            if win_start <= rom_addr and end <= win_end:
                return True
        return False

    def _recompute_scan_limit(self) -> None:
        highest = 0
        for slot in range(self.config.max_slots):
            rom_addr, _ = struct.unpack_from(">II", self.redirect_table, slot * 8)
            if rom_addr != 0:
                highest = slot + 1
        self.scan_limit = highest

    def lookup_redirect(self, rom_addr: int) -> int:
        """Hot-path ROM-to-RAM redirect lookup matching SH-2E finisher/axis hooks."""
        if self.scan_limit == 0:
            return rom_addr
        for slot in range(self.scan_limit):
            entry_rom, entry_ram = struct.unpack_from(">II", self.redirect_table, slot * 8)
            if entry_rom != 0 and entry_rom == rom_addr:
                return entry_ram
        return rom_addr

    def handle_frame(self, frame: bytes) -> bytes:
        """Process one 8-byte ``0x6FF`` request through the Live Tuning dispatcher.

        Models the ``0x20..0x2F`` command namespace intercepted by
        ``lt_main_wrapper`` and returns the 8-byte ``0x6FE`` reply, rejecting
        unimplemented opcodes with ``Status.ERR_OPCODE``.
        """
        opcode, args, crc_ok = decode_request(frame)
        if not crc_ok:
            return encode_response(opcode & 0x7F, Status.ERR_CRC)
        if not (Opcode.LT_HELLO <= opcode <= Opcode.LT_READ):
            return encode_response(opcode & 0x7F, Status.ERR_OPCODE)

        status, data = self._dispatch(Opcode(opcode), args)
        return encode_response(opcode, status, data)

    def _dispatch(self, opcode: Opcode, args: bytes) -> tuple[Status, bytes]:
        zero4 = b"\x00\x00\x00\x00"

        if opcode == Opcode.LT_HELLO:
            return self._handle_hello(args)
        if opcode == Opcode.LT_UNLOCK:
            return self._handle_unlock(args)
        if opcode == Opcode.LT_READ:
            return self._handle_read(args)

        if self.locked:
            return Status.ERR_LOCKED, zero4

        if opcode == Opcode.LT_REVERT_ALL:
            return self._handle_revert_all(args)
        if opcode == Opcode.LT_MAP_PREP:
            return self._handle_map_prep(args)
        if opcode == Opcode.LT_MAP_COMMIT:
            return self._handle_map_commit(args)
        if opcode == Opcode.LT_UNMAP:
            return self._handle_unmap(args)
        if opcode == Opcode.LT_WRITE_SMALL:
            return self._handle_write_small(args)
        if opcode == Opcode.LT_STREAM_SET:
            return self._handle_stream_set(args)
        if opcode == Opcode.LT_STREAM_DATA:
            return self._handle_stream_data(args)
        if opcode == Opcode.LT_STREAM_COMMIT:
            return self._handle_stream_commit(args)
        if opcode == Opcode.LT_SCALAR_SET:
            return self._handle_scalar_set(args)
        if opcode == Opcode.LT_SCALAR_REVERT:
            return self._handle_scalar_revert(args)
        return Status.ERR_OPCODE, zero4

    def _handle_hello(self, args: bytes) -> tuple[Status, bytes]:
        page = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if page == 0:
            data = encode_hello_page0(
                self.config.protocol_version,
                self.config.pool_size,
                locked=self.locked,
                stream_active=self.stream_active,
                resp_overrun=self.resp_overrun,
                active_count=self.active_count,
            )
            return Status.OK, data
        if page == 1:
            return Status.OK, encode_hello_page1(self.config.build_fingerprint)
        if page == 2:
            return Status.OK, encode_hello_page2(
                self.config.max_slots,
                self.config.scalar_count,
                self.config.cap_flags,
            )
        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_unlock(self, args: bytes) -> tuple[Status, bytes]:
        self.prep_valid = False
        self.stream_active = False
        key, mode = struct.unpack(">IB", args)
        if mode not in (UNLOCK_MODE_UNLOCK, UNLOCK_MODE_LOCK_KEEP_RAM):
            self.locked = True
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if key != self.config.session_key:
            self.locked = True
            return Status.ERR_LOCKED, b"\x00\x00\x00\x00"
        self.locked = mode == UNLOCK_MODE_LOCK_KEEP_RAM
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_revert_all(self, args: bytes) -> tuple[Status, bytes]:
        if any(args):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        self.scan_limit = 0
        self.active_count = 0
        self.redirect_table[:] = b"\x00" * len(self.redirect_table)
        self.redirect_meta[:] = b"\x00" * len(self.redirect_meta)
        self.prep_valid = False
        self.stream_active = False
        self._restore_all_direct_scalars()
        if self.mscf_present:
            self.limiter_commit(self.active_map_slot)
        self.locked = True
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_map_prep(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        self.prep_valid = False
        slot = args[0]
        rom_addr = (args[1] << 16) | (args[2] << 8) | args[3]
        flags = args[4]

        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if (flags & ~MAP_FLAG_VALID_MASK) != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if (flags & MAP_FLAG_AXIS_U8_MONO) and (flags & MAP_FLAG_AXIS_U16_MONO):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if rom_addr == 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        existing_rom, _, _, _, _ = self.slot_info(slot)
        if existing_rom != 0:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        for _, active_rom, _, _, _ in self._active_slots():
            if active_rom == rom_addr:
                return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"

        self.prep_valid = True
        self.prep_slot = slot
        self.prep_rom_addr = rom_addr
        self.prep_flags = flags
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_map_commit(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        slot, pool_off, length = struct.unpack(">BHH", args)
        prep_ok = self.prep_valid and self.prep_slot == slot
        rom_addr = self.prep_rom_addr
        flags = self.prep_flags
        self.prep_valid = False

        if not prep_ok:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        existing_rom, _, _, _, old_gen = self.slot_info(slot)
        if existing_rom != 0:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        if not (1 <= length <= MAX_SLOT_LENGTH):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if (pool_off & 3) != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if pool_off + length > self.config.pool_size:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if (flags & MAP_FLAG_AXIS_U8_MONO) and length < 2:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if (flags & MAP_FLAG_AXIS_U16_MONO) and (length < 4 or (length & 1) != 0):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if not self._within_allowed_window(rom_addr, length):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if self._overlaps_active_slot(pool_off, length):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"

        if flags & MAP_FLAG_COPY_FLASH:
            self.pool[pool_off : pool_off + length] = self._read_rom(rom_addr, length)
        elif flags & (MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO):
            if not _check_axis_monotonic(self.pool[pool_off : pool_off + length], flags):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"

        ram_addr = self.pool_base + pool_off
        struct.pack_into(">II", self.redirect_table, slot * 8, rom_addr, ram_addr)
        struct.pack_into(
            ">HBB",
            self.redirect_meta,
            slot * 4,
            length,
            flags,
            (old_gen + 1) & 0xFF,
        )
        self.active_count += 1
        if slot + 1 > self.scan_limit:
            self.scan_limit = slot + 1
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_unmap(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        slot = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        existing_rom, _, _, _, _ = self.slot_info(slot)
        if existing_rom == 0:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"

        self.redirect_table[slot * 8 : slot * 8 + 8] = b"\x00" * 8
        self.redirect_meta[slot * 4 : slot * 4 + 3] = b"\x00\x00\x00"
        self.active_count -= 1
        self._recompute_scan_limit()
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_write_small(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        hdr, seq, val0, val1 = struct.unpack(">HBBB", args)
        pool_off = hdr >> 1
        w2 = hdr & 1
        width = 2 if w2 else 1

        if not w2 and val1 != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if w2 and (pool_off & 1) != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if pool_off + width > self.config.pool_size:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"

        axis_mask = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO
        for _, _, s_off, s_len, s_flags in self._active_slots():
            if (s_flags & axis_mask) and _ranges_overlap(pool_off, width, s_off, s_len):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if w2:
            self.pool[pool_off] = val0
            self.pool[pool_off + 1] = val1
        else:
            self.pool[pool_off] = val0
        return Status.OK, bytes((seq, 0, 0, 0))

    def _handle_stream_set(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        pool_off, length, mode = struct.unpack(">HHB", args)

        if mode == STREAM_MODE_STAGING:
            if not (1 <= length <= STAGING_SIZE):
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            if pool_off + length > self.config.pool_size:
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        elif mode == STREAM_MODE_INACTIVE_POOL:
            if not (1 <= length <= MAX_SLOT_LENGTH):
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            if (pool_off & 3) != 0:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if pool_off + length > self.config.pool_size:
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            if self._overlaps_active_slot(pool_off, length):
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        else:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        self.stream_active = True
        self.stream_mode = mode
        self.stream_pool_off = pool_off
        self.stream_length = length
        self.stream_pos = 0
        self.stream_seq = 0
        self.stream_crc = 0xFFFF
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_stream_data(self, args: bytes) -> tuple[Status, bytes]:
        if not self.stream_active:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        seq = args[0]
        chunk = args[1:5]
        remaining = self.stream_length - self.stream_pos
        if remaining <= 0:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if seq != self.stream_seq:
            return Status.ERR_SEQ, b"\x00\x00\x00\x00"
        count = min(4, remaining)
        if any(chunk[count:4]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if self.stream_mode == STREAM_MODE_STAGING:
            self.staging[self.stream_pos : self.stream_pos + count] = chunk[:count]
        else:
            dst = self.stream_pool_off + self.stream_pos
            self.pool[dst : dst + count] = chunk[:count]

        self.stream_crc = crc16_ccitt_false_update(self.stream_crc, chunk[:count])
        self.stream_pos += count
        self.stream_seq = (self.stream_seq + 1) & 0xFF
        return Status.OK, bytes((seq, 0, 0, 0))

    def _handle_stream_commit(self, args: bytes) -> tuple[Status, bytes]:
        if not self.stream_active:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"

        crc16, slot, commit_mode, pad = struct.unpack(">HBBB", args)
        mode = self.stream_mode
        pool_off = self.stream_pool_off
        length = self.stream_length
        pos = self.stream_pos
        running_crc = self.stream_crc
        self.stream_active = False

        if pad != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if pos != length:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if running_crc != crc16:
            return Status.ERR_STREAM_CRC, b"\x00\x00\x00\x00"

        axis_mask = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO

        if commit_mode == COMMIT_MODE_STAGING:
            if mode != STREAM_MODE_STAGING:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if slot == SLOT_NONE:
                if self._overlaps_active_slot(pool_off, length):
                    return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            else:
                if slot >= self.config.max_slots:
                    return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
                s_rom, s_ram, s_len, s_flags, _ = self.slot_info(slot)
                if s_rom == 0:
                    return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
                s_off = s_ram - self.pool_base
                if pool_off < s_off or (pool_off + length) > (s_off + s_len):
                    return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
                if s_flags & axis_mask:
                    if pool_off != s_off or length != s_len:
                        return Status.ERR_ARG, b"\x00\x00\x00\x00"
                    if not _check_axis_monotonic(self.staging[:length], s_flags):
                        return Status.ERR_ARG, b"\x00\x00\x00\x00"
            self.pool[pool_off : pool_off + length] = self.staging[:length]
            return Status.OK, b"\x00\x00\x00\x00"

        if commit_mode == COMMIT_MODE_PING_PONG:
            if mode != STREAM_MODE_INACTIVE_POOL:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if slot >= self.config.max_slots:
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            s_rom, _, s_len, s_flags, old_gen = self.slot_info(slot)
            if s_rom == 0:
                return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
            if length != s_len:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if (s_flags & axis_mask) and not _check_axis_monotonic(
                self.pool[pool_off : pool_off + length], s_flags
            ):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            new_ram = self.pool_base + pool_off
            struct.pack_into(">II", self.redirect_table, slot * 8, s_rom, new_ram)
            self.redirect_meta[slot * 4 + 3] = (old_gen + 1) & 0xFF
            return Status.OK, b"\x00\x00\x00\x00"

        if commit_mode == COMMIT_MODE_VERIFY_ONLY:
            if mode != STREAM_MODE_INACTIVE_POOL or slot != SLOT_NONE:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            return Status.OK, b"\x00\x00\x00\x00"

        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_scalar_set(self, args: bytes) -> tuple[Status, bytes]:
        scalar_id, sub_off, val0, val1, width_seq = struct.unpack(">BBBBB", args)
        width = 2 if (width_seq & 0x80) else 1
        seq = width_seq & 0x7F
        if width == 1 and val1 != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        value = ((val0 << 8) | val1) if width == 2 else val0

        if scalar_id < self.config.scalar_count:
            spec = self._direct_scalars[scalar_id]
            if width != spec.width or sub_off not in spec.allowed_sub_offs:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if spec.reject_zero and value == 0:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            dst = spec.shadow_off + sub_off
            if width == 1:
                self.scalar_shadow[dst] = val0
            else:
                self.scalar_shadow[dst] = val0
                self.scalar_shadow[dst + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if scalar_id == 7:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            if self.rom == "1ME3B":
                if width != 2 or sub_off not in (0, 2):
                    return Status.ERR_ARG, b"\x00\x00\x00\x00"
                dst = ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET + sub_off
                self.ms_limiter_shadow[dst] = val0
                self.ms_limiter_shadow[dst + 1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            if width != 2 or sub_off not in (0, 2, 4, 6):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            self.ms_limiter_shadow[sub_off] = val0
            self.ms_limiter_shadow[sub_off + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if scalar_id == 8:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            if self.rom == "1ME3B":
                if width != 2 or sub_off != 0:
                    return Status.ERR_ARG, b"\x00\x00\x00\x00"
                dst = ME3B_MS_THROTTLE_SHADOW_OFFSET
                self.ms_limiter_shadow[dst] = val0
                self.ms_limiter_shadow[dst + 1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            if width != 2 or sub_off != 8:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            dst = JK08A_MS_THROTTLE_SHADOW_OFFSET + sub_off
            self.ms_limiter_shadow[dst] = val0
            self.ms_limiter_shadow[dst + 1] = val1
            self.throttle_runtime_mirror[0] = val0
            self.throttle_runtime_mirror[1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if scalar_id == 9 and self.rom == "1ME3B":
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            if width != 2 or sub_off >= 32 or (sub_off & 1) != 0:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            dst = ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET + sub_off
            self.ms_limiter_shadow[dst] = val0
            self.ms_limiter_shadow[dst + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_scalar_revert(self, args: bytes) -> tuple[Status, bytes]:
        scalar_id = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if scalar_id < self.config.scalar_count:
            self._restore_direct_scalar(scalar_id)
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == 7:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            slot = self._normalized_ms_slot()
            if self.rom == "1ME3B":
                self.ms_limiter_shadow[0:4] = self.ms_fuel_cut_caps[slot]
            else:
                self.ms_limiter_shadow[0:8] = self.ms_fuel_cut_tables[slot]
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == 8:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            slot = self._normalized_ms_slot()
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[slot])
            if self.rom == "1ME3B":
                self.ms_limiter_shadow[40:42] = throttle_bytes
            else:
                self.ms_limiter_shadow[24:26] = throttle_bytes
                self.throttle_runtime_mirror[0:2] = throttle_bytes
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == 9 and self.rom == "1ME3B":
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            slot = self._normalized_ms_slot()
            self.ms_limiter_shadow[4:36] = self.ms_fuel_cut_curves[slot]
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == SCALAR_REVERT_ALL:
            self._restore_all_direct_scalars()
            if self.mscf_present:
                self.limiter_commit(self.active_map_slot)
            return Status.OK, b"\x00\x00\x00\x00"

        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_read(self, args: bytes) -> tuple[Status, bytes]:
        region, offset, length, _seq = struct.unpack(">BHBB", args)
        if not (1 <= length <= 4):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if region == READ_REGION_POOL:
            buf: bytes | bytearray = self.pool
        elif region == READ_REGION_SCALARS:
            buf = self.scalar_shadow
        elif region == READ_REGION_MS_LIMITERS:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            buf = self.ms_limiter_shadow
        elif region == READ_REGION_REDIRECT_TABLE:
            buf = bytes(self.redirect_table) + bytes(self.redirect_meta)
        else:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if offset + length > len(buf):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"

        chunk = bytes(buf[offset : offset + length]).ljust(4, b"\x00")
        return Status.OK, chunk
