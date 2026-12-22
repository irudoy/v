"""Raw CAN bus join and release cut-request timing for ``rolling_launch_audit``."""

from __future__ import annotations

import bisect
import statistics
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from patches.launch_control import launch_control as rolling_launch
from tools.logs import tcm_shift_audit
from tools.logs.rolling_launch_calibration import _reason_name
from tools.logs.rolling_launch_capture import BRAKE_FRAME_ID, BUS_IDS
from tools.logs.telemetry_model import BASE_TICK_SECONDS

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from tools.logs.rolling_launch_calibration import HoldRun
    from tools.logs.rolling_launch_capture import Capture, Sample


def decode_speed_word(data: bytes) -> int:
    """JK08A 0x284/0x280 bytes 4..5 in native 0.1 km/h counts.

    The selected receiver divides the big-endian word by ten, truncating,
    and maps the invalid wire word 0xFFFF to zero (kb 7mfk:000c4506).
    """
    if len(data) < 6:
        raise ValueError("speed frame needs bytes 4 and 5")
    word = int.from_bytes(data[4:6], "big")
    return 0 if word == 0xFFFF else word // 10


class _BusIndex:
    def __init__(self, frames: Sequence[tuple[float, bytes]]) -> None:
        self.frames = frames
        self.times = [time for time, _ in frames]

    def before(self, time: float, age_ms: float = 25) -> tuple[float, bytes] | None:
        index = bisect.bisect_right(self.times, time) - 1
        if index < 0 or time - self.times[index] > age_ms:
            return None
        return self.frames[index]

    def between(self, start: float, end: float) -> Sequence[tuple[float, bytes]]:
        return self.frames[
            bisect.bisect_left(self.times, start) : bisect.bisect_left(self.times, end)
        ]


def _range(values: Sequence[float]) -> list[float] | None:
    return [min(values), statistics.median(values), max(values)] if values else None


def _tcm_groups(bus: Mapping[int, _BusIndex]) -> list[tcm_shift_audit.TcmFrame]:
    """Use the existing TCM field decoder on complete back-to-back groups."""
    result = []
    for time, speed in bus[0x176].frames:
        gear = bus[0x174].before(time, tcm_shift_audit.TCM_GROUP_MS)
        index = bisect.bisect_left(bus[0x177].times, time)
        if gear is None or index == len(bus[0x177].frames):
            continue  # A trace can start or end inside a group.
        phase_time, phase = bus[0x177].frames[index]
        if phase_time - gear[0] >= tcm_shift_audit.TCM_GROUP_MS:
            raise ValueError("late 0x177 in TCM group")
        if min(len(gear[1]), len(speed), len(phase)) < 6:
            raise ValueError("short TCM group")
        selector = bus[0x421].before(time, 100)
        result.append(
            tcm_shift_audit.TcmFrame(
                time / 1000,
                gear[1],
                speed,
                phase,
                selector[1][0] if selector and selector[1] else None,
            )
        )
    return result


def _reference_ticks(capture: Capture, reference: Capture) -> dict[int, int]:
    """Join one producer run by tick modulo 65536 and verify its contents.

    A TRC can start before a wrap that precedes the MLG. Each capture must
    contain at most one occurrence of each 16-bit tick; otherwise the join
    is ambiguous. Matching ticks of distinct producer runs are refused.
    """
    indexes = {}
    for index, sample in enumerate(capture.samples):
        tick = sample.tick & 0xFFFF
        if tick in indexes:
            raise ValueError("ambiguous repeated tick in TRC/MLG join")
        indexes[tick] = index
    seen = set()
    matched = 0
    signature = (
        "rpm_raw",
        "phase",
        "configuration",
        "speed_error",
        "torque_fraction",
        "cut_requests",
        "control_error",
        "law_output",
        "consumed_q_sum",
        "app1_raw",
        "fuel_inhibit_mask",
    )
    for sample in reference.samples:
        tick = sample.tick & 0xFFFF
        if tick in seen:
            raise ValueError("ambiguous repeated tick in MLG reference")
        seen.add(tick)
        if tick in indexes:
            matched += 1
            other = capture.samples[indexes[tick]]
            if any(getattr(sample, key) != getattr(other, key) for key in signature):
                raise ValueError(f"tick {tick}: TRC and MLG snapshots differ")
    if not matched:
        raise ValueError("TRC and MLG have no matching snapshots")
    return indexes


