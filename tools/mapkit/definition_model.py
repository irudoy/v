"""Format-agnostic target definition model builder for VQ HR ROMs.

Compiles calibration-layer graph facts (Memgraph), projected DTC registries
(``defs/registries/<rom>.dtc.csv``), and presentation overrides
(``defs/<rom>.overrides.toml``) into a validated ``TargetDefinitionModel``
consumed by ``tools/mapkit/build_rom_defs.py`` to generate
``defs/vq-rom-defs.json``.
"""

import copy
from contextlib import nullcontext
import csv
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
import tomllib
from kb import reader

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DEFS = os.path.join(ROOT, "defs")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if __package__:
    from . import (
        calibrator_descriptions,
        definition_targets,
        definition_projections,
        editor_ranges,
        map_switching,
        presentation,
        launch_control,
        rotational_idle,
        rom as romkit,
    )
    from tools import diagnostic_context
else:
    sys.path.insert(0, os.path.dirname(HERE))
    from mapkit import (
        calibrator_descriptions,
        definition_targets,
        definition_projections,
        editor_ranges,
        map_switching,
        presentation,
        launch_control,
        rotational_idle,
        rom as romkit,
    )
    import diagnostic_context
from tools import rom_sources
from tools.memgraph import provenance

LEVELS = ("pattern", "candidate", "code", "silicon")  # confidence ladder from section 5
ESTABLISHED_SCALE = frozenset({"code", "silicon"})  # multiplier fixed by code or hardware

ROMID_FIELDS = definition_targets.ROMID_FIELDS
SWITCH_FIELDS = (
    "name", "category", "storageaddress", "storagetype", "sizex", "sizey",
    "endian", "userlevel",
)
SWITCH_REQUIRED_FIELDS = (
    "name", "category", "storageaddress", "storagetype", "endian", "userlevel",
)
SWITCH_SIZE_FIELDS = ("sizex", "sizey")
SWITCH_STORAGE_BYTES = {"uint8": 1, "uint16": 2, "uint32": 4}
BITWISE_SWITCH_FIELDS = (
    "name", "category", "storageaddress", "storagetype", "endian",
    "userlevel",
)
BITWISE_SWITCH_REQUIRED_FIELDS = BITWISE_SWITCH_FIELDS
BITWISE_SWITCH_STORAGE_BITS = {"uint8": 8, "uint16": 16, "uint32": 32}
DTC_FIELDS = (
    "index", "dtc", "record_addr", "attribute_addr", "stock_attribute",
    "disabled_attribute", "group", "confidence", "note",
)
DTC_RECORD_SIZE = 12
DTC_ATTRIBUTE_SIZE = 2
DTC_CATEGORY = "Diagnostics / DTC"
MASKED_VIEW_FIELDS = (
    "source", "name", "category", "mask", "units", "expression", "to_byte",
    "format", "fine", "coarse",
)
PRESENTATION_FIELDS = ("default_emit",)
LOGPARAM_FIELDS = ("id", "units", "scale", "static_axis_name")
LOGPARAM_OPERAND_RE = re.compile(r"^[0-9a-f]{8}$")
LOGPARAM_ID_RE = re.compile(r"^\S+$")
MAP_SWITCHING_FIELDS = ("enabled",)
ROLLING_LAUNCH_FIELDS = ("enabled",)
ROTATIONAL_IDLE_FIELDS = ("enabled",)
# Axis name derived from its semantics. Several maps can share an axis, so define its name
# once here rather than per map; [axis.<addr>] in overrides handles a special case.
AXIS_NAMES = {
    "rpm": "Engine Speed [RPM]",
    "load": "Engine Load",
    "temp": "Temperature",
    "raw": "Axis (raw)",
}


def hexa(a):
    """Format a graph address (eight hexadecimal digits or int) as ``0xXXXXX``."""
    text = f"{a:X}" if isinstance(a, int) else str(a).upper()
    return "0x" + text.lstrip("0").rjust(5, "0")


