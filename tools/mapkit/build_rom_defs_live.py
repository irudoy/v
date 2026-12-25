"""Live-tuning classification and metadata annotation for JSON ROM definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from patches import runtime_targets
from patches.live_tuning import live_tuning as live_tuning_patch
from patches.map_switching import map_switching_layout
from tools.mapkit import (
    definition_model,
    editor_ranges,
    vq37_native_tables,
)
from tools.protocols import live_tuning_protocol

_LIVE_TUNING_PROTOCOL = "vq_ramtune_v1"
_DUAL_MAF_BANK1_ADDR = 0x00014274
_DUAL_MAF_BANK2_ADDR = 0x000141F4
_DUAL_MAF_LINKED: dict[int, tuple[int, ...]] = {
    _DUAL_MAF_BANK1_ADDR: (_DUAL_MAF_BANK2_ADDR,),
    _DUAL_MAF_BANK2_ADDR: (_DUAL_MAF_BANK1_ADDR,),
}
_ME3B_DUAL_MAF_BANK1_ADDR = 0x00015996
_ME3B_DUAL_MAF_BANK2_ADDR = 0x00015916
_ME3B_DUAL_MAF_LINKED: dict[int, tuple[int, ...]] = {
    _ME3B_DUAL_MAF_BANK1_ADDR: (_ME3B_DUAL_MAF_BANK2_ADDR,),
    _ME3B_DUAL_MAF_BANK2_ADDR: (_ME3B_DUAL_MAF_BANK1_ADDR,),
}
# Verified direct-indexed 1ME3B native arrays in 0x000B2F2C that read via
# mov.w @(r0, rN) without invoking any of the 39 hooked interpolation routines.
_ME3B_DIRECT_MEMORY_NATIVE_ADDRS: frozenset[int] = frozenset(
    {
        0x00015D54,
        0x00016AF6,
    }
)
# Tables and axes with verified direct Flash reads outside the hooked
# interpolation routines (ETCS/DBW primary + validation copies and the Ignition
# Engine Load axis whose terminal breakpoint is read directly by
# ignition_bfs_ramp_builder).
_JK08A_DIRECT_READ_FLASH_ONLY_ADDRS: frozenset[int] = frozenset(
    {
        0x0000E98E,  # Requested Torque Conversion by QH0 (primary)
        0x000175C8,  # Requested Torque Conversion by QH0 (validation mirror)
        0x00011D0C,  # Requested Torque Conversion by QH0 Y-axis (primary)
        0x00018716,  # Requested Torque Conversion by QH0 Y-axis (validation mirror)
        0x00013202,  # Throttle Angle-to-Area Conversion (primary)
        0x00018766,  # Throttle Angle-to-Area Conversion (validation mirror)
        0x00011EBE,  # Ignition Engine Load X-axis (direct top-breakpoint read at 0x0004BCD0)
    }
)
_ME3B_DIRECT_READ_FLASH_ONLY_ADDRS: frozenset[int] = frozenset(
    {
        0x0000FA7C,  # Requested Torque Conversion by QH0 (primary)
        0x00019C34,  # Requested Torque Conversion by QH0 (validation mirror)
        0x00013561,  # Requested Torque Conversion by QH0 Y-axis (primary)
        0x0001B018,  # Requested Torque Conversion by QH0 Y-axis (validation mirror)
        0x00014832,  # Throttle Angle-to-Area Conversion (primary)
        0x0001B078,  # Throttle Angle-to-Area Conversion (validation mirror)
        0x00013716,  # Ignition Engine Load X-axis (direct top-breakpoint clamp at 0x000743B8)
    }
)
_PARENT_LIVE_AXIS_CAPS: frozenset[str] = frozenset(
    {"2d_finisher", "explicit_1d", "ms_limiter_shadow"}
)
_AXIS_MONO_BY_STORAGE: dict[str, str] = {
    "uint8": "u8",
    "uint16": "u16",
}
_VQ_LIVE_SAFETY_SEMANTICS: tuple[str, ...] = (
    "engine_speed",
    "knock_retard",
    "afr_b1",
    "afr_b2",
    "total_fuel_trim_b1",
    "total_fuel_trim_b2",
    "coolant_temp",
)


@dataclass(frozen=True)
class LiveTableCandidate:
    address: int
    byte_len: int
    model: dict[str, Any] | None
    x_axis: dict[str, Any] | None
    is_axisview: bool
    storage_type: str
    length: int


def _axis_byte_len(axis: dict[str, Any]) -> int:
    return editor_ranges.STORAGE_BYTES[axis["storage_type"]] * int(axis["length"])


def _table_byte_len(table: dict[str, Any]) -> int:
    if table["type"] == "Switch":
        lengths: list[int] = []
        for st in table.get("states") or ():
            segs = st.get("segments")
            if segs:
                lengths.append(sum(len(bytes.fromhex(seg["data_hex"])) for seg in segs))
            else:
                lengths.append(len(bytes.fromhex(st["data_hex"])))
        return max(lengths)
    return (
        editor_ranges.STORAGE_BYTES[table["storage_type"]]
        * int(table.get("size_x", 1))
        * int(table.get("size_y", 1))
    )


def _in_allowed_windows(windows: tuple[tuple[int, int], ...], address: int, byte_len: int) -> bool:
    return byte_len > 0 and any(
        start <= address and address + byte_len <= end for start, end in windows
    )


def _live_table_meta(
    capability: str,
    *,
    axis_mono: str | None = None,
    scalar: tuple[int, int] | None = None,
    linked_addresses: list[int] | None = None,
    map_slot: int | None = None,
) -> dict[str, Any]:
    if capability == "flash_only":
        return {"live_tunable": False, "mode": "flash_only"}
    mode = (
        "direct_scalar" if capability in ("direct_scalar", "ms_limiter_shadow") else "ram_overlay"
    )
    proto: dict[str, Any] = {"capability": capability}
    if scalar is not None:
        proto["scalar_id"], proto["sub_off"] = scalar
    if linked_addresses is not None and linked_addresses:
        proto["linked_addresses"] = list(linked_addresses)
    out: dict[str, Any] = {
        "live_tunable": True,
        "mode": mode,
        "protocol_meta": proto,
    }
    if axis_mono is not None:
        out["axis_mono"] = axis_mono
    if map_slot is not None:
        out["context_selector"] = {"active_map_slot": map_slot}
    return out


def _serialize_direct_scalars(
    specs: tuple[live_tuning_patch.DirectScalarSpec, ...],
) -> list[dict[str, Any]]:
    return [
        {
            "scalar_id": spec.scalar_id,
            "name": spec.name,
            "rom_addr": spec.rom_addr,
            "shadow_off": spec.shadow_off,
            "width": spec.width,
            "total_bytes": spec.total_bytes,
            "allowed_sub_offs": list(spec.allowed_sub_offs),
            "reject_zero": spec.reject_zero,
            "requires_mscf": spec.requires_mscf,
        }
        for spec in specs
    ]


def _load_7mfk_live_tuning_context() -> dict[str, Any]:
    """Build exact 7MFK live-tuning classification tables from patch owners."""
    cfg = live_tuning_patch.default_jk08a_config()
    ms_layout = map_switching_layout.load_layout()

    scalar_by_name = {spec.name: spec for spec in live_tuning_patch.JK08A_DIRECT_SCALARS}
    direct_scalars = tuple(
        spec
        for spec in live_tuning_patch.JK08A_DIRECT_SCALARS
        if not spec.requires_mscf and spec.rom_addr is not None
    )

    ms_limiters: dict[int, tuple[int, int, int]] = {}
    hooked_implicit_1d: set[int] = {_DUAL_MAF_BANK1_ADDR, _DUAL_MAF_BANK2_ADDR}
    for family in ms_layout.families:
        if family.key in ("rev_limit_fuel_cut", "rev_limit_throttle_cut"):
            spec = scalar_by_name[family.key]
            sub_off = int(family.selected_offset)
            for slot_idx, addr in enumerate(family.all_slot_addresses):
                ms_limiters[addr] = (spec.scalar_id, sub_off, slot_idx)
        elif family.adapter in ("full_dfco_adapter", "idle_ignition_adapter"):
            hooked_implicit_1d.update(family.all_slot_addresses)

    rom_meta = {
        "protocol": _LIVE_TUNING_PROTOCOL,
        "allowed_windows": [[start, end] for start, end in cfg.allowed_windows],
        "capabilities": ["ram_overlay", "direct_scalar", "ms_limiter_shadow"],
        "bus_coexistence": "shared_can_control",
        "safety_semantics": list(_VQ_LIVE_SAFETY_SEMANTICS),
        "protocol_meta": {
            "config_addr": live_tuning_patch.JK08A_CONFIG_ADDR,
            "pool_size": cfg.pool_size,
            "pool_base": live_tuning_patch.JK08A_POOL_BASE,
            "max_slots": cfg.max_slots,
            "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
            "staging_size": live_tuning_protocol.STAGING_SIZE,
            "direct_scalars": _serialize_direct_scalars(live_tuning_patch.JK08A_DIRECT_SCALARS),
        },
    }
    return {
        "rom_meta": rom_meta,
        "allowed_windows": cfg.allowed_windows,
        "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
        "direct_scalars": direct_scalars,
        "ms_limiters": ms_limiters,
        "hooked_implicit_1d": frozenset(hooked_implicit_1d),
        "all_implicit_1d_hooked": False,
        "native_hooked_2d": frozenset(),
        "native_hooked_1d_explicit": frozenset(),
        "native_hooked_1d_implicit": frozenset(),
        "dual_maf_linked": _DUAL_MAF_LINKED,
        "direct_read_flash_only_addrs": _JK08A_DIRECT_READ_FLASH_ONLY_ADDRS,
    }


def _load_1me3b_live_tuning_context() -> dict[str, Any]:
    """Build exact 1ME3B live-tuning classification tables from patch owners."""
    cfg = live_tuning_patch.default_1me3b_config()
    target = runtime_targets.load_runtime_target("1ME3B")
    ms_layout = target.map_layout

    scalar_by_name = {spec.name: spec for spec in live_tuning_patch.ME3B_DIRECT_SCALARS}
    direct_scalars = tuple(
        spec
        for spec in live_tuning_patch.ME3B_DIRECT_SCALARS
        if not spec.requires_mscf and spec.rom_addr is not None
    )

    ms_limiters: dict[int, tuple[int, int, int]] = {}
    ms_slots_by_canon: dict[int, tuple[int, ...]] = {}
    for family in ms_layout.families:
        ms_slots_by_canon[family.canonical_address] = family.all_slot_addresses
        if family.key in (
            "rev_limit_fuel_cut_caps",
            "rev_limit_fuel_cut_curves",
            "rev_limit_throttle_cut",
        ):
            spec = scalar_by_name[family.key]
            sub_off = int(family.selected_offset)
            for slot_idx, addr in enumerate(family.all_slot_addresses):
                ms_limiters[addr] = (spec.scalar_id, sub_off, slot_idx)

    # All 39 fused interpolation routines (20 2D + 9 explicit 1D + 10 implicit 1D)
    # are hooked on 1ME3B. Target-native VQ37 tables in vq37-native-tables.toml
    # emit with family="direct-row-major" / "direct-indexed" even when accessed
    # through those 39 routines; classify each native table (and its Map 2..5
    # copies) by its verified lookup mechanism, excluding unhooked 1x1 scalars
    # and direct-indexed arrays.
    native_1m = vq37_native_tables.load_registry()["1ME3B"]
    native_hooked_2d: set[int] = set()
    native_hooked_1d_explicit: set[int] = set()
    native_hooked_1d_implicit: set[int] = set()
    for tbl in native_1m.tables:
        if tbl.address in ms_limiters or tbl.address in _ME3B_DIRECT_MEMORY_NATIVE_ADDRS:
            continue
        addrs = ms_slots_by_canon.get(tbl.address, (tbl.address,))
        if tbl.height > 1:
            native_hooked_2d.update(addrs)
        elif tbl.width > 1:
            if tbl.axis_x:
                native_hooked_1d_explicit.update(addrs)
            else:
                native_hooked_1d_implicit.update(addrs)

    rom_meta = {
        "protocol": _LIVE_TUNING_PROTOCOL,
        "allowed_windows": [[start, end] for start, end in cfg.allowed_windows],
        "capabilities": ["ram_overlay", "direct_scalar", "ms_limiter_shadow"],
        "bus_coexistence": "shared_can_control",
        "safety_semantics": list(_VQ_LIVE_SAFETY_SEMANTICS),
        "protocol_meta": {
            "config_addr": live_tuning_patch.ME3B_CONFIG_ADDR,
            "pool_size": cfg.pool_size,
            "pool_base": live_tuning_patch.ME3B_POOL_BASE,
            "max_slots": cfg.max_slots,
            "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
            "staging_size": live_tuning_protocol.STAGING_SIZE,
            "direct_scalars": _serialize_direct_scalars(live_tuning_patch.ME3B_DIRECT_SCALARS),
        },
    }
    return {
        "rom_meta": rom_meta,
        "allowed_windows": cfg.allowed_windows,
        "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
        "direct_scalars": direct_scalars,
        "ms_limiters": ms_limiters,
        "hooked_implicit_1d": frozenset(
            {_ME3B_DUAL_MAF_BANK1_ADDR, _ME3B_DUAL_MAF_BANK2_ADDR} | native_hooked_1d_implicit
        ),
        "all_implicit_1d_hooked": True,
        "native_hooked_2d": frozenset(native_hooked_2d),
        "native_hooked_1d_explicit": frozenset(native_hooked_1d_explicit),
        "native_hooked_1d_implicit": frozenset(native_hooked_1d_implicit),
        "dual_maf_linked": _ME3B_DUAL_MAF_LINKED,
        "direct_read_flash_only_addrs": _ME3B_DIRECT_READ_FLASH_ONLY_ADDRS,
    }


def _load_live_tuning_context(rom: str) -> dict[str, Any] | None:
    if rom in runtime_targets.EXACT_ROMS:
        return _load_7mfk_live_tuning_context()
    if rom == "1ME3B":
        return _load_1me3b_live_tuning_context()
    return None


def _classify_live_tuning_axis(axis: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Classify a ROM axis entry on a live-tuning-enabled ROM."""
    if axis.get("kind") != "rom" or axis.get("address") is None:
        return _live_table_meta("flash_only")
    mono = _AXIS_MONO_BY_STORAGE.get(str(axis.get("storage_type") or ""))
    length = int(axis.get("length", 0))
    if mono is None or length < 2:
        return _live_table_meta("flash_only")
    byte_len = _axis_byte_len(axis)
    if byte_len > ctx["max_slot_length"]:
        return _live_table_meta("flash_only")
    windows = ctx["allowed_windows"]
    excluded = ctx["direct_read_flash_only_addrs"]
    addrs = (axis["address"], *(axis.get("mirrors") or ()))
    if any(addr in excluded for addr in addrs):
        return _live_table_meta("flash_only")
    if not all(_in_allowed_windows(windows, addr, byte_len) for addr in addrs):
        return _live_table_meta("flash_only")
    return _live_table_meta("explicit_axis", axis_mono=mono)


