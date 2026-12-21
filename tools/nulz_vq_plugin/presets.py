"""VQ HR workspace presets, virtuals, channel metadata, logparam aliases, QH0 rules, and dyno profiles."""

from __future__ import annotations

from typing import Mapping

from nulz.sdk import (
    AxisBindingRule,
    PresetProvider,
    SessionPreset,
    VehicleDynoProfile,
    VirtualParam,
    tire_diameter_mm_from_size,
)
from nulz.workspace import (
    WORKSPACE_VERSION,
    TabSpec,
    WidgetSpec,
    Workspace,
)

VQ_PRESET_ID = "vq-hr-standard"
VQ_PRESET_NAME = "VQ HR Standard"
VQ_PRESET_DESCRIPTION = (
    "Three-tab starter layout for VQ25HR / VQ35HR / VQ37VHR Telemetry v3: "
    "Primary, Extended, and Vehicle Dynamics."
)

KNOCK_MARGIN_KEYS: tuple[str, ...] = (
    "knock_margin_min_ch1",
    "knock_margin_min_ch2",
    "knock_margin_min_ch4",
    "knock_margin_min_ch6",
)

VQ_CHANNEL_DESCRIPTIONS: Mapping[str, str] = {
    "rpm": (
        "Engine speed measured from crank events, carried on stock CAN frame "
        "0x180 at 0.125 RPM per count (raw / 8)."
    ),
    "vehicle_speed_kmh": (
        "Vehicle speed from ABS frame 0x280 at 0.01 km/h per count. "
        "Reads 0 below approximately 1.5 km/h."
    ),
    "injection_average_ms": (
        "Mean of calculated injection pulses in ms: compensated software commands, "
        "not measured injector-open times."
    ),
    "gear": (
        "Selector lever position from frame 0x421: P, R, N, D, DS, or manual "
        "gears M1..M5."
    ),
    "tcm_gear": (
        "Current gear reported by the TCM in the low nibble of frame 0x174 byte 3 "
        "(high nibble carries target shift gear)."
    ),
    "selected_map": (
        "Map slot selected through the ASCD switch (Maps 1..5)."
    ),
    "stock_rpm": (
        "Engine speed from stock CAN frame 0x180 at 0.125 RPM per count (raw / 8)."
    ),
    "ascd_button": (
        "Cruise control (ASCD) switch input from frame 0x239 byte 3: "
        "RELEASE, MAIN, SET, RES, or CANCEL."
    ),
    "dashboard_state": (
        "ASCD lamp state sent by the ECU to the combination meter in frame 0x551 byte 5."
    ),
    "coolant": "Engine coolant temperature from stock CAN frame 0x551 byte 0 (raw - 40 degC).",
    "coolant_551_c": "Engine coolant temperature from stock CAN frame 0x551 byte 0 (raw - 40 degC).",
    "app_180_pct": "Accelerator pedal position from stock CAN frame 0x180 (10-bit / 8 %).",
    "throttle_monitor_182": "Throttle monitor byte from stock CAN frame 0x182 byte 4.",
    "mil_on_551": "Malfunction indicator lamp state from stock CAN frame 0x551 byte 3 bit 5.",
    "target_afr": "Commanded target AFR derived from af_state_factor (14.7 / af_state_factor).",
    "lambda_error_b1_pct": "Bank 1 closed-loop AFR error relative to target_afr (%).",
    "lambda_error_b2_pct": "Bank 2 closed-loop AFR error relative to target_afr (%).",
    "total_fuel_trim_b1_pct": "Bank 1 combined short-term and long-term fuel trim (%).",
    "total_fuel_trim_b2_pct": "Bank 2 combined short-term and long-term fuel trim (%).",
    "idc_b1_pct": "Bank 1 estimated injector duty cycle from injection_0 and RPM (%).",
    "idc_b2_pct": "Bank 2 estimated injector duty cycle from injection_1 and RPM (%).",
    "wheel_speed_fl_kmh": "Front-left wheel speed from VDC frame 0x284 bytes 0..1 (u16 / 200 km/h).",
    "wheel_speed_fr_kmh": "Front-right wheel speed from VDC frame 0x284 bytes 2..3 (u16 / 200 km/h).",
    "wheel_speed_rl_kmh": "Rear-left wheel speed from VDC frame 0x285 bytes 0..1 (u16 / 200 km/h).",
    "wheel_speed_rr_kmh": "Rear-right wheel speed from VDC frame 0x285 bytes 2..3 (u16 / 200 km/h).",
    "rear_wheel_slip_pct": "Rear-to-front average wheel speed slip ratio (%).",
    "steering_angle_deg": "Steering wheel angle from frame 0x002 bytes 0..1 (s16le * 0.1 deg).",
    "steering_rate_raw": "Steering angular rate byte from frame 0x002 byte 2.",
    "lateral_g": "Lateral acceleration from VDC G-sensor frame 0x2A0 bytes 1..2 (g).",
    "longitudinal_g": "Smoothed longitudinal acceleration derived from vehicle speed rate of change (g).",
    "yaw_rate_deg_s": "Yaw rate from VDC gyro frame 0x2A0 bytes 3..4 (deg/s).",
    "brake_pressure_raw": "Master cylinder brake pressure count from VDC frame 0x2B4 bytes 0..1.",
    "brake_switch": "Brake pedal switch bit from VDC frame 0x354 byte 6 bit 4.",
    "vdc_status_raw": "VDC status byte from frame 0x354 byte 5.",
    "watch_status": "Active Dynamic Watch generation and group count echoed on 0x6F8.",
    "watch_echo": "Whether the ECU watch_state echo matches the requested Dynamic Watch generation.",
    "watch_slots": "Number of active Dynamic Watch RAM slots streaming on 0x6F9.",
    "watch_rate": "Effective Dynamic Watch tick divider (1/2/4/8).",
    "watch_unknown": "Count of 0x6F9 frames whose generation did not match the host Watch session.",
}

