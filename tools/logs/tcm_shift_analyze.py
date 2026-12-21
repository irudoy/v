"""Per-capture shift, status-episode, burst, and state analysis for ``tcm_shift_audit``."""

from __future__ import annotations

import bisect
import itertools
import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from tools.logs.tcm_shift_capture import (
    BINDING_FRAMES,
    BINDING_WINDOW_S,
    BURST_MARGIN_S,
    BURST_REFERENCE_S,
    CLOSED_PEDAL_APP1,
    DIVERGENCE_TAIL_S,
    DRIVE_SELECTORS,
    EPISODE_MARGIN_S,
    IDLE_SHIFT_CODE,
    MANUAL_SELECTORS,
    RATIO_MIN_OUTPUT,
    RATIO_MIN_TURBINE,
    STATUS_EPISODE_VALUE,
    TRANSITION_GAP_S,
    Capture,
    Episode,
    Pass,
    ShiftEvent,
    Snapshot,
    TcmFrame,
    _before,
    _between,
    _frame_at,
    _rounded,
    _run_count,
    _snapshot_at,
    mechanical_gear,
    pack,
    pedal_class,
    read_trc,
    reduction_bursts,
    reduction_relation,
    selector_name,
    shift_events,
    snapshot_runs,
    status_episodes,
    unpack,
)
from tools.logs.tcm_shift_code import shift_code_index
from tools.logs.telemetry_model import RPM_PER_COUNT
from tools.logs.torque_scale_audit import RE5R05A_RATIOS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path


@dataclass(frozen=True)
class _BurstRow:
    start_s: float
    end_s: float
    frames: int
    event: ShiftEvent | None
    diverged: list[Pass]


@dataclass(frozen=True)
class _Context:
    path: Path
    capture: Capture
    tcm: tuple[TcmFrame, ...]
    passes: tuple[Pass, ...]
    snapshots: tuple[Snapshot, ...]
    tcm_times: list[float]
    pass_times: list[float]
    snapshot_starts: list[float]
    default_word_b: int
    events: list[ShiftEvent]
    episodes: list[Episode]
    bursts: list[tuple[int, int]]
    event_windows: list[tuple[float, float]]

    def event_of(self, index: int, last: Callable[[ShiftEvent], int]) -> ShiftEvent | None:
        return next(
            (event for event in self.events if event.target_index <= index <= last(event)), None
        )

    def window_indices(self, start: float, end: float) -> range:
        return range(
            bisect.bisect_left(self.snapshot_starts, start),
            bisect.bisect_right(self.snapshot_starts, end),
        )


def _in_windows(windows: Sequence[tuple[float, float]], seconds: float) -> bool:
    return any(start <= seconds <= end for start, end in windows)


def _covering(spans: Sequence[tuple[float, float]], seconds: float) -> int | None:
    return next((k for k, (start, end) in enumerate(spans) if start <= seconds <= end), None)


def _preceding(spans: Sequence[tuple[float, float]], seconds: float) -> tuple[float, float] | None:
    """Latest span that begins by `seconds` and ends at most TRANSITION_GAP_S before it."""
    found = [
        (start, end)
        for start, end in spans
        if start <= seconds and end >= seconds - TRANSITION_GAP_S
    ]
    return found[-1] if found else None


def _build_context(path: Path) -> _Context:
    capture = read_trc(path)
    tcm = capture.tcm
    passes = capture.passes
    snapshots = capture.snapshots
    default_word_b = statistics.mode(frame.word_b for frame in tcm)
    events = shift_events(tcm)
    event_windows = [
        (
            tcm[event.target_index].seconds - BURST_MARGIN_S[0],
            tcm[event.window_end_index].seconds + BURST_MARGIN_S[1],
        )
        for event in events
    ]
    return _Context(
        path=path,
        capture=capture,
        tcm=tcm,
        passes=passes,
        snapshots=snapshots,
        tcm_times=[frame.seconds for frame in tcm],
        pass_times=[item.seconds for item in passes],
        snapshot_starts=[snapshot.first_page_s for snapshot in snapshots],
        default_word_b=default_word_b,
        events=events,
        episodes=status_episodes(tcm, default_word_b),
        bursts=reduction_bursts(tcm),
        event_windows=event_windows,
    )


