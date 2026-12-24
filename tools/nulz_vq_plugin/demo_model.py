"""Deterministic 32-second VQ HR powertrain and chassis state model for synthetic demo."""

from __future__ import annotations

import math
from dataclasses import dataclass

VQ_DEMO_CYCLE_SECONDS = 32.0
_KNOCK_MARGIN_IDLE_RAW = 0x7FFF

_ASCD_MAIN, _ASCD_CANCEL, _ASCD_SET, _ASCD_RES, _ASCD_RELEASE = 1, 2, 8, 16, 32
_SEL_P, _SEL_D, _SEL_DS = 8, 32, 40
_DASH_STOCK, _DASH_ASCD_4, _DASH_ASCD_5, _DASH_ASCD_6 = 2, 66, 82, 98
_LAUNCH_IDLE, _LAUNCH_ACTIVE, _LAUNCH_COOLDOWN = 0, 1, 2
_ABORT_NONE, _ABORT_BUTTON_RELEASED, _ABORT_SPEED_LOW, _ABORT_PEDAL_LOW = 0, 7, 9, 11
_SURFACE_HIGH_OCTANE, _SURFACE_HIGH_DETONATION = 0x00, 0x40
_FUEL_CUT_ALL, _FUEL_CUT_LAUNCH_ALT = 0x3F, 0x05

_GEAR_RATIOS: dict[int, float] = {1: 3.841, 2: 2.352, 3: 1.529, 4: 1.000, 5: 0.839}
_RPM_PER_KMH_4TH = 28.12


def _rpm_for_gear(vss_kmh: float, gear: int) -> float:
    return max(720.0, vss_kmh * _RPM_PER_KMH_4TH * _GEAR_RATIOS.get(gear, 1.0))


@dataclass(frozen=True)
class _Kinematics:
    rpm: float
    vss_kmh: float
    app_pct: float
    tps_pct: float
    tcm_gear: int
    tcm_target_gear: int
    selector_raw: int
    active_map_index: int
    launch_phase: int
    launch_reason: int
    ascd_button: int
    dashboard_state: int
    fuel_inhibit_mask: int
    brake_switch: int
    brake_pressure_raw: int
    vdc_status_raw: int
    tcm_shift_flag: int
    tcm_shift_raw: int
    is_idle: bool


@dataclass(frozen=True)
class _FuelCvtcState:
    af_state_factor: float
    afr_b1: float
    afr_b2: float
    inj_0_ms: float
    inj_1_ms: float
    stft_b1_pct: float
    stft_b2_pct: float
    ltft_b1_pct: float
    ltft_b2_pct: float
    cvtc_in_tgt: float
    cvtc_in_b1: float
    cvtc_in_b2: float
    cvtc_duty_b1: float
    cvtc_duty_b2: float
    cvtc_ex_tgt: float
    cvtc_ex_b1: float
    cvtc_ex_b2: float


@dataclass(frozen=True)
class DriveState:
    """Physically coupled powertrain and chassis snapshot for one synthetic tick."""

    kin: _Kinematics
    fc: _FuelCvtcState
    thr_tgt_pct: float
    maf_total_gps: float
    maf_b1_v: float
    maf_b2_v: float
    bfs_ms: float
    normalized_load_pct: float
    alpha_n_flow: int
    request_flow: int
    final_timing_deg: float
    apc_command_deg: float
    knock_timing_deg: float
    knock_count: int
    knock_channel_mask: int
    knock_surface_raw: int
    knock_margins_raw: tuple[int, int, int, int]
    coolant_c: float
    iat_c: float
    oil_c: float
    battery_v: float
    tcm_output_speed: int
    tcm_turbine_speed: int
    can_actual_torque: int
    can_request: int
    can_limited_request: int
    can_parallel_torque: int
    steering_deg: float
    steering_rate_raw: int
    lateral_g: float
    yaw_rate_deg_s: float
    wheel_fl_kmh: float
    wheel_fr_kmh: float
    wheel_rl_kmh: float
    wheel_rr_kmh: float


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def clamp_int(value: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, round(value)))


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _trapezoid_ramp(edge0: float, edge1: float, x: float, *, blend: float = 0.2) -> float:
    """C1-smooth 0..1 ramp with constant-slope middle plateau (peak slope = 1 / (1 - blend))."""
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    u = clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    b = clamp(blend, 0.05, 0.45)
    v_max = 1.0 / (1.0 - b)
    if u < b:
        return (v_max / (2.0 * b)) * u * u
    if u <= 1.0 - b:
        return 0.5 * v_max * b + v_max * (u - b)
    rem = 1.0 - u
    return 1.0 - (v_max / (2.0 * b)) * rem * rem


