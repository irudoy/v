#!/usr/bin/env python3
"""Bound the physical scale of the JK08A engine-torque domain with road runs.

Telemetry field `engine_torque_state_raw` carries gross engine-torque state
0xFFFF18CC. The net torque that frame 0x180 reports subtracts base term
0xFFFF2408, which the audit replays from the calibration image, and a small
remainder that the TRC captures measure against the 0x180 actual-torque word.
During full-pedal runs the audit derives the flywheel torque that the
longitudinal dynamics of the car require and reports its ratio to the net
word under the candidate scale, the range of that ratio over a box of vehicle
constants, and the road grade that each candidate scale would require.

Gear and converter state come from kinematics. A converter-clutch-locked
cruise in the top gear gives the engine speed per CAN km/h, and the RE5R05A
ratios scale it to the other gears. A point belongs to the gear whose turbine
speed divided by the engine speed lies inside the coupling range, where the
converter transmits torque without multiplication.

`--consult-points` compares steady CONSULT-III readings of the TCM data
monitor item ENGINE TORQUE with the 0x180 actual-torque word of a TRC
capture, and optional ENG TORQUE D readings with the 0x180 request word.
Each point names its capture and the local time or TRC offset of its
reading; the audit takes the steady interval nearest to it and fits the
readings against the raw counts of the words. Top-level keys of the point
file override the search radius and the steadiness thresholds; a point
without a steady interval reports the window that the thresholds reject by
the least.

The output is one `key = value` line per figure in TOML syntax.
"""

from __future__ import annotations

import argparse
from dataclasses import fields, replace
import itertools
import math
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import can_telemetry
from tools.logs import mlg_relation_audit
from tools.logs import peak_trc_audit
from tools.logs.telemetry_model import (
    BASE_TICK_SECONDS,
    DashboardModel,
    FrameRecord,
    RPM_PER_COUNT,
)
from tools.logs.torque_scale_capture import (
    ACTUAL_TORQUE_ID,
    BASE_AXIS_ADDRESS,
    BASE_POINTS,
    BASE_TABLE_ADDRESS,
    BFS_SCALER_ADDRESS,
    BFS_TERM_NUMERATOR_ADDRESS,
    CAN_TORQUE_DIVISOR,
    CAN_TORQUE_INVALID,
    CAN_TORQUE_ZERO,
    CANDIDATE_SCALE_NM,
    CANDIDATE_SCALES_NM,
    COAST_MAX_APP1,
    COAST_MIN_SECONDS,
    COAST_MIN_SPEED_KMH,
    COAST_WINDOW_SECONDS,
    COUPLING_RANGE,
    FIT_HALF_SECONDS,
    FULL_PEDAL_APP1,
    G,
    LOCKED_GEAR,
    LOCKED_MIN_SPEED_KMH,
    LOCKED_RATIO_TOLERANCE,
    LOCKED_WINDOW_SECONDS,
    MANUAL_SELECTOR_GEAR,
    MIN_POINT_RPM,
    MIN_SEGMENT_SECONDS,
    MIN_TIMING_RAW,
    NOMINAL,
    POINT_STEP_SECONDS,
    RE5R05A_RATIOS,
    REMAINDER_MIN_APP1,
    REMAINDER_MIN_TIMING_RAW,
    RPM_BANDS,
    SELECTOR_NEUTRAL,
    SHIFT_DROP_RPM_PER_S,
    SHIFT_FIT_HALF_SECONDS,
    SHIFT_GUARD_SECONDS,
    TICK_MODULUS,
    VEHICLE_BOX,
    BaseTerm,
    Capture,
    Point,
    Sample,
    Vehicle,
    _optional,
    actual_torque_word,
    classify_gear,
    engine_rad_per_metre,
    full_pedal_segments,
    gear_speed_ratios,
    line_fit,
    locked_ratio,
    new_tick_records,
    read_capture,
    read_mlg,
    read_trc,
    request_torque_word,
    run_samples,
    runs,
    sha256_file,
    stream_runs,
    timed_samples,
    word_torque,
)
from tools.logs.torque_scale_consult import (
    CONSULT_APP1_SPREAD,
    CONSULT_LIMIT_KEYS,
    CONSULT_MIN_DEMAND_POINTS,
    CONSULT_MIN_SECONDS,
    CONSULT_POINT_KEYS,
    CONSULT_RPM_MATCH,
    CONSULT_RPM_SPREAD,
    CONSULT_TOLERANCE_S,
    CONSULT_WORD_SPREAD,
    OLE_AUTOMATION_EPOCH,
    ConsultLimits,
    ConsultPoint,
    _steady_usable,
    _steady_values,
    consult_audit,
    consult_lines,
    hint_offset,
    load_consult_points,
    nearest_steady,
    scale_fit,
    steady_candidate,
    steady_intervals,
    trace_start,
)
from tools.mapkit import rom as romkit


