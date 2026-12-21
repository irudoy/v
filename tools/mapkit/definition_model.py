"""Format-agnostic target definition model builder for VQ HR ROMs.

Compiles calibration-layer graph facts (Memgraph), projected DTC registries
(``defs/registries/<rom>.dtc.csv``), and presentation overrides
(``defs/<rom>.overrides.toml``) into a validated ``TargetDefinitionModel``
consumed by ``tools/mapkit/build_rom_defs.py`` to generate
``defs/rom-defs/``.
"""

import copy
import os
import sys
import tomllib
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from kb import reader

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DEFS = os.path.join(ROOT, "defs")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if __package__:
    from tools import diagnostic_context

    from . import (
        calibrator_descriptions,
        definition_projections,
        definition_targets,
        editor_ranges,
        launch_control,
        map_switching,
        presentation,
        rotational_idle,
    )
    from . import definition_model_rules as _rules
    from . import rom as romkit
else:
    sys.path.insert(0, os.path.dirname(HERE))
    import diagnostic_context

    from mapkit import (
        calibrator_descriptions,
        definition_projections,
        definition_targets,
        editor_ranges,
        launch_control,
        map_switching,
        presentation,
        rotational_idle,
    )
    from mapkit import definition_model_rules as _rules
    from mapkit import rom as romkit
from tools import rom_sources
from tools.memgraph import provenance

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
_table_description = _rules._table_description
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