def fetch(rom, *, graph=None):
    """Fetch calibration-layer facts: candidate maps, their axes, and context."""
    with reader.session() if graph is None else nullcontext(graph) as s:
        maps = {r["a"]: dict(r["m"]) for r in s.run(
            "MATCH (m:Map {rom:$rom}) RETURN m.addr AS a, m AS m", rom=rom)}
        for r in s.run(
                """
                MATCH (m:Map {rom:$rom})-[:VIA]->(w:Interp {rom:$rom})
                OPTIONAL MATCH (w)-[:KERNEL]->(k:Interp {rom:$rom})
                RETURN m.addr AS a, collect(DISTINCT w.addr) AS wrappers,
                       collect(DISTINCT w.step) AS steps,
                       collect(DISTINCT k.addr) AS kernels
                """, rom=rom):
            maps[r["a"]].update(wrappers=r["wrappers"], steps=[x for x in r["steps"] if x],
                                kernels=r["kernels"])
        for r in s.run(
                """
                MATCH (f:Func)-[e:ACCESSES]->(m:Map {rom:$rom})
                RETURN m.addr AS a, collect(DISTINCT f.addr) AS accessors
                """, rom=rom):
            maps[r["a"]]["accessors"] = r["accessors"]
        for address, bindings in diagnostic_context.map_bindings(
            s, rom
        ).items():
            maps[address]["diagnostic_bindings"] = bindings
        axes = {r["a"]: dict(r["x"]) for r in s.run(
            "MATCH (x:Axis {rom:$rom}) RETURN x.addr AS a, x AS x", rom=rom)}
        # An edge may have more than one axis when branching selects the axis and the resolver
        # sees a different one at each site. This is geometry ambiguity rather than a loader
        # error. Stage 6 resolves it; here it simply prevents map emission.
        for edge in ("AXIS_X", "AXIS_Y"):
            for r in s.run(
                    f"""
                    MATCH (m:Map {{rom:$rom}})-[:{edge}]->(x:Axis {{rom:$rom}})
                    RETURN m.addr AS a, collect(DISTINCT x.addr) AS ax
                    """, rom=rom):
                maps[r["a"]][edge.lower()] = r["ax"]
    for m in maps.values():
        for k in (
            "wrappers", "kernels", "steps", "accessors",
            "axis_x", "axis_y", "diagnostic_bindings",
        ):
            m.setdefault(k, [])
        _, m["diagnostic_context"] = diagnostic_context.summarize(
            m["diagnostic_bindings"]
        )
    return maps, axes


