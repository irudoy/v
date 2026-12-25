"""Pairing, cadence, map-selection, and replay helpers for ``telemetry_acceptance``."""

from __future__ import annotations

import hashlib
import math
import struct
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field, replace
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.logs import mlg_bindings as bindings
from tools.logs import peak_trc
from tools.protocols import can_telemetry

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from tools.logs.mlg_bindings import TelemetryStreamTracker

EXAMPLE_LIMIT = 8
COUNTERS = ("snapshot_overrun_count", "tx_abort_count")
DIAGNOSTIC_CAN_ID_START, DIAGNOSTIC_CAN_ID_END = 0x700, 0x7FF
MAP_COUNT, ASCD_BUTTON_ID, DASHBOARD_STATE_ID = 5, 0x239, 0x551
BUTTON_RELEASED, BUTTON_SET, BUTTON_CANCEL = 0x20, 0x08, 0x02
DISPLAY_STATE_ON, DISPLAY_STATE_OFF, MIL_LAMP_MASK = 4, 0, 0x20
FEEDBACK_START_SECONDS, FEEDBACK_PHASE_MAX_SECONDS, FEEDBACK_END_SECONDS = 0.6, 0.45, 0.45
BUS_SILENCE_SECONDS = 1.0
DISPLAY_GAP_LIMIT_FRAMES = 20
DISPLAY_GAP_LIMIT_SECONDS = DISPLAY_GAP_LIMIT_FRAMES * can_telemetry.TICK_SECONDS


def _sha256(path: Path | str) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _f32(value: float) -> float:
    return float(struct.unpack(">f", struct.pack(">f", value))[0])


def _same_value(left: float, right: float | None) -> bool:
    right = math.nan if right is None else right
    return (math.isnan(left) and math.isnan(right)) or left == _f32(right)


def _time_matches(left: float, right: float) -> bool:
    return abs(left - right) <= max(0.00002, abs(right) * 2**-23)


def _display_state(code: int) -> int:
    return (code >> 4) & 0x07


@dataclass(frozen=True)
class _SelectionObservation:
    requested_map: int
    released: float
    observed_at: float
    status: str
    pulses: int
    first_pulse: float | None


class _MapTracker:
    """Protocol-only tracker for SET/CANCEL map requests and 0x551 pulses."""

    def __init__(self, events: list[_SelectionObservation]) -> None:
        self._events = events
        self._last_activity = 0.0
        self._awaiting_tick = False
        self._tick: int | None = None
        self._tick_time: float | None = None
        self._button: int | None = None
        self._gesture: int | None = None
        self._cancel_held = False
        self._commit: tuple[int, float] | None = None
        self._pulses = 0
        self._phase_on = False
        self._phase_since: float | None = None
        self._first_pulse: float | None = None

    def _report(self, status: str, time: float) -> None:
        if self._commit is not None:
            count, released = self._commit
            self._events.append(
                _SelectionObservation(
                    count, released, time, status, self._pulses, self._first_pulse
                )
            )

    def _clear(self) -> None:
        self._gesture, self._cancel_held, self._commit = None, False, None
        self._pulses, self._phase_on = 0, False
        self._phase_since = self._first_pulse = None

    def activity(self, time: float) -> None:
        if time - self._last_activity >= BUS_SILENCE_SECONDS:
            self._awaiting_tick = True
        self._last_activity = time

    def tick(self, time: float, seq8: int) -> None:
        prev, prev_time = self._tick, self._tick_time
        opening = self._awaiting_tick and seq8 <= can_telemetry.PRODUCER_RUN_TICK_MAX
        self._awaiting_tick = False
        step = (
            None
            if prev is None
            else can_telemetry.tick_step(prev, seq8, can_telemetry.receive_gap(prev_time, time))
        )
        if step is can_telemetry.TickStep.STALE and not opening:
            return
        self._tick, self._tick_time = seq8, time
        if opening or step is can_telemetry.TickStep.RESTART:
            self._report("interrupted", time)
            self._clear()

    def button(self, time: float, code: int) -> None:
        prev, self._button = self._button, code
        if prev is None or code == prev:
            return
        if self._commit is not None:
            self._gesture = None
            return
        if self._gesture is None:
            if prev == BUTTON_RELEASED and code == BUTTON_SET:
                self._gesture, self._cancel_held = 0, False
            return
        if self._cancel_held:
            self._gesture = (
                self._gesture + 1 if code == BUTTON_SET and self._gesture < MAP_COUNT else None
            )
            self._cancel_held = False
            return
        if code == BUTTON_CANCEL:
            self._cancel_held = True
            return
        if code == BUTTON_RELEASED and self._gesture >= 1:
            self._commit, self._pulses, self._phase_on = (self._gesture, time), 0, False
            self._phase_since = self._first_pulse = None
            self._report("requested", time)
        self._gesture = None

    def _on_phase_off(self, count: int, time: float, state: int) -> None:
        if state == DISPLAY_STATE_ON:
            self._pulses += 1
            if self._pulses > MAP_COUNT:
                self._report("uncountable", time)
                self._clear()
            else:
                self._phase_on, self._phase_since = True, time
        elif state != DISPLAY_STATE_OFF or (
            self._phase_since is not None and time - self._phase_since >= FEEDBACK_END_SECONDS
        ):
            self._report("confirmed" if self._pulses == count else "mismatched", time)
            self._clear()

    def dashboard(self, time: float, code: int) -> None:
        if self._commit is None:
            return
        count, released = self._commit
        state = _display_state(code)
        if self._pulses == 0:
            if state == DISPLAY_STATE_ON:
                self._pulses, self._phase_on = 1, True
                self._phase_since = self._first_pulse = time
            elif time - released > FEEDBACK_START_SECONDS:
                self._report("not_observed", time)
                self._clear()
        elif self._phase_on:
            if state == DISPLAY_STATE_ON:
                if (
                    self._phase_since is not None
                    and time - self._phase_since > FEEDBACK_PHASE_MAX_SECONDS
                ):
                    self._report("uncountable", time)
                    self._clear()
            elif state == DISPLAY_STATE_OFF:
                self._phase_on, self._phase_since = False, time
            else:
                self._report("uncountable", time)
                self._clear()
        else:
            self._on_phase_off(count, time, state)


