"""Steady-window acceptance thresholds, metrics, and series verdicts for Rolling Launch."""

from __future__ import annotations

import math
import statistics
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from patches.launch_control import launch_control as rolling_launch
from tools.logs.rolling_launch_calibration import (
    HoldSlot,
    _bit,
    run_slot,
    stock_apc_command,
)
from tools.logs.rolling_launch_capture import (
    MODE_TRIM_READY_BIT,
    MODE_TRIM_VALUE_MASK,
    RPM_PER_COUNT,
    _context_refresh_snapshots,
)
from tools.logs.telemetry_model import BASE_TICK_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from tools.logs.rolling_launch_calibration import HoldCalibration
    from tools.logs.rolling_launch_capture import Sample

THRESHOLD_SCHEMA_VERSION = 1
# The shortest band segment, in seconds, whose DFT bins resolve the band
# edges; a shorter one reads much of the RMS of a component outside the band.
BAND_MIN_SECONDS = 2.0
THRESHOLD_KEYS = {
    "window": ("steady_after_s", "min_steady_s", "band_hz", "band_min_s"),
    "rpm": ("p5_below_soft_rpm", "p5_below_hard_rpm", "p95_above_rpm", "peak_above_rpm"),
    "speed": ("mean_error_kmh", "speed_spread_kmh", "rpm_spread_rpm"),
    "series": ("repeats",),
}
# Keys that a file may leave out. Without `rpm_spread_rpm` the engine-speed
# width of a speed run is reported and judges nothing.
OPTIONAL_THRESHOLD_KEYS = frozenset(("rpm_spread_rpm",))
# The implied target of a standing speed hold, in counts of 0.1 km/h. The
# logger speed and the published error are sampled at different instants,
# so the targets that single snapshots imply spread by several counts.
ZERO_TARGET_TOLERANCE = 5


@dataclass(frozen=True)
class Thresholds:
    """The acceptance window and thresholds of a hold session. Every value
    comes from an explicit file; see `load_thresholds`."""

    steady_after_s: float
    min_steady_s: float
    band_hz: tuple[float, float]
    band_min_s: float
    p5_below_soft_rpm: float
    p5_below_hard_rpm: float
    p95_above_rpm: float
    peak_above_rpm: float
    mean_error_kmh: float
    speed_spread_kmh: float
    rpm_spread_rpm: float | None
    repeats: int


def _threshold_number(value: object, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{context} is not a number")  # noqa: TRY004
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{context} is not a finite value >= 0")
    return float(value)


def _load_threshold_sections(path: Path, raw: Mapping[str, object]) -> dict[str, object]:
    expected = {"schema_version", *THRESHOLD_KEYS}
    if set(raw) != expected:
        raise ValueError(
            f"{path}: thresholds tables differ; missing="
            f"{sorted(expected - set(raw))}; extra={sorted(set(raw) - expected)}"
        )
    version = raw["schema_version"]
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != THRESHOLD_SCHEMA_VERSION
    ):
        raise ValueError(f"{path}: unsupported thresholds schema {raw['schema_version']!r}")
    values: dict[str, object] = {}
    for table, keys in THRESHOLD_KEYS.items():
        section = raw[table]
        found = set(section) if isinstance(section, dict) else set()
        required = set(keys) - OPTIONAL_THRESHOLD_KEYS
        if not isinstance(section, dict) or not required <= found <= set(keys):
            raise ValueError(
                f"{path}: [{table}] keys differ; missing={sorted(required - found)};"
                f" extra={sorted(found - set(keys))}"
            )
        for key in keys:
            values[key] = section.get(key)
    return values


