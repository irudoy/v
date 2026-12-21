"""Kinematic segmentation and longitudinal force-balance models for torque-scale audits."""

from __future__ import annotations

import functools
import itertools
import math
import statistics
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from tools.logs.telemetry_model import RPM_PER_COUNT
from tools.logs.torque_scale_capture import (
    CAN_TORQUE_INVALID,
    CANDIDATE_SCALE_NM,
    COAST_MAX_APP1,
    COAST_MIN_SECONDS,
    COAST_MIN_SPEED_KMH,
    COAST_WINDOW_SECONDS,
    COUPLING_RANGE,
    FIT_HALF_SECONDS,
    MANUAL_SELECTOR_GEAR,
    MIN_POINT_RPM,
    MIN_TIMING_RAW,
    NOMINAL,
    POINT_STEP_SECONDS,
    REMAINDER_MIN_APP1,
    REMAINDER_MIN_TIMING_RAW,
    SELECTOR_NEUTRAL,
    SHIFT_DROP_RPM_PER_S,
    SHIFT_FIT_HALF_SECONDS,
    SHIFT_GUARD_SECONDS,
    VEHICLE_BOX,
    BaseTerm,
    G,
    Point,
    Sample,
    Vehicle,
    classify_gear,
    engine_rad_per_metre,
    line_fit,
    stream_runs,
    word_torque,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence


def _rpm(sample: Sample) -> float:
    if sample.stock_rpm is None:
        raise ValueError("sample missing stock_rpm")
    return sample.stock_rpm


def shift_instants(samples: Sequence[Sample], start: float, end: float) -> list[float]:
    """Centres of 0.05 s fits whose engine speed falls faster than the shift threshold."""
    rpm_samples = [
        (s.seconds, s.stock_rpm)
        for s in samples
        if start - 0.1 <= s.seconds <= end + 0.1 and s.stock_rpm is not None
    ]
    ts = [t for t, _ in rpm_samples]
    rs = [r for _, r in rpm_samples]
    result: list[float] = []
    centre = start + SHIFT_FIT_HALF_SECONDS
    while centre <= end - SHIFT_FIT_HALF_SECONDS:
        fit = line_fit(ts, rs, centre, SHIFT_FIT_HALF_SECONDS)
        if fit and fit[1] < SHIFT_DROP_RPM_PER_S:
            result.append(centre)
        centre += 0.02
    return result


def segment_points(  # noqa: PLR0913, PLR0917
    capture_name: str,
    segment_index: int,
    samples: Sequence[Sample],
    start: float,
    end: float,
    rpm_per_kmh: Mapping[int, float],
    base_term: BaseTerm,
    remainder: float,
    *,
    step: float = POINT_STEP_SECONDS,
    half: float = FIT_HALF_SECONDS,
    coupling: tuple[float, float] = COUPLING_RANGE,
) -> list[Point]:
    """Smoothed kinematic points of one full-pedal segment outside gear changes."""
    inside = [s for s in samples if start <= s.seconds <= end]
    speed = [(s.seconds, s.speed_kmh / 3.6) for s in inside if s.speed_kmh is not None]
    speed_t = [t for t, _ in speed]
    speed_v = [v for _, v in speed]
    rpm_pairs = [(s.seconds, _rpm(s)) for s in inside if s.stock_rpm is not None]
    rpm_t = [t for t, _ in rpm_pairs]
    rpm_v = [r for _, r in rpm_pairs]
    shifts = shift_instants(samples, start, end)
    before, after = SHIFT_GUARD_SECONDS
    points: list[Point] = []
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
                valid_words = [
                    w
                    for s in window
                    if (w := s.actual_word) is not None and w != CAN_TORQUE_INVALID
                ]
                actual = (
                    statistics.fmean(word_torque(w) for w in valid_words)
                    if len(valid_words) == len(window)
                    else None
                )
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


def remainder_pairs(samples: Sequence[Sample], base_term: BaseTerm) -> list[tuple[float, float]]:
    """gross - base - 0x180 net for pedal-open samples outside torque reduction."""
    result: list[tuple[float, float]] = []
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


def _point_torque(point: Point, word: str) -> float:
    return float(getattr(point, word))


def flywheel_torque(
    point: Point, vehicle: Vehicle, rpm_per_kmh: Mapping[int, float], grade: float = 0.0
) -> float:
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


def implied_grade(
    point: Point,
    vehicle: Vehicle,
    rpm_per_kmh: Mapping[int, float],
    scale: float,
    word: str = "net",
) -> float:
    """Road grade (sine) that makes the force balance hold for a candidate scale."""
    torque = scale * _point_torque(point, word)
    k = vehicle.speed_scale
    rad_true = engine_rad_per_metre(rpm_per_kmh[point.gear]) * k
    at_zero = flywheel_torque(point, vehicle, rpm_per_kmh, 0.0)
    return (torque - at_zero) * rad_true * vehicle.efficiency / (vehicle.mass_kg * G)


def coast_grades(
    samples: Sequence[Sample], vehicle: Vehicle = NOMINAL
) -> list[tuple[float, float, float, float]]:
    """Grade (sine) of each 1 s window of neutral coasting at nominal road load."""
    flags = [
        s.selector == SELECTOR_NEUTRAL
        and s.speed_kmh is not None
        and s.speed_kmh >= COAST_MIN_SPEED_KMH
        and s.app1_raw <= COAST_MAX_APP1
        for s in samples
    ]
    result: list[tuple[float, float, float, float]] = []
    for start, stop in stream_runs(samples, flags):
        block = samples[start:stop]
        if block[-1].seconds - block[0].seconds < COAST_MIN_SECONDS:
            continue
        pairs = [(s.seconds, s.speed_kmh / 3.6) for s in block if s.speed_kmh is not None]
        ts = [t for t, _ in pairs]
        vs = [v for _, v in pairs]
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


def box_corners(
    box: Mapping[str, tuple[float, float]] = VEHICLE_BOX, nominal: Vehicle = NOMINAL
) -> Iterator[Vehicle]:
    names = list(box)
    for values in itertools.product(*(box[name] for name in names)):
        yield replace(nominal, **dict(zip(names, values, strict=True)))


def segment_medians(
    points: Sequence[Point], value: Callable[[Point], float]
) -> dict[tuple[str, int], float]:
    by_segment: dict[tuple[str, int], list[float]] = {}
    for point in points:
        by_segment.setdefault((point.capture, point.segment), []).append(value(point))
    return {key: statistics.median(values) for key, values in by_segment.items()}


def ratio_summary(
    points: Sequence[Point],
    vehicle: Vehicle,
    rpm_per_kmh: Mapping[int, float],
    scale: float = CANDIDATE_SCALE_NM,
    word: str = "net",
) -> tuple[float, dict[tuple[str, int], float]]:
    """Median over segments of the segment-median flywheel/candidate torque ratio."""
    medians = segment_medians(
        points,
        lambda p: flywheel_torque(p, vehicle, rpm_per_kmh) / (scale * _point_torque(p, word)),
    )
    return statistics.median(medians.values()), medians


def sensitivity(
    points: Sequence[Point],
    rpm_per_kmh: Mapping[int, float],
    box: Mapping[str, tuple[float, float]] = VEHICLE_BOX,
    nominal: Vehicle = NOMINAL,
) -> dict[str, tuple[float, ...]]:
    """Ratio summary with one constant at each end of its box range."""
    return {
        name: tuple(
            ratio_summary(points, replace(nominal, **{name: value}), rpm_per_kmh)[0]
            for value in ends
        )
        for name, ends in box.items()
    }


def candidate_grades(
    points: Sequence[Point],
    rpm_per_kmh: Mapping[int, float],
    scale: float,
    word: str = "net",
) -> dict[str, Any]:
    grades = segment_medians(points, lambda p: implied_grade(p, NOMINAL, rpm_per_kmh, scale, word))
    corner_medians: list[float] = []
    for vehicle in box_corners():
        medians = segment_medians(
            points,
            functools.partial(
                implied_grade, vehicle=vehicle, rpm_per_kmh=rpm_per_kmh, scale=scale, word=word
            ),
        )
        corner_medians.append(statistics.median(medians.values()))
    return {
        "segment_grade_nominal": grades,
        "median_grade_nominal": statistics.median(grades.values()),
        "median_grade_box": (min(corner_medians), max(corner_medians)),
    }


def consistent_scale(
    first: Sequence[Point],
    second: Sequence[Point],
    vehicle: Vehicle,
    rpm_per_kmh: Mapping[int, float],
    word: str = "net",
) -> float:
    """Scale at which two point sets imply the same mean road grade.

    The implied grade of a point is linear in the scale, so equal means give
    one scale. Two gears of one run share a stretch of road a few hundred
    metres long, which removes the grade from the comparison.
    """

    def coefficients(points: Sequence[Point]) -> tuple[float, float]:
        slope = statistics.fmean(
            _point_torque(p, word)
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


def gear_pair_scales(
    points: Sequence[Point], rpm_per_kmh: Mapping[int, float], minimum: int = 5
) -> list[dict[str, Any]]:
    """Grade-free scale of each pair of adjacent gears inside one segment."""
    result: list[dict[str, Any]] = []
    for key in sorted({(p.capture, p.segment) for p in points}, key=lambda k: k[1]):
        chosen = [p for p in points if (p.capture, p.segment) == key]
        gears = sorted({p.gear for p in chosen})
        for low, high in itertools.pairwise(gears):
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