def _step_selector(phase: str, count: int, prev: int, cur: int) -> tuple[str, int, int | None]:
    if phase == "idle":
        return (
            ("set", 0, None)
            if prev == BUTTON_RELEASED and cur == BUTTON_SET
            else ("idle", count, None)
        )
    if phase == "set":
        if cur == BUTTON_CANCEL:
            return "cancel", count, None
        if cur == BUTTON_RELEASED:
            return "idle", 0, (count if 1 <= count <= MAP_COUNT else None)
        return ("set", count, None) if cur == BUTTON_SET else ("idle", 0, None)
    if cur == BUTTON_SET:
        return "set", count + 1, None
    return (phase, count, None) if cur == BUTTON_CANCEL else ("idle", 0, None)


def _detect_map_commits(trace: peak_trc.Trace) -> tuple[tuple[float, int], ...]:
    prev: int | None = None
    phase, count = "idle", 0
    commits: list[tuple[float, int]] = []
    for f in trace.frames:
        if (
            f.direction != "Rx"
            or f.extended
            or f.remote
            or f.can_id != ASCD_BUTTON_ID
            or len(f.data) < 4
        ):
            continue
        cur = f.data[3]
        if cur == prev:
            continue
        if prev is not None:
            phase, count, slot = _step_selector(phase, count, prev, cur)
            if slot is not None:
                commits.append((f.offset_ms / 1000.0, slot))
        prev = cur
    return tuple(commits)


@dataclass(frozen=True)
class _GestureContext:
    wanted: int
    event: _SelectionObservation | None
    admitted: bool
    observed: list[int]
    feedback_covered: bool
    foreign: list[int]
    index_covered: bool


def _classify_gesture(ctx: _GestureContext) -> tuple[str, str]:
    ev = ctx.event
    if any(not 0 <= idx < MAP_COUNT for idx in ctx.observed):
        return ("FAIL", "INVALID_INDEX")
    if ev is None or ev.status in ("interrupted", "uncountable"):
        return (
            "INCOMPLETE",
            "INCOMPLETE_FEEDBACK" if (ev is not None or ctx.admitted) else "NOT_CORRELATED",
        )
    if not ctx.feedback_covered or ctx.foreign or not ctx.index_covered:
        return ("INCOMPLETE", "INSUFFICIENT_COVERAGE")
    if ev.status == "mismatched":
        return ("FAIL", "FEEDBACK_MISMATCH")
    if ev.status == "not_observed":
        return ("FAIL", "FEEDBACK_MISSING" if ctx.observed == [ctx.wanted - 1] else "NOT_ACCEPTED")
    return ("PASS", "CONFIRMED") if ctx.observed == [ctx.wanted - 1] else ("FAIL", "INDEX_MISMATCH")


