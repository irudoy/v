"""Format-agnostic target definition model builder for VQ HR ROMs.

Compiles calibration-layer graph facts (Memgraph), projected DTC registries
(``defs/registries/<rom>.dtc.csv``), and presentation overrides
(``defs/<rom>.overrides.toml``) into a validated ``TargetDefinitionModel``
consumed by ``tools/mapkit/build_rom_defs.py`` to generate
``defs/rom-defs/``.
"""

from __future__ import annotations

import copy
import sys
import tomllib
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from kb import reader
from tools import diagnostic_context, rom_sources
from tools.mapkit import definition_model_rules as _rules
from tools.mapkit import (
    definition_projections,
    definition_targets,
    editor_ranges,
    launch_control,
    map_switching,
    rotational_idle,
)
from tools.memgraph import provenance

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from patches.launch_control import launch_control_layout
    from patches.map_switching import map_switching_layout
    from patches.rotational_idle import rotational_idle_layout
    from tools.mapkit import rom as romkit
    from tools.mapkit.launch_control import DefinitionProjection as LaunchControlProjection
    from tools.mapkit.map_switching import DefinitionProjection as MapSwitchingProjection
    from tools.mapkit.rotational_idle import DefinitionProjection as RotationalIdleProjection


class _GraphSession(Protocol):
    def run(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        **kwargs: object,
    ) -> Iterable[Mapping[str, Any]]: ...


__all__ = [
    "AXIS_NAMES",
    "BITWISE_SWITCH_FIELDS",
    "BITWISE_SWITCH_REQUIRED_FIELDS",
    "BITWISE_SWITCH_STORAGE_BITS",
    "CHANNEL_FIELDS",
    "CHANNEL_KEY_RE",
    "CHANNEL_OPERAND_RE",
    "DEFS",
    "DTC_ATTRIBUTE_SIZE",
    "DTC_CATEGORY",
    "DTC_FIELDS",
    "DTC_RECORD_SIZE",
    "ESTABLISHED_SCALE",
    "HERE",
    "LEVELS",
    "MAP_SWITCHING_FIELDS",
    "MASKED_VIEW_FIELDS",
    "PRESENTATION_FIELDS",
    "ROLLING_LAUNCH_FIELDS",
    "ROMID_FIELDS",
    "ROOT",
    "ROTATIONAL_IDLE_FIELDS",
    "SWITCH_FIELDS",
    "SWITCH_REQUIRED_FIELDS",
    "SWITCH_STORAGE_BYTES",
    "AppliedDefinitionProjections",
    "ChannelBinding",
    "TargetDefinitionModel",
    "apply_definition_projections",
    "axis_channel",
    "bitwise_switches",
    "build_target_model",
    "channel_bindings",
    "definition_failure",
    "dtc_records",
    "editor_axes",
    "emittable",
    "fetch",
    "hex_bytes",
    "hexa",
    "is_scalar_1d",
    "load_exact_code_families",
    "map_lookup_operands",
    "map_switching_enabled",
    "masked_views",
    "presentation_default_emit",
    "provenance",
    "rolling_launch_enabled",
    "rotational_idle_enabled",
    "static_axis_channel",
    "stock_state_first",
    "table_emit_enabled",
    "validate_switch",
]

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DEFS = ROOT / "defs"