VQ_CHANNEL_ALIASES: Mapping[str, str] = {
    "rpm": "rpm",
    "stock_rpm": "can_rpm",
    "vehicle_speed_kmh": "vss",
    "vehicle_speed_284_kmh": "vss284",
    "maf_b1": "mafb1",
    "maf_b2": "mafb2",
    "maf_total": "maf_total",
    "normalized_load": "eng_load",
    "final_timing": "ign",
    "apc_command": "apc",
    "injection_average_ms": "inj",
    "injection_0": "inj0",
    "injection_1": "inj1",
    "coolant": "ect",
    "coolant_551_c": "ect551",
    "app_180_pct": "app",
    "iat": "iat",
    "oil_temperature_did_source": "oil_t",
    "battery_voltage": "vbat",
    "bfs": "bfs",
    "measured_afr_b1": "afr1",
    "measured_afr_b2": "afr2",
    "af_state_factor": "af_state",
    "target_afr": "tgt_afr",
    "lambda_error_b1_pct": "lam_err1",
    "lambda_error_b2_pct": "lam_err2",
    "total_fuel_trim_b1_pct": "trim1",
    "total_fuel_trim_b2_pct": "trim2",
    "idc_b1_pct": "idc1",
    "idc_b2_pct": "idc2",
    "stft_b1": "stft1",
    "stft_b2": "stft2",
    "ltft_b1": "ltft1",
    "ltft_b2": "ltft2",
    "absolute_throttle": "tps",
    "intake_cvtc_actual_b1": "cvtc_in1",
    "intake_cvtc_actual_b2": "cvtc_in2",
    "intake_cvtc_target": "cvtc_in_tgt",
    "exhaust_cvtc_actual_b1": "cvtc_ex1",
    "exhaust_cvtc_actual_b2": "cvtc_ex2",
    "exhaust_cvtc_target": "cvtc_ex_tgt",
    "intake_cvtc_duty_b1": "cvtc_duty1",
    "intake_cvtc_duty_b2": "cvtc_duty2",
    "knock_timing_state": "knock_ret",
    "knock_count_latched": "knock_cnt",
    "tcm_gear": "gear",
    "gear": "selector",
    "selected_map": "map",
    "throttle_target_channel_0": "thr_tgt1",
    "lateral_g": "lat_g",
    "longitudinal_g": "lon_g",
    "yaw_rate_deg_s": "yaw",
    "steering_angle_deg": "steer",
    "rear_wheel_slip_pct": "slip",
    "wheel_speed_fl_kmh": "ws_fl",
    "wheel_speed_fr_kmh": "ws_fr",
    "wheel_speed_rl_kmh": "ws_rl",
    "wheel_speed_rr_kmh": "ws_rr",
}