class MapSelectionAudit:
    """Protocol-only map-selection observer backed by 0x239, 0x551, and active_map_index."""

    def __init__(
        self, expected_identity: tuple[int, int], schema: Mapping[str, Any], tick_divisor: int
    ) -> None:
        self.expected_identity = expected_identity
        self.events: list[_SelectionObservation] = []
        self.mil_events: list[_SelectionObservation] = []
        self.tracker = _MapTracker(self.events)
        self.mil_tracker = _MapTracker(self.mil_events)
        self.indices: list[tuple[float, int, int]] = []
        self.displays: list[tuple[float, int]] = []
        self.mil_displays: list[tuple[float, int]] = []
        map_field = next((f for f in schema["fields"] if f["name"] == "active_map_index"), None)
        rate_div = schema["frames"][map_field["frame"]]["rate_div"] if map_field is not None else 2
        self.refresh_seconds = rate_div * can_telemetry.TICK_SECONDS * tick_divisor
        self.display_gap_limit = DISPLAY_GAP_LIMIT_SECONDS

    def frame(self, frame: peak_trc.Frame) -> None:
        if frame.direction != "Rx" or frame.extended or frame.remote:
            return
        t = frame.offset_ms / 1000.0
        self.tracker.activity(t)
        self.mil_tracker.activity(t)
        if frame.can_id == ASCD_BUTTON_ID and len(frame.data) >= 4:
            self.tracker.button(t, frame.data[3])
            self.mil_tracker.button(t, frame.data[3])
        elif frame.can_id == DASHBOARD_STATE_ID:
            if len(frame.data) >= 6:
                self.tracker.dashboard(t, frame.data[5])
                self.displays.append((t, _display_state(frame.data[5])))
            if len(frame.data) >= 4:
                mil = DISPLAY_STATE_ON if (frame.data[3] & MIL_LAMP_MASK) else DISPLAY_STATE_OFF
                self.mil_tracker.dashboard(t, mil << 4)
                self.mil_displays.append((t, mil))

    def snapshot(self, snapshot: can_telemetry.Snapshot, identity: tuple[int, int] | None) -> None:
        if snapshot.timestamp is None:
            return
        self.tracker.tick(snapshot.timestamp, snapshot.seq8)
        self.mil_tracker.tick(snapshot.timestamp, snapshot.seq8)
        if (
            snapshot.schema_verified
            and identity == self.expected_identity
            and (index := snapshot.fields.get("active_map_index")) is not None
        ):
            self.indices.append((snapshot.timestamp, snapshot.run, index))

    @staticmethod
    def _feedback_seen(ev: _SelectionObservation | None) -> bool:
        return ev is not None and (
            ev.pulses > 0 or ev.status in ("confirmed", "mismatched", "uncountable")
        )

    def _select_channel(
        self,
        rel: float,
        lookups: tuple[
            Mapping[float, _SelectionObservation],
            set[float],
            Mapping[float, _SelectionObservation],
            set[float],
        ],
        times: tuple[list[float], list[float]],
    ) -> tuple[_SelectionObservation | None, str, list[tuple[float, int]], list[float], bool]:
        res, adm, mres, madm = lookups
        dsp_t, mdsp_t = times
        ae, me = res.get(rel), mres.get(rel)
        if self._feedback_seen(ae):
            return ae, "ascd", self.displays, dsp_t, rel in adm
        if self._feedback_seen(me):
            return me, "mil", self.mil_displays, mdsp_t, rel in madm
        return (
            (ae if ae is not None else me),
            "none",
            self.displays,
            dsp_t,
            (rel in adm or rel in madm),
        )

    def result(self, trace: peak_trc.Trace, expected_maps: Iterable[int] = ()) -> dict[str, Any]:
        expected = set(expected_maps)
        if any(type(n) is not int or not 1 <= n <= MAP_COUNT for n in expected):
            raise ValueError("expected maps must be one-based map slots")
        requests = _detect_map_commits(trace)
        last = trace.frames[-1].offset_ms / 1000.0
        lookups = (
            {e.released: e for e in self.events if e.status != "requested"},
            {e.released for e in self.events if e.status == "requested"},
            {e.released: e for e in self.mil_events if e.status != "requested"},
            {e.released for e in self.mil_events if e.status == "requested"},
        )
        idx_t = [s[0] for s in self.indices]
        times = ([s[0] for s in self.displays], [s[0] for s in self.mil_displays])
        rows: list[dict[str, Any]] = []
        for pos, (rel, wanted) in enumerate(requests):
            nxt = requests[pos + 1][0] if pos + 1 < len(requests) else last
            ev, ch, dsps, dt, admitted = self._select_channel(rel, lookups, times)
            fb_end = ev.observed_at if ev is not None else last
            end = min(last, nxt, fb_end + self.refresh_seconds)
            first = ev.first_pulse if ev is not None else None
            start = (
                first + self.refresh_seconds if first is not None else rel + FEEDBACK_START_SECONDS
            )
            bpos = bisect_right(idx_t, rel) - 1
            before = (
                self.indices[bpos]
                if bpos >= 0 and rel - self.indices[bpos][0] <= 2 * self.refresh_seconds
                else None
            )
            after = self.indices[bisect_left(idx_t, start) : bisect_right(idx_t, end)]
            observed = sorted({s[2] for s in after})
            dsp = dsps[bisect_left(dt, rel) : bisect_right(dt, min(fb_end, end))]
            gap = max(
                (b - a for a, b in pairwise([rel, *(t for t, _ in dsp), min(fb_end, end)])),
                default=0.0,
            )
            foreign = sorted(
                {
                    st
                    for t, st in dsp
                    if first is not None
                    and t >= first
                    and st not in (DISPLAY_STATE_ON, DISPLAY_STATE_OFF)
                }
            )
            idx_cov = (
                bool(after)
                and end - after[-1][0] <= 2 * self.refresh_seconds
                and (before is None or all(s[1] == before[1] for s in after))
            )
            status, outcome = _classify_gesture(
                _GestureContext(
                    wanted=wanted,
                    event=ev,
                    admitted=admitted,
                    observed=observed,
                    feedback_covered=bool(dsp) and gap <= self.display_gap_limit + 0.00002,
                    foreign=foreign,
                    index_covered=idx_cov,
                )
            )
            rows.append(
                {
                    "released_elapsed": rel,
                    "requested_map": wanted,
                    "status": status,
                    "outcome": outcome,
                    "feedback_channel": ch,
                    "tracked_request": admitted,
                    "before_index": None if before is None else before[2],
                    "after_indices": observed,
                    "index_samples": len(after),
                    "index_window": [start, end],
                    "feedback": None if ev is None else asdict(ev),
                    "feedback_samples": len(dsp),
                    "maximum_0x551_gap_seconds": gap,
                    "foreign_display_states": foreign,
                }
            )
        changes = [
            {"elapsed": a[0], "from_index": b[2], "to_index": a[2]}
            for b, a in pairwise(self.indices)
            if b[1] == a[1]
            and b[2] != a[2]
            and not any(
                r["released_elapsed"] <= a[0] <= r["index_window"][1]
                and r["requested_map"] - 1 == a[2]
                for r in rows
            )
        ]
        covered = sorted({r["requested_map"] for r in rows if r["status"] == "PASS"})
        missing, statuses = sorted(expected - set(covered)), {r["status"] for r in rows}
        overall = (
            "FAIL"
            if "FAIL" in statuses
            else ("PASS" if statuses == {"PASS"} and not missing and not changes else "INCOMPLETE")
        )
        return {
            "status": overall,
            "gestures": rows,
            "expected_maps": sorted(expected),
            "covered_maps": covered,
            "missing_expected_maps": missing,
            "unmatched_index_change_count": len(changes),
            "unmatched_index_changes": changes[:EXAMPLE_LIMIT],
            "fresh_index_samples": len(self.indices),
            "feedback_sampling_gap_limit_seconds": self.display_gap_limit,
            "boundary": (
                "Only fresh verified active_map_index fields establish the map; "
                "lamp behavior needs operator evidence."
            ),
        }


