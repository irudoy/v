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
    calibrator_descriptions,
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
        return max(
            len(bytes.fromhex(st["data_hex"]))
            for st in (table.get("states") or ())
        )
    return (
        editor_ranges.STORAGE_BYTES[table["storage_type"]]
        * int(table.get("size_x", 1))
        * int(table.get("size_y", 1))
    )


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
        is_dtc = name.startswith("DTC ")
        desc = calibrator_descriptions.switch_description(
            name,
            target_rom=model.rom,
            fallback=str(entry.get("description") or ""),
            strict=strict_descriptions and not is_dtc,
        )
        tables.append({
            "id": _next_id(address, name),
            "type": "Switch",
            "name": name,
            "category": _normalize_category(entry.get("category")),
            "description": desc,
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
        desc = calibrator_descriptions.switch_description(
            name,
            target_rom=model.rom,
            fallback=str(entry.get("description") or ""),
            strict=strict_descriptions,
        )
        tables.append({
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
            m,
            o,
            ovr,
            model.axes,
            logparam_map=logparam_map,
            strict_descriptions=strict_descriptions,
        )
        mask_raw = o.get("mask")
        bit_mask = int(str(mask_raw), 16) if mask_raw is not None else None
        tables.append({
            "id": _next_id(address, name),
            "type": norm_type,
            "name": name,
            "category": _normalize_category(o.get("category")),
            "description": emit_def._table_description(
                m, name=name, mask=mask_raw, strict=strict_descriptions
            ),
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
                "description": emit_def._table_description(
                    m, name=view_name, mask=view["mask"], strict=strict_descriptions
                ),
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

    image_obj = getattr(getattr(model, "target", None), "image", None)
    image_bytes = getattr(image_obj, "data", None)
    tables = _fold_mirrored_tables(
        tables, rom_name=model.rom, image_bytes=image_bytes
    )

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
