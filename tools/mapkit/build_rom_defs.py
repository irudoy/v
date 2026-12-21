#!/usr/bin/env python3
"""Generate and validate the primary project-native JSON ROM definition pack.

Compiles the registered ROM identities, shared tools/mapkit definition models,
authoritative checksum layouts, and telemetry channel bindings directly into a
sharded ``defs/rom-defs/`` package (``schema_version = 1``,
``pack_format = "sharded-v1"``) consumed by the project ROM editor.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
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
from tools.logs import live_tuning_protocol
from tools.mapkit import (
    calibrator_descriptions,
    definition_model,
    definition_targets,
    editor_ranges,
    presentation as presentation_policy,
    rom_defs_pack,
    vq37_native_tables,
)
from tools.mapkit.build_rom_defs_live import (
    _AXIS_MONO_BY_STORAGE,
    _DUAL_MAF_BANK1_ADDR,
    _DUAL_MAF_BANK2_ADDR,
    _DUAL_MAF_LINKED,
    _JK08A_DIRECT_READ_FLASH_ONLY_ADDRS,
    _LIVE_TUNING_PROTOCOL,
    _ME3B_DIRECT_MEMORY_NATIVE_ADDRS,
    _ME3B_DIRECT_READ_FLASH_ONLY_ADDRS,
    _ME3B_DUAL_MAF_BANK1_ADDR,
    _ME3B_DUAL_MAF_BANK2_ADDR,
    _ME3B_DUAL_MAF_LINKED,
    _PARENT_LIVE_AXIS_CAPS,
    _VQ_LIVE_SAFETY_SEMANTICS,
    _annotate_live_tuning,
    _axis_byte_len,
    _classify_live_tuning_axis,
    _classify_live_tuning_table,
    _in_allowed_windows,
    _live_table_meta,
    _load_1me3b_live_tuning_context,
    _load_7mfk_live_tuning_context,
    _load_live_tuning_context,
    _serialize_direct_scalars,
    _table_byte_len,
)
from tools.mapkit.build_rom_defs_sharding import (
    _deduplicate_exact_code_siblings,
    _dump_compact_json,
    _load_rom_layout_map,
    build_sharded_pack,
    check_sharded_pack,
    write_sharded_pack,
)
from tools.mapkit.build_rom_defs_tables import (
    _DTC_ACRONYMS,
    _DTC_SMALL_WORDS,
    _build_json_dtc_switches,
    _build_json_native_switches,
    _build_rom_axis,
    _build_scaling,
    _build_static_axis,
    _build_table_axes,
    _default_scaling,
    _fold_mirrored_tables,
    _format_dtc_short_title,
    _mirror_match_key,
    _normalize_category,
    _normalize_mirror_addrs,
    _parse_static_values,
    _table_shape,
    _title_word,
    _verify_mirror_bytes,
)

resolve_pack_roms = rom_defs_pack.resolve_pack_roms

SCHEMA_VERSION = rom_defs_pack.SCHEMA_VERSION
SHARDED_PACK_FORMAT = rom_defs_pack.SHARDED_PACK_FORMAT
DEFAULT_OUTPUT = ROOT / "defs/rom-defs"
GENERATOR_ID = "tools/mapkit/build_rom_defs.py"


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


def build_rom_entry(
    model: definition_model.TargetDefinitionModel,
    *,
    checksum_layout: rom_checksums.ChecksumLayout | None,
) -> dict:
    """Serialize one validated TargetDefinitionModel into a JSON ROM entry."""
    ovr = model.ovr
    romid = ovr["rom"]
    rom_id = {
        "xmlid": romid["xmlid"],
        "internal_id_address": int(romid["internalidaddress"]),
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
        "file_size": int(romid["filesize"]),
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
        _build_json_native_switches(
            model.switches,
            rom_name=model.rom,
            default_endian=rom_id["endian"],
            strict_descriptions=strict_descriptions,
            lt_ctx=lt_ctx,
            next_id=_next_id,
        )
    )
    tables.extend(
        _build_json_dtc_switches(
            getattr(model, "records", ()),
            lt_ctx=lt_ctx,
            next_id=_next_id,
        )
    )

    for entry in model.native_bitwise_switches:
        address = int(str(entry["address"]), 0)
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
            "storage_type": str(entry["storage"]),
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
            bitwise_entry["live_tuning"] = _live_table_meta("flash_only")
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
            "description": definition_model._table_description(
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
                "description": definition_model._table_description(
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


def build_pack(*, graph=None, supersessions_path: Path | None = None) -> dict:
    """Build the complete JSON ROM definition pack for all registered ROMs."""
    targets = definition_targets.registered_targets()
    _layouts, layout_by_rom = rom_checksums.load_registry()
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
            model = definition_model.build_target_model(
                rom_name, facts_cache=facts_cache, graph=session
            )
            layout = layout_by_rom.get(rom_name)
            if layout is not None:
                layout = rom_checksums.layout_for_rom(rom_name, for_build=False)
            roms.append(
                build_rom_entry(
                    model,
                    checksum_layout=layout,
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
    return _dump_compact_json(pack)


def render_sharded_files(
    *, graph=None, homology_path: Path | None = None
) -> tuple[dict, dict[str, str]]:
    pack = build_pack(graph=graph)
    return pack, build_sharded_pack(pack, homology_path=homology_path)


def _display_output(path: Path) -> Path:
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=(
            "Destination directory for the sharded ROM definition pack "
            "(or a .json path for a legacy single-file bundle)."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the tracked JSON definition pack matches its sources.",
    )
    args = parser.parse_args(argv)
    shown_output = _display_output(args.output)

    if args.output.suffix == ".json":
        rendered = render_json()
        if args.check:
            if not args.output.is_file():
                print(
                    f"rom defs: missing {shown_output}; "
                    f"run uv run python {GENERATOR_ID}",
                    file=sys.stderr,
                )
                return 1
            current = args.output.read_text(encoding="utf-8")
            if current != rendered:
                print(
                    f"rom defs: {shown_output} is out of date; "
                    f"run uv run python {GENERATOR_ID}",
                    file=sys.stderr,
                )
                return 1
            pack = json.loads(rendered)
            print(f"status=PASS output={shown_output} roms={len(pack['roms'])}")
            return 0
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
        pack = json.loads(rendered)
        print(f"wrote {shown_output} ({len(pack['roms'])} ROMs, {len(rendered)} bytes)")
        return 0

    pack, files = render_sharded_files()
    shard_count = sum(
        1
        for name in files
        if name.endswith(rom_defs_pack.ROMDEF_SUFFIX)
        and name != rom_defs_pack.SUPERSESSIONS_FILENAME
    )
    if args.check:
        failures = check_sharded_pack(args.output, files)
        if failures:
            print(
                f"rom defs: {shown_output} is out of date ({'; '.join(failures)}); "
                f"run uv run python {GENERATOR_ID}",
                file=sys.stderr,
            )
            return 1
        print(
            f"status=PASS output={shown_output} "
            f"shards={shard_count} roms={len(pack['roms'])}"
        )
        return 0

    written, total_bytes = write_sharded_pack(args.output, files)
    print(
        f"wrote {shown_output} "
        f"({len(pack['roms'])} ROMs, {shard_count} shards, "
        f"{written} updated, {total_bytes} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