VQ_LOGPARAM_ALIASES: Mapping[str, str] = {
    "X_VQ_Engine_Speed": "stock_rpm",
    "X_VQ_Coolant_Temperature": "coolant_551_c",
    "X_VQ_Accelerator_Pedal": "app_180_pct",
    "X_VQ_Base_Fuel_Schedule": "bfs",
    "X_VQ_Engine_Load": "normalized_load",
    "X_VQ_Timing_Command": "final_timing",
    "X_VQ_Total_Airflow": "maf_total",
    "X_VQ_Throttle_Target": "throttle_target_channel_0",
    "X_VQ_Absolute_Throttle": "absolute_throttle",
    "X_VQ_QH0_Flow_Potential": "request_flow",
    "X_VQ_QH0_Flow_Quantity": "alpha_n_flow",
    "X_VQ_Intake_Cam_B1": "intake_cvtc_actual_b1",
    "X_VQ_Intake_Cam_B2": "intake_cvtc_actual_b2",
    "X_VQ_STFT_B1": "stft_b1",
    "X_VQ_STFT_B2": "stft_b2",
    "X_VQ_Intake_Air_Temperature": "iat",
    "X_VQ_Battery_Voltage": "battery_voltage",
    "X_VQ_LTFT_B1": "ltft_b1",
    "X_VQ_LTFT_B2": "ltft_b2",
}

VQ_QH0_AXIS_RULES: tuple[AxisBindingRule, ...] = (
    AxisBindingRule(
        rule_id="nulz.vq.qh0_flow_qty_pct",
        channel_key="alpha_n_flow",
        units_all=("qh0 flow quantity", "%"),
        scale_expr="100 / 256",
        priority=10,
    ),
    AxisBindingRule(
        rule_id="nulz.vq.qh0_flow_qty_raw",
        channel_key="alpha_n_flow",
        units_all=("qh0 flow quantity",),
        scale_expr="1",
        priority=20,
    ),
    AxisBindingRule(
        rule_id="nulz.vq.qh0_flow_pot_pct",
        channel_key="request_flow",
        units_all=("qh0 flow potential", "%"),
        scale_expr="100 / 65536",
        priority=10,
    ),
    AxisBindingRule(
        rule_id="nulz.vq.qh0_flow_pot_raw",
        channel_key="request_flow",
        units_all=("qh0 flow potential",),
        scale_expr="1",
        priority=20,
    ),
)

VQ_DYNO_PRESETS: Mapping[str, VehicleDynoProfile] = {
    "vq25hr_v36_5at": VehicleDynoProfile(
        name="V36 Skyline 250GT (VQ25HR 5AT, 3rd)",
        mass_kg=1620.0,
        cd=0.29,
        frontal_area_m2=2.22,
        crr=0.013,
        gear_ratio=1.531,
        final_drive=3.692,
        tire_diameter_mm=tire_diameter_mm_from_size(225, 55, 17),
        max_rpm=7500.0,
    ),
    "vq37vhr_370z_6mt": VehicleDynoProfile(
        name="Nissan 370Z (VQ37VHR 6MT, 3rd)",
        mass_kg=1560.0,
        cd=0.30,
        frontal_area_m2=2.09,
        crr=0.013,
        gear_ratio=1.453,
        final_drive=3.692,
        tire_diameter_mm=tire_diameter_mm_from_size(275, 35, 19),
        max_rpm=7500.0,
    ),
}


