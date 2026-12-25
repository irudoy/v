"""Shared types, fallback scalar layouts, errors, and helpers for VQ HR Dynamic RamTune."""

from __future__ import annotations

import hashlib
import importlib
import struct
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast, runtime_checkable

from nulz.sdk import (  # ty: ignore[import-not-found]
    LiveAllocationItem,
    LiveTuningRomMeta,
    LiveTuningTableMeta,
)

if TYPE_CHECKING:
    from tools.protocols.live_tuning_protocol import (
        HelloPage0,
        HelloPage1,
        HelloPage2,
        Opcode,
        Status,
    )

    HelloPage = HelloPage0 | HelloPage1 | HelloPage2

    class _LtpModule(Protocol):
        PROTOCOL_VERSION: int
        MAX_SLOTS: int
        MAX_SLOT_LENGTH: int
        STAGING_SIZE: int
        MAP_FLAG_COPY_FLASH: int
        MAP_FLAG_AXIS_U8_MONO: int
        MAP_FLAG_AXIS_U16_MONO: int
        CAP_MSCF_PRESENT: int
        UNLOCK_MODE_UNLOCK: int
        UNLOCK_MODE_LOCK_KEEP_RAM: int
        STREAM_MODE_STAGING: int
        STREAM_MODE_INACTIVE_POOL: int
        COMMIT_MODE_STAGING: int
        COMMIT_MODE_PING_PONG: int
        COMMIT_MODE_VERIFY_ONLY: int
        READ_REGION_POOL: int
        READ_REGION_SCALARS: int
        READ_REGION_MS_LIMITERS: int
        READ_REGION_REDIRECT_TABLE: int
        SLOT_NONE: int
        Opcode: type[Opcode]
        Status: type[Status]
        HelloPage0: type[HelloPage0]
        HelloPage1: type[HelloPage1]
        HelloPage2: type[HelloPage2]

        def response_can_id(self, base_can_id: int) -> int: ...
        def control_can_id(self, base_can_id: int) -> int: ...
        def decode_response(self, frame: bytes) -> tuple[int, int, bytes, bool]: ...
        def parse_seq_response(self, data: bytes) -> int: ...
        def crc16_ccitt_false_update(self, crc: int, data: bytes) -> int: ...
        def build_stream_set(self, pool_off: int, length: int, mode: int = ...) -> bytes: ...
        def build_stream_data(self, seq: int, data: bytes) -> bytes: ...
        def build_stream_commit(
            self, crc16: int, slot: int = ..., commit_mode: int = ...
        ) -> bytes: ...
        def build_hello(self, page: int = ...) -> bytes: ...
        def parse_hello_page0(self, data: bytes) -> HelloPage0: ...
        def parse_hello_page1(self, data: bytes) -> HelloPage1: ...
        def parse_hello_page2(self, data: bytes) -> HelloPage2: ...
        def build_unlock(self, key: int, mode: int = ...) -> bytes: ...
        def build_revert_all(self) -> bytes: ...
        def build_map_prep(self, slot: int, rom_addr: int, flags: int = ...) -> bytes: ...
        def build_map_commit(self, slot: int, pool_off: int, length: int) -> bytes: ...
        def build_unmap(self, slot: int) -> bytes: ...
        def build_write_small(
            self, pool_off: int, value: int, width: int = ..., seq: int = ...
        ) -> bytes: ...
        def build_scalar_set(
            self,
            scalar_id: int,
            sub_off: int,
            value: int,
            width: int = ...,
            seq: int = ...,
        ) -> bytes: ...
        def build_scalar_revert(self, scalar_id: int) -> bytes: ...
        def build_read(
            self, region: int, offset: int, length: int = ..., seq: int = ...
        ) -> bytes: ...
        def parse_read_response(self, data: bytes, length: int) -> bytes: ...
        def parse_redirect_entry(self, entry: bytes) -> tuple[int, int]: ...
        def parse_redirect_meta(self, meta: bytes) -> tuple[int, int, int]: ...

    class CanController(Protocol):
        def send_can_frame(
            self,
            arb_id: int,
            data: bytes,
            *,
            command: str = ...,
        ) -> object: ...


