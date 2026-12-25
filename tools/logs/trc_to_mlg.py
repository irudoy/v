"""Convert CAN Telemetry v3 PEAK PCAN-View TRC captures to MLVLG v2."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import can_telemetry, can_telemetry_schema, peak_trc_audit  # noqa: E402
from tools.logs.telemetry_model import DashboardModel, FrameRecord  # noqa: E402
from tools.logs.telemetry_recording import TelemetryMlgRecorder, load_watch_sidecar  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

OLE_AUTOMATION_EPOCH = datetime(1899, 12, 30, tzinfo=UTC)


class ConversionError(ValueError):
    """Raised when a TRC capture cannot be converted without ambiguity."""


class _TraceStartLike(Protocol):
    @property
    def start_time(self) -> str | None: ...


@dataclass(frozen=True)
class ConversionSummary:
    source: Path
    output: Path
    source_frames: int
    telemetry_frames: int
    complete_snapshots: int
    mlg_fields: int
    mlg_records: int
    bridge_records: int
    first_snapshot_offset_ms: float
    output_size: int


def _parse_ole_days(trace_path: object, start_time: str | None) -> float:
    if start_time is None:
        raise ConversionError(f"{trace_path}: TRC does not declare $STARTTIME")
    try:
        ole_days = float(start_time)
    except ValueError as error:
        raise ConversionError(f"{trace_path}: invalid $STARTTIME value {start_time!r}") from error
    if not math.isfinite(ole_days):
        raise ConversionError(f"{trace_path}: invalid $STARTTIME value {start_time!r}")
    return ole_days


def _resolve_local_timestamp(trace_path: object, ole_days: float, timezone_name: str) -> float:
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ConversionError(f"unknown timezone: {timezone_name}") from error
    try:
        local_start = (OLE_AUTOMATION_EPOCH + timedelta(days=ole_days)).replace(tzinfo=None)
        candidates: set[float] = set()
        for fold in (0, 1):
            aware = local_start.replace(tzinfo=zone, fold=fold)
            candidate = aware.timestamp()
            round_trip = datetime.fromtimestamp(candidate, zone).replace(tzinfo=None)
            if round_trip == local_start:
                candidates.add(candidate)
    except (OverflowError, OSError, ValueError) as error:
        raise ConversionError(f"{trace_path}: $STARTTIME is outside the supported range") from error
    if len(candidates) != 1:
        raise ConversionError(
            f"{trace_path}: $STARTTIME is ambiguous or nonexistent in timezone {timezone_name}"
        )
    timestamp = candidates.pop()
    if not math.isfinite(timestamp) or not 0 <= timestamp <= 0xFFFFFFFF:
        raise ConversionError(f"{trace_path}: $STARTTIME is outside the MLVLG timestamp range")
    return timestamp


def trace_start_epoch(trace: _TraceStartLike, timezone_name: str) -> float:
    """Prefer the dashboard's Unix anchor; interpret PCAN-View OLE in its zone."""
    trace_path = getattr(trace, "path", "<trace>")
    unix_start = getattr(trace, "unix_start_seconds", None)
    if unix_start is not None:
        if (
            not isinstance(unix_start, (int, float))
            or not math.isfinite(unix_start)
            or not 0 <= unix_start <= 0xFFFFFFFF
        ):
            raise ConversionError(f"{trace_path}: invalid Unix start seconds")
        return float(unix_start)
    ole_days = _parse_ole_days(trace_path, trace.start_time)
    return _resolve_local_timestamp(trace_path, ole_days, timezone_name)