def default_virtuals() -> tuple[VirtualParam, ...]:
    """Return built-in bank-average and bank-delta virtual (fx) parameters."""
    return (
        VirtualParam(
            id="vp-maf-avg",
            name="MAF AVG",
            alias="maf_avg",
            formula="(mafb1 + mafb2) / 2",
            unit="V",
            digits=2,
            description="Average MAF sensor voltage across Bank 1 and Bank 2.",
        ),
        VirtualParam(
            id="vp-maf-delta",
            name="MAF Delta",
            alias="maf_delta",
            formula="mafb1 - mafb2",
            unit="V",
            digits=2,
            description="Bank-to-bank MAF voltage imbalance (B1 - B2).",
        ),
        VirtualParam(
            id="vp-stft-delta",
            name="STFT Delta",
            alias="stft_delta",
            formula="stft1 - stft2",
            unit="%",
            digits=2,
            description="Short-term fuel trim spread between Bank 1 and Bank 2.",
        ),
        VirtualParam(
            id="vp-afr-delta",
            name="AFR Delta",
            alias="afr_delta",
            formula="afr1 - afr2",
            unit="AFR",
            digits=2,
            description="Measured wideband AFR spread between Bank 1 and Bank 2.",
        ),
        VirtualParam(
            id="vp-cvtc-in-delta",
            name="Intake Cam Delta",
            alias="cvtc_in_delta",
            formula="cvtc_in1 - cvtc_in2",
            unit="degCA",
            digits=1,
            description="Intake CVTC actual phase spread between Bank 1 and Bank 2.",
        ),
    )


def _w(
    widget_id: str,
    widget_type: str,
    title: str,
    ids: tuple[str, ...] | list[str],
    x: int,
    y: int,
    w: int,
    h: int,
    options: dict | None = None,
) -> WidgetSpec:
    return WidgetSpec(
        id=widget_id,
        type=widget_type,
        title=title,
        ids=tuple(ids),
        x=x,
        y=y,
        w=w,
        h=h,
        options=dict(options or {}),
    )


def _starter_hero(prefix: str) -> tuple[WidgetSpec, ...]:
    """Top 7-instrument strip spanning 28 columns x 3 rows."""
    return (
        _w(f"{prefix}-rpm", "scale", "ENGINE SPEED", ("rpm",), 0, 0, 4, 3, {"face": "scale"}),
        _w(f"{prefix}-vss", "instrument", "VEHICLE SPEED", ("vehicle_speed_kmh",), 4, 0, 4, 3, {"face": "history"}),
        _w(f"{prefix}-load", "instrument", "NORMALIZED LOAD", ("normalized_load",), 8, 0, 4, 3, {"face": "history"}),
        _w(f"{prefix}-ign", "instrument", "TIMING COMMAND", ("final_timing",), 12, 0, 4, 3, {"face": "history"}),
        _w(f"{prefix}-maf", "instrument", "TOTAL AIRFLOW", ("maf_total",), 16, 0, 4, 3, {"face": "history"}),
        _w(f"{prefix}-inj", "instrument", "INJECTION CALC", ("injection_average_ms",), 20, 0, 4, 3, {"face": "history"}),
        _w(
            f"{prefix}-ect",
            "instrument",
            "COOLANT",
            ("coolant",),
            24,
            0,
            4,
            3,
            {
                "face": "history",
                "alerts": [{"channel": "coolant", "op": ">", "value": "100"}],
            },
        ),
    )


