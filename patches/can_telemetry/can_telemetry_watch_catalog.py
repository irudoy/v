"""Auto-generate the Dynamic Watch RAM catalog for CAN Telemetry v3.

Harvests every watchable aligned RAM parameter on JK08A (7mfk) from:
- Custom firmware runtimes: Launch Control, Rotational Idle, Map Switching,
  and CAN Telemetry internal knock-margin latches.
- All named, width-bound ECU RAM meanings in ``kb/ram/*.toml`` inside the
  SH7058 safe on-chip RAM window ``0xFFFF0000..0xFFFFBFFF``.

Emits ``defs/telemetry/can-telemetry-watch-catalog.json`` with parameter metadata,
conversions, addresses, and curated quick-select presets for the dashboard
and CLI tools. Presets are host-only convenience groups; the firmware has
no built-in presets and accepts any combination of up to 4 sub-groups x 7
bytes (28 bytes) on the fly via ``WATCH_SLOT`` / ``WATCH_COMMIT``.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches.can_telemetry._can_telemetry_watch_entries import (  # noqa: E402
    ALLOWED_WIDTHS,
    LAUNCH_CONTROL_LAYOUT,
    RAM_WINDOW,
    ROTATIONAL_IDLE_LAYOUT,
    TELEMETRY_LAYOUT,
    WatchEntrySpec,
    launch_control_entries,
    make_entry,
    map_switching_and_telemetry_entries,
    rotational_idle_entries,
    stock_idle_and_tcm_entries,
)
from tools.protocols import can_telemetry_schema  # noqa: E402

__all__ = [
    "ALLOWED_WIDTHS",
    "CANONICAL_LAYOUT",
    "CANONICAL_ROM",
    "DEFAULT_OUTPUT",
    "KB_RAM_DIR",
    "LAUNCH_CONTROL_LAYOUT",
    "MAP_SWITCHING_LAYOUT",
    "RAM_WINDOW",
    "ROTATIONAL_IDLE_LAYOUT",
    "TELEMETRY_LAYOUT",
    "build_catalog",
    "main",
    "render_catalog",
]

DEFAULT_OUTPUT = ROOT / "defs" / "telemetry" / "can-telemetry-watch-catalog.json"
MAP_SWITCHING_LAYOUT = (
    Path(__file__).resolve().parents[1] / "map_switching" / "map-switching-layout.toml"
)
KB_RAM_DIR = ROOT / "kb" / "ram"
CANONICAL_LAYOUT = "7mfk"
CANONICAL_ROM = "JK08A"
GENERATED_SLUG = re.compile(r"^[a-z]+-[a-z]+$")
TOKEN = re.compile(r"x|\d+(?:\.\d+)?|[-+*/]")

_KB_GROUP_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("Knock", ("knock",), ("knock",)),
    ("CVTC", ("cvtc", "cam", "vvel"), ("cvtc",)),
    ("Fuel", ("afr", "af_", "ltft", "stft", "fuel", "inject", "bfs"), ()),
    ("Ignition", ("ign", "timing", "dwell", "spark", "apc"), ()),
    ("Throttle & Idle", ("tps", "app", "throttle", "pedal", "idle", "isc"), ()),
    ("Air & Load", ("maf", "air", "load", "flow"), ()),
    ("Temperatures & Supply", ("temp", "coolant", "iat", "oil", "batt", "volt"), ()),
    ("Torque & Transmission", ("torque", "tcm", "trans", "shift", "gear"), ()),
    ("CAN & Vehicle", ("can_", "hcan", "speed", "ascd"), ()),
)


@dataclass(frozen=True)
class _PresetSpec:
    id: str
    label: str
    divider: int
    slots: tuple[str, ...]


_PRESET_CANDIDATES: tuple[_PresetSpec, ...] = (
    _PresetSpec(
        id="lc_regulator",
        label="Launch Control Regulator",
        divider=1,
        slots=(
            "lc_control_error",
            "lc_law_output",
            "lc_cut_fraction",
            "lc_mode_trim",
        ),
    ),
    _PresetSpec(
        id="lc_actuation",
        label="Launch Control Actuation & Q-Sum",
        divider=1,
        slots=(
            "lc_consumed_q_sum",
            "lc_control_error",
            "lc_cut_counter",
            "lc_cut_fraction",
            "lc_efficiency",
            "lc_law_output",
            "lc_mode_trim",
        ),
    ),
    _PresetSpec(
        id="lc_inputs",
        label="Launch Control Inputs & Timing",
        divider=1,
        slots=(
            "lc_selected_target",
            "lc_status",
            "lc_stock_timing",
            "lc_effective_timing",
            "ignition_dwell_angle",
            "lc_speed_age",
        ),
    ),
    _PresetSpec(
        id="lc_live_adjust",
        label="Launch Control Live RPM Adjust",
        divider=1,
        slots=(
            "lc_tach_display_rpm",
            "lc_tach_display_timer",
            "lc_live_rpm_offset_2",
            "lc_adjust_status",
        ),
    ),
    _PresetSpec(
        id="rotational_idle",
        label="Rotational Idle Debug",
        divider=1,
        slots=(
            "ri_phase",
            "ri_abort_reason",
            "ri_flags",
            "ri_slot",
            "ri_cut_q",
            "ri_suppress_trims",
            "ri_air_cmd",
            "ri_rpm_error",
            "ri_integrator",
        ),
    ),
    _PresetSpec(
        id="rotational_idle_isc",
        label="Rotational Idle & ISC Freeze",
        divider=1,
        slots=(
            "ri_phase",
            "ri_cut_q",
            "ri_suppress_trims",
            "ri_air_cmd",
            "isc_live_feedback",
            "isc_underspeed_latch",
            "isc_learned_offset",
            "idle_opening_area_raw",
            "tcm_174_current_gear",
        ),
    ),
    _PresetSpec(
        id="ltft_learning",
        label="LTFT Learning & Trim Terms",
        divider=2,
        slots=(
            "ltft_learned_b1",
            "ltft_learned_b2",
            "ltft_adjustment_b1",
            "ltft_adjustment_b2",
            "fuel_learning_permit_a",
            "fuel_learning_permit_b",
            "ltft_publication_neutral_control",
        ),
    ),
    _PresetSpec(
        id="throttle_pedal_sensors",
        label="Dual-TB & Pedal Sensors",
        divider=1,
        slots=(
            "app1",
            "app2",
            "tps_b1",
            "tps_b2",
            "secondary_tps_b1",
            "secondary_tps_b2",
            "throttle_target_channel_1",
        ),
    ),
    _PresetSpec(
        id="eeprom_persistence",
        label="EEPROM Persistence Debug",
        divider=4,
        slots=(
            "ms_eeprom_phase",
            "ms_eeprom_active_page",
            "ms_eeprom_committed_state",
            "ms_eeprom_last_error",
            "ms_eeprom_write_count",
        ),
    ),
)


def _validated_scale(text: str) -> str | None:
    try:
        can_telemetry_schema.scale_terms(text)
    except ValueError:
        return None
    else:
        return text


def _linear_scale_from_kb(doc: Mapping[str, object]) -> str | None:
    scale = doc.get("scale")
    unit = doc.get("unit")
    if not (isinstance(scale, str) and isinstance(unit, str)):
        return None
    tokens = TOKEN.findall(scale)
    if "".join(tokens) != re.sub(r"\s+", "", scale):
        return None
    text = " ".join("raw" if t == "x" else t for t in tokens) + f" {unit}"
    if doc.get("scale_level") == "candidate":
        text = f"candidate {text}"
    return _validated_scale(text)


def _named_scale_from_kb(
    doc: Mapping[str, object],
    *,
    field_key: str,
    prefix: str,
) -> str | None:
    raw_items = doc.get(field_key)
    if not isinstance(raw_items, list) or not raw_items:
        return None
    pairs = [
        (item[field_key], item["name"])
        for item in raw_items
        if isinstance(item, Mapping)
        and isinstance(item.get(field_key), int)
        and isinstance(item.get("name"), str)
    ]
    if not pairs:
        return None
    pairs.sort(key=lambda pair: pair[0])
    entries = ", ".join(f"{value} {name.upper()}" for value, name in pairs)
    return _validated_scale(f"{prefix}: {entries}")


def _scale_from_kb(doc: Mapping[str, object]) -> str:
    return (
        _linear_scale_from_kb(doc)
        or _named_scale_from_kb(doc, field_key="value", prefix="enumeration")
        or _named_scale_from_kb(doc, field_key="bit", prefix="bits")
        or "raw count"
    )


def _group_for_kb_ram(slug: str, doc: Mapping[str, object]) -> str:
    block = str(doc.get("block", "")).lower()
    for group_name, slug_tokens, block_tokens in _KB_GROUP_RULES:
        if any(token in slug for token in slug_tokens) or any(
            token in block for token in block_tokens
        ):
            return group_name
    return "ECU RAM"


def _kb_ram_entries(
    existing_names: set[str],
    existing_addresses: set[tuple[int, int]],
) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for path in sorted(KB_RAM_DIR.glob("*.toml")):
        slug = path.stem
        if GENERATED_SLUG.fullmatch(slug):
            continue
        with path.open("rb") as handle:
            doc = tomllib.load(handle)
        if doc.get("retired"):
            continue
        sym = next(
            (row for row in doc.get("symbol", ()) if row.get("layout") == CANONICAL_LAYOUT),
            None,
        )
        if sym is None:
            continue
        address = int(sym["address"], 16)
        bits = sym.get("width", doc.get("width"))
        if not isinstance(bits, int) or bits not in (8, 16, 32):
            continue
        width = bits // 8
        if address % width != 0:
            continue
        if not (RAM_WINDOW[0] <= address and address + width <= RAM_WINDOW[1]):
            continue
        if slug in existing_names or (address, width) in existing_addresses:
            continue
        signed = bool(sym.get("signed", doc.get("signed", False)))
        scale = _scale_from_kb(doc)
        label = doc.get("title") or slug.replace("_", " ").capitalize()
        desc = doc.get("summary") or ""
        entries.append(
            make_entry(
                WatchEntrySpec(
                    name=slug,
                    label=label,
                    address=address,
                    width=width,
                    signed=signed,
                    scale=scale,
                    group=_group_for_kb_ram(slug, doc),
                    origin="ecu_ram",
                    description=desc,
                )
            )
        )
        existing_names.add(slug)
        existing_addresses.add((address, width))
    return entries


def _presets(available_names: AbstractSet[str]) -> list[dict[str, object]]:
    presets: list[dict[str, object]] = []
    for item in _PRESET_CANDIDATES:
        slots = [name for name in item.slots if name in available_names]
        if slots:
            presets.append(
                {
                    "id": item.id,
                    "label": item.label,
                    "divider": item.divider,
                    "slots": slots,
                }
            )
    return presets


def build_catalog() -> dict[str, object]:
    """Build the complete JSON-serializable Dynamic Watch catalog for JK08A."""
    entries: list[dict[str, object]] = []
    entries.extend(launch_control_entries())
    entries.extend(rotational_idle_entries())
    entries.extend(map_switching_and_telemetry_entries())
    entries.extend(stock_idle_and_tcm_entries())
    existing_names = {str(entry["name"]) for entry in entries}
    existing_addresses = {
        (int(str(entry["address"]), 16), int(str(entry["width"]))) for entry in entries
    }
    entries.extend(_kb_ram_entries(existing_names, existing_addresses))
    entries.sort(
        key=lambda item: (str(item["group"]), str(item["label"]).lower(), str(item["name"]))
    )
    available = {str(entry["name"]) for entry in entries}
    return {
        "schema_version": can_telemetry_schema.SCHEMA_VERSION,
        "protocol_version": can_telemetry_schema.PROTOCOL_VERSION,
        "rom": CANONICAL_ROM,
        "layout": CANONICAL_LAYOUT,
        "ram_window": {
            "start": f"0x{RAM_WINDOW[0]:08X}",
            "end": f"0x{RAM_WINDOW[1]:08X}",
        },
        "max_groups": can_telemetry_schema.WATCH_MAX_GROUPS,
        "max_bytes_per_group": can_telemetry_schema.WATCH_MAX_BYTES_PER_GROUP,
        "allowed_dividers": list(can_telemetry_schema.WATCH_ALLOWED_DIVIDERS),
        "presets": _presets(available),
        "parameters": entries,
    }


def render_catalog() -> str:
    return json.dumps(build_catalog(), indent=2, sort_keys=True) + "\n"


def main() -> None:
    DEFAULT_OUTPUT.write_text(render_catalog(), encoding="utf-8")
    catalog = build_catalog()
    parameters = catalog["parameters"]
    presets = catalog["presets"]
    param_count = len(parameters) if isinstance(parameters, list) else 0
    preset_count = len(presets) if isinstance(presets, list) else 0
    print(f"watch_catalog={DEFAULT_OUTPUT.name} parameters={param_count} presets={preset_count}")


if __name__ == "__main__":
    main()