def _analyze_episodes(
    ctx: _Context, floors: Sequence[int]
) -> tuple[list[tuple[float, float]], list[dict[str, Any]], set[int]]:
    episode_windows: list[tuple[float, float]] = []
    episode_rows: list[dict[str, Any]] = []
    for episode in ctx.episodes:
        start_s = ctx.tcm[episode.start_index].seconds
        end_s = ctx.tcm[episode.end_index].seconds
        settled_s = ctx.tcm[episode.settled_index].seconds
        window = (start_s - EPISODE_MARGIN_S[0], settled_s + EPISODE_MARGIN_S[1])
        episode_windows.append(window)
        event = ctx.event_of(episode.start_index, lambda item: item.end_index)
        if event is None or not event.completed:
            raise ValueError(
                f"{ctx.path}: status episode at {start_s:.3f} s outside a completed shift"
            )
        ramp = [ctx.tcm[k].word_b for k in range(episode.end_index + 1, episode.settled_index + 1)]
        target = ctx.tcm[event.target_index]
        code_index = shift_code_index(target.shift_code)
        window_passes = _between(ctx.passes, ctx.pass_times, *window)
        floor_items = [
            item
            for item in window_passes
            if item.snapshot.request_raw == floors[code_index]
            and item.request_word != pack(item.snapshot.request_raw)
        ]
        floor_ticks = [item.snapshot.tick for item in floor_items]
        floor_requests = [unpack(item.request_word) for item in floor_items]
        episode_rows.append(
            {
                "shift": event.name,
                "selector": target.selector,
                "rpm": _snapshot_at(ctx.snapshots, ctx.snapshot_starts, target.seconds).rpm_raw
                * RPM_PER_COUNT,
                "start_s": start_s,
                "value_frames": episode.value_frames,
                "gap_frames": episode.end_index - episode.start_index + 1 - episode.value_frames,
                "start_delay_s": start_s - target.seconds,
                "seconds": end_s - start_s,
                "end_lead_s": ctx.tcm[event.end_index].seconds - end_s,
                "word_b_during": sorted(
                    {
                        ctx.tcm[k].word_b
                        for k in range(episode.start_index, episode.end_index + 1)
                        if ctx.tcm[k].status == STATUS_EPISODE_VALUE
                    }
                ),
                "word_b_restart": ramp[0],
                "word_b_steps": sorted({b - a for a, b in itertools.pairwise(ramp)} - {0}),
                "ramp_s": settled_s - end_s,
                "request_mismatch_passes": sum(
                    1
                    for item in window_passes
                    if item.request_word != pack(item.snapshot.request_raw)
                ),
                "shift_code": code_index,
                "floor_passes": len(floor_ticks),
                "floor_tick_span": floor_ticks[-1] - floor_ticks[0] + 1 if floor_ticks else 0,
                "floor_start_s": [_rounded(floor_items[0].seconds)] if floor_items else [],
                "floor_request_range": (
                    [min(floor_requests), max(floor_requests)] if floor_requests else []
                ),
            }
        )
    episode_targets = {
        event.target_index
        for event in ctx.events
        for episode in ctx.episodes
        if event.target_index <= episode.start_index <= event.end_index
    }
    return episode_windows, episode_rows, episode_targets