def _primary_tab() -> TabSpec:
    widgets = (
        *_starter_hero("pri"),
        _w(
            "pri-maf-plot",
            "plot",
            "Mass airflow",
            ("maf_b1", "maf_b2"),
            0,
            3,
            19,
            8,
            {"panes": [["maf_b1", "maf_b2"]]},
        ),
        _w(
            "pri-banks",
            "table",
            "Bank comparison",
            (
                "maf_b1",
                "maf_b2",
                "measured_afr_b1",
                "measured_afr_b2",
                "stft_b1",
                "stft_b2",
                "ltft_b1",
                "ltft_b2",
            ),
            19,
            3,
            9,
            8,
            {"paired": True},
        ),
        _w(
            "pri-air-fuel",
            "table",
            "Air and fuel",
            (
                "maf_b1",
                "maf_b2",
                "bfs",
                "normalized_load",
                "alpha_n_flow",
                "measured_afr_b1",
                "measured_afr_b2",
                "target_afr",
                "lambda_error_b1_pct",
                "lambda_error_b2_pct",
                "total_fuel_trim_b1_pct",
                "total_fuel_trim_b2_pct",
            ),
            0,
            11,
            7,
            15,
            {},
        ),
        _w(
            "pri-ign-cvtc",
            "table",
            "Ignition, throttle, and CVTC",
            (
                "apc_command",
                "app_180_pct",
                "throttle_target_channel_0",
                "absolute_throttle",
                "intake_cvtc_actual_b1",
                "intake_cvtc_actual_b2",
                "intake_cvtc_target",
                "exhaust_cvtc_target",
                "intake_cvtc_duty_b1",
                "intake_cvtc_duty_b2",
            ),
            7,
            11,
            7,
            15,
            {},
        ),
        _w(
            "pri-inj-knock",
            "table",
            "Injection and knock",
            (
                "injection_0",
                "injection_1",
                "idc_b1_pct",
                "idc_b2_pct",
                "fuel_inhibit_mask",
                "knock_timing_state",
                "knock_surface_state",
                "knock_count_latched",
                "knock_channel_mask_latched",
            ),
            14,
            11,
            7,
            9,
            {
                "alerts": [
                    {"channel": "knock_timing_state", "op": "<", "value": "0"},
                    {"channel": "knock_surface_state", "op": "==", "value": "HIGH DETONATION"},
                ]
            },
        ),
        _w(
            "pri-knock-bars",
            "bars",
            "Knock margins",
            KNOCK_MARGIN_KEYS,
            14,
            20,
            7,
            6,
            {
                "orientation": "vertical",
                "scaleMode": "fixed",
                "min": 0.0,
                "max": 50.0,
                "alerts": [{"channel": "*", "op": "<", "value": "20"}],
            },
        ),
        _w(
            "pri-temp-ctx",
            "table",
            "Temperatures and context",
            (
                "coolant",
                "iat",
                "oil_temperature_did_source",
                "battery_voltage",
                "stock_rpm",
                "gear",
                "tcm_gear",
                "selected_map",
                "rolling_launch_phase",
                "rolling_launch_abort_reason",
                "ascd_button",
                "dashboard_state",
            ),
            21,
            11,
            7,
            15,
            {},
        ),
    )
    return TabSpec(id="tab-primary", name="Primary", widgets=widgets)


def _extended_tab() -> TabSpec:
    widgets = (
        *_starter_hero("ext"),
        _w(
            "ext-tcm",
            "table",
            "Transmission and torque",
            (
                "request_flow",
                "tcm_gear",
                "tcm_target_gear",
                "tcm_output_speed",
                "tcm_turbine_speed",
                "tcm_speed_ratio",
                "can_actual_torque",
                "can_request",
                "can_limited_request",
                "can_parallel_torque",
            ),
            0,
            3,
            10,
            16,
            {},
        ),
        _w(
            "ext-trims",
            "table",
            "Trims and supply",
            (
                "stft_b1",
                "stft_b2",
                "ltft_b1",
                "ltft_b2",
                "total_fuel_trim_b1_pct",
                "total_fuel_trim_b2_pct",
                "af_state_factor",
                "battery_voltage",
            ),
            10,
            3,
            9,
            13,
            {
                "alerts": [{"channel": "battery_voltage", "op": "<", "value": "12.2"}],
            },
        ),
        _w(
            "ext-cvtc",
            "table",
            "CVTC detail",
            (
                "exhaust_cvtc_actual_b1",
                "exhaust_cvtc_actual_b2",
                "fx:cvtc_in_delta",
            ),
            10,
            16,
            9,
            6,
            {},
        ),
        _w(
            "ext-proto",
            "table",
            "Protocol and diagnostics",
            (
                "protocol_version",
                "schema_crc16",
                "telemetry_status",
                "snapshot_overrun_count",
                "tx_abort_count",
                "watch_state",
                "cmd_status",
                "mil_on_551",
            ),
            19,
            3,
            9,
            14,
            {},
        ),
    )
    return TabSpec(id="tab-extended", name="Extended", widgets=widgets)