def _speed_error(sample: Sample, kind: int | None) -> int | None:
    if sample.speed_error is not None:
        return sample.speed_error
    if kind == rolling_launch.Branch.ROLLING:
        return sample.control_error
    return None


def _speed_targets(
    samples: Sequence[Sample],
    times: Sequence[float],
    bus: Mapping[int, _BusIndex],
    kind: int | None = rolling_launch.Branch.ROLLING,
) -> dict[str, dict[str, object]]:
    """Intersect possible constant targets using the last two speed frames.

    RAM and the asynchronous CAN page do not share a sampling instant. The
    two preceding speed frames (at most 40 ms old) bracket that uncertainty.
    No target value is fitted or taken from the meter. An empty intersection
    disproves a candidate source; a nonempty one is only compatibility.
    """
    result: dict[str, dict[str, object]] = {}
    for can_id in (0x280, 0x284):
        intervals: list[tuple[int, int]] = []
        common: set[int] | None = None
        for sample, time in zip(samples, times, strict=True):
            error = _speed_error(sample, kind)
            if error is None:
                continue
            index = bisect.bisect_right(bus[can_id].times, time)
            words = [
                decode_speed_word(data) - error
                for frame_time, data in bus[can_id].frames[max(0, index - 2) : index]
                if time - frame_time <= 40
            ]
            if words:
                intervals.append((min(words), max(words)))
                candidates = set(words)
                common = candidates if common is None else common & candidates
        low = max((a for a, _ in intervals), default=None)
        high = min((b for _, b in intervals), default=None)
        result[f"0x{can_id:03X}"] = {
            "samples": len(intervals),
            "target_intersection_raw": [low, high] if intervals else None,
            "target_candidates_raw": sorted(common) if common is not None else None,
            "compatible": bool(common) if common is not None else None,
        }
    return result


