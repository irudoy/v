"""Definition pack, diagnostic, DTC, switch, and checksum object builders for romviz."""

from __future__ import annotations

import json
import struct
import tomllib
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from romcore import rom_checksums, rom_defs_pack

from tools.romviz.model_manifests import (
    ModelError,
    _display_path,
    _hex,
    _humanize,
    _meta,
    _object,
    _ObjectSpec,
    _parse_address,
    _read_csv,
    _repo_path,
    _storage_width,
)


@dataclass(frozen=True, slots=True)
class _PackContext:
    path: Path
    source_name: str
    rom_size: int


def _definition_rom(path: str | Path, target_rom: str) -> Mapping[str, Any]:
    """Resolve one ROM entry from a JSON ROM definition pack."""
    path = Path(path)
    try:
        by_id = rom_defs_pack.load_resolved_pack(path)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise ModelError(f"definition pack cannot be loaded: {path}: {error}") from error
    rom = by_id.get(target_rom)
    if rom is None:
        found = ", ".join(repr(k) for k in sorted(by_id))
        raise ModelError(f"{path}: definition identity {target_rom!r} not found (have {found})")
    return rom


def _published_tables(manifest: Mapping[str, Any]) -> dict[str, Any] | None:
    """The names under which the published definition of an image shows each start.

    A table carries its name and category. An axis carries its name and the
    tables that use it, because one axis serves several tables.
    """
    source = manifest.get("definition_pack") or manifest.get("published_definition")
    if not source:
        return None
    path = _repo_path(source)
    rom = _definition_rom(path, manifest["rom"])
    tables: dict[str, list[dict[str, Any]]] = defaultdict(list)
    axes: dict[tuple[str, str], list[str]] = {}
    for table in rom.get("tables") or ():
        address = table.get("address")
        if address is None or table.get("type") in {"Switch", "BitwiseSwitch"}:
            continue
        name = table.get("name", "")
        category = table.get("category", "")
        start = _parse_address(address, f"{path}: {name}")
        tables[f"{start:08x}"].append({"name": name, "category": category})
        for mirror_addr in table.get("mirrors") or ():
            mirror_start = _parse_address(mirror_addr, f"{path}: {name} mirror")
            tables[f"{mirror_start:08x}"].append({"name": name, "category": category})
        for axis_key in ("x_axis", "y_axis"):
            axis = table.get(axis_key)
            if not axis or axis.get("kind") != "rom" or axis.get("address") is None:
                continue
            axis_name = axis.get("name", "")
            for raw_axis_addr in (axis["address"], *(axis.get("mirrors") or ())):
                axis_start = _parse_address(raw_axis_addr, f"{path}: {name} / {axis_name}")
                record = axes.setdefault((f"{axis_start:08x}", axis_name), [])
                if name not in record:
                    record.append(name)
    for (start_key, name), users in axes.items():
        tables[start_key].append({"name": name, "axisOf": users})
    return {"source": _display_path(path), "tables": dict(sorted(tables.items()))}


def _switch_hex_len(data_hex: object, context: str) -> int:
    if not isinstance(data_hex, str) or not data_hex.strip():
        raise ModelError(f"{context}: missing or empty data_hex")
    try:
        raw = bytes.fromhex(data_hex)
    except ValueError as error:
        raise ModelError(f"{context}: invalid data_hex {data_hex!r}") from error
    if not raw:
        raise ModelError(f"{context}: empty switch state data")
    return len(raw)


def _definition_switch_object(
    ctx: _PackContext,
    table: Mapping[str, Any],
    bounds: tuple[int, int],
    switch_index: int,
    states_text: str,
) -> dict[str, Any]:
    start, end = bounds
    name = table.get("name") or ""
    category = table.get("category") or ""
    description = " ".join((table.get("description") or "").split())
    table_type = table.get("type", "")
    return _object(
        _ObjectSpec(
            object_id=f"definition-switch:{switch_index}:{start:08x}",
            layer="patches",
            kind="definition-switch",
            start=start,
            end=end,
            label=name or f"Definition switch {_hex(start)}",
            source=ctx.source_name,
            description=description,
            role=category,
            patch="definition-controls",
            patch_status="available",
            tags=("patch", "definition-control", category, table_type),
            meta=_meta(storage=table.get("storage_type"), states=states_text),
        )
    )


