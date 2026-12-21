"""Audit code-level field relations inside a dashboard MLG recording.

The dashboard recorder stores every custom-telemetry channel as its raw wire
value, so a recording can be replayed against the exact JK08A formulas that
connect those values: the live intake-VTC duty pair against its duty command
latch, cam-position bytes against
their common targets, the MAF transfer chain, the J1979 Calculated Load byte,
the Base Fuel Schedule producer, the compensated injection words, the code
chain from the schedule to the pulse words, and the final timing to APC
command identity. Every relation is evaluated in raw
software units; the audit does not prove any physical unit.
"""

from __future__ import annotations

import argparse
import itertools
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import mlvlg  # noqa: E402
from tools.logs import telemetry_recording as recording  # noqa: E402
from tools.logs.load_axis_audit import (  # noqa: E402
    CALCULATED_LOAD_REFERENCE_ADDRESS,
    CALCULATED_LOAD_REFERENCE_POINTS,
    INTERNAL_LOAD_SCALER_ADDRESS,
    calculated_load_raw,
    interpolate_implicit_u16,
)
from tools.logs.mlg_relation_model import (  # noqa: E402
    AF_STATE_NEUTRAL,
    APC_COMMAND_BASE,
    BFS_E_ADDRESS,
    BFS_F_ADDRESS,
    BFS_FIXED_LIMIT,
    BFS_K_ADDRESS,
    BFS_OUTPUT_FACTOR,
    BFS_SPEED_FLOOR,
    CVTC_TOLERANCE,
    DUTY_TOLERANCE,
    KNOCK_EVENT_STEP,
    KNOCK_RECOVERY_STEP,
    LEGACY_CHANNEL_SOURCES,
    MAF_CURVE_B1_ADDRESS,
    MAF_CURVE_B2_ADDRESS,
    MAF_CURVE_POINTS,
    MAF_CURVE_STEP,
    MAF_DID_FACTOR_ADDRESS,
    MAF_SUM_OFFSET_ADDRESS,
    PULSE_GAIN_AFFINE_DIVISOR,
    PULSE_GAIN_AFFINE_OFFSET,
    PULSE_GAIN_AFFINE_SLOPE,
    PULSE_GAIN_CURVE_LIMIT,
    PULSE_GAIN_CURVE_POINTS,
    PULSE_GAIN_CURVE_STEP,
    PULSE_GAIN_LOAD_CURVE_ADDRESS,
    PULSE_GAIN_PRESSURE_ADDRESS,
    PULSE_GAIN_PRESSURE_DIVISOR,
    PULSE_GAIN_PRESSURE_SLOPE_ADDRESS,
    PULSE_GAIN_RAIL_ADDRESS,
    PULSE_GAIN_RATIO_FLOOR_ADDRESS,
    PULSE_GAIN_SCALAR_ADDRESS,
    PULSE_GAIN_SPEED_CURVE_ADDRESS,
    PULSE_GAIN_TEMPERATURE_CEILING_ADDRESS,
    PULSE_GAIN_TEMPERATURE_FLOOR_ADDRESS,
    PULSE_GAIN_TEMPERATURE_NUMERATOR,
    PULSE_GAIN_TEMPERATURE_OFFSET,
    PULSE_OPENING_BASE_ADDRESS,
    PULSE_OPENING_BATTERY_REFERENCE,
    PULSE_OPENING_SLOPE_ADDRESS,
    PULSE_PRECURSOR_FLOOR_ADDRESS,
    STFT_NEUTRAL,
    TRIM_NEUTRAL_SUM,
    Recording,
    RelationCalibration,
    _ints,
    _present,
    _sha256_file,
    _share,
    _source_by_channel_name,
    _values,
    bfs_reference_raw,
    common_pulse_gain_raw,
    engine_speed_counts,
    linear_fit,
    load_calibration,
    maf_total_raw,
    missing_channels,
    pearson,
    percentile_nearest_rank,
    pulse_reference_raw,
    read_recording,
    steady_mask,
)
from tools.logs.telemetry_model import rpm_counts  # noqa: E402
from tools.mapkit import rom as romkit  # noqa: E402

