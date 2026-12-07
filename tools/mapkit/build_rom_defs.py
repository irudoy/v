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
from patches import rom_checksums
from tools.can_dashboard import live_feed
from tools.logs import can_telemetry
from tools.mapkit import (
    definition_targets,
    editor_ranges,
    emit_def,
    presentation as presentation_policy,
)

SCHEMA_VERSION = 1
DEFAULT_OUTPUT = ROOT / "defs/vq-rom-defs.json"
TELEMETRY_SCHEMA_PATH = ROOT / "patches/can-telemetry-schema.json"
GENERATOR_ID = "tools/mapkit/build_rom_defs.py"

_FILESIZE_RE = re.compile(r"^\s*(\d+)\s*(kb|mb|b)?\s*$", re.IGNORECASE)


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
    for ch in live_feed.feed_channels(schema):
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
) -> dict:
    parsed_values = _parse_static_values(values)
    return {
        "kind": "static",
        "name": str(name),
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
        )
    return {
        "kind": "rom",
        "name": str(name),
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
) -> tuple[dict | None, dict | None]:
    if emit_def.is_scalar_1d(m):
        return None, None
    if m["dims"] == 2:
        if m["axis_x"] and m["axis_y"]:
            x_axis = _build_rom_axis(axes[m["axis_y"][0]], ovr, logparam_map=logparam_map)
            y_axis = _build_rom_axis(axes[m["axis_x"][0]], ovr, logparam_map=logparam_map)
            return x_axis, y_axis
        if presentation_policy.row_labelled(m, o):
            x_axis = _build_rom_axis(axes[m["axis_y"][0]], ovr, logparam_map=logparam_map)
            y_axis = _build_static_axis(
                o["static_axis_y"],
                o.get("static_axis_y_name", "Y Axis"),
                logparam_map=logparam_map,
            )
            return x_axis, y_axis
        x_axis = _build_static_axis(
            o["static_axis_x"],
            o.get("static_axis_x_name", "X Axis"),
            logparam_map=logparam_map,
        )
        y_axis = _build_static_axis(
            o["static_axis_y"],
            o.get("static_axis_y_name", "Y Axis"),
            logparam_map=logparam_map,
        )
        return x_axis, y_axis
    if m["axis_x"]:
        return _build_rom_axis(axes[m["axis_x"][0]], ovr, logparam_map=logparam_map), None
    if m["steps"]:
        if "static_axis" in o:
            return (
                _build_static_axis(
                    o["static_axis"],
                    o.get("static_axis_name", "X Axis"),
                    logparam=emit_def.static_axis_logparam(m, o, ovr),
                    logparam_map=logparam_map,
                ),
                None,
            )
        step = m["steps"][0]
        return (
            _build_static_axis(
                [i * step for i in range(m["width"])],
                f"Raw input (step {step})",
                logparam_map=logparam_map,
            ),
            None,
        )
    return (
        _build_static_axis(
            o["static_axis"],
            o.get("static_axis_name", "Selector"),
            logparam_map=logparam_map,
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

    for entry in model.switches:
        address = int(str(entry["storageaddress"]), 0)
        name = str(entry["name"]).strip()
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
        tables.append({
            "id": _next_id(address, name),
            "type": "Switch",
            "name": name,
            "category": _normalize_category(entry.get("category")),
            "description": " ".join(str(entry.get("description") or "").split()),
            "address": address,
            "storage_type": str(entry["storagetype"]),
            "endian": str(entry.get("endian") or rom_id["endian"] or "big"),
            "size_x": elem_count,
            "size_y": 1,
            "bit_mask": None,
            "scaling": None,
            "x_axis": None,
            "y_axis": None,
            "states": states,
            "bits": None,
        })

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
        tables.append({
            "id": _next_id(address, name),
            "type": "BitwiseSwitch",
            "name": name,
            "category": _normalize_category(entry.get("category")),
            "description": " ".join(str(entry.get("description") or "").split()),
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
        })

    for m in sorted(
        model.emit,
        key=lambda item: (ovr["table"][item["addr"]].get("order", 1 << 20), item["addr"]),
    ):
        o = ovr["table"][m["addr"]]
        address = int(m["addr"], 16)
        name = str(o["name"]).strip()
        norm_type, size_x, size_y = _table_shape(m)
        x_axis, y_axis = _build_table_axes(
            m, o, ovr, model.axes, logparam_map=logparam_map
        )
        mask_raw = o.get("mask")
        bit_mask = int(str(mask_raw), 16) if mask_raw is not None else None
        tables.append({
            "id": _next_id(address, name),
            "type": norm_type,
            "name": name,
            "category": _normalize_category(o.get("category")),
            "description": emit_def._table_description(m, mask=mask_raw),
            "address": address,
            "storage_type": str(m["storagetype"]),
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
        })
        for view in model.views_by_source.get(m["addr"], []):
            view_name = str(view["name"]).strip()
            view_mask = int(str(view["mask"]), 16)
            tables.append({
                "id": _next_id(address, view_name),
                "type": norm_type,
                "name": view_name,
                "category": _normalize_category(view.get("category")),
                "description": emit_def._table_description(m, mask=view["mask"]),
                "address": address,
                "storage_type": str(m["storagetype"]),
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
            })

    for a in sorted(
        ovr.get("axisview", {}),
        key=lambda addr: (ovr["axisview"][addr].get("order", 1 << 20), addr),
    ):
        o, x = ovr["axisview"][a], model.axes[a]
        address = int(a, 16)
        name = str(o["name"]).strip()
        length = int(x["len"])
        tables.append({
            "id": _next_id(address, name),
            "type": "2D",
            "name": name,
            "category": _normalize_category(o.get("category")),
            "description": " ".join((x.get("note") or "").split()),
            "address": address,
            "storage_type": str(x["storagetype"]),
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
        })

    rom_entry = {
        "rom_id": rom_id,
        "checksum_layout": (
            _serialize_checksum_layout(checksum_layout)
            if checksum_layout is not None
            else None
        ),
        "tables": tables,
    }
    editor_ranges.require_json_coverage(model.rom, rom_entry)
    return rom_entry


def build_pack(*, graph=None) -> dict:
    """Build the complete JSON ROM definition pack for all registered ROMs."""
    targets = definition_targets.registered_targets()
    _layouts, layout_by_rom = rom_checksums.load_registry()
    logparam_map = _logparam_to_channel_map()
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
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_by": GENERATOR_ID,
        "roms": roms,
    }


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
    print(
        f"wrote {args.output.relative_to(ROOT)} "
        f"({len(pack['roms'])} ROMs, {len(rendered)} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