def _segmented_switch_objects(
    ctx: _PackContext,
    table: Mapping[str, Any],
    states: list[Mapping[str, Any]],
    state_names: list[str],
    switch_index: int,
) -> list[dict[str, Any]]:
    name = table.get("name") or ""
    seg_lists: list[list[Any]] = []
    for st_idx, st in enumerate(states):
        segs = st.get("segments")
        if not isinstance(segs, (list, tuple)) or not segs:
            raise ModelError(
                f"{ctx.path}: switch {name!r} state #{st_idx} is missing non-empty segments"
            )
        seg_lists.append(list(segs))
    seg_count = len(seg_lists[0])
    if any(len(segs) != seg_count for segs in seg_lists):
        raise ModelError(f"{ctx.path}: switch {name!r} has mismatched segment counts across states")
    objects: list[dict[str, Any]] = []
    states_text = ", ".join(state_names)
    for seg_idx in range(seg_count):
        seg_starts: set[int] = set()
        seg_sizes: list[int] = []
        for st_idx, segs in enumerate(seg_lists):
            seg = segs[seg_idx]
            if not isinstance(seg, Mapping) or "address" not in seg:
                raise ModelError(
                    f"{ctx.path}: switch {name!r} state #{st_idx} "
                    f"segment #{seg_idx} is missing address"
                )
            seg_ctx = f"{ctx.path}: switch {name!r} state #{st_idx} segment #{seg_idx}"
            seg_starts.add(_parse_address(seg["address"], seg_ctx))
            seg_sizes.append(_switch_hex_len(seg.get("data_hex"), seg_ctx))
        if len(seg_starts) != 1:
            raise ModelError(
                f"{ctx.path}: switch {name!r} segment #{seg_idx} addresses differ across states"
            )
        seg_start = next(iter(seg_starts))
        seg_size = max(seg_sizes)
        if seg_start + seg_size > ctx.rom_size:
            raise ModelError(f"{ctx.path}: switch {name!r} segment #{seg_idx} exceeds ROM")
        objects.append(
            _definition_switch_object(
                ctx, table, (seg_start, seg_start + seg_size), switch_index, states_text
            )
        )
        switch_index += 1
    return objects


def _switch_table_objects(
    ctx: _PackContext, table: Mapping[str, Any], switch_index: int
) -> list[dict[str, Any]]:
    name = table.get("name") or ""
    states = table.get("states")
    if not isinstance(states, (list, tuple)) or not states:
        raise ModelError(f"{ctx.path}: switch {name!r} has no states")
    if any(not isinstance(st, Mapping) for st in states):
        raise ModelError(f"{ctx.path}: switch {name!r} has non-object state entry")
    state_list = list(states)
    state_names = [str(st.get("name") or "") for st in state_list if st.get("name")]
    if any(st.get("segments") is not None for st in state_list):
        return _segmented_switch_objects(ctx, table, state_list, state_names, switch_index)
    address = table.get("address")
    if address is None:
        raise ModelError(f"{ctx.path}: switch {name!r} is missing address")
    start = _parse_address(address, f"{ctx.path}: {name or table.get('type', '')}")
    size = max(
        _switch_hex_len(st.get("data_hex"), f"{ctx.path}: switch {name!r} state #{st_idx}")
        for st_idx, st in enumerate(state_list)
    )
    if start + size > ctx.rom_size:
        raise ModelError(f"{ctx.path}: switch {name!r} exceeds ROM")
    return [
        _definition_switch_object(
            ctx, table, (start, start + size), switch_index, ", ".join(state_names)
        )
    ]


