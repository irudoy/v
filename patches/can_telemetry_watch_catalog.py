#!/usr/bin/env python3
"""Auto-generate the Dynamic Watch RAM catalog for CAN Telemetry v3.

Harvests every watchable aligned RAM parameter on JK08A (7mfk) from:
- Custom firmware runtimes: Rolling Launch, Rotational Idle, Map Switching,
  and CAN Telemetry internal knock-margin latches.
- All named, width-bound ECU RAM meanings in ``kb/ram/*.toml`` inside the
  SH7058 safe on-chip RAM window ``0xFFFF0000..0xFFFFBFFF``.

Emits ``patches/can-telemetry-watch-catalog.json`` with parameter metadata,
conversions, addresses, and curated quick-select presets for the dashboard
and CLI tools. Presets are host-only convenience groups; the firmware has
no built-in presets and accepts any combination of up to 4 sub-groups x 7
bytes (28 bytes) on the fly via ``WATCH_SLOT`` / ``WATCH_COMMIT``.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import rolling_launch
from tools.logs import can_telemetry_schema


DEFAULT_OUTPUT = Path(__file__).with_name("can-telemetry-watch-catalog.json")
ROLLING_LAUNCH_LAYOUT = Path(__file__).with_name("rolling-launch-layout.toml")
ROTATIONAL_IDLE_LAYOUT = Path(__file__).with_name("rotational-idle-layout.toml")
MAP_SWITCHING_LAYOUT = Path(__file__).with_name("map-switching-layout.toml")
TELEMETRY_LAYOUT = Path(__file__).with_name("can-telemetry-layout.toml")
KB_RAM_DIR = ROOT / "kb" / "ram"
CANONICAL_LAYOUT = "7mfk"
CANONICAL_ROM = "JK08A"
RAM_WINDOW = (0xFFFF0000, 0xFFFFC000)
ALLOWED_WIDTHS = (1, 2, 4)
GENERATED_SLUG = re.compile(r"^[a-z]+-[a-z]+$")
TOKEN = re.compile(r"x|\d+(?:\.\d+)?|[-+*/]")


def _scale_from_kb(doc):
    scale = doc.get("scale")
    unit = doc.get("unit")
    if isinstance(scale, str) and isinstance(unit, str):
        tokens = TOKEN.findall(scale)
        if "".join(tokens) == re.sub(r"\s+", "", scale):
            text = " ".join("raw" if t == "x" else t for t in tokens) + f" {unit}"
            if doc.get("scale_level") == "candidate":
                text = f"candidate {text}"
            try:
                can_telemetry_schema.scale_terms(text)
                return text
            except ValueError:
                pass
    if doc.get("value"):
        entries = ", ".join(
            f"{item['value']} {item['name'].upper()}"
            for item in sorted(doc["value"], key=lambda item: item["value"])
            if isinstance(item.get("value"), int) and isinstance(item.get("name"), str)
        )
        if entries:
            text = f"enumeration: {entries}"
            try:
                can_telemetry_schema.scale_terms(text)
                return text
            except ValueError:
                pass
    if doc.get("bit"):
        entries = ", ".join(
            f"{item['bit']} {item['name'].upper()}"
            for item in sorted(doc["bit"], key=lambda item: item["bit"])
            if isinstance(item.get("bit"), int) and isinstance(item.get("name"), str)
        )
        if entries:
            text = f"bits: {entries}"
            try:
                can_telemetry_schema.scale_terms(text)
                return text
            except ValueError:
                pass
    return "raw count"


def _digits_for_scale(terms):
    conv = terms.get("conversion")
    if not conv:
        return 0
    factor = abs(conv["factor"])
    if factor >= 1.0:
        return 0
    if factor >= 0.1:
        return 1
    if factor >= 0.01:
        return 2
    if factor >= 0.001:
        return 3
    return 4


def _make_entry(
    *,
    name,
    label,
    address,
    width,
    signed,
    scale,
    group,
    origin,
    digits=None,
    description="",
):
    if width not in ALLOWED_WIDTHS:
        raise ValueError(f"{name}: invalid watch width {width}")
    if address % width != 0:
        raise ValueError(f"{name}: unaligned watch address 0x{address:08X} for width {width}")
    if not (RAM_WINDOW[0] <= address and address + width <= RAM_WINDOW[1]):
        raise ValueError(f"{name}: address 0x{address:08X} outside RAM window")
    terms = can_telemetry_schema.scale_terms(scale)
    if digits is None:
        digits = _digits_for_scale(terms)
    entry = {
        "name": name,
        "label": label,
        "address": f"0x{address:08X}",
        "width": width,
        "signed": signed,
        "scale": scale,
        "group": group,
        "origin": origin,
        "digits": digits,
        **terms,
    }
    if description:
        entry["description"] = " ".join(description.split())
    return entry


def _rolling_launch_entries():
    with ROLLING_LAUNCH_LAYOUT.open("rb") as handle:
        layout = tomllib.load(handle)
    ram = layout["ram"]
    state_base = ram["state_start"]
    ext_base = ram["extension_start"]
    fmt_map = {"B": (1, False), "H": (2, False), "h": (2, True), "I": (4, False)}
    state_offsets = {}
    for base, rows in (
        (state_base, rolling_launch.STATE_FIELDS["base"]),
        (ext_base, rolling_launch.STATE_FIELDS["extension"]),
    ):
        for field_name, offset, fmt in rows:
            state_offsets[field_name] = (base + offset, *fmt_map[fmt])

    specs = (
        ("rl_control_error", "RL control error", "control_error",
         "raw count; RPM error in 12.5 RPM counts or speed error in 0.1 km/h", 0,
         "Active Rolling Launch regulator error."),
        ("rl_speed_error", "RL speed error", "speed_error",
         "raw / 10 km/h", 1,
         "Vehicle speed minus Rolling Launch target speed."),
        ("rl_law_output", "RL law output", "law_output",
         "raw / 10 percent", 1,
         "Rolling Launch regulator output fraction (p or rate-limited u)."),
        ("rl_torque_fraction", "RL torque fraction", "torque_fraction",
         "raw / 10 percent", 1,
         "Rate-limited speed-hold torque fraction u."),
        ("rl_cut_fraction", "RL cut fraction", "torque_command",
         "raw / 10 percent", 1,
         "Spark cut fraction q applied to eligible ignition events."),
        ("rl_integrator", "RL integrator", "integrator",
         "raw / 160 percent", 2,
         "Integral term of the Rolling Launch speed-hold law."),
        ("rl_cut_counter", "RL cut counter", "cut_counter",
         "raw count", 0,
         "Wrapping count of Rolling Launch spark-cut requests."),
        ("rl_consumed_q_sum", "RL consumed q sum", "consumed_q_sum",
         "raw count", 0,
         "Wrapping sum of consumed spark-cut fraction q in thousandths."),
        ("rl_mode_trim", "RL mode and trim", "wire_mode_trim",
         "field 0 through 5 raw deg; bits: 6 SPEED, 7 ACTUATION_READY", 0,
         "Applied ignition trim in APC degrees with regulator and readiness flags."),
        ("rl_efficiency", "RL trim efficiency", "wire_efficiency",
         "field 0 through 9 raw / 10 percent; bits: 14 SPEED, 15 ACTUATION_READY", 1,
         "Torque efficiency e of the applied ignition trim."),
        ("rl_status", "RL status", "wire_status",
         "field 0 through 1 enumeration: 0 NONE, 1 RPM, 2 SPEED; "
         "bits: 2 VALUE_VALID, 3 AGE_OK, 4 SOURCE_READY, 5 CANCEL, 6 RELEASED, 7 ACTUATION_READY", 0,
         "Rolling Launch regulator kind, speed-gate checks, and accepted button flags."),
        ("rl_speed_sample", "RL speed sample", "speed_sample",
         "raw / 10 km/h", 1,
         "Vehicle speed read by Rolling Launch on its last pass."),
        ("rl_rpm_sample", "RL RPM sample", "rpm_sample_native",
         "raw * 12.5 rpm", 0,
         "Engine speed read by Rolling Launch on its last pass."),
        ("rl_selected_target", "RL target", "selected_target",
         "raw count", 0,
         "Latched Rolling Launch target (12.5 RPM counts or 0.1 km/h)."),
        ("rl_stock_timing", "RL stock timing", "stock_command",
         "110 - raw degBTDC", 0,
         "Stock APC ignition command before Rolling Launch trim."),
        ("rl_effective_timing", "RL effective timing", "effective_command",
         "110 - raw degBTDC", 0,
         "Effective APC ignition command after Rolling Launch trim and floor."),
        ("rl_accepted_button", "RL accepted button", "accepted_button",
         "enumeration: 2 CANCEL, 8 SET, 32 RELEASED", 0,
         "Debounced ASCD button code seen by Rolling Launch."),
        ("rl_speed_age", "RL speed age", "speed_age",
         "raw * 10.24 ms", 0,
         "Receive age of vehicle-speed frame 0x284 seen by Rolling Launch."),
        ("rl_run_ticks", "RL run ticks", "run_ticks",
         "raw * 10.24 ms", 0,
         "Duration of the current Rolling Launch ACTIVE hold."),
    )
    entries = []
    for name, label, state_key, scale, digits, desc in specs:
        addr, width, signed = state_offsets[state_key]
        entries.append(
            _make_entry(
                name=name,
                label=label,
                address=addr,
                width=width,
                signed=signed,
                scale=scale,
                group="Rolling Launch",
                origin="runtime_state",
                digits=digits,
                description=desc,
            )
        )
    return entries


def _rotational_idle_entries():
    with ROTATIONAL_IDLE_LAYOUT.open("rb") as handle:
        layout = tomllib.load(handle)
    base = layout["ram"]["active_start"]
    specs = (
        ("ri_phase", "RI phase", base + 0x00, 1, False,
         "enumeration: 0 IDLE, 1 ACTIVE, 2 EXITING", 0,
         "Rotational Idle state machine phase."),
        ("ri_abort_reason", "RI abort reason", base + 0x01, 1, False,
         "raw count", 0,
         "Rotational Idle gate/abort reason code."),
        ("ri_flags", "RI flags", base + 0x02, 1, False,
         "raw count", 0,
         "Rotational Idle status flags."),
        ("ri_slot", "RI active slot", base + 0x03, 1, False,
         "raw count", 0,
         "Map slot index read by Rotational Idle."),
        ("ri_cut_q", "RI cut fraction q", base + 0x04, 2, False,
         "raw / 10 percent", 1,
         "Rotational Idle cylinder fuel-cut fraction q."),
        ("ri_air_cmd", "RI air command", base + 0x0A, 2, False,
         "raw count", 0,
         "Rotational Idle additional ISC air command."),
        ("ri_total_cuts", "RI total cuts", base + 0x28, 2, False,
         "raw count", 0,
         "Cumulative Rotational Idle fuel-cut event counter."),
    )
    return [
        _make_entry(
            name=name, label=label, address=addr, width=width, signed=signed,
            scale=scale, group="Rotational Idle", origin="runtime_state",
            digits=digits, description=desc,
        )
        for name, label, addr, width, signed, scale, digits, desc in specs
    ]


def _map_switching_and_telemetry_entries():
    with TELEMETRY_LAYOUT.open("rb") as handle:
        telem = tomllib.load(handle)
    state = telem["ram"]["state_start"]
    specs = (
        ("ms_eeprom_phase", "EEPROM phase", 0xFFFF6020, 1, False,
         "enumeration: 0 IDLE, 1 PRE_WIP, 2 WAIT_INVAL, 3 WAIT_BODY, 4 WAIT_COMMIT, 5 QUARANTINE", 0,
         "Map Switching / Telemetry autostart EEPROM writer phase."),
        ("ms_eeprom_active_page", "EEPROM active page", 0xFFFF6021, 1, False,
         "raw count", 0,
         "Active ping-pong EEPROM page (0=Page A, 1=Page B, 255=None)."),
        ("ms_eeprom_committed_state", "EEPROM committed state", 0xFFFF6022, 1, False,
         "raw count", 0,
         "Committed slot (low nibble) and telemetry autostart flag (bit 7)."),
        ("ms_eeprom_last_error", "EEPROM last error", 0xFFFF602F, 1, False,
         "raw count", 0,
         "Last EEPROM persistence error code."),
        ("ms_eeprom_write_count", "EEPROM write count", 0xFFFF6034, 4, False,
         "raw count", 0,
         "Number of completed EEPROM persistence writes since boot."),
        ("knock_margin_min_ch3_raw", "Knock margin ch 3", state + 0x14, 2, True,
         "raw count", 0,
         "Evaluator channel 3 knock margin latch (idle 32767 when threshold row is 0xFFFF)."),
        ("knock_margin_min_ch5_raw", "Knock margin ch 5", state + 0x18, 2, True,
         "raw count", 0,
         "Evaluator channel 5 knock margin latch (idle 32767 when threshold row is 0xFFFF)."),
    )
    return [
        _make_entry(
            name=name, label=label, address=addr, width=width, signed=signed,
            scale=scale, group="Runtime Diagnostics", origin="runtime_state",
            digits=digits, description=desc,
        )
        for name, label, addr, width, signed, scale, digits, desc in specs
    ]


def _group_for_kb_ram(slug, doc):
    block = str(doc.get("block", "")).lower()
    if "knock" in slug or "knock" in block:
        return "Knock"
    if "cvtc" in slug or "cam" in slug or "vvel" in slug or "cvtc" in block:
        return "CVTC"
    if "afr" in slug or "af_" in slug or "ltft" in slug or "stft" in slug or "fuel" in slug or "inject" in slug or "bfs" in slug:
        return "Fuel"
    if "ign" in slug or "timing" in slug or "dwell" in slug or "spark" in slug or "apc" in slug:
        return "Ignition"
    if "tps" in slug or "app" in slug or "throttle" in slug or "pedal" in slug or "idle" in slug or "isc" in slug:
        return "Throttle & Idle"
    if "maf" in slug or "air" in slug or "load" in slug or "flow" in slug:
        return "Air & Load"
    if "temp" in slug or "coolant" in slug or "iat" in slug or "oil" in slug or "batt" in slug or "volt" in slug:
        return "Temperatures & Supply"
    if "torque" in slug or "tcm" in slug or "trans" in slug or "shift" in slug or "gear" in slug:
        return "Torque & Transmission"
    if "can_" in slug or "hcan" in slug or "speed" in slug or "ascd" in slug:
        return "CAN & Vehicle"
    return "ECU RAM"


def _kb_ram_entries(existing_names, existing_addresses):
    entries = []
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
            _make_entry(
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
        existing_names.add(slug)
        existing_addresses.add((address, width))
    return entries


def _presets(available_names):
    candidates = (
        {
            "id": "rl_regulator",
            "label": "Rolling Launch Regulator",
            "divider": 1,
            "slots": [
                "rl_control_error",
                "rl_law_output",
                "rl_cut_fraction",
                "rl_cut_counter",
                "rl_mode_trim",
                "rl_status",
                "rl_efficiency",
                "rl_consumed_q_sum",
            ],
        },
        {
            "id": "rl_inputs",
            "label": "Rolling Launch Inputs & Timing",
            "divider": 1,
            "slots": [
                "rl_speed_sample",
                "rl_rpm_sample",
                "rl_selected_target",
                "rl_stock_timing",
                "rl_effective_timing",
                "rl_accepted_button",
                "rl_speed_age",
                "ignition_dwell_angle",
            ],
        },
        {
            "id": "rotational_idle",
            "label": "Rotational Idle Debug",
            "divider": 1,
            "slots": [
                "ri_phase",
                "ri_abort_reason",
                "ri_flags",
                "ri_slot",
                "ri_cut_q",
                "ri_air_cmd",
                "ri_total_cuts",
            ],
        },
        {
            "id": "ltft_learning",
            "label": "LTFT Learning & Trim Terms",
            "divider": 2,
            "slots": [
                "ltft_learned_b1",
                "ltft_learned_b2",
                "ltft_adjustment_b1",
                "ltft_adjustment_b2",
                "fuel_learning_permit_a",
                "fuel_learning_permit_b",
                "ltft_publication_neutral_control",
            ],
        },
        {
            "id": "throttle_pedal_sensors",
            "label": "Dual-TB & Pedal Sensors",
            "divider": 1,
            "slots": [
                "app1",
                "app2",
                "tps_b1",
                "tps_b2",
                "secondary_tps_b1",
                "secondary_tps_b2",
                "throttle_target_channel_1",
            ],
        },
        {
            "id": "eeprom_persistence",
            "label": "EEPROM Persistence Debug",
            "divider": 4,
            "slots": [
                "ms_eeprom_phase",
                "ms_eeprom_active_page",
                "ms_eeprom_committed_state",
                "ms_eeprom_last_error",
                "ms_eeprom_write_count",
            ],
        },
    )
    presets = []
    for item in candidates:
        slots = [name for name in item["slots"] if name in available_names]
        if slots:
            presets.append({
                "id": item["id"],
                "label": item["label"],
                "divider": item["divider"],
                "slots": slots,
            })
    return presets


def build_catalog():
    """Build the complete JSON-serializable Dynamic Watch catalog for JK08A."""
    entries = []
    entries.extend(_rolling_launch_entries())
    entries.extend(_rotational_idle_entries())
    entries.extend(_map_switching_and_telemetry_entries())
    existing_names = {entry["name"] for entry in entries}
    existing_addresses = {(int(entry["address"], 16), entry["width"]) for entry in entries}
    entries.extend(_kb_ram_entries(existing_names, existing_addresses))
    entries.sort(key=lambda item: (item["group"], item["label"].lower(), item["name"]))
    available = {entry["name"] for entry in entries}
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


def render_catalog():
    return json.dumps(build_catalog(), indent=2, sort_keys=True) + "\n"


def main():
    DEFAULT_OUTPUT.write_text(render_catalog(), encoding="utf-8")
    catalog = build_catalog()
    print(
        f"watch_catalog={DEFAULT_OUTPUT.name} "
        f"parameters={len(catalog['parameters'])} "
        f"presets={len(catalog['presets'])}"
    )


if __name__ == "__main__":
    main()