def _rpm(sample: Sample) -> float:
    return sample.stock_rpm


def shift_instants(samples, start, end):
    """Centres of 0.05 s fits whose engine speed falls faster than the shift threshold."""
    ts = [s.seconds for s in samples if start - 0.1 <= s.seconds <= end + 0.1]
    rs = [_rpm(s) for s in samples if start - 0.1 <= s.seconds <= end + 0.1]
    result = []
    centre = start + SHIFT_FIT_HALF_SECONDS
    while centre <= end - SHIFT_FIT_HALF_SECONDS:
        fit = line_fit(ts, rs, centre, SHIFT_FIT_HALF_SECONDS)
        if fit and fit[1] < SHIFT_DROP_RPM_PER_S:
            result.append(centre)
        centre += 0.02
    return result


def segment_points(
    capture_name,
    segment_index,
    samples,
    start,
    end,
    rpm_per_kmh,
    base_term: BaseTerm,
    remainder: float,
    *,
    step=POINT_STEP_SECONDS,
    half=FIT_HALF_SECONDS,
    coupling=COUPLING_RANGE,
):
    """Smoothed kinematic points of one full-pedal segment outside gear changes."""
    inside = [s for s in samples if start <= s.seconds <= end]
    speed = [(s.seconds, s.speed_kmh / 3.6) for s in inside if s.speed_kmh is not None]
    speed_t = [t for t, _ in speed]
    speed_v = [v for _, v in speed]
    rpm_t = [s.seconds for s in inside]
    rpm_v = [_rpm(s) for s in inside]
    shifts = shift_instants(samples, start, end)
    before, after = SHIFT_GUARD_SECONDS
    points = []
    centre = start + half
    while centre <= end - half + 1e-9:
        window = [s for s in inside if abs(s.seconds - centre) <= half]
        speed_fit = line_fit(speed_t, speed_v, centre, half)
        rpm_fit = line_fit(rpm_t, rpm_v, centre, half)
        near_shift = any(f - before <= centre <= f + after for f in shifts)
        if (
            window
            and speed_fit
            and rpm_fit
            and not near_shift
            and min(s.timing_raw for s in window) >= MIN_TIMING_RAW
            and not any(s.fuel_inhibit_mask for s in window)
            and rpm_fit[0] >= MIN_POINT_RPM
        ):
            state = classify_gear(speed_fit[0] * 3.6, rpm_fit[0], rpm_per_kmh, coupling)
            manual = {MANUAL_SELECTOR_GEAR.get(s.selector) for s in window}
            if state is not None and len(manual) == 1 and manual != {None}:
                # A manual position holds its gear: a coupled lower-gear match
                # is a converter multiplying in the held gear.
                if state[0] != next(iter(manual)):
                    state = None
            elif state is not None and len(manual) > 1:
                state = None
            if state is not None:
                gross = statistics.fmean(s.torque_raw for s in window)
                base = statistics.fmean(base_term.value(s.rpm_raw, s.bfs_raw) for s in window)
                words = [s.actual_word for s in window]
                actual = None
                if all(w is not None and w != CAN_TORQUE_INVALID for w in words):
                    actual = statistics.fmean(word_torque(w) for w in words)
                points.append(
                    Point(
                        capture=capture_name,
                        segment=segment_index,
                        seconds=centre,
                        speed_mps=speed_fit[0],
                        accel=speed_fit[1],
                        rpm=rpm_fit[0],
                        engine_accel=rpm_fit[1] * 2 * math.pi / 60,
                        gear=state[0],
                        speed_ratio=state[1],
                        gross=gross,
                        base=base,
                        net=gross - base - remainder,
                        actual_word_torque=actual,
                    )
                )
        centre += step
    return points