__all__ = [
    "AF_STATE_NEUTRAL",
    "APC_COMMAND_BASE",
    "BFS_E_ADDRESS",
    "BFS_FIXED_LIMIT",
    "BFS_F_ADDRESS",
    "BFS_K_ADDRESS",
    "BFS_OUTPUT_FACTOR",
    "BFS_SPEED_FLOOR",
    "CALCULATED_LOAD_REFERENCE_ADDRESS",
    "CALCULATED_LOAD_REFERENCE_POINTS",
    "CVTC_TOLERANCE",
    "DUTY_TOLERANCE",
    "INTERNAL_LOAD_SCALER_ADDRESS",
    "KNOCK_EVENT_STEP",
    "KNOCK_RECOVERY_STEP",
    "LEGACY_CHANNEL_SOURCES",
    "MAF_CURVE_B1_ADDRESS",
    "MAF_CURVE_B2_ADDRESS",
    "MAF_CURVE_POINTS",
    "MAF_CURVE_STEP",
    "MAF_DID_FACTOR_ADDRESS",
    "MAF_SUM_OFFSET_ADDRESS",
    "PULSE_GAIN_AFFINE_DIVISOR",
    "PULSE_GAIN_AFFINE_OFFSET",
    "PULSE_GAIN_AFFINE_SLOPE",
    "PULSE_GAIN_CURVE_LIMIT",
    "PULSE_GAIN_CURVE_POINTS",
    "PULSE_GAIN_CURVE_STEP",
    "PULSE_GAIN_LOAD_CURVE_ADDRESS",
    "PULSE_GAIN_PRESSURE_ADDRESS",
    "PULSE_GAIN_PRESSURE_DIVISOR",
    "PULSE_GAIN_PRESSURE_SLOPE_ADDRESS",
    "PULSE_GAIN_RAIL_ADDRESS",
    "PULSE_GAIN_RATIO_FLOOR_ADDRESS",
    "PULSE_GAIN_SCALAR_ADDRESS",
    "PULSE_GAIN_SPEED_CURVE_ADDRESS",
    "PULSE_GAIN_TEMPERATURE_CEILING_ADDRESS",
    "PULSE_GAIN_TEMPERATURE_FLOOR_ADDRESS",
    "PULSE_GAIN_TEMPERATURE_NUMERATOR",
    "PULSE_GAIN_TEMPERATURE_OFFSET",
    "PULSE_OPENING_BASE_ADDRESS",
    "PULSE_OPENING_BATTERY_REFERENCE",
    "PULSE_OPENING_SLOPE_ADDRESS",
    "PULSE_PRECURSOR_FLOOR_ADDRESS",
    "ROOT",
    "STFT_NEUTRAL",
    "TRIM_NEUTRAL_SUM",
    "Recording",
    "RelationCalibration",
    "_ints",
    "_present",
    "_sha256_file",
    "_share",
    "_source_by_channel_name",
    "_values",
    "audit_bfs_producer",
    "audit_calculated_load",
    "audit_cvtc_tracking",
    "audit_duty_pairs",
    "audit_injection_chain",
    "audit_injection_fit",
    "audit_maf_chain",
    "audit_recording",
    "audit_states",
    "audit_timing_command",
    "bfs_reference_raw",
    "calculated_load_raw",
    "common_pulse_gain_raw",
    "engine_speed_counts",
    "format_value",
    "interpolate_implicit_u16",
    "linear_fit",
    "load_calibration",
    "maf_total_raw",
    "main",
    "missing_channels",
    "mlvlg",
    "pearson",
    "percentile_nearest_rank",
    "pulse_reference_raw",
    "read_recording",
    "recording",
    "romkit",
    "rpm_counts",
    "steady_mask",
]


@dataclass(frozen=True)
class _ChainInputs:
    bfs: list[int | None]
    af_state: list[int | None]
    mask: list[int | None]
    iat: list[int | None]
    battery: list[int | None]
    rpm: list[int | None]