def _ascd_and_map_state(c: float) -> tuple[int, int, int]:
    active_map = 0 if (c < 1.7 or c >= 29.6) else 1
    if 1.2 <= c < 1.7:
        return active_map, _ASCD_MAIN, _DASH_ASCD_4
    if 1.7 <= c < 2.2:
        return active_map, _ASCD_RES, _DASH_ASCD_5
    if 5.0 <= c < 6.2:
        return active_map, _ASCD_CANCEL, _DASH_STOCK
    if 29.6 <= c < 30.2:
        return active_map, _ASCD_SET, _DASH_ASCD_6
    return active_map, _ASCD_RELEASE, _DASH_STOCK


def _compute_wot_gearing(c: float) -> tuple[float, float, int, int, int, int]:
    """Return ``(vss_kmh, rpm, gear, target_gear, shift_flag, shift_raw)`` during 7.0..16.2s WOT."""
    if c < 9.6:
        p = (c - 7.0) / 2.6
        vss = 58.0 + 50.0 * p
        rpm_g1 = _rpm_for_gear(58.0, 1)
        rpm_g2 = _rpm_for_gear(vss, 2)
        blend = _smoothstep(7.0, 7.12, c)
        rpm = rpm_g1 + (rpm_g2 - rpm_g1) * blend
        sf, sr = (1, 2) if c < 7.12 else (0, 0)
        return vss, rpm, 2, (3 if c >= 9.35 else 2), sf, sr
    if c < 13.0:
        p = (c - 9.6) / 3.4
        vss = 108.0 + 54.0 * p
        rpm_g2 = _rpm_for_gear(108.0, 2)
        rpm_g3 = _rpm_for_gear(vss, 3)
        blend = _smoothstep(9.6, 9.72, c)
        rpm = rpm_g2 + (rpm_g3 - rpm_g2) * blend
        sf, sr = (1, 3) if c < 9.75 else (0, 0)
        return vss, rpm, 3, (4 if c >= 12.75 else 3), sf, sr
    p = (c - 13.0) / 3.2
    vss = 162.0 + 44.0 * p
    rpm_g3 = _rpm_for_gear(162.0, 3)
    rpm_g4 = _rpm_for_gear(vss, 4)
    blend = _smoothstep(13.0, 13.12, c)
    rpm = rpm_g3 + (rpm_g4 - rpm_g3) * blend
    sf, sr = (1, 4) if c < 13.15 else (0, 0)
    return vss, rpm, 4, 4, sf, sr


def _kinematics_launch_and_pull(
    c: float,
    t: float,
    active_map: int,
    ascd_btn: int,
    dash_state: int,
) -> _Kinematics:
    shift_flag, shift_raw, fuel_cut = 0, 0, 0
    launch_phase, launch_reason = _LAUNCH_IDLE, _ABORT_PEDAL_LOW
    if c < 5.0:
        p = _smoothstep(2.2, 5.0, c)
        vss = 36.0 * p
        app = 18.0 + 46.0 * p
        tps = 12.0 + 38.0 * p
        tc_slip = 720.0 * math.sin(clamp(vss / 24.0, 0.0, 1.0) * math.pi)
        rpm = _rpm_for_gear(vss, 1) + tc_slip
        gear, tgt_gear = 1, 1
    elif c < 6.2:
        p = (c - 5.0) / 1.2
        vss = 36.0 + 3.0 * p
        rpm = _rpm_for_gear(vss, 1) + 60.0 * math.sin(t * 14.0)
        app, tps = 94.0, 66.0 + 3.0 * math.sin(t * 9.0)
        gear, tgt_gear = 1, 1
        launch_phase, launch_reason = _LAUNCH_ACTIVE, _ABORT_NONE
        fuel_cut = _FUEL_CUT_LAUNCH_ALT if int(c * 12.0) % 2 == 0 else 0
    elif c < 7.0:
        p = (c - 6.2) / 0.8
        vss = 39.0 + 19.0 * p
        rpm = _rpm_for_gear(vss, 1)
        app, tps = 99.0, 86.0 + 11.0 * p
        gear, tgt_gear = 1, (2 if c >= 6.80 else 1)
        if c >= 6.85:
            shift_flag, shift_raw = 1, 2
        launch_phase, launch_reason = _LAUNCH_COOLDOWN, _ABORT_BUTTON_RELEASED
    else:
        vss, rpm, gear, tgt_gear, shift_flag, shift_raw = _compute_wot_gearing(c)
        app, tps = 99.0, 96.5 + 1.5 * math.sin(t * 3.0)
        launch_reason = _ABORT_NONE

    return _Kinematics(
        rpm=rpm,
        vss_kmh=vss,
        app_pct=app,
        tps_pct=tps,
        tcm_gear=gear,
        tcm_target_gear=tgt_gear,
        selector_raw=_SEL_DS,
        active_map_index=active_map,
        launch_phase=launch_phase,
        launch_reason=launch_reason,
        ascd_button=ascd_btn,
        dashboard_state=dash_state,
        fuel_inhibit_mask=fuel_cut,
        brake_switch=0,
        brake_pressure_raw=0,
        vdc_status_raw=0x01,
        tcm_shift_flag=shift_flag,
        tcm_shift_raw=shift_raw,
        is_idle=False,
    )