def _record_table_axes(
    ctx: _PackContext,
    table: Mapping[str, Any],
    tbl_start: int,
    addr_idx: int,
    axes: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    name = table.get("name") or ""
    related: list[dict[str, Any]] = []
    for axis_key, axis_type in (("x_axis", "X Axis"), ("y_axis", "Y Axis")):
        axis = table.get(axis_key)
        if not axis or axis.get("kind") != "rom" or axis.get("address") is None:
            continue
        axis_storage = axis.get("storage_type")
        axis_bytes = _storage_width(axis_storage)
        if axis_bytes is None:
            raise ModelError(f"{ctx.path}: unsupported axis storage {axis_storage!r}")
        try:
            count = int(axis.get("length", 0))
        except (TypeError, ValueError) as error:
            raise ModelError(f"{ctx.path}: invalid axis geometry") from error
        axis_mirrors = list(axis.get("mirrors") or ())
        if addr_idx == 0:
            raw_axis_addr = axis["address"]
        elif addr_idx - 1 < len(axis_mirrors):
            raw_axis_addr = axis_mirrors[addr_idx - 1]
        else:
            raw_axis_addr = axis["address"]
        axis_start = _parse_address(raw_axis_addr, f"{ctx.path}: {name} / {axis.get('name')}")
        axis_end = axis_start + count * axis_bytes
        if count <= 0 or axis_end > ctx.rom_size:
            raise ModelError(f"{ctx.path}: axis {axis.get('name')!r} exceeds ROM")
        record = axes.setdefault(
            axis_start,
            {
                "end": axis_end,
                "labels": set(),
                "types": set(),
                "storage": set(),
                "maps": [],
            },
        )
        record["end"] = max(record["end"], axis_end)
        record["labels"].add(axis.get("name") or f"Axis {_hex(axis_start)}")
        record["types"].add(axis_type)
        record["storage"].add(axis_storage)
        record["maps"].append((tbl_start, name or "Map"))
        related.append({"label": axis.get("name") or "Axis", "address": axis_start})
    return related


def _table_geometry(ctx: _PackContext, table: Mapping[str, Any]) -> tuple[int, int, int, int]:
    name = table.get("name") or ""
    table_type = table.get("type", "")
    start = _parse_address(table["address"], f"{ctx.path}: {name or table_type}")
    try:
        width = int(table.get("size_x", 1))
        height = int(table.get("size_y", 1))
    except (TypeError, ValueError) as error:
        raise ModelError(f"{ctx.path}: {name or table_type} has invalid geometry") from error
    if width <= 0 or height <= 0:
        raise ModelError(f"{ctx.path}: {name or table_type} has nonpositive geometry")
    element_bytes = _storage_width(table.get("storage_type"))
    if element_bytes is None:
        raise ModelError(f"{ctx.path}: unsupported storage {table.get('storage_type')!r}")
    size = width * height * element_bytes
    if start + size > ctx.rom_size:
        raise ModelError(f"{ctx.path}: table {name!r} exceeds ROM")
    return start, width, height, size


def _definition_map_objects(
    ctx: _PackContext,
    table: Mapping[str, Any],
    geometry: tuple[int, int, int, int],
    axes: dict[int, dict[str, Any]],
    map_index: int,
) -> list[dict[str, Any]]:
    start, width, height, size = geometry
    name = table.get("name") or ""
    table_type = table.get("type", "")
    category = table.get("category") or ""
    description = " ".join((table.get("description") or "").split())
    scaling = table.get("scaling") or {}
    table_addrs = [
        start,
        *[
            _parse_address(m_addr, f"{ctx.path}: {name} mirror")
            for m_addr in table.get("mirrors") or ()
        ],
    ]
    found: list[dict[str, Any]] = []
    for addr_idx, tbl_start in enumerate(table_addrs):
        if tbl_start + size > ctx.rom_size:
            raise ModelError(f"{ctx.path}: table {name!r} exceeds ROM")
        related = _record_table_axes(ctx, table, tbl_start, addr_idx, axes)
        found.append(
            _object(
                _ObjectSpec(
                    object_id=f"definition-map:{map_index}:{tbl_start:08x}",
                    layer="maps",
                    kind="definition-map",
                    start=tbl_start,
                    end=tbl_start + size,
                    label=name or f"Map {_hex(tbl_start)}",
                    source=ctx.source_name,
                    description=description,
                    role=category,
                    tags=("map", "definition", table_type, category),
                    meta=_meta(
                        dimensions=f"{width}x{height}",
                        storage=table.get("storage_type"),
                        units=scaling.get("units", ""),
                        scaling=scaling.get("expression", ""),
                        category=category,
                    ),
                    related=related,
                )
            )
        )
        map_index += 1
    return found


def _definition_axis_objects(
    source_name: str, axes: Mapping[int, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    axis_objects: list[dict[str, Any]] = []
    for start, record in sorted(axes.items()):
        labels = sorted(record["labels"])
        uses = record["maps"]
        axis_objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"definition-axis:{start:08x}",
                    layer="axes",
                    kind="definition-axis",
                    start=start,
                    end=record["end"],
                    label=labels[0] if len(labels) == 1 else f"Shared axis {_hex(start)}",
                    source=source_name,
                    description="; ".join(labels),
                    role=", ".join(sorted(record["types"])),
                    tags=("axis", "definition", *record["types"]),
                    meta=_meta(
                        storage=", ".join(sorted(record["storage"])),
                        map_uses=len(uses),
                    ),
                    related=[{"label": label, "address": address} for address, label in uses[:16]],
                )
            )
        )
    return axis_objects