def _fetch_target_calibrations(graph, layout):
    """Read the local scale and static column labels of relocated calibrations."""
    entity = {"axis": "Axis", "tbl": "Map"}
    return {
        (entity[row["kind"]], f"{row['address']:08x}"): {
            key: row[key] for key in (
                "units", "scale_expr", "to_byte", "scale_conf", "static_axis_x", "note",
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
class LogparamBinding:
    """A logger parameter declared for one runtime lookup operand."""
    id: str
    units: str | None
    scale: str | None
    static_axis_name: str | None


def logparam_bindings(ovr):
    """Return the declared lookup operands: operand address -> LogparamBinding."""
    section = ovr.get("logparam", {})
    if not isinstance(section, dict):
        sys.exit("logparam must be a TOML table")
    bindings = {}
    for operand, entry in section.items():
        where = f"[logparam.{operand}]"
        if not LOGPARAM_OPERAND_RE.match(operand):
            sys.exit(f"{where}: the operand is not eight lowercase hexadecimal digits")
        if not isinstance(entry, dict):
            sys.exit(f"{where} must be a TOML table")
        unknown = sorted(set(entry) - set(LOGPARAM_FIELDS))
        if unknown:
            sys.exit(f"{where} contains unknown fields " + ", ".join(unknown))
        for field in LOGPARAM_FIELDS:
            if field in entry and (
                not isinstance(entry[field], str) or not entry[field]
            ):
                sys.exit(f"{where}: {field} must be a non-empty string")
        if not isinstance(entry.get("id"), str) or not entry["id"]:
            sys.exit(f"{where}: id must be a non-empty string")
        if not LOGPARAM_ID_RE.match(entry["id"]):
            sys.exit(f"{where}: id must not contain whitespace")
        # A parameter is comparable with stored axis points through their units
        # and with reviewed static labels through the axis name.
        if "units" not in entry and "static_axis_name" not in entry:
            sys.exit(f"{where}: units or static_axis_name is required")
        # The scale repeats the expression of the stored points it is compared with.
        if "scale" in entry and "units" not in entry:
            sys.exit(f"{where}: scale belongs to stored axis points and requires units")
        bindings[operand] = LogparamBinding(
            entry["id"], entry.get("units"), entry.get("scale"),
            entry.get("static_axis_name"),
        )
    return bindings


def map_lookup_operands(m):
    """Return the runtime operands the map evidence records as lookup inputs."""
    try:
        tokens = provenance.parse_evidence(
            m.get("evidence") or "", "confidence", f'Map {m["addr"]}'
        )
    except provenance.ProvenanceError as error:
        sys.exit(str(error))
    return {
        token.target_addr for token in tokens
        if token.role == "indexed_by" and token.value == token.target_addr
    }


def static_axis_logparam(m, o, ovr):
    """Return the logger parameter ID that follows a static axis, or None.

    Reviewed labels replace stored points, so the map names the lookup operand
    its evidence records, and the parameter is the one declared for it under the
    axis name those labels are written in. A relocated definition carries the
    operand of its source ROM, and its confidence is below code, so it keeps the
    labels and stays without live data.
    """
    operand = o.get("static_axis_operand")
    if operand is None:
        return None
    where = f'[table.{m["addr"]}] static_axis_operand'
    if not isinstance(operand, str) or not LOGPARAM_OPERAND_RE.match(operand):
        sys.exit(f"{where} is not eight lowercase hexadecimal digits")
    if "static_axis" not in o:
        sys.exit(f"{where} requires static_axis labels")
    if operand not in map_lookup_operands(m):
        sys.exit(f"{where}: map evidence does not record indexed_by:{operand}")
    binding = logparam_bindings(ovr).get(operand)
    if binding is None:
        sys.exit(f"{where}: [logparam.{operand}] is not declared")
    if not binding.static_axis_name:
        sys.exit(f"{where}: [logparam.{operand}] declares no static_axis_name")
    name = o.get("static_axis_name")
    if name != binding.static_axis_name:
        sys.exit(
            f"{where}: static_axis_name {name!r} is not the declared "
            f"{binding.static_axis_name!r}"
        )
    if LEVELS.index(m["confidence"]) < LEVELS.index("code"):
        return None
    return binding.id


def axis_logparam(x, ovr):
    """Return the logger parameter ID that follows an axis, or None.

    The overlay compares a live value with the displayed axis points, so the axis names a
    parameter only when its evidence names exactly one lookup operand without an offset, the
    presentation layer declares that operand, the declared units equal the axis units, and the
    two sides share a multiplier: the declaration repeats the axis expression in scale, or,
    without that field, code or hardware establishes the axis scaling.
    """
    bindings = logparam_bindings(ovr)
    if not bindings:
        return None
    try:
        tokens = provenance.parse_evidence(
            x.get("scale_evidence") or "", "scale_conf", f'Axis {x["addr"]}'
        )
    except provenance.ProvenanceError as error:
        sys.exit(str(error))
    operands = [token for token in tokens if token.role == "indexed_by"]
    if len(operands) != 1 or operands[0].value != operands[0].target_addr:
        return None
    binding = bindings.get(operands[0].target_addr)
    if binding is None or binding.units != x["units"]:
        return None
    if binding.scale is not None:
        return binding.id if binding.scale == x["scale_expr"] else None
    return binding.id if x.get("scale_conf") in ESTABLISHED_SCALE else None


def hex_bytes(data):
    """Format bytes for descriptions and switch state data."""
    return " ".join(f"{byte:02X}" for byte in data)


def dtc_records(rom, image=None, manifest_path=None):
    """Load and validate code-level DTC records against the exact stock ROM."""
    manifest_path = manifest_path or os.path.join(DEFS, "registries", f"{rom}.dtc.csv")
    if not os.path.exists(manifest_path):
        return []
    image = image or romkit.load(rom)
    with open(manifest_path, newline="", encoding="utf-8") as source:
        csv_reader = csv.DictReader(source)
        missing = [field for field in DTC_FIELDS
                   if field not in (csv_reader.fieldnames or [])]
        if missing:
            sys.exit(f"{os.path.basename(manifest_path)}: missing fields "
                     + ", ".join(missing))
        rows = list(csv_reader)

    records = []
    for row_index, row in enumerate(rows, 2):
        if row["confidence"] != "code":
            continue
        try:
            record_index = int(row["index"], 10)
            record_addr = int(row["record_addr"], 16)
            attribute_addr = int(row["attribute_addr"], 16)
            dtc_code = int(row["dtc"][1:], 16)
            stock_attribute = bytes.fromhex(row["stock_attribute"])
            disabled_attribute = bytes.fromhex(row["disabled_attribute"])
        except (TypeError, ValueError):
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     "invalid DTC, address, or attribute")
        if record_index < 0:
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     "DTC index must be non-negative")
        if len(stock_attribute) != DTC_ATTRIBUTE_SIZE:
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     "attribute must occupy two bytes")
        if len(disabled_attribute) != DTC_ATTRIBUTE_SIZE:
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     "disabled attribute must occupy two bytes")
        record = image.data[record_addr:record_addr + DTC_RECORD_SIZE]
        if len(record) != DTC_RECORD_SIZE:
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     "descriptor extends beyond ROM")
        if int.from_bytes(record[6:8], "big") != dtc_code:
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     f"descriptor at {record_addr:#x} does not contain {row['dtc']}")
        actual_attribute = image.data[
            attribute_addr:attribute_addr + len(stock_attribute)
        ]
        if actual_attribute != stock_attribute:
            sys.exit(f"{os.path.basename(manifest_path)}:{row_index}: "
                     f"attribute at {attribute_addr:#x} does not match stock")

        note = row["note"].split(";", 1)[0].rstrip(".")
        records.append({
            "index": record_index,
            "dtc": row["dtc"],
            "record_addr": record_addr,
            "attribute_addr": attribute_addr,
            "record": record,
            "stock_attribute": stock_attribute,
            "disabled_attribute": disabled_attribute,
            "group": row["group"],
            "note": note,
        })
    return records


