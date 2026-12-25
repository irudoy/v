"""Live Tuning (`LTCF` v1) configuration validation and binary codecs."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from patches.live_tuning._live_tuning_specs import (
    CONFIG_INTEGRITY,
    CONFIG_MAGIC,
    CONFIG_SIZE,
    JK08A_ALLOWED_WINDOWS,
    JK08A_DEFAULT_BUILD_FINGERPRINT,
    JK08A_DIRECT_SCALARS,
    JK08A_POOL_SIZE,
    JK08A_STATIC_SCALAR_COUNT,
    MAX_SCALAR_RECORDS,
    MAX_WINDOWS,
    ME3B_ALLOWED_WINDOWS,
    ME3B_DEFAULT_BUILD_FINGERPRINT,
    ME3B_POOL_SIZE,
    ME3B_STATIC_SCALAR_COUNT,
    SCALAR_FLAG_REJECT_ZERO,
    SCALAR_RECORD_SIZE,
    SCALAR_SHADOW_SIZE,
    SCALAR_TABLE_SIZE,
    DirectScalarSpec,
    derive_session_key,
    normalize_rom,
)
from tools.protocols.live_tuning_protocol import (
    CAP_AXIS_MONO_CHECK,
    CAP_DUAL_MAF,
    CAP_MSCF_PRESENT,
    CAP_VALID_MASK,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_AXIS_U16_MONO,
    MAX_SLOTS,
    PROTOCOL_VERSION,
)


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
            "LTCF structural fields differ from the JK08A contract: " + ", ".join(mismatched)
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
            "LTCF structural fields differ from the 1ME3B contract: " + ", ".join(mismatched)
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
    canonical = normalize_rom(rom)
    if canonical == "JK08A":
        fp = JK08A_DEFAULT_BUILD_FINGERPRINT if build_fingerprint is None else build_fingerprint
        return default_jk08a_config(
            mscf_present=mscf_present,
            dual_maf=dual_maf,
            build_fingerprint=fp,
            session_key=session_key,
        )
    fp = ME3B_DEFAULT_BUILD_FINGERPRINT if build_fingerprint is None else build_fingerprint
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
    canonical = normalize_rom(rom)
    if canonical == "JK08A":
        return require_jk08a_structural_config(cfg)
    return require_1me3b_structural_config(cfg)


def _validate_allowed_windows(allowed_windows: tuple[tuple[int, int], ...]) -> None:
    if not (1 <= len(allowed_windows) <= MAX_WINDOWS):
        raise ValueError(
            f"allowed_windows must contain 1..{MAX_WINDOWS} entries, got {len(allowed_windows)}"
        )
    prev_end = 0
    for idx, window in enumerate(allowed_windows):
        if len(window) != 2:
            raise ValueError(f"window[{idx}] must be (start, end)")
        start, end = window
        if not (0 < start < end <= 0x01000000):
            raise ValueError(f"window[{idx}] [{start:#x}, {end:#x}) outside valid 24-bit ROM range")
        if start < prev_end:
            raise ValueError(
                f"window[{idx}] [{start:#x}, {end:#x}) is not sorted/disjoint after {prev_end:#x}"
            )
        prev_end = end


def validate_config(cfg: LiveTuningConfig) -> None:
    """Validate all ``LTCF v1`` structural and fail-closed bounds invariants."""
    if cfg.protocol_version != PROTOCOL_VERSION:
        raise ValueError(f"protocol_version must be {PROTOCOL_VERSION}, got {cfg.protocol_version}")
    if not (1 <= cfg.max_slots <= MAX_SLOTS):
        raise ValueError(f"max_slots must be 1..{MAX_SLOTS}, got {cfg.max_slots}")
    if not (0 <= cfg.scalar_count <= MAX_SCALAR_RECORDS):
        raise ValueError(f"scalar_count must be 0..{MAX_SCALAR_RECORDS}, got {cfg.scalar_count}")
    if (cfg.cap_flags & CAP_MSCF_PRESENT) and cfg.scalar_count > 7:
        raise ValueError(
            f"scalar_count cannot exceed 7 when MSCF limiters occupy IDs 7+, got {cfg.scalar_count}"
        )
    if not (4 <= cfg.pool_size <= 0x8000) or (cfg.pool_size & 3) != 0:
        raise ValueError(
            f"pool_size must be a 4-byte-aligned value in 4..32768, got {cfg.pool_size}"
        )
    if (cfg.cap_flags & ~CAP_VALID_MASK) != 0:
        raise ValueError(f"unknown cap_flags bits set: {cfg.cap_flags:#06x}")
    if not (1 <= cfg.build_fingerprint <= 0xFFFFFFFF):
        raise ValueError(f"build_fingerprint must be non-zero u32, got {cfg.build_fingerprint:#x}")
    if not (1 <= cfg.session_key <= 0xFFFFFFFF):
        raise ValueError(f"session_key must be non-zero u32, got {cfg.session_key:#x}")
    _validate_allowed_windows(cfg.allowed_windows)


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
    if len(raw) != CONFIG_SIZE:
        raise RuntimeError(f"encoded LTCF config is {len(raw)} bytes, expected {CONFIG_SIZE}")
    return raw


def decode_config(data: bytes) -> LiveTuningConfig:
    """Deserialize and validate a 128-byte ``LTCF v1`` ROM configuration record."""
    raw = bytes(data)
    if len(raw) != CONFIG_SIZE:
        raise ValueError(f"LTCF config record must be {CONFIG_SIZE} bytes, got {len(raw)}")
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


def _validate_scalar_identity(expected_id: int, spec: DirectScalarSpec) -> int:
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
    return spec.rom_addr


def _validate_scalar_layout(spec: DirectScalarSpec) -> int:
    total_bytes = spec.total_bytes if spec.total_bytes is not None else spec.width
    if spec.width not in (1, 2):
        raise ValueError(f"scalar {spec.name!r} width must be 1 or 2")
    if total_bytes < spec.width or (total_bytes % spec.width) != 0:
        raise ValueError(
            f"scalar {spec.name!r} total_bytes={total_bytes} incompatible with width={spec.width}"
        )
    expected_sub_offs = tuple(range(0, total_bytes, spec.width))
    if spec.allowed_sub_offs != expected_sub_offs:
        raise ValueError(
            f"scalar {spec.name!r} allowed_sub_offs={spec.allowed_sub_offs} "
            f"must equal {expected_sub_offs}"
        )
    if spec.shadow_off + total_bytes > SCALAR_SHADOW_SIZE:
        raise ValueError(f"scalar {spec.name!r} exceeds {SCALAR_SHADOW_SIZE}-byte shadow block")
    if spec.width == 2 and (spec.shadow_off & 1) != 0:
        raise ValueError(
            f"u16 scalar {spec.name!r} shadow_off {spec.shadow_off:#x} must be 2-byte aligned"
        )
    return total_bytes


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
            f"scalar table supports at most {MAX_SCALAR_RECORDS} records, got {len(scalars)}"
        )
    out = bytearray()
    for expected_id, spec in enumerate(scalars):
        rom_addr = _validate_scalar_identity(expected_id, spec)
        total_bytes = _validate_scalar_layout(spec)
        flags = SCALAR_FLAG_REJECT_ZERO if spec.reject_zero else 0
        out.extend(
            struct.pack(
                ">IBBBB",
                rom_addr,
                spec.shadow_off,
                total_bytes,
                spec.width,
                flags,
            )
        )
    out.extend(b"\x00" * (SCALAR_TABLE_SIZE - len(out)))
    if len(out) != SCALAR_TABLE_SIZE:
        raise RuntimeError(
            f"encoded scalar table is {len(out)} bytes, expected {SCALAR_TABLE_SIZE}"
        )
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