def _definition_pack_objects(
    manifest: Mapping[str, Any], rom_size: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load emitted target addresses from the JSON definition pack."""
    path = _repo_path(manifest["definition_pack"])
    rom = _definition_rom(path, manifest["rom"])
    ctx = _PackContext(path=path, source_name=_display_path(path), rom_size=rom_size)

    map_objects: list[dict[str, Any]] = []
    switch_objects: list[dict[str, Any]] = []
    axes: dict[int, dict[str, Any]] = {}

    for table in rom.get("tables") or ():
        table_type = table.get("type", "")
        if table_type == "Switch":
            switch_objects.extend(_switch_table_objects(ctx, table, len(switch_objects)))
            continue
        if table.get("address") is None:
            continue
        geometry = _table_geometry(ctx, table)
        if table_type == "BitwiseSwitch":
            start, _width, _height, size = geometry
            bit_names = [
                str(bit.get("name") or "") for bit in (table.get("bits") or ()) if bit.get("name")
            ]
            switch_objects.append(
                _definition_switch_object(
                    ctx, table, (start, start + size), len(switch_objects), ", ".join(bit_names)
                )
            )
            continue
        map_objects.extend(_definition_map_objects(ctx, table, geometry, axes, len(map_objects)))

    return map_objects, _definition_axis_objects(ctx.source_name, axes), switch_objects


class _DiagnosticBindingProvider(Protocol):
    @property
    def diagnostic_bindings(self) -> Mapping[str, Sequence[Mapping[str, Any]]]: ...


def _format_binding_sources(
    group: Sequence[Mapping[str, Any]],
    source_fn: Callable[[Mapping[str, Any]], object],
) -> str:
    items: list[str] = []
    for row in group:
        raw = source_fn(row)
        if isinstance(raw, list | tuple):
            items.extend(str(part) for part in raw if part)
        elif raw:
            items.append(str(raw))
    return "; ".join(dict.fromkeys(items))


def _build_diagnostic_binding_objects(
    rows: Sequence[Mapping[str, Any]],
    rom_size: int,
    source_fn: Callable[[Mapping[str, Any]], object],
) -> list[dict[str, Any]]:
    by_address: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        try:
            address = _parse_address(row["firmware_addr"])
        except ModelError:
            continue
        if address < rom_size:
            by_address[address].append(row)
    objects: list[dict[str, Any]] = []
    for address, group in sorted(by_address.items()):
        labels = sorted(
            {str(row["diagnostic_label"]) for row in group if row.get("diagnostic_label")}
        )
        ids = sorted({str(row["id"]) for row in group if row.get("id")})
        kinds = sorted({str(row["kind"]) for row in group if row.get("kind")})
        confidences = sorted({str(row["confidence"]) for row in group if row.get("confidence")})
        objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"diagnostic-binding:{address:08x}",
                    layer="diagnostics",
                    kind="diagnostic-binding",
                    start=address,
                    end=address + 1,
                    label=labels[0] if len(labels) == 1 else f"{len(group)} diagnostic bindings",
                    source=_format_binding_sources(group, source_fn),
                    description="; ".join(labels),
                    note="\n\n".join(str(row["note"]) for row in group if row.get("note")),
                    confidence=", ".join(confidences),
                    role=", ".join(kinds),
                    exact_extent=False,
                    tags=("diagnostic", *kinds),
                    meta=_meta(bindings=len(group), ids=", ".join(ids[:8])),
                )
            )
        )
    return objects


def _diagnostic_objects(manifest: Mapping[str, Any], rom_size: int) -> list[dict[str, Any]]:
    path = _repo_path(manifest["diagnostic_bindings"])
    display = _display_path(path)
    return _build_diagnostic_binding_objects(
        _read_csv(path), rom_size, lambda row: f"{display}:{row['_line']}"
    )


def _kb_diagnostic_objects(
    knowledge: _DiagnosticBindingProvider, rom: str, rom_size: int
) -> list[dict[str, Any]]:
    raw_rows = knowledge.diagnostic_bindings.get(rom, ())
    if not raw_rows:
        return []
    ordered = sorted(
        raw_rows,
        key=lambda row: (
            str(row.get("id") or ""),
            str(row.get("firmware_addr") or ""),
            str(row.get("diagnostic_label") or ""),
        ),
    )
    return _build_diagnostic_binding_objects(
        ordered, rom_size, lambda row: row.get("src") or "kb graph"
    )


def _decode_sae_dtc(record: bytes | bytearray) -> str:
    high, low = record[6], record[7]
    return "PCBU"[high >> 6] + f"{(high >> 4) & 3}{high & 0xF:X}{low >> 4:X}{low & 0xF:X}"


def _dtc_objects_from_policy(
    path: Path,
    manifest: Mapping[str, Any],
    rom_size: int,
    image: bytes | bytearray,
) -> list[dict[str, Any]]:
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    layout = str((manifest.get("architecture") or {}).get("layout") or "").strip()
    lp = (doc.get("layout") or {}).get(layout)
    if not isinstance(lp, dict):
        raise ModelError(f"{path}: missing [layout.{layout}] for {manifest.get('rom')}")
    desc_start = int(lp["descriptor_start"])
    count = int(lp["descriptor_count"])
    ptr_start = int(lp["pointer_start"])
    ge_start = int(lp["group_enable_start"])
    ge_len = int(lp["group_enable_length"])
    source = f"{_display_path(path)}:[layout.{layout}]"
    objects: list[dict[str, Any]] = []
    if ge_start + ge_len > rom_size:
        raise ModelError(f"{path}: group_enable range exceeds ROM")
    objects.append(
        _object(
            _ObjectSpec(
                object_id=f"dtc-group-enable:{ge_start:08x}",
                layer="diagnostics",
                kind="dtc-group-enable",
                start=ge_start,
                end=ge_start + ge_len,
                label="DTC group_enable bitmap",
                source=source,
                description="OEM DTC monitor/reporting enable bitmap (group_enable).",
                confidence="code",
                role="dtc-group-enable",
                tags=("dtc", "dtc-group-enable"),
                meta=_meta(length=f"{ge_len} B"),
            )
        )
    )
    for index in range(count):
        rec_addr = desc_start + index * 12
        ptr_addr = ptr_start + index * 4
        if rec_addr + 12 > rom_size or ptr_addr + 4 > rom_size:
            raise ModelError(f"{path}: descriptor {index} exceeds ROM")
        record = image[rec_addr : rec_addr + 12]
        code = _decode_sae_dtc(record)
        attr_addr = int(struct.unpack(">I", image[ptr_addr : ptr_addr + 4])[0])
        if attr_addr + 2 > rom_size:
            raise ModelError(f"{path}: attribute {index} ({attr_addr:#x}) exceeds ROM")
        stock_attr = image[attr_addr : attr_addr + 2].hex().upper()
        group = f"0x{record[0]:02x}.{record[1]}"
        for kind, address, size, label in (
            ("dtc-record", rec_addr, 12, f"{code} descriptor"),
            ("dtc-attribute", attr_addr, 2, f"{code} attribute"),
        ):
            objects.append(
                _object(
                    _ObjectSpec(
                        object_id=f"{kind}:{index}:{address:08x}",
                        layer="diagnostics",
                        kind=kind,
                        start=address,
                        end=address + size,
                        label=label,
                        source=source,
                        description=f"{code} ({group})",
                        confidence="code",
                        role=group,
                        tags=("dtc", kind, group, code),
                        meta=_meta(
                            index=str(index),
                            stock_attribute=stock_attr if kind == "dtc-attribute" else "",
                        ),
                    )
                )
            )
    return objects


def _dtc_objects(
    manifest: Mapping[str, Any],
    rom_size: int,
    image: bytes | bytearray | None = None,
) -> list[dict[str, Any]]:
    path = _repo_path(manifest["dtc"])
    if path.suffix == ".toml":
        if image is None:
            raise ModelError(f"{path}: ROM image bytes are required for policy-backed DTC objects")
        return _dtc_objects_from_policy(path, manifest, rom_size, image)
    objects: list[dict[str, Any]] = []
    for row in _read_csv(path):
        record = _parse_address(row["record_addr"], f"{path}:{row['_line']}")
        attribute = _parse_address(row["attribute_addr"], f"{path}:{row['_line']}")
        attribute_size = max(1, len(row["stock_attribute"]) // 2)
        for kind, address, size, label in (
            ("dtc-record", record, 12, f"{row['dtc']} descriptor"),
            ("dtc-attribute", attribute, attribute_size, f"{row['dtc']} attribute"),
        ):
            if address + size > rom_size:
                raise ModelError(f"{path}:{row['_line']}: DTC range exceeds ROM")
            objects.append(
                _object(
                    _ObjectSpec(
                        object_id=f"{kind}:{row['index']}:{address:08x}",
                        layer="diagnostics",
                        kind=kind,
                        start=address,
                        end=address + size,
                        label=label,
                        source=f"{_display_path(path)}:{row['_line']}",
                        description=row["note"],
                        confidence=row["confidence"],
                        role=row["group"],
                        tags=("dtc", kind, row["group"], row["dtc"]),
                        meta=_meta(
                            index=row["index"],
                            stock_attribute=row["stock_attribute"]
                            if kind == "dtc-attribute"
                            else "",
                            disabled_attribute=row["disabled_attribute"]
                            if kind == "dtc-attribute"
                            else "",
                        ),
                    )
                )
            )
    return objects


def _switch_objects(
    overrides_path: str | Path, overrides: Mapping[str, Any], rom_size: int
) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    for index, row in enumerate(overrides.get("switch", [])):
        start = _parse_address(row["address"])
        width = _storage_width(row.get("storage")) or 1
        count = int(row.get("size", 1))
        size = width * count
        if start + size > rom_size:
            raise ModelError(f"{overrides_path}: switch {row.get('name')} exceeds ROM")
        states = ", ".join(item["name"] for item in row.get("state", []))
        objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"definition-switch:{index}:{start:08x}",
                    layer="patches",
                    kind="definition-switch",
                    start=start,
                    end=start + size,
                    label=row.get("name", f"Definition switch {_hex(start)}"),
                    source=_display_path(overrides_path),
                    description=row.get("description", ""),
                    role=row.get("category", ""),
                    patch="definition-controls",
                    patch_status="available",
                    tags=("patch", "definition-control", row.get("category", "")),
                    meta=_meta(storage=row.get("storage"), states=states),
                )
            )
        )
    return objects


def _checksum_objects(rom: str, registry_value: str | Path, rom_size: int) -> list[dict[str, Any]]:
    registry = _repo_path(registry_value)
    try:
        layout = rom_checksums.layout_for_rom(rom, registry)
    except rom_checksums.ChecksumError as error:
        raise ModelError(str(error)) from error
    if layout.rom_size != rom_size:
        raise ModelError(
            f"{registry}: checksum layout for {rom} has size {layout.rom_size:#x}, "
            f"expected {rom_size:#x}"
        )
    source_name = f"{_display_path(registry)} [layout.{layout.key}]"
    objects: list[dict[str, Any]] = []
    for name, start, width in layout.checksum_fields:
        objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"checksum-field:{name}",
                    layer="integrity",
                    kind="checksum-field",
                    start=start,
                    end=start + width,
                    label=f"{_humanize(name)} field",
                    source=source_name,
                    description="Stored checksum reference from the registered target layout.",
                    role="checksum field",
                    tags=("checksum", "field"),
                    meta=_meta(width_bytes=width),
                )
            )
        )
    for domain in layout.domains:
        name = domain.key
        start = domain.start
        end = domain.end
        exclusions = domain.exclusions
        if not (0 <= start < end <= rom_size):
            raise ModelError(f"{registry}: invalid checksum domain {name}")
        objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"checksum-domain:{name}",
                    layer="integrity",
                    kind="checksum-domain",
                    start=start,
                    end=end,
                    label=f"{_humanize(name)} domain",
                    source=source_name,
                    description="Half-open checksum coverage domain.",
                    role="checksum domain",
                    tags=("checksum", "domain"),
                    meta=_meta(excluded_words=len(exclusions)),
                )
            )
        )
    return objects