class Pairing:
    """Join MLG events to raw snapshots on the shared recording clock."""

    def __init__(
        self,
        path: Path | str,
        start_epoch: float | None,
        schema_path: Path | str,
        *,
        watch_session: can_telemetry.WatchSession | None = None,
    ) -> None:
        all_bindings = bindings.build_bindings(Path(schema_path), watch_session=watch_session)
        extra = {b.spec.name: b.source for b in all_bindings if b.source_kind == "watch"}
        self.log = bindings.read_mlg_recording(Path(path), extra_sources=extra)
        self.columns = self.log.columns
        missing = {
            "date",
            "elapsed",
            "seq8",
            "schema_verified",
            "protocol_version",
            "schema_crc16",
        } - self.columns.keys()
        if missing:
            raise ValueError(f"MLG lacks required channels: {', '.join(sorted(missing))}")
        self.times = self.columns["elapsed"]
        if any(not math.isfinite(t) or t < 0 for t in self.times) or any(
            b < a for a, b in pairwise(self.times)
        ):
            raise ValueError("MLG Elapsed must be finite, nonnegative and ordered")
        self.bindings = {
            b.source: b
            for b in all_bindings
            if b.source in self.columns and b.source_kind != "synthetic"
        }
        self.start_epoch, self.index, self.previous = start_epoch, 0, None
        self.matched = self.time_matches = self.bridges = self.missing_mlg = self.missing_trc = 0
        self.value_mismatches = self.date_mismatches = self.bootstrap_records = (
            self.prefix_records
        ) = 0
        self.examples: list[dict[str, str | float | None]] = []
        self.bootstrapping = True
        self.bootstrap_missing: set[str] = set()

    def _example(self, **example: str | float | None) -> None:
        if len(self.examples) < EXAMPLE_LIMIT:
            self.examples.append(example)

    def _date_valid(self, index: int, time: float) -> bool:
        if self.start_epoch is None:
            return True
        date, tol = self.columns["date"][index], max(0.00002, abs(time) * 2**-23)
        return math.isfinite(date) and math.floor(
            self.start_epoch + time - tol
        ) <= date <= math.floor(self.start_epoch + time + tol)

    def _bridge(self, index: int) -> bool:
        prev = self.previous
        return (
            prev is not None
            and _time_matches(self.times[index], self.times[prev] + bindings.MAX_GAP_SECONDS)
            and all(
                _same_value(self.columns[n][index], self.columns[n][prev]) for n in self.bindings
            )
            and self._date_valid(index, self.times[index])
        )

    def _advance_to_time(self, time: float, *, synchronization_prefix: bool) -> bool:
        while self.index < self.log.record_count and (
            self.times[self.index] < time and not _time_matches(self.times[self.index], time)
        ):
            if synchronization_prefix and self.time_matches == 0 and self.prefix_records == 0:
                self.prefix_records += 1
            elif self._bridge(self.index):
                self.bridges += 1
                self.previous = self.index
            else:
                self.missing_trc += 1
                self._example(kind="mlg_without_snapshot", elapsed=self.times[self.index])
            self.index += 1
        return self.index < self.log.record_count and _time_matches(self.times[self.index], time)

    @staticmethod
    def _expected_value(
        tracker: TelemetryStreamTracker, name: str, binding: bindings.FieldBinding
    ) -> float | None:
        if binding.source_kind == "attribute":
            value = tracker.attribute_value(name)
            return float(value) if isinstance(value, (int, float)) else None
        if binding.source_kind == "watch":
            return tracker.watch_raw.get(name.removeprefix("watch:"))
        return tracker.raw.get(name)

    def snapshot(
        self, tracker: TelemetryStreamTracker, time: float, *, synchronization_prefix: bool = False
    ) -> None:
        if not self._advance_to_time(time, synchronization_prefix=synchronization_prefix):
            self.missing_mlg += 1
            self._example(kind="snapshot_without_mlg", elapsed=time)
            return
        index = self.index
        self.time_matches += 1
        prev_errors = self.value_mismatches + self.date_mismatches
        missing: set[str] = set()
        for name, binding in self.bindings.items():
            expected, actual = (
                self._expected_value(tracker, name, binding),
                self.columns[name][index],
            )
            if self.bootstrapping and (
                (expected is None and math.isfinite(actual))
                or (name == "schema_verified" and not tracker.schema_verified and actual == 1)
            ):
                missing.add(name)
            elif not _same_value(actual, expected):
                self.value_mismatches += 1
                self._example(
                    kind="value_mismatch",
                    elapsed=time,
                    field=name,
                    actual=actual if math.isfinite(actual) else None,
                    expected=expected if expected is not None and math.isfinite(expected) else None,
                )
        if not self._date_valid(index, time):
            self.date_mismatches += 1
            self._example(kind="date_mismatch", elapsed=time)
        if missing:
            self.bootstrap_records += 1
        self.bootstrap_missing = missing
        if not missing and tracker.schema_verified:
            self.bootstrapping = False
        if not missing and prev_errors == self.value_mismatches + self.date_mismatches:
            self.matched += 1
        self.previous, self.index = index, index + 1

    def result(self) -> dict[str, Any]:
        self.missing_trc += self.log.record_count - self.index
        failed = any(
            (self.missing_mlg, self.missing_trc, self.value_mismatches, self.date_mismatches)
        )
        status = (
            "FAIL"
            if failed
            else (
                "PASS"
                if self.matched and self.start_epoch is not None and not self.bootstrap_missing
                else "INCOMPLETE"
            )
        )
        return {
            "status": status,
            "clock": "TRC offset / 1000 = MLG Elapsed; no fitted offset",
            "absolute_clock_available": self.start_epoch is not None,
            "records": self.log.record_count,
            "compared_channels": sorted(self.bindings),
            "matched_snapshots": self.matched,
            "time_matches": self.time_matches,
            "bridge_records": self.bridges,
            "synchronization_prefix_records": self.prefix_records,
            "bootstrap_records": self.bootstrap_records,
            "bootstrap_missing_channels": sorted(self.bootstrap_missing),
            "snapshots_without_mlg": self.missing_mlg,
            "mlg_without_snapshot": self.missing_trc,
            "value_mismatches": self.value_mismatches,
            "date_mismatches": self.date_mismatches,
            "examples": self.examples,
        }