def dtc_switches(rom, image=None, manifest_path=None, records=None):
    """Build explicit descriptor and attribute switch entries for each DTC record.

    The descriptor and attribute occupy independent ROM ranges; ``build_rom_defs``
    folds paired descriptor/attribute entries into atomic multi-segment switches.
    """
    records = records if records is not None else dtc_records(
        rom, image=image, manifest_path=manifest_path
    )
    entries = []
    for record_info in records:
        record_index = record_info["index"]
        record = record_info["record"]
        stock_attribute = record_info["stock_attribute"]
        disabled_attribute = record_info["disabled_attribute"]
        base_name = f"DTC {record_info['dtc']} [index {record_index}]"
        common_description = (
            f"Internal DTC record {record_index} "
            f"({record_info['group']}): {record_info['note']}. "
        )
        paired_description = (
            "Set both the Descriptor and Attribute controls to the same state "
            "before saving. "
        )
        has_attribute_switch = stock_attribute != disabled_attribute
        entries.append({
            "name": (
                f"{base_name} - 1/2 Descriptor"
                if has_attribute_switch
                else f"{base_name} - Descriptor"
            ),
            "category": DTC_CATEGORY,
            "storageaddress": hexa(record_info["record_addr"]),
            "storagetype": "uint8",
            "sizey": str(DTC_RECORD_SIZE),
            "endian": "big",
            "userlevel": "5",
            "description": (
                common_description
                + (paired_description
                   if has_attribute_switch
                   else "The associated attribute is already disabled in stock. ")
                + "DTC suppression does not disable the physical monitor."
            ),
            "state": [
                {"name": "Enabled (Stock)", "data": hex_bytes(record)},
                {
                    "name": "Disabled",
                    "data": hex_bytes(bytes(DTC_RECORD_SIZE)),
                },
            ],
        })
        if has_attribute_switch:
            entries.append({
                "name": f"{base_name} - 2/2 Attribute",
                "category": DTC_CATEGORY,
                "storageaddress": hexa(record_info["attribute_addr"]),
                "storagetype": "uint8",
                "sizey": str(DTC_ATTRIBUTE_SIZE),
                "endian": "big",
                "userlevel": "5",
                "description": (
                    common_description
                    + paired_description
                    + "DTC suppression does not disable the physical monitor."
                ),
                "state": [
                    {
                        "name": "Enabled (Stock)",
                        "data": hex_bytes(stock_attribute),
                    },
                    {
                        "name": "Disabled",
                        "data": hex_bytes(disabled_attribute),
                    },
                ],
            })
    return entries


def stock_state_first(switches, image):
    """Put first in each switch the state that holds the stock bytes of the image.

    The first state represents the stock baseline of the image. A switch whose
    stock bytes match no state, such as a control in erased runtime space, keeps
    its order.
    """
    ordered = []
    for entry in switches:
        try:
            states = entry["state"]
            address = int(str(entry["storageaddress"]), 16)
            data = [bytes.fromhex(" ".join(str(state["data"]).split()))
                    for state in states]
        except (KeyError, TypeError, ValueError):
            ordered.append(entry)
            continue
        stock = [index for index, raw in enumerate(data)
                 if raw and image.data[address:address + len(raw)] == raw]
        if len(stock) == 1 and stock[0] != 0:
            entry = dict(entry)
            entry["state"] = [states[stock[0]]] + [
                state for index, state in enumerate(states) if index != stock[0]
            ]
        ordered.append(entry)
    return ordered