def _analyze_downshifts(ctx: _Context, episode_targets: set[int]) -> list[dict[str, Any]]:
    downshifts: list[dict[str, Any]] = []
    for event in ctx.events:
        if event.upshift:
            continue
        target = ctx.tcm[event.target_index]
        snapshot = _snapshot_at(ctx.snapshots, ctx.snapshot_starts, target.seconds)
        downshifts.append(
            {
                "shift": event.name,
                "rpm": snapshot.rpm_raw * RPM_PER_COUNT,
                "app1": snapshot.app1_raw,
                "selector": target.selector,
                "class": pedal_class(event, target.selector, snapshot.app1_raw),
                "episode": event.target_index in episode_targets,
            }
        )
    return downshifts


def _burst_upshift_rows(ctx: _Context, burst_rows: Sequence[_BurstRow]) -> list[dict[str, Any]]:
    burst_upshifts: list[dict[str, Any]] = []
    for row in burst_rows:
        event = row.event
        if event is None or not event.upshift or not row.diverged:
            continue
        reference = _before(
            ctx.snapshots, ctx.snapshot_starts, row.start_s - BURST_REFERENCE_S, row.start_s
        )
        diverged = row.diverged
        burst_upshifts.append(
            {
                "shift": event.name,
                "onset_lag_s": diverged[0].seconds - row.start_s,
                "app1_before": reference[-1].app1_raw,
                "app1_min": min(item.snapshot.app1_raw for item in diverged),
                "timing_base": statistics.median_low(item.timing_raw for item in reference),
                "timing_min": min(item.snapshot.timing_raw for item in diverged),
                "word_gap_min": min(item.actual_word - item.parallel_word for item in diverged),
            }
        )
    return burst_upshifts


def _analyze_bursts(
    ctx: _Context, episode_windows: Sequence[tuple[float, float]]
) -> tuple[list[_BurstRow], list[tuple[float, float]], dict[str, Any]]:
    burst_rows: list[_BurstRow] = []
    for start, end in ctx.bursts:
        start_s = ctx.tcm[start].seconds
        window = _between(
            ctx.passes,
            ctx.pass_times,
            start_s - BURST_MARGIN_S[0],
            ctx.tcm[end].seconds + BURST_MARGIN_S[1],
        )
        burst_rows.append(
            _BurstRow(
                start_s=start_s,
                end_s=ctx.tcm[end].seconds,
                frames=sum(1 for k in range(start, end + 1) if ctx.tcm[k].reduction),
                event=ctx.event_of(start, lambda item: item.window_end_index),
                diverged=[item for item in window if item.diverged],
            )
        )
    burst_windows = [
        (row.start_s - BURST_MARGIN_S[0], row.end_s + BURST_MARGIN_S[1]) for row in burst_rows
    ]
    divergence = [item for item in ctx.passes if item.diverged]
    in_burst = [item for item in divergence if _in_windows(burst_windows, item.seconds)]
    in_status = [
        item
        for item in divergence
        if item not in in_burst and _in_windows(episode_windows, item.seconds)
    ]
    burst_upshifts = _burst_upshift_rows(ctx, burst_rows)
    upshift_without_burst = 0
    upshift_without_burst_divergence = 0
    for event in ctx.events:
        if not event.upshift or any(row.event is event for row in burst_rows):
            continue
        upshift_without_burst += 1
        window = _between(
            ctx.passes,
            ctx.pass_times,
            ctx.tcm[event.target_index].seconds,
            ctx.tcm[event.window_end_index].seconds + DIVERGENCE_TAIL_S,
        )
        upshift_without_burst_divergence += sum(1 for item in window if item.diverged)
    figures: dict[str, Any] = {
        "burst_count": len(ctx.bursts),
        "burst_frames": sum(row.frames for row in burst_rows),
        "bursts_outside_events": sum(1 for row in burst_rows if row.event is None),
        "burst_upshift_count": sum(
            1 for row in burst_rows if row.event is not None and row.event.upshift
        ),
        "burst_downshift_count": sum(
            1 for row in burst_rows if row.event is not None and not row.event.upshift
        ),
        "burst_upshift_divergence_count": len(burst_upshifts),
        "burst_downshift_divergence_passes": sum(
            len(row.diverged)
            for row in burst_rows
            if row.event is not None and not row.event.upshift
        ),
        "burst_upshifts": burst_upshifts,
        "upshift_without_burst_count": upshift_without_burst,
        "upshift_without_burst_divergence_passes": upshift_without_burst_divergence,
        "divergence_passes": len(divergence),
        "divergence_below_parallel_passes": sum(
            1 for item in divergence if item.actual_word < item.parallel_word
        ),
        "divergence_in_burst_passes": len(in_burst),
        "divergence_in_status_passes": len(in_status),
        "divergence_other_passes": len(divergence) - len(in_burst) - len(in_status),
    }
    return burst_rows, burst_windows, figures