def release_cut_request_timing(
    capture: Capture,
    start_index: int,
    exit_index: int,
    release_ms: float,
    rpm_frames: _BusIndex,
) -> dict[str, Any]:
    """Bound cut-request counter events between adjacent coherent snapshots.

    The counter counts requested cuts, not withheld sparks. Phase is fixed
    page 2, current every tick. The button attribute is host
    context from 0x239, not the debounced ECU input 0xFFFF2A85. A counter
    increment ending at the first non-ACTIVE snapshot spans the transition;
    only subsequent increments demonstrate counting after that snapshot.
    First-page times are capture proxies, not interrupt-event timestamps.
    """
    if capture.timing is None:
        raise ValueError("release cut timing requires a TRC")
    samples = capture.samples
    times = capture.timing.first_page_ms
    stop = next(
        (
            i
            for i in range(exit_index + 1, len(samples))
            if samples[i].phase == rolling_launch.Phase.ACTIVE
        ),
        len(samples),
    )
    deltas = {}
    complete = True
    for index in range(start_index + 1, stop):
        previous, sample = samples[index - 1 : index + 1]
        elapsed_ms = times[index] - times[index - 1]
        if (
            sample.tick != previous.tick + 1
            or not 0 < elapsed_ms <= 2000 * BASE_TICK_SECONDS
            or previous.cut_requests is None
            or sample.cut_requests is None
        ):
            complete = False
            continue
        deltas[index] = (sample.cut_requests - previous.cut_requests) & 0xFF
    host = next(
        (
            i
            for i in range(start_index, stop)
            if capture.timing.last_page_ms[i] >= release_ms
            and samples[i].button == rolling_launch.BUTTON_RELEASED
        ),
        None,
    )
    changes = [i for i, count in deltas.items() if count]
    result = {
        "host_release_snapshot_tick": samples[host].tick if host is not None else None,
        "host_release_snapshot_first_page_ms": times[host] if host is not None else None,
        "host_release_snapshot_ms": (
            capture.timing.last_page_ms[host] if host is not None else None
        ),
        "ecu_release_snapshot_ms": None,
        "phase_exit_snapshot_tick": samples[exit_index].tick,
        "phase_exit_snapshot_ms": times[exit_index],
        "phase_exit_interval_ms": [times[exit_index - 1], times[exit_index]],
        "phase_exit_counter_increment": deltas.get(exit_index),
        "requested_cuts_after_release_bounds": [
            sum(count for i, count in deltas.items() if times[i - 1] >= release_ms),
            sum(count for i, count in deltas.items() if times[i] > release_ms),
        ]
        if complete
        else None,
        "requested_cuts_after_phase_exit_snapshot": (
            sum(count for i, count in deltas.items() if i > exit_index) if complete else None
        ),
        "inactive_snapshots_checked": stop - exit_index - 1,
        "inactive_observation_ms": times[stop - 1] - times[exit_index],
        "counter_window_complete": complete,
        "last_increment_snapshot_tick": None,
        "last_increment_snapshot_ms": None,
        "last_cut_request_offset_ms_bounds": None,
        "last_cut_request_cycles_bounds": None,
    }
    if not changes:
        return result
    last = changes[-1]
    bounds = [times[last - 1] - release_ms, times[last] - release_ms]
    result.update(
        last_increment_snapshot_tick=samples[last].tick,
        last_increment_snapshot_ms=times[last],
        last_cut_request_offset_ms_bounds=bounds,
    )
    rpm_frame = rpm_frames.before(times[last])
    if rpm_frame is None or len(rpm_frame[1]) < 2:
        return result
    rpm = int.from_bytes(rpm_frame[1][:2], "big") / 8
    cycles = [ms * rpm / 120000 for ms in bounds]
    result.update(
        last_cut_request_rpm=rpm,
        last_cut_request_cycles_bounds=cycles,
        raw_release_one_cycle=(
            "unresolved_window"
            if not complete
            else "within_snapshot_bound"
            if cycles[1] <= 1
            else "beyond_snapshot_bound"
            if cycles[0] > 1
            else "straddles_one_cycle"
        ),
    )
    return result


def _gear_ratio_medians(tcm: Sequence[tcm_shift_audit.TcmFrame]) -> dict[str, float]:
    gear_ratios: dict[str, float] = {}
    for gear in tcm_shift_audit.RE5R05A_RATIOS:
        ratios = [
            frame.output_speed / frame.turbine_speed
            for frame in tcm
            if frame.current == frame.target == gear
            and frame.shift_code == tcm_shift_audit.IDLE_SHIFT_CODE
            and frame.selector
            in (*tcm_shift_audit.DRIVE_SELECTORS, *tcm_shift_audit.MANUAL_SELECTORS)
            and frame.turbine_speed >= tcm_shift_audit.RATIO_MIN_TURBINE
            and frame.output_speed >= tcm_shift_audit.RATIO_MIN_OUTPUT
        ]
        if ratios:
            gear_ratios[str(gear)] = statistics.median(ratios)
    return gear_ratios


def _release_times(
    buttons: Sequence[tuple[float, int]],
    bus: Mapping[int, _BusIndex],
) -> tuple[list[float], list[float]]:
    button_releases = [
        time
        for (_, previous), (time, button) in pairwise(buttons)
        if previous == rolling_launch.BUTTON_CANCEL and button == rolling_launch.BUTTON_RELEASED
    ]
    brake_frames = [
        (time, bool(data[6] & 0x10)) for time, data in bus[BRAKE_FRAME_ID].frames if len(data) >= 7
    ]
    brake_releases = [
        time
        for (_, prev_brake), (time, cur_brake) in pairwise(brake_frames)
        if prev_brake and not cur_brake
    ]
    return button_releases, brake_releases


