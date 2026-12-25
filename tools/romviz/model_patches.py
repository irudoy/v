"""Patch layout, assembly segment, and telemetry profile object builders for romviz."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from patches import registry
from tools.romviz import patch_layer
from tools.romviz.model_address_profiles import (
    _address_profile_objects,
    _emit_romviz_export_objects,
)
from tools.romviz.model_manifests import (
    ModelError,
    _current_root,
    _display_path,
    _humanize,
    _meta,
    _parse_address,
    _PatchDetails,
    _PatchScope,
    _repo_path,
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


def _patch_layout_objects(spec: Mapping[str, Any], rom_size: int) -> list[dict[str, Any]]:
    path = _repo_path(spec["path"])
    with path.open("rb") as source:
        raw = tomllib.load(source)
    expected_rom = spec.get("source_rom", spec["target_rom"])
    if raw.get("rom") != expected_rom:
        raise ModelError(
            f"{path}: patch source ROM is {raw.get('rom')!r}, expected {expected_rom!r}"
        )
    desc = registry.feature_for_manifest(path) or registry.FEATURE_BY_SLUG.get(spec["id"])
    if desc is None:
        raise ModelError(f"no patch feature registered for {path} ({spec['id']!r})")
    layout = desc.load_layout(path=path)
    export = desc.export_romviz(layout)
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
    _emit_romviz_export_objects(scope, export, rom_size, projected=False)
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
