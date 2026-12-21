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
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import can_telemetry, mlg_relation_audit, peak_trc_audit  # noqa: E402
from tools.logs.telemetry_model import (  # noqa: E402
    BASE_TICK_SECONDS,
    RPM_PER_COUNT,
    DashboardModel,
    FrameRecord,
)
from tools.logs.torque_scale_capture import (  # noqa: E402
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
    G,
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
from tools.logs.torque_scale_consult import (  # noqa: E402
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
from tools.logs.torque_scale_model import (  # noqa: E402
    _rpm,
    box_corners,
    candidate_grades,
    coast_grades,
    consistent_scale,
    flywheel_torque,
    gear_pair_scales,
    implied_grade,
    ratio_summary,
    remainder_pairs,
    segment_medians,
    segment_points,
    sensitivity,
    shift_instants,
)
from tools.mapkit import rom as romkit  # noqa: E402

__all__ = [
    "ACTUAL_TORQUE_ID",
    "BASE_AXIS_ADDRESS",
    "BASE_POINTS",
    "BASE_TABLE_ADDRESS",
    "BASE_TICK_SECONDS",
    "BFS_SCALER_ADDRESS",
    "BFS_TERM_NUMERATOR_ADDRESS",
    "CANDIDATE_SCALES_NM",
    "CANDIDATE_SCALE_NM",
    "CAN_TORQUE_DIVISOR",
    "CAN_TORQUE_INVALID",
    "CAN_TORQUE_ZERO",
    "COAST_MAX_APP1",
    "COAST_MIN_SECONDS",
    "COAST_MIN_SPEED_KMH",
    "COAST_WINDOW_SECONDS",
    "CONSULT_APP1_SPREAD",
    "CONSULT_LIMIT_KEYS",
    "CONSULT_MIN_DEMAND_POINTS",
    "CONSULT_MIN_SECONDS",
    "CONSULT_POINT_KEYS",
    "CONSULT_RPM_MATCH",
    "CONSULT_RPM_SPREAD",
    "CONSULT_TOLERANCE_S",
    "CONSULT_WORD_SPREAD",
    "COUPLING_RANGE",
    "FIT_HALF_SECONDS",
    "FULL_PEDAL_APP1",
    "LOCKED_GEAR",
    "LOCKED_MIN_SPEED_KMH",
    "LOCKED_RATIO_TOLERANCE",
    "LOCKED_WINDOW_SECONDS",
    "MANUAL_SELECTOR_GEAR",
    "MIN_POINT_RPM",
    "MIN_SEGMENT_SECONDS",
    "MIN_TIMING_RAW",
    "NOMINAL",
    "OLE_AUTOMATION_EPOCH",
    "POINT_STEP_SECONDS",
    "RE5R05A_RATIOS",
    "REMAINDER_MIN_APP1",
    "REMAINDER_MIN_TIMING_RAW",
    "ROOT",
    "RPM_BANDS",
    "RPM_PER_COUNT",
    "SELECTOR_NEUTRAL",
    "SHIFT_DROP_RPM_PER_S",
    "SHIFT_FIT_HALF_SECONDS",
    "SHIFT_GUARD_SECONDS",
    "TICK_MODULUS",
    "VEHICLE_BOX",
    "BaseTerm",
    "Capture",
    "ConsultLimits",
    "ConsultPoint",
    "DashboardModel",
    "FrameRecord",
    "G",
    "Point",
    "Sample",
    "Vehicle",
    "_optional",
    "_rpm",
    "_steady_usable",
    "_steady_values",
    "actual_torque_word",
    "audit",
    "box_corners",
    "can_telemetry",
    "candidate_grades",
    "classify_gear",
    "coast_grades",
    "consistent_scale",
    "consult_audit",
    "consult_lines",
    "engine_rad_per_metre",
    "flywheel_torque",
    "full_pedal_segments",
    "gear_pair_scales",
    "gear_speed_ratios",
    "hint_offset",
    "implied_grade",
    "line_fit",
    "load_consult_points",
    "locked_ratio",
    "main",
    "mlg_relation_audit",
    "nearest_steady",
    "new_tick_records",
    "peak_trc_audit",
    "ratio_summary",
    "read_capture",
    "read_mlg",
    "read_trc",
    "remainder_pairs",
    "request_torque_word",
    "result_lines",
    "romkit",
    "run_samples",
    "runs",
    "scale_fit",
    "segment_medians",
    "segment_points",
    "sensitivity",
    "sha256_file",
    "shift_instants",
    "steady_candidate",
    "steady_intervals",
    "stream_runs",
    "timed_samples",
    "trace_start",
    "word_torque",
]


def audit(
    image: Path, cruise: Path, captures: list[Path], remainder_captures: list[Path]
) -> dict[str, Any]:
    base_term = BaseTerm.from_image(image)
    cruise_capture = read_capture(cruise)
    locked = locked_ratio(cruise_capture.samples)
    if locked is None:
        raise ValueError(
            f"{cruise}: no converter-locked cruise: no {LOCKED_WINDOW_SECONDS:g} s "
            f"window at {LOCKED_MIN_SPEED_KMH:g} km/h or more keeps the stock RPM "
            f"per km/h within {LOCKED_RATIO_TOLERANCE:.1%}"
        )
    rpm_per_kmh = gear_speed_ratios(float(locked["median"]))
    pairs: list[tuple[float, float]] = []
    loaded: dict[Path, Capture] = {}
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
    points: list[Point] = []
    segments: list[dict[str, Any]] = []
    coasts: list[tuple[float, float, float, float]] = []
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
    bands: dict[tuple[int, int], tuple[int, int, float]] = {}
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
    word_gap = [p.net - p.actual_word_torque for p in points if p.actual_word_torque is not None]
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
        "word_point_count": len(word_gap),
        "word_gap_median": statistics.median(word_gap) if word_gap else None,
        "coast_windows": len(coasts),
        "coast_grade_range": (min(coast_values), max(coast_values)) if coasts else None,
        "coast_grade_median": statistics.median(coast_values) if coasts else None,
    }


def _toml(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key} = {_toml(item)}" for key, item in value.items()) + " }"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    return repr(value)


def result_lines(result: dict[str, Any]) -> list[str]:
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