def _downshift_gear(vss: float) -> tuple[int, int]:
    for threshold, gear, tgt in ((86.0, 5, 4), (58.0, 4, 3), (32.0, 3, 2), (14.0, 2, 1)):
        if vss > threshold:
            return gear, tgt
    return 1, 1


def _decel_to_cruise_phase(
    c: float,
) -> tuple[float, float, float, float, int, int, int, int, int, int, int]:
    """Evaluate 16.2..20.0s braking from 206 km/h down to 110 km/h cruise + 4->5 upshift."""
    p = _trapezoid_ramp(16.2, 19.75, c, blend=0.15)
    vss = 206.0 - 96.0 * p
    if c < 19.75:
        brake_sw = 1
        brake_raw = clamp_int(
            640.0 * math.sin(clamp((c - 16.2) / 3.55, 0.0, 1.0) * math.pi), 0, 900
        )
        vdc_raw = 0x03 if brake_raw > 480 else 0x01
        app, tps = 0.0, 3.1
        gear, tgt_gear = 4, (5 if c >= 19.6 else 4)
        rpm = _rpm_for_gear(vss, 4)
        return vss, rpm, app, tps, gear, tgt_gear, brake_sw, brake_raw, vdc_raw, 0, 0
    q = _smoothstep(19.75, 20.0, c)
    rpm = _rpm_for_gear(vss, 4) * (1.0 - q) + _rpm_for_gear(vss, 5) * q
    sf, sr = (1, 5) if c < 19.95 else (0, 0)
    return vss, rpm, 21.0 * q, 3.1 + 15.4 * q, 5, 5, 0, 0, 0x01, sf, sr


def _kinematics_cruise_and_brake(
    c: float,
    t: float,
    active_map: int,
    ascd_btn: int,
    dash_state: int,
) -> _Kinematics:
    fuel_cut, brake_sw, brake_raw, vdc_raw = 0, 0, 0, 0x01
    shift_flag, shift_raw = 0, 0
    if c < 20.0:
        (
            vss,
            rpm,
            app,
            tps,
            gear,
            tgt_gear,
            brake_sw,
            brake_raw,
            vdc_raw,
            shift_flag,
            shift_raw,
        ) = _decel_to_cruise_phase(c)
    elif c < 23.2:
        s = math.sin(((c - 20.0) / 3.2) * math.pi * 2.0)
        vss = 110.0 + 2.5 * s
        rpm = _rpm_for_gear(vss, 5)
        app, tps = 21.0 + 3.5 * s, 18.5 + 2.5 * s
        gear, tgt_gear = 5, 5
    else:
        p = _trapezoid_ramp(23.2, 28.6, c, blend=0.15)
        vss = max(0.0, 110.0 * (1.0 - p))
        app, tps = 0.0, 3.1
        brake_sw = 1 if c < 28.55 else 0
        brake_raw = clamp_int(
            620.0 * math.sin(clamp((c - 23.2) / 5.35, 0.0, 1.0) * math.pi), 0, 900
        )
        vdc_raw = 0x03 if brake_raw > 420 else 0x01
        gear, tgt_gear = _downshift_gear(vss)
        rpm = _rpm_for_gear(vss, gear)
        if 23.5 <= c < 26.8 and rpm > 1350.0:
            fuel_cut = _FUEL_CUT_ALL

    del t
    return _Kinematics(
        rpm=rpm,
        vss_kmh=vss,
        app_pct=app,
        tps_pct=tps,
        tcm_gear=gear,
        tcm_target_gear=tgt_gear,
        selector_raw=_SEL_D,
        active_map_index=active_map,
        launch_phase=_LAUNCH_IDLE,
        launch_reason=_ABORT_PEDAL_LOW,
        ascd_button=ascd_btn,
        dashboard_state=dash_state,
        fuel_inhibit_mask=fuel_cut,
        brake_switch=brake_sw,
        brake_pressure_raw=brake_raw,
        vdc_status_raw=vdc_raw,
        tcm_shift_flag=shift_flag,
        tcm_shift_raw=shift_raw,
        is_idle=False,
    )


