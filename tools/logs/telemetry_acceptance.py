"""Report transport acceptance of a paired dashboard TRC and MLG recording (v3)."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import mlg_bindings, peak_trc, trc_to_mlg  # noqa: E402
from tools.logs.mlg_bindings import TelemetryStreamTracker  # noqa: E402
from tools.logs.telemetry_acceptance_checks import (  # noqa: E402
    COUNTERS,
    DIAGNOSTIC_CAN_ID_END,
    DIAGNOSTIC_CAN_ID_START,
    EXAMPLE_LIMIT,
    MapSelectionAudit,
    Pairing,
    TraceReplayStats,
    _cadence,
    _f32,
    _is_diagnostic_can_id,
    _same_value,
    _sha256,
    _stock_periods,
    _time_matches,
    replay_trace_frames,
)
from tools.protocols import can_telemetry, can_telemetry_schema  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

__all__ = [
    "COUNTERS",
    "DIAGNOSTIC_CAN_ID_END",
    "DIAGNOSTIC_CAN_ID_START",
    "EXAMPLE_LIMIT",
    "Pairing",
    "_cadence",
    "_capture_source",
    "_f32",
    "_is_diagnostic_can_id",
    "_same_value",
    "_sha256",
    "_stock_periods",
    "_time_matches",
    "audit_capture",
    "format_report",
    "main",
]

TRANSPORT_SECTIONS = (
    "identity",
    "groups",
    "health_counters",
    "dynamic_watch",
    "pairing",
    "can",
    "recording",
    "cadence",
)


def _capture_source(trace: peak_trc.Trace, declared: str) -> str:
    if declared not in ("auto", "pcan-view"):
        raise ValueError("TRC source must be auto or pcan-view")
    gen = "".join(c for c in (trace.generator or "").casefold() if c.isalnum())
    if declared == "pcan-view" or "pcanview" in gen:
        return "pcan-view"
    return "independent-or-unknown" if trace.unix_start_seconds is None else "unix-anchored"


def load_watch_session(
    mlg: Path, watch_manifest: Path | str | None
) -> can_telemetry.WatchSession | None:
    if watch_manifest is not None:
        return can_telemetry.WatchSession.from_dict(
            json.loads(Path(watch_manifest).read_text(encoding="utf-8"))
        )
    return mlg_bindings.load_watch_sidecar(mlg)


def _build_cadence_section(
    trace: peak_trc.Trace,
    trc: Path,
    baseline: Path | str | None,
    cadence_tolerance_ms: float | None,
    can_id: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    periods = _stock_periods(trace, can_id)
    base_trace: peak_trc.Trace | None = None
    if baseline is not None:
        base_path = Path(baseline)
        if base_path.resolve() == trc.resolve() or _sha256(base_path) == _sha256(trc):
            raise ValueError("baseline must be a distinct recording")
        base_trace = peak_trc.load_trace(base_path)
    cadence = _cadence(
        periods,
        None if base_trace is None else _stock_periods(base_trace, can_id),
        cadence_tolerance_ms,
    )
    if base_trace is not None and baseline is not None:
        warns = sum(r.kind == "Warng" for r in base_trace.status_records)
        errs = sum(r.kind == "Error" for r in base_trace.status_records)
        cadence["baseline"] = {
            "path": str(baseline),
            "sha256": _sha256(baseline),
            "warning_count": warns,
            "error_count": errs,
        }
        if base_trace.incomplete_tail is not None or warns or errs:
            cadence.update(
                status="INCOMPLETE",
                reason="baseline contains CAN notifications or an excluded cut tail",
            )
    return periods, cadence


def _build_pairing_section(pair: Pairing, trace: peak_trc.Trace, trc_source: str) -> dict[str, Any]:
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


def _collect_pauses_and_counters(
    stats: TraceReplayStats,
) -> tuple[list[dict[str, int | float]], list[dict[str, Any]]]:
    pauses = [
        {"run": run, "elapsed": times[idx], "seconds": dur}
        for run, (ticks, times) in stats.runs.items()
        for idx, dur in enumerate(
            can_telemetry.stream_pauses(ticks, times, can_telemetry.TICK_SECONDS)
        )
        if dur
    ]
    rows = [
        {
            "run": run,
            "name": name,
            "samples": len(vals),
            "first": vals[0],
            "last": vals[-1],
            "increments": sum((b - a) & 0xFF for a, b in pairwise(vals)),
        }
        for (run, name), vals in sorted(stats.health.items())
    ]
    return pauses, rows


def _validate_inputs(
    baseline: Path | str | None,
    cadence_tolerance_ms: float | None,
    can_capture_evidence: str | None,
) -> str | None:
    if cadence_tolerance_ms is not None and (
        not math.isfinite(cadence_tolerance_ms) or cadence_tolerance_ms < 0 or baseline is None
    ):
        raise ValueError("cadence tolerance requires a baseline and must be finite and nonnegative")
    if can_capture_evidence is not None:
        can_capture_evidence = can_capture_evidence.strip()
        if not can_capture_evidence:
            raise ValueError("CAN capture evidence must not be empty")
    return can_capture_evidence


def audit_capture(  # noqa: PLR0913
    trc: Path | str,
    mlg: Path | str,
    *,
    bitrate: int | None = None,
    baseline: Path | str | None = None,
    cadence_tolerance_ms: float | None = None,
    can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
    tick_divisor: int = 1,
    timezone: str = "Asia/Vladivostok",
    schema_path: Path | str = can_telemetry.DEFAULT_SCHEMA,
    watch_manifest: Path | str | None = None,
    can_capture_evidence: str | None = None,
    expected_maps: Iterable[int] = (),
    trc_source: str = "auto",
) -> dict[str, Any]:
    """Audit observed v3 Multi-ID transport, pairing, cadence, and map selection."""
    can_capture_evidence = _validate_inputs(baseline, cadence_tolerance_ms, can_capture_evidence)
    trc_path = Path(trc)
    mlg_path = Path(mlg)
    schema_file = Path(schema_path)
    watch_session = load_watch_session(mlg_path, watch_manifest)
    tracker = TelemetryStreamTracker(can_id, tick_divisor, schema_file, watch_session=watch_session)
    expected = tuple(tracker.decoder.expected_identity)
    core_frame_count = tracker.decoder.core_frame_count
    target_label = f"v{expected[0]}-0x{expected[1]:04X}"
    trace = peak_trc.load_trace(trc_path)
    bus = peak_trc.audit_trace(trace, candidate_id=can_id, bitrate=bitrate)
    start_epoch = (
        trc_to_mlg.trace_start_epoch(trace, timezone)
        if (trace.unix_start_seconds is not None or bool(trace.start_time))
        else None
    )
    pair = Pairing(mlg_path, start_epoch, schema_file, watch_session=watch_session)
    map_selection = MapSelectionAudit(expected, tracker.decoder.schema, tick_divisor)
    stats = replay_trace_frames(trace, tracker, pair, map_selection)
    decoder = tracker.decoder
    pauses, counter_rows = _collect_pauses_and_counters(stats)
    group_errors = {
        "incomplete_groups": decoder.incomplete_groups,
        "malformed_frames": decoder.malformed_frames,
        "schema_mismatches": decoder.schema_mismatches,
        "unknown_watch_frames": decoder.unknown_watch_frames,
        "producer_restarts": decoder.producer_restarts,
        "missed_snapshots": tracker.missed_snapshots,
        "unexpected_tick_steps": tracker.unexpected_tick_steps,
        "non_rx_telemetry": stats.non_rx,
    }
    periods, cadence = _build_cadence_section(
        trace, trc_path, baseline, cadence_tolerance_ms, can_id
    )
    pairing = _build_pairing_section(pair, trace, trc_source)
    can_failed = bus.warning_count or bus.error_count
    core_ids_seen = {idx for idx in stats.frames_seen if idx < core_frame_count}
    report: dict[str, Any] = {
        "scope": "telemetry_v3_transport_and_map_selection",
        "target": {
            "endpoint": target_label,
            "identity": list(expected),
            "core_frame_count": core_frame_count,
        },
        "inputs": {
            "trc": str(trc),
            "trc_sha256": _sha256(trc_path),
            "mlg": str(mlg),
            "mlg_sha256": pair.log.sha256,
        },
        "identity": {
            "status": (
                "FAIL"
                if any(identity != expected for identity in stats.identities)
                else ("PASS" if stats.identities else "INCOMPLETE")
            ),
            "observed": [
                {
                    "identity": list(identity) if identity is not None else None,
                    "health_groups": count,
                }
                for identity, count in sorted(
                    stats.identities.items(),
                    key=lambda item: (item[0] is None, item[0] or (0, 0)),
                )
            ],
        },
        "groups": {
            "status": (
                "FAIL"
                if any(group_errors.values()) or pauses
                else (
                    "PASS"
                    if decoder.completed_groups and core_ids_seen == set(range(core_frame_count))
                    else "INCOMPLETE"
                )
            ),
            "completed": decoder.completed_groups,
            "verified": stats.verified,
            "tick_divisor": tick_divisor,
            "frame_counts": dict(sorted(stats.frames_seen.items())),
            **group_errors,
            "pauses": pauses,
            "tick_step_examples": stats.tick_steps,
            "restart_examples": stats.restarts,
            "synchronization_prefix_frames": stats.prefix,
            "incomplete_tail_frames": decoder.pending_frame_count,
        },
        "health_counters": {
            "status": (
                "FAIL"
                if any(row["increments"] for row in counter_rows)
                else (
                    "PASS"
                    if counter_rows
                    and all(row["samples"] >= 2 and row["first"] == 0 for row in counter_rows)
                    else "INCOMPLETE"
                )
            ),
            "observations": counter_rows,
        },
        "dynamic_watch": {
            "status": "FAIL" if decoder.unknown_watch_frames else "PASS",
            "observed_states": [
                {"watch_state": state, "health_groups": count}
                for state, count in sorted(stats.watch_states.items())
            ],
            "watch_frames": stats.frames_seen.get(decoder.watch_offset, 0),
            "unknown_watch_frames": decoder.unknown_watch_frames,
        },
        "pairing": pairing,
        "can": {
            "status": (
                "FAIL"
                if can_failed
                else ("PASS" if can_capture_evidence is not None else "NOT_ASSESSED")
            ),
            "capture_evidence": can_capture_evidence,
            "warning_count": bus.warning_count,
            "error_count": bus.error_count,
            "notifications": [
                {
                    "record": row.number,
                    "elapsed": row.offset_ms / 1000.0,
                    "kind": row.kind,
                    "code": row.code,
                    "data": row.data.hex(),
                    "description": row.description,
                }
                for row in trace.status_records[:EXAMPLE_LIMIT]
            ],
            "load_status": "REPORTED" if bus.load is not None else "NOT_ASSESSED",
            "load": None if bus.load is None else asdict(bus.load),
        },
        "recording": {
            "status": "INCOMPLETE" if trace.incomplete_tail else "PASS",
            "excluded_trc_tail": None
            if trace.incomplete_tail is None
            else asdict(trace.incomplete_tail),
        },
        "stock_frames": periods,
        "cadence": cadence,
        "map_selection": map_selection.result(trace, expected_maps),
    }
    statuses = {report[name]["status"] for name in TRANSPORT_SECTIONS}
    report["transport_status"] = (
        "FAIL"
        if "FAIL" in statuses
        else ("PASS" if statuses == {"PASS"} and bitrate is not None else "INCOMPLETE")
    )
    overall = {report["transport_status"], report["map_selection"]["status"]}
    report["status"] = (
        "FAIL" if "FAIL" in overall else ("PASS" if overall == {"PASS"} else "INCOMPLETE")
    )
    return report


def format_report(report: Mapping[str, Any]) -> str:
    target = report["target"]["identity"]
    lines = [
        f"Transport acceptance: {report['status']}",
        f"Target: {report['target']['endpoint']} (v{target[0]}/0x{target[1]:04X})",
        f"Transport: {report['transport_status']}",
    ]
    lines.extend(
        f"{name}: {json.dumps(report[name], allow_nan=False, sort_keys=True)}"
        for name in TRANSPORT_SECTIONS
    )
    selection = report["map_selection"]
    lines.append(f"Map selection: {selection['status']}; covered maps {selection['covered_maps']}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trc", type=Path)
    parser.add_argument("mlg", type=Path)
    parser.add_argument("--bitrate", type=int)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--cadence-tolerance-ms", type=float)
    parser.add_argument(
        "--can-id", type=lambda value: int(value, 0), default=can_telemetry_schema.MAX_BASE_CAN_ID
    )
    parser.add_argument("--tick-divisor", type=int, default=1)
    parser.add_argument("--timezone", default="Asia/Vladivostok")
    parser.add_argument("--trc-source", choices=("auto", "pcan-view"), default="auto")
    parser.add_argument("--schema", type=Path, default=can_telemetry.DEFAULT_SCHEMA)
    parser.add_argument("--watch-manifest", type=Path, default=None)
    parser.add_argument("--can-capture-evidence")
    parser.add_argument("--expect-map", action="append", type=int, default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = audit_capture(
            args.trc,
            args.mlg,
            bitrate=args.bitrate,
            baseline=args.baseline,
            cadence_tolerance_ms=args.cadence_tolerance_ms,
            can_id=args.can_id,
            tick_divisor=args.tick_divisor,
            timezone=args.timezone,
            schema_path=args.schema,
            watch_manifest=args.watch_manifest,
            can_capture_evidence=args.can_capture_evidence,
            expected_maps=args.expect_map,
            trc_source=args.trc_source,
        )
    except (ValueError, OSError) as error:
        print(
            json.dumps({"status": "ERROR", "error": str(error)})
            if args.json
            else f"Transport acceptance: ERROR: {error}"
        )
        return 2
    print(
        json.dumps(report, allow_nan=False, sort_keys=True) if args.json else format_report(report)
    )
    return {"PASS": 0, "FAIL": 1, "INCOMPLETE": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
