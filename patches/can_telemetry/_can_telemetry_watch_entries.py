"""Static Dynamic Watch RAM entries for custom runtimes and stock idle/TCM state."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from patches.launch_control import launch_control
from patches.rotational_idle import rotational_idle
from tools.protocols import can_telemetry_schema

_PATCHES_ROOT = Path(__file__).resolve().parents[1]
LAUNCH_CONTROL_LAYOUT = _PATCHES_ROOT / "launch_control" / "launch-control-layout.toml"
ROTATIONAL_IDLE_LAYOUT = _PATCHES_ROOT / "rotational_idle" / "rotational-idle-layout.toml"
TELEMETRY_LAYOUT = Path(__file__).with_name("can-telemetry-layout.toml")
RAM_WINDOW = (0xFFFF0000, 0xFFFFC000)
ALLOWED_WIDTHS = (1, 2, 4)


@dataclass(frozen=True)
class WatchEntrySpec:
    name: str
    label: str
    address: int
    width: int
    signed: bool
    scale: str
    group: str
    origin: str
    digits: int | None = None
    description: str = ""


def digits_for_scale(terms: Mapping[str, object]) -> int:
    conv = terms.get("conversion")
    if not isinstance(conv, Mapping):
        return 0
    raw_factor = conv.get("factor")
    if not isinstance(raw_factor, (int, float)):
        return 0
    factor = abs(raw_factor)
    for threshold, digits in ((1.0, 0), (0.1, 1), (0.01, 2), (0.001, 3)):
        if factor >= threshold:
            return digits
    return 4


def make_entry(spec: WatchEntrySpec) -> dict[str, object]:
    if spec.width not in ALLOWED_WIDTHS:
        raise ValueError(f"{spec.name}: invalid watch width {spec.width}")
    if spec.address % spec.width != 0:
        raise ValueError(
            f"{spec.name}: unaligned watch address 0x{spec.address:08X} for width {spec.width}"
        )
    if not (RAM_WINDOW[0] <= spec.address and spec.address + spec.width <= RAM_WINDOW[1]):
        raise ValueError(f"{spec.name}: address 0x{spec.address:08X} outside RAM window")
    terms = can_telemetry_schema.scale_terms(spec.scale)
    digits = digits_for_scale(terms) if spec.digits is None else spec.digits
    entry: dict[str, object] = {
        "name": spec.name,
        "label": spec.label,
        "address": f"0x{spec.address:08X}",
        "width": spec.width,
        "signed": spec.signed,
        "scale": spec.scale,
        "group": spec.group,
        "origin": spec.origin,
        "digits": digits,
        **terms,
    }
    if spec.description:
        entry["description"] = " ".join(spec.description.split())
    return entry


def launch_control_entries() -> list[dict[str, object]]:
    with LAUNCH_CONTROL_LAYOUT.open("rb") as handle:
        layout = tomllib.load(handle)
    ram = layout["ram"]
    state_base = ram["state_start"]
    ext_base = ram["extension_start"]
    adj_base = ram["live_adjust_start"]
    fmt_map = {"B": (1, False), "H": (2, False), "h": (2, True), "I": (4, False)}
    state_offsets: dict[str, tuple[int, int, bool]] = {}
    for base, rows in (
        (state_base, launch_control.STATE_FIELDS["base"]),
        (ext_base, launch_control.STATE_FIELDS["extension"]),
        (adj_base, launch_control.STATE_FIELDS["live_adjust"]),
    ):
        for field_name, offset, fmt in rows:
            width, signed = fmt_map[fmt]
            state_offsets[field_name] = (base + offset, width, signed)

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
            (
                "field 0 through 1 enumeration: 0 NONE, 1 STATIONARY, 2 ROLLING; "
                "bits: 2 VALUE_VALID, 3 AGE_OK, 4 SOURCE_READY, 5 CANCEL, 6 RELEASED, "
                "7 ACTUATION_READY"
            ),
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
            (
                "bits: 0 PERMITTED, 1 TACH_ACTIVE, 2 BRAKE, 3 STATIONARY, "
                "4 ACCEL, 5 CLAMP_MIN, 6 CLAMP_MAX"
            ),
            0,
            "Live Stationary RPM adjustment permission and clamp status flags.",
        ),
    )
    entries = []
    for name, label, state_key, scale, digits, desc in specs:
        addr, width, signed = state_offsets[state_key]
        entries.append(
            make_entry(
                WatchEntrySpec(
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
        )
    return entries


def rotational_idle_entries() -> list[dict[str, object]]:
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
            (
                "bits: 0 ACTIVE_ACTUATING, 2 PN_OK, 3 STATIONARY_OK, 4 BUTTON_HELD, "
                "5 ATTEMPT_FAILED, 6 MISFIRE_OWNED, 7 CONFIG_VALID"
            ),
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
        make_entry(
            WatchEntrySpec(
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
        )
        for name, label, addr, width, signed, scale, digits, desc in specs
    ]


def stock_idle_and_tcm_entries() -> list[dict[str, object]]:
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
        make_entry(
            WatchEntrySpec(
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
        )
        for name, label, addr, width, signed, scale, group, digits, desc in specs
    ]


def map_switching_and_telemetry_entries() -> list[dict[str, object]]:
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
            (
                "enumeration: 0 IDLE, 1 PRE_WIP, 2 WAIT_INVAL, "
                "3 WAIT_BODY, 4 WAIT_COMMIT, 5 QUARANTINE"
            ),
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
        make_entry(
            WatchEntrySpec(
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
        )
        for name, label, addr, width, signed, scale, digits, desc in specs
    ]