def validate_switch(entry, index):
    """Validate one switch entry from overrides or the DTC registry."""
    if not isinstance(entry, dict):
        sys.exit(f"switch #{index} must be a TOML table")
    unknown = sorted(set(entry) - set(SWITCH_FIELDS) - {"description", "state"})
    if unknown:
        sys.exit(f"switch #{index} contains unknown fields {', '.join(unknown)}")
    missing = [k for k in SWITCH_REQUIRED_FIELDS if k not in entry]
    if missing:
        sys.exit(f"switch #{index} is missing fields {', '.join(missing)}")
    size_fields = [key for key in SWITCH_SIZE_FIELDS if key in entry]
    if len(size_fields) != 1:
        sys.exit(f"switch #{index}: exactly one of these fields is required: "
                 + ", ".join(SWITCH_SIZE_FIELDS))
    size_field = size_fields[0]
    try:
        element_count = int(entry[size_field])
    except (TypeError, ValueError):
        sys.exit(f"switch #{index}: {size_field} must be an integer")
    element_size = SWITCH_STORAGE_BYTES.get(entry["storagetype"])
    if element_count <= 0 or element_size is None:
        sys.exit(f"switch #{index}: invalid size or storagetype")
    expected_bytes = element_count * element_size
    states = entry.get("state", [])
    if not isinstance(states, list) or len(states) < 2:
        sys.exit(f"switch #{index}: state must be an array with at least two states")
    for state_index, state in enumerate(states, 1):
        if not isinstance(state, dict):
            sys.exit(f"switch #{index}, state #{state_index} must be a TOML table")
        unknown_state = sorted(set(state) - {"name", "data"})
        if unknown_state:
            sys.exit(f"switch #{index}, state #{state_index} contains unknown fields "
                     + ", ".join(unknown_state))
        missing_state = [k for k in ("name", "data") if k not in state]
        if missing_state:
            sys.exit(f"switch #{index}, state #{state_index} is missing fields "
                     + ", ".join(missing_state))
        tokens = str(state["data"]).split()
        try:
            raw = (bytes.fromhex(" ".join(tokens))
                   if all(len(token) == 2 for token in tokens) else b"")
        except ValueError:
            raw = b""
        if len(tokens) != expected_bytes or len(raw) != expected_bytes:
            sys.exit(f"switch #{index}, state #{state_index}: data must contain "
                     f"{expected_bytes} hexadecimal bytes")