def _analyze_requests(
    ctx: _Context, episode_windows: Sequence[tuple[float, float]]
) -> dict[str, Any]:
    mismatches = [
        item for item in ctx.passes if item.request_word != pack(item.snapshot.request_raw)
    ]
    status_times = [frame.seconds for frame in ctx.tcm if frame.status == STATUS_EPISODE_VALUE]
    mismatch_lags: list[float] = []
    for item in mismatches:
        index = bisect.bisect_right(status_times, item.seconds) - 1
        if index >= 0:
            mismatch_lags.append(item.seconds - status_times[index])
    binding = 0
    binding_equal = 0
    binding_unequal_s: list[float] = []
    for item in ctx.passes:
        index = _frame_at(ctx.tcm_times, item.seconds)
        candidates = {
            ctx.tcm[k].word_b
            for k in range(max(0, index - BINDING_FRAMES + 1), index + 1)
            if item.seconds - ctx.tcm[k].seconds <= BINDING_WINDOW_S
        } - {ctx.default_word_b}
        if not candidates or unpack(item.request_word) <= max(map(unpack, candidates)):
            continue
        binding += 1
        if any(item.snapshot.request_raw == unpack(word) for word in candidates):
            binding_equal += 1
        else:
            binding_unequal_s.append(_rounded(item.seconds))
    return {
        "fuel_inhibit_passes": sum(1 for item in ctx.passes if item.snapshot.fuel_inhibit_mask),
        "request_identity_passes": len(ctx.passes) - len(mismatches),
        "request_mismatch_passes": len(mismatches),
        "request_mismatch_above_passes": sum(
            1 for item in mismatches if pack(item.snapshot.request_raw) > item.request_word
        ),
        "request_mismatch_runs": _run_count(
            [item.seconds for item in mismatches], BINDING_WINDOW_S
        ),
        "request_mismatch_outside_episodes": sum(
            1 for item in mismatches if not _in_windows(episode_windows, item.seconds)
        ),
        "request_mismatch_without_status": len(mismatches) - len(mismatch_lags),
        "request_mismatch_status_lag_max_s": _rounded(max(mismatch_lags, default=0.0)),
        "limited_equals_request_passes": sum(
            1 for item in ctx.passes if item.limited_word == item.request_word
        ),
        "binding_passes": binding,
        "binding_equal_passes": binding_equal,
        "binding_unequal_s": binding_unequal_s,
    }


