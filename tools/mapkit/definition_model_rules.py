"""Validation rules, override parsers, and emission gates for ROM definitions."""

import csv
from dataclasses import dataclass
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DEFS = os.path.join(ROOT, "defs")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if __package__:
    from . import (
        calibrator_descriptions,
        definition_targets,
        presentation,
        rom as romkit,
    )
else:
    sys.path.insert(0, os.path.dirname(HERE))
    from mapkit import (
        calibrator_descriptions,
        definition_targets,
        presentation,
        rom as romkit,
    )
from tools.memgraph import provenance

LEVELS = ("pattern", "candidate", "code", "silicon")  # confidence ladder from section 5
ESTABLISHED_SCALE = frozenset({"code", "silicon"})  # multiplier fixed by code or hardware

ROMID_FIELDS = definition_targets.ROMID_FIELDS
SWITCH_FIELDS = (
    "name", "category", "address", "storage", "size", "endian",
)
SWITCH_REQUIRED_FIELDS = (
    "name", "category", "address", "storage", "size", "endian",
)
SWITCH_STORAGE_BYTES = {"uint8": 1, "uint16": 2, "uint32": 4}
BITWISE_SWITCH_FIELDS = (
    "name", "category", "address", "storage", "endian",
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
CHANNEL_FIELDS = ("key", "units", "scale", "static_axis_name")
CHANNEL_OPERAND_RE = re.compile(r"^[0-9a-f]{8}$")
CHANNEL_KEY_RE = re.compile(r"^\S+$")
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


@dataclass(frozen=True)
class ChannelBinding:
    """A telemetry channel declared for one runtime lookup operand."""
    key: str
    units: str | None
    scale: str | None
    static_axis_name: str | None


def channel_bindings(ovr):
    """Return the declared lookup operands: operand address -> ChannelBinding."""
    section = ovr.get("channel", {})
    if not isinstance(section, dict):
        sys.exit("channel must be a TOML table")
    bindings = {}
    for operand, entry in section.items():
        where = f"[channel.{operand}]"
        if not CHANNEL_OPERAND_RE.match(operand):
            sys.exit(f"{where}: the operand is not eight lowercase hexadecimal digits")
        if not isinstance(entry, dict):
            sys.exit(f"{where} must be a TOML table")
        unknown = sorted(set(entry) - set(CHANNEL_FIELDS))
        if unknown:
            sys.exit(f"{where} contains unknown fields " + ", ".join(unknown))
        for field in CHANNEL_FIELDS:
            if field in entry and (
                not isinstance(entry[field], str) or not entry[field]
            ):
                sys.exit(f"{where}: {field} must be a non-empty string")
        if not isinstance(entry.get("key"), str) or not entry["key"]:
            sys.exit(f"{where}: key must be a non-empty string")
        if not CHANNEL_KEY_RE.match(entry["key"]):
            sys.exit(f"{where}: key must not contain whitespace")
        # A channel is comparable with stored axis points through their units
        # and with reviewed static labels through the axis name.
        if "units" not in entry and "static_axis_name" not in entry:
            sys.exit(f"{where}: units or static_axis_name is required")
        # The scale repeats the expression of the stored points it is compared with.
        if "scale" in entry and "units" not in entry:
            sys.exit(f"{where}: scale belongs to stored axis points and requires units")
        bindings[operand] = ChannelBinding(
            entry["key"], entry.get("units"), entry.get("scale"),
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


def static_axis_channel(m, o, ovr):
    """Return the canonical telemetry channel key that follows a static axis, or None.

    Reviewed labels replace stored points, so the map names the lookup operand
    its evidence records, and the channel is the one declared for it under the
    axis name those labels are written in. A relocated definition carries the
    operand of its source ROM, and its confidence is below code, so it keeps the
    labels and stays without live data.
    """
    operand = o.get("static_axis_operand")
    if operand is None:
        return None
    where = f'[table.{m["addr"]}] static_axis_operand'
    if not isinstance(operand, str) or not CHANNEL_OPERAND_RE.match(operand):
        sys.exit(f"{where} is not eight lowercase hexadecimal digits")
    if "static_axis" not in o:
        sys.exit(f"{where} requires static_axis labels")
    if operand not in map_lookup_operands(m):
        sys.exit(f"{where}: map evidence does not record indexed_by:{operand}")
    binding = channel_bindings(ovr).get(operand)
    if binding is None:
        sys.exit(f"{where}: [channel.{operand}] is not declared")
    if not binding.static_axis_name:
        sys.exit(f"{where}: [channel.{operand}] declares no static_axis_name")
    name = o.get("static_axis_name")
    if name != binding.static_axis_name:
        sys.exit(
            f"{where}: static_axis_name {name!r} is not the declared "
            f"{binding.static_axis_name!r}"
        )
    if LEVELS.index(m["confidence"]) < LEVELS.index("code"):
        return None
    return binding.key


def axis_channel(x, ovr):
    """Return the canonical telemetry channel key that follows an axis, or None.

    Live tracking compares a telemetry value with the displayed axis points, so
    the axis names a channel only when its evidence names exactly one lookup
    operand without an offset, the presentation layer declares that operand,
    the declared units equal the axis units, and the two sides share a
    multiplier: the declaration repeats the axis expression in scale, or,
    without that field, code or hardware establishes the axis scaling.
    """
    bindings = channel_bindings(ovr)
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
        return binding.key if binding.scale == x["scale_expr"] else None
    return binding.key if x.get("scale_conf") in ESTABLISHED_SCALE else None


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
            address = int(str(entry["address"]), 16)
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
    """Validate one switch entry from overrides."""
    if not isinstance(entry, dict):
        sys.exit(f"switch #{index} must be a TOML table")
    unknown = sorted(set(entry) - set(SWITCH_FIELDS) - {"description", "state"})
    if unknown:
        sys.exit(f"switch #{index} contains unknown fields {', '.join(unknown)}")
    missing = [k for k in SWITCH_REQUIRED_FIELDS if k not in entry]
    if missing:
        sys.exit(f"switch #{index} is missing fields {', '.join(missing)}")
    if isinstance(entry["size"], bool):
        sys.exit(f"switch #{index}: size must be an integer")
    try:
        element_count = int(entry["size"])
    except (TypeError, ValueError):
        sys.exit(f"switch #{index}: size must be an integer")
    element_size = SWITCH_STORAGE_BYTES.get(entry["storage"])
    if element_count <= 0 or element_size is None:
        sys.exit(f"switch #{index}: invalid size or storage")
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
        storage_bits = BITWISE_SWITCH_STORAGE_BITS.get(entry["storage"])
        if storage_bits is None:
            sys.exit(
                f"bitwise_switch #{index}: unsupported storage "
                f"{entry['storage']}"
            )
        try:
            address = int(str(entry["address"]), 0)
        except ValueError:
            sys.exit(
                f"bitwise_switch #{index}: address must be hexadecimal"
            )
        if address < 0:
            sys.exit(f"bitwise_switch #{index}: address is negative")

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
                    f"{position} is outside {entry['storage']}"
                )
            names.add(name)
            positions.add(position)
            normalized_bits.append({"name": name, "position": position})

        normalized_entry = dict(entry)
        normalized_entry["address"] = f"0x{address:X}"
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