def remainder_pairs(samples, base_term: BaseTerm):
    """gross - base - 0x180 net for pedal-open samples outside torque reduction."""
    result = []
    for sample in samples:
        word = sample.actual_word
        if word is None or word == CAN_TORQUE_INVALID:
            continue
        if sample.app1_raw < REMAINDER_MIN_APP1 or sample.timing_raw < REMAINDER_MIN_TIMING_RAW:
            continue
        if sample.fuel_inhibit_mask:
            continue
        base = base_term.value(sample.rpm_raw, sample.bfs_raw)
        result.append(
            (sample.rpm_raw * RPM_PER_COUNT, sample.torque_raw - base - word_torque(word))
        )
    return result


def flywheel_torque(point: Point, vehicle: Vehicle, rpm_per_kmh, grade=0.0) -> float:
    """Flywheel torque (Nm) that the force balance of one point requires.

    grade is the sine of the road angle, positive uphill. speed_scale is CAN
    speed divided by true speed.
    """
    k = vehicle.speed_scale
    rad_can = engine_rad_per_metre(rpm_per_kmh[point.gear])
    rad_true = rad_can * k
    speed = point.speed_mps / k
    accel = point.accel / k
    force = (
        (vehicle.mass_kg + vehicle.rotating_mass_kg) * accel
        + vehicle.rolling_n
        + vehicle.aero_n_per_m2s2 * speed * speed
        + vehicle.mass_kg * G * grade
    )
    turbine_accel = rad_can * point.accel
    return (
        force / (rad_true * vehicle.efficiency)
        + vehicle.engine_inertia * point.engine_accel
        + vehicle.turbine_inertia * turbine_accel
    )


def implied_grade(point: Point, vehicle: Vehicle, rpm_per_kmh, scale: float, word="net") -> float:
    """Road grade (sine) that makes the force balance hold for a candidate scale."""
    torque = scale * getattr(point, word)
    k = vehicle.speed_scale
    rad_true = engine_rad_per_metre(rpm_per_kmh[point.gear]) * k
    at_zero = flywheel_torque(point, vehicle, rpm_per_kmh, 0.0)
    return (torque - at_zero) * rad_true * vehicle.efficiency / (vehicle.mass_kg * G)


def coast_grades(samples, vehicle: Vehicle = NOMINAL):
    """Grade (sine) of each 1 s window of neutral coasting at nominal road load."""
    flags = [
        s.selector == SELECTOR_NEUTRAL
        and s.speed_kmh is not None
        and s.speed_kmh >= COAST_MIN_SPEED_KMH
        and s.app1_raw <= COAST_MAX_APP1
        for s in samples
    ]
    result = []
    for start, stop in stream_runs(samples, flags):
        block = samples[start:stop]
        if block[-1].seconds - block[0].seconds < COAST_MIN_SECONDS:
            continue
        ts = [s.seconds for s in block]
        vs = [s.speed_kmh / 3.6 for s in block]
        centre = ts[0] + COAST_WINDOW_SECONDS / 2
        while centre <= ts[-1] - COAST_WINDOW_SECONDS / 2:
            fit = line_fit(ts, vs, centre, COAST_WINDOW_SECONDS / 2)
            if fit:
                speed, accel = fit
                load = vehicle.rolling_n + vehicle.aero_n_per_m2s2 * speed * speed
                grade = -((vehicle.mass_kg + vehicle.rotating_mass_kg) * accel + load) / (
                    vehicle.mass_kg * G
                )
                result.append((centre, speed * 3.6, accel, grade))
            centre += COAST_WINDOW_SECONDS
    return result


def box_corners(box=VEHICLE_BOX, nominal=NOMINAL):
    names = list(box)
    for values in itertools.product(*(box[name] for name in names)):
        yield replace(nominal, **dict(zip(names, values)))