def _stock_periods(trace: peak_trc.Trace, can_id: int) -> list[dict[str, Any]]:
    ids = set(range(can_id, can_id + 10)) | {can_id + 0x0F}
    frames = tuple(
        f
        for f in trace.frames
        if f.direction == "Rx" and not f.extended and not f.remote and f.can_id not in ids
    )
    if not frames:
        return []
    return [
        asdict(i)
        for i in peak_trc.audit_trace(
            replace(trace, frames=frames, status_records=()), candidate_id=can_id
        ).identifiers
    ]


def _is_diagnostic_can_id(can_id: int) -> bool:
    return DIAGNOSTIC_CAN_ID_START <= can_id <= DIAGNOSTIC_CAN_ID_END


def _cadence(
    periods: Sequence[Mapping[str, Any]],
    baseline: Sequence[Mapping[str, Any]] | None,
    tolerance: float | None,
) -> dict[str, Any]:
    if baseline is None:
        return {"status": "NOT_ASSESSED", "reason": "no baseline supplied"}
    ref, obs = {r["can_id"]: r for r in baseline}, {r["can_id"]: r for r in periods}
    all_ids = sorted(ref.keys() | obs.keys())
    excluded = [cid for cid in all_ids if _is_diagnostic_can_id(cid)]
    rows: list[dict[str, Any]] = []
    for cid in all_ids:
        if _is_diagnostic_can_id(cid):
            continue
        left, right = ref.get(cid), obs.get(cid)
        row: dict[str, Any] = {"can_id": cid}
        if left is None or left["median_period_ms"] is None:
            row["status"] = "NOT_ASSESSED"
        elif right is None:
            row.update(status="FAIL", reason="ID present in baseline is missing from the recording")
        elif right["median_period_ms"] is None:
            row.update(
                status="FAIL", reason="fewer than two frames of an ID with a baseline period"
            )
        else:
            deltas = {
                n: right[n] - left[n]
                for n in ("median_period_ms", "p99_period_ms", "maximum_period_ms")
            }
            row["delta_ms"] = deltas
            ok = (
                abs(deltas["median_period_ms"]) <= (tolerance or 0.0)
                and deltas["p99_period_ms"] <= (tolerance or 0.0)
                and deltas["maximum_period_ms"] <= (tolerance or 0.0)
            )
            row["status"] = "NOT_ASSESSED" if tolerance is None else ("PASS" if ok else "FAIL")
        rows.append(row)
    statuses = {r["status"] for r in rows}
    status = "FAIL" if "FAIL" in statuses else ("PASS" if statuses == {"PASS"} else "NOT_ASSESSED")
    out: dict[str, Any] = {"status": status, "tolerance_ms": tolerance, "identifiers": rows}
    if excluded:
        out["excluded_diagnostic_ids"] = excluded
    return out


