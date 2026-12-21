"""Schema constants, dataclasses, and TOML entry parsers for target-native tables."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, TypedDict

from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from pathlib import Path

SCHEMA_VERSION = 4
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
TARGET_FIELDS = frozenset({"stock_sha256", "table"})
OPTIONAL_TARGET_FIELDS = frozenset({"axis", "absent"})
INHERITED_TARGET_FIELDS = frozenset({"inherits", "stock_sha256"})
INHERITED_OPTIONAL_FIELDS = frozenset({"values_sha256"})
AXIS_KINDS = frozenset({"rpm", "load", "temp", "raw"})
SCALE_FIELDS = frozenset({"units", "scale_conf", "scale_expr", "to_byte"})
REQUIRED_TABLE_FIELDS = frozenset(
    {
        "id",
        "address",
        "width",
        "height",
        "storagetype",
        "values_sha256",
        "pointer_bindings",
        "name",
        "category",
        "order",
        "format",
        "fine",
        "coarse",
        "confidence",
        "semantics",
        "note",
    }
)
OPTIONAL_TABLE_FIELDS = SCALE_FIELDS | frozenset(
    {
        "axis_x",
        "axis_y",
        "mask",
        "constant_content",
        "static_axis_name",
        "static_axis",
        "static_axis_x_name",
        "static_axis_x",
        "static_axis_y_name",
        "static_axis_y",
    }
)
REQUIRED_AXIS_FIELDS = frozenset(
    {
        "id",
        "address",
        "length",
        "storagetype",
        "values_sha256",
        "pointer_bindings",
        "name",
        "kind",
        "format",
        "fine",
        "coarse",
        "confidence",
        "note",
    }
)
POINTER_FIELDS = frozenset({"site", "accessor"})
OPTIONAL_POINTER_FIELDS = frozenset({"offset"})

EVIDENCE_LEVELS = frozenset({"code", "candidate"})
STORED_COUNT_SCALE = {
    "units": "Stored count",
    "scale_expr": "x",
    "to_byte": "x",
    "scale_conf": None,
    "stored_count": True,
}
STORED_COUNT_PRESENTATION = {"format": "0", "fine": 1, "coarse": 10}


class NativeTableError(ValueError):
    """Raised when target-native VQ37 table evidence is incomplete or stale."""


@dataclass(frozen=True)
class PointerBinding:
    site: int
    accessor: int
    offset: int = 0


@dataclass(frozen=True)
class NativeTable:
    identifier: str
    address: int
    width: int
    height: int
    storagetype: str
    values_sha256: str
    pointer_bindings: tuple[PointerBinding, ...]
    axis_x: tuple[int, ...]
    axis_y: tuple[int, ...]
    name: str
    category: str
    order: int
    format: str
    fine: float
    coarse: float
    units: str | None
    confidence: str
    scale_conf: str | None
    scale_expr: str | None
    to_byte: str | None
    static_axis_name: str
    static_axis: tuple[int | str, ...]
    static_axis_x_name: str
    static_axis_x: tuple[int | str, ...]
    static_axis_y_name: str
    static_axis_y: tuple[int | str, ...]
    mask: str
    constant_content: bool
    semantics: str
    note: str


@dataclass(frozen=True)
class NativeAxis:
    identifier: str
    address: int
    length: int
    storagetype: str
    values_sha256: str
    pointer_bindings: tuple[PointerBinding, ...]
    name: str
    kind: str
    format: str
    fine: float
    coarse: float
    units: str | None
    confidence: str
    scale_conf: str | None
    scale_expr: str | None
    to_byte: str | None
    note: str


@dataclass(frozen=True)
class Target:
    rom: str
    stock_sha256: str
    tables: tuple[NativeTable, ...]
    axes: tuple[NativeAxis, ...]
    absent: dict[str, str]


class _ScaleFields(TypedDict):
    units: str | None
    scale_expr: str | None
    to_byte: str | None
    scale_conf: str | None


@dataclass(frozen=True)
class _TableAxes:
    axis_x: tuple[int, ...]
    axis_y: tuple[int, ...]
    static_axis_name: str
    static_axis: tuple[int | str, ...]
    static_axis_x_name: str
    static_axis_x: tuple[int | str, ...]
    static_axis_y_name: str
    static_axis_y: tuple[int | str, ...]


def _address(value: object, context: str) -> int:
    if type(value) is not int or not 0 <= value < 0x180000:
        raise NativeTableError(f"{context}: invalid address")
    return value


def _text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise NativeTableError(f"{context} is empty")
    return value.strip()


def _evidence(value: object, context: str) -> str:
    if not isinstance(value, str) or value not in EVIDENCE_LEVELS:
        raise NativeTableError(f"{context} must be one of {sorted(EVIDENCE_LEVELS)}")
    return value


def _scale(row: dict[str, Any], context: str) -> _ScaleFields:
    """Keep an absent conversion distinct from a complete scale claim."""
    present = SCALE_FIELDS & row.keys()
    if not present:
        return {
            "units": None,
            "scale_expr": None,
            "to_byte": None,
            "scale_conf": None,
        }
    if present != SCALE_FIELDS:
        raise NativeTableError(f"{context}: engineering conversion is incomplete")
    level = row["scale_conf"]
    if not isinstance(level, str) or level not in EVIDENCE_LEVELS | {"unknown", "pattern"}:
        raise NativeTableError(f"{context}.scale_conf is unsupported")
    return {
        "units": _text(row["units"], f"{context}.units"),
        "scale_expr": _text(row["scale_expr"], f"{context}.scale_expr"),
        "to_byte": _text(row["to_byte"], f"{context}.to_byte"),
        "scale_conf": level,
    }


def _stored_count(entity: NativeTable | NativeAxis) -> bool:
    return entity.scale_conf not in EVIDENCE_LEVELS


def _editor_scale(entity: NativeTable | NativeAxis) -> dict[str, Any]:
    """Render storage without asserting an engineering unit or evidence level."""
    if _stored_count(entity):
        return dict(STORED_COUNT_SCALE)
    return {key: getattr(entity, key) for key in SCALE_FIELDS}


def _editor_presentation(entity: NativeTable | NativeAxis) -> dict[str, Any]:
    if _stored_count(entity):
        name = re.sub(r"\s*\[[^\]]*\]", "", entity.name)
        return {"name": f"{name} [stored count]", **STORED_COUNT_PRESENTATION}
    return {key: getattr(entity, key) for key in ("name", "format", "fine", "coarse")}


def _editor_note(entity: NativeTable | NativeAxis, note: str) -> str:
    if _stored_count(entity):
        return note + " Editor values are stored counts; no engineering conversion is established."
    return note


def _number(value: object, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NativeTableError(f"{context} is not a number")
    if value <= 0:
        raise NativeTableError(f"{context} is not positive")
    return value


def _address_key(address: int) -> str:
    return f"{address:08x}"


def _identifier(row: dict[str, Any], context: str) -> str:
    identifier = _text(row["id"], f"{context}.id")
    if not IDENTIFIER_RE.fullmatch(identifier):
        raise NativeTableError(f"{context}.id is not a lowercase identifier")
    return identifier


def _fields(
    row: object,
    context: str,
    required: frozenset[str],
    optional: frozenset[str],
) -> None:
    if not isinstance(row, dict):
        raise NativeTableError(f"{context}: entry is not a mapping")
    actual = set(row)
    missing = required - actual
    extra = actual - required - optional
    if missing or extra:
        raise NativeTableError(
            f"{context}: fields differ; missing={sorted(missing)}; extra={sorted(extra)}"
        )


def _sha256(value: object, context: str) -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise NativeTableError(f"{context}: invalid SHA-256")
    return value


def _storagetype(value: object, context: str) -> str:
    storagetype = _text(value, context)
    if storagetype not in romkit.ELEM:
        raise NativeTableError(f"{context} is unsupported")
    return storagetype


def _pointers(raw_pointers: object, context: str) -> tuple[PointerBinding, ...]:
    if not isinstance(raw_pointers, list) or not raw_pointers:
        raise NativeTableError(f"{context}.pointer_bindings is empty")
    pointers: list[PointerBinding] = []
    for index, pointer in enumerate(raw_pointers):
        pointer_context = f"{context}.pointer_bindings[{index}]"
        if not isinstance(pointer, dict):
            raise NativeTableError(f"{pointer_context}: fields differ")
        actual = set(pointer)
        if POINTER_FIELDS - actual or actual - POINTER_FIELDS - OPTIONAL_POINTER_FIELDS:
            raise NativeTableError(f"{pointer_context}: fields differ")
        offset = pointer.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise NativeTableError(f"{pointer_context}.offset is invalid")
        pointers.append(
            PointerBinding(
                site=_address(pointer["site"], f"{pointer_context}.site"),
                accessor=_address(pointer["accessor"], f"{pointer_context}.accessor"),
                offset=offset,
            )
        )
    # One literal pool word may reach several entities by displacement, so a
    # binding is unique by site and offset rather than by site alone.
    if len({(pointer.site, pointer.offset) for pointer in pointers}) != len(pointers):
        raise NativeTableError(f"{context}.pointer_bindings repeat a site")
    return tuple(pointers)


def _mask(value: object, storagetype: str, context: str) -> str:
    """Return the uppercase contiguous bit-field mask of a table, or ""."""
    if value is None:
        return ""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9A-Fa-f]+", value):
        raise NativeTableError(f"{context} is not a hexadecimal string")
    bits = 8 * romkit.ELEM[storagetype]
    field = int(value, 16)
    low = field & -field
    if not 0 < field < (1 << bits) - 1 or (field // low) & (field // low + 1):
        raise NativeTableError(f"{context} is not a contiguous partial bit field of uint{bits}")
    return value.upper()


def _static_axis(
    row: dict[str, Any],
    key: str,
    length: int,
    context: str,
) -> tuple[tuple[int | str, ...], str]:
    """The labels and the name of the static axis `key` of `length` cells, or
    ((), "") when the row declares none. The labels are increasing integers or
    non-empty texts."""
    labels = row.get(key)
    name = row.get(f"{key}_name")
    if (labels is None) != (name is None):
        raise NativeTableError(f"{context}: {key} declaration is incomplete")
    if labels is None:
        return (), ""
    resolved_name = _text(name, f"{context}.{key}_name")
    if not isinstance(labels, list) or len(labels) != length:
        raise NativeTableError(f"{context}.{key}: expected {length} integers or {length} labels")
    if all(type(item) is int for item in labels):
        int_labels = tuple(int(item) for item in labels)
        if not romkit.monotone(int_labels):
            raise NativeTableError(f"{context}.{key} is not monotone")
        return int_labels, resolved_name
    if all(isinstance(item, str) and item.strip() for item in labels):
        return tuple(str(item) for item in labels), resolved_name
    raise NativeTableError(f"{context}.{key}: expected {length} integers or {length} labels")


def _parse_table_axes(
    row: dict[str, Any],
    width: int,
    height: int,
    context: str,
) -> _TableAxes:
    axes: dict[str, tuple[int, ...]] = {}
    for key in ("axis_x", "axis_y"):
        value = row.get(key)
        axes[key] = () if value is None else (_address(value, f"{context}.{key}"),)
    if height > 1 and bool(axes["axis_x"]) != bool(axes["axis_y"]):
        raise NativeTableError(f"{context}: axis pair is incomplete")
    if height == 1 and axes["axis_y"]:
        raise NativeTableError(f"{context}: one-dimensional table declares axis_y")
    static_axis, static_axis_name = _static_axis(row, "static_axis", width, context)
    static_x, static_x_name = _static_axis(row, "static_axis_x", width, context)
    static_y, static_y_name = _static_axis(row, "static_axis_y", height, context)
    # A one-dimensional table labels its cells with static_axis; a
    # two-dimensional table without graph axes labels its columns with
    # static_axis_x and its rows with static_axis_y.
    if height == 1 and (static_x or static_y):
        raise NativeTableError(
            f"{context}: one-dimensional table declares static_axis_x or static_axis_y"
        )
    if height > 1 and static_axis:
        raise NativeTableError(f"{context}: two-dimensional table declares static_axis")
    if bool(static_x) != bool(static_y):
        raise NativeTableError(f"{context}: static axis pair is incomplete")
    static = static_axis or static_x
    if axes["axis_x"] and static:
        raise NativeTableError(f"{context}: static axis overlaps a graph axis")
    if not axes["axis_x"] and not static:
        raise NativeTableError(f"{context}: no axis is declared")
    return _TableAxes(
        axis_x=axes["axis_x"],
        axis_y=axes["axis_y"],
        static_axis_name=static_axis_name,
        static_axis=static_axis,
        static_axis_x_name=static_x_name,
        static_axis_x=static_x,
        static_axis_y_name=static_y_name,
        static_axis_y=static_y,
    )


def _parse_table(row: dict[str, Any], context: str) -> NativeTable:
    _fields(row, context, REQUIRED_TABLE_FIELDS, OPTIONAL_TABLE_FIELDS)
    identifier = _identifier(row, context)
    context = f"{context} {identifier}"
    width = row["width"]
    height = row["height"]
    if type(width) is not int or width <= 0:
        raise NativeTableError(f"{context}.width is invalid")
    if type(height) is not int or height <= 0:
        raise NativeTableError(f"{context}.height is invalid")
    order = row["order"]
    if type(order) is not int or order < 0:
        raise NativeTableError(f"{context}.order is invalid")
    table_axes = _parse_table_axes(row, width, height, context)
    storagetype = _storagetype(row["storagetype"], f"{context}.storagetype")
    mask = _mask(row.get("mask"), storagetype, f"{context}.mask")
    constant_content = row.get("constant_content", False)
    if constant_content is not True and "constant_content" in row:
        raise NativeTableError(f"{context}.constant_content must be true when present")
    return NativeTable(
        identifier=identifier,
        address=_address(row["address"], f"{context}.address"),
        width=width,
        height=height,
        storagetype=storagetype,
        values_sha256=_sha256(row["values_sha256"], f"{context}.values_sha256"),
        pointer_bindings=_pointers(row["pointer_bindings"], context),
        axis_x=table_axes.axis_x,
        axis_y=table_axes.axis_y,
        name=_text(row["name"], f"{context}.name"),
        category=_text(row["category"], f"{context}.category"),
        order=order,
        format=_text(row["format"], f"{context}.format"),
        fine=_number(row["fine"], f"{context}.fine"),
        coarse=_number(row["coarse"], f"{context}.coarse"),
        confidence=_evidence(row["confidence"], f"{context}.confidence"),
        **_scale(row, context),
        static_axis_name=table_axes.static_axis_name,
        static_axis=table_axes.static_axis,
        static_axis_x_name=table_axes.static_axis_x_name,
        static_axis_x=table_axes.static_axis_x,
        static_axis_y_name=table_axes.static_axis_y_name,
        static_axis_y=table_axes.static_axis_y,
        mask=mask,
        constant_content=constant_content,
        semantics=_text(row["semantics"], f"{context}.semantics"),
        note=_text(row["note"], f"{context}.note"),
    )


def _parse_axis(row: dict[str, Any], context: str) -> NativeAxis:
    _fields(row, context, REQUIRED_AXIS_FIELDS, SCALE_FIELDS)
    identifier = _identifier(row, context)
    context = f"{context} {identifier}"
    length = row["length"]
    if type(length) is not int or length <= 1:
        raise NativeTableError(f"{context}.length is invalid")
    kind = _text(row["kind"], f"{context}.kind")
    if kind not in AXIS_KINDS:
        raise NativeTableError(f"{context}.kind must be one of {sorted(AXIS_KINDS)}")
    return NativeAxis(
        identifier=identifier,
        address=_address(row["address"], f"{context}.address"),
        length=length,
        storagetype=_storagetype(row["storagetype"], f"{context}.storagetype"),
        values_sha256=_sha256(row["values_sha256"], f"{context}.values_sha256"),
        pointer_bindings=_pointers(row["pointer_bindings"], context),
        name=_text(row["name"], f"{context}.name"),
        kind=kind,
        format=_text(row["format"], f"{context}.format"),
        fine=_number(row["fine"], f"{context}.fine"),
        coarse=_number(row["coarse"], f"{context}.coarse"),
        confidence=_evidence(row["confidence"], f"{context}.confidence"),
        **_scale(row, context),
        note=_text(row["note"], f"{context}.note"),
    )


def _parse_absent(raw: object, context: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not raw:
        raise NativeTableError(f"{context}.absent is not a mapping of roles")
    absent: dict[str, str] = {}
    for identifier, reason in raw.items():
        if not IDENTIFIER_RE.fullmatch(str(identifier)):
            raise NativeTableError(f"{context}.absent.{identifier} is not a lowercase identifier")
        absent[identifier] = _text(reason, f"{context}.absent.{identifier}")
    return absent


def _parse_target(rom: str, row: object, context: str) -> Target:
    if not isinstance(row, dict):
        raise NativeTableError(f"{context}: target is not a mapping")
    actual = set(row)
    missing = TARGET_FIELDS - actual
    extra = actual - TARGET_FIELDS - OPTIONAL_TARGET_FIELDS
    if missing or extra:
        raise NativeTableError(
            f"{context}: fields differ; missing={sorted(missing)}; extra={sorted(extra)}"
        )
    raw_tables = row["table"]
    if not isinstance(raw_tables, list) or not raw_tables:
        raise NativeTableError(f"{context}: no tables")
    tables = tuple(
        _parse_table(entry, f"{context}.table[{index}]") for index, entry in enumerate(raw_tables)
    )
    raw_axes = row.get("axis", [])
    if not isinstance(raw_axes, list):
        raise NativeTableError(f"{context}: axis is not a list")
    axes = tuple(
        _parse_axis(entry, f"{context}.axis[{index}]") for index, entry in enumerate(raw_axes)
    )
    entities = (*tables, *axes)
    identifiers = [entity.identifier for entity in entities]
    if len(set(identifiers)) != len(identifiers):
        raise NativeTableError(f"{context}: identifiers repeat")
    if len({table.address for table in tables}) != len(tables):
        raise NativeTableError(f"{context}: table addresses repeat")
    if len({axis.address for axis in axes}) != len(axes):
        raise NativeTableError(f"{context}: axis addresses repeat")
    absent = _parse_absent(row.get("absent"), context)
    overlap = set(absent) & set(identifiers)
    if overlap:
        raise NativeTableError(f"{context}: absent roles are present: {sorted(overlap)}")
    return Target(
        rom=rom,
        stock_sha256=_sha256(row["stock_sha256"], f"{context}.stock_sha256"),
        tables=tables,
        axes=axes,
        absent=absent,
    )


def _parse_inherited_target(
    rom: str,
    row: dict[str, Any],
    base: Target,
    context: str,
) -> Target:
    _fields(row, context, INHERITED_TARGET_FIELDS, INHERITED_OPTIONAL_FIELDS)
    stock_sha256 = _sha256(row["stock_sha256"], f"{context}.stock_sha256")
    raw_overrides = row.get("values_sha256")
    overrides: dict[str, str] = {}
    if raw_overrides is not None:
        if not isinstance(raw_overrides, dict) or not raw_overrides:
            raise NativeTableError(f"{context}.values_sha256 must be a non-empty mapping")
        base_hashes = {
            entity.identifier: entity.values_sha256 for entity in (*base.tables, *base.axes)
        }
        for identifier, digest in raw_overrides.items():
            if not IDENTIFIER_RE.fullmatch(str(identifier)):
                raise NativeTableError(
                    f"{context}.values_sha256.{identifier} is not a lowercase identifier"
                )
            if identifier not in base_hashes:
                raise NativeTableError(
                    f"{context}.values_sha256.{identifier}: unknown entity in base {base.rom}"
                )
            checked = _sha256(digest, f"{context}.values_sha256.{identifier}")
            if checked == base_hashes[identifier]:
                raise NativeTableError(
                    f"{context}.values_sha256.{identifier}: redundant digest equals base {base.rom}"
                )
            overrides[identifier] = checked
    tables = tuple(
        replace(table, values_sha256=overrides[table.identifier])
        if table.identifier in overrides
        else table
        for table in base.tables
    )
    axes = tuple(
        replace(axis, values_sha256=overrides[axis.identifier])
        if axis.identifier in overrides
        else axis
        for axis in base.axes
    )
    return Target(
        rom=rom,
        stock_sha256=stock_sha256,
        tables=tables,
        axes=axes,
        absent=dict(base.absent),
    )


def _resolve_targets(rows: dict[str, Any], path: Path) -> dict[str, Target]:
    bases: dict[str, Target] = {}
    inherited: list[tuple[str, dict[str, Any], str]] = []
    for rom, row in rows.items():
        context = f"{path} [target.{rom}]"
        if not isinstance(row, dict):
            raise NativeTableError(f"{context}: target is not a mapping")
        if "inherits" in row:
            inherited.append((rom, row, context))
        else:
            bases[rom] = _parse_target(rom, row, context)
    result = dict(bases)
    for rom, row, context in inherited:
        base_rom = _text(row["inherits"], f"{context}.inherits")
        if base_rom == rom:
            raise NativeTableError(f"{context}: cannot inherit from itself")
        if base_rom not in rows:
            raise NativeTableError(f"{context}: unknown base target {base_rom!r}")
        if base_rom not in bases:
            raise NativeTableError(
                f"{context}: multi-hop inheritance through {base_rom!r} is forbidden"
            )
        result[rom] = _parse_inherited_target(rom, row, bases[base_rom], context)
    return {rom: result[rom] for rom in rows}