def audit_duty_pairs(recording_: Recording) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for bank in (1, 2):
        monitor = _ints(recording_, f"intake_cvtc_duty_b{bank}_raw")
        command = _ints(recording_, f"intake_cvtc_duty_command_b{bank}_raw")
        prefix = f"intake_duty_b{bank}"
        result[f"{prefix}_pair_available"] = monitor is not None and command is not None
        if monitor is None or command is None:
            continue
        pairs = [
            (m, c)
            for m, c in zip(monitor, command, strict=True)
            if m is not None and c is not None and m > 0 and c > 0
        ]
        result[f"{prefix}_monitor_max_raw"] = max(_values(monitor))
        result[f"{prefix}_command_max_raw"] = max(_values(command))
        result[f"{prefix}_nonzero_pair_count"] = len(pairs)
        if not pairs:
            continue
        differences = [m - c for m, c in pairs]
        result[f"{prefix}_monitor_minus_command_mean"] = statistics.fmean(differences)
        result[f"{prefix}_equal_share"] = _share(
            sum(1 for value in differences if value == 0), len(differences)
        )
        result[f"{prefix}_within_three_share"] = _share(
            sum(1 for value in differences if abs(value) <= DUTY_TOLERANCE),
            len(differences),
        )
        result[f"{prefix}_correlation"] = pearson(
            [float(m) for m, _ in pairs], [float(c) for _, c in pairs]
        )
    return result


def audit_cvtc_tracking(recording_: Recording, target_hold: int) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for family in ("intake", "exhaust"):
        target = _ints(recording_, f"{family}_cvtc_target_raw")
        if target is None:
            continue
        steady = steady_mask([target], target_hold)
        for bank in (1, 2):
            actual = _ints(recording_, f"{family}_cvtc_actual_b{bank}_raw")
            if actual is None:
                continue
            errors = [
                a - t
                for a, t, keep in zip(actual, target, steady, strict=True)
                if keep and a is not None and t is not None
            ]
            prefix = f"{family}_cvtc_b{bank}_steady_target"
            result[f"{prefix}_sample_count"] = len(errors)
            if not errors:
                continue
            result[f"{prefix}_within_two_share"] = _share(
                sum(1 for value in errors if abs(value) <= CVTC_TOLERANCE),
                len(errors),
            )
            result[f"{prefix}_error_p5"] = percentile_nearest_rank(errors, 5)
            result[f"{prefix}_error_p95"] = percentile_nearest_rank(errors, 95)
    return result


def audit_maf_chain(
    recording_: Recording, calibration: RelationCalibration, hold: int
) -> dict[str, Any]:
    maf_b1 = _ints(recording_, "maf_b1_raw")
    maf_b2 = _ints(recording_, "maf_b2_raw")
    total = _ints(recording_, "maf_total_raw")
    if maf_b1 is None or maf_b2 is None or total is None:
        return {}
    steady = steady_mask([maf_b1, maf_b2], hold)
    errors: list[int] = []
    ratios: list[float] = []
    for b1, b2, observed, keep in zip(maf_b1, maf_b2, total, steady, strict=True):
        if not keep or observed is None or b1 is None or b2 is None:
            continue
        output_a, output_b, predicted = maf_total_raw(calibration, b1, b2)
        errors.append(observed - predicted)
        if output_a + output_b:
            ratios.append(observed / (output_a + output_b))
    result: dict[str, Any] = {"maf_chain_steady_sample_count": len(errors)}
    if errors:
        result["maf_chain_exact_share"] = _share(
            sum(1 for value in errors if value == 0), len(errors)
        )
        result["maf_chain_within_one_share"] = _share(
            sum(1 for value in errors if abs(value) <= 1), len(errors)
        )
        result["maf_total_over_transfer_sum_median"] = statistics.median(ratios)
    return result


