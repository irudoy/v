"""Patch layout, assembly segment, and telemetry profile object builders for romviz."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.romviz import patch_layer
from tools.romviz.model_address_profiles import _address_profile_objects
from tools.romviz.model_manifests import (
    ModelError,
    _current_root,
    _display_path,
    _hex,
    _humanize,
    _meta,
    _object,
    _ObjectSpec,
    _parse_address,
    _PatchDetails,
    _PatchScope,
    _repo_path,
    _storage_width,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


def _advance_assembly_cursor(line: str, cursor: int, context: str) -> int:
    if line.startswith(".align "):
        alignment = int(line[7:].strip(), 0)
        if alignment <= 0 or alignment & (alignment - 1):
            raise ModelError(f"{context}: invalid alignment")
        return (cursor + alignment - 1) & -alignment
    directive = next(
        (
            (prefix, width)
            for prefix, width in ((".byte ", 1), (".word ", 2), (".long ", 4))
            if line.startswith(prefix)
        ),
        None,
    )
    if directive is not None:
        prefix, width = directive
        values = [item.strip() for item in line[len(prefix) :].split(",") if item.strip()]
        return cursor + width * len(values)
    if line.startswith("."):
        raise ModelError(f"{context}: unsupported directive")
    return cursor + 2


def _assembly_segments(path: str | Path, rom_size: int) -> list[tuple[int, int]]:
    """Measure the small .org/.align/.byte/.word/.long SH source subset."""
    path = Path(path)
    cursor: int | None = None
    segment_start: int | None = None
    segments: list[tuple[int, int]] = []
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("//", 1)[0].strip()
        if not line or line.endswith(":"):
            continue
        if line.startswith(".org "):
            if segment_start is not None and cursor is not None and cursor > segment_start:
                segments.append((segment_start, cursor))
            cursor = _parse_address(line[5:].strip(), f"{path}:{line_number}")
            segment_start = cursor
            continue
        if cursor is None:
            continue
        cursor = _advance_assembly_cursor(line, cursor, f"{path}:{line_number}")
        if cursor > rom_size:
            raise ModelError(f"{path}:{line_number}: assembly exceeds ROM")
    if segment_start is not None and cursor is not None and cursor > segment_start:
        segments.append((segment_start, cursor))
    return segments


def _add_layout_assembly_units(scope: _PatchScope, raw: Mapping[str, Any]) -> None:
    patch_label = scope.patch_label
    unit_by_region: dict[str, dict[str, Any]] = {}
    for unit in raw.get("assembly_unit", []):
        for region_key in unit.get("code_regions", []):
            unit_by_region[region_key] = unit
    for row in raw.get("code_region", []):
        unit = unit_by_region.get(row["key"], {})
        scope.add(
            "patch-code",
            row["key"],
            (row["start"], row["end"]),
            f"{patch_label}: {_humanize(row['key'])}",
            _PatchDetails(
                meta=_meta(
                    entry=_hex(row.get("entry", row["start"])),
                    assembly=unit.get("source", ""),
                    instructions=unit.get("instruction_count", ""),
                    data_bytes=unit.get("data_bytes", ""),
                ),
            ),
        )
    for unit in raw.get("assembly_unit", []):
        if unit.get("code_regions"):
            continue
        scope.add(
            "patch-data",
            f"assembly-{unit['key']}",
            (unit["start"], unit["end"]),
            f"{patch_label}: {_humanize(unit['key'])}",
            _PatchDetails(
                meta=_meta(
                    assembly=unit.get("source", ""),
                    data_bytes=unit.get("data_bytes", ""),
                ),
            ),
        )


def _add_layout_regions(scope: _PatchScope, raw: Mapping[str, Any]) -> None:
    patch_label = scope.patch_label
    claimed: list[tuple[int, int, str]] = []
    if "claimed_rom_start" in raw and "claimed_rom_end" in raw:
        claimed.append((raw["claimed_rom_start"], raw["claimed_rom_end"], "primary"))
    if "owned_rom_start" in raw and "owned_rom_end" in raw:
        claimed.append((raw["owned_rom_start"], raw["owned_rom_end"], "owned"))
    for index, row in enumerate(raw.get("claimed_rom_extension", [])):
        claimed.append((row["start"], row["end"], f"extension-{index + 1}"))
    for start, end, key in claimed:
        scope.add("patch-claim", key, (start, end), f"{patch_label} claimed ROM")

    if "free_rom_start" in raw and "free_rom_end" in raw:
        scope.add(
            "erased-envelope",
            "free-rom",
            (raw["free_rom_start"], raw["free_rom_end"]),
            f"{patch_label} verified erased envelope",
        )
    if "reserved_rom_start" in raw and "reserved_rom_end" in raw:
        scope.add(
            "patch-reserve",
            "reserved-rom",
            (raw["reserved_rom_start"], raw["reserved_rom_end"]),
            f"{patch_label} future ROM reserve",
        )
    _add_layout_assembly_units(scope, raw)


def _add_layout_configs_and_feedback(scope: _PatchScope, raw: Mapping[str, Any]) -> None:
    patch_label = scope.patch_label
    if "configuration_address" in raw and "configuration_size" in raw:
        start = raw["configuration_address"]
        scope.add(
            "patch-configuration",
            "configuration",
            (start, start + raw["configuration_size"]),
            f"{patch_label} configuration",
        )
    if "efficiency_address" in raw and "efficiency_size" in raw:
        start = raw["efficiency_address"]
        scope.add(
            "patch-data",
            "efficiency",
            (start, start + raw["efficiency_size"]),
            f"{patch_label} efficiency table",
        )
    for sub_key, sub_label in (
        ("cruise_free", "Cruise-free configuration"),
        ("eeprom_persistence", "EEPROM persistence configuration"),
    ):
        sub = raw.get(sub_key, {})
        if "config_address" in sub and "config_size" in sub:
            start = sub["config_address"]
            scope.add(
                "patch-configuration",
                sub_key,
                (start, start + sub["config_size"]),
                f"{patch_label}: {sub_label}",
            )
    if "mailbox_record_address" in raw:
        start = raw["mailbox_record_address"]
        scope.add(
            "patch-site",
            "mailbox-record",
            (start, start + 4),
            f"{patch_label} mailbox record",
            _PatchDetails(meta=_meta(stock=_hex(raw.get("mailbox_record_stock", 0)))),
        )
    feedback = raw.get("feedback", {})
    if "config_record_address" in feedback:
        start = feedback["config_record_address"]
        scope.add(
            "patch-site",
            "feedback-config-record",
            (start, start + 4),
            f"{patch_label} CAN mailbox record",
        )
    if "phase_counts_address" in feedback:
        start = feedback["phase_counts_address"]
        scope.add(
            "patch-data",
            "feedback-phase-counts",
            (start, start + 2),
            f"{patch_label} feedback timing",
        )


def _add_layout_families(scope: _PatchScope, raw: Mapping[str, Any]) -> None:
    slot_count = raw.get("slot_count", 5)
    for family in raw.get("family", []):
        width = family["width"] * family["height"] * (_storage_width(family["storage_type"]) or 1)
        for slot, start in enumerate(family.get("copies", []), 2):
            related = ({"label": "Canonical map", "address": family["canonical_address"]},)
            scope.add(
                "patch-map-copy",
                f"{family['key']}-map-{slot}",
                (start, start + width),
                f"{family['name']} - Map {slot}",
                _PatchDetails(
                    meta=_meta(
                        group=family.get("group"),
                        storage=family.get("storage_type"),
                        bytes=width,
                    ),
                    related=related,
                ),
            )
            scope.objects.append(
                _object(
                    _ObjectSpec(
                        object_id=f"custom-map:{scope.patch_id}:{family['key']}:map-{slot}",
                        layer="maps",
                        kind="custom-map",
                        start=start,
                        end=start + width,
                        label=f"{family['name']} - Map {slot}",
                        source=scope.source_name,
                        description=(
                            f"Custom map copy owned by the {scope.patch_label} composition."
                        ),
                        role=family.get("group", scope.patch_label),
                        patch=scope.patch_id,
                        patch_status=scope.status,
                        tags=(
                            "map",
                            "custom",
                            scope.patch_id,
                            scope.status,
                            family.get("group", ""),
                        ),
                        meta=_meta(
                            dimensions=f"{family['width']}x{family['height']}",
                            storage=family.get("storage_type"),
                            bytes=width,
                        ),
                        related=related,
                    )
                )
            )
        if "pointer_table" in family:
            start = family["pointer_table"]
            scope.add(
                "patch-pointer-table",
                family["key"],
                (start, start + slot_count * 4),
                f"{family['name']} pointer table",
                _PatchDetails(
                    related=({"label": "Canonical map", "address": family["canonical_address"]},),
                ),
            )


def _add_layout_hooks_and_diagnostics(
    scope: _PatchScope, raw: Mapping[str, Any], rom_size: int
) -> None:
    patch_label = scope.patch_label
    for row in raw.get("hook", []):
        related: list[dict[str, Any]] = []
        replacement = row.get("replacement")
        if isinstance(replacement, int) and replacement < rom_size:
            related.append({"label": "Replacement target", "address": replacement})
        stock = row.get("stock")
        if isinstance(stock, int) and stock < rom_size:
            related.append({"label": "Stock target/value", "address": stock})
        scope.add(
            "patch-hook",
            row["key"],
            (row["address"], row["address"] + row["width"]),
            f"{patch_label}: {_humanize(row['key'])}",
            _PatchDetails(
                description=row.get("purpose", ""),
                meta=_meta(
                    width_bytes=row["width"],
                    stock=_hex(stock) if isinstance(stock, int) else "",
                    replacement=_hex(replacement) if isinstance(replacement, int) else "",
                ),
                related=related,
            ),
        )
    for row in raw.get("anchor", []):
        scope.add(
            "patch-anchor",
            row["key"],
            (row["address"], row["address"] + row["width"]),
            f"{patch_label}: {_humanize(row['key'])}",
            _PatchDetails(description=row.get("purpose", "")),
        )
    for row in raw.get("diagnostic", []):
        start = row["pointer_address"]
        scope.add(
            "patch-diagnostic-pointer",
            f"did-{row['did']:04x}",
            (start, start + 4),
            f"{patch_label}: DID 0x{row['did']:04X} {row['name']}",
            _PatchDetails(meta=_meta(target=_hex(row["target"], 8), value_width=row["width"])),
        )


def _patch_layout_objects(spec: Mapping[str, Any], rom_size: int) -> list[dict[str, Any]]:
    path = _repo_path(spec["path"])
    with path.open("rb") as source:
        raw = tomllib.load(source)
    expected_rom = spec.get("source_rom", spec["target_rom"])
    if raw.get("rom") != expected_rom:
        raise ModelError(
            f"{path}: patch source ROM is {raw.get('rom')!r}, expected {expected_rom!r}"
        )
    objects: list[dict[str, Any]] = []
    scope = _PatchScope(
        patch_id=spec["id"],
        patch_label=spec["label"],
        status=spec["status"],
        source_name=_display_path(path),
        path=path,
        rom_size=rom_size,
        objects=objects,
    )
    _add_layout_regions(scope, raw)
    _add_layout_configs_and_feedback(scope, raw)
    _add_layout_families(scope, raw)
    _add_layout_hooks_and_diagnostics(scope, raw, rom_size)
    return objects


def _telemetry_profile_objects(
    spec: Mapping[str, Any], rom_size: int, warnings: list[str]
) -> list[dict[str, Any]]:
    path = _repo_path(spec["path"])
    if not path.exists():
        if spec.get("optional"):
            warnings.append(f"Optional patch profile {_display_path(path)} is unavailable.")
            return []
        raise ModelError(f"patch profile not found: {path}")
    with path.open("rb") as source:
        raw = tomllib.load(source)
    patch_label = spec["label"]
    objects: list[dict[str, Any]] = []
    scope = _PatchScope(
        patch_id=spec["id"],
        patch_label=patch_label,
        status=spec["status"],
        source_name=_display_path(path),
        path=path,
        rom_size=rom_size,
        objects=objects,
        default_description="Candidate allocation; not part of the composed ROM builder layout.",
    )
    scope.add(
        "patch-data",
        "source-tables",
        (raw["table_address"], raw["table_end"]),
        f"{patch_label} source tables",
        _PatchDetails(
            meta=_meta(profiles=len(raw.get("profile", [])), fields=len(raw.get("field", []))),
        ),
    )
    config_start = raw["configuration_address"]
    scope.add(
        "patch-configuration",
        "configuration",
        (config_start, config_start + 16),
        f"{patch_label} configuration",
    )
    for assembly_value in spec.get("assembly", []):
        assembly_path = _repo_path(assembly_value)
        if not assembly_path.exists():
            if spec.get("optional"):
                warnings.append(f"Optional assembly {_display_path(assembly_path)} is unavailable.")
                continue
            raise ModelError(f"assembly source not found: {assembly_path}")
        for index, bounds in enumerate(_assembly_segments(assembly_path, rom_size), 1):
            scope.add(
                "patch-code",
                f"{assembly_path.stem}-{index}",
                bounds,
                f"{patch_label}: {_humanize(assembly_path.stem)} {index}",
                _PatchDetails(source=_display_path(assembly_path)),
            )
    return objects


def _patch_objects(
    manifest: Mapping[str, Any],
    rom_size: int,
    warnings: list[str],
    family: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    for source_spec in patch_layer.discover_patch_specs(
        manifest, family, _current_root(), _display_path
    ):
        spec: dict[str, Any] = dict(source_spec)
        spec["target_rom"] = manifest["rom"]
        if spec["kind"] == "layout":
            path = _repo_path(spec["path"])
            if not path.exists() and spec.get("optional"):
                warnings.append(f"Optional patch layout {_display_path(path)} is unavailable.")
                continue
            objects.extend(_patch_layout_objects(spec, rom_size))
        elif spec["kind"] == "telemetry-profile":
            objects.extend(_telemetry_profile_objects(spec, rom_size, warnings))
        elif spec["kind"] == "address-profile":
            objects.extend(_address_profile_objects(spec, rom_size))
        else:
            raise ModelError(f"unsupported patch source kind {spec['kind']!r}")
    return objects
