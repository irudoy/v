"""Correlate completed selector requests, verified map indices and bus feedback."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass, replace
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from patches.map_switching.map_switching_layout import load_layout
from tools.logs.ignition_surface_audit import MapCommit, detect_map_commits
from tools.logs.selected_map import (
    DISPLAY_STATE_OFF,
    DISPLAY_STATE_ON,
    FEEDBACK_START_SECONDS,
    MAP_COUNT,
    MapTracker,
    SelectionObservation,
    display_state,
)
from tools.logs.telemetry_model import ASCD_BUTTON_ID, BASE_TICK_SECONDS, DASHBOARD_STATE_ID

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from typing import TypedDict

    from tools.logs import can_telemetry, peak_trc_audit

    class _GestureRow(TypedDict):
        released_elapsed: float
        requested_map: int
        status: str
        outcome: str
        feedback_channel: str
        tracked_request: bool
        before_index: int | None
        after_indices: list[int]
        index_samples: int
        index_window: list[float]
        feedback: dict[str, Any] | None
        feedback_samples: int
        maximum_0x551_gap_seconds: float
        foreign_display_states: list[int]


MIL_LAMP_MASK = 0x20


def _feedback_observed(event: SelectionObservation | None) -> bool:
    return event is not None and (
        event.pulses > 0 or event.status in ("confirmed", "mismatched", "uncountable")
    )


@dataclass(frozen=True)
class _RequestLookup:
    resolutions: dict[float, SelectionObservation]
    admitted: set[float]
    mil_resolutions: dict[float, SelectionObservation]
    mil_admitted: set[float]
    index_times: list[float]
    display_times: list[float]
    mil_display_times: list[float]
    last: float


@dataclass(frozen=True)
class _SelectedFeedback:
    event: SelectionObservation | None
    channel: str
    displays: list[tuple[float, int]]
    display_times: list[float]
    was_admitted: bool


@dataclass(frozen=True)
class _GestureContext:
    wanted: int
    event: SelectionObservation | None
    was_admitted: bool
    observed: list[int]
    feedback_covered: bool
    foreign: list[int]
    index_covered: bool


def _classify_gesture(context: _GestureContext) -> tuple[str, str]:
    result: tuple[str, str] = ("PASS", "CONFIRMED")
    event = context.event
    if any(not 0 <= index < MAP_COUNT for index in context.observed):
        result = ("FAIL", "INVALID_INDEX")
    elif event is None:
        result = ("INCOMPLETE", "INCOMPLETE_FEEDBACK" if context.was_admitted else "NOT_CORRELATED")
    elif event.status in ("interrupted", "uncountable"):
        result = ("INCOMPLETE", "INCOMPLETE_FEEDBACK")
    elif not context.feedback_covered or context.foreign or not context.index_covered:
        result = ("INCOMPLETE", "INSUFFICIENT_COVERAGE")
    elif event.status == "mismatched":
        result = ("FAIL", "FEEDBACK_MISMATCH")
    elif event.status == "not_observed":
        outcome = "FEEDBACK_MISSING" if context.observed == [context.wanted - 1] else "NOT_ACCEPTED"
        result = ("FAIL", outcome)
    elif context.observed != [context.wanted - 1]:
        result = ("FAIL", "INDEX_MISMATCH")
    return result


class MapSelectionAudit:
    def __init__(
        self,
        expected_identity: tuple[int, int],
        schema: Mapping[str, Any],
        tick_divisor: int,
    ) -> None:
        self.expected_identity = expected_identity
        self.events: list[SelectionObservation] = []
        self.tracker = MapTracker(on_selection=self.events.append)
        self.mil_events: list[SelectionObservation] = []
        self.mil_tracker = MapTracker(on_selection=self.mil_events.append)
        self.indices: list[tuple[float, int, int]] = []
        self.displays: list[tuple[float, int]] = []
        self.mil_displays: list[tuple[float, int]] = []
        map_field = next(
            (f for f in schema["fields"] if f["name"] == "active_map_index"),
            None,
        )
        rate_div = schema["frames"][map_field["frame"]]["rate_div"] if map_field is not None else 2
        self.refresh_seconds = rate_div * BASE_TICK_SECONDS * tick_divisor
        feedback = load_layout().feedback
        self.display_gap_limit = (
            min(feedback.default_on_frames, feedback.default_off_frames) * BASE_TICK_SECONDS
        )

    def frame(self, frame: peak_trc_audit.Frame) -> None:
        if frame.direction != "Rx" or frame.extended or frame.remote:
            return
        time = frame.offset_ms / 1000
        self.tracker.activity(time)
        self.mil_tracker.activity(time)
        if frame.can_id == ASCD_BUTTON_ID and len(frame.data) >= 4:
            self.tracker.button(time, frame.data[3])
            self.mil_tracker.button(time, frame.data[3])
        elif frame.can_id == DASHBOARD_STATE_ID:
            if len(frame.data) >= 6:
                self.tracker.dashboard(time, frame.data[5])
                self.displays.append((time, display_state(frame.data[5])))
            if len(frame.data) >= 4:
                mil_state = (
                    DISPLAY_STATE_ON if (frame.data[3] & MIL_LAMP_MASK) else DISPLAY_STATE_OFF
                )
                self.mil_tracker.dashboard(time, mil_state << 4)
                self.mil_displays.append((time, mil_state))

    def snapshot(
        self,
        snapshot: can_telemetry.Snapshot,
        identity: tuple[int, int] | None,
    ) -> None:
        timestamp = snapshot.timestamp
        if timestamp is None:
            return
        self.tracker.tick(timestamp, snapshot.seq8)
        self.mil_tracker.tick(timestamp, snapshot.seq8)
        if snapshot.schema_verified and identity == self.expected_identity:
            index = snapshot.fields.get("active_map_index")
            if index is not None:
                self.indices.append((timestamp, snapshot.run, index))

    def _select_feedback(self, release: float, lookup: _RequestLookup) -> _SelectedFeedback:
        ascd_event = lookup.resolutions.get(release)
        mil_event = lookup.mil_resolutions.get(release)
        if _feedback_observed(ascd_event):
            return _SelectedFeedback(
                ascd_event, "ascd", self.displays, lookup.display_times, release in lookup.admitted
            )
        if _feedback_observed(mil_event):
            return _SelectedFeedback(
                mil_event,
                "mil",
                self.mil_displays,
                lookup.mil_display_times,
                release in lookup.mil_admitted,
            )
        event = ascd_event if ascd_event is not None else mil_event
        was_admitted = (release in lookup.admitted) or (release in lookup.mil_admitted)
        return _SelectedFeedback(event, "none", self.displays, lookup.display_times, was_admitted)

    def _evaluate_request(
        self,
        request: MapCommit,
        next_release: float,
        lookup: _RequestLookup,
    ) -> _GestureRow:
        release, wanted = request.timestamp, request.map_number
        selected = self._select_feedback(release, lookup)
        event = selected.event
        feedback_end = event.observed_at if event is not None else lookup.last
        end = min(lookup.last, next_release, feedback_end + self.refresh_seconds)
        first_pulse = event.first_pulse if event is not None else None
        start = (
            first_pulse + self.refresh_seconds
            if first_pulse is not None
            else (release + FEEDBACK_START_SECONDS)
        )
        before_position = bisect_right(lookup.index_times, release) - 1
        before = self.indices[before_position] if before_position >= 0 else None
        if before is not None and release - before[0] > 2 * self.refresh_seconds:
            before = None
        after = self.indices[
            bisect_left(lookup.index_times, start) : bisect_right(lookup.index_times, end)
        ]
        observed = sorted({sample[2] for sample in after})
        display = selected.displays[
            bisect_left(selected.display_times, release) : bisect_right(
                selected.display_times, min(feedback_end, end)
            )
        ]
        times = [release, *(time for time, _state in display), min(feedback_end, end)]
        gap = max((b - a for a, b in pairwise(times)), default=0.0)
        foreign = sorted(
            {
                state
                for time, state in display
                if first_pulse is not None
                and time >= first_pulse
                and state not in (DISPLAY_STATE_ON, DISPLAY_STATE_OFF)
            }
        )
        index_covered = (
            bool(after)
            and end - after[-1][0] <= 2 * self.refresh_seconds
            and (before is None or all(sample[1] == before[1] for sample in after))
        )
        feedback_covered = bool(display) and gap <= self.display_gap_limit + 0.00002
        status, outcome = _classify_gesture(
            _GestureContext(
                wanted=wanted,
                event=event,
                was_admitted=selected.was_admitted,
                observed=observed,
                feedback_covered=feedback_covered,
                foreign=foreign,
                index_covered=index_covered,
            )
        )
        return {
            "released_elapsed": release,
            "requested_map": wanted,
            "status": status,
            "outcome": outcome,
            "feedback_channel": selected.channel,
            "tracked_request": selected.was_admitted,
            "before_index": None if before is None else before[2],
            "after_indices": observed,
            "index_samples": len(after),
            "index_window": [start, end],
            "feedback": None if event is None else asdict(event),
            "feedback_samples": len(display),
            "maximum_0x551_gap_seconds": gap,
            "foreign_display_states": foreign,
        }

    def _unmatched_index_changes(self, rows: Sequence[_GestureRow]) -> list[dict[str, float | int]]:
        changes: list[dict[str, float | int]] = []
        for before, after in pairwise(self.indices):
            if before[1] != after[1] or before[2] == after[2]:
                continue
            if not any(
                row["released_elapsed"] <= after[0] <= row["index_window"][1]
                and row["requested_map"] - 1 == after[2]
                for row in rows
            ):
                changes.append({"elapsed": after[0], "from_index": before[2], "to_index": after[2]})
        return changes

    def result(
        self,
        trace: peak_trc_audit.Trace,
        expected_maps: Iterable[int] = (),
    ) -> dict[str, Any]:
        expected = set(expected_maps)
        if any(type(number) is not int or not 1 <= number <= MAP_COUNT for number in expected):
            raise ValueError("expected maps must be one-based map slots")
        requests = detect_map_commits(
            replace(trace, frames=tuple(frame for frame in trace.frames if frame.direction == "Rx"))
        )
        last = trace.frames[-1].offset_ms / 1000
        lookup = _RequestLookup(
            resolutions={
                event.released: event for event in self.events if event.status != "requested"
            },
            admitted={event.released for event in self.events if event.status == "requested"},
            mil_resolutions={
                event.released: event for event in self.mil_events if event.status != "requested"
            },
            mil_admitted={
                event.released for event in self.mil_events if event.status == "requested"
            },
            index_times=[sample[0] for sample in self.indices],
            display_times=[sample[0] for sample in self.displays],
            mil_display_times=[sample[0] for sample in self.mil_displays],
            last=last,
        )
        rows = [
            self._evaluate_request(
                request,
                requests[position + 1].timestamp if position + 1 < len(requests) else last,
                lookup,
            )
            for position, request in enumerate(requests)
        ]
        changes = self._unmatched_index_changes(rows)
        covered = sorted({row["requested_map"] for row in rows if row["status"] == "PASS"})
        missing = sorted(expected - set(covered))
        statuses = {row["status"] for row in rows}
        status = (
            "FAIL"
            if "FAIL" in statuses
            else ("PASS" if statuses == {"PASS"} and not missing and not changes else "INCOMPLETE")
        )
        return {
            "status": status,
            "gestures": rows,
            "expected_maps": sorted(expected),
            "covered_maps": covered,
            "missing_expected_maps": missing,
            "unmatched_index_change_count": len(changes),
            "unmatched_index_changes": changes[:8],
            "fresh_index_samples": len(self.indices),
            "feedback_sampling_gap_limit_seconds": self.display_gap_limit,
            "boundary": (
                "Only fresh verified active_map_index fields establish the map; "
                "lamp behavior needs operator evidence."
            ),
        }