def _torque_comparison(
    bus: Mapping[int, _BusIndex],
    start: float,
    end: float,
) -> dict[str, object]:
    equal = compared = 0
    actual: list[int] = []
    for time, data in bus[0x180].between(start, end):
        parallel = bus[0x160].before(time, 2)
        if len(data) < 5:
            raise ValueError("short 0x180 torque frame")
        word = data[2] << 4 | data[3] >> 4
        actual.append(word)
        if parallel and len(parallel[1]) >= 3:
            other = (parallel[1][1] & 15) << 8 | parallel[1][2]
            if 0xFFF not in (word, other):
                compared += 1
                equal += word == other
    return {
        "actual_word_range": _range(actual),
        "parallel_pairs": compared,
        "parallel_equal": equal,
        "torque_recovery_ms": None,
        "torque_recovery_cycles": None,
        "torque_recovery_status": "spark_veto_not_in_torque_estimate",
    }


def _apply_ecu_release_bounds(
    cut_timing: dict[str, Any],
    abort_reason: int | None,
    previous_ms: float,
    end_ms: float,
) -> None:
    if abort_reason in (
        rolling_launch.AbortReason.BUTTON_RELEASED,
        rolling_launch.AbortReason.BRAKE_RELEASED,
    ):
        # The runtime consumes the stable input after the stock ASCD
        # task and aborts in that pass. The input byte itself is absent.
        cut_timing["ecu_release_inferred_ms_bounds"] = [previous_ms, end_ms]
        reference_ms = previous_ms
    elif abort_reason in (
        rolling_launch.AbortReason.PEDAL_LOW,
        rolling_launch.AbortReason.RPM_LOW,
    ):
        # A released stable input overrides these gate reasons with
        # BUTTON_RELEASED. It has not been accepted at this abort pass.
        cut_timing["ecu_release_inferred_not_before_ms"] = end_ms
        reference_ms = end_ms
    else:
        return
    last = cut_timing["last_increment_snapshot_ms"]
    if (
        last is not None
        and "last_cut_request_rpm" in cut_timing
        and cut_timing["counter_window_complete"]
    ):
        upper = max(0, last - reference_ms)
        cut_timing["last_cut_request_after_ecu_release_upper_ms"] = upper
        cut_timing["last_cut_request_after_ecu_release_upper_cycles"] = (
            upper * cut_timing["last_cut_request_rpm"] / 120000
        )


def _attach_release_details(
    row: dict[str, Any],
    capture: Capture,
    run: HoldRun,
    span: tuple[int, int],
    bus: Mapping[int, _BusIndex],
) -> None:
    release = row["release_ms"]
    if release is None or capture.timing is None:
        return
    start_index, end_index = span
    next_frames = bus[0x180].between(release, release + 25)
    previous_frame = bus[0x180].before(release)
    if next_frames and previous_frame:
        time, _ = next_frames[0]
        rpm = int.from_bytes(previous_frame[1][:2], "big") / 8
        delay = time - release
        row.update(
            next_torque_frame_ms=delay,
            release_rpm=rpm,
            release_rpm_age_ms=release - previous_frame[0],
            next_torque_frame_cycles=delay * rpm / 120000,
        )
    cut_timing = release_cut_request_timing(capture, start_index, end_index, release, bus[0x180])
    _apply_ecu_release_bounds(
        cut_timing,
        run.abort_reason,
        capture.timing.first_page_ms[end_index - 1],
        capture.timing.first_page_ms[end_index],
    )
    row["cut_request_release"] = cut_timing
    last = cut_timing["last_increment_snapshot_ms"]
    row["last_cut_request_after_release_ms"] = (
        last - release if last is not None and last >= release else None
    )


def _joined_span(run: HoldRun, indexes: Mapping[int, int]) -> tuple[int, int] | None:
    raw_joined = [indexes.get(tick & 0xFFFF) for tick in range(run.start_tick, run.end_tick + 2)]
    joined = [index for index in raw_joined if index is not None]
    if len(joined) != len(raw_joined) or any(b != a + 1 for a, b in pairwise(joined)):
        return None
    return joined[0], joined[-1]


