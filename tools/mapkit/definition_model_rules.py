"""Validation rules, override parsers, and emission gates for ROM definitions."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import api as kb_api
from tools.mapkit import calibrator_descriptions, definition_targets, presentation
from tools.mapkit.definition_model_switches import (
    BITWISE_SWITCH_FIELDS,
    BITWISE_SWITCH_REQUIRED_FIELDS,
    BITWISE_SWITCH_STORAGE_BITS,
    DTC_ATTRIBUTE_SIZE,
    DTC_CATEGORY,
    DTC_FIELDS,
    DTC_RECORD_SIZE,
    SWITCH_FIELDS,
    SWITCH_REQUIRED_FIELDS,
    SWITCH_STORAGE_BYTES,
    bitwise_switches,
    dtc_records,
    hex_bytes,
    stock_state_first,
    validate_switch,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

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
    "ChannelBinding",
    "axis_channel",
    "bitwise_switches",
    "channel_bindings",
    "definition_failure",
    "dtc_records",
    "emittable",
    "hex_bytes",
    "hexa",
    "is_scalar_1d",
    "map_lookup_operands",
    "map_switching_enabled",
    "masked_views",
    "presentation_default_emit",
    "rolling_launch_enabled",
    "rotational_idle_enabled",
    "static_axis_channel",
    "stock_state_first",
    "table_description",
    "table_emit_enabled",
    "validate_switch",
]

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DEFS = ROOT / "defs"

LEVELS = ("pattern", "candidate", "code", "silicon")  # confidence ladder from section 5
ESTABLISHED_SCALE = frozenset({"code", "silicon"})  # multiplier fixed by code or hardware

ROMID_FIELDS = definition_targets.ROMID_FIELDS
MASKED_VIEW_FIELDS = (
    "source",
    "name",
    "category",
    "mask",
    "units",
    "expression",
    "to_byte",
    "format",
    "fine",
    "coarse",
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


def hexa(a: int | str) -> str:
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


def _parse_channel_entry(operand: str, entry: object) -> ChannelBinding:
    where = f"[channel.{operand}]"
    if not CHANNEL_OPERAND_RE.match(operand):
        sys.exit(f"{where}: the operand is not eight lowercase hexadecimal digits")
    if not isinstance(entry, dict):
        sys.exit(f"{where} must be a TOML table")
    unknown = sorted(set(entry) - set(CHANNEL_FIELDS))
    if unknown:
        sys.exit(f"{where} contains unknown fields " + ", ".join(unknown))
    for field in CHANNEL_FIELDS:
        if field in entry and (not isinstance(entry[field], str) or not entry[field]):
            sys.exit(f"{where}: {field} must be a non-empty string")
    key = entry.get("key")
    if not isinstance(key, str) or not key:
        sys.exit(f"{where}: key must be a non-empty string")
    if not CHANNEL_KEY_RE.match(key):
        sys.exit(f"{where}: key must not contain whitespace")
    # A channel is comparable with stored axis points through their units
    # and with reviewed static labels through the axis name.
    if "units" not in entry and "static_axis_name" not in entry:
        sys.exit(f"{where}: units or static_axis_name is required")
    # The scale repeats the expression of the stored points it is compared with.
    if "scale" in entry and "units" not in entry:
        sys.exit(f"{where}: scale belongs to stored axis points and requires units")
    return ChannelBinding(
        key,
        entry.get("units"),
        entry.get("scale"),
        entry.get("static_axis_name"),
    )


def channel_bindings(ovr: Mapping[str, Any]) -> dict[str, ChannelBinding]:
    """Return the declared lookup operands: operand address -> ChannelBinding."""
    section = ovr.get("channel", {})
    if not isinstance(section, dict):
        sys.exit("channel must be a TOML table")
    return {
        str(operand): _parse_channel_entry(str(operand), entry)
        for operand, entry in section.items()
    }


def _evidence_lookup_operands(text: str, context: str) -> list[str]:
    try:
        parsed = kb_api.parse_tokens(text)
    except kb_api.TokenError as error:
        sys.exit(f"{context}: {error}")
    return [
        f"{token.address:08x}"
        for token in parsed
        if token.role == "indexed_by" and token.address is not None and token.offset is None
    ]


def map_lookup_operands(m: Mapping[str, Any]) -> set[str]:
    """Return the runtime operands the map records as lookup inputs."""
    if "lookup_operands" in m:
        return {str(operand) for operand in m["lookup_operands"]}
    return set(_evidence_lookup_operands(m.get("evidence") or "", f"Map {m['addr']}"))


def static_axis_channel(
    m: Mapping[str, Any],
    o: Mapping[str, Any],
    ovr: Mapping[str, Any],
) -> str | None:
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
    where = f"[table.{m['addr']}] static_axis_operand"
    if not isinstance(operand, str) or not CHANNEL_OPERAND_RE.match(operand):
        sys.exit(f"{where} is not eight lowercase hexadecimal digits")
    if "static_axis" not in o:
        sys.exit(f"{where} requires static_axis labels")
    if operand not in map_lookup_operands(m):
        sys.exit(f"{where}: map evidence does not record indexed_by:{operand}")
    binding = channel_bindings(ovr).get(operand)
    if binding is None:
        sys.exit(f"{where}: [channel.{operand}] is not declared")
    if binding.static_axis_name is None:
        sys.exit(f"{where}: [channel.{operand}] declares no static_axis_name")
    name = o.get("static_axis_name")
    if name != binding.static_axis_name:
        sys.exit(
            f"{where}: static_axis_name {name!r} is not the declared {binding.static_axis_name!r}"
        )
    if LEVELS.index(m["confidence"]) < LEVELS.index("code"):
        return None
    return binding.key


def axis_channel(x: Mapping[str, Any], ovr: Mapping[str, Any]) -> str | None:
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
    if "lookup_operands" in x:
        operands = [str(operand) for operand in x["lookup_operands"]]
    else:
        operands = _evidence_lookup_operands(x.get("scale_evidence") or "", f"Axis {x['addr']}")
    if len(operands) != 1:
        return None
    binding = bindings.get(operands[0])
    if binding is None or binding.units != x["units"]:
        return None
    if binding.scale is not None:
        return binding.key if binding.scale == x["scale_expr"] else None
    return binding.key if x.get("scale_conf") in ESTABLISHED_SCALE else None


def table_description(
    m: Mapping[str, Any],
    *,
    name: str | None = None,
    mask: int | str | None = None,
    strict: bool = False,
) -> str:
    """Return the calibrator-oriented description for a table, view, or scalar.

    Resolves curated calibrator prose from ``defs/calibrator-descriptions.toml``
    when ``name`` is supplied so reverse-engineering proof notes stay in KB
    rather than polluting editor tooltips.
    """
    if bool(name):
        fallback_parts: list[str] = []
        semantics = " ".join((m.get("semantics") or "").split())
        if semantics:
            fallback_parts.append(semantics if semantics[-1] in ".!?" else f"{semantics}.")
        return calibrator_descriptions.table_description(
            name,
            fallback=" ".join(fallback_parts),
            strict=strict,
        )
    parts: list[str] = []
    semantics = " ".join((m.get("semantics") or "").split())
    if semantics:
        parts.append(semantics if semantics[-1] in ".!?" else f"{semantics}.")
    if mask is not None:
        parts.append(f"Edits bit mask 0x{str(mask).upper()} and preserves other bits.")
    note = " ".join((m.get("note") or "").split())
    if note and note != semantics and note.rstrip(".") != semantics.rstrip("."):
        parts.append(note if note[-1] in ".!?" else f"{note}.")
    return " ".join(parts)


_table_description = table_description


def is_scalar_1d(m: Mapping[str, Any]) -> bool:
    """Return True when a calibration is a native 1x1 scalar with no axis."""
    return bool(m["dims"] == 1 and m["width"] == 1 and not m["axis_x"] and not m["steps"])


def _parse_masked_view(
    entry: object,
    index: int,
    emitted: Mapping[str, Any],
    ovr: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(entry, dict):
        sys.exit(f"masked_view #{index} must be a TOML table")
    unknown = sorted(set(entry) - set(MASKED_VIEW_FIELDS))
    if unknown:
        sys.exit(f"masked_view #{index} contains unknown fields " + ", ".join(unknown))
    required = ("source", "name", "category", "mask", "units", "expression", "to_byte")
    missing = [key for key in required if key not in entry]
    if missing:
        sys.exit(f"masked_view #{index} is missing fields " + ", ".join(missing))
    view = dict(entry)
    view["source"] = str(view["source"]).lower()
    view["mask"] = str(view["mask"]).upper()
    if view["source"] not in emitted:
        sys.exit(
            f"masked_view #{index}: source map {view['source']} does not pass the emission gate"
        )
    try:
        mask = int(view["mask"], 16)
    except ValueError:
        sys.exit(f"masked_view #{index}: mask is not a hexadecimal number")
    bits = {"uint8": 8, "uint16": 16, "uint32": 32}.get(emitted[view["source"]]["storagetype"])
    if bits is None or mask <= 0 or mask >= (1 << bits):
        sys.exit(f"masked_view #{index}: mask is outside {emitted[view['source']]['storagetype']}")
    primary_mask = ovr["table"][view["source"]].get("mask")
    if primary_mask and int(str(primary_mask), 16) & mask:
        sys.exit(f"masked_view #{index}: mask overlaps the primary table")
    if (mask & 1) == 0 and (
        str(view["expression"]).strip() == "x" or str(view["to_byte"]).strip() == "x"
    ):
        sys.exit(
            f"masked_view #{index}: non-LSB mask 0x{mask:X} "
            "cannot use identity expression/to_byte 'x'"
        )
    return view


def masked_views(
    ovr: Mapping[str, Any],
    emitted: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Validate presentation-only masked views and group them by source map."""
    entries = ovr.get("masked_view", [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        sys.exit("masked_view must be a table or an array of tables")
    by_source: dict[str, list[dict[str, Any]]] = {}
    for index, entry in enumerate(entries, 1):
        view = _parse_masked_view(entry, index, emitted, ovr)
        by_source.setdefault(view["source"], []).append(view)
    return entries, by_source


def presentation_default_emit(ovr: Mapping[str, Any]) -> bool:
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


def table_emit_enabled(
    entry: Mapping[str, Any],
    default: bool,  # noqa: FBT001
    address: str | None = None,
) -> bool:
    """Apply an optional per-table visibility override to the presentation default."""
    value = entry.get("emit", default)
    if not isinstance(value, bool):
        prefix = f"[table.{address}]: " if bool(address) else ""
        sys.exit(prefix + "emit must be a boolean")
    return value


def map_switching_enabled(overrides: Mapping[str, Any]) -> bool:
    """Return whether the common definition includes map-switching slots."""
    config = overrides.get("map_switching")
    if config is None:
        return False
    if not isinstance(config, dict):
        sys.exit("map_switching must be a TOML table")
    unknown = sorted(set(config) - set(MAP_SWITCHING_FIELDS))
    if unknown:
        sys.exit("map_switching contains unknown fields " + ", ".join(unknown))
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        sys.exit("map_switching.enabled must be a boolean")
    return enabled


def rolling_launch_enabled(overrides: Mapping[str, Any]) -> bool:
    """Return whether the common definition includes Rolling Launch controls."""
    config = overrides.get("rolling_launch")
    if config is None:
        return False
    if not isinstance(config, dict):
        sys.exit("rolling_launch must be a TOML table")
    unknown = sorted(set(config) - set(ROLLING_LAUNCH_FIELDS))
    if unknown:
        sys.exit("rolling_launch contains unknown fields " + ", ".join(unknown))
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        sys.exit("rolling_launch.enabled must be a boolean")
    return enabled


def rotational_idle_enabled(overrides: Mapping[str, Any], layout_rom: str) -> bool:
    """Return whether the common definition includes Rotational Idle controls."""
    config = overrides.get("rotational_idle")
    if config is None:
        return layout_rom == "JK08A" and rolling_launch_enabled(overrides)
    if not isinstance(config, dict):
        sys.exit("rotational_idle must be a TOML table")
    unknown = sorted(set(config) - set(ROTATIONAL_IDLE_FIELDS))
    if unknown:
        sys.exit("rotational_idle contains unknown fields " + ", ".join(unknown))
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        sys.exit("rotational_idle.enabled must be a boolean")
    return enabled


def _check_map_metadata(m: Mapping[str, Any]) -> str | None:
    if m["role"] != "table":
        return f"role {m['role']}"
    if not m["semantics"]:
        return "missing semantics"
    if not m["scale_expr"]:
        return "missing scaling"
    if LEVELS.index(m["confidence"]) < LEVELS.index("candidate"):
        return f"confidence {m['confidence']}"
    return None


def _check_axes_emittable(m: Mapping[str, Any], axes: Mapping[str, Any]) -> str | None:
    for key in ("axis_x", "axis_y"):
        if len(m[key]) > 1:
            return (
                f"branching selects the axis: {', '.join(hexa(a) for a in m[key])} - Stage 6 input"
            )
        for a in m[key]:
            if a not in axes:
                return f"axis {hexa(a)} is absent from the editor model"
            if LEVELS.index(axes[a]["confidence"]) < LEVELS.index("candidate"):
                return f"axis {hexa(a)} exists only as fallback evidence"
            if not axes[a]["kind"]:
                return f"axis {hexa(a)} is not annotated"
    return None


def _check_2d_emittable(
    m: Mapping[str, Any],
    axes: Mapping[str, Any],
    ovr: Mapping[str, Any],
) -> str | None:
    if presentation.row_labelled(m, ovr):
        if axes[m["axis_y"][0]]["len"] != m["width"]:
            return (
                f"graph axis {hexa(m['axis_y'][0])} has "
                f"{axes[m['axis_y'][0]]['len']} points for {m['width']} columns"
            )
        return None
    if m["axis_x"] or m["axis_y"]:
        return "only one axis was recovered for a 2D map"
    if m["family"] != "direct-row-major":
        return "not every axis was recovered for a 2D map"
    if len(ovr.get("static_axis_x", [])) != m["width"]:
        return f"a Static X Axis with {m['width']} points is required"
    return (
        f"a Static Y Axis with {m['height']} points is required"
        if len(ovr.get("static_axis_y", [])) != m["height"]
        else None
    )


def emittable(
    m: Mapping[str, Any],
    axes: Mapping[str, Any],
    ovr: Mapping[str, Any] | None = None,
) -> str | None:
    """Return the section 9 emission-gate failure reason, or None when a map can be emitted."""
    override = {} if ovr is None else ovr
    failure = _check_map_metadata(m) or _check_axes_emittable(m, axes)
    if failure is not None:
        return failure
    if m["dims"] == 2 and not (m["axis_x"] and m["axis_y"]):
        return _check_2d_emittable(m, axes, override)
    # A one-dimensional map axis is defined by an array (explicit), an input
    # step (implicit), or static labels for a manually traced direct family.
    static_families = {"compare", "direct-indexed", "direct-scalar"}
    if m["dims"] == 1 and not (m["axis_x"] or m["steps"] or m["family"] in static_families):
        return "axis is defined by neither an array nor a step"
    return None


def _check_1d_static_axis(m: Mapping[str, Any], override: Mapping[str, Any]) -> str | None:
    # Multi-cell direct maps without a ROM axis or step need static cell labels;
    # 1x1 scalars are emitted natively without a synthetic static axis wrapper.
    if not (m["axis_x"] or m["steps"]):
        if m["width"] > 1:
            if len(override.get("static_axis", [])) != m["width"]:
                return f"a static_axis with {m['width']} labels is required"
        elif "static_axis" in override and len(override["static_axis"]) != 1:
            return "static_axis must contain 1 labels"
        return None
    if "static_axis" in override:
        if m["axis_x"]:
            return f"static_axis overlaps graph axis {hexa(m['axis_x'][0])}"
        if len(override["static_axis"]) != m["width"]:
            return f"static_axis must contain {m['width']} labels"
    return None


def definition_failure(
    m: Mapping[str, Any],
    axes: Mapping[str, Any],
    ovr: Mapping[str, Any] | None = None,
) -> str | None:
    """Return why a presentation-visible map cannot be rendered, or None."""
    override = {} if ovr is None else ovr
    why = emittable(m, axes, override)
    if why is not None:
        return why
    if not override.get("name") or not override.get("category"):
        return "missing presentation name/category"
    if m["dims"] == 1:
        return _check_1d_static_axis(m, override)
    if m["dims"] == 2 and m["axis_x"] and m["axis_y"]:
        static_keys = {"static_axis_x", "static_axis_y"} & set(override)
        if static_keys:
            return "static axis overlaps graph axes: " + ", ".join(sorted(static_keys))
    return None
