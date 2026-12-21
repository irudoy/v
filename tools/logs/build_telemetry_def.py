#!/usr/bin/env python3
"""Build ``defs/telemetry/vq-telemetry-def.json`` (``nulz.telemetry.v1``).

Combines the ECU wire contract (``patches/can-telemetry-schema.json``) with the
declarative stock Nissan CAN, signal metadata, derived formulas, and variants
source (``defs/telemetry/nissan-stock-can.toml``), then validates the result
through ``nulz_telemetry.load_telemetry_def`` (including exact ``schema_crc16``).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tomllib
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nulz_telemetry import TELEMETRY_DEF_SCHEMA, compute_wire_crc16, load_telemetry_def

DEFAULT_WIRE_SCHEMA = ROOT / "patches" / "can-telemetry-schema.json"
DEFAULT_STOCK_SOURCE = ROOT / "defs" / "telemetry" / "nissan-stock-can.toml"
DEFAULT_OUTPUT = ROOT / "defs" / "telemetry" / "vq-telemetry-def.json"
GENERATOR_CMD = "uv run python tools/logs/build_telemetry_def.py"

_DISPLAY_UNITS: dict[str, str] = {"percent": "%", "ratio": "", "count": "cnt"}


def _engineering_key(raw_name: str) -> str:
    return raw_name[:-4] if raw_name.endswith("_raw") else raw_name


def _display_unit(field: Mapping[str, Any]) -> str:
    dash = field.get("dashboard") or {}
    if isinstance(dash, Mapping) and dash.get("unit"):
        return str(dash["unit"])
    raw_u = str(field.get("unit") or "")
    return _DISPLAY_UNITS.get(raw_u, raw_u)


def _codec_for_wire_field(field: Mapping[str, Any]) -> dict[str, Any]:
    if "field" in field and "bits" in field:
        packed = field["field"]
        sub_codec: dict[str, Any]
        if "values" in packed:
            sub_codec = {
                "kind": "enum",
                "values": {
                    str(int(item["value"])): str(item["name"])
                    for item in packed["values"]
                },
                "default": "0x{raw:02X}",
            }
        else:
            conv = packed.get("conversion") or {}
            sub_codec = {
                "kind": "linear",
                "factor": float(conv.get("factor", 1.0)),
                "offset": float(conv.get("offset", 0.0)),
            }
        return {
            "kind": "packed",
            "field": {
                "low": int(packed["low"]),
                "high": int(packed["high"]),
                "codec": sub_codec,
            },
            "bits": {
                str(int(item["bit"])): str(item["name"])
                for item in field["bits"]
            },
        }
    if "values" in field:
        return {
            "kind": "enum",
            "values": {
                str(int(item["value"])): str(item["name"])
                for item in field["values"]
            },
            "default": "0x{raw:02X}",
        }
    if "bits" in field:
        return {
            "kind": "bitmask",
            "bits": {
                str(int(item["bit"])): str(item["name"])
                for item in field["bits"]
            },
            "zero_label": "NONE",
            "separator": " | ",
        }
    conv = field.get("conversion")
    if isinstance(conv, Mapping):
        return {
            "kind": "linear",
            "factor": float(conv.get("factor", 1.0)),
            "offset": float(conv.get("offset", 0.0)),
        }
    return {"kind": "linear", "factor": 1.0, "offset": 0.0}


def _build_ecu_frames(
    wire: Mapping[str, Any],
    ecu_overrides: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    fields_by_frame: dict[int, list[Mapping[str, Any]]] = {}
    for fld in wire.get("fields", ()):
        fields_by_frame.setdefault(int(fld["frame"]), []).append(fld)

    frames_out: list[dict[str, Any]] = []
    for fspec in sorted(wire.get("frames", ()), key=lambda f: int(f["frame"])):
        fidx = int(fspec["frame"])
        sigs: list[dict[str, Any]] = []
        for fld in sorted(
            fields_by_frame.get(fidx, ()),
            key=lambda item: int(item["offset"]),
        ):
            raw_name = str(fld["name"])
            key = _engineering_key(raw_name)
            ov = ecu_overrides.get(key) or {}
            codec = dict(ov["codec"]) if "codec" in ov else _codec_for_wire_field(fld)
            dash = fld.get("dashboard") if isinstance(fld.get("dashboard"), Mapping) else {}
            codec_kind = str(codec.get("kind", "linear"))
            kind = codec_kind if codec_kind in ("enum", "bitmask", "packed") else "numeric"
            ch: dict[str, Any] = {
                "label": str(ov.get("label") or dash.get("label") or key),
                "unit": str(ov.get("unit") if "unit" in ov else _display_unit(fld)),
                "group": str(ov.get("group") or dash.get("group") or "Telemetry"),
                "digits": int(ov.get("digits", dash.get("digits", 0))),
                "kind": kind,
            }
            desc = str(ov.get("description") or dash.get("description") or "").strip()
            if desc:
                ch["description"] = desc
            if ov.get("alias"):
                ch["alias"] = str(ov["alias"])
            if ov.get("semantics"):
                ch["semantics"] = list(ov["semantics"])
            if "semantic_priority" in ov:
                ch["semantic_priority"] = int(ov["semantic_priority"])
            if dash.get("hexadecimal"):
                ch["hexadecimal"] = True
            sig: dict[str, Any] = {
                "key": key,
                "raw_name": raw_name,
                "offset": int(fld["offset"]),
                "width": int(fld["width"]),
                "signed": bool(fld.get("signed", False)),
                "codec": codec,
                "channel": ch,
            }
            sigs.append(sig)
        frames_out.append(
            {
                "id": f"ecu_{fspec['name']}",
                "group": "ecu_stream",
                "can_id_offset": fidx,
                "dlc_exact": 8,
                "rate_div": int(fspec["rate_div"]),
                "phase": int(fspec["phase"]),
                "signals": sigs,
            }
        )
    return frames_out


def _build_stock_frames(raw_frames: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in raw_frames:
        frame: dict[str, Any] = {
            "id": str(raw["id"]),
            "group": "stock_bus",
            "can_id": f"0x{int(raw['can_id']):03X}",
            "dlc_min": int(raw.get("dlc_min", 0)),
            "signals": [dict(sig) for sig in raw.get("signals", ())],
        }
        if "byte_order" in raw:
            frame["byte_order"] = str(raw["byte_order"])
        out.append(frame)
    return out


def build_document(
    *,
    wire_schema_path: Path = DEFAULT_WIRE_SCHEMA,
    stock_source_path: Path = DEFAULT_STOCK_SOURCE,
) -> dict[str, Any]:
    wire = json.loads(wire_schema_path.read_text(encoding="utf-8"))
    stock = tomllib.loads(stock_source_path.read_text(encoding="utf-8"))
    meta = stock.get("meta") or {}

    base_can_id = int(str(wire["frame"]["default_base_can_id"]), 0)
    expected_crc = int(str(wire["schema_crc16"]), 0)
    ctrl_raw = wire.get("control") or {}

    ecu_frames = _build_ecu_frames(wire, stock.get("ecu_signal_overrides") or {})
    stock_frames = _build_stock_frames(stock.get("stock_frames") or [])

    doc: dict[str, Any] = {
        "schema": TELEMETRY_DEF_SCHEMA,
        "generated_by": GENERATOR_CMD,
        "id": str(meta.get("id") or "nulz.vq.can_v3"),
        "display_name": str(meta.get("display_name") or "VQ HR CAN Telemetry v3"),
        "transport": str(meta.get("transport") or "can"),
        "byte_order": str(meta.get("byte_order") or wire.get("byte_order") or "big"),
        "base_can_id": f"0x{base_can_id:03X}",
        "wire_identity": {
            "algorithm": "crc16_ccitt_false",
            "protocol_version": int(wire["protocol_version"]),
            "expected_crc16": f"0x{expected_crc:04X}",
            "frame_group": "ecu_stream",
            "version_key": "protocol_version",
            "crc_key": "schema_crc16",
        },
        "control": {
            "can_id_offset": "0x0F",
            "dlc": int(ctrl_raw.get("dlc", 8)),
            "commands": dict(sorted((ctrl_raw.get("commands") or {}).items())),
            "opcodes": dict(sorted((ctrl_raw.get("opcodes") or {}).items())),
        },
        "frames": [*ecu_frames, *stock_frames],
        "derived": [dict(d) for d in stock.get("derived", ())],
        "variants": [dict(v) for v in stock.get("variants", ())],
    }

    # Validate eagerly through the shared nulz_telemetry loader & wire CRC check.
    tdef = load_telemetry_def(doc)
    computed_crc = compute_wire_crc16(tdef)
    if computed_crc != expected_crc:
        raise ValueError(
            f"wire CRC mismatch: computed 0x{computed_crc:04X}, expected 0x{expected_crc:04X}"
        )
    return doc


def render_json(
    *,
    wire_schema_path: Path = DEFAULT_WIRE_SCHEMA,
    stock_source_path: Path = DEFAULT_STOCK_SOURCE,
) -> str:
    doc = build_document(
        wire_schema_path=wire_schema_path,
        stock_source_path=stock_source_path,
    )
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wire-schema", type=Path, default=DEFAULT_WIRE_SCHEMA)
    parser.add_argument("--stock-source", type=Path, default=DEFAULT_STOCK_SOURCE)
    parser.add_argument("--output", "-o", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    rendered = render_json(
        wire_schema_path=args.wire_schema,
        stock_source_path=args.stock_source,
    )
    if args.check:
        if not args.output.is_file() or args.output.read_text(encoding="utf-8") != rendered:
            print(
                f"telemetry def: {args.output} is out of date; run {GENERATOR_CMD}",
                file=sys.stderr,
            )
            return 1
        doc = json.loads(rendered)
        print(
            f"status=PASS output={args.output} "
            f"crc={doc['wire_identity']['expected_crc16']} "
            f"frames={len(doc['frames'])} derived={len(doc['derived'])}"
        )
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    doc = json.loads(rendered)
    print(
        f"wrote {args.output} "
        f"(crc={doc['wire_identity']['expected_crc16']}, "
        f"frames={len(doc['frames'])}, derived={len(doc['derived'])})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