AXIS_NAMES = _rules.AXIS_NAMES
BITWISE_SWITCH_FIELDS = _rules.BITWISE_SWITCH_FIELDS
BITWISE_SWITCH_REQUIRED_FIELDS = _rules.BITWISE_SWITCH_REQUIRED_FIELDS
BITWISE_SWITCH_STORAGE_BITS = _rules.BITWISE_SWITCH_STORAGE_BITS
CHANNEL_FIELDS = _rules.CHANNEL_FIELDS
CHANNEL_KEY_RE = _rules.CHANNEL_KEY_RE
CHANNEL_OPERAND_RE = _rules.CHANNEL_OPERAND_RE
DTC_ATTRIBUTE_SIZE = _rules.DTC_ATTRIBUTE_SIZE
DTC_CATEGORY = _rules.DTC_CATEGORY
DTC_FIELDS = _rules.DTC_FIELDS
DTC_RECORD_SIZE = _rules.DTC_RECORD_SIZE
ESTABLISHED_SCALE = _rules.ESTABLISHED_SCALE
LEVELS = _rules.LEVELS
MAP_SWITCHING_FIELDS = _rules.MAP_SWITCHING_FIELDS
MASKED_VIEW_FIELDS = _rules.MASKED_VIEW_FIELDS
PRESENTATION_FIELDS = _rules.PRESENTATION_FIELDS
ROLLING_LAUNCH_FIELDS = _rules.ROLLING_LAUNCH_FIELDS
ROMID_FIELDS = _rules.ROMID_FIELDS
ROTATIONAL_IDLE_FIELDS = _rules.ROTATIONAL_IDLE_FIELDS
SWITCH_FIELDS = _rules.SWITCH_FIELDS
SWITCH_REQUIRED_FIELDS = _rules.SWITCH_REQUIRED_FIELDS
SWITCH_STORAGE_BYTES = _rules.SWITCH_STORAGE_BYTES
ChannelBinding = _rules.ChannelBinding
_table_description = _rules.table_description
axis_channel = _rules.axis_channel
bitwise_switches = _rules.bitwise_switches
channel_bindings = _rules.channel_bindings
definition_failure = _rules.definition_failure
dtc_records = _rules.dtc_records
emittable = _rules.emittable
hex_bytes = _rules.hex_bytes
hexa = _rules.hexa
is_scalar_1d = _rules.is_scalar_1d
map_lookup_operands = _rules.map_lookup_operands
map_switching_enabled = _rules.map_switching_enabled
masked_views = _rules.masked_views
presentation_default_emit = _rules.presentation_default_emit
rolling_launch_enabled = _rules.rolling_launch_enabled
rotational_idle_enabled = _rules.rotational_idle_enabled
static_axis_channel = _rules.static_axis_channel
stock_state_first = _rules.stock_state_first
table_emit_enabled = _rules.table_emit_enabled
validate_switch = _rules.validate_switch