def load_thresholds(path: Path) -> Thresholds:
    """Read the strict TOML schema 1 thresholds file of a session."""
    with Path(path).open("rb") as source:
        raw = tomllib.load(source)
    values = _load_threshold_sections(path, raw)
    band = values["band_hz"]
    if not isinstance(band, list) or len(band) != 2:
        raise ValueError(f"{path}: window.band_hz is not a pair of frequencies")
    low = _threshold_number(band[0], f"{path}: window.band_hz")
    high = _threshold_number(band[1], f"{path}: window.band_hz")
    if not 0 < low < high:
        raise ValueError(f"{path}: window.band_hz needs 0 < low < high")
    repeats = values["repeats"]
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError(f"{path}: series.repeats is not an integer >= 1")
    band_min_s = _threshold_number(values["band_min_s"], f"{path}: band_min_s")
    if band_min_s < BAND_MIN_SECONDS:
        raise ValueError(
            f"{path}: window.band_min_s needs >= {BAND_MIN_SECONDS:.1f} s to resolve band_hz"
        )
    rpm_spread_raw = values["rpm_spread_rpm"]
    rpm_spread = (
        None
        if rpm_spread_raw is None
        else _threshold_number(rpm_spread_raw, f"{path}: rpm_spread_rpm")
    )
    return Thresholds(
        steady_after_s=_threshold_number(values["steady_after_s"], f"{path}: steady_after_s"),
        min_steady_s=_threshold_number(values["min_steady_s"], f"{path}: min_steady_s"),
        band_hz=(low, high),
        band_min_s=band_min_s,
        p5_below_soft_rpm=_threshold_number(
            values["p5_below_soft_rpm"], f"{path}: p5_below_soft_rpm"
        ),
        p5_below_hard_rpm=_threshold_number(
            values["p5_below_hard_rpm"], f"{path}: p5_below_hard_rpm"
        ),
        p95_above_rpm=_threshold_number(values["p95_above_rpm"], f"{path}: p95_above_rpm"),
        peak_above_rpm=_threshold_number(values["peak_above_rpm"], f"{path}: peak_above_rpm"),
        mean_error_kmh=_threshold_number(values["mean_error_kmh"], f"{path}: mean_error_kmh"),
        speed_spread_kmh=_threshold_number(values["speed_spread_kmh"], f"{path}: speed_spread_kmh"),
        rpm_spread_rpm=rpm_spread,
        repeats=repeats,
    )


@dataclass(frozen=True)
class Spread:
    """The 5th and 95th percentiles of a quantity: the first and last cut
    of `statistics.quantiles(values, n=20, method="inclusive")`, which
    interpolates linearly between the order statistics of the values."""

    p5: float
    p95: float

    @property
    def width(self) -> float:
        return self.p95 - self.p5


def _spread(values: Sequence[float]) -> Spread | None:
    if len(values) < 2:
        return None
    cuts = statistics.quantiles(values, n=20, method="inclusive")
    return Spread(cuts[0], cuts[-1])