def segment_medians(points, value):
    by_segment = {}
    for point in points:
        by_segment.setdefault((point.capture, point.segment), []).append(value(point))
    return {key: statistics.median(values) for key, values in by_segment.items()}


def ratio_summary(points, vehicle, rpm_per_kmh, scale=CANDIDATE_SCALE_NM, word="net"):
    """Median over segments of the segment-median flywheel/candidate torque ratio."""
    medians = segment_medians(
        points,
        lambda p: flywheel_torque(p, vehicle, rpm_per_kmh) / (scale * getattr(p, word)),
    )
    return statistics.median(medians.values()), medians


def sensitivity(points, rpm_per_kmh, box=VEHICLE_BOX, nominal=NOMINAL):
    """Ratio summary with one constant at each end of its box range."""
    return {
        name: tuple(
            ratio_summary(points, replace(nominal, **{name: value}), rpm_per_kmh)[0]
            for value in ends
        )
        for name, ends in box.items()
    }


def candidate_grades(points, rpm_per_kmh, scale, word="net"):
    grades = segment_medians(points, lambda p: implied_grade(p, NOMINAL, rpm_per_kmh, scale, word))
    corner_medians = []
    for vehicle in box_corners():
        medians = segment_medians(
            points, lambda p: implied_grade(p, vehicle, rpm_per_kmh, scale, word)
        )
        corner_medians.append(statistics.median(medians.values()))
    return {
        "segment_grade_nominal": grades,
        "median_grade_nominal": statistics.median(grades.values()),
        "median_grade_box": (min(corner_medians), max(corner_medians)),
    }


def consistent_scale(first, second, vehicle, rpm_per_kmh, word="net"):
    """Scale at which two point sets imply the same mean road grade.

    The implied grade of a point is linear in the scale, so equal means give
    one scale. Two gears of one run share a stretch of road a few hundred
    metres long, which removes the grade from the comparison.
    """

    def coefficients(points):
        slope = statistics.fmean(
            getattr(p, word)
            * engine_rad_per_metre(rpm_per_kmh[p.gear])
            * vehicle.speed_scale
            * vehicle.efficiency
            / (vehicle.mass_kg * G)
            for p in points
        )
        offset = statistics.fmean(implied_grade(p, vehicle, rpm_per_kmh, 0.0, word) for p in points)
        return slope, offset

    slope_a, offset_a = coefficients(first)
    slope_b, offset_b = coefficients(second)
    return (offset_b - offset_a) / (slope_a - slope_b)


def gear_pair_scales(points, rpm_per_kmh, minimum=5):
    """Grade-free scale of each pair of adjacent gears inside one segment."""
    result = []
    for key in sorted({(p.capture, p.segment) for p in points}, key=lambda k: k[1]):
        chosen = [p for p in points if (p.capture, p.segment) == key]
        gears = sorted({p.gear for p in chosen})
        for low, high in zip(gears, gears[1:]):
            first = [p for p in chosen if p.gear == low]
            second = [p for p in chosen if p.gear == high]
            if len(first) < minimum or len(second) < minimum:
                continue
            corners = [consistent_scale(first, second, v, rpm_per_kmh) for v in box_corners()]
            result.append(
                {
                    "capture": key[0],
                    "segment": key[1],
                    "gears": (low, high),
                    "points": (len(first), len(second)),
                    "scale_nominal": consistent_scale(first, second, NOMINAL, rpm_per_kmh),
                    "scale_box": (min(corners), max(corners)),
                }
            )
    return result