def _frame_speed_ratios(
    bus: Mapping[int, _BusIndex],
    active_windows: Sequence[tuple[float, float]],
) -> dict[str, dict[str, object]]:
    frame_speeds: dict[str, list[float]] = {"inside": [], "outside": []}
    for time, data in bus[0x280].frames:
        other = bus[0x284].before(time)
        if other is None:
            continue
        meter, ecu = decode_speed_word(data), decode_speed_word(other[1])
        if meter < 100:  # Moving samples, at least 10 km/h.
            continue
        key = "inside" if any(a <= time < b for a, b in active_windows) else "outside"
        frame_speeds[key].append(ecu / meter)
    return {
        key: {"samples": len(values), "min_median_max": _range(values)}
        for key, values in frame_speeds.items()
    }


def audit_bus(
    capture: Capture,
    runs: Sequence[HoldRun],
    *,
    reference: Capture | None = None,
) -> dict[str, Any]:
    """Join holds to raw CAN frames without calling an estimate shaft torque.

    0x180 contains the ECU torque estimate and 0x160 its parallel estimate.
    Neither includes the added spark veto. Equality, including equality
    inside a hold, cannot time restoration of physical torque. Report the
    first subsequent estimate frame and its cycle equivalent separately.
    0x174 words A/B are TCM requests, not actual-torque observations.
    """
    if capture.timing is None:
        raise ValueError("bus join requires a TRC")
    reference = capture if reference is None else reference
    indexes = _reference_ticks(capture, reference)
    bus = {can_id: _BusIndex(capture.timing.bus_frames.get(can_id, ())) for can_id in BUS_IDS}
    tcm = _tcm_groups(bus)
    gear_ratios = _gear_ratio_medians(tcm)
    buttons = capture.timing.button_frames
    button_releases, brake_releases = _release_times(buttons, bus)
    holds: list[dict[str, Any]] = []
    active_windows: list[tuple[float, float]] = []
    for number, run in enumerate(runs, 1):
        row: dict[str, Any] = {
            "hold": number,
            "start_tick": run.start_tick,
            "abort_reason": _reason_name(run.abort_reason),
            "covered": False,
        }
        holds.append(row)
        span = _joined_span(run, indexes)
        if span is None:
            continue
        start_index, end_index = span
        times = capture.timing.first_page_ms[start_index : end_index + 1]
        start, end = times[0], times[-1]
        active_windows.append((start, end))
        releases = (
            brake_releases if run.kind == rolling_launch.Branch.STATIONARY else button_releases
        )
        release = next((t for t in releases if start <= t <= end + 1000), None)
        row.update(covered=True, start_ms=start, end_ms=end, release_ms=release)
        frames = [f for f in tcm if start <= f.seconds * 1000 < end]
        ratios = [f.output_speed / f.turbine_speed for f in frames if f.turbine_speed]
        gears = sorted({f.current for f in frames})
        row["gears"] = gears
        row["ratio_min_median_max"] = _range(ratios)
        row["ratio_reference_median"] = gear_ratios.get(str(gears[0])) if len(gears) == 1 else None
        row["tcm_word_a_range"] = _range([f.word_a for f in frames])
        row["tcm_word_b_range"] = _range([f.word_b for f in frames])
        row["speed_sources"] = _speed_targets(
            capture.samples[start_index:end_index], times[:-1], bus, run.kind
        )
        row.update(_torque_comparison(bus, start, end))
        _attach_release_details(row, capture, run, span, bus)
    return {
        "trace": capture.path.name,
        "sha256": capture.sha256,
        "reference": reference.path.name,
        "frame_period_ms": {
            f"0x{can_id:03X}": statistics.median(b - a for a, b in pairwise(times))
            for can_id, times in (
                (0x239, [t for t, _ in buttons]),
                *((can_id, bus[can_id].times) for can_id in (0x180, 0x280, 0x284)),
            )
            if len(times) > 1
        },
        "gear_ratio_medians": gear_ratios,
        "speed_284_over_280": _frame_speed_ratios(bus, active_windows),
        "holds": holds,
    }
