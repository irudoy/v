"""Function, map, axis, and KB calibration object builders for romviz models."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from tools import rom_sources
from tools.romviz import graph_atlas
from tools.romviz.model_manifests import (
    GENERIC_FUNCTION_RE,
    ModelError,
    _address_list,
    _dimension,
    _display_path,
    _first_sentence,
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

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class _FunctionContext:
    review_path: Path | None
    graph_path: Path | None
    names: Mapping[str, str]
    layout: str


@dataclass(frozen=True, slots=True)
class _KbCalibrationContext:
    knowledge: graph_atlas.Knowledge
    image: str
    layout: str
    rom_size: int
    published: Mapping[tuple[str, int], list[dict[str, Any]]]
    names: Mapping[tuple[str, int], str]


def _reviewed_functions(path: str | Path) -> dict[int, dict[str, Any]]:
    return {_parse_address(row["addr"], f"{path}:{row['_line']}"): row for row in _read_csv(path)}


def _kb_text(annotation: Mapping[str, Any], field: str, layout: str) -> tuple[str, str]:
    """Return one KB text field and the layout it describes when it is not this one."""
    value = graph_atlas.text(annotation["props"].get(field))
    described = str(annotation[f"{field}Layout"] or "")
    return value, described if value and described != layout else ""


def _kb_meta(annotation: Mapping[str, Any], layout: str) -> list[dict[str, str]]:
    props = annotation["props"]
    return _meta(
        meaning=annotation["meaning"],
        symbol=annotation["reference"],
        block=props.get("block", ""),
        summary_layout=_kb_text(annotation, "summary", layout)[1],
        note_layout=_kb_text(annotation, "note", layout)[1],
    )


def _load_reviewed_functions(
    manifest: Mapping[str, Any],
    warnings: list[str],
    annotations: Sequence[dict[str, Any]] | None,
    cache: dict[str, Any] | None,
) -> tuple[Path | None, dict[int, dict[str, Any]]]:
    if "reviewed_functions" in manifest:
        review_path = _repo_path(manifest["reviewed_functions"])
        if cache is not None:
            reviewed_cache = cache.setdefault("_reviewed_functions", {})
            if review_path not in reviewed_cache:
                reviewed_cache[review_path] = _reviewed_functions(review_path)
            return review_path, reviewed_cache[review_path]
        return review_path, _reviewed_functions(review_path)
    if annotations is not None:
        return None, {item["address"]: item for item in annotations if item["kind"] == "fn"}
    warnings.append("Reviewed function annotations are not declared for this ROM.")
    return None, {}


def _parse_l0_funcs(graph_path: Path, rom_size: int) -> dict[int, dict[str, Any]]:
    parsed: dict[int, dict[str, Any]] = {}
    for row in _read_csv(graph_path):
        start = _parse_address(row["addr"], f"{graph_path}:{row['_line']}")
        if start >= rom_size or row.get("is_external") == "true":
            continue
        size = int(row["size"])
        if size <= 0:
            continue
        parsed[start] = row
    return parsed


def _load_structural_functions(
    manifest: Mapping[str, Any],
    rom_size: int,
    warnings: list[str],
    cache: dict[str, Any] | None,
) -> tuple[Path | None, dict[int, dict[str, Any]], dict[str, str]]:
    if not rom_sources.has_l0(manifest["rom"]):
        warnings.append("Lightweight non-L0 layout: disassembled function structure is omitted.")
        return None, {}, {}
    try:
        graph_path = rom_sources.l0_dir(manifest["rom"]) / "funcs.csv"
        l0_key = graph_path.parent
        if cache is not None:
            names_cache = cache.setdefault("_function_names", {})
            if l0_key not in names_cache:
                names_cache[l0_key] = rom_sources.function_names(manifest["rom"])
            names = names_cache[l0_key]
        else:
            names = rom_sources.function_names(manifest["rom"])
    except ValueError as error:
        raise ModelError(str(error)) from error
    if cache is not None:
        funcs_key = (graph_path, rom_size)
        funcs_cache = cache.setdefault("_l0_funcs", {})
        if funcs_key not in funcs_cache:
            funcs_cache[funcs_key] = _parse_l0_funcs(graph_path, rom_size)
        return graph_path, funcs_cache[funcs_key], names
    return graph_path, _parse_l0_funcs(graph_path, rom_size), names


def _build_function_object(
    start: int,
    rom_size: int,
    ctx: _FunctionContext,
    review: Mapping[str, Any] | None,
    graph: Mapping[str, Any] | None,
) -> dict[str, Any]:
    body_size = int(graph["size"]) if graph is not None else 2
    end = min(rom_size, start + max(1, body_size))
    function_name = rom_sources.function_name(ctx.names, f"{start:08x}")
    has_review = review is not None
    extra_meta: list[dict[str, str]] = []
    graph_source = (
        f"{_display_path(ctx.graph_path)}:{graph['_line']}"
        if graph is not None and ctx.graph_path is not None
        else ""
    )
    if review is not None and ctx.review_path is None:
        props = review["props"]
        label = review["name"]
        description = _kb_text(review, "summary", ctx.layout)[0]
        note = _kb_text(review, "note", ctx.layout)[0]
        confidence = props.get("level", "")
        role = props.get("role", "")
        sources: tuple[str, ...] = (*(str(item) for item in props.get("src", [])), graph_source)
        extra_meta = _kb_meta(review, ctx.layout)
    elif review is not None and ctx.review_path is not None:
        fallback = (
            function_name
            if not GENERIC_FUNCTION_RE.fullmatch(function_name)
            else f"Function {_hex(start)}"
        )
        label = _first_sentence(review["semantics"], fallback)
        description = review["semantics"]
        note = review["note"]
        confidence = review["confidence"]
        role = review["role"]
        review_source = f"{_display_path(ctx.review_path)}:{review['_line']}"
        sources = (review_source, graph_source)
    else:
        label = function_name
        description = "L0 function structure without a reviewed semantic annotation."
        note = ""
        confidence = "structural"
        role = ""
        sources = (graph_source,)
    return _object(
        _ObjectSpec(
            object_id=f"function:{start:08x}",
            layer="structure",
            kind="reviewed-function" if has_review else "function-structure",
            start=start,
            end=end,
            label=label,
            source="; ".join(item for item in sources if item),
            description=description,
            note=note,
            confidence=confidence,
            role=role,
            reviewed=has_review,
            exact_extent=graph is not None,
            tags=(
                "function",
                role,
                confidence,
                "reviewed" if has_review else "structure-only",
                "kb" if extra_meta else "",
            ),
            meta=_meta(
                function_name=function_name,
                body_bytes=body_size if graph is not None else "unknown",
                thunk=graph.get("is_thunk") if graph is not None else "",
            )
            + extra_meta,
        )
    )


def _cached_function_objects(
    manifest: Mapping[str, Any],
    rom_size: int,
    warnings: list[str],
    kb_context: tuple[Sequence[dict[str, Any]] | None, str] = (None, ""),
    cache: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    annotations, layout = kb_context
    review_path, reviewed = _load_reviewed_functions(manifest, warnings, annotations, cache)
    graph_path, structural, names = _load_structural_functions(manifest, rom_size, warnings, cache)
    ctx = _FunctionContext(
        review_path=review_path,
        graph_path=graph_path,
        names=names,
        layout=layout,
    )
    return [
        _build_function_object(start, rom_size, ctx, reviewed.get(start), structural.get(start))
        for start in sorted(set(structural) | set(reviewed))
        if start < rom_size
    ]


def _function_objects(
    manifest: Mapping[str, Any],
    rom_size: int,
    warnings: list[str],
    annotations: Sequence[dict[str, Any]] | None = None,
    layout: str = "",
) -> list[dict[str, Any]]:
    return _cached_function_objects(manifest, rom_size, warnings, (annotations, layout))


def _interp_index(path: str | Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in _read_csv(path):
        key = (row["family"], row["kernel"].lower(), row["wrapper"].lower())
        result[key] = row
    return result


def _map_objects(
    manifest: Mapping[str, Any],
    presentation: Mapping[int, Mapping[str, Any]],
    rom_size: int,
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    path = _repo_path(manifest["map_ledger"])
    interp = _interp_index(_repo_path(manifest["interpolation"]))
    objects: list[dict[str, Any]] = []
    axis_uses: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in _read_csv(path):
        start = _parse_address(row["table"], f"{path}:{row['_line']}")
        width, height = _dimension(row["dim"])
        element_bytes = _storage_width(row["storagetype"])
        if element_bytes is None:
            raise ModelError(f"{path}:{row['_line']}: unsupported storage {row['storagetype']!r}")
        size = width * height * element_bytes
        if start + size > rom_size:
            raise ModelError(f"{path}:{row['_line']}: map exceeds ROM")
        override = presentation.get(start, {})
        label = override.get("name") or _first_sentence(row["semantics"], f"Map {_hex(start)}")
        category = override.get("category", "")
        objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"map:{start:08x}",
                    layer="maps",
                    kind="map",
                    start=start,
                    end=start + size,
                    label=label,
                    source=f"{_display_path(path)}:{row['_line']}",
                    description=row["semantics"],
                    note=row["note"],
                    confidence=row["confidence"],
                    role=row["role"],
                    tags=("map", row["family"], row["role"], row["confidence"], category),
                    meta=_meta(
                        dimension=row["dim"],
                        storage=row["storagetype"],
                        scaling=row["scaling"],
                        family=row["family"],
                        kernel=_hex(_parse_address(row["kernel"])) if row["kernel"] else "",
                        wrapper=_hex(_parse_address(row["via"])) if row["via"] else "",
                        category=category,
                        emitted=override.get("emit", "default"),
                    ),
                    related=[
                        {
                            "label": f"{axis_name.upper()} axis"
                            + (f" {index + 1}" if len(_address_list(row[axis_name])) > 1 else ""),
                            "address": address,
                        }
                        for axis_name in ("axis_x", "axis_y")
                        for index, address in enumerate(_address_list(row[axis_name]))
                    ],
                )
            )
        )
        interp_row = interp.get((row["family"], row["kernel"].lower(), row["via"].lower()))
        for axis_name, count in (("axis_x", width), ("axis_y", height)):
            type_key = "axistype_x" if axis_name == "axis_x" else "axistype_y"
            storage = interp_row.get(type_key, "") if interp_row is not None else ""
            byte_width = _storage_width(storage)
            for address in _address_list(row[axis_name]):
                axis_uses[address].append(
                    {
                        "map": start,
                        "count": count,
                        "storage": storage,
                        "bytes": count * byte_width if byte_width is not None else None,
                        "axis": axis_name[-1],
                    }
                )
    return objects, axis_uses


def _axis_objects(
    manifest: Mapping[str, Any],
    axis_uses: Mapping[int, list[dict[str, Any]]],
    rom_size: int,
) -> list[dict[str, Any]]:
    path = _repo_path(manifest["axes"])
    objects: list[dict[str, Any]] = []
    for row in _read_csv(path):
        start = _parse_address(row["addr"], f"{path}:{row['_line']}")
        uses = axis_uses.get(start, [])
        known_sizes = {item["bytes"] for item in uses if item["bytes"]}
        size = max(known_sizes, default=1)
        exact = bool(known_sizes)
        if start + size > rom_size:
            raise ModelError(f"{path}:{row['_line']}: axis exceeds ROM")
        label = (
            row["units"]
            if row["units"] and row["units"] != "raw"
            else f"{_humanize(row['kind'])} axis {_hex(start)}"
        )
        related = [
            {"label": f"Map {_hex(item['map'])}", "address": item["map"]} for item in uses[:16]
        ]
        objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"axis:{start:08x}",
                    layer="axes",
                    kind="axis",
                    start=start,
                    end=start + size,
                    label=label,
                    source=f"{_display_path(path)}:{row['_line']}",
                    description=row["note"],
                    confidence=row["scale_conf"],
                    role=row["kind"],
                    exact_extent=exact,
                    tags=("axis", row["kind"], row["scale_conf"]),
                    meta=_meta(
                        scale=row["scale_expr"],
                        inverse=row["to_byte"],
                        inferred_bytes=size if exact else "unknown",
                        map_uses=len(uses),
                    ),
                    related=related,
                )
            )
        )
    return objects


def _geometry(values: Mapping[str, Any], kind: str, origin: str) -> dict[str, Any] | None:
    """Element count and width of a KB or census table or axis, if both are known."""
    element_bytes = _storage_width(values.get("storage"))
    if element_bytes is None:
        return None
    if kind == "axis":
        if not values.get("points"):
            return None
        dimension = f"1D-{values['points']}"
        cols, rows = values["points"], 1
    else:
        # A table without columns is one scalar element.
        cols, rows = values.get("cols") or 1, values.get("rows") or 1
        dimension = f"{cols}x{rows}"
    count = cols * rows
    return {
        "count": count,
        "bytes": element_bytes,
        "size": count * element_bytes,
        "cols": cols,
        "rows": rows,
        "dimension": dimension,
        "storage": values["storage"],
        "origin": origin,
    }


def _kb_geometry(annotation: Mapping[str, Any], kind: str) -> dict[str, Any] | None:
    fields = ("storage", "points") if kind == "axis" else ("storage", "cols", "rows")
    origin = "kb symbol" if annotation["own"] & set(fields) else "kb meaning"
    return _geometry(annotation["props"], kind, origin)


def _census_confirms(
    knowledge: graph_atlas.Knowledge,
    image: str,
    kind: str,
    start: int,
    geometry: Mapping[str, Any],
) -> bool:
    """Whether the census entries at a KB start have the KB shape.

    One census entry matches the KB dimension and element width exactly. A KB
    table of R > 1 rows can group R adjacent census curves of its columns that
    share one census axis set, because the census records each lookup of the
    grouped table separately.
    """

    def entry(address: int) -> dict[str, Any] | None:
        values = knowledge.census_entry(image, kind, address)
        return _geometry(values, kind, "census") if values is not None else None

    first = entry(start)
    if first is not None and (first["dimension"], first["bytes"]) == (
        geometry["dimension"],
        geometry["bytes"],
    ):
        return True
    if kind != "tbl" or geometry["rows"] < 2:
        return False
    row_bytes = geometry["cols"] * geometry["bytes"]
    shared: frozenset[int] | None = None
    for row in range(geometry["rows"]):
        address = start + row * row_bytes
        part = entry(address)
        axes = knowledge.census_related(image, kind, address)
        if (
            part is None
            or (part["cols"], part["rows"], part["bytes"])
            != (geometry["cols"], 1, geometry["bytes"])
            or not axes
            or (shared is not None and axes != shared)
        ):
            return False
        shared = axes
    return True


def _editor_status(props: Mapping[str, Any], image: str) -> str:
    editor = props.get("editor") or {}
    if editor.get("emit") is False:
        return "emit = false"
    if not editor:
        return "no editor declaration"
    return f"declared, not published for {image}"


def _build_kb_calibration_object(
    annotation: Mapping[str, Any],
    geometry: Mapping[str, Any] | None,
    ctx: _KbCalibrationContext,
) -> dict[str, Any]:
    kind, start = annotation["kind"], annotation["address"]
    reference = annotation["reference"]
    size = geometry["size"] if geometry is not None else 1
    if start + size > ctx.rom_size:
        raise ModelError(f"{reference}: extent exceeds ROM")
    props = annotation["props"]
    if annotation["related"]:
        related_addresses = annotation["related"]
    else:
        related_addresses = sorted(ctx.knowledge.census_related(ctx.image, kind, start))
    related_label = "Map" if kind == "axis" else "Axis"
    other = "axis" if kind == "tbl" else "tbl"
    dual = ctx.published.get((other, start), [])
    if dual:
        editor = (
            f"published as {dual[0]['id']} through "
            f"{ctx.names.get((other, start)) or dual[0]['label']}"
        )
    else:
        editor = _editor_status(props, ctx.image)
    return _object(
        _ObjectSpec(
            object_id=f"kb-{'map' if kind == 'tbl' else 'axis'}:{start:08x}",
            layer="maps" if kind == "tbl" else "axes",
            kind="kb-map" if kind == "tbl" else "kb-axis",
            start=start,
            end=start + size,
            label=annotation["name"],
            source="; ".join(props.get("src", [])),
            description=_kb_text(annotation, "summary", ctx.layout)[0],
            note=_kb_text(annotation, "note", ctx.layout)[0],
            confidence=props.get("level", ""),
            role=props.get("role", ""),
            exact_extent=geometry is not None,
            tags=(
                "map" if kind == "tbl" else "axis",
                "kb",
                "" if dual else "hidden",
                props.get("role", ""),
                props.get("level", ""),
            ),
            meta=_meta(
                editor=editor,
                dimension=geometry["dimension"] if geometry is not None else "",
                storage=geometry["storage"] if geometry is not None else "",
                geometry=geometry["origin"] if geometry is not None else "unknown",
            )
            + _kb_meta(annotation, ctx.layout),
            related=[
                {"label": f"{related_label} {_hex(address)}", "address": address}
                for address in related_addresses[:16]
            ],
        )
    )


def _kb_calibration_objects(  # noqa: PLR0913, PLR0917
    annotations: Sequence[dict[str, Any]],
    objects: Sequence[dict[str, Any]],
    knowledge: graph_atlas.Knowledge,
    image: str,
    layout: str,
    rom_size: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Add the KB tables and axes that no definition object publishes at their start.

    A definition object of the other kind at the same start publishes the
    range in its other role, so the KB object of that dual role is not hidden.
    Return the objects and the geometry conflicts between KB, census and the
    published definition extents.
    """
    published: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for item in objects:
        if item["kind"] in {"definition-map", "definition-axis"}:
            kind = "tbl" if item["kind"] == "definition-map" else "axis"
            published[(kind, item["start"])].append(item)
    names = {
        (annotation["kind"], annotation["address"]): annotation["name"]
        for annotation in annotations
    }
    ctx = _KbCalibrationContext(
        knowledge=knowledge,
        image=image,
        layout=layout,
        rom_size=rom_size,
        published=published,
        names=names,
    )
    found: list[dict[str, Any]] = []
    conflicts: list[str] = []
    for annotation in annotations:
        kind, start = annotation["kind"], annotation["address"]
        if kind not in {"tbl", "axis"}:
            continue
        reference = annotation["reference"]
        kb = _kb_geometry(annotation, kind)
        census_values = knowledge.census_entry(image, kind, start)
        census = _geometry(census_values, kind, "census") if census_values is not None else None
        if (
            kb is not None
            and census is not None
            and not _census_confirms(knowledge, image, kind, start, kb)
        ):
            conflicts.append(
                f"{reference}: kb {kb['dimension']} {kb['storage']}, "
                f"census {census['dimension']} {census['storage']}"
            )
        published_here = published.get((kind, start), [])
        if published_here:
            if kb is not None:
                conflicts.extend(
                    f"{reference}: kb {kb['size']} bytes, "
                    f"{item['id']} {item['end'] - item['start']} bytes"
                    for item in published_here
                    if item["end"] - item["start"] != kb["size"]
                )
            continue
        found.append(_build_kb_calibration_object(annotation, kb or census, ctx))
    return found, conflicts
