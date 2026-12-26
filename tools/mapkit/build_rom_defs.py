"""Generate and validate the primary project-native JSON ROM definition pack.

Compiles the registered ROM identities, shared tools/mapkit definition models,
authoritative checksum layouts, and telemetry channel bindings directly into a
sharded ``defs/rom-defs/`` package (``schema_version = 1``,
``pack_format = "sharded-v1"``) consumed by the project ROM editor.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from romcore import rom_checksums, rom_defs_pack

from kb import api as kb_api
from tools import rom_supersessions
from tools.mapkit import (
    calibrator_descriptions,
    definition_model,
    definition_targets,
    editor_ranges,
    stock_calibrations,
)
from tools.mapkit.build_rom_defs_live import (
    LiveTableCandidate,
    _annotate_live_tuning,
    _classify_live_tuning_table,
    _live_table_meta,
    _load_live_tuning_context,
)
from tools.mapkit.build_rom_defs_sharding import (
    _deduplicate_exact_code_siblings,
    _dump_compact_json,
    build_sharded_pack,
    check_sharded_pack,
    write_sharded_pack,
)
from tools.mapkit.build_rom_defs_tables import (
    NativeSwitchContext,
    _build_json_dtc_bitwise_switches,
    _build_json_native_switches,
    _build_rom_axis,
    _build_scaling,
    _build_static_axis,
    _build_table_axes,
    _fold_mirrored_tables,
    _normalize_category,
    _table_shape,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping


class _GraphSession(Protocol):
    def run(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        **kwargs: object,
    ) -> Iterable[Mapping[str, Any]]: ...


__all__ = [
    "DEFAULT_OUTPUT",
    "GENERATOR_ID",
    "SCHEMA_VERSION",
    "SHARDED_PACK_FORMAT",
    "_build_json_dtc_bitwise_switches",
    "_build_rom_axis",
    "_build_scaling",
    "_build_static_axis",
    "_build_table_axes",
    "_table_shape",
    "build_pack",
    "build_rom_entry",
    "build_sharded_pack",
    "check_sharded_pack",
    "editor_ranges",
    "main",
    "render_json",
    "render_sharded_files",
    "resolve_pack_roms",
    "write_sharded_pack",
]

ROOT = Path(__file__).resolve().parents[2]
resolve_pack_roms = rom_defs_pack.resolve_pack_roms

SCHEMA_VERSION = rom_defs_pack.SCHEMA_VERSION
SHARDED_PACK_FORMAT = rom_defs_pack.SHARDED_PACK_FORMAT
DEFAULT_OUTPUT = ROOT / "defs/rom-defs"
GENERATOR_ID = "tools/mapkit/build_rom_defs.py"


def _table_description(
    m: dict[str, Any],
    *,
    name: str,
    mask: str | None = None,
    strict: bool = False,
) -> str:
    return str(
        definition_model._table_description(m, name=name, mask=mask, strict=strict)  # noqa: SLF001
    )


def _serialize_checksum_layout(layout: rom_checksums.ChecksumLayout) -> dict[str, Any]:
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


def _build_bitwise_switches(
    model: definition_model.TargetDefinitionModel,
    *,
    ctx: NativeSwitchContext,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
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
            target_rom=ctx.rom_name,
            fallback=str(entry.get("description") or ""),
            strict=ctx.strict_descriptions,
        )
        bitwise_entry: dict[str, Any] = {
            "id": ctx.next_id(address, name),
            "type": "BitwiseSwitch",
            "name": name,
            "category": _normalize_category(entry.get("category")),
            "description": desc,
            "address": address,
            "storage_type": str(entry["storage"]),
            "endian": str(entry.get("endian") or ctx.default_endian or "big"),
            "size_x": 1,
            "size_y": 1,
            "bit_mask": None,
            "scaling": None,
            "x_axis": None,
            "y_axis": None,
            "states": None,
            "bits": bits,
        }
        if ctx.lt_ctx is not None:
            bitwise_entry["live_tuning"] = _live_table_meta("flash_only")
        entries.append(bitwise_entry)
    return entries


def _build_emitted_tables(
    model: definition_model.TargetDefinitionModel,
    *,
    strict_descriptions: bool,
    lt_ctx: dict[str, Any] | None,
    next_id: Callable[[int, str], str],
) -> list[dict[str, Any]]:
    ovr = model.ovr
    entries: list[dict[str, Any]] = []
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
                LiveTableCandidate(
                    address=address,
                    byte_len=byte_len,
                    model=m,
                    x_axis=x_axis,
                    is_axisview=False,
                    storage_type=storage_type,
                    length=size_x * size_y,
                ),
                lt_ctx,
            )
            if lt_ctx is not None
            else None
        )
        table_entry: dict[str, Any] = {
            "id": next_id(address, name),
            "type": norm_type,
            "name": name,
            "category": _normalize_category(o.get("category")),
            "description": _table_description(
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
        entries.append(table_entry)
        for view in model.views_by_source.get(m["addr"], []):
            view_name = str(view["name"]).strip()
            view_mask = int(str(view["mask"]), 16)
            view_entry: dict[str, Any] = {
                "id": next_id(address, view_name),
                "type": norm_type,
                "name": view_name,
                "category": _normalize_category(view.get("category")),
                "description": _table_description(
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
            entries.append(view_entry)
    return entries


def _build_axisview_tables(
    model: definition_model.TargetDefinitionModel,
    *,
    lt_ctx: dict[str, Any] | None,
    next_id: Callable[[int, str], str],
) -> list[dict[str, Any]]:
    ovr = model.ovr
    entries: list[dict[str, Any]] = []
    for a in sorted(
        ovr.get("axisview", {}),
        key=lambda addr: (ovr["axisview"][addr].get("order", 1 << 20), addr),
    ):
        o, x = ovr["axisview"][a], model.axes[a]
        address = int(a, 16)
        name = str(o["name"]).strip()
        length = int(x["len"])
        storage_type = str(x["storagetype"])
        axisview_entry: dict[str, Any] = {
            "id": next_id(address, name),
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
                LiveTableCandidate(
                    address=address,
                    byte_len=editor_ranges.STORAGE_BYTES[storage_type] * length,
                    model=None,
                    x_axis=None,
                    is_axisview=True,
                    storage_type=storage_type,
                    length=length,
                ),
                lt_ctx,
            )
        entries.append(axisview_entry)
    return entries


def build_rom_entry(
    model: definition_model.TargetDefinitionModel,
    *,
    checksum_layout: rom_checksums.ChecksumLayout | None,
) -> dict[str, Any]:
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
    switch_ctx = NativeSwitchContext(
        rom_name=model.rom,
        default_endian=rom_id["endian"],
        strict_descriptions=strict_descriptions,
        lt_ctx=lt_ctx,
        next_id=_next_id,
    )
    tables: list[dict[str, Any]] = []
    tables.extend(_build_json_native_switches(model.switches, ctx=switch_ctx))
    tables.extend(
        _build_json_dtc_bitwise_switches(
            getattr(model, "dtc_bitwise_switches", ()),
            lt_ctx=lt_ctx,
            next_id=_next_id,
        )
    )
    tables.extend(_build_bitwise_switches(model, ctx=switch_ctx))
    tables.extend(
        _build_emitted_tables(
            model,
            strict_descriptions=strict_descriptions,
            lt_ctx=lt_ctx,
            next_id=_next_id,
        )
    )
    tables.extend(_build_axisview_tables(model, lt_ctx=lt_ctx, next_id=_next_id))

    image_obj = getattr(getattr(model, "target", None), "image", None)
    image_bytes = getattr(image_obj, "data", None)
    tables = _fold_mirrored_tables(tables, rom_name=model.rom, image_bytes=image_bytes)
    stock_table_ids: frozenset[str] = frozenset()
    if image_obj is not None:
        existing_spans = stock_calibrations.collect_table_spans(tables)
        stock_tables = stock_calibrations.build_json_tables(
            model.rom,
            image_obj,
            existing_spans=existing_spans,
            lt_ctx=lt_ctx,
            next_id=_next_id,
            strict_descriptions=strict_descriptions,
        )
        stock_table_ids = frozenset(str(entry["id"]) for entry in stock_tables)
        tables.extend(stock_tables)
    if lt_ctx is not None:
        _annotate_live_tuning(tables, lt_ctx)
    stock_calibrations.verify_rom_entry_invariants(
        model.rom,
        tables,
        stock_table_ids=stock_table_ids,
    )

    rom_entry: dict[str, Any] = {
        "rom_id": rom_id,
        "checksum_layout": (
            _serialize_checksum_layout(checksum_layout) if checksum_layout is not None else None
        ),
        "tables": tables,
    }
    if lt_ctx is not None:
        rom_entry["live_tuning"] = lt_ctx["rom_meta"]
    editor_ranges.require_json_coverage(model.rom, rom_entry)
    return rom_entry


def build_pack(
    *, graph: _GraphSession | None = None, supersessions_path: Path | None = None
) -> dict[str, Any]:
    """Build the complete JSON ROM definition pack for all registered ROMs."""
    targets = definition_targets.registered_targets()
    _layouts, layout_by_rom = rom_checksums.load_registry()
    registry_path = (
        rom_supersessions.DEFAULT_REGISTRY
        if supersessions_path is None
        else Path(supersessions_path)
    )
    supersessions = rom_supersessions.load_registry(registry_path)
    rom_supersessions.validate_registry(supersessions, source_name=str(registry_path))
    facts_cache: dict[str, tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]] = {}

    roms: list[dict[str, Any]] = []
    with kb_api.read_session() if graph is None else nullcontext(graph) as session:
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
    pack: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_by": GENERATOR_ID,
        "roms": deduped_roms,
        "supersessions": rom_supersessions.export_json(supersessions),
    }
    resolve_pack_roms(pack)
    return pack


def render_json(*, graph: _GraphSession | None = None) -> str:
    pack = build_pack(graph=graph)
    return _dump_compact_json(pack)


def render_sharded_files(
    *, graph: _GraphSession | None = None, homology_path: Path | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    pack = build_pack(graph=graph)
    return pack, build_sharded_pack(pack, homology_path=homology_path)


def _display_output(path: Path) -> Path:
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


def _run_single_file_cli(output: Path, shown_output: Path, *, check: bool) -> int:
    rendered = render_json()
    if check:
        if not output.is_file():
            print(
                f"rom defs: missing {shown_output}; run uv run python {GENERATOR_ID}",
                file=sys.stderr,
            )
            return 1
        current = output.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"rom defs: {shown_output} is out of date; run uv run python {GENERATOR_ID}",
                file=sys.stderr,
            )
            return 1
        pack = json.loads(rendered)
        print(f"status=PASS output={shown_output} roms={len(pack['roms'])}")
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")
    pack = json.loads(rendered)
    print(f"wrote {shown_output} ({len(pack['roms'])} ROMs, {len(rendered)} bytes)")
    return 0


def _run_sharded_cli(output: Path, shown_output: Path, *, check: bool) -> int:
    pack, files = render_sharded_files()
    shard_count = sum(
        1
        for name in files
        if name.endswith(rom_defs_pack.ROMDEF_SUFFIX)
        and name != rom_defs_pack.SUPERSESSIONS_FILENAME
    )
    if check:
        failures = check_sharded_pack(output, files)
        if failures:
            print(
                f"rom defs: {shown_output} is out of date ({'; '.join(failures)}); "
                f"run uv run python {GENERATOR_ID}",
                file=sys.stderr,
            )
            return 1
        print(f"status=PASS output={shown_output} shards={shard_count} roms={len(pack['roms'])}")
        return 0

    written, total_bytes = write_sharded_pack(output, files)
    print(
        f"wrote {shown_output} "
        f"({len(pack['roms'])} ROMs, {shard_count} shards, "
        f"{written} updated, {total_bytes} bytes)"
    )
    return 0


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
        return _run_single_file_cli(args.output, shown_output, check=args.check)
    return _run_sharded_cli(args.output, shown_output, check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