def _analyze_gear_signals(ctx: _Context) -> dict[str, Any]:
    phase_frames = 0
    phase_equal = 0
    phase_gears: set[int] = set()
    ratio_frames = 0
    ratio_matched = 0
    ratio_other_gear = 0
    ratios: dict[int, list[float]] = {gear: [] for gear in RE5R05A_RATIOS}
    valid_selectors = set(DRIVE_SELECTORS) | set(MANUAL_SELECTORS)
    for frame in ctx.tcm:
        if (
            frame.selector not in valid_selectors
            or not 1 <= frame.current <= 5
            or frame.target != frame.current
            or frame.shift_code != IDLE_SHIFT_CODE
        ):
            continue
        phase_frames += 1
        phase_equal += frame.gear_phase == frame.current - 1
        phase_gears.add(frame.current)
        if frame.turbine_speed < RATIO_MIN_TURBINE or frame.output_speed < RATIO_MIN_OUTPUT:
            continue
        ratio_frames += 1
        ratios[frame.current].append(frame.output_speed / frame.turbine_speed)
        gear = mechanical_gear(frame.output_speed, frame.turbine_speed)
        if gear == frame.current:
            ratio_matched += 1
        elif gear is not None and gear != 0:
            ratio_other_gear += 1
    manual_frames = 0
    manual_equal = 0
    manual_positions: set[int] = set()
    for seconds, selector in ctx.capture.selector_frames:
        index = _frame_at(ctx.tcm_times, seconds)
        if selector not in MANUAL_SELECTORS or index < 0:
            continue
        manual_frames += 1
        manual_equal += MANUAL_SELECTORS[selector] == ctx.tcm[index].target
        manual_positions.add(MANUAL_SELECTORS[selector])
    return {
        "phase_frames": phase_frames,
        "phase_equal_frames": phase_equal,
        "phase_gears": sorted(phase_gears),
        "ratio_frames": ratio_frames,
        "ratio_matched_frames": ratio_matched,
        "ratio_other_gear_frames": ratio_other_gear,
        "ratios": ratios,
        "manual_frames": manual_frames,
        "manual_equal_frames": manual_equal,
        "manual_positions": sorted(manual_positions),
    }


def _analyze_closed_pedal(ctx: _Context) -> dict[str, Any]:
    closed_rise: list[int] = []
    closed_max: list[int] = []
    for event in ctx.events:
        if event.upshift:
            continue
        start_s = ctx.tcm[event.target_index].seconds
        window = _between(
            ctx.snapshots, ctx.snapshot_starts, start_s, ctx.tcm[event.window_end_index].seconds
        )
        if not window or any(snapshot.app1_raw > CLOSED_PEDAL_APP1 for snapshot in window):
            continue
        start = _snapshot_at(ctx.snapshots, ctx.snapshot_starts, start_s)
        peak = max(snapshot.throttle_target_raw for snapshot in window)
        closed_rise.append(peak - start.throttle_target_raw)
        closed_max.append(peak)
    return {
        "closed_pedal_downshift_count": len(closed_rise),
        "closed_pedal_target_rise_max": max(closed_rise, default=0),
        "closed_pedal_target_max": max(closed_max, default=0),
    }


def _analyze_reduction_runs(
    ctx: _Context, kinds: Sequence[str], burst_windows: Sequence[tuple[float, float]]
) -> list[dict[str, Any]]:
    reduction_rows: list[dict[str, Any]] = []
    for start, end in snapshot_runs(ctx.snapshots, lambda index: kinds[index] == "other"):
        run = ctx.snapshots[start : end + 1]
        values = [snapshot.reduction_raw for snapshot in run if snapshot.reduction_raw is not None]
        first_s = run[0].first_page_s
        frame_index = _frame_at(ctx.tcm_times, first_s)
        frame = ctx.tcm[frame_index] if frame_index >= 0 else None
        event_index = _covering(ctx.event_windows, first_s)
        reduction_rows.append(
            {
                "start_s": first_s,
                "passes": len(run),
                "peak": max(values),
                "low_byte": any(value & 0xFF for value in values),
                "non_increasing": all(b <= a for a, b in itertools.pairwise(values)),
                "burst": _covering(burst_windows, first_s) is not None,
                "event": ctx.events[event_index].name if event_index is not None else "",
                "selector": selector_name(frame.selector) if frame else "",
                "gear": frame.current if frame else 0,
            }
        )
    return reduction_rows


