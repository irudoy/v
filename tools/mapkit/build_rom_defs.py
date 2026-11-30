#!/usr/bin/env python3
"""Generate and validate the project-native JSON ROM definition pack.

Compiles the registered ROM identities, emitted calibration definitions,
authoritative checksum layouts, and telemetry channel bindings into a single
self-contained ``defs/vq-rom-defs.json`` package (``schema_version = 1``)
consumed directly by the CAN dashboard offline ROM editor without requiring
an XML parser or repository checkout at runtime.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import tomllib
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import rom_checksums
from tools.can_dashboard import live_feed
from tools.logs import can_telemetry

SCHEMA_VERSION = 1
DEFAULT_OUTPUT = ROOT / "defs/vq-rom-defs.json"
IDENTITIES_PATH = ROOT / "defs/rom-identities.toml"
TELEMETRY_SCHEMA_PATH = ROOT / "patches/can-telemetry-schema.json"
GENERATOR_ID = "tools/mapkit/build_rom_defs.py"

_FILESIZE_RE = re.compile(r"^\s*(\d+)\s*(kb|mb|b)?\s*$", re.IGNORECASE)


def _parse_int(text: str | None, *, default: int = 0) -> int:
    if text is None:
        return default
    raw = str(text).strip()
    if not raw:
        return default
    if raw.lower().startswith("0x"):
        return int(raw, 16)
    # RomRaider internalidaddress values are hexadecimal without a 0x prefix.
    return int(raw, 16)


def _parse_dec_int(text: str | None, *, default: int = 0) -> int:
    if text is None:
        return default
    raw = str(text).strip()
    if not raw:
        return default
    return int(raw, 0)


def _parse_float_opt(text: str | None) -> float | None:
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    return float(raw)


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
    parts = [part.strip() for part in str(raw).split("//") if part.strip()]
    return " / ".join(parts) if parts else "General"


def _logparam_to_channel_map() -> dict[str, str]:
    _document, profiles = can_telemetry.load_schema(TELEMETRY_SCHEMA_PATH)
    profile = profiles["tuning"]
    mapping: dict[str, str] = {}
    for ch in live_feed.feed_channels(profile):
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


def _parse_scaling(node: ET.Element | None) -> dict:
    if node is None:
        return {
            "units": "raw",
            "expression": "x",
            "to_raw": "x",
            "format": "0",
            "fine": None,
            "coarse": None,
        }
    return {
        "units": node.get("units", "raw"),
        "expression": node.get("expression") or node.get("toexpr") or "x",
        "to_raw": node.get("to_byte") or node.get("frexpr") or "x",
        "format": node.get("format", "0"),
        "fine": _parse_float_opt(node.get("fineincrement")),
        "coarse": _parse_float_opt(node.get("coarseincrement")),
    }


def _parse_axis(
    node: ET.Element, *, logparam_map: dict[str, str]
) -> dict:
    axis_type = node.get("type", "")
    is_static = axis_type.startswith("Static")
    logparam = node.get("logparam")
    channel_key = logparam_map.get(logparam) if logparam else None
    length = _parse_dec_int(node.get("sizex") or node.get("sizey"), default=0)
    if is_static:
        raw_values = [
            (child.text or "").strip() for child in node.findall("data")
        ]
        parsed_values: list[float | str] = []
        for item in raw_values:
            try:
                parsed_values.append(float(item))
            except ValueError:
                parsed_values.append(item)
        if length == 0:
            length = len(parsed_values)
        return {
            "kind": "static",
            "name": node.get("name", "Axis"),
            "address": None,
            "storage_type": None,
            "endian": "big",
            "length": length,
            "scaling": _parse_scaling(node.find("scaling")),
            "static_values": parsed_values,
            "logparam": logparam,
            "channel_key": channel_key,
        }
    return {
        "kind": "rom",
        "name": node.get("name", "Axis"),
        "address": _parse_int(node.get("storageaddress")),
        "storage_type": node.get("storagetype", "uint8"),
        "endian": node.get("endian", "big"),
        "length": length,
        "scaling": _parse_scaling(node.find("scaling")),
        "static_values": None,
        "logparam": logparam,
        "channel_key": channel_key,
    }


def _parse_rom_xml(
    rom_name: str,
    xml_path: Path,
    *,
    checksum_layout: rom_checksums.ChecksumLayout | None,
    logparam_map: dict[str, str],
) -> dict:
    root = ET.parse(xml_path).getroot()
    rom_elem = root.find("rom")
    if rom_elem is None:
        raise ValueError(f"{xml_path}: missing <rom> element")
    romid_elem = rom_elem.find("romid")
    if romid_elem is None:
        raise ValueError(f"{xml_path}: missing <romid> element")

    def _id_text(tag: str, default: str = "") -> str:
        child = romid_elem.find(tag)
        return (child.text or "").strip() if child is not None else default

    rom_id = {
        "xmlid": _id_text("xmlid", rom_name),
        "internal_id_address": _parse_int(_id_text("internalidaddress", "8205")),
        "internal_id_string": _id_text("internalidstring", rom_name),
        "ecu_id": _id_text("ecuid", ""),
        "case_id": _id_text("caseid", ""),
        "make": _id_text("make", ""),
        "model": _id_text("model", ""),
        "submodel": _id_text("submodel", ""),
        "market": _id_text("market", ""),
        "transmission": _id_text("transmission", ""),
        "memmodel": _id_text("memmodel", ""),
        "endian": _id_text("endian", "big"),
        "file_size": _parse_filesize(_id_text("filesize", "1024kb")),
    }

    tables: list[dict] = []
    seen_ids: set[str] = set()
    for elem in rom_elem.findall("table"):
        raw_type = elem.get("type", "")
        name = elem.get("name", "").strip()
        category = _normalize_category(elem.get("category"))
        address = _parse_int(elem.get("storageaddress"))
        storage_type = elem.get("storagetype", "uint8")
        endian = elem.get("endian", rom_id["endian"] or "big")
        desc_elem = elem.find("description")
        description = (
            " ".join((desc_elem.text or "").split())
            if desc_elem is not None and desc_elem.text
            else ""
        )
        mask_raw = elem.get("mask")
        bit_mask = _parse_int(mask_raw) if mask_raw is not None else None

        base_id = f"0x{address:05X}:{name}"
        table_id = base_id
        suffix = 2
        while table_id in seen_ids:
            table_id = f"{base_id}#{suffix}"
            suffix += 1
        seen_ids.add(table_id)

        if raw_type == "Switch":
            size_x = _parse_dec_int(elem.get("sizex"), default=0)
            size_y = _parse_dec_int(elem.get("sizey"), default=0)
            elem_count = max(1, size_x or size_y or 1)
            states = [
                {
                    "name": st.get("name", ""),
                    "data_hex": " ".join(st.get("data", "").upper().split()),
                }
                for st in elem.findall("state")
            ]
            tables.append({
                "id": table_id,
                "type": "Switch",
                "name": name,
                "category": category,
                "description": description,
                "address": address,
                "storage_type": storage_type,
                "endian": endian,
                "size_x": elem_count,
                "size_y": 1,
                "bit_mask": bit_mask,
                "scaling": None,
                "x_axis": None,
                "y_axis": None,
                "states": states,
                "bits": None,
            })
            continue

        if raw_type == "BitwiseSwitch":
            bits = [
                {
                    "name": bit.get("name", ""),
                    "position": _parse_dec_int(bit.get("position")),
                }
                for bit in elem.findall("bit")
            ]
            tables.append({
                "id": table_id,
                "type": "BitwiseSwitch",
                "name": name,
                "category": category,
                "description": description,
                "address": address,
                "storage_type": storage_type,
                "endian": endian,
                "size_x": 1,
                "size_y": 1,
                "bit_mask": bit_mask,
                "scaling": None,
                "x_axis": None,
                "y_axis": None,
                "states": None,
                "bits": bits,
            })
            continue

        size_x = _parse_dec_int(elem.get("sizex"), default=1)
        size_y = _parse_dec_int(elem.get("sizey"), default=1)
        scaling = _parse_scaling(elem.find("scaling"))
        x_axis = None
        y_axis = None
        for sub in elem.findall("table"):
            sub_type = sub.get("type", "")
            if sub_type in ("X Axis", "Static X Axis"):
                x_axis = _parse_axis(sub, logparam_map=logparam_map)
            elif sub_type in ("Y Axis", "Static Y Axis"):
                y_axis = _parse_axis(sub, logparam_map=logparam_map)

        if raw_type == "3D":
            norm_type = "3D"
        elif size_x == 1 and size_y == 1:
            norm_type = "1D"
        else:
            norm_type = "2D"

        tables.append({
            "id": table_id,
            "type": norm_type,
            "name": name,
            "category": category,
            "description": description,
            "address": address,
            "storage_type": storage_type,
            "endian": endian,
            "size_x": size_x,
            "size_y": size_y,
            "bit_mask": bit_mask,
            "scaling": scaling,
            "x_axis": x_axis,
            "y_axis": y_axis,
            "states": None,
            "bits": None,
        })

    return {
        "rom_id": rom_id,
        "checksum_layout": (
            _serialize_checksum_layout(checksum_layout)
            if checksum_layout is not None
            else None
        ),
        "tables": tables,
    }


def build_pack(*, root: Path = ROOT) -> dict:
    """Build the complete JSON ROM definition pack for all registered ROMs."""
    identities = tomllib.loads(
        (root / "defs/rom-identities.toml").read_text(encoding="utf-8")
    )
    _layouts, layout_by_rom = rom_checksums.load_registry()
    logparam_map = _logparam_to_channel_map()

    roms: list[dict] = []
    for rom_name in identities["rom"]:
        xml_path = root / "defs" / f"{rom_name}.xml"
        if not xml_path.is_file():
            raise FileNotFoundError(f"missing definition source: {xml_path}")
        layout = layout_by_rom.get(rom_name)
        if layout is not None:
            layout = rom_checksums.layout_for_rom(rom_name, for_build=False)
        roms.append(
            _parse_rom_xml(
                rom_name,
                xml_path,
                checksum_layout=layout,
                logparam_map=logparam_map,
            )
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_by": GENERATOR_ID,
        "roms": roms,
    }


def render_json(*, root: Path = ROOT) -> str:
    pack = build_pack(root=root)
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
    rendered = render_json(root=ROOT)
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
