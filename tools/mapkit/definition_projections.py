"""Project canonical editor facts onto reviewed relocated ROM addresses.

Exact-code inheritance and relocated definition projection are deliberately
separate contracts. This module consumes only tracked address correspondences,
binds them to exact stock-image hashes, and produces an in-memory target model.
It does not create target semantic claims in Memgraph.
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from romcore import rom as romkit
from romcore import rom_checksums

from patches import launch_control, map_switching, rom_address_profiles, runtime_targets
from tools.mapkit import vq37_native_fuel_cut, vq37_native_tables
from tools.mapkit.definition_projections_registry import (
    ADDRESS_FIELDS,
    ADDRESS_RE,
    DEFAULT_REGISTRY,
    ENTITIES,
    MAPPED_STATUSES,
    PROJECTION_FIELDS,
    SHA256_RE,
    STATUS_HOMOLOGOUS,
    STATUS_UNSUPPORTED,
    STOCK_FIRST_STATE_SWITCHES,
    STOCK_MATCHING_STATE_SWITCHES,
    SWITCH_NAMES,
    AddressBinding,
    AppliedAddressProjection,
    DefinitionProjection,
    DefinitionProjectionError,
    load_registry,
    projection_for_rom,
    verify_image_binding,
)
from tools.protocols import can_telemetry

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

__all__ = [
    "ADDRESS_FIELDS",
    "ADDRESS_RE",
    "DEFAULT_REGISTRY",
    "ENTITIES",
    "MAPPED_STATUSES",
    "PROJECTION_FIELDS",
    "SHA256_RE",
    "STATUS_HOMOLOGOUS",
    "STATUS_UNSUPPORTED",
    "STOCK_FIRST_STATE_SWITCHES",
    "STOCK_MATCHING_STATE_SWITCHES",
    "SWITCH_NAMES",
    "AddressBinding",
    "AppliedAddressProjection",
    "DefinitionProjection",
    "DefinitionProjectionError",
    "apply_projection",
    "load_registry",
    "main",
    "map_switching_definition_layout",
    "projection_for_rom",
    "published_channel_fields",
    "rolling_launch_definition_layout",
    "unpublished_operands",
    "validate_registry",
    "verify_image_binding",
]


class _StatusBearing(Protocol):
    @property
    def status(self) -> str: ...


class _ProjectionHeader(Protocol):
    @property
    def source(self) -> str: ...

    @property
    def address_path(self) -> Path: ...


class _BindingEvidence(Protocol):
    @property
    def source(self) -> str: ...

    @property
    def evidence(self) -> str: ...


@dataclass(frozen=True)
class _ProjectionContext:
    projection: DefinitionProjection
    image: romkit.Image
    overrides: Mapping[str, Any]
    target_calibrations: Mapping[tuple[str, str], Mapping[str, Any]]


def _downgrade(value: str | None, binding: _StatusBearing) -> str | None:
    if binding.status == STATUS_HOMOLOGOUS:
        return "candidate" if value in {"code", "silicon"} else value
    # A hardware result holds for the measured ROM; a reviewed target shares
    # only its code basis.
    return "code" if value == "silicon" else value


def _apply_target_calibration(
    model: dict[str, Any],
    overrides: dict[str, Any],
    binding: AddressBinding,
    calibrations: Mapping[tuple[str, str], Mapping[str, Any]],
) -> None:
    calibration = calibrations.get((binding.entity, binding.target))
    if calibration is None:
        return
    level = calibration["scale_conf"]
    if level in {"unknown", "pattern"}:
        model.update(vq37_native_tables.STORED_COUNT_SCALE)
        overrides.setdefault(binding.target, {}).update(
            vq37_native_tables.STORED_COUNT_PRESENTATION
        )
    elif level in {"code", "silicon"}:
        model.update(
            {key: calibration[key] for key in ("units", "scale_expr", "to_byte", "scale_conf")}
        )
    if calibration.get("static_axis_x") is not None:
        overrides.setdefault(binding.target, {})["static_axis_x"] = list(
            calibration["static_axis_x"]
        )
    note = calibration.get("note")
    if note:
        if isinstance(note, list):
            note = " ".join(note)
        model["note"] = f"{model.get('note', '')} {note}".strip()


def _variant_label(variant: str) -> str:
    return variant.replace("_", " ").title()


def _append_projection_note(
    note: str,
    projection: _ProjectionHeader,
    binding: _BindingEvidence,
) -> str:
    evidence = binding.evidence.rstrip()
    end = "" if evidence.endswith((".", "!", "?")) else "."
    statement = (
        f"Definition address projected from {projection.source} "
        f"{binding.source} through {projection.address_path.name}: "
        f"{evidence}{end}"
    )
    return f"{note.rstrip()} {statement}".strip()


def _select_axis_binding(
    rows: Sequence[AddressBinding],
    variant: str,
    map_source: str,
) -> AddressBinding:
    if len(rows) == 1:
        return rows[0]
    matches = [row for row in rows if row.variant == variant]
    if len(matches) != 1:
        raise DefinitionProjectionError(
            f"{map_source}: axis projection for variant {variant!r} is ambiguous"
        )
    return matches[0]


def _target_switches(
    projection: DefinitionProjection,
    source_switches: object,
    image: romkit.Image,
) -> list[dict[str, Any]]:
    entries = [source_switches] if isinstance(source_switches, dict) else source_switches
    if not isinstance(entries, list):
        raise DefinitionProjectionError("definition switches must be a list")
    by_name = {entry.get("name"): entry for entry in entries}
    projected: list[dict[str, Any]] = []
    for key, address in projection.switch_addresses:
        name = SWITCH_NAMES[key]
        source = by_name.get(name)
        if source is None:
            raise DefinitionProjectionError(
                f"{projection.target}: source switch {name!r} is absent"
            )
        entry = copy.deepcopy(source)
        entry["address"] = f"0x{address:X}"
        if key in STOCK_FIRST_STATE_SWITCHES:
            expected = bytes.fromhex(entry["state"][0]["data"])
            actual = image.data[address : address + len(expected)]
            if actual != expected:
                raise DefinitionProjectionError(
                    f"{projection.target}: {name} stock bytes at "
                    f"{address:#x} are {actual.hex()}, expected {expected.hex()}"
                )
        elif key in STOCK_MATCHING_STATE_SWITCHES:
            valid_states = {bytes.fromhex(state["data"]) for state in entry["state"]}
            width = len(next(iter(valid_states)))
            actual = image.data[address : address + width]
            if actual not in valid_states:
                raise DefinitionProjectionError(
                    f"{projection.target}: {name} stock bytes at "
                    f"{address:#x} are {actual.hex()}, not in declared states "
                    f"{sorted(raw.hex() for raw in valid_states)}"
                )
        projected.append(entry)
    return projected


def _select_projection_bindings(
    projection: DefinitionProjection,
    maps: Mapping[str, Any],
    axes: Mapping[str, Any],
    overrides: Mapping[str, Any],
    required: set[str],
) -> tuple[list[AddressBinding], list[AddressBinding]]:
    mapped_rows = [binding for binding in projection.bindings if binding.mapped]
    selected_sources: set[str] = set(required)
    switching = overrides.get("map_switching", {})
    if projection.map_switching and isinstance(switching, dict) and switching.get("enabled", False):
        selected_sources.update(
            f"{family.canonical_address:08x}" for family in map_switching.load_layout().families
        )

    # The Ghidra operand correspondence is intentionally broader than the
    # editor model. Apply only visible tables and mandatory runtime families;
    # the remaining rows stay available as durable analysis evidence.
    map_rows = [
        binding
        for binding in mapped_rows
        if binding.entity == "Map" and binding.source in maps and binding.source in selected_sources
    ]
    needed_axes = {
        address
        for binding in map_rows
        for key in ("axis_x", "axis_y")
        for address in maps[binding.source].get(key, [])
    }
    # A target-native table may index a canonical axis that no visible source
    # map of this target needs; the axis correspondence row still projects it.
    native_axis_targets = vq37_native_tables.table_axis_keys(projection.target)
    needed_axes |= {
        binding.source
        for binding in mapped_rows
        if binding.entity == "Axis" and binding.target in native_axis_targets
    }
    # Direct-row-major tables can expose an operand that is represented as a
    # reviewed static axis rather than an :Axis fact. Such rows are not needed
    # by the target editor model.
    axis_rows = [
        binding
        for binding in mapped_rows
        if binding.entity == "Axis" and binding.source in axes and binding.source in needed_axes
    ]
    covered = {binding.source for binding in map_rows} | set(projection.unsupported_maps)
    missing = sorted(required - covered)
    if missing:
        raise DefinitionProjectionError(
            f"{projection.target}: visible source maps lack correspondence: " + ", ".join(missing)
        )
    return map_rows, axis_rows


def _project_axes(
    ctx: _ProjectionContext,
    axes: Mapping[str, Any],
    axis_rows: Sequence[AddressBinding],
) -> tuple[dict[str, Any], dict[str, Any]]:
    source_axis_overrides = ctx.overrides.get("axis", {})
    if not isinstance(source_axis_overrides, dict):
        raise DefinitionProjectionError("definition axis overrides must be a table")
    projected_axes: dict[str, Any] = {}
    projected_axis_overrides: dict[str, Any] = {}
    for binding in axis_rows:
        axis = copy.deepcopy(axes[binding.source])
        axis["addr"] = binding.target
        axis["confidence"] = _downgrade(axis.get("confidence"), binding)
        axis["scale_conf"] = _downgrade(axis.get("scale_conf"), binding)
        axis["note"] = _append_projection_note(axis.get("note", ""), ctx.projection, binding)
        projected_axes[binding.target] = axis
        if binding.source in source_axis_overrides:
            projected_axis_overrides[binding.target] = copy.deepcopy(
                source_axis_overrides[binding.source]
            )
        _apply_target_calibration(axis, projected_axis_overrides, binding, ctx.target_calibrations)
    return projected_axes, projected_axis_overrides


def _validate_projected_axes(
    projection: DefinitionProjection,
    projected_axes: Mapping[str, dict[str, Any]],
    axis_rows: Sequence[AddressBinding],
    image: romkit.Image,
) -> None:
    for binding in axis_rows:
        axis = projected_axes[binding.target]
        start = int(binding.target, 16)
        end = start + axis["len"] * romkit.ELEM[axis["storagetype"]]
        if end > len(image):
            raise DefinitionProjectionError(
                f"{projection.target}: mapped Axis {binding.target} is outside the stock image"
            )
        values = image.values(binding.target, axis["len"], axis["storagetype"])
        if romkit.erased(values, axis["storagetype"]):
            raise DefinitionProjectionError(
                f"{projection.target}: mapped Axis {binding.target} is erased"
            )
        if not romkit.monotone(values):
            raise DefinitionProjectionError(
                f"{projection.target}: mapped Axis {binding.target} is not monotone"
            )
        axis["values"] = values


def _remap_map_axes(
    projection: DefinitionProjection,
    calibration: dict[str, Any],
    binding: AddressBinding,
    axis_by_source: Mapping[str, Sequence[AddressBinding]],
) -> None:
    for key in ("axis_x", "axis_y"):
        remapped: list[str] = []
        for source_axis in calibration.get(key, []):
            rows = axis_by_source.get(source_axis, ())
            if not rows:
                raise DefinitionProjectionError(
                    f"{projection.target}: Map {binding.source} uses unmapped Axis {source_axis}"
                )
            remapped.append(_select_axis_binding(rows, binding.variant, binding.source).target)
        calibration[key] = remapped


def _validate_projected_map(
    projection: DefinitionProjection,
    calibration: Mapping[str, Any],
    binding: AddressBinding,
    image: romkit.Image,
) -> None:
    element_size = romkit.ELEM[calibration["storagetype"]]
    length = calibration["width"] * (calibration.get("height") or 1)
    start = int(binding.target, 16)
    end = start + length * element_size
    if end > len(image):
        raise DefinitionProjectionError(
            f"{projection.target}: mapped Map {binding.target} is outside the stock image"
        )
    values = image.values(binding.target, length, calibration["storagetype"])
    if romkit.erased(values, calibration["storagetype"]):
        raise DefinitionProjectionError(
            f"{projection.target}: mapped Map {binding.target} is erased"
        )


def _project_maps(
    ctx: _ProjectionContext,
    maps: Mapping[str, Any],
    map_rows: Sequence[AddressBinding],
    axis_by_source: Mapping[str, Sequence[AddressBinding]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, list[AddressBinding]]]:
    source_tables = ctx.overrides.get("table", {})
    if not isinstance(source_tables, dict):
        raise DefinitionProjectionError("definition table overrides must be a table")
    projected_maps: dict[str, Any] = {}
    projected_tables: dict[str, Any] = {}
    map_targets: dict[str, list[AddressBinding]] = {}
    for binding in map_rows:
        source_map = maps.get(binding.source)
        if source_map is None:
            raise DefinitionProjectionError(
                f"{ctx.projection.address_path}: source Map {binding.source} is absent"
            )
        calibration = copy.deepcopy(source_map)
        calibration["addr"] = binding.target
        calibration["confidence"] = _downgrade(calibration.get("confidence"), binding)
        calibration["scale_conf"] = _downgrade(calibration.get("scale_conf"), binding)
        _remap_map_axes(ctx.projection, calibration, binding, axis_by_source)
        calibration["wrappers"] = []
        calibration["kernels"] = []
        calibration["accessors"] = []
        calibration["resolver_kinds"] = []
        calibration["diagnostic_bindings"] = []
        calibration["note"] = _append_projection_note(
            calibration.get("note", ""), ctx.projection, binding
        )
        if binding.variant:
            label = _variant_label(binding.variant)
            calibration["semantics"] = f"{calibration['semantics']} Target variant: {label}."
        projected_maps[binding.target] = calibration
        map_targets.setdefault(binding.source, []).append(binding)

        source_override = source_tables.get(binding.source)
        if source_override is not None:
            target_override = copy.deepcopy(source_override)
            if binding.variant and target_override.get("name"):
                target_override["name"] = (
                    f"{target_override['name']} - {_variant_label(binding.variant)}"
                )
            projected_tables[binding.target] = target_override
        _apply_target_calibration(calibration, projected_tables, binding, ctx.target_calibrations)
        _validate_projected_map(ctx.projection, calibration, binding, ctx.image)
    return projected_maps, projected_tables, map_targets


def _project_masked_views(
    overrides: Mapping[str, Any],
    map_targets: Mapping[str, Sequence[AddressBinding]],
) -> list[dict[str, Any]]:
    source_views = overrides.get("masked_view", [])
    if isinstance(source_views, dict):
        source_views = [source_views]
    if not isinstance(source_views, list):
        raise DefinitionProjectionError("masked_view must be a list")
    target_views: list[dict[str, Any]] = []
    for view in source_views:
        for binding in map_targets.get(str(view.get("source", "")).lower(), ()):
            target_view = copy.deepcopy(view)
            target_view["source"] = binding.target
            if binding.variant:
                target_view["name"] = f"{target_view['name']} - {_variant_label(binding.variant)}"
            target_views.append(target_view)
    return target_views


def _build_projected_overrides(
    ctx: _ProjectionContext,
    projected_tables: dict[str, Any],
    projected_axis_overrides: dict[str, Any],
    axis_by_source: Mapping[str, Sequence[AddressBinding]],
    map_targets: Mapping[str, Sequence[AddressBinding]],
) -> dict[str, Any]:
    projected_overrides: dict[str, Any] = copy.deepcopy(dict(ctx.overrides))
    projected_overrides["table"] = projected_tables
    if projected_axis_overrides:
        projected_overrides["axis"] = projected_axis_overrides
    else:
        projected_overrides.pop("axis", None)

    source_axis_views = ctx.overrides.get("axisview", {})
    if not isinstance(source_axis_views, dict):
        raise DefinitionProjectionError("definition axisview must be a table")
    projected_axis_views: dict[str, Any] = {}
    for source_axis, value in source_axis_views.items():
        for binding in axis_by_source.get(source_axis, ()):
            projected_axis_views[binding.target] = copy.deepcopy(value)
    if projected_axis_views:
        projected_overrides["axisview"] = projected_axis_views
    else:
        projected_overrides.pop("axisview", None)

    target_views = _project_masked_views(ctx.overrides, map_targets)
    if target_views:
        projected_overrides["masked_view"] = target_views
    else:
        projected_overrides.pop("masked_view", None)

    projected_overrides["switch"] = _target_switches(
        ctx.projection, ctx.overrides.get("switch", []), ctx.image
    )
    projected_overrides["map_switching"] = {"enabled": ctx.projection.map_switching}
    projected_overrides["rolling_launch"] = {"enabled": ctx.projection.rolling_launch}
    projected_overrides["rom"]["comment"] = {"text": ctx.projection.comment}
    unpublished = unpublished_operands(ctx.projection.target, ctx.overrides)
    if unpublished:
        projected_overrides["channel"] = {
            operand: entry
            for operand, entry in projected_overrides["channel"].items()
            if operand not in unpublished
        }
        for table in projected_tables.values():
            if table.get("static_axis_operand") in unpublished:
                del table["static_axis_operand"]
    return projected_overrides


def _apply_native_extensions(
    ctx: _ProjectionContext,
    projected_maps: dict[str, Any],
    projected_axes: dict[str, Any],
    projected_overrides: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    try:
        projected_maps, projected_overrides = vq37_native_fuel_cut.apply_target(
            ctx.projection.target,
            projected_maps,
            projected_overrides,
            ctx.image,
        )
    except vq37_native_fuel_cut.NativeFuelCutError as error:
        raise DefinitionProjectionError(str(error)) from error

    try:
        projected_maps, projected_axes, projected_overrides = vq37_native_tables.apply_target(
            ctx.projection.target,
            projected_maps,
            projected_axes,
            projected_overrides,
            ctx.image,
        )
    except vq37_native_tables.NativeTableError as error:
        raise DefinitionProjectionError(str(error)) from error
    return projected_maps, projected_axes, projected_overrides


def apply_projection(  # noqa: PLR0913
    projection: DefinitionProjection,
    maps: Mapping[str, Any],
    axes: Mapping[str, Any],
    overrides: Mapping[str, Any],
    image: romkit.Image,
    *,
    required_maps: Iterable[str] = (),
    target_calibrations: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> AppliedAddressProjection:
    """Return a target-addressed definition model from canonical source facts."""
    if image.rom != projection.target:
        raise DefinitionProjectionError(
            f"projection targets {projection.target}, image is {image.rom}"
        )
    required = set(required_maps)
    ctx = _ProjectionContext(
        projection=projection,
        image=image,
        overrides=overrides,
        target_calibrations={} if target_calibrations is None else target_calibrations,
    )
    map_rows, axis_rows = _select_projection_bindings(projection, maps, axes, overrides, required)
    axis_by_source: dict[str, list[AddressBinding]] = {}
    for binding in axis_rows:
        axis_by_source.setdefault(binding.source, []).append(binding)

    projected_axes, projected_axis_overrides = _project_axes(ctx, axes, axis_rows)
    projected_maps, projected_tables, map_targets = _project_maps(
        ctx, maps, map_rows, axis_by_source
    )
    _validate_projected_axes(projection, projected_axes, axis_rows, image)
    projected_overrides = _build_projected_overrides(
        ctx,
        projected_tables,
        projected_axis_overrides,
        axis_by_source,
        map_targets,
    )
    projected_maps, projected_axes, projected_overrides = _apply_native_extensions(
        ctx, projected_maps, projected_axes, projected_overrides
    )

    return AppliedAddressProjection(
        maps=projected_maps,
        axes=projected_axes,
        overrides=projected_overrides,
        mapped_map_count=len(projected_maps),
        mapped_axis_count=len(projected_axes),
        unsupported_required_maps=tuple(sorted(required & projection.unsupported_maps)),
    )


@cache
def published_channel_fields() -> dict[str, str]:
    """Return custom telemetry field names keyed by canonical channel key."""
    schema = can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA)
    return {
        str(can_telemetry.engineering_key(field["name"])): str(field["name"])
        for field in can_telemetry.schema_fields(schema)
    }


def unpublished_operands(rom: str, overrides: Mapping[str, Any]) -> frozenset[str]:
    """Return the declared lookup operands whose telemetry channel a target lacks.

    A stock editor target has no custom telemetry channels. A runtime
    target also omits channels whose fields use a cleared zero source.
    """
    published = published_channel_fields()
    missing = set(published)
    if rom in runtime_targets.SUPPORTED_ROMS:
        try:
            profile = rom_address_profiles.profile_for_rom(rom)
        except rom_address_profiles.AddressProfileError as error:
            raise DefinitionProjectionError(str(error)) from error
        if profile.capabilities.can_telemetry:
            missing = {
                channel_key
                for channel_key, field in published.items()
                if field in profile.telemetry_unavailable
            }
    declarations = overrides.get("channel", {})
    if not isinstance(declarations, dict):
        raise DefinitionProjectionError("channel must be a TOML table")
    return frozenset(
        operand
        for operand, entry in declarations.items()
        if isinstance(entry, dict) and entry.get("key") in missing
    )


def map_switching_definition_layout(
    projection: DefinitionProjection,
) -> map_switching.Layout:
    """Materialize the target's five-slot editor storage layout."""
    try:
        target = runtime_targets.load_runtime_target(projection.target)
    except runtime_targets.RuntimeTargetError as error:
        raise DefinitionProjectionError(str(error)) from error
    if not isinstance(target.map_layout, map_switching.Layout):
        raise DefinitionProjectionError(f"{projection.target}: invalid runtime map layout")
    if target.map_layout.source_sha256 != projection.target_sha256:
        raise DefinitionProjectionError(
            f"{projection.target}: runtime map layout image binding differs "
            "from definition projection"
        )
    return target.map_layout