def _analyze_transition_runs(ctx: _Context) -> list[dict[str, Any]]:
    reduction_spans = [
        (ctx.snapshots[start].first_page_s, ctx.snapshots[end].first_page_s)
        for start, end in snapshot_runs(
            ctx.snapshots, lambda index: ctx.snapshots[index].reduction_raw not in (None, 0)
        )
    ]
    burst_spans = [(ctx.tcm[start].seconds, ctx.tcm[end].seconds) for start, end in ctx.bursts]
    transition_rows: list[dict[str, Any]] = []
    for start, end in snapshot_runs(
        ctx.snapshots, lambda index: ctx.snapshots[index].transition_raw not in (None, 0)
    ):
        run = ctx.snapshots[start : end + 1]
        first_s = run[0].first_page_s
        follower = ctx.snapshots[end + 1] if end + 1 < len(ctx.snapshots) else None
        if follower is None or follower.tick != run[-1].tick + 1:
            ending = "gap"
        elif follower.transition_raw is None:
            ending = "unobserved"
        else:
            ending = "zero"
        burst = _preceding(burst_spans, first_s)
        reduction = _preceding(reduction_spans, first_s)
        if burst is not None:
            name, span = "burst", burst
        elif reduction is not None:
            name, span = "reduction", reduction
        else:
            name, span = "none", None
        onset = -1.0 if span is None else first_s - span[0]
        gap = -1.0 if span is None else max(0.0, first_s - span[1])
        reference = _before(
            ctx.snapshots, ctx.snapshot_starts, first_s - BURST_REFERENCE_S, first_s
        )
        transitions = [
            snapshot.transition_raw for snapshot in run if snapshot.transition_raw is not None
        ]
        transition_rows.append(
            {
                "start_s": first_s,
                "passes": len(run),
                "peak_high": max(transitions) >> 8,
                "end": ending,
                "preceding": name,
                "onset_lag_s": onset,
                "preceding_gap_s": gap,
                "timing_base": statistics.median_low(
                    snapshot.timing_raw for snapshot in (reference or run[:1])
                ),
                "timing_min": min(snapshot.timing_raw for snapshot in run),
            }
        )
    return transition_rows


def _analyze_states(ctx: _Context, burst_windows: Sequence[tuple[float, float]]) -> dict[str, Any]:
    relation = reduction_relation(ctx.snapshots, ctx.tcm, ctx.tcm_times)
    kinds = [kind for kind, _ in relation]
    lag_counts = [0] * BINDING_FRAMES
    for kind, lag in relation:
        if kind == "direct" and lag is not None:
            lag_counts[lag] += 1
    reduction_rows = _analyze_reduction_runs(ctx, kinds, burst_windows)
    transition_rows = _analyze_transition_runs(ctx)
    burst_coverage: list[str] = []
    burst_followed = 0
    for window in burst_windows:
        indices = ctx.window_indices(*window)
        observed = sum(1 for index in indices if ctx.snapshots[index].transition_raw is not None)
        burst_coverage.append(
            "none" if not observed else "full" if observed == len(indices) else "partial"
        )
        burst_followed += any(
            kinds[index] == "direct" and ctx.snapshots[index].reduction_raw not in (None, 0)
            for index in indices
        )
    return {
        "reduction_observed_snapshots": sum(1 for kind in kinds if kind != "unobserved"),
        "reduction_unbound_snapshots": kinds.count("unbound"),
        "reduction_direct_zero_snapshots": sum(
            1
            for kind, snapshot in zip(kinds, ctx.snapshots, strict=True)
            if kind == "direct" and snapshot.reduction_raw == 0
        ),
        "reduction_direct_nonzero_snapshots": sum(
            1
            for kind, snapshot in zip(kinds, ctx.snapshots, strict=True)
            if kind == "direct" and snapshot.reduction_raw not in (None, 0)
        ),
        "reduction_cleared_snapshots": kinds.count("cleared"),
        "reduction_other_snapshots": kinds.count("other"),
        "reduction_other_run_count": len(reduction_rows),
        "reduction_low_byte_snapshots": sum(
            1
            for snapshot in ctx.snapshots
            if snapshot.reduction_raw is not None and snapshot.reduction_raw & 0xFF
        ),
        "reduction_lag_counts": lag_counts,
        "burst_reduction_followed_count": burst_followed,
        "transition_observed_snapshots": sum(
            1 for snapshot in ctx.snapshots if snapshot.transition_raw is not None
        ),
        "transition_unobserved_snapshots": sum(
            1 for snapshot in ctx.snapshots if snapshot.transition_raw is None
        ),
        "transition_run_count": len(transition_rows),
        "transition_after_burst_runs": sum(
            1 for row in transition_rows if row["preceding"] == "burst"
        ),
        "transition_after_reduction_runs": sum(
            1 for row in transition_rows if row["preceding"] == "reduction"
        ),
        "transition_unpreceded_runs": sum(
            1 for row in transition_rows if row["preceding"] == "none"
        ),
        "transition_peak_high_max": max((row["peak_high"] for row in transition_rows), default=0),
        "burst_transition_full_count": burst_coverage.count("full"),
        "burst_transition_partial_count": burst_coverage.count("partial"),
        "burst_transition_none_count": burst_coverage.count("none"),
        "reduction_runs": reduction_rows,
        "transition_runs": transition_rows,
    }