def audit_calculated_load(
    recording_: Recording, calibration: RelationCalibration
) -> dict[str, Any]:
    bfs = _ints(recording_, "bfs_raw")
    rpm = engine_speed_counts(recording_)
    load = _ints(recording_, "calculated_load_raw")
    if bfs is None or rpm is None or load is None:
        return {}
    predicted = [
        calculated_load_raw(b, r, calibration.calculated_load_reference)
        if b is not None and r is not None
        else None
        for b, r in zip(bfs, rpm, strict=True)
    ]
    result: dict[str, Any] = {}
    for lag, label in ((0, "same_record"), (1, "prior_record")):
        errors: list[int] = []
        for index in range(lag, len(load)):
            observed = load[index]
            expected = predicted[index - lag]
            if observed is not None and expected is not None:
                errors.append(observed - expected)
        result[f"calculated_load_{label}_comparison_count"] = len(errors)
        if errors:
            result[f"calculated_load_{label}_exact_share"] = _share(
                sum(1 for value in errors if value == 0), len(errors)
            )
            result[f"calculated_load_{label}_within_one_share"] = _share(
                sum(1 for value in errors if abs(value) <= 1), len(errors)
            )
    return result


def audit_bfs_producer(
    recording_: Recording, calibration: RelationCalibration, hold: int
) -> dict[str, Any]:
    maf_b1 = _ints(recording_, "maf_b1_raw")
    maf_b2 = _ints(recording_, "maf_b2_raw")
    bfs = _ints(recording_, "bfs_raw")
    rpm = engine_speed_counts(recording_)
    if maf_b1 is None or maf_b2 is None or bfs is None or rpm is None:
        return {}
    steady = steady_mask([maf_b1, maf_b2, rpm], hold)
    ratios: list[float] = []
    for b1, b2, observed, count, keep in zip(maf_b1, maf_b2, bfs, rpm, steady, strict=True):
        if not keep or observed is None or b1 is None or b2 is None or count is None:
            continue
        output_a, output_b, _total = maf_total_raw(calibration, b1, b2)
        reference = bfs_reference_raw(calibration, output_a + output_b, 2 * count)
        if reference:
            ratios.append(observed / reference)
    result: dict[str, Any] = {"bfs_steady_sample_count": len(ratios)}
    if ratios:
        result["bfs_over_producer_reference_median"] = statistics.median(ratios)
        result["bfs_over_producer_reference_p5"] = percentile_nearest_rank(ratios, 5)
        result["bfs_over_producer_reference_p95"] = percentile_nearest_rank(ratios, 95)
    return result


def audit_injection_fit(recording_: Recording) -> dict[str, Any]:
    bfs = _ints(recording_, "bfs_raw")
    af_state = _ints(recording_, "af_state_factor_raw")
    mask = _ints(recording_, "fuel_inhibit_mask")
    if bfs is None or af_state is None or mask is None:
        return {}
    result: dict[str, Any] = {}
    for bank, channel in ((1, 0), (2, 1)):
        stft = _ints(recording_, f"stft_b{bank}_raw")
        pulse = _ints(recording_, f"injection_{channel}_raw")
        if stft is None or pulse is None:
            continue
        xs: list[float] = []
        ys: list[float] = []
        for b, a, m, s, p in zip(bfs, af_state, mask, stft, pulse, strict=True):
            if b is None or a is None or m is None or s is None or p is None:
                continue
            if a != AF_STATE_NEUTRAL or m != 0 or p <= 0:
                continue
            xs.append(b * s / STFT_NEUTRAL / 2048 * 100)
            ys.append(float(p))
        prefix = f"injection_b{bank}_closed_loop"
        result[f"{prefix}_sample_count"] = len(xs)
        if len(xs) < 2:
            continue
        slope, intercept = linear_fit(xs, ys)
        result[f"{prefix}_slope"] = slope
        result[f"{prefix}_intercept_raw"] = intercept
        result[f"{prefix}_correlation"] = pearson(xs, ys)
    return result


def _steady_bfs_window(
    bfs: list[int | None], index: int, hold: int, tolerance: float
) -> int | None:
    window_raw = bfs[index - hold : index + 1]
    window = [value for value in window_raw if value is not None]
    if len(window) != len(window_raw):
        return None
    if max(window) - min(window) > tolerance * window[-1]:
        return None
    return window[-1]