def rolling_launch_definition_layout(
    projection: DefinitionProjection,
) -> launch_control.Layout:
    """Return the target configuration address used by editor controls."""
    try:
        target = runtime_targets.load_runtime_target(projection.target)
    except runtime_targets.RuntimeTargetError as error:
        raise DefinitionProjectionError(str(error)) from error
    if target.launch_control_layout is None:
        raise DefinitionProjectionError(
            f"{projection.target}: Rolling Launch runtime is unavailable"
        )
    if not isinstance(target.launch_control_layout, launch_control.Layout):
        raise DefinitionProjectionError(f"{projection.target}: invalid Rolling Launch layout")
    if target.launch_control_layout.source_sha256 != projection.target_sha256:
        raise DefinitionProjectionError(
            f"{projection.target}: Rolling Launch layout image binding differs "
            "from definition projection"
        )
    return target.launch_control_layout


def _validate_target_projection(
    target: str,
    projection: DefinitionProjection,
) -> dict[str, Any]:
    verify_image_binding(projection)
    source_image = romkit.load(projection.source)
    target_image = romkit.load(target)
    for binding in projection.bindings:
        if int(binding.source, 16) >= len(source_image):
            raise DefinitionProjectionError(
                f"{target}: source {binding.entity} {binding.source} is outside the stock image"
            )
        if binding.mapped and int(binding.target, 16) >= len(target_image):
            raise DefinitionProjectionError(
                f"{target}: target {binding.entity} {binding.target} is outside the stock image"
            )
    map_layout = map_switching_definition_layout(projection) if projection.map_switching else None
    launch_layout = (
        rolling_launch_definition_layout(projection) if projection.rolling_launch else None
    )
    if projection.checksum:
        rom_checksums.layout_for_rom(target)
    try:
        native_maps, _native_overrides = vq37_native_fuel_cut.apply_target(
            target,
            {},
            {"table": {}},
            target_image,
        )
    except vq37_native_fuel_cut.NativeFuelCutError as error:
        raise DefinitionProjectionError(str(error)) from error
    projected_axis_targets = {
        binding.target: None
        for binding in projection.bindings
        if binding.entity == "Axis" and binding.mapped
    }
    try:
        registered_maps, _registered_axes, _registered_overrides = vq37_native_tables.apply_target(
            target,
            {},
            projected_axis_targets,
            {"table": {}},
            target_image,
        )
    except vq37_native_tables.NativeTableError as error:
        raise DefinitionProjectionError(str(error)) from error
    return {
        "bindings": len(projection.bindings),
        "mapped": sum(binding.mapped for binding in projection.bindings),
        "unsupported": len(projection.unsupported_maps),
        "checksum": projection.checksum,
        "map_families": len(map_layout.families) if map_layout else 0,
        "native_maps": len(native_maps) + len(registered_maps),
        "rolling_configuration": (launch_layout.configuration.start if launch_layout else None),
    }


def validate_registry(path: Path | str = DEFAULT_REGISTRY) -> dict[str, dict[str, Any]]:
    """Validate every declared projection and its exact image bindings."""
    projections = load_registry(path)
    return {
        target: _validate_target_projection(target, projection)
        for target, projection in projections.items()
    }


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Validate SHA-bound relocated definition projections"
    )
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    args = parser.parse_args(argv)
    if not args.check:
        parser.error("--check is required")
    for target, values in validate_registry(args.registry).items():
        rolling_configuration = values["rolling_configuration"]
        rolling_text = (
            f"{rolling_configuration:#x}" if rolling_configuration is not None else "disabled"
        )
        print(
            f"{target}: bindings={values['bindings']}, "
            f"mapped={values['mapped']}, "
            f"unsupported={values['unsupported']}, "
            f"checksum={'verified' if values['checksum'] else 'unknown'}, "
            f"map_families={values['map_families']}, "
            f"native_maps={values['native_maps']}, "
            f"rolling_configuration={rolling_text}"
        )
    print("status=PASS; no default target selected")


if __name__ == "__main__":
    main()