def _dynamics_tab() -> TabSpec:
    widgets = (
        *_starter_hero("dyn"),
        _w(
            "dyn-g-plot",
            "plot",
            "Vehicle dynamics",
            ("lateral_g", "longitudinal_g", "yaw_rate_deg_s", "steering_angle_deg"),
            0,
            3,
            18,
            9,
            {
                "panes": [
                    ["lateral_g", "longitudinal_g"],
                    ["yaw_rate_deg_s", "steering_angle_deg"],
                ]
            },
        ),
        _w(
            "dyn-wheels-bars",
            "bars",
            "Wheel speeds",
            (
                "wheel_speed_fl_kmh",
                "wheel_speed_fr_kmh",
                "wheel_speed_rl_kmh",
                "wheel_speed_rr_kmh",
            ),
            18,
            3,
            10,
            5,
            {"orientation": "horizontal", "scaleMode": "auto"},
        ),
        _w(
            "dyn-timers",
            "timers",
            "Accel timers",
            ("vehicle_speed_kmh",),
            18,
            8,
            10,
            4,
            {"ranges": [{"from": 0.0, "to": 100.0}, {"from": 100.0, "to": 200.0}]},
        ),
        _w(
            "dyn-chassis-table",
            "table",
            "Chassis and brakes",
            (
                "lateral_g",
                "longitudinal_g",
                "yaw_rate_deg_s",
                "steering_angle_deg",
                "rear_wheel_slip_pct",
                "brake_pressure_raw",
                "brake_switch",
                "vdc_status_raw",
            ),
            0,
            12,
            14,
            10,
            {},
        ),
        _w(
            "dyn-watch-table",
            "table",
            "Dynamic Watch",
            (
                "watch_status",
                "watch_echo",
                "watch_slots",
                "watch_rate",
                "watch_unknown",
            ),
            14,
            12,
            14,
            10,
            {},
        ),
    )
    return TabSpec(id="tab-dynamics", name="Dynamics", widgets=widgets)


def vq_standard_workspace() -> Workspace:
    """Return the VQ HR Standard three-tab workspace."""
    tabs = (
        _primary_tab(),
        _extended_tab(),
        _dynamics_tab(),
    )
    return Workspace(
        version=WORKSPACE_VERSION,
        active_tab_id=tabs[0].id,
        tabs=tabs,
        color_mode="significant",
        colors={},
        virtuals=default_virtuals(),
    )


class VqPresetProvider(PresetProvider):
    """VQ HR starter workspace preset, default virtuals, descriptions, and aliases."""

    provider_id = "nulz.vq.presets"
    display_name = "VQ HR Workspace Presets"
    default_preset_id = VQ_PRESET_ID

    def presets(self) -> tuple[SessionPreset, ...]:
        return (
            SessionPreset(
                id=VQ_PRESET_ID,
                name=VQ_PRESET_NAME,
                workspace=vq_standard_workspace(),
                description=VQ_PRESET_DESCRIPTION,
                builtin=True,
            ),
        )

    def default_virtuals(self) -> tuple[VirtualParam, ...]:
        return default_virtuals()

    def channel_descriptions(self) -> Mapping[str, str]:
        return VQ_CHANNEL_DESCRIPTIONS

    def channel_aliases(self) -> Mapping[str, str]:
        return VQ_CHANNEL_ALIASES


__all__ = [
    "KNOCK_MARGIN_KEYS",
    "VQ_CHANNEL_ALIASES",
    "VQ_CHANNEL_DESCRIPTIONS",
    "VQ_DYNO_PRESETS",
    "VQ_LOGPARAM_ALIASES",
    "VQ_PRESET_DESCRIPTION",
    "VQ_PRESET_ID",
    "VQ_PRESET_NAME",
    "VQ_QH0_AXIS_RULES",
    "VqPresetProvider",
    "default_virtuals",
    "vq_standard_workspace",
]