def _audit_bank_injection_chain(
    inputs: _ChainInputs,
    calibration: RelationCalibration,
    bank_columns: tuple[list[int | None], list[int | None], list[int | None]],
    *,
    hold: int,
    tolerance: float,
) -> tuple[list[float], list[float], int]:
    stft, ltft, pulse = bank_columns
    ratios: list[float] = []
    gains: list[float] = []
    within_two_percent = 0
    for index in range(hold, len(inputs.bfs)):
        bfs_val = _steady_bfs_window(inputs.bfs, index, hold, tolerance)
        af_val = inputs.af_state[index]
        mask_val = inputs.mask[index]
        iat_val = inputs.iat[index]
        battery_val = inputs.battery[index]
        stft_val = stft[index]
        ltft_val = ltft[index]
        pulse_val = pulse[index]
        rpm_val = inputs.rpm[index]
        if (
            bfs_val is None
            or af_val != AF_STATE_NEUTRAL
            or mask_val != 0
            or iat_val is None
            or battery_val is None
            or stft_val is None
            or ltft_val is None
            or pulse_val is None
            or pulse_val <= 0
            or rpm_val is None
        ):
            continue
        gain = common_pulse_gain_raw(calibration, bfs_val, iat_val, min(0xFF, rpm_val >> 1))
        reference = pulse_reference_raw(calibration, bfs_val, gain, stft_val, ltft_val, battery_val)
        ratios.append(pulse_val / reference)
        gains.append(gain / 16384)
        within_two_percent += abs(pulse_val - reference) <= 0.02 * reference
    return ratios, gains, within_two_percent


def audit_injection_chain(
    recording_: Recording,
    calibration: RelationCalibration,
    hold: int,
    tolerance: float = 0.02,
) -> dict[str, Any]:
    """Replay the code chain from Base Fuel Schedule to both bank pulse words.

    A record qualifies when the schedule stays within the tolerance over the
    previous hold records, which keeps signed transient word 0xFFFF2300 and the
    rate-limited fuel multiplier out of the comparison.
    """
    if calibration.pulse_gain_pressure_slope:
        return {}
    bfs = _ints(recording_, "bfs_raw")
    af_state = _ints(recording_, "af_state_factor_raw")
    mask = _ints(recording_, "fuel_inhibit_mask")
    iat = _ints(recording_, "iat_raw")
    battery = _ints(recording_, "battery_voltage_raw")
    rpm = engine_speed_counts(recording_)
    if (
        bfs is None
        or af_state is None
        or mask is None
        or iat is None
        or battery is None
        or rpm is None
    ):
        return {}
    inputs = _ChainInputs(bfs, af_state, mask, iat, battery, rpm)
    result: dict[str, Any] = {}
    for bank, channel in ((1, 0), (2, 1)):
        stft = _ints(recording_, f"stft_b{bank}_raw")
        ltft = _ints(recording_, f"ltft_b{bank}_raw")
        pulse = _ints(recording_, f"injection_{channel}_raw")
        if stft is None or ltft is None or pulse is None:
            continue
        ratios, gains, within_two_percent = _audit_bank_injection_chain(
            inputs, calibration, (stft, ltft, pulse), hold=hold, tolerance=tolerance
        )
        prefix = f"injection_b{bank}_chain"
        result[f"{prefix}_sample_count"] = len(ratios)
        if not ratios:
            continue
        result[f"{prefix}_over_reference_median"] = statistics.median(ratios)
        result[f"{prefix}_over_reference_p5"] = percentile_nearest_rank(ratios, 5)
        result[f"{prefix}_over_reference_p95"] = percentile_nearest_rank(ratios, 95)
        result[f"{prefix}_within_two_percent_share"] = _share(within_two_percent, len(ratios))
        result[f"{prefix}_gain_median"] = statistics.median(gains)
        result[f"{prefix}_gain_range"] = [min(gains), max(gains)]
    return result