def _compute_kinematics(c: float, t: float) -> _Kinematics:
    active_map, ascd_btn, dash_state = _ascd_and_map_state(c)
    if c < 2.2 or c >= 28.6:
        selector = (_SEL_P if c < 1.2 else _SEL_D) if c < 2.2 else (_SEL_D if c < 29.4 else _SEL_P)
        return _Kinematics(
            rpm=720.0 + 18.0 * math.sin(t * 2.4),
            vss_kmh=0.0,
            app_pct=0.0,
            tps_pct=3.2 + 0.2 * math.sin(t * 2.1),
            tcm_gear=1,
            tcm_target_gear=1,
            selector_raw=selector,
            active_map_index=active_map,
            launch_phase=_LAUNCH_IDLE,
            launch_reason=_ABORT_SPEED_LOW,
            ascd_button=ascd_btn,
            dashboard_state=dash_state,
            fuel_inhibit_mask=0,
            brake_switch=1,
            brake_pressure_raw=180 if c < 2.2 else 160,
            vdc_status_raw=0x01,
            tcm_shift_flag=0,
            tcm_shift_raw=0,
            is_idle=True,
        )
    if c < 16.2:
        return _kinematics_launch_and_pull(c, t, active_map, ascd_btn, dash_state)
    return _kinematics_cruise_and_brake(c, t, active_map, ascd_btn, dash_state)


def _compute_knock_state(
    c: float,
    *,
    is_idle: bool,
    initial_tick: bool,
    rpm: float,
    load_pct: float,
) -> tuple[float, int, int, int, tuple[int, int, int, int]]:
    if is_idle and not initial_tick:
        return (
            0.0,
            0,
            0,
            _SURFACE_HIGH_OCTANE,
            (
                _KNOCK_MARGIN_IDLE_RAW,
                _KNOCK_MARGIN_IDLE_RAW,
                _KNOCK_MARGIN_IDLE_RAW,
                _KNOCK_MARGIN_IDLE_RAW,
            ),
        )
    if 11.2 <= c < 12.8:
        env = math.sin(clamp((c - 11.2) / 1.6, 0.0, 1.0) * math.pi)
        knock_cnt = 2 if 11.2 <= c < 12.1 else 0
        surface = _SURFACE_HIGH_DETONATION if 11.5 <= c < 12.5 else _SURFACE_HIGH_OCTANE
        margins = (
            clamp_int(14.0 - 20.0 * env, -12, 48),
            clamp_int(22.0 - 10.0 * env, 4, 48),
            clamp_int(26.0 - 8.0 * env, 8, 48),
            clamp_int(30.0 - 6.0 * env, 12, 48),
        )
        return -3.25 * env, knock_cnt, (0x05 if knock_cnt > 0 else 0), surface, margins

    headroom = 44.0 - 0.12 * load_pct - 0.0012 * max(0.0, rpm - 720.0)
    margins = (
        clamp_int(headroom - 1.0, 22, 46),
        clamp_int(headroom, 23, 46),
        clamp_int(headroom + 1.0, 24, 47),
        clamp_int(headroom + 0.5, 23, 47),
    )
    return 0.0, 0, 0, _SURFACE_HIGH_OCTANE, margins


