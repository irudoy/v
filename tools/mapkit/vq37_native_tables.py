"""Load exact target-native calibration tables and axes for editor definitions.

The registry covers the VQ37VHR images and, for the target-native tables that
their relocated JK08A definition cannot state, the SH7058 (8MFK/9MFK) and
SH705828N images.
"""

from __future__ import annotations

import copy
import hashlib
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.mapkit import native_targets
from tools.mapkit import rom as romkit
from tools.mapkit.vq37_native_tables_parser import (
    AXIS_KINDS,
    EVIDENCE_LEVELS,
    IDENTIFIER_RE,
    INHERITED_OPTIONAL_FIELDS,
    INHERITED_TARGET_FIELDS,
    OPTIONAL_POINTER_FIELDS,
    OPTIONAL_TABLE_FIELDS,
    OPTIONAL_TARGET_FIELDS,
    POINTER_FIELDS,
    REQUIRED_AXIS_FIELDS,
    REQUIRED_TABLE_FIELDS,
    SCALE_FIELDS,
    SCHEMA_VERSION,
    SHA256_RE,
    STORED_COUNT_PRESENTATION,
    STORED_COUNT_SCALE,
    TARGET_FIELDS,
    NativeAxis,
    NativeTable,
    NativeTableError,
    PointerBinding,
    Target,
    _address,
    _address_key,
    _editor_note,
    _editor_presentation,
    _editor_scale,
    _evidence,
    _fields,
    _identifier,
    _mask,
    _number,
    _parse_absent,
    _parse_axis,
    _parse_inherited_target,
    _parse_table,
    _parse_target,
    _pointers,
    _resolve_targets,
    _scale,
    _sha256,
    _static_axis,
    _storagetype,
    _stored_count,
    _text,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = [
    "AXIS_KINDS",
    "DEFAULT_REGISTRY",
    "EVIDENCE_LEVELS",
    "IDENTIFIER_RE",
    "INHERITED_OPTIONAL_FIELDS",
    "INHERITED_TARGET_FIELDS",
    "OPTIONAL_POINTER_FIELDS",
    "OPTIONAL_TABLE_FIELDS",
    "OPTIONAL_TARGET_FIELDS",
    "POINTER_FIELDS",
    "REQUIRED_AXIS_FIELDS",
    "REQUIRED_TABLE_FIELDS",
    "ROOT",
    "SCALE_FIELDS",
    "SCHEMA_VERSION",
    "SHA256_RE",
    "STORED_COUNT_PRESENTATION",
    "STORED_COUNT_SCALE",
    "SUPPORTED_TARGETS",
    "TARGET_FAMILIES",
    "TARGET_FIELDS",
    "BlockSpec",
    "NativeAxis",
    "NativeTable",
    "NativeTableError",
    "PointerBinding",
    "Target",
    "_address",
    "_address_key",
    "_editor_note",
    "_editor_presentation",
    "_editor_scale",
    "_evidence",
    "_fields",
    "_identifier",
    "_mask",
    "_number",
    "_parse_absent",
    "_parse_axis",
    "_parse_inherited_target",
    "_parse_table",
    "_parse_target",
    "_pointers",
    "_resolve_targets",
    "_scale",
    "_sha256",
    "_static_axis",
    "_storagetype",
    "_stored_count",
    "_text",
    "apply_target",
    "load_registry",
    "table_axis_keys",
]

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REGISTRY = ROOT / "defs" / "registries" / "vq37-native-tables.toml"
# The target images by family, dynamically expanded from layout declarations in
# tools/mapkit/native_targets.py and rom-images/homology.toml.
TARGET_FAMILIES = native_targets.table_target_families()
SUPPORTED_TARGETS = frozenset().union(*TARGET_FAMILIES)


@dataclass(frozen=True)
class BlockSpec:
    address: int
    length: int
    storagetype: str
    expected_sha256: str
    constant_content: bool = False


def load_registry(path: Path | str = DEFAULT_REGISTRY) -> dict[str, Target]:
    """Return the validated target-native registry keyed by ROM."""
    path = Path(path)
    try:
        st = path.stat()
    except OSError as error:
        raise NativeTableError(f"native table registry cannot be read: {path}") from error
    return dict(_load_registry_cached(path.resolve(), st.st_mtime_ns, st.st_size))


@cache
def _load_registry_cached(path: Path, _mtime_ns: int, _size: int) -> dict[str, Target]:
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise NativeTableError(f"native table registry cannot be read: {path}") from error
    if (
        set(document) != {"schema_version", "target"}
        or document["schema_version"] != SCHEMA_VERSION
    ):
        raise NativeTableError(f"{path}: unsupported registry schema")
    rows = document["target"]
    if not isinstance(rows, dict) or set(rows) != SUPPORTED_TARGETS:
        actual = sorted(rows) if isinstance(rows, dict) else []
        raise NativeTableError(
            f"{path}: target set differs; actual={actual} expected={sorted(SUPPORTED_TARGETS)}"
        )
    result = _resolve_targets(rows, path)
    # Every image of a family is reviewed against the role set of its family.
    # A role that a target neither carries nor declares absent with a reason is
    # stale rather than different, and an absence that no target of the family
    # contradicts is stale too.
    present = {
        rom: {entity.identifier for entity in (*target.tables, *target.axes)}
        for rom, target in result.items()
    }
    for family in TARGET_FAMILIES:
        expected = set.union(*(present[rom] for rom in family))
        for rom in sorted(family):
            covered = present[rom] | set(result[rom].absent)
            if covered != expected:
                raise NativeTableError(
                    f"{path} [target.{rom}]: roles differ; "
                    f"missing={sorted(expected - covered)}; "
                    f"unknown={sorted(covered - expected)}"
                )
    return result


def _model(table: NativeTable, note: str) -> dict[str, Any]:
    return {
        "addr": _address_key(table.address),
        "family": "direct-row-major" if table.height > 1 else "direct-indexed",
        "dims": 2 if table.height > 1 else 1,
        "width": table.width,
        "height": table.height if table.height > 1 else None,
        "storagetype": table.storagetype,
        "confidence": table.confidence,
        "role": "table",
        "semantics": table.semantics,
        **_editor_scale(table),
        "note": _editor_note(table, note),
        "wrappers": [],
        "kernels": [],
        "steps": [],
        "accessors": sorted({_address_key(pointer.accessor) for pointer in table.pointer_bindings}),
        "resolver_kinds": ["reviewed-target"],
        "axis_x": [_address_key(address) for address in table.axis_x],
        "axis_y": [_address_key(address) for address in table.axis_y],
        "diagnostic_bindings": [],
    }


def _axis_model(axis: NativeAxis, values: Iterable[int], note: str) -> dict[str, Any]:
    return {
        "addr": _address_key(axis.address),
        "kind": axis.kind,
        **_editor_scale(axis),
        "scale_evidence": "" if _stored_count(axis) else "registry:target-native",
        "storagetype": axis.storagetype,
        "len": axis.length,
        "confidence": axis.confidence,
        "note": _editor_note(axis, note),
        "values": list(values),
        "monotonic": True,
    }


def _presentation(table: NativeTable) -> dict[str, Any]:
    override: dict[str, Any] = {
        **_editor_presentation(table),
        "category": table.category,
        "order": table.order,
        "emit": True,
    }
    if table.static_axis:
        override["static_axis_name"] = table.static_axis_name
        override["static_axis"] = list(table.static_axis)
    if table.static_axis_x:
        override["static_axis_x_name"] = table.static_axis_x_name
        override["static_axis_x"] = list(table.static_axis_x)
        override["static_axis_y_name"] = table.static_axis_y_name
        override["static_axis_y"] = list(table.static_axis_y)
    if table.mask:
        override["mask"] = table.mask
    return override


def _axis_presentation(axis: NativeAxis) -> dict[str, Any]:
    return _editor_presentation(axis)


def _sorted_bindings(bindings: Sequence[PointerBinding]) -> list[PointerBinding]:
    return sorted(bindings, key=lambda pointer: (pointer.site, pointer.offset))


def _describe_bindings(
    rom: str,
    entity: str,
    address: int,
    bindings: Sequence[PointerBinding],
    note: str,
) -> str:
    return (
        f"Exact {rom} target-native {entity} at {address:#x} bound to "
        + ", ".join(
            f"accessor {pointer.accessor:#x} through literal {pointer.site:#x}"
            + (f" + {pointer.offset:#x}" if pointer.offset else "")
            for pointer in _sorted_bindings(bindings)
        )
        + f". {note}"
    )


def _verify_block(rom: str, image: romkit.Image, spec: BlockSpec) -> list[int]:
    """Return the stock values of an entity. An all-ones block is erased flash
    unless the entry states constant_content as a reviewed calibration value."""
    key = _address_key(spec.address)
    element = romkit.ELEM[spec.storagetype]
    end = spec.address + spec.length * element
    if end > len(image.data):
        raise NativeTableError(f"{rom}: native entity {key} is outside the stock image")
    block = image.data[spec.address : end]
    if hashlib.sha256(block).hexdigest() != spec.expected_sha256:
        raise NativeTableError(f"{rom}: native entity {key} values differ")
    values = image.values(key, spec.length, spec.storagetype)
    if romkit.erased(values, spec.storagetype) and not spec.constant_content:
        raise NativeTableError(f"{rom}: native entity {key} is erased")
    return list(values)


def _verify_bindings(
    rom: str,
    image: romkit.Image,
    address: int,
    bindings: Sequence[PointerBinding],
) -> None:
    for pointer in bindings:
        actual = int.from_bytes(image.data[pointer.site : pointer.site + 4], "big")
        if actual + pointer.offset != address:
            raise NativeTableError(
                f"{rom}: pointer at {pointer.site:#x} is {actual:#x}"
                + (f" + {pointer.offset:#x}" if pointer.offset else "")
                + f", expected {address:#x}"
            )
        # SH-2 PC-relative loads reach forward only, so a valid literal
        # pool site always follows its accessor entry point.
        if not pointer.accessor < pointer.site < len(image.data) - 4:
            raise NativeTableError(
                f"{rom}: pointer site {pointer.site:#x} does not follow "
                f"accessor {pointer.accessor:#x}"
            )


def table_axis_keys(rom: str, path: Path | str = DEFAULT_REGISTRY) -> frozenset[str]:
    """Return the address keys of every axis that a native table of the ROM indexes."""
    target = load_registry(path).get(rom)
    if target is None:
        return frozenset()
    return frozenset(
        _address_key(axis) for table in target.tables for axis in table.axis_x + table.axis_y
    )


@dataclass
class _ProjectedModel:
    maps: dict[str, dict[str, Any]]
    axes: dict[str, Any]
    tables: dict[str, Any]
    axis_overrides: dict[str, Any]


def _apply_native_axes(
    rom: str,
    target: Target,
    image: romkit.Image,
    projected: _ProjectedModel,
) -> None:
    for axis in target.axes:
        key = _address_key(axis.address)
        values = _verify_block(
            rom,
            image,
            BlockSpec(axis.address, axis.length, axis.storagetype, axis.values_sha256),
        )
        if not romkit.monotone(values):
            raise NativeTableError(f"{rom}: native axis {key} is not monotone")
        _verify_bindings(rom, image, axis.address, axis.pointer_bindings)
        if key in projected.axes or key in projected.axis_overrides:
            raise NativeTableError(f"{rom}: native axis {key} collides with the projection")
        projected.axes[key] = _axis_model(
            axis,
            values,
            _describe_bindings(rom, "axis", axis.address, axis.pointer_bindings, axis.note),
        )
        projected.axis_overrides[key] = _axis_presentation(axis)


def _apply_native_tables(
    rom: str,
    target: Target,
    image: romkit.Image,
    projected: _ProjectedModel,
) -> None:
    names = {
        override.get("name") for override in projected.tables.values() if isinstance(override, dict)
    }
    for table in target.tables:
        key = _address_key(table.address)
        presentation = _presentation(table)
        if presentation["name"] in names:
            raise NativeTableError(
                f"{rom}: native table {key} repeats the table name {table.name!r}"
            )
        names.add(presentation["name"])
        _verify_block(
            rom,
            image,
            BlockSpec(
                table.address,
                table.width * table.height,
                table.storagetype,
                table.values_sha256,
                constant_content=table.constant_content,
            ),
        )
        _verify_bindings(rom, image, table.address, table.pointer_bindings)
        for axis in table.axis_x + table.axis_y:
            axis_key = _address_key(axis)
            if axis_key not in projected.axes:
                raise NativeTableError(
                    f"{rom}: native table {key} uses unprojected axis {axis_key}"
                )
        if key in projected.maps or key in projected.tables:
            raise NativeTableError(f"{rom}: native table {key} collides with the projection")
        projected.maps[key] = _model(
            table,
            _describe_bindings(rom, "table", table.address, table.pointer_bindings, table.note),
        )
        projected.tables[key] = presentation


def apply_target(  # noqa: PLR0913
    rom: str,
    maps: dict[str, dict[str, Any]],
    axes: dict[str, Any],
    overrides: dict[str, Any],
    image: romkit.Image,
    *,
    path: Path | str = DEFAULT_REGISTRY,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Append exact target-native tables and axes to a projected editor model."""
    target = load_registry(path).get(rom)
    if target is None:
        return maps, axes, overrides
    if image.rom != rom:
        raise NativeTableError(f"native table target is {rom}, image is {image.rom}")
    actual_sha256 = hashlib.sha256(image.data).hexdigest()
    if actual_sha256 != target.stock_sha256:
        raise NativeTableError(
            f"{rom}: stock SHA-256 is {actual_sha256}, expected {target.stock_sha256}"
        )

    result_maps = copy.deepcopy(maps)
    result_axes = copy.deepcopy(axes)
    result_overrides = copy.deepcopy(overrides)
    tables = result_overrides.setdefault("table", {})
    if not isinstance(tables, dict):
        raise NativeTableError("definition table overrides must be a table")
    axis_overrides = result_overrides.setdefault("axis", {})
    if not isinstance(axis_overrides, dict):
        raise NativeTableError("definition axis overrides must be a table")

    projected = _ProjectedModel(result_maps, result_axes, tables, axis_overrides)
    _apply_native_axes(rom, target, image, projected)
    _apply_native_tables(rom, target, image, projected)
    if not axis_overrides:
        result_overrides.pop("axis")
    return result_maps, result_axes, result_overrides