@dataclass
class TraceReplayStats:
    frames_seen: Counter[int] = field(default_factory=Counter)
    identities: Counter[tuple[int, int] | None] = field(default_factory=Counter)
    watch_states: Counter[int] = field(default_factory=Counter)
    health: dict[tuple[int, str], list[int]] = field(default_factory=lambda: defaultdict(list))
    runs: dict[int, tuple[list[int], list[float]]] = field(
        default_factory=lambda: defaultdict(lambda: ([], []))
    )
    prefix: int = 0
    non_rx: int = 0
    verified: int = 0
    tick_steps: list[dict[str, int | float]] = field(default_factory=list)
    restarts: list[dict[str, int | float]] = field(default_factory=list)


def _record_snapshot_stats(
    stats: TraceReplayStats,
    snapshot: can_telemetry.Snapshot,
    previous_snapshot: can_telemetry.Snapshot | None,
    ts: float,
    tick_divisor: int,
) -> None:
    if "protocol_version" in snapshot.fields:
        stats.identities[
            (snapshot.fields["protocol_version"], snapshot.fields["schema_crc16"])
        ] += 1
        if "watch_state" in snapshot.fields:
            stats.watch_states[snapshot.fields["watch_state"]] += 1
        for name in COUNTERS:
            stats.health[(snapshot.run, name)].append(snapshot.fields[name])
    stats.verified += snapshot.schema_verified
    if (
        previous_snapshot is not None
        and previous_snapshot.run != snapshot.run
        and len(stats.restarts) < EXAMPLE_LIMIT
    ):
        stats.restarts.append(
            {
                "elapsed": ts,
                "last_seq8": previous_snapshot.seq8,
                "new_seq8": snapshot.seq8,
                "run": snapshot.run,
            }
        )
    ticks, times = stats.runs[snapshot.run]
    if (
        ticks
        and snapshot.unwrapped_tick - ticks[-1] != tick_divisor
        and len(stats.tick_steps) < EXAMPLE_LIMIT
    ):
        stats.tick_steps.append(
            {
                "run": snapshot.run,
                "from_tick": ticks[-1],
                "to_tick": snapshot.unwrapped_tick,
                "elapsed": ts,
            }
        )
    ticks.append(snapshot.unwrapped_tick)
    times.append(ts)


