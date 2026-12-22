"""Current-runtime hold auditing and top-level ``audit_hold`` dispatch."""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from patches.launch_control import launch_control as rolling_launch
from tools.logs.rolling_launch_bus import _BusIndex
from tools.logs.rolling_launch_calibration import (
    HoldRun,
    _bit,
    run_regulation,
    run_slot,
    stock_apc_command,
    veto_check,
)
from tools.logs.rolling_launch_capture import (
    _OFFSET_CUTS,
    CURRENT_VIEWS,
    EFFICIENCY_READY_BIT,
    EFFICIENCY_VALUE_MASK,
    HISTORICAL_VIEWS,
    MODE_TRIM_READY_BIT,
    MODE_TRIM_VALUE_MASK,
    SPEED_SAMPLE_MAX,
    STATUS_BUTTON_MASK,
    STATUS_CANCEL_BIT,
    STATUS_INPUTS_MASK,
    STATUS_READY_BIT,
    STATUS_RELEASED_BIT,
    TICK_MS,
)
from tools.logs.rolling_launch_replay import (
    _abort_reason,
    _contiguous,
    _gap_run,
    _published_kinds,
    _replay,
    _run,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tools.logs.rolling_launch_calibration import HoldCalibration
    from tools.logs.rolling_launch_capture import Sample, TraceTiming


def _consumed_cuts(
    samples: Sequence[Sample],
    start: int,
    end: int,
    failures: list[tuple[int, str]],
) -> tuple[int | None, tuple[float, float] | None]:
    """Bound the cut requests of a run by the consumed q sum.

    The snapshots that publish the q sum and the cut-request counter
    together form the chain. Between two of them the six accumulators hold
    less than one cut each, so the requests lie strictly within six of the
    owed cuts; a chain interval outside that bound is a failure. Return the
    requests and the bounds of the owed cuts from the chain snapshot before
    the run, where the accumulators restart from their offsets, through the
    chain snapshot after it, or (None, None) without both of them, across a
    gap, or when an interval owes too many cuts for the 8-bit counter.
    """
    chain = [
        index
        for index, sample in enumerate(samples)
        if sample.consumed_q_sum is not None and sample.cut_requests is not None
    ]
    before = next((index for index in reversed(chain) if index < start), None)
    after = next((index for index in chain if index > end), None)
    complete = before is not None and after is not None
    first = before if before is not None else start
    last = after if after is not None else end
    members = [index for index in chain if first <= index <= last]
    owed_total = 0.0
    requested = 0
    for left, right in pairwise(members):
        if not _contiguous(samples, left, right):
            complete = False
            continue
        right_q = samples[right].consumed_q_sum
        left_q = samples[left].consumed_q_sum
        right_cuts = samples[right].cut_requests
        left_cuts = samples[left].cut_requests
        if right_q is None or left_q is None or right_cuts is None or left_cuts is None:
            complete = False
            continue
        owed = ((right_q - left_q) & 0xFFFFFFFF) / rolling_launch.U_ONE
        cuts = (right_cuts - left_cuts) & 0xFF
        if owed + rolling_launch.SPARK_CYLINDER_COUNT >= 0x100:
            complete = False
            continue
        if (
            not owed - rolling_launch.SPARK_CYLINDER_COUNT
            < cuts
            < (owed + rolling_launch.SPARK_CYLINDER_COUNT)
        ):
            failures.append((samples[right].tick, f"cut requests {cuts}, owed {owed:.3f}"))
        owed_total += owed
        requested += cuts
    if not complete or len(members) < 2:
        return None, None
    return requested, (
        owed_total + _OFFSET_CUTS - rolling_launch.SPARK_CYLINDER_COUNT,
        owed_total + _OFFSET_CUTS,
    )


def _released(sample: Sample) -> bool:
    if sample.accepted_button is not None:
        return sample.accepted_button == rolling_launch.BUTTON_RELEASED
    if sample.status is not None:
        return _bit(sample.status, STATUS_RELEASED_BIT)
    return False


def _release_cuts(
    samples: Sequence[Sample],
    end: int,
    failures: list[tuple[int, str]],
    *,
    kind: int | None = None,
    abort_reason: int | None = None,
) -> int | None:
    """The cut requests after the snapshot that shows the accepted release
    of a run, or None without that snapshot, its counter, or a later
    snapshot.

    The engine pass that accepts RELEASED (Rolling) or brake release
    (Stationary) ends the hold and clears the cut fraction before the
    snapshot. Every inactive snapshot from it to the next ACTIVE snapshot,
    a gap, or the end of the capture publishes a zero cut fraction where it
    carries one, and the counter of the release snapshot holds wherever a
    snapshot carries it. The runtime takes no veto decision after release,
    so a single cut request after the release snapshot fails. A dwell that a
    decision at its arming suppressed at or before the release tick can
    still miss its spark after the release without a cut request; at most
    the spark of each such dwell is missing.
    """
    release = end + 1
    stationary_release = (
        kind == rolling_launch.Branch.STATIONARY
        and abort_reason == rolling_launch.AbortReason.BRAKE_RELEASED
    )
    if (
        release >= len(samples)
        or not _contiguous(samples, end, release)
        or samples[release].phase != rolling_launch.Phase.COOLDOWN
        or not (_released(samples[release]) or stationary_release)
    ):
        return None
    last = release
    while (
        last + 1 < len(samples)
        and samples[last + 1].phase != rolling_launch.Phase.ACTIVE
        and _contiguous(samples, last, last + 1)
    ):
        last += 1
    failures.extend(
        (sample.tick, f"cut fraction {sample.cut_fraction} after the accepted release")
        for sample in samples[release : last + 1]
        if sample.cut_fraction is not None and sample.cut_fraction
    )
    previous = samples[release].cut_requests
    if previous is None or last == release:
        return None
    cuts = 0
    for sample in samples[release + 1 : last + 1]:
        if sample.cut_requests is None:
            continue
        step = (sample.cut_requests - previous) & 0xFF
        if step:
            failures.append((sample.tick, f"{step} cut requests after the accepted release"))
        cuts += step
        previous = sample.cut_requests
    return cuts


def _accepted_cancel(sample: Sample) -> bool | None:
    """Whether a snapshot shows the accepted CANCEL, or None without the
    accepted button and the status."""
    if sample.accepted_button is not None:
        return sample.accepted_button == rolling_launch.BUTTON_CANCEL
    if sample.status is not None:
        return _bit(sample.status, STATUS_CANCEL_BIT)
    return None


def _cancel_edge(samples: Sequence[Sample], start: int) -> int | None:
    """The index of the snapshot that first shows the accepted CANCEL after
    IDLE before the run at `start`, or None."""
    edge = start
    if _accepted_cancel(samples[edge]) is not True:
        return None
    while True:
        before = edge - 1
        if before < 0 or not _contiguous(samples, before, edge):
            return None
        accepted = _accepted_cancel(samples[before])
        if accepted is None:
            return None
        if not accepted:
            break
        edge = before
    if samples[edge - 1].phase != rolling_launch.Phase.IDLE:
        return None
    return edge


def _cancel_capture(samples: Sequence[Sample], start: int) -> tuple[int, int, str] | None:
    """The bounds of the speed captured at the accepted CANCEL edge before
    the run at `start`, and "checked" or "bracketed", or None.

    The engine pass that first accepts CANCEL in IDLE captures the speed it
    samples, and the snapshot of that pass publishes both where it carries
    the speed sample. A snapshot of that edge without it is bracketed by the
    speed samples of the contiguous snapshots before and after it. The
    result is None when the snapshots do not show the edge or those
    samples."""
    edge = _cancel_edge(samples, start)
    if edge is None:
        return None
    captured = samples[edge].speed_sample
    if captured is not None:
        return captured, captured, "checked"
    after = edge + 1
    if after >= len(samples) or not _contiguous(samples, edge, after):
        return None
    before_speed = samples[edge - 1].speed_sample
    after_speed = samples[after].speed_sample
    if before_speed is None or after_speed is None:
        return None
    return min(before_speed, after_speed), max(before_speed, after_speed), "bracketed"


def _speed_sources(
    samples: Sequence[Sample],
    span: tuple[int, int],
    calibration: HoldCalibration,
    timing: TraceTiming | None,
    failures: list[tuple[int, str]],
) -> int | None:
    """The speed samples of a run checked against the 0x284 frames of a TRC,
    or None without them: a sample equals the decoded word of a valid frame
    received within the age limit and two ticks before its group."""
    if timing is None or calibration.speed_frame_age_limit is None:
        return None
    frames = timing.bus_frames.get(0x284, ())
    if not frames:
        return None
    start, end = span
    bus = _BusIndex(frames)
    window = (calibration.speed_frame_age_limit + 2) * TICK_MS
    checked = 0
    for index in range(start, end + 1):
        sample = samples[index]
        time = timing.first_page_ms[index]
        if sample.speed_sample is None:
            continue
        checked += 1
        words = [
            int.from_bytes(data[4:6], "big")
            for _time, data in bus.between(time - window, time)
            if len(data) >= 6
        ]
        if not any(word != 0xFFFF and word // 10 == sample.speed_sample for word in words):
            failures.append(
                (
                    sample.tick,
                    (
                        f"speed sample {sample.speed_sample} matches no valid 0x284"
                        f" frame of the {window:.0f} ms before the snapshot"
                    ),
                )
            )
    return checked


def ready_status_consistent(sample: Sample) -> bool:
    """A snapshot without an applied ignition command publishes no cut
    fraction."""
    if sample.cut_fraction is None or not sample.cut_fraction:
        return True
    return sample.status is not None and _bit(sample.status, STATUS_READY_BIT)


@dataclass(frozen=True)
class _CurrentRunContext:
    kind: int | None
    rpm: bool
    slot: rolling_launch.Slot
    max_trim: int
    efficiencies: frozenset[int]
    rpm_target: int
    calibration: HoldCalibration


def _check_rpm_law(
    sample: Sample,
    ctx: _CurrentRunContext,
    failures: list[tuple[int, str]],
) -> int:
    if not ctx.rpm or sample.control_error is None:
        return 0
    tick = sample.tick
    coordinate = sample.control_error + ctx.rpm_target
    if not sample.rpm_low <= coordinate <= sample.rpm_high:
        failures.append((tick, f"RPM error {sample.control_error} off the stock engine speed"))
    if sample.law_output is None:
        return 0
    model = rolling_launch.rpm_fraction(sample.control_error, ctx.slot.stationary_soft_width_native)
    if sample.law_output != model:
        failures.append((tick, f"RPM fraction {sample.law_output}, model {model}"))
    return 1


def _check_mode_trim(
    sample: Sample,
    ctx: _CurrentRunContext,
    failures: list[tuple[int, str]],
) -> int:
    if sample.mode_trim is None:
        return 0
    tick = sample.tick
    applied = sample.mode_trim & MODE_TRIM_VALUE_MASK
    ready = _bit(sample.mode_trim, MODE_TRIM_READY_BIT)
    if applied > ctx.max_trim or (not ready and applied):
        failures.append((tick, f"applied trim {applied}, trim {ctx.max_trim}"))
    if ready and not ctx.calibration.hold:
        failures.append((tick, "an ignition command applies in observe mode"))
    if not ready:
        return 0
    if 0 < applied < ctx.max_trim:
        return 1
    if applied == 0 and ctx.max_trim > 0:
        stock = (
            sample.stock_command
            if sample.stock_command is not None
            else stock_apc_command(sample.final_timing_raw)
        )
        if stock >= ctx.slot.floor_command:
            return 1
    return 0


def _check_actuation(
    sample: Sample,
    ctx: _CurrentRunContext,
    failures: list[tuple[int, str]],
) -> int:
    if sample.efficiency is None or sample.cut_fraction is None or sample.law_output is None:
        return 0
    tick = sample.tick
    efficiency = sample.efficiency & EFFICIENCY_VALUE_MASK
    ready = _bit(sample.efficiency, EFFICIENCY_READY_BIT)
    if efficiency not in ctx.efficiencies:
        failures.append((tick, f"efficiency {efficiency} outside the table of the trim"))
    elif ctx.kind is not None:
        model = 0
        if ready and ctx.rpm:
            model = rolling_launch.U_ONE - sample.law_output
        elif ready:
            model = rolling_launch.cut_fraction(sample.law_output, efficiency)
        if sample.cut_fraction != model:
            failures.append((tick, f"cut fraction {sample.cut_fraction}, model {model}"))
    return 1


def _check_status_and_button(
    sample: Sample,
    ctx: _CurrentRunContext,
    failures: list[tuple[int, str]],
) -> bool:
    tick = sample.tick
    checked = False
    if sample.status is not None:
        checked = True
        if sample.status & STATUS_INPUTS_MASK != STATUS_INPUTS_MASK:
            failures.append((tick, "a speed input check fails in an ACTIVE snapshot"))
        if not ready_status_consistent(sample):
            failures.append(
                (tick, f"cut fraction {sample.cut_fraction} without an applied command")
            )
        if not ctx.rpm and sample.status & STATUS_BUTTON_MASK != 1 << STATUS_CANCEL_BIT:
            failures.append((tick, "the accepted button is not CANCEL"))
    if sample.speed_sample is not None and sample.speed_sample > SPEED_SAMPLE_MAX:
        failures.append((tick, f"speed sample {sample.speed_sample} is no decoded speed"))
    if sample.accepted_button is not None:
        checked = True
        if not ctx.rpm and sample.accepted_button != rolling_launch.BUTTON_CANCEL:
            failures.append((tick, f"accepted button 0x{sample.accepted_button:02X}"))
    return checked


def _check_inputs(
    sample: Sample,
    ctx: _CurrentRunContext,
    targets: set[int],
    failures: list[tuple[int, str]],
) -> bool:
    tick = sample.tick
    checked = _check_status_and_button(sample, ctx, failures)
    if sample.speed_age is not None and ctx.calibration.speed_frame_age_limit is not None:
        checked = True
        if sample.speed_age > ctx.calibration.speed_frame_age_limit:
            failures.append((tick, f"speed frame age {sample.speed_age}"))
    if sample.selected_target is not None:
        checked = True
        targets.add(sample.selected_target)
    if sample.rpm_sample is not None:
        checked = True
        if not sample.rpm_low <= sample.rpm_sample <= sample.rpm_high:
            failures.append((tick, f"RPM sample {sample.rpm_sample} off the stock engine speed"))
    if sample.stock_command is not None and sample.effective_command is not None:
        checked = True
        stock = sample.stock_command
        clipped = max(stock, min(stock + ctx.max_trim, ctx.slot.floor_command))
        if sample.effective_command not in (stock, clipped):
            failures.append((tick, f"effective command {sample.effective_command}, stock {stock}"))
    return checked


def _check_selected_targets(
    samples: Sequence[Sample],
    start: int,
    ctx: _CurrentRunContext,
    targets: set[int],
    failures: list[tuple[int, str]],
) -> str | None:
    if len(targets) > 1:
        failures.append((samples[start].tick, "the target changes in the run"))
    if not targets:
        return None
    # The Stationary target is fixed for the run (either the map slot or live-adjusted).
    target_check = "checked" if ctx.rpm else "unchecked"
    capture = _cancel_capture(samples, start) if ctx.kind == rolling_launch.Branch.ROLLING else None
    if capture is None or ctx.calibration.target_speed_offset is None:
        return target_check
    low, high, target_check = capture
    offset = ctx.calibration.target_speed_offset
    bounds = [max(0, min(speed + offset, 0xFFFF)) for speed in (low, high)]
    captured = str(low) if low == high else f"{low}..{high}"
    failures.extend(
        (
            samples[start].tick,
            f"SPEED target {target}, CANCEL capture {captured} plus offset {offset}",
        )
        for target in sorted(targets)
        if not bounds[0] <= target <= bounds[1]
    )
    return target_check


def _current_run_context(
    samples: Sequence[Sample],
    start: int,
    end: int,
    calibration: HoldCalibration,
    failures: list[tuple[int, str]],
) -> _CurrentRunContext:
    run = samples[start : end + 1]
    kinds: set[int] = {kind for sample in run for kind in _published_kinds(sample)}
    if 0 in kinds:
        failures.append((samples[start].tick, "regulator kind NONE in an ACTIVE run"))
    kinds.discard(0)
    if len(kinds) > 1:
        failures.append((samples[start].tick, "the regulator kind changes in the run"))
    kind = kinds.pop() if len(kinds) == 1 else None
    rpm = kind == rolling_launch.Branch.STATIONARY
    slot = run_slot(samples, start, end, calibration)
    if not isinstance(slot, rolling_launch.Slot) or calibration.table is None:
        raise TypeError("current runtime audit requires a rolling_launch.Slot and efficiency table")
    trims = (
        (slot.stationary_trim,)
        if rpm
        else (
            (slot.rolling_trim,) if kind is not None else (slot.stationary_trim, slot.rolling_trim)
        )
    )
    max_trim = max(trims)
    efficiencies = frozenset(calibration.table.at(trim) for trim in range(max_trim + 1))
    published_rpm_targets = {
        sample.selected_target for sample in run if sample.selected_target is not None
    }
    rpm_target = (
        next(iter(published_rpm_targets))
        if len(published_rpm_targets) == 1
        else slot.stationary_rpm_native
    )
    return _CurrentRunContext(
        kind=kind,
        rpm=rpm,
        slot=slot,
        max_trim=max_trim,
        efficiencies=efficiencies,
        rpm_target=rpm_target,
        calibration=calibration,
    )


def _current_run(
    samples: Sequence[Sample],
    start: int,
    end: int,
    calibration: HoldCalibration,
    timing: TraceTiming | None = None,
) -> HoldRun:
    """Audit one run of the current runtime by the views that its snapshots
    carry; see the module description."""
    run = samples[start : end + 1]
    failures: list[tuple[int, str]] = []
    ctx = _current_run_context(samples, start, end, calibration, failures)
    law_ticks = actuation_ticks = input_ticks = floor_ticks = 0
    targets: set[int] = set()
    if ctx.kind == rolling_launch.Branch.ROLLING:
        replayed, law_ticks, _bounds = _replay(
            samples,
            (start, end),
            calibration,
            ctx.slot,
            fields=("control_error", "law_output"),
        )
        failures.extend(replayed)
    for sample in run:
        law_ticks += _check_rpm_law(sample, ctx, failures)
        floor_ticks += _check_mode_trim(sample, ctx, failures)
        actuation_ticks += _check_actuation(sample, ctx, failures)
        input_ticks += _check_inputs(sample, ctx, targets, failures)
    target_check = _check_selected_targets(samples, start, ctx, targets, failures)
    speed_source_ticks = _speed_sources(samples, (start, end), calibration, timing, failures)
    speeds = [
        sample.speed_kmh * 10 - sample.control_error
        for sample in run
        if sample.speed_kmh is not None and sample.control_error is not None
    ]
    requested: int | None = None
    owed: tuple[float, float] | None = None
    if calibration.hold:
        requested, owed = _consumed_cuts(samples, start, end, failures)
    abort_reason = _abort_reason(samples, end)
    release_cuts = _release_cuts(samples, end, failures, kind=ctx.kind, abort_reason=abort_reason)
    veto = veto_check(samples, start, end, calibration)
    regulation = None
    if veto is not None and ctx.kind is not None:
        target = ctx.rpm_target if ctx.rpm else (next(iter(targets)) if len(targets) == 1 else None)
        regulation = run_regulation(samples, (start, end), ctx.kind, target, veto.classified_ticks)
    return HoldRun(
        start_tick=samples[start].tick,
        end_tick=samples[end].tick,
        abort_reason=abort_reason,
        law_ticks=law_ticks,
        failures=tuple(sorted(set(failures))),
        target_speed=(
            (min(speeds), max(speeds))
            if speeds and ctx.kind == rolling_launch.Branch.ROLLING
            else None
        ),
        requested_cuts=requested,
        owed=owed,
        floor_ticks=floor_ticks,
        kind=ctx.kind,
        actuation_ticks=actuation_ticks,
        input_ticks=input_ticks,
        release_cuts=release_cuts,
        veto=veto,
        target_check=target_check,
        speed_source_ticks=speed_source_ticks,
        regulation=regulation,
    )


def audit_hold(
    samples: Sequence[Sample],
    calibration: HoldCalibration,
    timing: TraceTiming | None = None,
) -> tuple[HoldRun, ...]:
    """Audit every ACTIVE run of the verified snapshots.

    The replay steps the controller once per snapshot, so a capture whose
    snapshots do not step by one tick, which a tick divisor above 1
    produces, is refused. A record of the current runtime audits the runs
    by the schema 6 views of the page configurations; a historical record
    replays the speed hold of its endpoint. `timing` is the TraceTiming of
    a TRC whose pages align with the snapshots; its 0x284 frames check the
    speed samples of the current runtime.
    """
    sample_list = list(samples)
    if not any(sample.phase is not None for sample in sample_list):
        raise ValueError("the capture carries no Rolling Launch phase")
    step = math.gcd(*(after.tick - before.tick for before, after in pairwise(sample_list)))
    if step > 1:
        raise ValueError(
            f"the snapshots step by {step} ticks; the hold audit needs one snapshot per tick"
        )
    is_historical = calibration.table is None
    views = HISTORICAL_VIEWS if is_historical else CURRENT_VIEWS
    active = rolling_launch.Phase.ACTIVE
    runs: list[HoldRun] = []
    index = 0
    while index < len(sample_list):
        if sample_list[index].phase != active:
            index += 1
            continue
        start = index
        while (
            index + 1 < len(sample_list)
            and sample_list[index + 1].phase == active
            and sample_list[index + 1].tick == sample_list[index].tick + 1
        ):
            index += 1
        gap = _gap_run(sample_list, start, index, views)
        if gap is not None:
            runs.append(gap)
        elif is_historical:
            runs.append(_run(sample_list, start, index, calibration))
        else:
            runs.append(_current_run(sample_list, start, index, calibration, timing))
        index += 1
    return tuple(runs)
