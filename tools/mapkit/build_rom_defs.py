#!/usr/bin/env python3
"""Generate and validate the primary project-native JSON ROM definition pack.

Compiles the registered ROM identities, shared tools/mapkit definition models,
authoritative checksum layouts, and telemetry channel bindings directly into a
self-contained ``defs/vq-rom-defs.json`` package (``schema_version = 1``)
consumed by the project ROM editor without depending on RomRaider XML parsing.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kb import reader
from patches import (
    live_tuning as live_tuning_patch,
    map_switching_layout,
    rom_checksums,
    runtime_targets,
)
from tools import rom_supersessions
from tools.logs import can_telemetry, live_tuning_protocol
from tools.mapkit import (
    calibrator_descriptions,
    definition_targets,
    editor_ranges,
    emit_def,
    logparams,
    presentation as presentation_policy,
    vq37_native_tables,
)

SCHEMA_VERSION = 1
DEFAULT_OUTPUT = ROOT / "defs/vq-rom-defs.json"
TELEMETRY_SCHEMA_PATH = ROOT / "patches/can-telemetry-schema.json"
GENERATOR_ID = "tools/mapkit/build_rom_defs.py"

_FILESIZE_RE = re.compile(r"^\s*(\d+)\s*(kb|mb|b)?\s*$", re.IGNORECASE)
_DTC_PAIR_1_RE = re.compile(
    r"^DTC ([PCBU][0-9A-Fa-f]{4}) \[index (\d+)\] - 1/2 Descriptor$"
)
_DTC_PAIR_2_RE = re.compile(
    r"^DTC ([PCBU][0-9A-Fa-f]{4}) \[index (\d+)\] - 2/2 Attribute$"
)
_DTC_SINGLE_RE = re.compile(
    r"^DTC ([PCBU][0-9A-Fa-f]{4}) \[index (\d+)\] - Descriptor$"
)
_DTC_DESC_NOTE_RE = re.compile(
    r"Internal DTC record \d+ \([^)]+\):\s*(.+?)\.\s+(?:Set both|The associated|DTC suppression)"
)
_DTC_SMALL_WORDS: frozenset[str] = frozenset(
    {"or", "and", "of", "to", "in", "on", "by", "for", "the", "at", "with", "from"}
)
_DTC_ACRONYMS: frozenset[str] = frozenset(
    {
        "O2",
        "EVAP",
        "NATS",
        "VTC",
        "CVTC",
        "VVEL",
        "ECU",
        "ECM",
        "TCM",
        "CAN",
        "ABS",
        "VDC",
        "ASCD",
        "DTC",
        "MIL",
        "MAF",
        "MAP",
        "TPS",
        "APP",
        "EGR",
        "HO2S",
        "A/F",
    }
)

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
_ME3B_DIRECT_MEMORY_NATIVE_ADDRS: frozenset[int] = frozenset({
    0x00015D54,
    0x00016AF6,
})
# Tables and axes with verified direct Flash reads outside the hooked
# interpolation routines (ETCS/DBW primary + validation copies and the Ignition
# Engine Load axis whose terminal breakpoint is read directly by
# ignition_bfs_ramp_builder).
_JK08A_DIRECT_READ_FLASH_ONLY_ADDRS: frozenset[int] = frozenset({
    0x0000E98E,  # Requested Torque Conversion by QH0 (primary)
    0x000175C8,  # Requested Torque Conversion by QH0 (validation mirror)
    0x00011D0C,  # Requested Torque Conversion by QH0 Y-axis (primary)
    0x00018716,  # Requested Torque Conversion by QH0 Y-axis (validation mirror)
    0x00013202,  # Throttle Angle-to-Area Conversion (primary)
    0x00018766,  # Throttle Angle-to-Area Conversion (validation mirror)
    0x00011EBE,  # Ignition Engine Load X-axis (direct top-breakpoint read at 0x0004BCD0)
})
_ME3B_DIRECT_READ_FLASH_ONLY_ADDRS: frozenset[int] = frozenset({
    0x0000FA7C,  # Requested Torque Conversion by QH0 (primary)
    0x00019C34,  # Requested Torque Conversion by QH0 (validation mirror)
    0x00013561,  # Requested Torque Conversion by QH0 Y-axis (primary)
    0x0001B018,  # Requested Torque Conversion by QH0 Y-axis (validation mirror)
    0x00014832,  # Throttle Angle-to-Area Conversion (primary)
    0x0001B078,  # Throttle Angle-to-Area Conversion (validation mirror)
    0x00013716,  # Ignition Engine Load X-axis (direct top-breakpoint clamp at 0x000743B8)
})
_PARENT_LIVE_AXIS_CAPS: frozenset[str] = frozenset(
    {"2d_finisher", "explicit_1d", "ms_limiter_shadow"}
)
_AXIS_MONO_BY_STORAGE: dict[str, str] = {
    "uint8": "u8",
    "uint16": "u16",
}


def _in_allowed_windows(
    windows: tuple[tuple[int, int], ...], address: int, byte_len: int
) -> bool:
    return byte_len > 0 and any(
        start <= address and address + byte_len <= end
        for start, end in windows
    )


def _serialize_direct_scalars(
    specs: tuple[live_tuning_patch.DirectScalarSpec, ...],
) -> list[dict]:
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


def _load_7mfk_live_tuning_context() -> dict:
    """Build exact 7MFK live-tuning classification tables from patch owners."""
    cfg = live_tuning_patch.default_jk08a_config()
    ms_layout = map_switching_layout.load_layout()

    scalar_by_name = {
        spec.name: spec for spec in live_tuning_patch.JK08A_DIRECT_SCALARS
    }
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
            sub_off = (
                int(family.selected_offset)
                if family.selected_offset is not None
                else int(spec.allowed_sub_offs[0])
            )
            for slot_idx, addr in enumerate(family.all_slot_addresses):
                ms_limiters[addr] = (spec.scalar_id, sub_off, slot_idx)
        elif family.adapter in ("full_dfco_adapter", "idle_ignition_adapter"):
            hooked_implicit_1d.update(family.all_slot_addresses)

    rom_meta = {
        "protocol": _LIVE_TUNING_PROTOCOL,
        "config_addr": live_tuning_patch.JK08A_CONFIG_ADDR,
        "pool_size": cfg.pool_size,
        "pool_base": live_tuning_patch.JK08A_POOL_BASE,
        "max_slots": cfg.max_slots,
        "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
        "staging_size": live_tuning_protocol.STAGING_SIZE,
        "allowed_windows": [[start, end] for start, end in cfg.allowed_windows],
        "direct_scalars": _serialize_direct_scalars(
            live_tuning_patch.JK08A_DIRECT_SCALARS
        ),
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


def _load_1me3b_live_tuning_context() -> dict:
    """Build exact 1ME3B live-tuning classification tables from patch owners."""
    cfg = live_tuning_patch.default_1me3b_config()
    target = runtime_targets.load_runtime_target("1ME3B")
    ms_layout = target.map_layout

    scalar_by_name = {
        spec.name: spec for spec in live_tuning_patch.ME3B_DIRECT_SCALARS
    }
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
            sub_off = (
                int(family.selected_offset)
                if family.selected_offset is not None
                else int(spec.allowed_sub_offs[0])
            )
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
        "config_addr": live_tuning_patch.ME3B_CONFIG_ADDR,
        "pool_size": cfg.pool_size,
        "pool_base": live_tuning_patch.ME3B_POOL_BASE,
        "max_slots": cfg.max_slots,
        "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
        "staging_size": live_tuning_protocol.STAGING_SIZE,
        "allowed_windows": [[start, end] for start, end in cfg.allowed_windows],
        "direct_scalars": _serialize_direct_scalars(
            live_tuning_patch.ME3B_DIRECT_SCALARS
        ),
    }
    return {
        "rom_meta": rom_meta,
        "allowed_windows": cfg.allowed_windows,
        "max_slot_length": live_tuning_protocol.MAX_SLOT_LENGTH,
        "direct_scalars": direct_scalars,
        "ms_limiters": ms_limiters,
        "hooked_implicit_1d": frozenset(
            {_ME3B_DUAL_MAF_BANK1_ADDR, _ME3B_DUAL_MAF_BANK2_ADDR}
            | native_hooked_1d_implicit
        ),
        "all_implicit_1d_hooked": True,
        "native_hooked_2d": frozenset(native_hooked_2d),
        "native_hooked_1d_explicit": frozenset(native_hooked_1d_explicit),
        "native_hooked_1d_implicit": frozenset(native_hooked_1d_implicit),
        "dual_maf_linked": _ME3B_DUAL_MAF_LINKED,
        "direct_read_flash_only_addrs": _ME3B_DIRECT_READ_FLASH_ONLY_ADDRS,
    }


def _load_live_tuning_context(rom: str) -> dict | None:
    if rom in runtime_targets.EXACT_ROMS:
        return _load_7mfk_live_tuning_context()
    if rom == "1ME3B":
        return _load_1me3b_live_tuning_context()
    return None


def _classify_live_tuning_axis(axis: dict, ctx: dict) -> dict:
    """Classify a ROM axis entry on a live-tuning-enabled ROM."""
    if axis.get("kind") != "rom" or axis.get("address") is None:
        return {"capability": "flash_only"}
    mono = _AXIS_MONO_BY_STORAGE.get(str(axis.get("storage_type") or ""))
    length = int(axis.get("length", 0))
    if mono is None or length < 2:
        return {"capability": "flash_only"}
    byte_len = _axis_byte_len(axis)
    if byte_len > ctx["max_slot_length"]:
        return {"capability": "flash_only"}
    windows = ctx["allowed_windows"]
    excluded = ctx["direct_read_flash_only_addrs"]
    addrs = (axis["address"], *(axis.get("mirrors") or ()))
    if any(addr in excluded for addr in addrs):
        return {"capability": "flash_only"}
    if not all(_in_allowed_windows(windows, addr, byte_len) for addr in addrs):
        return {"capability": "flash_only"}
    return {"capability": "explicit_axis", "axis_mono": mono}


def _classify_live_tuning_table(
    *,
    address: int,
    byte_len: int,
    m: dict | None,
    x_axis: dict | None,
    is_axisview: bool,
    storage_type: str,
    length: int,
    ctx: dict,
) -> dict:
    """Classify one table/parameter entry on a live-tuning-enabled ROM."""
    windows = ctx["allowed_windows"]
    max_slot_length = ctx["max_slot_length"]

    if address in ctx["direct_read_flash_only_addrs"]:
        return {"capability": "flash_only"}

    if is_axisview:
        mono = _AXIS_MONO_BY_STORAGE.get(storage_type)
        if (
            mono is not None
            and length >= 2
            and byte_len <= max_slot_length
            and _in_allowed_windows(windows, address, byte_len)
        ):
            return {"capability": "explicit_axis", "axis_mono": mono}
        return {"capability": "flash_only"}

    if m is None:
        return {"capability": "flash_only"}

    if address in ctx["ms_limiters"]:
        scalar_id, sub_off, map_slot = ctx["ms_limiters"][address]
        return {
            "capability": "ms_limiter_shadow",
            "scalar_id": scalar_id,
            "sub_off": sub_off,
            "map_slot": map_slot,
        }

    for spec in ctx["direct_scalars"]:
        total = spec.total_bytes if spec.total_bytes is not None else spec.width
        if spec.rom_addr <= address and address + byte_len <= spec.rom_addr + total:
            sub_off = address - spec.rom_addr
            if sub_off in spec.allowed_sub_offs and (byte_len % spec.width) == 0:
                return {
                    "capability": "direct_scalar",
                    "scalar_id": spec.scalar_id,
                    "sub_off": sub_off,
                }

    family = m.get("family")
    is_hooked_implicit_1d = address in ctx["hooked_implicit_1d"] or (
        ctx["all_implicit_1d_hooked"]
        and not emit_def.is_scalar_1d(m)
        and m["dims"] == 1
        and family == "implicit"
    )
    if (
        is_hooked_implicit_1d
        and byte_len <= max_slot_length
        and _in_allowed_windows(windows, address, byte_len)
    ):
        meta: dict = {"capability": "hooked_implicit_1d"}
        linked = ctx["dual_maf_linked"]
        if address in linked:
            meta["linked_addresses"] = list(linked[address])
        return meta

    if (
        m["dims"] == 2
        and (
            family in ("explicit", "implicit-2d")
            or address in ctx["native_hooked_2d"]
        )
        and byte_len <= max_slot_length
        and _in_allowed_windows(windows, address, byte_len)
    ):
        return {"capability": "2d_finisher"}

    if (
        not emit_def.is_scalar_1d(m)
        and m["dims"] == 1
        and (family == "explicit" or address in ctx["native_hooked_1d_explicit"])
        and x_axis is not None
        and x_axis.get("kind") == "rom"
        and x_axis.get("address") is not None
        and _in_allowed_windows(windows, x_axis["address"], _axis_byte_len(x_axis))
        and byte_len <= max_slot_length
        and _in_allowed_windows(windows, address, byte_len)
    ):
        return {"capability": "explicit_1d"}

    return {"capability": "flash_only"}


def _annotate_live_tuning(tables: list[dict], ctx: dict) -> None:
    """Finalize axis and mirrored-table live_tuning metadata after mirror folding."""
    windows = ctx["allowed_windows"]
    excluded = ctx["direct_read_flash_only_addrs"]
    pool_caps = frozenset(
        {"2d_finisher", "explicit_1d", "explicit_axis", "hooked_implicit_1d"}
    )
    for table in tables:
        lt = table.get("live_tuning")
        if lt is not None and lt.get("capability") in pool_caps:
            byte_len = _table_byte_len(table)
            mirrors = table.get("mirrors") or ()
            if mirrors and (
                any(addr in excluded for addr in mirrors)
                or not all(
                    _in_allowed_windows(windows, addr, byte_len)
                    for addr in mirrors
                )
            ):
                table["live_tuning"] = {"capability": "flash_only"}
        parent_cap = (table.get("live_tuning") or {}).get("capability")
        parent_allows_axis = parent_cap in _PARENT_LIVE_AXIS_CAPS
        for axis_key in ("x_axis", "y_axis"):
            axis = table.get(axis_key)
            if axis is not None and axis.get("kind") == "rom":
                axis_copy = dict(axis)
                axis_copy["live_tuning"] = (
                    _classify_live_tuning_axis(axis_copy, ctx)
                    if parent_allows_axis
                    else {"capability": "flash_only"}
                )
                table[axis_key] = axis_copy


def _parse_filesize(text: str) -> int:
    match = _FILESIZE_RE.match(str(text))
    if match is None:
        raise ValueError(f"invalid filesize: {text!r}")
    amount = int(match.group(1))
    unit = (match.group(2) or "b").lower()
    if unit == "kb":
        return amount * 1024
    if unit == "mb":
        return amount * 1024 * 1024
    return amount


def _normalize_category(raw: str | None) -> str:
    if not raw:
        return "General"
    text = str(raw)
    sep = "//" if "//" in text else " / "
    parts = [part.strip() for part in text.split(sep) if part.strip()]
    return " / ".join(parts) if parts else "General"


def _logparam_to_channel_map() -> dict[str, str]:
    schema = can_telemetry.load_schema(TELEMETRY_SCHEMA_PATH)
    mapping: dict[str, str] = {}
    for ch in logparams.logparam_channels(schema):
        mapping[ch.logger_id] = ch.source
    return mapping


def _serialize_checksum_layout(layout: rom_checksums.ChecksumLayout) -> dict:
    prefix = None
    if layout.build_stock_prefix is not None:
        prefix = {
            "end": layout.build_stock_prefix.end,
            "sha256": layout.build_stock_prefix.sha256,
            "retained_sum16": layout.build_stock_prefix.retained_sum16,
        }
    return {
        "key": layout.key,
        "rom_size": layout.rom_size,
        "recalculation_order": list(layout.recalculation_order),
        "sum16": [
            {
                "key": domain.key,
                "field": domain.field,
                "start": domain.start,
                "end": domain.end,
                "exclusions": sorted(domain.exclusions),
            }
            for domain in layout.sum16_domains
        ],
        "runtime32": [
            {
                "key": domain.key,
                "xor_field": domain.xor_field,
                "sum_field": domain.sum_field,
                "start": domain.start,
                "end": domain.end,
                "exclusions": sorted(domain.exclusions),
            }
            for domain in layout.runtime32_domains
        ],
        "build_stock_prefix": prefix,
    }


def _default_scaling() -> dict:
    return {
        "units": "raw",
        "expression": "x",
        "to_raw": "x",
        "format": "0",
        "fine": None,
        "coarse": None,
    }


def _build_scaling(
    units: str,
    expr: str,
    to_byte: str,
    conf: str | None,
    fmt: str = "0",
    fine=None,
    coarse=None,
) -> dict:
    shown_units = str(units)
    if conf and conf not in emit_def.ESTABLISHED_SCALE:
        shown_units += " [cand]"
    return {
        "units": shown_units,
        "expression": str(expr),
        "to_raw": str(to_byte),
        "format": str(fmt or "0"),
        "fine": float(fine) if fine is not None else None,
        "coarse": float(coarse) if coarse is not None else None,
    }


def _parse_static_values(values) -> list[float | str]:
    parsed: list[float | str] = []
    for item in values:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            parsed.append(float(item))
            continue
        text = str(item).strip()
        try:
            parsed.append(float(text))
        except ValueError:
            parsed.append(text)
    return parsed


def _build_static_axis(
    values,
    name: str,
    *,
    logparam: str | None = None,
    logparam_map: dict[str, str],
    strict_descriptions: bool = False,
) -> dict:
    parsed_values = _parse_static_values(values)
    return {
        "kind": "static",
        "name": str(name),
        "description": calibrator_descriptions.axis_description(
            str(name), strict=strict_descriptions
        ),
        "address": None,
        "storage_type": None,
        "endian": "big",
        "length": len(parsed_values),
        "scaling": _default_scaling(),
        "static_values": parsed_values,
        "logparam": logparam,
        "channel_key": logparam_map.get(logparam) if logparam else None,
    }


def _build_rom_axis(
    axis: dict,
    ovr: dict,
    *,
    logparam_map: dict[str, str],
    strict_descriptions: bool = False,
) -> dict:
    axis_ovr = ovr.get("axis", {}).get(axis["addr"], {})
    name = axis_ovr.get("name") or emit_def.AXIS_NAMES[axis["kind"]]
    logparam = emit_def.axis_logparam(axis, ovr)
    if "read_only_values" in axis:
        return _build_static_axis(
            axis["read_only_values"],
            f"{name} ({axis['units']})",
            logparam=logparam,
            logparam_map=logparam_map,
            strict_descriptions=strict_descriptions,
        )
    return {
        "kind": "rom",
        "name": str(name),
        "description": calibrator_descriptions.axis_description(
            str(name), strict=strict_descriptions
        ),
        "address": int(axis["addr"], 16),
        "storage_type": str(axis["storagetype"]),
        "endian": "big",
        "length": int(axis["len"]),
        "scaling": _build_scaling(
            axis["units"],
            axis["scale_expr"],
            axis["to_byte"],
            axis["scale_conf"],
            axis_ovr.get("format", "0"),
            axis_ovr.get("fine"),
            axis_ovr.get("coarse"),
        ),
        "static_values": None,
        "logparam": logparam,
        "channel_key": logparam_map.get(logparam) if logparam else None,
    }


def _build_table_axes(
    m: dict,
    o: dict,
    ovr: dict,
    axes: dict,
    *,
    logparam_map: dict[str, str],
    strict_descriptions: bool = False,
) -> tuple[dict | None, dict | None]:
    if emit_def.is_scalar_1d(m):
        return None, None
    if m["dims"] == 2:
        if m["axis_x"] and m["axis_y"]:
            x_axis = _build_rom_axis(
                axes[m["axis_y"][0]],
                ovr,
                logparam_map=logparam_map,
                strict_descriptions=strict_descriptions,
            )
            y_axis = _build_rom_axis(
                axes[m["axis_x"][0]],
                ovr,
                logparam_map=logparam_map,
                strict_descriptions=strict_descriptions,
            )
            return x_axis, y_axis
        if presentation_policy.row_labelled(m, o):
            x_axis = _build_rom_axis(
                axes[m["axis_y"][0]],
                ovr,
                logparam_map=logparam_map,
                strict_descriptions=strict_descriptions,
            )
            y_axis = _build_static_axis(
                o["static_axis_y"],
                o.get("static_axis_y_name", "Y Axis"),
                logparam_map=logparam_map,
                strict_descriptions=strict_descriptions,
            )
            return x_axis, y_axis
        x_axis = _build_static_axis(
            o["static_axis_x"],
            o.get("static_axis_x_name", "X Axis"),
            logparam_map=logparam_map,
            strict_descriptions=strict_descriptions,
        )
        y_axis = _build_static_axis(
            o["static_axis_y"],
            o.get("static_axis_y_name", "Y Axis"),
            logparam_map=logparam_map,
            strict_descriptions=strict_descriptions,
        )
        return x_axis, y_axis
    if m["axis_x"]:
        return (
            _build_rom_axis(
                axes[m["axis_x"][0]],
                ovr,
                logparam_map=logparam_map,
                strict_descriptions=strict_descriptions,
            ),
            None,
        )
    if m["steps"]:
        if "static_axis" in o:
            return (
                _build_static_axis(
                    o["static_axis"],
                    o.get("static_axis_name", "X Axis"),
                    logparam=emit_def.static_axis_logparam(m, o, ovr),
                    logparam_map=logparam_map,
                    strict_descriptions=strict_descriptions,
                ),
                None,
            )
        step = m["steps"][0]
        return (
            _build_static_axis(
                [i * step for i in range(m["width"])],
                f"Raw input (step {step})",
                logparam_map=logparam_map,
                strict_descriptions=strict_descriptions,
            ),
            None,
        )
    return (
        _build_static_axis(
            o["static_axis"],
            o.get("static_axis_name", "Selector"),
            logparam_map=logparam_map,
            strict_descriptions=strict_descriptions,
        ),
        None,
    )


def _table_shape(m: dict) -> tuple[str, int, int]:
    if emit_def.is_scalar_1d(m):
        return "1D", 1, 1
    if m["dims"] == 2:
        if m["family"] == "direct-row-major":
            return "3D", int(m["width"]), int(m["height"])
        return "3D", int(m["height"]), int(m["width"])
    return "2D", int(m["width"]), 1


def _normalize_mirror_addrs(primary: int, mirrors) -> list[int]:
    if not mirrors:
        return []
    return sorted({int(addr) for addr in mirrors if int(addr) != primary})


def _axis_byte_len(axis: dict) -> int:
    return editor_ranges.STORAGE_BYTES[axis["storage_type"]] * int(axis["length"])


def _table_byte_len(table: dict) -> int:
    if table["type"] == "Switch":
        lengths: list[int] = []
        for st in table.get("states") or ():
            segs = st.get("segments")
            if segs:
                lengths.append(
                    sum(len(bytes.fromhex(seg["data_hex"])) for seg in segs)
                )
            else:
                lengths.append(len(bytes.fromhex(st["data_hex"])))
        return max(lengths)
    return (
        editor_ranges.STORAGE_BYTES[table["storage_type"]]
        * int(table.get("size_x", 1))
        * int(table.get("size_y", 1))
    )


def _title_word(word: str, *, is_edge: bool) -> str:
    if not word:
        return word
    upper = word.upper()
    if upper in _DTC_ACRONYMS:
        return upper
    if "/" in word:
        return "/".join(
            _title_word(part, is_edge=True) for part in word.split("/")
        )
    if "-" in word:
        return "-".join(
            _title_word(part, is_edge=True) for part in word.split("-")
        )
    low = word.lower()
    if not is_edge and low in _DTC_SMALL_WORDS:
        return low
    if word.isdigit():
        return word
    if len(word) == 1 and word.isalpha():
        return upper
    return word[0].upper() + word[1:].lower()


def _format_dtc_short_title(note: str, dtc_code: str) -> str:
    """Build a concise English title fragment from a DTC note without repeating the code."""
    cleaned = re.sub(
        rf"\s*\({re.escape(dtc_code)}\)\s*$",
        "",
        " ".join((note or "").split()).rstrip("."),
        flags=re.IGNORECASE,
    ).strip()
    if not cleaned:
        return ""
    tokens = cleaned.split()
    last_idx = len(tokens) - 1
    return " ".join(
        _title_word(tok, is_edge=(idx == 0 or idx == last_idx))
        for idx, tok in enumerate(tokens)
    )


def _extract_dtc_note(description: str) -> str:
    match = _DTC_DESC_NOTE_RE.search(description or "")
    return match.group(1).strip() if match is not None else ""


def _build_json_switches(
    raw_switches: list[dict],
    *,
    rom_name: str,
    default_endian: str,
    strict_descriptions: bool,
    lt_ctx: dict | None,
    next_id,
) -> list[dict]:
    """Serialize switches, folding paired DTC Descriptor + Attribute into multi-segment switches."""
    entries: list[dict] = []
    used_dtc_titles: set[str] = set()
    idx = 0
    count = len(raw_switches)

    while idx < count:
        entry = raw_switches[idx]
        name = str(entry["name"]).strip()
        m_pair1 = _DTC_PAIR_1_RE.match(name)
        m_single = _DTC_SINGLE_RE.match(name) if m_pair1 is None else None

        if m_pair1 is not None and idx + 1 < count:
            next_entry = raw_switches[idx + 1]
            next_name = str(next_entry["name"]).strip()
            m_pair2 = _DTC_PAIR_2_RE.match(next_name)
            if (
                m_pair2 is not None
                and m_pair2.group(1) == m_pair1.group(1)
                and m_pair2.group(2) == m_pair1.group(2)
            ):
                dtc_code = m_pair1.group(1).upper()
                rec_index = m_pair1.group(2)
                desc_addr = int(str(entry["storageaddress"]), 0)
                attr_addr = int(str(next_entry["storageaddress"]), 0)
                desc_states = entry["state"]
                attr_states = next_entry["state"]
                if [str(s["name"]) for s in desc_states] != [
                    str(s["name"]) for s in attr_states
                ]:
                    raise ValueError(
                        f"{rom_name}: mismatched DTC state names for {dtc_code} [index {rec_index}]"
                    )
                raw_desc = str(entry.get("description") or "")
                short = _format_dtc_short_title(_extract_dtc_note(raw_desc), dtc_code)
                title = (
                    f"DTC {dtc_code} - {short}"
                    if short
                    else f"DTC {dtc_code} [index {rec_index}]"
                )
                if title in used_dtc_titles:
                    title = f"{title} [index {rec_index}]"
                used_dtc_titles.add(title)
                unified_desc = raw_desc.replace(
                    "Set both the Descriptor and Attribute controls to the same state before saving.",
                    "Atomically toggles both the DTC descriptor and attribute bytes.",
                )
                states = [
                    {
                        "name": str(d_st["name"]),
                        "segments": [
                            {
                                "address": desc_addr,
                                "data_hex": " ".join(str(d_st["data"]).upper().split()),
                            },
                            {
                                "address": attr_addr,
                                "data_hex": " ".join(str(a_st["data"]).upper().split()),
                            },
                        ],
                    }
                    for d_st, a_st in zip(desc_states, attr_states)
                ]
                total_bytes = sum(
                    len(bytes.fromhex(seg["data_hex"]))
                    for seg in states[0]["segments"]
                )
                switch_entry = {
                    "id": next_id(desc_addr, title),
                    "type": "Switch",
                    "name": title,
                    "category": _normalize_category(entry.get("category")),
                    "description": " ".join(unified_desc.split()),
                    "address": desc_addr,
                    "storage_type": str(entry["storagetype"]),
                    "endian": str(entry.get("endian") or default_endian or "big"),
                    "size_x": max(1, total_bytes),
                    "size_y": 1,
                    "bit_mask": None,
                    "scaling": None,
                    "x_axis": None,
                    "y_axis": None,
                    "states": states,
                    "bits": None,
                }
                if lt_ctx is not None:
                    switch_entry["live_tuning"] = {"capability": "flash_only"}
                entries.append(switch_entry)
                idx += 2
                continue

        address = int(str(entry["storageaddress"]), 0)
        size_x = int(str(entry.get("sizex") or 0), 0)
        size_y = int(str(entry.get("sizey") or 0), 0)
        elem_count = max(1, size_x or size_y or 1)
        states = [
            {
                "name": str(st["name"]),
                "data_hex": " ".join(str(st["data"]).upper().split()),
            }
            for st in entry["state"]
        ]
        if m_single is not None:
            dtc_code = m_single.group(1).upper()
            rec_index = m_single.group(2)
            raw_desc = str(entry.get("description") or "")
            short = _format_dtc_short_title(_extract_dtc_note(raw_desc), dtc_code)
            title = (
                f"DTC {dtc_code} - {short}"
                if short
                else f"DTC {dtc_code} [index {rec_index}]"
            )
            if title in used_dtc_titles:
                title = f"{title} [index {rec_index}]"
            used_dtc_titles.add(title)
            desc = " ".join(raw_desc.split())
        else:
            title = name
            is_dtc = name.startswith("DTC ")
            desc = calibrator_descriptions.switch_description(
                name,
                target_rom=rom_name,
                fallback=str(entry.get("description") or ""),
                strict=strict_descriptions and not is_dtc,
            )
        switch_entry = {
            "id": next_id(address, title),
            "type": "Switch",
            "name": title,
            "category": _normalize_category(entry.get("category")),
            "description": desc,
            "address": address,
            "storage_type": str(entry["storagetype"]),
            "endian": str(entry.get("endian") or default_endian or "big"),
            "size_x": elem_count,
            "size_y": 1,
            "bit_mask": None,
            "scaling": None,
            "x_axis": None,
            "y_axis": None,
            "states": states,
            "bits": None,
        }
        if lt_ctx is not None:
            switch_entry["live_tuning"] = {"capability": "flash_only"}
        entries.append(switch_entry)
        idx += 1

    return entries


def _mirror_match_key(name: str) -> tuple[str, str] | None:
    """Return ``(primary_lookup_name, merged_display_name)`` if ``name`` is a mirror copy."""
    if name.endswith(" - Validation Copy"):
        base = name[: -len(" - Validation Copy")]
        return f"{base} - Primary", base
    if name.endswith(", Second Copy [stored count]"):
        base = name[: -len(", Second Copy [stored count]")]
        return f"{base} [stored count]", f"{base} [stored count]"
    if name.endswith(", Second Copy"):
        base = name[: -len(", Second Copy")]
        return base, base
    return None


def _verify_mirror_bytes(
    rom_name: str,
    label: str,
    primary_addr: int,
    mirror_addr: int,
    byte_len: int,
    image_bytes: bytes | None,
) -> None:
    if image_bytes is None:
        return
    p_slice = image_bytes[primary_addr : primary_addr + byte_len]
    m_slice = image_bytes[mirror_addr : mirror_addr + byte_len]
    if p_slice != m_slice:
        raise ValueError(
            f"{rom_name}: stock mirror mismatch for {label} "
            f"(primary 0x{primary_addr:05X} != mirror 0x{mirror_addr:05X}, {byte_len} bytes)"
        )


def _fold_mirrored_tables(
    tables: list[dict],
    *,
    rom_name: str,
    image_bytes: bytes | None = None,
) -> list[dict]:
    """Fold paired validation/second-copy entries into synchronized mirror lists."""
    by_name: dict[str, dict] = {t["name"]: t for t in tables}
    folded_mirror_ids: set[str] = set()
    renames: dict[int, str] = {}

    for mirror in tables:
        match = _mirror_match_key(mirror["name"])
        if match is None:
            continue
        primary_lookup, merged_name = match
        primary = by_name.get(primary_lookup)
        if primary is None or primary is mirror:
            continue
        if (
            primary["type"] != mirror["type"]
            or primary["storage_type"] != mirror["storage_type"]
            or primary["endian"] != mirror["endian"]
            or primary["size_x"] != mirror["size_x"]
            or primary["size_y"] != mirror["size_y"]
            or primary["bit_mask"] != mirror["bit_mask"]
        ):
            raise ValueError(
                f"{rom_name}: mirror {mirror['name']!r} geometry/storage differs from "
                f"primary {primary['name']!r}"
            )
        _verify_mirror_bytes(
            rom_name,
            merged_name,
            primary["address"],
            mirror["address"],
            _table_byte_len(primary),
            image_bytes,
        )
        t_mirrors = _normalize_mirror_addrs(
            primary["address"],
            [*(primary.get("mirrors") or ()), mirror["address"], *(mirror.get("mirrors") or ())],
        )
        if t_mirrors:
            primary["mirrors"] = t_mirrors

        for axis_key in ("x_axis", "y_axis"):
            p_ax = primary.get(axis_key)
            m_ax = mirror.get(axis_key)
            if (
                p_ax is not None
                and m_ax is not None
                and p_ax.get("kind") == "rom"
                and m_ax.get("kind") == "rom"
                and p_ax.get("address") is not None
                and m_ax.get("address") is not None
                and p_ax["address"] != m_ax["address"]
            ):
                if (
                    p_ax["length"] != m_ax["length"]
                    or p_ax["storage_type"] != m_ax["storage_type"]
                    or p_ax["endian"] != m_ax["endian"]
                ):
                    raise ValueError(
                        f"{rom_name}: mirror {mirror['name']!r} {axis_key} differs from primary"
                    )
                _verify_mirror_bytes(
                    rom_name,
                    f"{merged_name} {axis_key}",
                    p_ax["address"],
                    m_ax["address"],
                    _axis_byte_len(p_ax),
                    image_bytes,
                )
                ax_mirrors = _normalize_mirror_addrs(
                    p_ax["address"],
                    [*(p_ax.get("mirrors") or ()), m_ax["address"], *(m_ax.get("mirrors") or ())],
                )
                if ax_mirrors:
                    p_ax["mirrors"] = ax_mirrors

        renames[id(primary)] = merged_name
        folded_mirror_ids.add(mirror["id"])

    result: list[dict] = []
    seen_ids: set[str] = set()
    for table in tables:
        if table["id"] in folded_mirror_ids:
            continue
        if id(table) in renames:
            merged_name = renames[id(table)]
            table["name"] = merged_name
            base_id = f"0x{table['address']:05X}:{merged_name}"
            table_id = base_id
            suffix = 2
            while table_id in seen_ids:
                table_id = f"{base_id}#{suffix}"
                suffix += 1
            table["id"] = table_id
        seen_ids.add(table["id"])
        result.append(table)
    return result


def build_rom_entry(
    model: emit_def.TargetDefinitionModel,
    *,
    checksum_layout: rom_checksums.ChecksumLayout | None,
    logparam_map: dict[str, str],
) -> dict:
    """Serialize one validated TargetDefinitionModel into a JSON ROM entry."""
    ovr = model.ovr
    romid = ovr["rom"]
    rom_id = {
        "xmlid": romid["xmlid"],
        "internal_id_address": int(romid["internalidaddress"], 16),
        "internal_id_string": romid["internalidstring"],
        "ecu_id": romid["ecuid"],
        "case_id": romid["caseid"],
        "make": romid["make"],
        "model": romid["model"],
        "submodel": romid["submodel"],
        "market": romid["market"],
        "transmission": romid["transmission"],
        "memmodel": romid["memmodel"],
        "endian": romid["endian"],
        "file_size": _parse_filesize(romid["filesize"]),
    }

    tables: list[dict] = []
    seen_ids: set[str] = set()

    def _next_id(address: int, name: str) -> str:
        base_id = f"0x{address:05X}:{name}"
        table_id = base_id
        suffix = 2
        while table_id in seen_ids:
            table_id = f"{base_id}#{suffix}"
            suffix += 1
        seen_ids.add(table_id)
        return table_id

    strict_descriptions = getattr(model, "target", None) is not None
    lt_ctx = _load_live_tuning_context(model.rom)
    tables.extend(
        _build_json_switches(
            model.switches,
            rom_name=model.rom,
            default_endian=rom_id["endian"],
            strict_descriptions=strict_descriptions,
            lt_ctx=lt_ctx,
            next_id=_next_id,
        )
    )

    for entry in model.native_bitwise_switches:
        address = int(str(entry["storageaddress"]), 0)
        name = str(entry["name"]).strip()
        bits = [
            {
                "name": str(bit["name"]),
                "position": int(bit["position"]),
            }
            for bit in entry["bit"]
        ]
        desc = calibrator_descriptions.switch_description(
            name,
            target_rom=model.rom,
            fallback=str(entry.get("description") or ""),
            strict=strict_descriptions,
        )
        bitwise_entry = {
            "id": _next_id(address, name),
            "type": "BitwiseSwitch",
            "name": name,
            "category": _normalize_category(entry.get("category")),
            "description": desc,
            "address": address,
            "storage_type": str(entry["storagetype"]),
            "endian": str(entry.get("endian") or rom_id["endian"] or "big"),
            "size_x": 1,
            "size_y": 1,
            "bit_mask": None,
            "scaling": None,
            "x_axis": None,
            "y_axis": None,
            "states": None,
            "bits": bits,
        }
        if lt_ctx is not None:
            bitwise_entry["live_tuning"] = {"capability": "flash_only"}
        tables.append(bitwise_entry)

    for m in sorted(
        model.emit,
        key=lambda item: (ovr["table"][item["addr"]].get("order", 1 << 20), item["addr"]),
    ):
        o = ovr["table"][m["addr"]]
        address = int(m["addr"], 16)
        name = str(o["name"]).strip()
        norm_type, size_x, size_y = _table_shape(m)
        x_axis, y_axis = _build_table_axes(
            m,
            o,
            ovr,
            model.axes,
            logparam_map=logparam_map,
            strict_descriptions=strict_descriptions,
        )
        mask_raw = o.get("mask")
        bit_mask = int(str(mask_raw), 16) if mask_raw is not None else None
        storage_type = str(m["storagetype"])
        byte_len = editor_ranges.STORAGE_BYTES[storage_type] * size_x * size_y
        table_lt = (
            _classify_live_tuning_table(
                address=address,
                byte_len=byte_len,
                m=m,
                x_axis=x_axis,
                is_axisview=False,
                storage_type=storage_type,
                length=size_x * size_y,
                ctx=lt_ctx,
            )
            if lt_ctx is not None
            else None
        )
        table_entry = {
            "id": _next_id(address, name),
            "type": norm_type,
            "name": name,
            "category": _normalize_category(o.get("category")),
            "description": emit_def._table_description(
                m, name=name, mask=mask_raw, strict=strict_descriptions
            ),
            "address": address,
            "storage_type": storage_type,
            "endian": "big",
            "size_x": size_x,
            "size_y": size_y,
            "bit_mask": bit_mask,
            "scaling": _build_scaling(
                m["units"],
                m["scale_expr"],
                m["to_byte"],
                m["scale_conf"],
                o.get("format", "0"),
                o.get("fine"),
                o.get("coarse"),
            ),
            "x_axis": x_axis,
            "y_axis": y_axis,
            "states": None,
            "bits": None,
        }
        if table_lt is not None:
            table_entry["live_tuning"] = dict(table_lt)
        tables.append(table_entry)
        for view in model.views_by_source.get(m["addr"], []):
            view_name = str(view["name"]).strip()
            view_mask = int(str(view["mask"]), 16)
            view_entry = {
                "id": _next_id(address, view_name),
                "type": norm_type,
                "name": view_name,
                "category": _normalize_category(view.get("category")),
                "description": emit_def._table_description(
                    m, name=view_name, mask=view["mask"], strict=strict_descriptions
                ),
                "address": address,
                "storage_type": storage_type,
                "endian": "big",
                "size_x": size_x,
                "size_y": size_y,
                "bit_mask": view_mask,
                "scaling": _build_scaling(
                    view["units"],
                    view["expression"],
                    view["to_byte"],
                    m["confidence"],
                    view.get("format", "0"),
                    view.get("fine"),
                    view.get("coarse"),
                ),
                "x_axis": x_axis,
                "y_axis": y_axis,
                "states": None,
                "bits": None,
            }
            if table_lt is not None:
                view_entry["live_tuning"] = dict(table_lt)
            tables.append(view_entry)

    for a in sorted(
        ovr.get("axisview", {}),
        key=lambda addr: (ovr["axisview"][addr].get("order", 1 << 20), addr),
    ):
        o, x = ovr["axisview"][a], model.axes[a]
        address = int(a, 16)
        name = str(o["name"]).strip()
        length = int(x["len"])
        storage_type = str(x["storagetype"])
        axisview_entry = {
            "id": _next_id(address, name),
            "type": "2D",
            "name": name,
            "category": _normalize_category(o.get("category")),
            "description": " ".join((x.get("note") or "").split()),
            "address": address,
            "storage_type": storage_type,
            "endian": "big",
            "size_x": length,
            "size_y": 1,
            "bit_mask": None,
            "scaling": _build_scaling(
                x["units"],
                x["scale_expr"],
                x["to_byte"],
                x["scale_conf"],
                o.get("format", "0"),
                o.get("fine"),
                o.get("coarse"),
            ),
            "x_axis": _build_static_axis(
                list(range(length)),
                "Index",
                logparam_map=logparam_map,
            ),
            "y_axis": None,
            "states": None,
            "bits": None,
        }
        if lt_ctx is not None:
            axisview_entry["live_tuning"] = _classify_live_tuning_table(
                address=address,
                byte_len=editor_ranges.STORAGE_BYTES[storage_type] * length,
                m=None,
                x_axis=None,
                is_axisview=True,
                storage_type=storage_type,
                length=length,
                ctx=lt_ctx,
            )
        tables.append(axisview_entry)

    image_obj = getattr(getattr(model, "target", None), "image", None)
    image_bytes = getattr(image_obj, "data", None)
    tables = _fold_mirrored_tables(
        tables, rom_name=model.rom, image_bytes=image_bytes
    )
    if lt_ctx is not None:
        _annotate_live_tuning(tables, lt_ctx)

    rom_entry = {
        "rom_id": rom_id,
        "checksum_layout": (
            _serialize_checksum_layout(checksum_layout)
            if checksum_layout is not None
            else None
        ),
        "tables": tables,
    }
    if lt_ctx is not None:
        rom_entry["live_tuning"] = lt_ctx["rom_meta"]
    editor_ranges.require_json_coverage(model.rom, rom_entry)
    return rom_entry


def _deduplicate_exact_code_siblings(
    roms: list[dict],
    *,
    homology_path: Path | None = None,
) -> list[dict]:
    """Deduplicate 100%-identical ``tables`` across exact-code siblings (single-hop)."""
    families = emit_def.load_exact_code_families(homology_path)
    by_xmlid = {entry["rom_id"]["xmlid"]: entry for entry in roms}

    inherited_from: dict[str, str] = {}
    seen_families: set[str] = set()
    for entry in roms:
        xmlid = entry["rom_id"]["xmlid"]
        info = families.get(xmlid)
        if info is None:
            continue
        family_name, canonical, ordered = info
        if family_name in seen_families:
            continue
        seen_families.add(family_name)

        active = [m for m in ordered if m in by_xmlid]
        bases: list[str] = []
        for member in active:
            member_entry = by_xmlid[member]
            if member == canonical:
                bases.append(member)
                continue
            matched_base: str | None = None
            for base_id in bases:
                if base_id in inherited_from:
                    continue
                if member_entry["tables"] == by_xmlid[base_id]["tables"]:
                    matched_base = base_id
                    break
            if matched_base is not None:
                inherited_from[member] = matched_base
            else:
                bases.append(member)

    deduped: list[dict] = []
    for entry in roms:
        xmlid = entry["rom_id"]["xmlid"]
        base_id = inherited_from.get(xmlid)
        if base_id is None:
            deduped.append(entry)
            continue
        compact = {
            k: v for k, v in entry.items() if k != "tables"
        }
        compact["inherits_tables_from"] = base_id
        deduped.append(compact)
    return deduped


def resolve_pack_roms(document: dict) -> dict[str, dict]:
    """Return ``{xmlid: resolved_rom_entry}`` with single-hop ``inherits_tables_from`` resolved.

    Fails closed on missing base ROMs, self-inheritance, multi-hop chains, or
    siblings that declare both ``inherits_tables_from`` and non-empty ``tables``.
    """
    if not isinstance(document, dict):
        raise ValueError("definition pack root must be a JSON object")
    raw_roms = document.get("roms")
    if not isinstance(raw_roms, list):
        raise ValueError("definition pack 'roms' must be a list")

    by_key: dict[str, dict] = {}
    for entry in raw_roms:
        if not isinstance(entry, dict) or not isinstance(entry.get("rom_id"), dict):
            raise ValueError("ROM definition entry must be an object with 'rom_id'")
        xmlid = str(entry["rom_id"].get("xmlid") or "").strip()
        if not xmlid:
            raise ValueError("ROM definition entry is missing 'rom_id.xmlid'")
        key = xmlid.upper()
        if key in by_key:
            raise ValueError(f"duplicate ROM definition entry for {xmlid!r}")
        by_key[key] = entry

    resolved: dict[str, dict] = {}
    for entry in raw_roms:
        xmlid = str(entry["rom_id"]["xmlid"]).strip()
        inherits_raw = entry.get("inherits_tables_from")
        if inherits_raw is None:
            if not isinstance(entry.get("tables"), list):
                raise ValueError(
                    f"ROM {xmlid!r} without 'inherits_tables_from' must provide 'tables' list"
                )
            resolved[xmlid] = dict(entry)
            continue

        if not isinstance(inherits_raw, str) or not inherits_raw.strip():
            raise ValueError(
                f"ROM {xmlid!r} 'inherits_tables_from' must be a non-empty string"
            )
        base_id = inherits_raw.strip()
        raw_tables = entry.get("tables")
        if raw_tables is not None and not isinstance(raw_tables, list):
            raise ValueError(
                f"ROM {xmlid!r} 'tables' must be a list, got {type(raw_tables).__name__}"
            )
        if raw_tables:
            raise ValueError(
                f"ROM {xmlid!r} cannot specify both 'inherits_tables_from' "
                f"({base_id!r}) and non-empty 'tables'"
            )
        base_key = base_id.upper()
        if base_key == xmlid.upper():
            raise ValueError(f"ROM {xmlid!r} cannot inherit tables from itself")
        base_entry = by_key.get(base_key)
        if base_entry is None:
            raise ValueError(
                f"ROM {xmlid!r} inherits tables from unknown base {base_id!r}"
            )
        if base_entry.get("inherits_tables_from") is not None:
            raise ValueError(
                f"ROM {xmlid!r} cannot inherit tables from {base_id!r}, "
                f"which itself declares 'inherits_tables_from'"
            )
        if not isinstance(base_entry.get("tables"), list):
            raise ValueError(
                f"base ROM {base_id!r} for {xmlid!r} has no 'tables' list"
            )
        merged = {k: v for k, v in entry.items() if k != "inherits_tables_from"}
        merged["tables"] = base_entry["tables"]
        resolved[xmlid] = merged
    return resolved


def build_pack(*, graph=None, supersessions_path: Path | None = None) -> dict:
    """Build the complete JSON ROM definition pack for all registered ROMs."""
    targets = definition_targets.registered_targets()
    _layouts, layout_by_rom = rom_checksums.load_registry()
    logparam_map = _logparam_to_channel_map()
    registry_path = (
        rom_supersessions.DEFAULT_REGISTRY
        if supersessions_path is None
        else Path(supersessions_path)
    )
    supersessions = rom_supersessions.load_registry(registry_path)
    rom_supersessions.validate_registry(
        supersessions, source_name=str(registry_path)
    )
    facts_cache: dict = {}

    roms: list[dict] = []
    with reader.session() if graph is None else nullcontext(graph) as session:
        for rom_name in targets:
            model = emit_def.build_target_model(
                rom_name, facts_cache=facts_cache, graph=session
            )
            layout = layout_by_rom.get(rom_name)
            if layout is not None:
                layout = rom_checksums.layout_for_rom(rom_name, for_build=False)
            roms.append(
                build_rom_entry(
                    model,
                    checksum_layout=layout,
                    logparam_map=logparam_map,
                )
            )
    deduped_roms = _deduplicate_exact_code_siblings(roms)
    pack = {
        "schema_version": SCHEMA_VERSION,
        "generated_by": GENERATOR_ID,
        "roms": deduped_roms,
        "supersessions": rom_supersessions.export_json(supersessions),
    }
    resolve_pack_roms(pack)
    return pack


def render_json(*, graph=None) -> str:
    pack = build_pack(graph=graph)
    return json.dumps(pack, separators=(",", ":"), ensure_ascii=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Destination path for the JSON ROM definition pack.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the tracked JSON definition pack matches its sources.",
    )
    args = parser.parse_args(argv)
    rendered = render_json()
    if args.check:
        if not args.output.is_file():
            print(
                f"rom defs: missing {args.output.relative_to(ROOT)}; "
                f"run uv run python {GENERATOR_ID}",
                file=sys.stderr,
            )
            return 1
        current = args.output.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"rom defs: {args.output.relative_to(ROOT)} is out of date; "
                f"run uv run python {GENERATOR_ID}",
                file=sys.stderr,
            )
            return 1
        pack = json.loads(rendered)
        print(
            f"status=PASS output={args.output.relative_to(ROOT)} "
            f"roms={len(pack['roms'])}"
        )
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    pack = json.loads(rendered)
    try:
        shown_output = args.output.relative_to(ROOT)
    except ValueError:
        shown_output = args.output
    print(
        f"wrote {shown_output} "
        f"({len(pack['roms'])} ROMs, {len(rendered)} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