def band_rms(
    values: Sequence[float],
    period_s: float,
    low_hz: float,
    high_hz: float,
) -> float | None:
    """The RMS of the DFT bins of `values` from `low_hz` to `high_hz`;
    None without a bin in the band. A least-squares line is removed and a
    Hann window bounds the leakage of slower components, and the power is
    normalized by the energy of the window, so a sine of amplitude a well
    inside the band reads a / sqrt(2)."""
    count = len(values)
    if count < 3:
        return None
    mean_x = (count - 1) / 2
    mean_y = statistics.fmean(values)
    slope = sum((index - mean_x) * (value - mean_y) for index, value in enumerate(values)) / sum(
        (index - mean_x) ** 2 for index in range(count)
    )
    window = [0.5 - 0.5 * math.cos(2 * math.pi * index / count) for index in range(count)]
    residual = [
        (value - mean_y - slope * (index - mean_x)) * window[index]
        for index, value in enumerate(values)
    ]
    power = 0.0
    bins = 0
    for k in range(1, count // 2 + 1):
        frequency = k / (count * period_s)
        if not low_hz <= frequency <= high_hz:
            continue
        bins += 1
        step = -2 * math.pi * k / count
        real = sum(value * math.cos(step * index) for index, value in enumerate(residual))
        imag = sum(value * math.sin(step * index) for index, value in enumerate(residual))
        power += real * real + imag * imag
    if not bins:
        return None
    return math.sqrt(2 * power / (count * sum(item * item for item in window)))


def _longest_segment(
    samples: Sequence[Sample],
    value: Callable[[Sample], float | None],
) -> list[float]:
    """The values of the longest tick-contiguous segment where `value`
    reads a number."""
    best: list[float] = []
    current: list[float] = []
    previous: int | None = None
    for sample in samples:
        item = value(sample)
        if item is None or (previous is not None and sample.tick != previous + 1):
            current = []
        if item is not None:
            current.append(item)
            if len(current) > len(best):
                best = list(current)
        previous = sample.tick
    return best


@dataclass(frozen=True)
class Acceptance:
    """The metrics of the steady window of one ACTIVE run and their verdict.

    The window starts `steady_after_s` after the first ACTIVE snapshot.
    RPM values are in RPM and speed values in km/h. `peak_above` and
    `mean_error` of the RPM regulator are the maximum and the mean of the
    engine speed less the launch RPM; `mean_error` of the speed regulator is
    the mean speed error. `floor_share` is the share of the window whose
    trim the floor command clips, and the band values are the RMS of the
    `band_hz` component of the longest contiguous segment. `standstill`
    marks a run whose speed target is 0 or that reads 0 km/h throughout;
    at a target of 0 a window at 0 km/h has no speed check, and at another
    target it has no speed width check.
    `verdict` is "PASS", "FAIL", or "n/a" when the window or a value
    that a threshold needs is missing; `reasons` names each failed or
    missing check."""

    map_index: int | None
    kind: int | None
    steady_ticks: int
    rpm: Spread | None = None
    peak_above: float | None = None
    mean_error: float | None = None
    speed: Spread | None = None
    speed_error: Spread | None = None
    floor_share: float | None = None
    band_rpm: float | None = None
    band_speed: float | None = None
    standstill: bool = False
    verdict: str = "n/a"
    reasons: tuple[str, ...] = ()


def run_map(samples: Sequence[Sample], start: int, end: int) -> int | None:
    """The selected map index of a run, or None without one."""
    first = max(0, start - _context_refresh_snapshots(samples, start))
    indices = {
        sample.map_index for sample in samples[first : end + 1] if sample.map_index is not None
    }
    return indices.pop() if len(indices) == 1 else None


def _floor_clipped(
    sample: Sample,
    slot: rolling_launch.Slot | HoldSlot,
    calibration: HoldCalibration,
    kind: int | None,
) -> bool | None:
    """Whether the floor command clips the trim of a snapshot, or None."""
    if calibration.table is not None:
        if sample.mode_trim is None or kind is None or not isinstance(slot, rolling_launch.Slot):
            return None
        trim = (
            slot.stationary_trim if kind == rolling_launch.Branch.STATIONARY else slot.rolling_trim
        )
        applied = sample.mode_trim & MODE_TRIM_VALUE_MASK
        ready = _bit(sample.mode_trim, MODE_TRIM_READY_BIT)
        if not ready or trim <= 0:
            return False
        stock = (
            sample.stock_command
            if sample.stock_command is not None
            else stock_apc_command(sample.final_timing_raw)
        )
        return 0 < applied < trim or (applied == 0 and stock >= slot.floor_command)
    if not calibration.hold or not isinstance(slot, HoldSlot) or not slot.max_trim:
        return None
    return stock_apc_command(sample.final_timing_raw) + slot.max_trim > slot.floor_command


def _speed_error_kmh(
    sample: Sample,
    target: int | None,
    *,
    use_speed_sample: bool = False,
) -> float | None:
    if sample.control_error is not None:
        return sample.control_error / 10
    if sample.speed_error is not None:
        return sample.speed_error / 10
    if target is None:
        return None
    if use_speed_sample:
        return None if sample.speed_sample is None else (sample.speed_sample - target) / 10
    if sample.speed_kmh is None:
        return None
    return sample.speed_kmh - target / 10


def _zero_speed_target(samples: Sequence[Sample], start: int, end: int) -> bool:
    """Whether the speed target of a run is 0: its one selected target, or
    else the median of the targets that the speed and the published error
    of its snapshots imply, within `ZERO_TARGET_TOLERANCE`."""
    run = samples[start : end + 1]
    selected = {s.selected_target for s in run if s.selected_target is not None}
    if selected:
        return selected == {0}
    implied = []
    for sample in run:
        error = sample.control_error if sample.control_error is not None else sample.speed_error
        if sample.speed_kmh is not None and error is not None:
            implied.append(sample.speed_kmh * 10 - error)
    return bool(implied) and abs(statistics.median(implied)) <= ZERO_TARGET_TOLERANCE


def _rpm_acceptance_checks(
    run: Sequence[Sample],
    rpm_values: Sequence[float],
    result: Acceptance,
    slot: rolling_launch.Slot | HoldSlot,
    thresholds: Thresholds,
) -> tuple[Acceptance, list[tuple[bool | None, str]]]:
    if not isinstance(slot, rolling_launch.Slot):
        raise TypeError("stationary RPM acceptance requires a rolling_launch.Slot")
    selected = {s.selected_target for s in run if s.selected_target is not None}
    launch_native = next(iter(selected)) if len(selected) == 1 else slot.stationary_rpm_native
    launch = launch_native * RPM_PER_COUNT
    width = slot.stationary_soft_width_native * RPM_PER_COUNT
    result = replace(
        result,
        peak_above=max(rpm_values) - launch,
        mean_error=statistics.fmean(rpm_values) - launch,
    )
    checks: list[tuple[bool | None, str]] = []
    if result.rpm is not None:
        # A slot without a soft zone is a hard two-step, whose cut saws
        # the engine speed below the launch RPM.
        bound = launch - (
            width + thresholds.p5_below_soft_rpm if width else thresholds.p5_below_hard_rpm
        )
        checks.append((result.rpm.p5 >= bound, f"RPM P5 {result.rpm.p5:.0f} below {bound:.0f}"))
        bound = launch + thresholds.p95_above_rpm
        checks.append((result.rpm.p95 <= bound, f"RPM P95 {result.rpm.p95:.0f} above {bound:.0f}"))
    else:
        checks.append((None, "no RPM spread"))
    bound = launch + thresholds.peak_above_rpm
    checks.append((max(rpm_values) <= bound, f"RPM peak {max(rpm_values):.0f} above {bound:.0f}"))
    return result, checks


def _speed_acceptance_checks(
    run: Sequence[Sample],
    window: Sequence[Sample],
    result: Acceptance,
    thresholds: Thresholds,
    *,
    zero_target: bool,
) -> tuple[Acceptance, list[tuple[bool | None, str]]]:
    speeds = [sample.speed_kmh for sample in window if sample.speed_kmh is not None]
    still = all(speed == 0 for speed in speeds)
    targets = {sample.selected_target for sample in run if sample.selected_target is not None}
    target = targets.pop() if len(targets) == 1 else None
    use_speed_sample = any(sample.speed_sample is not None for sample in run)
    errors = [
        value
        for value in (
            _speed_error_kmh(s, target, use_speed_sample=use_speed_sample) for s in window
        )
        if value is not None
    ]
    result = replace(
        result,
        mean_error=statistics.fmean(errors) if errors else None,
        speed=_spread(speeds),
        speed_error=_spread(errors),
    )
    checks: list[tuple[bool | None, str]] = []
    if zero_target and still:
        # At a target of 0 a window at 0 km/h has a speed error and a
        # speed width of 0 by construction.
        checks.append((None, "speed checks do not apply at a standing target of 0"))
    else:
        if result.mean_error is None:
            checks.append((None, "no speed error"))
        else:
            checks.append(
                (
                    abs(result.mean_error) <= thresholds.mean_error_kmh,
                    (
                        f"mean speed error {result.mean_error:+.2f} km/h beyond"
                        f" {thresholds.mean_error_kmh:.2f}"
                    ),
                )
            )
        if result.speed is None:
            checks.append((None, "no speed spread"))
        elif still:
            # The width of a logger speed of 0 at a moving target is 0
            # by construction.
            checks.append(
                (None, "the logger speed reads 0 km/h throughout at a target other than 0")
            )
        else:
            checks.append(
                (
                    result.speed.width <= thresholds.speed_spread_kmh,
                    (
                        f"speed spread {result.speed.width:.2f} km/h above"
                        f" {thresholds.speed_spread_kmh:.2f}"
                    ),
                )
            )
    # Without a bound the engine-speed width is reported only.
    limit = thresholds.rpm_spread_rpm
    if limit is not None:
        if result.rpm is None:
            checks.append((None, "no RPM spread"))
        else:
            checks.append(
                (result.rpm.width <= limit, f"RPM spread {result.rpm.width:.0f} above {limit:.0f}")
            )
    return result, checks


def run_acceptance(
    samples: Sequence[Sample],
    span: tuple[int, int],
    calibration: HoldCalibration,
    kind: int | None,
    thresholds: Thresholds,
) -> Acceptance:
    """The Acceptance of the run `span` (`(start, end)`) of regulator `kind`."""
    start, end = span
    run = samples[start : end + 1]
    period = BASE_TICK_SECONDS
    offset = math.ceil(thresholds.steady_after_s / period - 1e-9)
    first_tick = samples[start].tick + offset
    window = [sample for sample in run if sample.tick >= first_tick]
    run_speeds = [sample.speed_kmh for sample in run if sample.speed_kmh is not None]
    zero_target = kind == rolling_launch.Branch.ROLLING and _zero_speed_target(samples, start, end)
    result = Acceptance(
        map_index=run_map(samples, start, end),
        kind=kind,
        steady_ticks=len(window),
        standstill=zero_target or (bool(run_speeds) and all(speed == 0 for speed in run_speeds)),
    )
    duration = len(window) * period
    if duration < thresholds.min_steady_s or not window:
        return replace(
            result,
            reasons=(
                f"steady window {duration:.2f} s is shorter than {thresholds.min_steady_s:.2f} s",
            ),
        )
    if kind is None:
        return replace(result, reasons=("the run has no regulator kind",))
    slot = run_slot(samples, start, end, calibration)
    low, high = thresholds.band_hz
    min_band = math.ceil(thresholds.band_min_s / period - 1e-9)
    rpm_values = [sample.rpm_raw * RPM_PER_COUNT for sample in window]
    rpm_segment = _longest_segment(window, lambda s: s.rpm_raw * RPM_PER_COUNT)
    speed_segment = _longest_segment(window, lambda s: s.speed_kmh)
    clipped = [
        value
        for value in (_floor_clipped(sample, slot, calibration, kind) for sample in window)
        if value is not None
    ]
    result = replace(
        result,
        rpm=_spread(rpm_values),
        floor_share=sum(clipped) / len(clipped) if clipped else None,
        band_rpm=(
            band_rms(rpm_segment, period, low, high) if len(rpm_segment) >= min_band else None
        ),
        band_speed=(
            band_rms(speed_segment, period, low, high) if len(speed_segment) >= min_band else None
        ),
    )
    if kind == rolling_launch.Branch.STATIONARY:
        result, checks = _rpm_acceptance_checks(run, rpm_values, result, slot, thresholds)
    else:
        result, checks = _speed_acceptance_checks(
            run, window, result, thresholds, zero_target=zero_target
        )
    failed = tuple(reason for passed, reason in checks if passed is False)
    missing = tuple(reason for passed, reason in checks if passed is None)
    verdict = "FAIL" if failed else ("n/a" if missing else "PASS")
    return replace(result, verdict=verdict, reasons=failed + missing)


@dataclass(frozen=True)
class SeriesVerdict:
    """The verdict of the runs of one map, regulator kind and standstill
    state of a capture: "FAIL" when a judged run fails, "PASS" when at
    least `repeats` runs are judged and pass, and "INCOMPLETE" otherwise."""

    map_index: int | None
    kind: int | None
    standstill: bool
    runs: int
    judged: int
    passed: int
    verdict: str


def series_verdicts(
    acceptances: Sequence[Acceptance],
    repeats: int,
) -> tuple[SeriesVerdict, ...]:
    groups: dict[tuple[int | None, int | None, bool], list[Acceptance]] = {}
    for item in acceptances:
        groups.setdefault((item.map_index, item.kind, item.standstill), []).append(item)
    result: list[SeriesVerdict] = []
    for (map_index, kind, standstill), items in groups.items():
        judged = [item for item in items if item.verdict != "n/a"]
        passed = sum(item.verdict == "PASS" for item in judged)
        verdict = (
            "FAIL" if passed < len(judged) else "PASS" if len(judged) >= repeats else "INCOMPLETE"
        )
        result.append(
            SeriesVerdict(map_index, kind, standstill, len(items), len(judged), passed, verdict)
        )
    return tuple(result)


def _kind_name(kind: int | None) -> str:
    return "unknown" if kind is None else rolling_launch.Branch(kind).name


def _acceptance_summary(item: Acceptance) -> str:
    """One line of the steady-window metrics and the verdict of a run."""

    def number(value: float | None, digits: int = 0, *, sign: bool = False) -> str:
        if value is None:
            return "n/a"
        return f"{value:{'+' if sign else ''}.{digits}f}"

    def spread(value: Spread | None, digits: int = 0) -> str:
        if value is None:
            return "n/a"
        return f"{value.p5:.{digits}f}..{value.p95:.{digits}f} width={value.width:.{digits}f}"

    share = "n/a" if item.floor_share is None else f"{100 * item.floor_share:.0f}%"
    parts = [
        f"acceptance steady_ticks={item.steady_ticks}",
        f"standstill={'yes' if item.standstill else 'no'}",
        f"rpm_p5_p95={spread(item.rpm)}",
    ]
    if item.kind == rolling_launch.Branch.STATIONARY:
        parts.append(f"peak_above={number(item.peak_above, sign=True)}")
        parts.append(f"mean_error={number(item.mean_error, sign=True)} rpm")
    else:
        parts.append(f"speed_p5_p95={spread(item.speed, 1)}")
        parts.append(f"error_p5_p95={spread(item.speed_error, 2)}")
        parts.append(f"mean_error={number(item.mean_error, 2, sign=True)} km/h")
    parts.append(f"floor_share={share}")
    parts.append(f"band_rpm={number(item.band_rpm, 1)}")
    parts.append(f"band_speed={number(item.band_speed, 2)}")
    parts.append(f"verdict={item.verdict}")
    return " ".join(parts)