_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(
        f"{__package__}.protocols" if (__package__ is not None and __package__) else "protocols"
    ),
)

VQ_LIVE_TUNING_PROVIDER_ID = "vq.ramtune_v1"
VQ_LIVE_TUNING_PROTOCOL = "vq_ramtune_v1"
VQ_LIVE_TUNING_SUPPORTED_ECUS: tuple[str, ...] = (
    "JK08A",
    "JK00A",
    "JK03A",
    "JK03B",
    "1ME3B",
)

DEFAULT_POOL_BASE = 0xFFFF6400
ME3B_POOL_BASE = 0xFFFF1180
_POOL_BASE_BY_ROM: dict[str, int] = {
    "1ME3B": ME3B_POOL_BASE,
}
LTCF_CONFIG_ADDR = 0x000DBF00
ME3B_LTCF_CONFIG_ADDR = 0x00142300
_LTCF_CONFIG_ADDR_BY_ROM: dict[str, int] = {
    "1ME3B": ME3B_LTCF_CONFIG_ADDR,
}
LTCF_MAGIC = b"LTCF"
LTCF_INTEGRITY = b"LT01"

DEFAULT_TIMEOUT_S = 0.5
DEFAULT_MAX_RETRIES = 2

_DEFAULT_MAX_SLOTS = 16
_DEFAULT_MAX_SLOT_LENGTH = 1024
_DEFAULT_STAGING_SIZE = 64
_DEFAULT_UNLOCK_MODE_UNLOCK = 0

_POOL_CAPABILITIES = frozenset(
    {"2d_finisher", "explicit_1d", "explicit_axis", "hooked_implicit_1d"}
)
_SCALAR_CAPABILITIES = frozenset({"direct_scalar", "ms_limiter_shadow"})

_DISCONNECTED = object()


@dataclass(frozen=True)
class VqDirectScalarMeta:
    """VQ RamTune v1 direct scalar or MSCF limiter shadow descriptor."""

    scalar_id: int
    name: str
    rom_addr: int | None
    shadow_off: int
    width: int
    total_bytes: int
    allowed_sub_offs: tuple[int, ...] = (0,)
    reject_zero: bool = False
    requires_mscf: bool = False


@dataclass(frozen=True)
class _VqSlotAllocation:
    """Internal VQ RamTune v1 pool redirect slot state."""

    slot: int
    rom_addr: int
    pool_off: int
    length: int
    flags: int
    gen: int
    table_name: str

    def to_allocation_item(self) -> LiveAllocationItem:
        return LiveAllocationItem(
            item_id=f"slot:{self.slot}",
            table_name=self.table_name,
            rom_addr=self.rom_addr,
            length=self.length,
            state="active",
            detail=f"slot #{self.slot}, pool +0x{self.pool_off:04X}",
            protocol_meta={
                "slot": self.slot,
                "pool_off": self.pool_off,
                "flags": self.flags,
                "gen": self.gen,
            },
        )


def _parse_vq_direct_scalars(
    rom_meta: LiveTuningRomMeta | None,
) -> tuple[VqDirectScalarMeta, ...]:
    if rom_meta is None:
        return ()
    pm = getattr(rom_meta, "protocol_meta", None) or {}
    raw_list = pm.get("direct_scalars") or ()
    out: list[VqDirectScalarMeta] = []
    for item in raw_list:
        if isinstance(item, VqDirectScalarMeta):
            out.append(item)
            continue
        if not isinstance(item, Mapping):
            continue
        rom_addr_raw = item.get("rom_addr")
        width = int(item.get("width", 1))
        total_raw = item.get("total_bytes")
        allowed_raw = item.get("allowed_sub_offs")
        out.append(
            VqDirectScalarMeta(
                scalar_id=int(item["scalar_id"]),
                name=str(item.get("name", "")),
                rom_addr=int(rom_addr_raw) if rom_addr_raw is not None else None,
                shadow_off=int(item.get("shadow_off", 0)),
                width=width,
                total_bytes=int(total_raw) if total_raw is not None else width,
                allowed_sub_offs=(
                    tuple(int(off) for off in allowed_raw) if allowed_raw is not None else (0,)
                ),
                reject_zero=bool(item.get("reject_zero", False)),
                requires_mscf=bool(item.get("requires_mscf", False)),
            )
        )
    return tuple(out)