def _compute_fuel_cvtc(
    t: float,
    kin: _Kinematics,
    *,
    load_pct: float,
    bfs_ms: float,
    knock_surface: int,
) -> _FuelCvtcState:
    if kin.fuel_inhibit_mask == _FUEL_CUT_ALL:
        af_factor, afr_b1, afr_b2, inj_0, inj_1 = 1.0000, 20.10, 20.15, 0.0, 0.0
    else:
        af_factor = 1.0000 + 0.16 * _smoothstep(55.0, 95.0, load_pct)
        if knock_surface == _SURFACE_HIGH_DETONATION:
            af_factor = min(1.22, af_factor + 0.04)
        target_afr = 14.7 / af_factor
        afr_b1 = target_afr + 0.08 * math.sin(t * 3.1)
        afr_b2 = target_afr - 0.06 * math.cos(t * 2.7) + 0.05
        inj_base = clamp(bfs_ms * af_factor + 0.72, 1.8, 16.5)
        inj_0 = inj_base + 0.04 * math.sin(t * 2.0)
        inj_1 = inj_base - 0.03 * math.cos(t * 2.0)

    closed_loop = load_pct < 65.0 and kin.fuel_inhibit_mask == 0
    cvtc_in_tgt = (
        0.0
        if kin.is_idle
        else clamp(
            38.0 * _smoothstep(20.0, 85.0, load_pct) - 0.002 * max(0.0, kin.rpm - 5000.0),
            0.0,
            40.0,
        )
    )
    cvtc_ex_tgt = (
        0.0 if kin.is_idle else clamp(-22.0 * _smoothstep(25.0, 80.0, load_pct), -24.0, 0.0)
    )
    return _FuelCvtcState(
        af_state_factor=af_factor,
        afr_b1=afr_b1,
        afr_b2=afr_b2,
        inj_0_ms=inj_0,
        inj_1_ms=inj_1,
        stft_b1_pct=(1.6 * math.sin(t * 1.1) - 0.3) if closed_loop else 0.0,
        stft_b2_pct=(1.4 * math.sin(t * 1.1 + 0.4) + 0.25) if closed_loop else 0.0,
        ltft_b1_pct=-0.85 + 0.25 * math.sin(t * 0.15),
        ltft_b2_pct=-0.45 + 0.20 * math.cos(t * 0.13),
        cvtc_in_tgt=cvtc_in_tgt,
        cvtc_in_b1=cvtc_in_tgt - 0.4 * math.sin(t * 2.2),
        cvtc_in_b2=cvtc_in_tgt + 0.35 * math.cos(t * 1.9),
        cvtc_duty_b1=clamp(10.0 + 1.15 * cvtc_in_tgt + 2.0 * math.sin(t * 3.0), 8.0, 72.0),
        cvtc_duty_b2=clamp(10.0 + 1.15 * cvtc_in_tgt - 1.8 * math.cos(t * 2.7), 8.0, 72.0),
        cvtc_ex_tgt=cvtc_ex_tgt,
        cvtc_ex_b1=cvtc_ex_tgt + 0.3 * math.sin(t * 1.8),
        cvtc_ex_b2=cvtc_ex_tgt - 0.3 * math.cos(t * 1.6),
    )


def _compute_dynamics(
    c: float,
    vss: float,
    *,
    is_wot_low_gear: bool,
) -> tuple[float, int, float, float, float, float, float, float]:
    if 20.0 <= c < 23.2:
        phase = (c - 20.0) / 3.2
        angle = 44.0 * math.sin(phase * 2.0 * math.pi)
        rate_deg_s = abs(44.0 * (2.0 * math.pi / 3.2) * math.cos(phase * 2.0 * math.pi))
        steer_rate = clamp_int(rate_deg_s * 1.6, 0, 255)
        lat_g = 0.62 * math.sin(phase * 2.0 * math.pi)
        yaw = 17.5 * math.sin(phase * 2.0 * math.pi)
    else:
        angle = 0.8 * math.sin(c * 0.7) if vss > 5.0 else 0.0
        steer_rate = 2 if vss > 5.0 else 0
        lat_g = 0.01 * math.sin(c * 0.7) if vss > 5.0 else 0.0
        yaw = 0.25 * math.sin(c * 0.7) if vss > 5.0 else 0.0

    lr_delta = 0.012 * vss * (angle / 45.0)
    rear_slip = (0.026 * vss) if is_wot_low_gear else 0.0
    return (
        angle,
        steer_rate,
        lat_g,
        yaw,
        max(0.0, vss - lr_delta),
        max(0.0, vss + lr_delta),
        max(0.0, vss - lr_delta + rear_slip),
        max(0.0, vss + lr_delta + rear_slip * 1.05),
    )