def bitwise_switches(overrides):
    """Validate and normalize bitwise switches."""
    entries = overrides.get("bitwise_switch", [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        sys.exit("bitwise_switch must be a table or an array of tables")

    normalized = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            sys.exit(f"bitwise_switch #{index} must be a TOML table")
        unknown = sorted(
            set(entry) - set(BITWISE_SWITCH_FIELDS) - {"description", "bit"}
        )
        if unknown:
            sys.exit(
                f"bitwise_switch #{index} contains unknown fields "
                + ", ".join(unknown)
            )
        missing = [
            key for key in BITWISE_SWITCH_REQUIRED_FIELDS if key not in entry
        ]
        if missing:
            sys.exit(
                f"bitwise_switch #{index} is missing fields "
                + ", ".join(missing)
            )
        storage_bits = BITWISE_SWITCH_STORAGE_BITS.get(entry["storagetype"])
        if storage_bits is None:
            sys.exit(
                f"bitwise_switch #{index}: unsupported storagetype "
                f"{entry['storagetype']}"
            )
        try:
            address = int(str(entry["storageaddress"]), 0)
        except ValueError:
            sys.exit(
                f"bitwise_switch #{index}: storageaddress must be hexadecimal"
            )
        if address < 0:
            sys.exit(f"bitwise_switch #{index}: storageaddress is negative")

        bits = entry.get("bit", [])
        if isinstance(bits, dict):
            bits = [bits]
        if not isinstance(bits, list) or not bits:
            sys.exit(
                f"bitwise_switch #{index}: bit must be a non-empty array"
            )
        normalized_bits = []
        names = set()
        positions = set()
        for bit_index, bit in enumerate(bits, 1):
            if not isinstance(bit, dict):
                sys.exit(
                    f"bitwise_switch #{index}, bit #{bit_index} must be a table"
                )
            unknown_bit = sorted(set(bit) - {"name", "position"})
            if unknown_bit:
                sys.exit(
                    f"bitwise_switch #{index}, bit #{bit_index} contains unknown "
                    "fields " + ", ".join(unknown_bit)
                )
            missing_bit = [
                key for key in ("name", "position") if key not in bit
            ]
            if missing_bit:
                sys.exit(
                    f"bitwise_switch #{index}, bit #{bit_index} is missing fields "
                    + ", ".join(missing_bit)
                )
            name = str(bit["name"]).strip()
            try:
                position = int(bit["position"])
            except (TypeError, ValueError):
                sys.exit(
                    f"bitwise_switch #{index}, bit #{bit_index}: position must "
                    "be an integer"
                )
            if not name:
                sys.exit(
                    f"bitwise_switch #{index}, bit #{bit_index}: name is empty"
                )
            if name in names:
                sys.exit(
                    f"bitwise_switch #{index}: duplicate bit name {name}"
                )
            if position in positions:
                sys.exit(
                    f"bitwise_switch #{index}: duplicate bit position {position}"
                )
            if position < 0 or position >= storage_bits:
                sys.exit(
                    f"bitwise_switch #{index}, bit #{bit_index}: position "
                    f"{position} is outside {entry['storagetype']}"
                )
            names.add(name)
            positions.add(position)
            normalized_bits.append({"name": name, "position": position})

        normalized_entry = dict(entry)
        normalized_entry["storageaddress"] = f"0x{address:X}"
        normalized_entry["bit"] = normalized_bits
        normalized.append(normalized_entry)
    return normalized


def _table_description(m, *, name=None, mask=None, strict=False):
    """Return the calibrator-oriented description for a table, view, or scalar.

    Resolves curated calibrator prose from ``defs/calibrator-descriptions.toml``
    when ``name`` is supplied so reverse-engineering proof notes stay in KB
    rather than polluting editor tooltips.
    """
    if name:
        fallback_parts = []
        semantics = " ".join((m.get("semantics") or "").split())
        if semantics:
            fallback_parts.append(semantics if semantics[-1] in ".!?" else f"{semantics}.")
        return calibrator_descriptions.table_description(
            name,
            fallback=" ".join(fallback_parts),
            strict=strict,
        )
    parts = []
    semantics = " ".join((m.get("semantics") or "").split())
    if semantics:
        parts.append(semantics if semantics[-1] in ".!?" else f"{semantics}.")
    if mask is not None:
        parts.append(f"Edits bit mask 0x{str(mask).upper()} and preserves other bits.")
    note = " ".join((m.get("note") or "").split())
    if note and note != semantics and note.rstrip(".") != semantics.rstrip("."):
        parts.append(note if note[-1] in ".!?" else f"{note}.")
    return " ".join(parts)


def is_scalar_1d(m):
    """Return True when a calibration is a native 1x1 scalar with no axis."""
    return m["dims"] == 1 and m["width"] == 1 and not m["axis_x"] and not m["steps"]


def masked_views(ovr, emitted):
    """Validate presentation-only masked views and group them by source map."""
    entries = ovr.get("masked_view", [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        sys.exit("masked_view must be a table or an array of tables")
    by_source = {}
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            sys.exit(f"masked_view #{index} must be a TOML table")
        unknown = sorted(set(entry) - set(MASKED_VIEW_FIELDS))
        if unknown:
            sys.exit(f"masked_view #{index} contains unknown fields "
                     + ", ".join(unknown))
        required = ("source", "name", "category", "mask", "units", "expression", "to_byte")
        missing = [key for key in required if key not in entry]
        if missing:
            sys.exit(f"masked_view #{index} is missing fields " + ", ".join(missing))
        view = dict(entry)
        view["source"] = str(view["source"]).lower()
        view["mask"] = str(view["mask"]).upper()
        if view["source"] not in emitted:
            sys.exit(f"masked_view #{index}: source map {view['source']} "
                     "does not pass the emission gate")
        try:
            mask = int(view["mask"], 16)
        except ValueError:
            sys.exit(f"masked_view #{index}: mask is not a hexadecimal number")
        bits = {"uint8": 8, "uint16": 16, "uint32": 32}.get(emitted[view["source"]]["storagetype"])
        if not bits or mask <= 0 or mask >= (1 << bits):
            sys.exit(f"masked_view #{index}: mask is outside "
                     f"{emitted[view['source']]['storagetype']}")
        primary_mask = ovr["table"][view["source"]].get("mask")
        if primary_mask and int(str(primary_mask), 16) & mask:
            sys.exit(f"masked_view #{index}: mask overlaps the primary table")
        by_source.setdefault(view["source"], []).append(view)
    return entries, by_source


def presentation_default_emit(ovr):
    """Return the default tuner-definition visibility selected by the presentation layer."""
    entry = ovr.get("presentation", {})
    if not isinstance(entry, dict):
        sys.exit("presentation must be a TOML table")
    unknown = sorted(set(entry) - set(PRESENTATION_FIELDS))
    if unknown:
        sys.exit("presentation contains unknown fields " + ", ".join(unknown))
    value = entry.get("default_emit", True)
    if not isinstance(value, bool):
        sys.exit("presentation.default_emit must be a boolean")
    return value


def table_emit_enabled(entry, default, address=None):
    """Apply an optional per-table visibility override to the presentation default."""
    value = entry.get("emit", default)
    if not isinstance(value, bool):
        prefix = f"[table.{address}]: " if address else ""
        sys.exit(prefix + "emit must be a boolean")
    return value


def map_switching_enabled(overrides):
    """Return whether the common definition includes map-switching slots."""
    config = overrides.get("map_switching")
    if config is None:
        return False
    if not isinstance(config, dict):
        sys.exit("map_switching must be a TOML table")
    unknown = sorted(set(config) - set(MAP_SWITCHING_FIELDS))
    if unknown:
        sys.exit(
            "map_switching contains unknown fields "
            + ", ".join(unknown)
        )
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        sys.exit("map_switching.enabled must be a boolean")
    return enabled


def rolling_launch_enabled(overrides):
    """Return whether the common definition includes Rolling Launch controls."""
    config = overrides.get("rolling_launch")
    if config is None:
        return False
    if not isinstance(config, dict):
        sys.exit("rolling_launch must be a TOML table")
    unknown = sorted(set(config) - set(ROLLING_LAUNCH_FIELDS))
    if unknown:
        sys.exit(
            "rolling_launch contains unknown fields "
            + ", ".join(unknown)
        )
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        sys.exit("rolling_launch.enabled must be a boolean")
    return enabled


def rotational_idle_enabled(overrides, layout_rom):
    """Return whether the common definition includes Rotational Idle controls."""
    config = overrides.get("rotational_idle")
    if config is None:
        return layout_rom == "JK08A" and rolling_launch_enabled(overrides)
    if not isinstance(config, dict):
        sys.exit("rotational_idle must be a TOML table")
    unknown = sorted(set(config) - set(ROTATIONAL_IDLE_FIELDS))
    if unknown:
        sys.exit(
            "rotational_idle contains unknown fields "
            + ", ".join(unknown)
        )
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        sys.exit("rotational_idle.enabled must be a boolean")
    return enabled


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
        return (
            self.map_switching.slot_masked_view_count
            if self.map_switching else 0
        )

    @property
    def slot_editor_view_count(self):
        return (
            self.map_switching.slot_editor_view_count
            if self.map_switching else 0
        )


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
                f"Rotational Idle layout targets {ri_layout.rom}, "
                f"not canonical source {layout_rom}"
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


def emittable(m, axes, ovr=None):
    """Return the section 9 emission-gate failure reason, or None when a map can be emitted."""
    ovr = ovr or {}
    if m["role"] != "table":
        return f'role {m["role"]}'
    if not m["semantics"]:
        return "missing semantics"
    if not m["scale_expr"]:
        return "missing scaling"
    if LEVELS.index(m["confidence"]) < LEVELS.index("candidate"):
        return f'confidence {m["confidence"]}'
    for key in ("axis_x", "axis_y"):
        if len(m[key]) > 1:
            return (f'branching selects the axis: {", ".join(hexa(a) for a in m[key])} '
                    f'- Stage 6 input')
        for a in m[key]:
            if a not in axes:
                return f'axis {hexa(a)} is absent from the editor model'
            if LEVELS.index(axes[a]["confidence"]) < LEVELS.index("candidate"):
                return f'axis {hexa(a)} exists only as fallback evidence'
            if not axes[a]["kind"]:
                return f'axis {hexa(a)} is not annotated'
    if m["dims"] == 2 and not (m["axis_x"] and m["axis_y"]):
        if presentation.row_labelled(m, ovr):
            if axes[m["axis_y"][0]]["len"] != m["width"]:
                return (f'graph axis {hexa(m["axis_y"][0])} has '
                        f'{axes[m["axis_y"][0]]["len"]} points for {m["width"]} columns')
            return None
        if m["axis_x"] or m["axis_y"]:
            return "only one axis was recovered for a 2D map"
        if m["family"] != "direct-row-major":
            return "not every axis was recovered for a 2D map"
        if len(ovr.get("static_axis_x", [])) != m["width"]:
            return f'a Static X Axis with {m["width"]} points is required'
        if len(ovr.get("static_axis_y", [])) != m["height"]:
            return f'a Static Y Axis with {m["height"]} points is required'
    # A one-dimensional map axis is defined by an array (explicit), an input
    # step (implicit), or static labels for a manually traced direct family.
    static_families = {"compare", "direct-indexed", "direct-scalar"}
    if m["dims"] == 1 and not (
        m["axis_x"] or m["steps"] or m["family"] in static_families
    ):
        return "axis is defined by neither an array nor a step"
    return None


def definition_failure(m, axes, ovr=None):
    """Return why a presentation-visible map cannot be rendered, or None."""
    ovr = ovr or {}
    why = emittable(m, axes, ovr)
    if why:
        return why
    if not ovr.get("name") or not ovr.get("category"):
        return "missing presentation name/category"
    # Multi-cell direct maps without a ROM axis or step need static cell labels;
    # 1x1 scalars are emitted natively without a synthetic static axis wrapper.
    if m["dims"] == 1 and not (m["axis_x"] or m["steps"]):
        if m["width"] > 1:
            if len(ovr.get("static_axis", [])) != m["width"]:
                return f'a static_axis with {m["width"]} labels is required'
        elif "static_axis" in ovr and len(ovr["static_axis"]) != 1:
            return "static_axis must contain 1 labels"
    elif m["dims"] == 1 and "static_axis" in ovr:
        if m["axis_x"]:
            return f'static_axis overlaps graph axis {hexa(m["axis_x"][0])}'
        if len(ovr["static_axis"]) != m["width"]:
            return f'static_axis must contain {m["width"]} labels'
    if m["dims"] == 2 and m["axis_x"] and m["axis_y"]:
        static_keys = {"static_axis_x", "static_axis_y"} & set(ovr)
        if static_keys:
            return "static axis overlaps graph axes: " + ", ".join(sorted(static_keys))
    return None


def editor_axes(rom, image, emit, axes, ovr):
    """Bind the axes of emitted maps and axis views to the builder ranges."""
    used_axes = {address for calibration in emit
                 for key in ("axis_x", "axis_y")
                 for address in calibration[key]}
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
    dtc_entries: list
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
        ovr = definition_targets.materialize_overrides(
            target, tomllib.load(f)
        )
    logparam_bindings(ovr)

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
        map_rows = rom_sources.materialize_rows(
            target.source_model, "Map", list(maps.values())
        )
        axis_rows = rom_sources.materialize_rows(
            target.source_model, "Axis", list(axes.values())
        )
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
            ) is None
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
                map_layout = (
                    definition_projections.map_switching_definition_layout(
                        target.definition_projection
                    )
                )
            if target.definition_projection.rolling_launch:
                launch_layout = (
                    definition_projections.rolling_launch_definition_layout(
                        target.definition_projection
                    )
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
        sys.exit("override exists for a map absent from the graph: "
                 + ", ".join(f"[table.{a}]" for a in unknown))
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
                sys.exit(f"[table.{a}]: visible override does not pass the "
                         f"definition gate: {why}")
            continue
        emit.append(m)
    for a in sorted(ovr.get("axisview", {})):
        if a not in axes:
            sys.exit(f"[axisview.{a}] overrides an axis absent from the graph")
        if not axes[a]["kind"]:
            sys.exit(f"[axisview.{a}]: the axis is not annotated in "
                     f"{source_rom}.axes.csv "
                     f"and cannot be emitted")

    axes = editor_axes(rom, target.image, emit, axes, ovr)

    view_entries, views_by_source = masked_views(
        ovr, {m["addr"]: m for m in emit}
    )
    native_switches = ovr.get("switch", [])
    if isinstance(native_switches, dict):
        native_switches = [native_switches]
    if not isinstance(native_switches, list):
        sys.exit(f"{os.path.basename(ovr_path)}: switch must be a table "
                 "or an array of tables")
    image = target.image
    native_switches = stock_state_first(native_switches, image)
    native_bitwise_switches = bitwise_switches(ovr)
    dtc_rom = rom if target.definition_projection is not None else source_rom
    dtc_manifest = os.path.join(DEFS, "registries", f"{dtc_rom}.dtc.csv")
    records = dtc_records(
        rom, image=image, manifest_path=dtc_manifest
    )
    dtc_entries = dtc_switches(rom, records=records)
    switches = list(native_switches)
    switches += dtc_entries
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
        dtc_entries=dtc_entries,
        switches=switches,
        address_projection=address_projection,
        definition_projection=definition_projection,
        catalog_map_count=catalog_map_count,
        source_catalog_map_count=source_catalog_map_count,
    )


def load_exact_code_families(homology_path=None):
    """Return ``{rom: (family_name, canonical, ordered_members)}`` for exact-code families."""
    path = Path(homology_path) if homology_path is not None else Path(ROOT) / "rom-images" / "homology.toml"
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