def _table_vq_fields(
    meta: LiveTuningTableMeta | None,
) -> tuple[str, int | None, int | None, tuple[int, ...], str | None, int | None]:
    if meta is None:
        return ("flash_only", None, None, (), None, None)
    pm = getattr(meta, "protocol_meta", None) or {}
    ctx_sel = getattr(meta, "context_selector", None) or {}
    cap = str(pm.get("capability") or ("flash_only" if not meta.is_live_tunable else meta.mode))
    scalar_id_raw = pm.get("scalar_id")
    sub_off_raw = pm.get("sub_off")
    linked_raw = pm.get("linked_addresses") or ()
    map_slot_raw = ctx_sel.get("active_map_slot")
    raw_mono = meta.axis_mono
    axis_mono = str(raw_mono) if raw_mono is not None else None
    return (
        cap,
        int(scalar_id_raw) if scalar_id_raw is not None else None,
        int(sub_off_raw) if sub_off_raw is not None else None,
        tuple(int(addr) for addr in linked_raw),
        axis_mono,
        int(map_slot_raw) if map_slot_raw is not None else None,
    )


# Fallback direct-scalar layout for synthetic ROM definitions that omit
# ``live_tuning.protocol_meta.direct_scalars``; matches the vq_ramtune_v1 wire specification.
_FALLBACK_SCALAR_SPECS: dict[int, VqDirectScalarMeta] = {
    0: VqDirectScalarMeta(
        scalar_id=0,
        name="maf_fuel_k_value",
        rom_addr=0x00009284,
        shadow_off=0x00,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    1: VqDirectScalarMeta(
        scalar_id=1,
        name="maf_scaling_factor",
        rom_addr=0x00008A27,
        shadow_off=0x02,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    2: VqDirectScalarMeta(
        scalar_id=2,
        name="base_fuel_schedule_reference",
        rom_addr=0x00009534,
        shadow_off=0x04,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    3: VqDirectScalarMeta(
        scalar_id=3,
        name="injector_latency_14v",
        rom_addr=0x00008C9E,
        shadow_off=0x06,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    4: VqDirectScalarMeta(
        scalar_id=4,
        name="injector_latency_voltage_slope",
        rom_addr=0x000084F6,
        shadow_off=0x07,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    5: VqDirectScalarMeta(
        scalar_id=5,
        name="injector_min_pulse_precursor",
        rom_addr=0x000094E8,
        shadow_off=0x08,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    6: VqDirectScalarMeta(
        scalar_id=6,
        name="injector_min_pulse_affine_floor",
        rom_addr=0x000091DA,
        shadow_off=0x0A,
        width=2,
        total_bytes=8,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        requires_mscf=False,
    ),
    7: VqDirectScalarMeta(
        scalar_id=7,
        name="rev_limit_fuel_cut",
        rom_addr=None,
        shadow_off=0x00,
        width=2,
        total_bytes=8,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        requires_mscf=True,
    ),
    8: VqDirectScalarMeta(
        scalar_id=8,
        name="rev_limit_throttle_cut",
        rom_addr=None,
        shadow_off=0x10,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(8,),
        reject_zero=False,
        requires_mscf=True,
    ),
}

_FALLBACK_1ME3B_SCALAR_SPECS: dict[int, VqDirectScalarMeta] = {
    0: VqDirectScalarMeta(
        scalar_id=0,
        name="maf_fuel_k_value",
        rom_addr=0x00009170,
        shadow_off=0x00,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    1: VqDirectScalarMeta(
        scalar_id=1,
        name="maf_scaling_factor",
        rom_addr=0x00008965,
        shadow_off=0x02,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    2: VqDirectScalarMeta(
        scalar_id=2,
        name="base_fuel_schedule_reference",
        rom_addr=0x000094D4,
        shadow_off=0x04,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    3: VqDirectScalarMeta(
        scalar_id=3,
        name="injector_latency_14v",
        rom_addr=0x00008B79,
        shadow_off=0x06,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    4: VqDirectScalarMeta(
        scalar_id=4,
        name="injector_latency_voltage_slope",
        rom_addr=0x00008493,
        shadow_off=0x07,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    5: VqDirectScalarMeta(
        scalar_id=5,
        name="injector_min_pulse_precursor",
        rom_addr=0x00009492,
        shadow_off=0x08,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    6: VqDirectScalarMeta(
        scalar_id=6,
        name="injector_min_pulse_affine_floor",
        rom_addr=0x00009096,
        shadow_off=0x0A,
        width=2,
        total_bytes=8,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        requires_mscf=False,
    ),
    7: VqDirectScalarMeta(
        scalar_id=7,
        name="rev_limit_fuel_cut_caps",
        rom_addr=None,
        shadow_off=0x00,
        width=2,
        total_bytes=4,
        allowed_sub_offs=(0, 2),
        reject_zero=False,
        requires_mscf=True,
    ),
    8: VqDirectScalarMeta(
        scalar_id=8,
        name="rev_limit_throttle_cut",
        rom_addr=None,
        shadow_off=0x28,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=True,
    ),
    9: VqDirectScalarMeta(
        scalar_id=9,
        name="rev_limit_fuel_cut_curves",
        rom_addr=None,
        shadow_off=0x04,
        width=2,
        total_bytes=32,
        allowed_sub_offs=tuple(range(0, 32, 2)),
        reject_zero=False,
        requires_mscf=True,
    ),
}

_FALLBACK_SCALAR_SPECS_BY_ROM: dict[str, dict[int, VqDirectScalarMeta]] = {
    "1ME3B": _FALLBACK_1ME3B_SCALAR_SPECS,
}


def _import_live_tuning_protocol() -> _LtpModule:
    """Resolve the bundled ``live_tuning_protocol`` module in zip, dir, or repo mode."""
    pkg = __package__ if (__package__ is not None and __package__) else ""
    candidates = (
        *((f"{pkg}.vq_protocols.live_tuning_protocol",) if pkg else ()),
        "vq_protocols.live_tuning_protocol",
        "tools.protocols.live_tuning_protocol",
    )
    for mod_name in candidates:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        return cast("_LtpModule", mod)
    raise RuntimeError(
        "live_tuning_protocol module is not bundled or installed; "
        "rebuild the nulz.vq plugin archive"
    )


class LiveTuningTransportError(RuntimeError):
    """Base error for VQ HR Live Tuning CAN transport failures."""


class LiveTuningTimeoutError(LiveTuningTransportError, TimeoutError):
    """Raised when the ECU does not reply on ``base + 0x0E`` within the timeout."""


class LiveTuningProtocolError(LiveTuningTransportError):
    """Raised on malformed responses, CRC errors, or unexpected ECU error statuses."""


def default_session_key_for_fingerprint(fingerprint: int) -> int:
    """Derive the deterministic non-zero 32-bit session key from a build fingerprint."""
    if type(fingerprint) is not int or not (0 <= fingerprint <= 0xFFFFFFFF):
        raise ValueError(f"build fingerprint must be u32, got {fingerprint!r}")
    digest = hashlib.sha256(b"VQ-LIVE-TUNING-KEY-V1:" + struct.pack(">I", fingerprint)).digest()
    key = int.from_bytes(digest[:4], "big")
    return key if key != 0 else 0xA55A5AA5


@runtime_checkable
class LiveTuningTransportProvider(Protocol):
    """Protocol implemented by CAN or simulated ``vq_ramtune_v1`` transports."""

    def hello(self, page: int) -> HelloPage: ...

    def unlock(self, key: int, mode: int = _DEFAULT_UNLOCK_MODE_UNLOCK) -> int: ...

    def revert_all(self) -> int: ...

    def map_slot(  # noqa: PLR0913, PLR0917
        self,
        slot: int,
        rom_addr: int,
        pool_off: int,
        length: int,
        flags: int,
        initial_bytes: bytes | None = None,
    ) -> int: ...

    def unmap_slot(self, slot: int) -> int: ...

    def write_small(self, pool_off: int, data: bytes, seq: int) -> int: ...

    def write_staging(self, slot: int, pool_off: int, data: bytes) -> int: ...

    def write_ping_pong(self, slot: int, new_pool_off: int, data: bytes) -> int: ...

    def scalar_set(
        self,
        scalar_id: int,
        sub_off: int,
        data: bytes,
        seq: int,
    ) -> int: ...

    def scalar_revert(self, scalar_id: int) -> int: ...

    def read_bytes(self, region: int, offset: int, length: int) -> bytes: ...

    def discover_slots(self) -> list[tuple[int, int, int, int, int, int]]: ...

    def default_session_key_for_fingerprint(self, fingerprint: int) -> int: ...


@dataclass(frozen=True)
class _OwnedRegion:
    rom_addr: int
    byte_length: int
    table_id: str | None
    table_name: str
    capability: str
    scalar_id: int | None = None
    sub_off: int | None = None
    linked_addresses: tuple[int, ...] = ()
    mirror_addresses: tuple[int, ...] = ()
    axis_mono: str | None = None
    map_slot: int | None = None
    element_width: int = 1


def _status_name(ltp: _LtpModule, code: int) -> str:
    try:
        return str(ltp.Status(code).name)
    except ValueError:
        return f"STATUS_{code}"


def _status_or_none(ltp: _LtpModule, code: int) -> Status | None:
    try:
        return ltp.Status(code)
    except ValueError:
        return None


def _is_axis_monotonic(data: bytes | bytearray, axis_mono: str | None) -> bool:
    if axis_mono == "u8":
        if len(data) < 2:
            return False
        return all(data[i] <= data[i + 1] for i in range(len(data) - 1))
    if axis_mono == "u16":
        if len(data) < 4 or (len(data) & 1) != 0:
            return False
        values = struct.unpack(f">{len(data) // 2}H", data)
        return all(values[i] <= values[i + 1] for i in range(len(values) - 1))
    return False


def _coalesce_runs(rel_offsets: list[int]) -> list[tuple[int, int]]:
    """Coalesce sorted relative byte offsets into half-open ``(start, end)`` runs."""
    if not rel_offsets:
        return []
    ordered = sorted(set(rel_offsets))
    runs: list[tuple[int, int]] = []
    start = ordered[0]
    prev = start
    for pos in ordered[1:]:
        if pos == prev + 1:
            prev = pos
        else:
            runs.append((start, prev + 1))
            start = pos
            prev = pos
    runs.append((start, prev + 1))
    return runs


def _extract_rom_ltcf_fingerprint(
    image: bytes | bytearray,
    *,
    config_addr: int = LTCF_CONFIG_ADDR,
) -> int | None:
    """Return the 32-bit ``LTCF v1`` build fingerprint embedded in ``image``, if present."""
    if config_addr < 0 or len(image) < config_addr + 0x18:
        return None
    if image[config_addr : config_addr + 4] != LTCF_MAGIC:
        return None
    if image[config_addr + 0x14 : config_addr + 0x18] != LTCF_INTEGRITY:
        return None
    (fingerprint,) = struct.unpack_from(">I", image, config_addr + 0x0C)
    return fingerprint if fingerprint != 0 else None