def _classify_scalar_or_limiter(
    candidate: LiveTableCandidate,
    ctx: dict[str, Any],
) -> dict[str, Any] | None:
    address = candidate.address
    byte_len = candidate.byte_len
    if address in ctx["ms_limiters"]:
        scalar_id, sub_off, map_slot = ctx["ms_limiters"][address]
        return _live_table_meta(
            "ms_limiter_shadow",
            scalar=(scalar_id, sub_off),
            map_slot=map_slot,
        )
    for spec in ctx["direct_scalars"]:
        total = spec.total_bytes if spec.total_bytes is not None else spec.width
        if spec.rom_addr <= address and address + byte_len <= spec.rom_addr + total:
            sub_off = address - spec.rom_addr
            if sub_off in spec.allowed_sub_offs and (byte_len % spec.width) == 0:
                return _live_table_meta("direct_scalar", scalar=(spec.scalar_id, sub_off))
    return None


def _classify_ram_overlay_table(
    candidate: LiveTableCandidate,
    model: dict[str, Any],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    address = candidate.address
    byte_len = candidate.byte_len
    windows = ctx["allowed_windows"]
    max_slot_length = ctx["max_slot_length"]
    if byte_len > max_slot_length or not _in_allowed_windows(windows, address, byte_len):
        return _live_table_meta("flash_only")

    family = model.get("family")
    is_hooked_implicit_1d = address in ctx["hooked_implicit_1d"] or (
        ctx["all_implicit_1d_hooked"]
        and not definition_model.is_scalar_1d(model)
        and model["dims"] == 1
        and family == "implicit"
    )
    if is_hooked_implicit_1d:
        linked = ctx["dual_maf_linked"]
        return _live_table_meta(
            "hooked_implicit_1d",
            linked_addresses=list(linked[address]) if address in linked else None,
        )

    if model["dims"] == 2 and (
        family in ("explicit", "implicit-2d") or address in ctx["native_hooked_2d"]
    ):
        return _live_table_meta("2d_finisher")

    x_axis = candidate.x_axis
    if (
        not definition_model.is_scalar_1d(model)
        and model["dims"] == 1
        and (family == "explicit" or address in ctx["native_hooked_1d_explicit"])
        and x_axis is not None
        and x_axis.get("kind") == "rom"
        and x_axis.get("address") is not None
        and _in_allowed_windows(windows, x_axis["address"], _axis_byte_len(x_axis))
    ):
        return _live_table_meta("explicit_1d")

    return _live_table_meta("flash_only")


def _classify_live_tuning_table(
    candidate: LiveTableCandidate,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Classify one table/parameter entry on a live-tuning-enabled ROM."""
    if candidate.address in ctx["direct_read_flash_only_addrs"]:
        return _live_table_meta("flash_only")

    if candidate.is_axisview:
        mono = _AXIS_MONO_BY_STORAGE.get(candidate.storage_type)
        if (
            mono is not None
            and candidate.length >= 2
            and candidate.byte_len <= ctx["max_slot_length"]
            and _in_allowed_windows(ctx["allowed_windows"], candidate.address, candidate.byte_len)
        ):
            return _live_table_meta("explicit_axis", axis_mono=mono)
        return _live_table_meta("flash_only")

    if candidate.model is None:
        return _live_table_meta("flash_only")

    scalar_meta = _classify_scalar_or_limiter(candidate, ctx)
    if scalar_meta is not None:
        return scalar_meta

    return _classify_ram_overlay_table(candidate, candidate.model, ctx)


def _annotate_live_tuning(tables: list[dict[str, Any]], ctx: dict[str, Any]) -> None:
    """Finalize axis and mirrored-table live_tuning metadata after mirror folding."""
    windows = ctx["allowed_windows"]
    excluded = ctx["direct_read_flash_only_addrs"]
    pool_caps = frozenset({"2d_finisher", "explicit_1d", "explicit_axis", "hooked_implicit_1d"})
    for table in tables:
        lt = table.get("live_tuning")
        cap = (lt.get("protocol_meta") or {}).get("capability") if isinstance(lt, dict) else None
        if cap in pool_caps:
            byte_len = _table_byte_len(table)
            mirrors = table.get("mirrors") or ()
            if mirrors and (
                any(addr in excluded for addr in mirrors)
                or not all(_in_allowed_windows(windows, addr, byte_len) for addr in mirrors)
            ):
                table["live_tuning"] = _live_table_meta("flash_only")
                cap = None
        parent_allows_axis = cap in _PARENT_LIVE_AXIS_CAPS
        for axis_key in ("x_axis", "y_axis"):
            axis = table.get(axis_key)
            if axis is not None and axis.get("kind") == "rom":
                axis_copy = dict(axis)
                axis_copy["live_tuning"] = (
                    _classify_live_tuning_axis(axis_copy, ctx)
                    if parent_allows_axis
                    else _live_table_meta("flash_only")
                )
                table[axis_key] = axis_copy