def _build_event_rows(
    ctx: _Context, burst_rows: Sequence[_BurstRow], episode_targets: set[int]
) -> list[dict[str, Any]]:
    event_rows: list[dict[str, Any]] = []
    for event, window in zip(ctx.events, ctx.event_windows, strict=True):
        target = ctx.tcm[event.target_index]
        start_s = target.seconds
        snapshot = _snapshot_at(ctx.snapshots, ctx.snapshot_starts, start_s)
        inside = [ctx.snapshots[index] for index in ctx.window_indices(*window)]
        window_passes = _between(ctx.passes, ctx.pass_times, *window)
        reference = _before(
            ctx.snapshots, ctx.snapshot_starts, start_s - BURST_REFERENCE_S, start_s
        )
        shift_window = _between(
            ctx.snapshots, ctx.snapshot_starts, start_s, ctx.tcm[event.window_end_index].seconds
        )
        reductions = [item.reduction_raw for item in inside if item.reduction_raw is not None]
        transitions = [item.transition_raw for item in inside if item.transition_raw is not None]
        pass_index = _frame_at(ctx.pass_times, start_s)
        start_pass = (
            ctx.passes[pass_index]
            if pass_index >= 0 and start_s - ctx.passes[pass_index].seconds <= BINDING_WINDOW_S
            else None
        )
        pedal_words = [
            item.pedal_word
            for item in _between(
                ctx.passes, ctx.pass_times, start_s, ctx.tcm[event.window_end_index].seconds
            )
            if item.pedal_word is not None
        ]
        event_rows.append(
            {
                "start_s": _rounded(start_s),
                "shift": event.name,
                "completed": event.completed,
                "selector": selector_name(target.selector),
                "class": pedal_class(event, target.selector, snapshot.app1_raw),
                "rpm": snapshot.rpm_raw * RPM_PER_COUNT,
                "app1_start": snapshot.app1_raw,
                "app1_max": max(
                    (item.app1_raw for item in shift_window), default=snapshot.app1_raw
                ),
                "pedal_word_start": None if start_pass is None else start_pass.pedal_word,
                "pedal_word_max": max(pedal_words, default=None),
                "shift_code": shift_code_index(target.shift_code),
                "burst_frames": sum(row.frames for row in burst_rows if row.event is event),
                "episode": event.target_index in episode_targets,
                "request_word_min": min(
                    (item.request_word for item in window_passes), default=None
                ),
                "actual_word_min": min((item.actual_word for item in window_passes), default=None),
                "divergence_passes": sum(1 for item in window_passes if item.diverged),
                "fuel_inhibit_passes": sum(
                    1 for item in window_passes if item.snapshot.fuel_inhibit_mask
                ),
                "reduction_peak": max(reductions, default=None),
                "reduction_observed": len(reductions),
                "transition_peak_high": max(transitions) >> 8 if transitions else None,
                "transition_observed": len(transitions),
                "snapshots": len(inside),
                "timing_base": (
                    statistics.median_low(item.timing_raw for item in reference)
                    if reference
                    else None
                ),
                "timing_min": min((item.timing_raw for item in inside), default=None),
                "window_s": _rounded(window[1] - window[0]),
            }
        )
    return event_rows