def fetch(rom, *, graph=None):
    """Fetch calibration-layer facts: candidate maps, their axes, and context."""
    with reader.session() if graph is None else nullcontext(graph) as s:
        maps = {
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
        axes = {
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


def _fetch_target_calibrations(graph, layout):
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
    maps: dict
    overrides: dict
    map_switching: object | None
    rolling_launch: object | None
    rotational_idle: object | None = None

    @property
    def slot_table_count(self):
        return self.map_switching.slot_table_count if self.map_switching else 0

    @property
    def slot_masked_view_count(self):
        return self.map_switching.slot_masked_view_count if self.map_switching else 0

    @property
    def slot_editor_view_count(self):
        return self.map_switching.slot_editor_view_count if self.map_switching else 0


def apply_definition_projections(
    rom,
    maps,
    overrides,
    layout_rom=None,
    map_layout=None,
    launch_layout=None,
    ri_layout=None,
):
    """Apply optional derived layouts inside the common ROM definition."""
    layout_rom = layout_rom or rom
    switching_enabled = map_switching_enabled(overrides)
    launch_enabled = rolling_launch_enabled(overrides)
    ri_enabled = rotational_idle_enabled(overrides, layout_rom)
    if not switching_enabled and not launch_enabled and not ri_enabled:
        return maps, overrides, None

    launch_projection = None
    if launch_enabled:
        launch_layout = launch_layout or launch_control.load_layout()
        if launch_layout.rom != layout_rom:
            sys.exit(
                f"Launch Control layout targets {launch_layout.rom}, "
                f"not canonical source {layout_rom}"
            )
        launch_projection = launch_control.project_definition_model(
            maps, overrides, launch_layout, target_rom=rom
        )
        maps, overrides = launch_projection.maps, launch_projection.overrides

    ri_projection = None
    if ri_enabled:
        ri_layout = ri_layout or rotational_idle.load_layout()
        if ri_layout.rom != layout_rom:
            sys.exit(
                f"Rotational Idle layout targets {ri_layout.rom}, not canonical source {layout_rom}"
            )
        ri_projection = rotational_idle.project_definition_model(
            maps, overrides, ri_layout, target_rom=rom
        )
        maps, overrides = ri_projection.maps, ri_projection.overrides

    switching_projection = None
    if switching_enabled:
        switching_layout = map_layout or map_switching.load_layout()
        if switching_layout.rom != layout_rom:
            sys.exit(
                f"map-switching layout targets {switching_layout.rom}, "
                f"not canonical source {layout_rom}"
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


def editor_axes(rom, image, emit, axes, ovr):
    """Bind the axes of emitted maps and axis views to the builder ranges."""
    used_axes = {
        address
        for calibration in emit
        for key in ("axis_x", "axis_y")
        for address in calibration[key]
    }
    used_axes.update(ovr.get("axisview", {}))
    axes = editor_ranges.bind_axes(rom, image, axes, used_axes)
    for address in ovr.get("axisview", {}):
        if "read_only_values" in axes[address]:
            sys.exit(f"{rom}: axis view {address} is outside builder writable ranges")
    return axes


@dataclass(frozen=True)
class TargetDefinitionModel:
    """In-memory definition model consumed by ``tools/mapkit/build_rom_defs.py``."""

    rom: str
    target: definition_targets.DefinitionTarget
    source_rom: str
    dtc_rom: str
    ovr_path: str
    ovr: dict
    maps: dict
    emit: list
    hidden: list
    skipped: list
    axes: dict
    view_entries: list
    views_by_source: dict
    native_switches: list
    native_bitwise_switches: list
    records: list
    switches: list
    address_projection: object | None
    definition_projection: AppliedDefinitionProjections | None
    catalog_map_count: int
    source_catalog_map_count: int


def build_target_model(rom, *, facts_cache=None, graph=None):
    """Build and validate the definition model for one registered ROM."""
    try:
        target = definition_targets.load_target(rom)
    except definition_targets.DefinitionTargetError as error:
        sys.exit(str(error))
    source_rom = target.source
    ovr_path = os.path.join(DEFS, f"{source_rom}.overrides.toml")
    if not os.path.exists(ovr_path):
        sys.exit(f"presentation layer not found: {ovr_path}")
    with open(ovr_path, "rb") as f:
        ovr = definition_targets.materialize_overrides(target, tomllib.load(f))
    channel_bindings(ovr)

    target_calibrations = None
    with reader.session() if graph is None else nullcontext(graph) as session:
        if facts_cache is None:
            maps, axes = fetch(source_rom, graph=session)
        else:
            if source_rom not in facts_cache:
                facts_cache[source_rom] = fetch(source_rom, graph=session)
            maps, axes = copy.deepcopy(facts_cache[source_rom])
        if target.definition_projection is not None:
            target_calibrations = _fetch_target_calibrations(session, rom_sources.layout_of(rom))
    source_catalog_map_count = len(maps)
    if target.source_model.inherited:
        map_rows = rom_sources.materialize_rows(target.source_model, "Map", list(maps.values()))
        axis_rows = rom_sources.materialize_rows(target.source_model, "Axis", list(axes.values()))
        maps = dict(zip(maps, map_rows))
        axes = dict(zip(axes, axis_rows))

    address_projection = None
    map_layout = None
    launch_layout = None
    layout_rom = source_rom
    if target.definition_projection is not None:
        source_table_overrides = ovr.get("table", {})
        if not isinstance(source_table_overrides, dict):
            sys.exit(f"{os.path.basename(ovr_path)}: table must be a TOML table")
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
                target.definition_projection,
                maps,
                axes,
                ovr,
                target.image,
                required_maps=required_maps,
                target_calibrations=target_calibrations,
            )
            maps, axes, ovr = (
                address_projection.maps,
                address_projection.axes,
                address_projection.overrides,
            )
            if target.definition_projection.map_switching:
                map_layout = definition_projections.map_switching_definition_layout(
                    target.definition_projection
                )
            if target.definition_projection.rolling_launch:
                launch_layout = definition_projections.rolling_launch_definition_layout(
                    target.definition_projection
                )
            layout_rom = rom
        except definition_projections.DefinitionProjectionError as error:
            sys.exit(str(error))

    catalog_map_count = len(maps)
    maps, ovr, definition_projection = apply_definition_projections(
        rom,
        maps,
        ovr,
        layout_rom=layout_rom,
        map_layout=map_layout,
        launch_layout=launch_layout,
    )
    table_overrides = ovr.get("table", {})
    if not isinstance(table_overrides, dict):
        sys.exit(f"{os.path.basename(ovr_path)}: table must be a TOML table")
    unknown = sorted(set(table_overrides) - set(maps))
    if unknown:
        sys.exit(
            "override exists for a map absent from the graph: "
            + ", ".join(f"[table.{a}]" for a in unknown)
        )
    default_emit = presentation_default_emit(ovr)
    emit, hidden, skipped = [], [], []
    for a, m in sorted(maps.items()):
        o = table_overrides.get(a, {})
        if not table_emit_enabled(o, default_emit, a):
            hidden.append(m)
            continue
        why = definition_failure(m, axes, o)
        if why:
            skipped.append((a, m["semantics"] or "unidentified map", why))
            if o.get("emit") is True:
                sys.exit(f"[table.{a}]: visible override does not pass the definition gate: {why}")
            continue
        emit.append(m)
    for a in sorted(ovr.get("axisview", {})):
        if a not in axes:
            sys.exit(f"[axisview.{a}] overrides an axis absent from the graph")
        if not axes[a]["kind"]:
            sys.exit(
                f"[axisview.{a}]: the axis is not annotated in "
                f"{source_rom}.axes.csv "
                f"and cannot be emitted"
            )

    axes = editor_axes(rom, target.image, emit, axes, ovr)

    view_entries, views_by_source = masked_views(ovr, {m["addr"]: m for m in emit})
    native_switches = ovr.get("switch", [])
    if isinstance(native_switches, dict):
        native_switches = [native_switches]
    if not isinstance(native_switches, list):
        sys.exit(f"{os.path.basename(ovr_path)}: switch must be a table or an array of tables")
    image = target.image
    native_switches = stock_state_first(native_switches, image)
    native_bitwise_switches = bitwise_switches(ovr)
    dtc_rom = rom if target.definition_projection is not None else source_rom
    dtc_manifest = os.path.join(DEFS, "registries", f"{dtc_rom}.dtc.csv")
    records = dtc_records(rom, image=image, manifest_path=dtc_manifest)
    switches = list(native_switches)
    for index, entry in enumerate(switches, 1):
        validate_switch(entry, index)

    romid = ovr["rom"]
    missing = [f for f in ROMID_FIELDS if f not in romid]
    if missing:
        sys.exit(f"{os.path.basename(ovr_path)}: [rom] is missing fields {', '.join(missing)}")

    return TargetDefinitionModel(
        rom=rom,
        target=target,
        source_rom=source_rom,
        dtc_rom=dtc_rom,
        ovr_path=ovr_path,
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


def load_exact_code_families(homology_path=None):
    """Return ``{rom: (family_name, canonical, ordered_members)}`` for exact-code families."""
    path = (
        Path(homology_path)
        if homology_path is not None
        else Path(ROOT) / "rom-images" / "homology.toml"
    )
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    by_rom = {}
    for family_name, family in (doc.get("family") or {}).items():
        if family.get("kind") != "exact-code" or not family.get("same_address_inheritance"):
            continue
        canonical = str(family["canonical"])
        members = tuple(str(m) for m in family.get("members") or ())
        ordered = (canonical, *(m for m in members if m != canonical))
        for member in ordered:
            by_rom[member] = (family_name, canonical, ordered)
    return by_rom