def _same_file(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists() and left.samefile(right):
            return True
    except OSError:
        pass
    return left.resolve() == right.resolve()


def _resolve_watch_session(
    source: Path,
    watch_session: can_telemetry.WatchSession | None,
    watch_manifest: Path | None,
) -> can_telemetry.WatchSession | None:
    if watch_session is not None:
        return watch_session
    if watch_manifest is not None:
        raw_watch = json.loads(Path(watch_manifest).read_text(encoding="utf-8"))
        return can_telemetry.WatchSession.from_dict(raw_watch)
    return load_watch_sidecar(source)


@dataclass(frozen=True)
class _StreamOptions:
    start_epoch: float
    force: bool
    schema_path: Path
    watch_session: can_telemetry.WatchSession | None


def _stream_trace_records(
    source: Path,
    output: Path,
    model: DashboardModel,
    options: _StreamOptions,
) -> tuple[TelemetryMlgRecorder | None, float | None, int, int]:
    recorder: TelemetryMlgRecorder | None = None
    first_snapshot_seconds: float | None = None
    source_frames = 0
    telemetry_frames = 0
    try:
        for frame in peak_trc_audit.iter_records(source):
            if isinstance(frame, peak_trc_audit.StatusRecord):
                continue
            source_frames += 1
            timestamp = frame.offset_ms / 1000.0
            if not frame.extended and model.is_telemetry_id(frame.can_id):
                telemetry_frames += 1
            snapshot = model.process_frame(
                FrameRecord(
                    arbitration_id=frame.can_id,
                    data=frame.data,
                    timestamp=timestamp,
                    received_monotonic=timestamp,
                    is_extended_id=frame.extended,
                    is_remote_frame=frame.remote,
                ),
                now=timestamp,
            )
            if snapshot is None:
                continue
            if recorder is None or first_snapshot_seconds is None:
                first_snapshot_seconds = timestamp
                recorder = TelemetryMlgRecorder(
                    output,
                    options.start_epoch + first_snapshot_seconds,
                    force=options.force,
                    schema_path=options.schema_path,
                    watch_session=options.watch_session,
                )
            recorder.append(model, timestamp - first_snapshot_seconds)
    except peak_trc_audit.TraceError as error:
        if recorder is not None:
            recorder.abort()
        raise ConversionError(str(error)) from error
    except Exception:
        if recorder is not None:
            recorder.abort()
        raise
    return recorder, first_snapshot_seconds, source_frames, telemetry_frames


def convert_trace(  # noqa: PLR0913
    source: Path,
    output: Path,
    *,
    can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
    tick_divisor: int = 1,
    schema_path: Path = can_telemetry.DEFAULT_SCHEMA,
    watch_session: can_telemetry.WatchSession | None = None,
    watch_manifest: Path | None = None,
    timezone_name: str = "Asia/Vladivostok",
    force: bool = False,
) -> ConversionSummary:
    source = Path(source)
    output = Path(output)
    if _same_file(source, output):
        raise ConversionError(f"{output}: output would overwrite the source trace")
    if output.exists() and not force:
        raise ConversionError(f"{output}: output already exists; use --force to replace it")
    resolved_watch = _resolve_watch_session(source, watch_session, watch_manifest)
    try:
        header = peak_trc_audit.read_header(source)
    except peak_trc_audit.TraceError as error:
        raise ConversionError(str(error)) from error
    start_epoch = trace_start_epoch(header, timezone_name)
    model = DashboardModel(can_id, tick_divisor, schema_path, watch_session=resolved_watch)

    recorder, first_snapshot_seconds, source_frames, telemetry_frames = _stream_trace_records(
        source,
        output,
        model,
        _StreamOptions(
            start_epoch=start_epoch,
            force=force,
            schema_path=schema_path,
            watch_session=resolved_watch,
        ),
    )
    if recorder is None or first_snapshot_seconds is None:
        raise ConversionError(
            f"{source}: no complete telemetry snapshots for CAN ID "
            f"0x{can_id:03X}..0x{can_id + 9:03X}"
        )
    try:
        rec = recorder.close()
    except Exception:
        recorder.abort()
        raise

    return ConversionSummary(
        source=source,
        output=output,
        source_frames=source_frames,
        telemetry_frames=telemetry_frames,
        complete_snapshots=model.decoder.completed_groups,
        mlg_fields=rec.fields,
        mlg_records=rec.event_records,
        bridge_records=rec.bridge_records,
        first_snapshot_offset_ms=first_snapshot_seconds * 1000.0,
        output_size=rec.output_size,
    )


def _output_path(source: Path, output: Path | None) -> Path:
    return source.with_suffix(".mlg") if output is None else output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="input PEAK PCAN-View .trc")
    parser.add_argument("-o", "--output", type=Path, help="output .mlg file")
    parser.add_argument(
        "--can-id", type=lambda value: int(value, 0), default=can_telemetry_schema.MAX_BASE_CAN_ID
    )
    parser.add_argument("--tick-divisor", type=int, default=1)
    parser.add_argument("--schema", type=Path, default=can_telemetry.DEFAULT_SCHEMA)
    parser.add_argument("--watch-manifest", type=Path, default=None)
    parser.add_argument("--timezone", default="Asia/Vladivostok")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    output = _output_path(args.source, args.output)
    try:
        summary = convert_trace(
            args.source,
            output,
            can_id=args.can_id,
            tick_divisor=args.tick_divisor,
            schema_path=args.schema,
            watch_manifest=args.watch_manifest,
            timezone_name=args.timezone,
            force=args.force,
        )
    except (ConversionError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"converted {summary.source} -> {summary.output} "
        f"(snapshots={summary.complete_snapshots}, mlg_fields={summary.mlg_fields}, "
        f"records={summary.mlg_records}, bridges={summary.bridge_records}, "
        f"bytes={summary.output_size})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
