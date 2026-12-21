#!/usr/bin/env python3
"""Auto-generate the Dynamic Watch RAM catalog for CAN Telemetry v3.

Harvests every watchable aligned RAM parameter on JK08A (7mfk) from:
- Custom firmware runtimes: Launch Control, Rotational Idle, Map Switching,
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

from patches import launch_control
from patches import rotational_idle
from tools.logs import can_telemetry_schema


DEFAULT_OUTPUT = Path(__file__).with_name("can-telemetry-watch-catalog.json")
LAUNCH_CONTROL_LAYOUT = Path(__file__).with_name("launch-control-layout.toml")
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


def _launch_control_entries():
    with LAUNCH_CONTROL_LAYOUT.open("rb") as handle:
        layout = tomllib.load(handle)
    ram = layout["ram"]
    state_base = ram["state_start"]
    ext_base = ram["extension_start"]
    adj_base = ram["live_adjust_start"]
    fmt_map = {"B": (1, False), "H": (2, False), "h": (2, True), "I": (4, False)}
    state_offsets = {}
    for base, rows in (
        (state_base, launch_control.STATE_FIELDS["base"]),
        (ext_base, launch_control.STATE_FIELDS["extension"]),
        (adj_base, launch_control.STATE_FIELDS["live_adjust"]),
    ):
        for field_name, offset, fmt in rows:
            state_offsets[field_name] = (base + offset, *fmt_map[fmt])

    specs = (
        (
            "lc_branch",
            "LC branch",
            "branch",
            "enumeration: 0 NONE, 1 STATIONARY, 2 ROLLING",
            0,
            "Active Launch Control branch.",
        ),
        (
            "lc_control_error",
            "LC control error",
            "control_error",
            "raw count; RPM error in 12.5 RPM counts or speed error in 0.1 km/h",
            0,
            "Active Launch Control regulator error.",
        ),
        (
            "lc_speed_error",
            "LC speed error",
            "speed_error",
            "raw / 10 km/h",
            1,
            "Vehicle speed minus Rolling Launch target speed.",
        ),
        (
            "lc_law_output",
            "LC law output",
            "law_output",
            "raw / 10 percent",
            1,
            "Launch Control regulator output fraction (p or rate-limited u).",
        ),
        (
            "lc_torque_fraction",
            "LC torque fraction",
            "torque_fraction",
            "raw / 10 percent",
            1,
            "Rate-limited Rolling Launch torque fraction u.",
        ),
        (
            "lc_cut_fraction",
            "LC cut fraction",
            "cut_fraction",
            "raw / 10 percent",
            1,
            "Spark cut fraction q applied to eligible ignition events.",
        ),
        (
            "lc_integrator",
            "LC integrator",
            "integrator",
            "raw / 160 percent",
            2,
            "Non-positive integral term of the Rolling Launch speed-hold law (I <= 0).",
        ),
        (
            "lc_target_rpm",
            "LC target RPM",
            "target_rpm_native",
            "raw * 12.5 rpm",
            0,
            "Latched Stationary Launch target RPM (map base plus live RAM offset).",
        ),
        (
            "lc_active_max_trim",
            "LC active max trim",
            "active_max_trim",
            "raw deg",
            0,
            "Active ignition retard allowance (0 below Stationary approach band).",
        ),
        (
            "lc_cut_counter",
            "LC cut counter",
            "cut_counter",
            "raw count",
            0,
            "Wrapping count of Launch Control spark-cut requests.",
        ),
        (
            "lc_consumed_q_sum",
            "LC consumed q sum",
            "consumed_q_sum",
            "raw count",
            0,
            "Wrapping sum of consumed spark-cut fraction q in thousandths.",
        ),
        (
            "lc_mode_trim",
            "LC mode and trim",
            "wire_mode_trim",
            "field 0 through 5 raw deg; bits: 6 ROLLING, 7 ACTUATION_READY",
            0,
            "Applied ignition trim in APC degrees with branch and readiness flags.",
        ),
        (
            "lc_efficiency",
            "LC trim efficiency",
            "wire_efficiency",
            "field 0 through 9 raw / 10 percent; bits: 14 ROLLING, 15 ACTUATION_READY",
            1,
            "Torque efficiency e of the applied ignition trim.",
        ),
        (
            "lc_status",
            "LC status",
            "wire_status",
            "field 0 through 1 enumeration: 0 NONE, 1 STATIONARY, 2 ROLLING; "
            "bits: 2 VALUE_VALID, 3 AGE_OK, 4 SOURCE_READY, 5 CANCEL, 6 RELEASED, 7 ACTUATION_READY",
            0,
            "Launch Control branch, speed-gate checks, and accepted button flags.",
        ),
        (
            "lc_speed_sample",
            "LC speed sample",
            "speed_sample",
            "raw / 10 km/h",
            1,
            "Vehicle speed read by Launch Control on its last pass.",
        ),
        (
            "lc_rpm_sample",
            "LC RPM sample",
            "rpm_sample_native",
            "raw * 12.5 rpm",
            0,
            "Engine speed read by Launch Control on its last pass.",
        ),
        (
            "lc_selected_target",
            "LC target",
            "selected_target",
            "raw count",
            0,
            "Latched Launch Control target (12.5 RPM counts or 0.1 km/h).",
        ),
        (
            "lc_stock_timing",
            "LC stock timing",
            "stock_command",
            "110 - raw degBTDC",
            0,
            "Stock APC ignition command before Launch Control trim.",
        ),
        (
            "lc_effective_timing",
            "LC effective timing",
            "effective_command",
            "110 - raw degBTDC",
            0,
            "Effective APC ignition command after Launch Control trim and floor.",
        ),
        (
            "lc_accepted_button",
            "LC accepted button",
            "accepted_button",
            "enumeration: 2 CANCEL, 8 SET, 16 RES, 32 RELEASED",
            0,
            "Debounced ASCD button code seen by Launch Control.",
        ),
        (
            "lc_speed_age",
            "LC speed age",
            "speed_age",
            "raw * 10.24 ms",
            0,
            "Receive age of vehicle-speed frame 0x284 seen by Launch Control.",
        ),
        (
            "lc_run_ticks",
            "LC run ticks",
            "run_ticks",
            "raw * 10.24 ms",
            0,
            "Duration of the current Launch Control ACTIVE hold.",
        ),
        (
            "lc_live_rpm_offset_1",
            "LC Map 1 RPM offset",
            "live_rpm_offset_1",
            "raw * 12.5 rpm",
            0,
            "Live RAM Stationary Launch RPM offset for Map 1.",
        ),
        (
            "lc_live_rpm_offset_2",
            "LC Map 2 RPM offset",
            "live_rpm_offset_2",
            "raw * 12.5 rpm",
            0,
            "Live RAM Stationary Launch RPM offset for Map 2.",
        ),
        (
            "lc_live_rpm_offset_3",
            "LC Map 3 RPM offset",
            "live_rpm_offset_3",
            "raw * 12.5 rpm",
            0,
            "Live RAM Stationary Launch RPM offset for Map 3.",
        ),
        (
            "lc_live_rpm_offset_4",
            "LC Map 4 RPM offset",
            "live_rpm_offset_4",
            "raw * 12.5 rpm",
            0,
            "Live RAM Stationary Launch RPM offset for Map 4.",
        ),
        (
            "lc_live_rpm_offset_5",
            "LC Map 5 RPM offset",
            "live_rpm_offset_5",
            "raw * 12.5 rpm",
            0,
            "Live RAM Stationary Launch RPM offset for Map 5.",
        ),
        (
            "lc_tach_display_timer",
            "LC tach display timer",
            "tach_display_timer",
            "raw * 10.24 ms",
            0,
            "Remaining tachometer live-RPM display countdown (0..195 ticks).",
        ),
        (
            "lc_tach_display_rpm",
            "LC tach display RPM",
            "tach_display_rpm_native",
            "raw * 12.5 rpm",
            0,
            "Stationary Launch target RPM currently shown on the tachometer.",
        ),
        (
            "lc_adjust_status",
            "LC live adjust status",
            "adjust_status",
            "bits: 0 PERMITTED, 1 TACH_ACTIVE, 2 BRAKE, 3 STATIONARY, 4 ACCEL, 5 CLAMP_MIN, 6 CLAMP_MAX",
            0,
            "Live Stationary RPM adjustment permission and clamp status flags.",
        ),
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
                group="Launch Control",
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
    phase_scale = "enumeration: " + ", ".join(
        f"{int(member)} {member.name}" for member in rotational_idle.Phase
    )
    abort_scale = "enumeration: " + ", ".join(
        f"{int(member)} {member.name}" for member in rotational_idle.AbortReason
    )
    specs = (
        (
            "ri_phase",
            "RI phase",
            base + 0x00,
            1,
            False,
            phase_scale,
            0,
            "Rotational Idle state machine phase.",
        ),
        (
            "ri_abort_reason",
            "RI abort reason",
            base + 0x01,
            1,
            False,
            abort_scale,
            0,
            "Rotational Idle gate/abort reason code.",
        ),
        (
            "ri_flags",
            "RI flags",
            base + 0x02,
            1,
            False,
            "bits: 0 ACTIVE_ACTUATING, 2 PN_OK, 3 STATIONARY_OK, 4 BUTTON_HELD, "
            "5 ATTEMPT_FAILED, 6 MISFIRE_OWNED, 7 CONFIG_VALID",
            0,
            "Rotational Idle status flags.",
        ),
        (
            "ri_slot",
            "RI active slot",
            base + 0x03,
            1,
            False,
            "raw + 1; 0 through 4 select Maps 1 through 5",
            0,
            "Map slot index read by Rotational Idle (0..4 -> Map 1..5).",
        ),
        (
            "ri_cut_enable",
            "RI cut enable",
            base + 0x04,
            1,
            False,
            "enumeration: 0 OFF, 1 ON",
            0,
            "Rotational Idle cylinder fuel-cut master enable flag.",
        ),
        (
            "ri_cut_q",
            "RI cut fraction q",
            base + 0x05,
            1,
            False,
            "raw * 100 / 256 percent",
            1,
            "Rotational Idle cylinder fuel-cut fraction q (0..255).",
        ),
        (
            "ri_suppress_trims",
            "RI suppress trims",
            base + 0x07,
            1,
            False,
            "enumeration: 0 OFF, 1 ON",
            0,
            "Rotational Idle trim/learning/ISC freeze gate (STFT, LTFT, IAVL, ISC).",
        ),
        (
            "ri_ign_cmd",
            "RI ignition command",
            base + 0x09,
            1,
            False,
            "110 - raw degBTDC",
            0,
            "Rotational Idle fixed ignition command (110 - raw deg BTDC).",
        ),
        (
            "ri_air_cmd",
            "RI air command",
            base + 0x0A,
            2,
            False,
            "raw count",
            0,
            "Rotational Idle additional ISC air command.",
        ),
        (
            "ri_target_rpm",
            "RI target RPM",
            base + 0x0C,
            2,
            False,
            "raw * 12.5 rpm",
            0,
            "Rotational Idle slot target engine speed.",
        ),
        (
            "ri_rpm_error",
            "RI RPM error",
            base + 0x0E,
            2,
            True,
            "raw * 12.5 rpm",
            1,
            "Rotational Idle engine speed error (actual - target; positive raises q).",
        ),
        (
            "ri_integrator",
            "RI PI integrator",
            base + 0x10,
            4,
            True,
            "raw * 100 / 65536 percent",
            1,
            "Rotational Idle Q8 PI cut-fraction integrator term.",
        ),
        (
            "ri_total_events",
            "RI total events",
            base + 0x26,
            2,
            False,
            "raw count",
            0,
            "Cumulative Rotational Idle injection event counter.",
        ),
        (
            "ri_total_cuts",
            "RI total cuts",
            base + 0x28,
            2,
            False,
            "raw count",
            0,
            "Cumulative Rotational Idle fuel-cut event counter.",
        ),
    )
    return [
        _make_entry(
            name=name,
            label=label,
            address=addr,
            width=width,
            signed=signed,
            scale=scale,
            group="Rotational Idle",
            origin="runtime_state",
            digits=digits,
            description=desc,
        )
        for name, label, addr, width, signed, scale, digits, desc in specs
    ]


def _stock_idle_and_tcm_entries():
    specs = (
        (
            "isc_live_feedback",
            "ISC live feedback",
            0xFFFF1230,
            2,
            True,
            "raw count",
            "Throttle & Idle",
            0,
            "Live idle speed control closed-loop feedback term.",
        ),
        (
            "isc_underspeed_latch",
            "ISC underspeed latch",
            0xFFFF13F7,
            1,
            False,
            "raw count",
            "Throttle & Idle",
            0,
            "Idle speed control underspeed latch state.",
        ),
        (
            "isc_learned_offset",
            "ISC learned offset",
            0xFFFF4960,
            2,
            True,
            "raw count",
            "Throttle & Idle",
            0,
            "Learned closed-loop idle speed control offset (0x00044408 / 0x00043E62).",
        ),
        (
            "idle_air_target_raw",
            "Idle air target",
            0xFFFF122A,
            2,
            False,
            "raw count",
            "Throttle & Idle",
            0,
            "Idle air target input term prior to opening-area scaling.",
        ),
        (
            "idle_opening_area_raw",
            "Idle opening area",
            0xFFFF133E,
            2,
            False,
            "raw count",
            "Throttle & Idle",
            0,
            "Saturated idle throttle opening-area upper bound.",
        ),
        (
            "tcm_174_target_gear",
            "TCM 0x174 target gear",
            0xFFFF266A,
            1,
            False,
            "raw count",
            "Torque & Transmission",
            0,
            "Transmission target gear decoded from CAN 0x174.",
        ),
        (
            "tcm_174_current_gear",
            "TCM 0x174 current gear",
            0xFFFF27DE,
            1,
            False,
            "raw count",
            "Torque & Transmission",
            0,
            "Transmission current gear decoded from CAN 0x174.",
        ),
    )
    return [
        _make_entry(
            name=name,
            label=label,
            address=addr,
            width=width,
            signed=signed,
            scale=scale,
            group=group,
            origin="ecu_ram",
            digits=digits,
            description=desc,
        )
        for name, label, addr, width, signed, scale, group, digits, desc in specs
    ]


def _map_switching_and_telemetry_entries():
    with TELEMETRY_LAYOUT.open("rb") as handle:
        telem = tomllib.load(handle)
    state = telem["ram"]["state_start"]
    specs = (
        (
            "ms_eeprom_phase",
            "EEPROM phase",
            0xFFFF6020,
            1,
            False,
            "enumeration: 0 IDLE, 1 PRE_WIP, 2 WAIT_INVAL, 3 WAIT_BODY, 4 WAIT_COMMIT, 5 QUARANTINE",
            0,
            "Map Switching / Telemetry autostart EEPROM writer phase.",
        ),
        (
            "ms_eeprom_active_page",
            "EEPROM active page",
            0xFFFF6021,
            1,
            False,
            "raw count",
            0,
            "Active ping-pong EEPROM page (0=Page A, 1=Page B, 255=None).",
        ),
        (
            "ms_eeprom_committed_state",
            "EEPROM committed state",
            0xFFFF6022,
            1,
            False,
            "raw count",
            0,
            "Committed slot (low nibble) and telemetry autostart flag (bit 7).",
        ),
        (
            "ms_eeprom_last_error",
            "EEPROM last error",
            0xFFFF602F,
            1,
            False,
            "raw count",
            0,
            "Last EEPROM persistence error code.",
        ),
        (
            "ms_eeprom_write_count",
            "EEPROM write count",
            0xFFFF6034,
            4,
            False,
            "raw count",
            0,
            "Number of completed EEPROM persistence writes since boot.",
        ),
        (
            "knock_margin_min_ch3_raw",
            "Knock margin ch 3",
            state + 0x14,
            2,
            True,
            "raw count",
            0,
            "Evaluator channel 3 knock margin latch (idle 32767 when threshold row is 0xFFFF).",
        ),
        (
            "knock_margin_min_ch5_raw",
            "Knock margin ch 5",
            state + 0x18,
            2,
            True,
            "raw count",
            0,
            "Evaluator channel 5 knock margin latch (idle 32767 when threshold row is 0xFFFF).",
        ),
    )
    return [
        _make_entry(
            name=name,
            label=label,
            address=addr,
            width=width,
            signed=signed,
            scale=scale,
            group="Runtime Diagnostics",
            origin="runtime_state",
            digits=digits,
            description=desc,
        )
        for name, label, addr, width, signed, scale, digits, desc in specs
    ]


def _group_for_kb_ram(slug, doc):
    block = str(doc.get("block", "")).lower()
    if "knock" in slug or "knock" in block:
        return "Knock"
    if "cvtc" in slug or "cam" in slug or "vvel" in slug or "cvtc" in block:
        return "CVTC"
    if (
        "afr" in slug
        or "af_" in slug
        or "ltft" in slug
        or "stft" in slug
        or "fuel" in slug
        or "inject" in slug
        or "bfs" in slug
    ):
        return "Fuel"
    if "ign" in slug or "timing" in slug or "dwell" in slug or "spark" in slug or "apc" in slug:
        return "Ignition"
    if (
        "tps" in slug
        or "app" in slug
        or "throttle" in slug
        or "pedal" in slug
        or "idle" in slug
        or "isc" in slug
    ):
        return "Throttle & Idle"
    if "maf" in slug or "air" in slug or "load" in slug or "flow" in slug:
        return "Air & Load"
    if (
        "temp" in slug
        or "coolant" in slug
        or "iat" in slug
        or "oil" in slug
        or "batt" in slug
        or "volt" in slug
    ):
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
            "id": "lc_regulator",
            "label": "Launch Control Regulator",
            "divider": 1,
            "slots": [
                "lc_control_error",
                "lc_law_output",
                "lc_cut_fraction",
                "lc_mode_trim",
            ],
        },
        {
            "id": "lc_actuation",
            "label": "Launch Control Actuation & Q-Sum",
            "divider": 1,
            "slots": [
                "lc_consumed_q_sum",
                "lc_control_error",
                "lc_cut_counter",
                "lc_cut_fraction",
                "lc_efficiency",
                "lc_law_output",
                "lc_mode_trim",
            ],
        },
        {
            "id": "lc_inputs",
            "label": "Launch Control Inputs & Timing",
            "divider": 1,
            "slots": [
                "lc_selected_target",
                "lc_status",
                "lc_stock_timing",
                "lc_effective_timing",
                "ignition_dwell_angle",
                "lc_speed_age",
            ],
        },
        {
            "id": "lc_live_adjust",
            "label": "Launch Control Live RPM Adjust",
            "divider": 1,
            "slots": [
                "lc_tach_display_rpm",
                "lc_tach_display_timer",
                "lc_live_rpm_offset_2",
                "lc_adjust_status",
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
                "ri_suppress_trims",
                "ri_air_cmd",
                "ri_rpm_error",
                "ri_integrator",
            ],
        },
        {
            "id": "rotational_idle_isc",
            "label": "Rotational Idle & ISC Freeze",
            "divider": 1,
            "slots": [
                "ri_phase",
                "ri_cut_q",
                "ri_suppress_trims",
                "ri_air_cmd",
                "isc_live_feedback",
                "isc_underspeed_latch",
                "isc_learned_offset",
                "idle_opening_area_raw",
                "tcm_174_current_gear",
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
            presets.append(
                {
                    "id": item["id"],
                    "label": item["label"],
                    "divider": item["divider"],
                    "slots": slots,
                }
            )
    return presets


def build_catalog():
    """Build the complete JSON-serializable Dynamic Watch catalog for JK08A."""
    entries = []
    entries.extend(_launch_control_entries())
    entries.extend(_rotational_idle_entries())
    entries.extend(_map_switching_and_telemetry_entries())
    entries.extend(_stock_idle_and_tcm_entries())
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