def build_drive_state(elapsed_s: float, *, initial_tick: bool) -> DriveState:
    """Evaluate the deterministic 32s VQ HR drive cycle at ``elapsed_s``."""
    t = max(0.0, float(elapsed_s))
    c = t % VQ_DEMO_CYCLE_SECONDS
    kin = _compute_kinematics(c, t)

    load_pct = clamp(
        17.5 if kin.is_idle else (14.0 + 0.92 * kin.tps_pct + 0.002 * max(0.0, kin.rpm - 1000.0)),
        12.0,
        112.0,
    )
    bfs_ms = clamp(0.118 * load_pct, 1.4, 14.5)
    maf_total = clamp((kin.rpm / 720.0) * (load_pct / 18.0) * 4.2, 3.8, 225.0)
    maf_v_base = clamp(0.72 + 0.72 * math.log1p(maf_total * 0.65), 0.95, 4.45)

    knock_timing, knock_cnt, knock_mask, knock_surface, knock_margins = _compute_knock_state(
        c, is_idle=kin.is_idle, initial_tick=initial_tick, rpm=kin.rpm, load_pct=load_pct
    )
    base_timing = (
        14.0 if kin.is_idle else clamp(34.0 - 0.16 * load_pct + 0.0012 * kin.rpm, 12.0, 38.0)
    )
    final_timing = base_timing + knock_timing
    apc_command = -6.0 if kin.launch_phase == _LAUNCH_ACTIVE else final_timing
    fc = _compute_fuel_cvtc(t, kin, load_pct=load_pct, bfs_ms=bfs_ms, knock_surface=knock_surface)

    ratio = _GEAR_RATIOS.get(kin.tcm_gear, 1.0)
    tcm_out = clamp_int(kin.vss_kmh * 26.5, 0, 65000)
    tcm_turb = clamp_int(max(kin.rpm * 0.92, tcm_out * ratio), 400, 65000)
    torque_base = clamp_int(140.0 + 22.0 * load_pct, 100, 3800)
    angle, steer_rate, lat_g, yaw, ws_fl, ws_fr, ws_rl, ws_rr = _compute_dynamics(
        c, kin.vss_kmh, is_wot_low_gear=(6.2 <= c < 9.6)
    )

    return DriveState(
        kin=kin,
        fc=fc,
        thr_tgt_pct=clamp(kin.tps_pct + 1.2, 0.0, 100.0),
        maf_total_gps=maf_total,
        maf_b1_v=maf_v_base + 0.018 * math.sin(t * 1.7),
        maf_b2_v=maf_v_base - 0.016 * math.cos(t * 1.5),
        bfs_ms=bfs_ms,
        normalized_load_pct=load_pct,
        alpha_n_flow=clamp_int(18.0 + 2.05 * kin.tps_pct, 12, 240),
        request_flow=clamp_int(3500.0 + 530.0 * kin.tps_pct + 1.2 * kin.rpm, 3000, 62000),
        final_timing_deg=final_timing,
        apc_command_deg=apc_command,
        knock_timing_deg=knock_timing,
        knock_count=knock_cnt,
        knock_channel_mask=knock_mask,
        knock_surface_raw=knock_surface,
        knock_margins_raw=knock_margins,
        coolant_c=86.0 + 3.0 * (1.0 - math.exp(-t / 40.0)) + 0.5 * math.sin(t * 0.25),
        iat_c=30.0 + 3.0 * math.sin(t * 0.18) + (load_pct / 100.0) * 4.0,
        oil_c=91.0 + 7.0 * (1.0 - math.exp(-t / 55.0)) + 2.0 * (kin.rpm / 7200.0),
        battery_v=14.16 + 0.08 * math.sin(t * 0.7) - (0.08 if kin.is_idle else 0.0),
        tcm_output_speed=tcm_out,
        tcm_turbine_speed=tcm_turb,
        can_actual_torque=torque_base,
        can_request=clamp_int(torque_base + 80.0, 120, 3900),
        can_limited_request=clamp_int(
            torque_base - (260.0 if kin.tcm_shift_flag else 0.0), 80, 3850
        ),
        can_parallel_torque=clamp_int(torque_base * 0.88, 80, 3700),
        steering_deg=angle,
        steering_rate_raw=steer_rate,
        lateral_g=lat_g,
        yaw_rate_deg_s=yaw,
        wheel_fl_kmh=ws_fl,
        wheel_fr_kmh=ws_fr,
        wheel_rl_kmh=ws_rl,
        wheel_rr_kmh=ws_rr,
    )


__all__ = [
    "VQ_DEMO_CYCLE_SECONDS",
    "DriveState",
    "build_drive_state",
    "clamp",
    "clamp_int",
]