def audit(image: Path, cruise: Path, captures: list[Path], remainder_captures: list[Path]):
    base_term = BaseTerm.from_image(image)
    cruise_capture = read_capture(cruise)
    locked = locked_ratio(cruise_capture.samples)
    if locked is None:
        raise ValueError(
            f"{cruise}: no converter-locked cruise: no {LOCKED_WINDOW_SECONDS:g} s "
            f"window at {LOCKED_MIN_SPEED_KMH:g} km/h or more keeps the stock RPM "
            f"per km/h within {LOCKED_RATIO_TOLERANCE:.1%}"
        )
    rpm_per_kmh = gear_speed_ratios(locked["median"])
    pairs = []
    loaded = {}
    for path in remainder_captures:
        loaded[path] = read_capture(path)
        pairs.extend(remainder_pairs(loaded[path].samples, base_term))
    if not pairs:
        named = ", ".join(str(path) for path in remainder_captures)
        raise ValueError(
            f"{named}: no valid 0x180 actual-torque word at open pedal outside "
            "torque reduction, so the remainder has no pair"
        )
    remainder = statistics.median(value for _, value in pairs)
    points = []
    segments = []
    coasts = []
    for path in captures:
        capture = loaded.get(path) or read_capture(path)
        for samples in run_samples(capture):
            coasts.extend(coast_grades(samples))
            for start, end in full_pedal_segments(samples):
                index = len(segments)
                found = segment_points(
                    path.name, index, samples, start, end, rpm_per_kmh, base_term, remainder
                )
                origin = (
                    capture.samples[0].seconds
                    if capture.samples[0].run == samples[0].run
                    else samples[0].seconds
                )
                segments.append(
                    {
                        "capture": path.name,
                        "sha256": capture.sha256,
                        "start": start - origin,
                        "end": end - origin,
                        "points": len(found),
                        "gears": sorted({p.gear for p in found}),
                    }
                )
                points.extend(found)
    nominal, per_segment = ratio_summary(points, NOMINAL, rpm_per_kmh)
    corners = [ratio_summary(points, vehicle, rpm_per_kmh)[0] for vehicle in box_corners()]
    gross_nominal, _ = ratio_summary(points, NOMINAL, rpm_per_kmh, word="gross")
    bands = {}
    for gear in sorted({p.gear for p in points}):
        for low in RPM_BANDS:
            chosen = [p for p in points if p.gear == gear and low <= p.rpm < low + 500]
            if len(chosen) < 5:
                continue
            _, medians = ratio_summary(chosen, NOMINAL, rpm_per_kmh)
            bands[(gear, low)] = (len(chosen), len(medians), statistics.median(medians.values()))
    candidates = {
        scale: candidate_grades(points, rpm_per_kmh, scale) for scale in CANDIDATE_SCALES_NM
    }
    gross_candidate = candidate_grades(points, rpm_per_kmh, CANDIDATE_SCALE_NM, "gross")
    word_points = [p for p in points if p.actual_word_torque is not None]
    word_gap = [p.net - p.actual_word_torque for p in word_points]
    coast_values = [g for *_, g in coasts]
    return {
        "locked": locked,
        "rpm_per_kmh": rpm_per_kmh,
        "remainder_pairs": len(pairs),
        "remainder": remainder,
        "segments": segments,
        "points": points,
        "ratio_nominal": nominal,
        "ratio_per_segment": per_segment,
        "ratio_box": (min(corners), max(corners)),
        "ratio_gross_nominal": gross_nominal,
        "bands": bands,
        "candidates": candidates,
        "gross_candidate": gross_candidate,
        "sensitivity": sensitivity(points, rpm_per_kmh),
        "gear_pairs": gear_pair_scales(points, rpm_per_kmh),
        "word_point_count": len(word_points),
        "word_gap_median": statistics.median(word_gap) if word_gap else None,
        "coast_windows": len(coasts),
        "coast_grade_range": (min(coast_values), max(coast_values)) if coasts else None,
        "coast_grade_median": statistics.median(coast_values) if coasts else None,
    }


def _toml(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key} = {_toml(item)}" for key, item in value.items()) + " }"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    return repr(value)