def replay_trace_frames(
    trace: peak_trc.Trace,
    tracker: TelemetryStreamTracker,
    pair: Pairing,
    map_selection: MapSelectionAudit,
) -> TraceReplayStats:
    stats = TraceReplayStats()
    prev_snap: can_telemetry.Snapshot | None = None
    seen_zero = False
    for frame in trace.frames:
        if frame.extended or frame.remote:
            continue
        if tracker.is_telemetry_id(frame.can_id):
            if frame.direction != "Rx":
                stats.non_rx += 1
                continue
            offset = frame.can_id - tracker.can_id
            stats.frames_seen[offset] += 1
            stats.prefix += int(not seen_zero and offset != 0)
            seen_zero |= offset == 0
        ts = frame.offset_ms / 1000.0
        mismatches = tracker.decoder.schema_mismatches
        snap = tracker.process_frame(frame.can_id, frame.data, ts)
        map_selection.frame(frame)
        if tracker.decoder.schema_mismatches > mismatches:
            stats.identities[tracker.decoder.reported_identity] += 1
        if snap is not None:
            map_selection.snapshot(snap, tracker.decoder.reported_identity)
            _record_snapshot_stats(stats, snap, prev_snap, ts, tracker.tick_divisor)
            prev_snap = snap
            pair.snapshot(tracker, ts, synchronization_prefix=stats.prefix > 0)
    return stats
