"""CONSULT-III Plus steady-point comparison against 0x180 torque words."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import math
from pathlib import Path
import statistics
import tomllib

from tools.logs import mlg_relation_audit
from tools.logs import peak_trc_audit
from tools.logs.telemetry_model import RPM_PER_COUNT
from tools.logs.torque_scale_capture import (
    CANDIDATE_SCALES_NM,
    CAN_TORQUE_INVALID,
    Capture,
    _optional,
    read_trc,
    word_torque,
)

# Steady CONSULT points against the 0x180 words.
CONSULT_TOLERANCE_S = 15.0
CONSULT_MIN_SECONDS = 2.0
CONSULT_WORD_SPREAD = 2
CONSULT_RPM_SPREAD = 100.0
CONSULT_APP1_SPREAD = 20
CONSULT_RPM_MATCH = 100.0
CONSULT_MIN_DEMAND_POINTS = 3
# Top-level keys of a point file that override the radius and thresholds.
CONSULT_LIMIT_KEYS = {
    "tolerance_s": float,
    "min_seconds": float,
    "word_spread": int,
    "rpm_spread": float,
    "app1_spread": int,
}
CONSULT_POINT_KEYS = frozenset(
    {
        "capture",
        "time",
        "offset_s",
        "engine_torque_nm",
        "eng_torque_d_nm",
        "engine_speed_rpm",
        "gear",
        "note",
    }
)
OLE_AUTOMATION_EPOCH = datetime(1899, 12, 30)


@dataclass(frozen=True)
class ConsultLimits:
    """Search radius and steadiness thresholds of a CONSULT point file."""

    tolerance_s: float = CONSULT_TOLERANCE_S
    min_seconds: float = CONSULT_MIN_SECONDS
    word_spread: int = CONSULT_WORD_SPREAD
    rpm_spread: float = CONSULT_RPM_SPREAD
    app1_spread: int = CONSULT_APP1_SPREAD

    @property
    def spreads(self) -> tuple[float, float, float]:
        return (self.word_spread, self.rpm_spread, self.app1_spread)


@dataclass(frozen=True)
class ConsultPoint:
    capture: Path
    time: str | None
    offset_s: float | None
    engine_torque_nm: float
    eng_torque_d_nm: float | None = None
    engine_speed_rpm: float | None = None
    gear: int | None = None
    note: str = ""


def load_consult_points(path: Path) -> tuple[ConsultLimits, list[ConsultPoint]]:
    """The search radius, the steadiness thresholds, and the points of a
    CONSULT point file.

    A relative capture path resolves against the directory of the file.
    """
    path = Path(path)
    with path.open("rb") as source:
        data = tomllib.load(source)
    unknown = set(data) - {*CONSULT_LIMIT_KEYS, "point"}
    if unknown:
        raise ValueError(f"{path}: unknown keys {', '.join(sorted(unknown))}")
    limits = ConsultLimits(
        **{key: kind(data[key]) for key, kind in CONSULT_LIMIT_KEYS.items() if key in data}
    )
    if limits.tolerance_s <= 0 or limits.min_seconds <= 0 or min(limits.spreads) < 0:
        raise ValueError(
            f"{path}: tolerance_s and min_seconds must be positive, spreads non-negative"
        )
    points = []
    for index, row in enumerate(data.get("point", [])):
        where = f"{path}: point {index + 1}"
        unknown = set(row) - CONSULT_POINT_KEYS
        if unknown:
            raise ValueError(f"{where}: unknown keys {', '.join(sorted(unknown))}")
        if "capture" not in row or "engine_torque_nm" not in row:
            raise ValueError(f"{where}: capture and engine_torque_nm are required")
        if ("time" in row) == ("offset_s" in row):
            raise ValueError(f"{where}: state exactly one of time and offset_s")
        capture = Path(row["capture"])
        if not capture.is_absolute():
            capture = path.parent / capture
        points.append(
            ConsultPoint(
                capture=capture,
                time=str(row["time"]) if "time" in row else None,
                offset_s=float(row["offset_s"]) if "offset_s" in row else None,
                engine_torque_nm=float(row["engine_torque_nm"]),
                eng_torque_d_nm=_optional(row.get("eng_torque_d_nm"), float),
                engine_speed_rpm=_optional(row.get("engine_speed_rpm"), float),
                gear=_optional(row.get("gear"), int),
                note=str(row.get("note", "")),
            )
        )
    if not points:
        raise ValueError(f"{path}: no [[point]]")
    return limits, points


def trace_start(path: Path) -> datetime:
    """The local wall-clock start of a TRC from its OLE Automation $STARTTIME."""
    header = peak_trc_audit.read_header(path)
    if header.start_time is None:
        raise ValueError(f"{path}: TRC does not declare $STARTTIME")
    return OLE_AUTOMATION_EPOCH + timedelta(days=float(header.start_time))


def hint_offset(point: ConsultPoint, start: datetime) -> float:
    """TRC offset of a point: its offset, or its local time of day on the day
    of the capture start, a later day when it precedes the start by more
    than twelve hours."""
    if point.offset_s is not None:
        return point.offset_s
    moment = datetime.combine(start.date(), time.fromisoformat(point.time))
    offset = (moment - start).total_seconds()
    return offset + 86400 if offset < -43200 else offset


def _steady_values(sample) -> tuple[int, float, int]:
    return (sample.actual_word, sample.rpm_raw * RPM_PER_COUNT, sample.app1_raw)


def _steady_usable(sample, rpm_target=None) -> bool:
    return (
        sample.actual_word is not None
        and sample.actual_word != CAN_TORQUE_INVALID
        and not sample.fuel_inhibit_mask
        and (
            rpm_target is None
            or abs(sample.rpm_raw * RPM_PER_COUNT - rpm_target) <= CONSULT_RPM_MATCH
        )
    )


def steady_intervals(
    samples, rpm_target=None, limits: ConsultLimits = ConsultLimits()
) -> list[tuple[int, int]]:
    """Index ranges of the maximal steady intervals of samples that last
    `limits.min_seconds` or more.

    A steady interval holds a valid 0x180 actual word, engine speed, and APP1
    within the spreads of `limits`, and no fuel inhibit; a stream pause or a
    new run starts a new interval. With `rpm_target`, every sample lies
    within CONSULT_RPM_MATCH of it.
    """
    spreads = limits.spreads
    highs = [deque() for _ in spreads]
    lows = [deque() for _ in spreads]
    starts: list[int | None] = []
    start = 0
    values = _steady_values

    for index, sample in enumerate(samples):
        usable = _steady_usable(sample, rpm_target)
        boundary = index and (sample.paused or sample.run != samples[index - 1].run)
        if not usable or boundary:
            for queue in (*highs, *lows):
                queue.clear()
            start = index
        if not usable:
            starts.append(None)
            start = index + 1
            continue
        current = values(sample)
        for position, value in enumerate(current):
            high, low = highs[position], lows[position]
            while high and values(samples[high[-1]])[position] <= value:
                high.pop()
            high.append(index)
            while low and values(samples[low[-1]])[position] >= value:
                low.pop()
            low.append(index)
        while any(
            values(samples[highs[k][0]])[k] - values(samples[lows[k][0]])[k] > spreads[k]
            for k in range(len(spreads))
        ):
            start += 1
            for queue in (*highs, *lows):
                while queue and queue[0] < start:
                    queue.popleft()
        starts.append(start)
    intervals = []
    for index, first in enumerate(starts):
        if first is None:
            continue
        following = starts[index + 1] if index + 1 < len(starts) else None
        if following == first:
            continue
        if samples[index].offset_s - samples[first].offset_s >= limits.min_seconds:
            intervals.append((first, index))
    return intervals


def nearest_steady(
    samples, hint: float, rpm_target=None, limits: ConsultLimits = ConsultLimits()
) -> tuple[int, int] | None:
    """The steady interval nearest to TRC offset `hint`, the longer on a tie."""

    def rank(interval):
        first, last = samples[interval[0]].offset_s, samples[interval[1]].offset_s
        distance = max(0.0, first - hint, hint - last)
        return distance, -(last - first)

    intervals = steady_intervals(samples, rpm_target, limits)
    return min(intervals, key=rank) if intervals else None


def steady_candidate(samples, hint: float, limits: ConsultLimits = ConsultLimits()) -> dict | None:
    """The window of `limits.min_seconds` that the thresholds reject by the
    least, without the engine speed of the point.

    Windows hold consecutive usable samples without a stream pause or a new
    run. The candidate has the smallest largest ratio of a spread to its
    threshold, a zero threshold making any spread infinite, and among equal
    ratios lies nearest to TRC offset `hint`.
    """
    segments: list[list] = []
    current: list = []
    for index, sample in enumerate(samples):
        if index and (sample.paused or sample.run != samples[index - 1].run):
            segments.append(current)
            current = []
        if _steady_usable(sample):
            current.append(sample)
        else:
            segments.append(current)
            current = []
    segments.append(current)

    def ratio(spread, limit):
        if limit:
            return spread / limit
        return math.inf if spread else 0.0

    best = None
    for segment in segments:
        values = [_steady_values(sample) for sample in segment]
        highs = [deque() for _ in range(3)]
        lows = [deque() for _ in range(3)]
        last = -1
        for first in range(len(segment)):
            for queue in (*highs, *lows):
                while queue and queue[0] < first:
                    queue.popleft()
            while last < first or (
                segment[last].offset_s - segment[first].offset_s < limits.min_seconds
                and last + 1 < len(segment)
            ):
                last += 1
                for k in range(3):
                    while highs[k] and values[highs[k][-1]][k] <= values[last][k]:
                        highs[k].pop()
                    highs[k].append(last)
                    while lows[k] and values[lows[k][-1]][k] >= values[last][k]:
                        lows[k].pop()
                    lows[k].append(last)
            if segment[last].offset_s - segment[first].offset_s < limits.min_seconds:
                break
            spreads = [values[highs[k][0]][k] - values[lows[k][0]][k] for k in range(3)]
            start_s, end_s = segment[first].offset_s, segment[last].offset_s
            score = (
                max(ratio(spread, limit) for spread, limit in zip(spreads, limits.spreads)),
                max(0.0, start_s - hint, hint - end_s),
            )
            if best is None or score < best[0]:
                best = (score, segment[first : last + 1], spreads)
    if best is None:
        return None
    _, window, spreads = best
    return {
        "start_s": window[0].offset_s,
        "seconds": window[-1].offset_s - window[0].offset_s,
        "word_spread": spreads[0],
        "rpm_spread": spreads[1],
        "app1_spread": spreads[2],
        "word": statistics.median_low(sample.actual_word for sample in window),
        "rpm": statistics.median(sample.rpm_raw * RPM_PER_COUNT for sample in window),
    }


def scale_fit(pairs) -> dict | None:
    """Least-squares Nm = slope * raw + intercept over (raw, Nm) pairs, the
    fit through the origin, and the largest deviation of each candidate."""
    if len(pairs) < 2:
        return None
    raws = [raw for raw, _ in pairs]
    readings = [nm for _, nm in pairs]
    mean_raw = statistics.fmean(raws)
    mean_nm = statistics.fmean(readings)
    spread = sum((raw - mean_raw) ** 2 for raw in raws)
    if not spread:
        return None
    slope = sum((raw - mean_raw) * (nm - mean_nm) for raw, nm in pairs) / spread
    intercept = mean_nm - slope * mean_raw
    return {
        "points": len(pairs),
        "slope": slope,
        "intercept": intercept,
        "residual_max": max(abs(nm - slope * raw - intercept) for raw, nm in pairs),
        "origin_slope": sum(raw * nm for raw, nm in pairs) / sum(raw * raw for raw in raws),
        "candidate_residual_max": [
            max(abs(nm - scale * raw) for raw, nm in pairs) for scale in CANDIDATE_SCALES_NM
        ],
    }


def consult_audit(path: Path) -> dict:
    """Per-point steady words of a CONSULT point file and the scale fits."""
    limits, points = load_consult_points(path)
    captures: dict[Path, tuple[Capture, datetime]] = {}
    rows = []
    for point in points:
        if point.capture not in captures:
            captures[point.capture] = (read_trc(point.capture), trace_start(point.capture))
        capture, start = captures[point.capture]
        hint = hint_offset(point, start)
        nearby = [
            sample
            for sample in capture.samples
            if sample.offset_s is not None and abs(sample.offset_s - hint) <= limits.tolerance_s
        ]
        found = nearest_steady(nearby, hint, point.engine_speed_rpm, limits)
        row = {"capture": point.capture.name, "hint_s": hint, "point": point}
        if found is None:
            rows.append(
                {
                    **row,
                    "status": "no_steady_interval",
                    "candidate": steady_candidate(nearby, hint, limits),
                }
            )
            continue
        steady = nearby[found[0] : found[1] + 1]
        word = statistics.median_low(sample.actual_word for sample in steady)
        requests = [sample.request_word for sample in steady if sample.request_word is not None]
        request = statistics.median_low(requests) if requests else None
        rows.append(
            {
                **row,
                "status": "ok",
                "start_s": steady[0].offset_s,
                "seconds": steady[-1].offset_s - steady[0].offset_s,
                "word": word,
                "raw": word_torque(word),
                "request_word": request,
                "request_raw": None if request is None else word_torque(request),
                "rpm": statistics.median(sample.rpm_raw * RPM_PER_COUNT for sample in steady),
                "app1": statistics.median_low(sample.app1_raw for sample in steady),
            }
        )
    accepted = [row for row in rows if row["status"] == "ok"]
    demand = [
        (row["request_raw"], row["point"].eng_torque_d_nm)
        for row in accepted
        if row["request_raw"] is not None and row["point"].eng_torque_d_nm is not None
    ]
    return {
        "captures": {path.name: capture.sha256 for path, (capture, _) in captures.items()},
        "limits": limits,
        "rows": rows,
        "fit": scale_fit([(row["raw"], row["point"].engine_torque_nm) for row in accepted]),
        "demand_fit": scale_fit(demand) if len(demand) >= CONSULT_MIN_DEMAND_POINTS else None,
    }


def consult_lines(result: dict) -> list[str]:
    """Figures of a CONSULT comparison as `key = value` lines in TOML syntax."""
    rows = result["rows"]
    accepted = [row for row in rows if row["status"] == "ok"]

    def column(key, digits=None):
        values = [row[key] for row in accepted]
        if digits is not None:
            values = [None if value is None else round(value, digits) for value in values]
        return [-1 if value is None else value for value in values]

    def candidate(key, digits=None):
        values = []
        for row in rows:
            found = row.get("candidate")
            value = -1 if found is None else found[key]
            values.append(round(value, digits) if digits is not None and value != -1 else value)
        return values

    limits = result["limits"]
    figures = {
        "consult_capture_name": list(result["captures"]),
        "consult_capture_sha256": list(result["captures"].values()),
        "consult_point_count": len(rows),
        "consult_point_status": [row["status"] for row in rows],
        "consult_point_hint_seconds": [round(row["hint_s"], 2) for row in rows],
        "consult_point_note": [row["point"].note for row in rows],
        "consult_tolerance_seconds": limits.tolerance_s,
        "consult_min_seconds": limits.min_seconds,
        "consult_word_spread": limits.word_spread,
        "consult_rpm_spread": limits.rpm_spread,
        "consult_app1_spread": limits.app1_spread,
        "consult_candidate_start_seconds": candidate("start_s", 2),
        "consult_candidate_seconds": candidate("seconds", 2),
        "consult_candidate_word_spread": candidate("word_spread"),
        "consult_candidate_rpm_spread": candidate("rpm_spread", 1),
        "consult_candidate_app1_spread": candidate("app1_spread"),
        "consult_candidate_word": candidate("word"),
        "consult_candidate_rpm": candidate("rpm", 1),
        "consult_steady_capture": [row["capture"] for row in accepted],
        "consult_steady_start_seconds": column("start_s", 2),
        "consult_steady_seconds": column("seconds", 2),
        "consult_steady_word": column("word"),
        "consult_steady_raw": column("raw", 1),
        "consult_steady_request_word": column("request_word"),
        "consult_steady_rpm": column("rpm", 1),
        "consult_steady_app1": column("app1"),
        "consult_engine_torque_nm": [row["point"].engine_torque_nm for row in accepted],
        "consult_candidate_scales_nm_per_raw": list(CANDIDATE_SCALES_NM),
    }
    for prefix, fit in (
        ("consult_fit", result["fit"]),
        ("consult_demand_fit", result["demand_fit"]),
    ):
        if fit is None:
            figures[f"{prefix}_points"] = 0
            continue
        figures.update(
            {
                f"{prefix}_points": fit["points"],
                f"{prefix}_slope_nm_per_raw": round(fit["slope"], 5),
                f"{prefix}_intercept_nm": round(fit["intercept"], 2),
                f"{prefix}_residual_max_nm": round(fit["residual_max"], 2),
                f"{prefix}_origin_slope_nm_per_raw": round(fit["origin_slope"], 5),
                f"{prefix}_candidate_residual_max_nm": [
                    round(value, 2) for value in fit["candidate_residual_max"]
                ],
            }
        )
    return [f"{key} = {mlg_relation_audit.format_value(value)}" for key, value in figures.items()]