def result_lines(result):
    """Figures of one audit as `key = value` lines in TOML syntax."""
    locked = result["locked"]
    segments = result["segments"]
    keys = [(s["capture"], index) for index, s in enumerate(segments)]
    ratios = result["ratio_per_segment"]
    candidates = result["candidates"]
    gross = result["gross_candidate"]
    pairs = result["gear_pairs"]
    figures = {
        "locked_window_count": locked["window_count"],
        "locked_rpm_per_kmh": round(locked["median"], 3),
        "gear_rpm_per_kmh": [round(value, 3) for value in result["rpm_per_kmh"].values()],
        "remainder_sample_count": result["remainder_pairs"],
        "net_remainder_raw": round(result["remainder"], 1),
        "segment_capture_name": [s["capture"] for s in segments],
        "segment_start_seconds": [round(s["start"], 2) for s in segments],
        "segment_end_seconds": [round(s["end"], 2) for s in segments],
        "segment_point_count": [s["points"] for s in segments],
        "segment_gears": [s["gears"] for s in segments],
        "point_count": len(result["points"]),
        "ratio_nominal": round(result["ratio_nominal"], 3),
        "ratio_box": [round(value, 3) for value in result["ratio_box"]],
        "ratio_by_segment": [round(ratios[key], 3) for key in keys if key in ratios],
        "gross_ratio_nominal": round(result["ratio_gross_nominal"], 3),
        "band_gear": [gear for gear, _ in sorted(result["bands"])],
        "band_rpm_low": [low for _, low in sorted(result["bands"])],
        "band_point_count": [result["bands"][key][0] for key in sorted(result["bands"])],
        "band_ratio": [round(result["bands"][key][2], 3) for key in sorted(result["bands"])],
        "candidate_scales_nm_per_raw": list(CANDIDATE_SCALES_NM),
        "candidate_median_grade_percent": [
            round(100 * candidates[scale]["median_grade_nominal"], 2)
            for scale in CANDIDATE_SCALES_NM
        ],
        "candidate_median_grade_percent_box": [
            [round(100 * value, 2) for value in candidates[scale]["median_grade_box"]]
            for scale in CANDIDATE_SCALES_NM
        ],
        "candidate_segment_grade_percent": [
            [
                round(100 * candidates[scale]["segment_grade_nominal"][key], 2)
                for key in keys
                if key in candidates[scale]["segment_grade_nominal"]
            ]
            for scale in CANDIDATE_SCALES_NM
        ],
        "gross_median_grade_percent": round(100 * gross["median_grade_nominal"], 2),
        "gross_median_grade_percent_box": [
            round(100 * value, 2) for value in gross["median_grade_box"]
        ],
        "gear_pair_segment": [row["segment"] for row in pairs],
        "gear_pair_gears": [list(row["gears"]) for row in pairs],
        "gear_pair_point_count": [list(row["points"]) for row in pairs],
        "gear_pair_scale_nominal": [round(row["scale_nominal"], 4) for row in pairs],
        "gear_pair_scale_box": [[round(value, 4) for value in row["scale_box"]] for row in pairs],
        "sensitivity_ratio": {
            name: [round(value, 3) for value in ends]
            for name, ends in result["sensitivity"].items()
        },
        "word_point_count": result["word_point_count"],
        "coast_window_count": result["coast_windows"],
    }
    if result["word_gap_median"] is not None:
        figures["word_gap_median_raw"] = round(result["word_gap_median"], 1)
    if result["coast_grade_range"]:
        figures["coast_grade_percent_range"] = [
            round(100 * value, 2) for value in result["coast_grade_range"]
        ]
        figures["coast_grade_percent_median"] = round(100 * result["coast_grade_median"], 2)
    return [f"{key} = {_toml(value)}" for key, value in figures.items()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="*", type=Path)
    parser.add_argument("--calibration-image", type=Path)
    parser.add_argument("--cruise", type=Path, help="converter-locked top-gear cruise capture")
    parser.add_argument(
        "--remainder",
        type=Path,
        action="append",
        default=[],
        help="TRC capture with 0x180 frames for the net remainder",
    )
    parser.add_argument(
        "--consult-points", type=Path, help="TOML file of steady CONSULT ENGINE TORQUE readings"
    )
    args = parser.parse_args(argv)
    road = bool(args.captures or args.calibration_image or args.cruise or args.remainder)
    if road and not (args.captures and args.calibration_image and args.cruise and args.remainder):
        parser.error("road runs need captures, --calibration-image, --cruise and --remainder")
    if not road and args.consult_points is None:
        parser.error("state road runs or --consult-points")
    if road:
        for line in result_lines(
            audit(args.calibration_image, args.cruise, args.captures, args.remainder)
        ):
            print(line)
    if args.consult_points is not None:
        for line in consult_lines(consult_audit(args.consult_points)):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