def fetch(
    rom: str,
    *,
    graph: _GraphSession | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fetch calibration-layer facts: candidate maps, their axes, and context."""
    with reader.session() if graph is None else nullcontext(graph) as s:
        maps: dict[str, dict[str, Any]] = {
            r["a"]: dict(r["m"])
            for r in s.run("MATCH (m:Map {rom:$rom}) RETURN m.addr AS a, m AS m", rom=rom)
        }
        for r in s.run(
            """
                MATCH (m:Map {rom:$rom})-[:VIA]->(w:Interp {rom:$rom})
                OPTIONAL MATCH (w)-[:KERNEL]->(k:Interp {rom:$rom})
                RETURN m.addr AS a, collect(DISTINCT w.addr) AS wrappers,
                       collect(DISTINCT w.step) AS steps,
                       collect(DISTINCT k.addr) AS kernels
                """,
            rom=rom,
        ):
            maps[r["a"]].update(
                wrappers=r["wrappers"], steps=[x for x in r["steps"] if x], kernels=r["kernels"]
            )
        for r in s.run(
            """
                MATCH (f:Func)-[e:ACCESSES]->(m:Map {rom:$rom})
                RETURN m.addr AS a, collect(DISTINCT f.addr) AS accessors
                """,
            rom=rom,
        ):
            maps[r["a"]]["accessors"] = r["accessors"]
        for address, bindings in diagnostic_context.map_bindings(s, rom).items():
            maps[address]["diagnostic_bindings"] = bindings
        axes: dict[str, dict[str, Any]] = {
            r["a"]: dict(r["x"])
            for r in s.run("MATCH (x:Axis {rom:$rom}) RETURN x.addr AS a, x AS x", rom=rom)
        }
        # An edge may have more than one axis when branching selects the axis and the resolver
        # sees a different one at each site. This is geometry ambiguity rather than a loader
        # error. Stage 6 resolves it; here it simply prevents map emission.
        for edge in ("AXIS_X", "AXIS_Y"):
            for r in s.run(
                f"""
                    MATCH (m:Map {{rom:$rom}})-[:{edge}]->(x:Axis {{rom:$rom}})
                    RETURN m.addr AS a, collect(DISTINCT x.addr) AS ax
                    """,
                rom=rom,
            ):
                maps[r["a"]][edge.lower()] = r["ax"]
    for m in maps.values():
        for k in (
            "wrappers",
            "kernels",
            "steps",
            "accessors",
            "axis_x",
            "axis_y",
            "diagnostic_bindings",
        ):
            m.setdefault(k, [])
        _, m["diagnostic_context"] = diagnostic_context.summarize(m["diagnostic_bindings"])
    return maps, axes


def _fetch_target_calibrations(
    graph: _GraphSession,
    layout: str,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Read the local scale and static column labels of relocated calibrations."""
    entity = {"axis": "Axis", "tbl": "Map"}
    return {
        (entity[row["kind"]], f"{row['address']:08x}"): {
            key: row[key]
            for key in (
                "units",
                "scale_expr",
                "to_byte",
                "scale_conf",
                "static_axis_x",
                "note",
            )
        }
        for row in graph.run(
            "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout: $layout}) "
            "WHERE s.kind IN ['axis', 'tbl'] "
            "AND (s.scale_level IN ['code', 'silicon', 'unknown', 'pattern'] "
            "OR s.editor.static_axis_x IS NOT NULL) "
            "RETURN s.kind AS kind, s.address AS address, s.scale_level AS scale_conf, "
            "coalesce(s.unit, m.unit) AS units, coalesce(s.scale, m.scale) AS scale_expr, "
            "coalesce(s.to_raw, m.to_raw) AS to_byte, s.editor.static_axis_x AS static_axis_x, "
            "s.note AS note",
            layout=layout,
        )
    }


@dataclass(frozen=True)
class AppliedDefinitionProjections:
    maps: dict[str, Any]
    overrides: dict[str, Any]
    map_switching: MapSwitchingProjection | None
    rolling_launch: LaunchControlProjection | None
    rotational_idle: RotationalIdleProjection | None = None

    @property
    def slot_table_count(self) -> int:
        return self.map_switching.slot_table_count if self.map_switching is not None else 0

    @property
    def slot_masked_view_count(self) -> int:
        return self.map_switching.slot_masked_view_count if self.map_switching is not None else 0

    @property
    def slot_editor_view_count(self) -> int:
        return (
            int(self.map_switching.slot_editor_view_count) if self.map_switching is not None else 0
        )


def apply_definition_projections(  # noqa: PLR0913
    rom: str,
    maps: dict[str, Any],
    overrides: dict[str, Any],
    *,
    layout_rom: str | None = None,
    map_layout: map_switching_layout.Layout | None = None,
    launch_layout: launch_control_layout.Layout | None = None,
    ri_layout: rotational_idle_layout.Layout | None = None,
) -> tuple[dict[str, Any], dict[str, Any], AppliedDefinitionProjections | None]:
    """Apply optional derived layouts inside the common ROM definition."""
    resolved_layout_rom = layout_rom or rom
    switching_enabled = map_switching_enabled(overrides)
    launch_enabled = rolling_launch_enabled(overrides)
    ri_enabled = rotational_idle_enabled(overrides, resolved_layout_rom)
    if not switching_enabled and not launch_enabled and not ri_enabled:
        return maps, overrides, None

    launch_projection: launch_control.DefinitionProjection | None = None
    if launch_enabled:
        resolved_launch_layout = launch_layout or launch_control.load_layout()
        if resolved_launch_layout.rom != resolved_layout_rom:
            sys.exit(
                f"Launch Control layout targets {resolved_launch_layout.rom}, "
                f"not canonical source {resolved_layout_rom}"
            )
        launch_projection = launch_control.project_definition_model(
            maps, overrides, resolved_launch_layout, target_rom=rom
        )
        maps, overrides = launch_projection.maps, launch_projection.overrides

    ri_projection: rotational_idle.DefinitionProjection | None = None
    if ri_enabled:
        resolved_ri_layout = ri_layout or rotational_idle.load_layout()
        if resolved_ri_layout.rom != resolved_layout_rom:
            sys.exit(
                f"Rotational Idle layout targets {resolved_ri_layout.rom}, "
                f"not canonical source {resolved_layout_rom}"
            )
        ri_projection = rotational_idle.project_definition_model(
            maps, overrides, resolved_ri_layout, target_rom=rom
        )
        maps, overrides = ri_projection.maps, ri_projection.overrides

    switching_projection: map_switching.DefinitionProjection | None = None
    if switching_enabled:
        switching_layout = map_layout or map_switching.load_layout()
        if switching_layout.rom != resolved_layout_rom:
            sys.exit(
                f"map-switching layout targets {switching_layout.rom}, "
                f"not canonical source {resolved_layout_rom}"
            )
        switching_projection = map_switching.project_definition_model(
            maps, overrides, switching_layout
        )
        maps, overrides = (
            switching_projection.maps,
            switching_projection.overrides,
        )

    projection = AppliedDefinitionProjections(
        maps=maps,
        overrides=overrides,
        map_switching=switching_projection,
        rolling_launch=launch_projection,
        rotational_idle=ri_projection,
    )
    return maps, overrides, projection


def editor_axes(
    rom: str,
    image: romkit.Image,
    emit: Sequence[Mapping[str, Any]],
    axes: Mapping[str, dict[str, Any]],
    ovr: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Bind the axes of emitted maps and axis views to the builder ranges."""
    used_axes = {
        address
        for calibration in emit
        for key in ("axis_x", "axis_y")
        for address in calibration[key]
    }
    used_axes.update(ovr.get("axisview", {}))
    bound_axes = editor_ranges.bind_axes(rom, image, axes, used_axes)
    for address in ovr.get("axisview", {}):
        if "read_only_values" in bound_axes[address]:
            sys.exit(f"{rom}: axis view {address} is outside builder writable ranges")
    return bound_axes


@dataclass(frozen=True)
class TargetDefinitionModel:
    """In-memory definition model consumed by ``tools/mapkit/build_rom_defs.py``."""

    rom: str
    target: definition_targets.DefinitionTarget
    source_rom: str
    dtc_rom: str
    ovr_path: str
    ovr: dict[str, Any]
    maps: dict[str, Any]
    emit: list[dict[str, Any]]
    hidden: list[dict[str, Any]]
    skipped: list[tuple[str, str, str]]
    axes: dict[str, dict[str, Any]]
    view_entries: list[dict[str, Any]]
    views_by_source: dict[str, list[dict[str, Any]]]
    native_switches: list[dict[str, Any]]
    native_bitwise_switches: list[dict[str, Any]]
    records: list[dict[str, Any]]
    switches: list[dict[str, Any]]
    address_projection: definition_projections.AppliedAddressProjection | None
    definition_projection: AppliedDefinitionProjections | None
    catalog_map_count: int
    source_catalog_map_count: int


def _load_source_facts(
    target: definition_targets.DefinitionTarget,
    facts_cache: dict[str, tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]] | None,
    graph: _GraphSession | None,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[tuple[str, str], dict[str, Any]] | None,
]:
    source_rom = target.source
    target_calibrations: dict[tuple[str, str], dict[str, Any]] | None = None
    with reader.session() if graph is None else nullcontext(graph) as session:
        if facts_cache is None:
            maps, axes = fetch(source_rom, graph=session)
        else:
            if source_rom not in facts_cache:
                facts_cache[source_rom] = fetch(source_rom, graph=session)
            maps, axes = copy.deepcopy(facts_cache[source_rom])
        if target.definition_projection is not None:
            target_calibrations = _fetch_target_calibrations(
                session, str(rom_sources.layout_of(target.rom))
            )
    return maps, axes, target_calibrations


def _apply_relocated_projection(
    target: definition_targets.DefinitionTarget,
    maps: dict[str, dict[str, Any]],
    axes: dict[str, dict[str, Any]],
    ovr: dict[str, Any],
    target_calibrations: Mapping[tuple[str, str], Mapping[str, Any]] | None,
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    definition_projections.AppliedAddressProjection,
    map_switching_layout.Layout | None,
    launch_control_layout.Layout | None,
]:
    projection = target.definition_projection
    if projection is None:
        sys.exit(f"{target.rom}: missing relocated definition projection")
    ovr_name = f"{target.source}.overrides.toml"
    source_table_overrides = ovr.get("table", {})
    if not isinstance(source_table_overrides, dict):
        sys.exit(f"{ovr_name}: table must be a TOML table")
    source_default_emit = presentation_default_emit(ovr)
    required_maps = {
        address
        for address, calibration in maps.items()
        if table_emit_enabled(
            source_table_overrides.get(address, {}),
            source_default_emit,
            address,
        )
        and definition_failure(
            calibration,
            axes,
            source_table_overrides.get(address, {}),
        )
        is None
    }
    try:
        address_projection = definition_projections.apply_projection(
            projection,
            maps,
            axes,
            ovr,
            target.image,
            required_maps=required_maps,
            target_calibrations=target_calibrations,
        )
        map_layout = (
            definition_projections.map_switching_definition_layout(projection)
            if projection.map_switching
            else None
        )
        launch_layout = (
            definition_projections.rolling_launch_definition_layout(projection)
            if projection.rolling_launch
            else None
        )
    except definition_projections.DefinitionProjectionError as error:
        sys.exit(str(error))
    return (
        address_projection.maps,
        address_projection.axes,
        address_projection.overrides,
        address_projection,
        map_layout,
        launch_layout,
    )


def _partition_maps(
    maps: Mapping[str, dict[str, Any]],
    axes: Mapping[str, dict[str, Any]],
    ovr: Mapping[str, Any],
    ovr_name: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[str, str, str]]]:
    table_overrides = ovr.get("table", {})
    if not isinstance(table_overrides, dict):
        sys.exit(f"{ovr_name}: table must be a TOML table")
    unknown = sorted(set(table_overrides) - set(maps))
    if unknown:
        sys.exit(
            "override exists for a map absent from the graph: "
            + ", ".join(f"[table.{a}]" for a in unknown)
        )
    default_emit = presentation_default_emit(ovr)
    emit: list[dict[str, Any]] = []
    hidden: list[dict[str, Any]] = []
    skipped: list[tuple[str, str, str]] = []
    for a, m in sorted(maps.items()):
        o = table_overrides.get(a, {})
        if not table_emit_enabled(o, default_emit, a):
            hidden.append(m)
            continue
        why = definition_failure(m, axes, o)
        if why is not None:
            skipped.append((a, m["semantics"] or "unidentified map", why))
            if o.get("emit") is True:
                sys.exit(f"[table.{a}]: visible override does not pass the definition gate: {why}")
            continue
        emit.append(m)
    return emit, hidden, skipped


def _validate_axis_views(
    axes: Mapping[str, dict[str, Any]],
    ovr: Mapping[str, Any],
    source_rom: str,
) -> None:
    for a in sorted(ovr.get("axisview", {})):
        if a not in axes:
            sys.exit(f"[axisview.{a}] overrides an axis absent from the graph")
        if not axes[a]["kind"]:
            sys.exit(
                f"[axisview.{a}]: the axis is not annotated in "
                f"{source_rom}.axes.csv "
                f"and cannot be emitted"
            )


def _load_switches_and_dtcs(
    target: definition_targets.DefinitionTarget,
    ovr: Mapping[str, Any],
    ovr_name: str,
) -> tuple[
    str,
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    raw_switches = ovr.get("switch", [])
    if isinstance(raw_switches, dict):
        raw_switches = [raw_switches]
    if not isinstance(raw_switches, list):
        sys.exit(f"{ovr_name}: switch must be a table or an array of tables")
    native_switches = stock_state_first(raw_switches, target.image)
    native_bitwise_switches = bitwise_switches(ovr)
    dtc_rom = target.rom if target.definition_projection is not None else target.source
    dtc_manifest = DEFS / "registries" / f"{dtc_rom}.dtc.csv"
    records = dtc_records(target.rom, image=target.image, manifest_path=dtc_manifest)
    switches = list(native_switches)
    for index, entry in enumerate(switches, 1):
        validate_switch(entry, index)
    return dtc_rom, native_switches, native_bitwise_switches, records, switches


def build_target_model(
    rom: str,
    *,
    facts_cache: dict[str, tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]]
    | None = None,
    graph: _GraphSession | None = None,
) -> TargetDefinitionModel:
    """Build and validate the definition model for one registered ROM."""
    try:
        target = definition_targets.load_target(rom)
    except definition_targets.DefinitionTargetError as error:
        sys.exit(str(error))
    source_rom = target.source
    ovr_path = DEFS / f"{source_rom}.overrides.toml"
    if not ovr_path.exists():
        sys.exit(f"presentation layer not found: {ovr_path}")
    with ovr_path.open("rb") as f:
        ovr = definition_targets.materialize_overrides(target, tomllib.load(f))
    channel_bindings(ovr)

    maps, axes, target_calibrations = _load_source_facts(target, facts_cache, graph)
    source_catalog_map_count = len(maps)
    if target.source_model.inherited:
        map_rows = rom_sources.materialize_rows(target.source_model, "Map", list(maps.values()))
        axis_rows = rom_sources.materialize_rows(target.source_model, "Axis", list(axes.values()))
        maps = dict(zip(maps, map_rows, strict=True))
        axes = dict(zip(axes, axis_rows, strict=True))

    address_projection: definition_projections.AppliedAddressProjection | None = None
    map_layout: map_switching_layout.Layout | None = None
    launch_layout: launch_control_layout.Layout | None = None
    layout_rom = source_rom
    if target.definition_projection is not None:
        (
            maps,
            axes,
            ovr,
            address_projection,
            map_layout,
            launch_layout,
        ) = _apply_relocated_projection(target, maps, axes, ovr, target_calibrations)
        layout_rom = rom

    catalog_map_count = len(maps)
    maps, ovr, definition_projection = apply_definition_projections(
        rom,
        maps,
        ovr,
        layout_rom=layout_rom,
        map_layout=map_layout,
        launch_layout=launch_layout,
    )
    emit, hidden, skipped = _partition_maps(maps, axes, ovr, ovr_path.name)
    _validate_axis_views(axes, ovr, source_rom)
    axes = editor_axes(rom, target.image, emit, axes, ovr)

    view_entries, views_by_source = masked_views(ovr, {m["addr"]: m for m in emit})
    dtc_rom, native_switches, native_bitwise_switches, records, switches = _load_switches_and_dtcs(
        target, ovr, ovr_path.name
    )

    romid = ovr["rom"]
    missing = [f for f in ROMID_FIELDS if f not in romid]
    if missing:
        sys.exit(f"{ovr_path.name}: [rom] is missing fields {', '.join(missing)}")

    return TargetDefinitionModel(
        rom=rom,
        target=target,
        source_rom=source_rom,
        dtc_rom=dtc_rom,
        ovr_path=str(ovr_path),
        ovr=ovr,
        maps=maps,
        emit=emit,
        hidden=hidden,
        skipped=skipped,
        axes=axes,
        view_entries=view_entries,
        views_by_source=views_by_source,
        native_switches=native_switches,
        native_bitwise_switches=native_bitwise_switches,
        records=records,
        switches=switches,
        address_projection=address_projection,
        definition_projection=definition_projection,
        catalog_map_count=catalog_map_count,
        source_catalog_map_count=source_catalog_map_count,
    )


def load_exact_code_families(
    homology_path: Path | str | None = None,
) -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """Return ``{rom: (family_name, canonical, ordered_members)}`` for exact-code families."""
    path = (
        Path(homology_path) if homology_path is not None else ROOT / "rom-images" / "homology.toml"
    )
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    by_rom: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for family_name, family in (doc.get("family") or {}).items():
        if family.get("kind") != "exact-code" or not family.get("same_address_inheritance"):
            continue
        canonical = str(family["canonical"])
        members = tuple(str(m) for m in family.get("members") or ())
        ordered = (canonical, *(m for m in members if m != canonical))
        for member in ordered:
            by_rom[member] = (str(family_name), canonical, ordered)
    return by_rom