def audit_timing_command(recording_: Recording) -> dict[str, Any]:
    final = _ints(recording_, "final_timing_raw")
    command = _ints(recording_, "apc_command_raw")
    if final is None or command is None:
        return {}
    pairs = [(f, c) for f, c in zip(final, command, strict=True) if f is not None and c is not None]
    matches = sum(1 for f, c in pairs if (APC_COMMAND_BASE - f) & 0xFF == c)
    return {
        "final_timing_apc_pair_count": len(pairs),
        "final_timing_apc_identity_share": _share(matches, len(pairs)),
    }


def audit_states(recording_: Recording) -> dict[str, Any]:
    result: dict[str, Any] = {}
    mask = _ints(recording_, "fuel_inhibit_mask")
    if mask is not None:
        counts = Counter(_values(mask))
        result["fuel_inhibit_mask_values"] = sorted(counts)
        result["fuel_inhibit_full_mask_sample_count"] = counts.get(0x3F, 0)
    state = _ints(recording_, "knock_timing_state_raw")
    if state is not None:
        steps = Counter(
            curr - prev
            for prev, curr in itertools.pairwise(state)
            if prev is not None and curr is not None and curr != prev
        )
        result["knock_state_min"] = min(_values(state))
        result["knock_state_event_step_count"] = steps.get(KNOCK_EVENT_STEP, 0)
        result["knock_state_recovery_step_count"] = steps.get(KNOCK_RECOVERY_STEP, 0)
        result["knock_state_change_count"] = sum(steps.values())
    selected = _ints(recording_, "high_detonation_selected")
    if selected is not None:
        result["high_detonation_selected_count"] = sum(
            1 for value in selected if value is not None and value != 0
        )
    for bank in (1, 2):
        ltft = _ints(recording_, f"ltft_b{bank}_raw")
        if ltft is not None:
            result[f"ltft_b{bank}_values"] = sorted(set(_values(ltft)))
    for source, key in (
        ("coolant_raw", "coolant_raw_range"),
        ("iat_raw", "iat_raw_range"),
        ("battery_voltage_raw", "battery_raw_range"),
        ("injection_end_angle_raw", "injection_end_angle_raw_range"),
        ("transmission_reduction_state_raw", "transmission_reduction_state_raw_range"),
        ("torque_transition_state_raw", "torque_transition_state_raw_range"),
    ):
        column = _ints(recording_, source)
        if column is not None:
            values = _values(column)
            result[key] = [min(values), max(values)]
    return result


def audit_recording(
    recording_: Recording,
    calibration: RelationCalibration,
    *,
    hold: int = 6,
    target_hold: int = 100,
    schedule_hold: int = 50,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "capture_name": recording_.path.name,
        "capture_sha256": recording_.sha256,
        "calibration_image_sha256": calibration.image_sha256,
        "record_count": recording_.record_count,
        "steady_input_hold_records": hold,
        "steady_target_hold_records": target_hold,
        "steady_schedule_hold_records": schedule_hold,
    }
    result.update(audit_duty_pairs(recording_))
    result.update(audit_cvtc_tracking(recording_, target_hold))
    result.update(audit_maf_chain(recording_, calibration, hold))
    result.update(audit_calculated_load(recording_, calibration))
    result.update(audit_bfs_producer(recording_, calibration, hold))
    result.update(audit_injection_fit(recording_))
    result.update(audit_injection_chain(recording_, calibration, schedule_hold))
    result.update(audit_timing_command(recording_))
    result.update(audit_states(recording_))
    return result


def format_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.6f}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(format_value(item) for item in value) + "]"
    return '"' + str(value).replace('"', '\\"') + '"'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    parser.add_argument("--rom", default="JK08A")
    parser.add_argument("--calibration-image", type=Path)
    parser.add_argument("--hold", type=int, default=6)
    parser.add_argument("--target-hold", type=int, default=100)
    parser.add_argument("--schedule-hold", type=int, default=50)
    args = parser.parse_args(argv)
    calibration = load_calibration(args.rom, args.calibration_image)
    for index, log in enumerate(args.logs):
        if index:
            print()
        result = audit_recording(
            read_recording(log),
            calibration,
            hold=args.hold,
            target_hold=args.target_hold,
            schedule_hold=args.schedule_hold,
        )
        for key, value in result.items():
            print(f"{key} = {format_value(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
