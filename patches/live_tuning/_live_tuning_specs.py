"""Live Tuning (`LTCF` v1) ROM layout constants and direct-scalar specifications."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from tools.protocols.live_tuning_protocol import MAX_SLOTS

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


def normalize_rom(rom: str) -> str:
    key = str(rom).upper()
    if key in JK08A_COMPAT_ROMS:
        return "JK08A"
    if key == "1ME3B":
        return "1ME3B"
    raise ValueError(f"unsupported Live Tuning ROM {rom!r}")


_normalize_rom = normalize_rom


def scalars_for_rom(rom: str) -> tuple[DirectScalarSpec, ...]:
    """Return the complete DirectScalarSpec tuple (direct + MSCF) for ``rom``."""
    canonical = normalize_rom(rom)
    if canonical == "JK08A":
        return JK08A_DIRECT_SCALARS
    return ME3B_DIRECT_SCALARS


def static_scalars_for_rom(rom: str) -> tuple[DirectScalarSpec, ...]:
    """Return the Flash-backed static direct scalar prefix for ``rom``."""
    canonical = normalize_rom(rom)
    if canonical == "JK08A":
        return JK08A_DIRECT_SCALARS[:JK08A_STATIC_SCALAR_COUNT]
    return ME3B_DIRECT_SCALARS[:ME3B_STATIC_SCALAR_COUNT]


def derive_session_key(fingerprint: int) -> int:
    """Derive a deterministic, non-zero 32-bit session key from a build fingerprint."""
    if type(fingerprint) is not int or not (0 <= fingerprint <= 0xFFFFFFFF):
        raise ValueError(f"build fingerprint must be u32, got {fingerprint!r}")
    digest = hashlib.sha256(b"VQ-LIVE-TUNING-KEY-V1:" + struct.pack(">I", fingerprint)).digest()
    key = int.from_bytes(digest[:4], "big")
    return key if key != 0 else 0xA55A5AA5