def _analyze_shift_codes(ctx: _Context) -> dict[str, Any]:
    codes: dict[str, set[int]] = {}
    constant_codes = 0
    for event in ctx.events:
        codes.setdefault(event.name, set()).add(ctx.tcm[event.target_index].shift_code)
        values = {ctx.tcm[k].shift_code for k in range(event.target_index, event.window_end_index)}
        constant_codes += len(values) == 1 and IDLE_SHIFT_CODE not in values
    boundaries = {event.target_index for event in ctx.events} | {
        event.window_end_index for event in ctx.events
    }
    return {
        "shift_codes": codes,
        "event_shift_code_constant_count": constant_codes,
        "shift_code_changes_outside_events": sum(
            1
            for k in range(1, len(ctx.tcm))
            if ctx.tcm[k].shift_code != ctx.tcm[k - 1].shift_code and k not in boundaries
        ),
    }


def audit_capture(path: Path, code: dict[str, Any]) -> dict[str, Any]:
    ctx = _build_context(path)
    episode_windows, episode_rows, episode_targets = _analyze_episodes(
        ctx, code["code_floor_values"]
    )
    burst_rows, burst_windows, burst_figures = _analyze_bursts(ctx, episode_windows)
    return {
        "capture": ctx.capture,
        "snapshot_count": len(ctx.snapshots),
        "pass_count": len(ctx.passes),
        "tcm_group_count": len(ctx.tcm),
        "counter_pair_count": len(ctx.tcm) - 1,
        "counter_step_count": sum(
            1
            for k in range(1, len(ctx.tcm))
            if (ctx.tcm[k].counter - ctx.tcm[k - 1].counter) % 16 == 1
        ),
        "status_bit4_count": sum(1 for frame in ctx.tcm if frame.gear[4] & 0x10),
        "status_values": sorted({frame.status for frame in ctx.tcm}),
        "status_value_3_frames": sum(
            1 for frame in ctx.tcm if frame.status == STATUS_EPISODE_VALUE
        ),
        "word_a_values": sorted({frame.word_a for frame in ctx.tcm}),
        "word_b_default": ctx.default_word_b,
        "word_b_other_frames": sum(1 for frame in ctx.tcm if frame.word_b != ctx.default_word_b),
        "word_b_other_outside_episodes": sum(
            1
            for frame in ctx.tcm
            if frame.word_b != ctx.default_word_b
            and not _in_windows(episode_windows, frame.seconds)
        ),
        "episodes": episode_rows,
        "event_count": len(ctx.events),
        "upshift_count": sum(1 for event in ctx.events if event.upshift),
        "downshift_count": sum(1 for event in ctx.events if not event.upshift),
        "incomplete_event_count": sum(1 for event in ctx.events if not event.completed),
        "downshifts": _analyze_downshifts(ctx, episode_targets),
        **_analyze_shift_codes(ctx),
        **burst_figures,
        **_analyze_requests(ctx, episode_windows),
        **_analyze_gear_signals(ctx),
        **_analyze_closed_pedal(ctx),
        **_analyze_states(ctx, burst_windows),
        "events": _build_event_rows(ctx, burst_rows, episode_targets),
    }
