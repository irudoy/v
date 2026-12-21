"""Pairing, cadence, and frame-replay helpers for ``telemetry_acceptance``."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.logs import can_telemetry, mlg_relation_audit, peak_trc_audit
from tools.logs import telemetry_recording as recording
from tools.logs.telemetry_model import BASE_TICK_SECONDS, DashboardModel, FrameRecord

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from tools.logs.map_selection_audit import MapSelectionAudit

EXAMPLE_LIMIT = 8
COUNTERS = ("snapshot_overrun_count", "tx_abort_count")
DIAGNOSTIC_CAN_ID_START = 0x700
DIAGNOSTIC_CAN_ID_END = 0x7FF


def _sha256(path: Path | str) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _f32(value: float) -> float:
    return float(struct.unpack(">f", struct.pack(">f", value))[0])


def _same_value(left: float, right: float | None) -> bool:
    if right is None:
        right = math.nan
    return (math.isnan(left) and math.isnan(right)) or left == _f32(right)


def _time_matches(left: float, right: float) -> bool:
    return abs(left - right) <= max(0.00002, abs(right) * 2**-23)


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
        all_bindings = recording.build_bindings(Path(schema_path), watch_session=watch_session)
        extra = {b.spec.name: b.source for b in all_bindings if b.source_kind == "watch"}
        self.log = mlg_relation_audit.read_recording(Path(path), extra_sources=extra)
        self.columns = self.log.columns
        required = {
            "date",
            "elapsed",
            "seq8",
            "schema_verified",
            "protocol_version",
            "schema_crc16",
        }
        missing = required - self.columns.keys()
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
        self.start_epoch = start_epoch
        self.index = 0
        self.previous: int | None = None
        self.matched = self.time_matches = self.bridges = self.missing_mlg = self.missing_trc = 0
        self.value_mismatches = self.date_mismatches = 0
        self.examples: list[dict[str, str | float | None]] = []
        self.bootstrapping = True
        self.bootstrap_records = self.prefix_records = 0
        self.bootstrap_missing: set[str] = set()

    def _example(self, **example: str | float | None) -> None:
        if len(self.examples) < EXAMPLE_LIMIT:
            self.examples.append(example)

    def _bridge(self, index: int) -> bool:
        previous = self.previous
        return (
            previous is not None
            and _time_matches(self.times[index], self.times[previous] + recording.MAX_GAP_SECONDS)
            and all(
                _same_value(self.columns[name][index], self.columns[name][previous])
                for name in self.bindings
            )
            and self._date_valid(index, self.times[index])
        )

    def _date_valid(self, index: int, time: float) -> bool:
        if self.start_epoch is None:
            return True
        date = self.columns["date"][index]
        tolerance = max(0.00002, abs(time) * 2**-23)
        return math.isfinite(date) and (
            math.floor(self.start_epoch + time - tolerance)
            <= date
            <= math.floor(self.start_epoch + time + tolerance)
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
        model: DashboardModel,
        name: str,
        binding: recording.FieldBinding,
    ) -> float | None:
        if binding.source_kind == "attribute":
            value = getattr(model, name, None)
            return float(value) if value is not None else None
        if binding.source_kind == "watch":
            return model.watch_raw.get(name.removeprefix("watch:"))
        return model.raw.get(name)

    def _compare_channels(self, model: DashboardModel, index: int, time: float) -> set[str]:
        missing: set[str] = set()
        for name, binding in self.bindings.items():
            expected = self._expected_value(model, name, binding)
            actual = self.columns[name][index]
            if self.bootstrapping and (
                (expected is None and math.isfinite(actual))
                or (name == "schema_verified" and not model.schema_verified and actual == 1)
            ):
                missing.add(name)
                continue
            if not _same_value(actual, expected):
                self.value_mismatches += 1
                self._example(
                    kind="value_mismatch",
                    elapsed=time,
                    field=name,
                    actual=actual if math.isfinite(actual) else None,
                    expected=expected if expected is not None and math.isfinite(expected) else None,
                )
        return missing

    def snapshot(
        self,
        model: DashboardModel,
        time: float,
        *,
        synchronization_prefix: bool = False,
    ) -> None:
        if not self._advance_to_time(time, synchronization_prefix=synchronization_prefix):
            self.missing_mlg += 1
            self._example(kind="snapshot_without_mlg", elapsed=time)
            return
        index = self.index
        self.time_matches += 1
        previous_errors = self.value_mismatches + self.date_mismatches
        missing = self._compare_channels(model, index, time)
        if not self._date_valid(index, time):
            self.date_mismatches += 1
            self._example(kind="date_mismatch", elapsed=time)
        if missing:
            self.bootstrap_records += 1
        self.bootstrap_missing = missing
        if not missing and model.schema_verified:
            self.bootstrapping = False
        if not missing and previous_errors == self.value_mismatches + self.date_mismatches:
            self.matched += 1
        self.previous = index
        self.index += 1

    def result(self) -> dict[str, Any]:
        self.missing_trc += self.log.record_count - self.index
        failed = any(
            (
                self.missing_mlg,
                self.missing_trc,
                self.value_mismatches,
                self.date_mismatches,
            )
        )
        return {
            "status": "FAIL"
            if failed
            else (
                "PASS"
                if self.matched and self.start_epoch is not None and not self.bootstrap_missing
                else "INCOMPLETE"
            ),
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


def _stock_periods(trace: peak_trc_audit.Trace, can_id: int) -> list[dict[str, Any]]:
    telemetry_ids = set(range(can_id, can_id + 10)) | {can_id + 0x0F}
    frames = tuple(
        frame
        for frame in trace.frames
        if frame.direction == "Rx"
        and not frame.extended
        and not frame.remote
        and frame.can_id not in telemetry_ids
    )
    if not frames:
        return []
    return [
        asdict(item)
        for item in peak_trc_audit.audit_trace(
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
    reference = {row["can_id"]: row for row in baseline}
    observed = {row["can_id"]: row for row in periods}
    all_ids = sorted(reference.keys() | observed.keys())
    excluded_diagnostic_ids = [cid for cid in all_ids if _is_diagnostic_can_id(cid)]
    rows: list[dict[str, Any]] = []
    for cid in all_ids:
        if _is_diagnostic_can_id(cid):
            continue
        left, right = reference.get(cid), observed.get(cid)
        row: dict[str, Any] = {"can_id": cid}
        if left is None or left["median_period_ms"] is None:
            row["status"] = "NOT_ASSESSED"
        elif right is None:
            row["status"] = "FAIL"
            row["reason"] = "ID present in baseline is missing from the recording"
        elif right["median_period_ms"] is None:
            row["status"] = "FAIL"
            row["reason"] = "fewer than two frames of an ID with a baseline period"
        else:
            deltas = {
                name: right[name] - left[name]
                for name in ("median_period_ms", "p99_period_ms", "maximum_period_ms")
            }
            row["delta_ms"] = deltas
            row["status"] = (
                "NOT_ASSESSED"
                if tolerance is None
                else (
                    "PASS"
                    if abs(deltas["median_period_ms"]) <= tolerance
                    and deltas["p99_period_ms"] <= tolerance
                    and deltas["maximum_period_ms"] <= tolerance
                    else "FAIL"
                )
            )
        rows.append(row)
    statuses = {row["status"] for row in rows}
    status = "FAIL" if "FAIL" in statuses else ("PASS" if statuses == {"PASS"} else "NOT_ASSESSED")
    result: dict[str, Any] = {"status": status, "tolerance_ms": tolerance, "identifiers": rows}
    if excluded_diagnostic_ids:
        result["excluded_diagnostic_ids"] = excluded_diagnostic_ids
    return result


def _capture_source(trace: peak_trc_audit.Trace, declared: str) -> str:
    if declared not in ("auto", "pcan-view"):
        raise ValueError("TRC source must be auto or pcan-view")
    generator = "".join(c for c in (trace.generator or "").casefold() if c.isalnum())
    if declared == "pcan-view" or "pcanview" in generator:
        return "pcan-view"
    if trace.unix_start_seconds is None:
        return "independent-or-unknown"
    return "unix-anchored"


def load_watch_session(
    mlg: Path,
    watch_manifest: Path | str | None,
) -> can_telemetry.WatchSession | None:
    if watch_manifest is not None:
        return can_telemetry.WatchSession.from_dict(
            json.loads(Path(watch_manifest).read_text(encoding="utf-8"))
        )
    return recording.load_watch_sidecar(mlg)


@dataclass
class TraceReplayStats:
    frames_seen: Counter[int]
    identities: Counter[tuple[int, int] | None]
    watch_states: Counter[int]
    health: dict[tuple[int, str], list[int]]
    runs: dict[int, tuple[list[int], list[float]]]
    prefix: int
    non_rx: int
    verified: int
    tick_steps: list[dict[str, int | float]]
    restarts: list[dict[str, int | float]]


def _record_snapshot_stats(
    stats: TraceReplayStats,
    snapshot: can_telemetry.Snapshot,
    previous_snapshot: can_telemetry.Snapshot | None,
    ts: float,
    tick_divisor: int,
) -> None:
    if "protocol_version" in snapshot.fields:
        identity = (
            snapshot.fields["protocol_version"],
            snapshot.fields["schema_crc16"],
        )
        stats.identities[identity] += 1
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
    trace: peak_trc_audit.Trace,
    model: DashboardModel,
    pair: Pairing,
    map_selection: MapSelectionAudit,
) -> TraceReplayStats:
    stats = TraceReplayStats(
        frames_seen=Counter(),
        identities=Counter(),
        watch_states=Counter(),
        health=defaultdict(list),
        runs=defaultdict(lambda: ([], [])),
        prefix=0,
        non_rx=0,
        verified=0,
        tick_steps=[],
        restarts=[],
    )
    previous_snapshot: can_telemetry.Snapshot | None = None
    seen_zero = False
    for frame in trace.frames:
        if frame.extended or frame.remote:
            continue
        if model.is_telemetry_id(frame.can_id):
            if frame.direction != "Rx":
                stats.non_rx += 1
                continue
            offset = frame.can_id - model.can_id
            stats.frames_seen[offset] += 1
            if not seen_zero and offset != 0:
                stats.prefix += 1
            seen_zero |= offset == 0
        ts = frame.offset_ms / 1000.0
        mismatches = model.decoder.schema_mismatches
        snapshot = model.process_frame(
            FrameRecord(
                arbitration_id=frame.can_id,
                data=frame.data,
                timestamp=ts,
                received_monotonic=ts,
            ),
            now=ts,
        )
        map_selection.frame(frame)
        if model.decoder.schema_mismatches > mismatches:
            stats.identities[model.decoder.reported_identity] += 1
        if snapshot is None:
            continue
        map_selection.snapshot(snapshot, model.decoder.reported_identity)
        _record_snapshot_stats(stats, snapshot, previous_snapshot, ts, model.tick_divisor)
        previous_snapshot = snapshot
        pair.snapshot(model, ts, synchronization_prefix=stats.prefix > 0)
    return stats


def build_cadence_section(
    trace: peak_trc_audit.Trace,
    trc: Path,
    baseline: Path | str | None,
    cadence_tolerance_ms: float | None,
    can_id: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    periods = _stock_periods(trace, can_id)
    baseline_trace: peak_trc_audit.Trace | None = None
    if baseline is not None:
        baseline_path = Path(baseline)
        if baseline_path.resolve() == trc.resolve() or _sha256(baseline_path) == _sha256(trc):
            raise ValueError("baseline must be a distinct recording")
        baseline_trace = peak_trc_audit.load_trace(baseline_path)
    cadence = _cadence(
        periods,
        None if baseline_trace is None else _stock_periods(baseline_trace, can_id),
        cadence_tolerance_ms,
    )
    if baseline_trace is not None and baseline is not None:
        baseline_warnings = sum(row.kind == "Warng" for row in baseline_trace.status_records)
        baseline_errors = sum(row.kind == "Error" for row in baseline_trace.status_records)
        cadence["baseline"] = {
            "path": str(baseline),
            "sha256": _sha256(baseline),
            "warning_count": baseline_warnings,
            "error_count": baseline_errors,
        }
        if baseline_trace.incomplete_tail is not None or baseline_warnings or baseline_errors:
            cadence["status"] = "INCOMPLETE"
            cadence["reason"] = "baseline contains CAN notifications or an excluded cut tail"
    return periods, cadence


def build_pairing_section(
    pair: Pairing,
    trace: peak_trc_audit.Trace,
    trc_source: str,
) -> dict[str, Any]:
    pairing = pair.result()
    pairing["absolute_clock_source"] = (
        "Unix start seconds"
        if trace.unix_start_seconds is not None
        else "$STARTTIME and timezone"
        if bool(trace.start_time)
        else "missing"
    )
    pairing["trc_generator"] = trace.generator
    pairing["trc_source_declaration"] = trc_source
    pairing["trc_source"] = _capture_source(trace, trc_source)
    if pairing["trc_source"] != "unix-anchored":
        pairing["unshifted_comparison_status"] = pairing["status"]
        pairing["status"] = "NOT_ASSESSED"
        pairing["clock_limitation"] = (
            "A shared recording clock has not been established for these inputs."
        )
    return pairing


def collect_pauses_and_counters(
    stats: TraceReplayStats,
) -> tuple[list[dict[str, int | float]], list[dict[str, Any]]]:
    pauses: list[dict[str, int | float]] = []
    for run, (ticks, times) in stats.runs.items():
        pauses.extend(
            {"run": run, "elapsed": times[idx], "seconds": duration}
            for idx, duration in enumerate(
                can_telemetry.stream_pauses(ticks, times, BASE_TICK_SECONDS)
            )
            if duration
        )
    counter_rows = [
        {
            "run": run,
            "name": name,
            "samples": len(values),
            "first": values[0],
            "last": values[-1],
            "increments": sum((b - a) & 0xFF for a, b in pairwise(values)),
        }
        for (run, name), values in sorted(stats.health.items())
    ]
    return pauses, counter_rows
