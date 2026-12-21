#!/usr/bin/env python3
"""Rebuild MLVLG record times from the telemetry tick channel.

The producer emits one telemetry group per tick at a fixed period, so the tick
channel is the sample index of a running stream. A host clock that timestamps
a frame when the application dequeues it collapses a drained burst onto a
single 10 us block timestamp; the tick index restores the true spacing. STOP
holds the tick, so a stream pause keeps its recorded duration. The result is
written to a new file: block timestamps and the `Date` and `Elapsed` channels
follow the tick index and the pauses, and every other recorded value is copied
unchanged.
"""

from __future__ import annotations

import argparse
import itertools
import math
import os
import struct
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import can_telemetry, mlvlg  # noqa: E402
from tools.logs.telemetry_model import BASE_TICK_SECONDS  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

SEQ_CHANNEL = "Sequence tick"
SEQ_MODULUS = 0x100
TICK_CHANNEL = "Telemetry tick"
ELAPSED_CHANNEL = "Elapsed"
DATE_CHANNEL = "Date"
TICK_MODULUS = 0x10000
OUTPUT_SUFFIX = "-retimed"
PERIOD_ITERATIONS = 8


@dataclass(frozen=True)
class RetimeSummary:
    source: Path
    output: Path
    records: int
    period_seconds: float
    span_seconds: float
    pauses: int
    pause_seconds: float
    collapsed_before: int
    collapsed_after: int
    written: bool


@dataclass(frozen=True)
class _Channel:
    format: str
    offset: int
    size: int


def _channels(specs: Iterable[mlvlg.FieldSpec]) -> dict[str, _Channel]:
    channels: dict[str, _Channel] = {}
    offset = 0
    for spec in specs:
        fmt = mlvlg.FIELD_STRUCTS[spec.field_type]
        size = struct.calcsize(fmt)
        channels[spec.name.strip()] = _Channel(fmt, offset, size)
        offset += size
    return channels


def _read(data: bytes | bytearray, base: int, channel: _Channel) -> float:
    start = base + channel.offset
    return float(struct.unpack(channel.format, data[start : start + channel.size])[0])


def unwrap_ticks(
    values: Iterable[float],
    times: Iterable[float] | None = None,
    *,
    modulus: int = TICK_MODULUS,
) -> list[int]:
    """Return the tick sequence unwrapped over its wire modulus.

    ``times`` holds the recorded seconds of the values. With them a tick
    step that the recorded time cannot explain marks a producer restart as
    well as a step back into the opening window (can_telemetry.tick_step).
    """

    unwrapped: list[int] = []
    offset = 0
    previous: int | None = None
    previous_time: float | None = None
    time_iter = None if times is None else iter(times)
    for value in values:
        time_value = None if time_iter is None else next(time_iter)
        tick = int(value)
        if not 0 <= tick < modulus:
            raise mlvlg.MlvlgError(f"telemetry tick is out of range: {value!r}")
        if previous is not None and tick != previous:
            step = can_telemetry.tick_step(
                previous,
                tick,
                can_telemetry.receive_gap(previous_time, time_value),
                modulus=modulus,
            )
            if step is can_telemetry.TickStep.RESTART:
                raise mlvlg.MlvlgError(
                    "the telemetry tick restarts at "
                    f"{tick} after {previous}, so the recording spans more "
                    "than one producer run and the tick cannot order it"
                )
            if tick < previous:
                offset += modulus
        unwrapped.append(offset + tick)
        if tick != previous:
            # A bridge record repeats the tick; the step of the next tick
            # counts from the record that carried it first.
            previous, previous_time = tick, time_value
    return unwrapped


def measure_period(ticks: Sequence[int], recorded: Sequence[float]) -> float:
    """Return the tick period over the running snapshots of a recording.

    The pause floors depend on the period, so the measurement starts from the
    nominal tick and repeats with the measured period until it settles.
    """

    period = float(BASE_TICK_SECONDS)
    for _ in range(PERIOD_ITERATIONS):
        pauses = can_telemetry.stream_pauses(ticks, recorded, period)
        measured = float((recorded[-1] - recorded[0] - sum(pauses)) / (ticks[-1] - ticks[0]))
        settled = measured == period
        period = measured
        if settled:
            break
    return period


def _resolve_retime_channels(
    channels: Mapping[str, _Channel],
    path: Path,
) -> tuple[_Channel, int, _Channel, _Channel]:
    if TICK_CHANNEL in channels:
        tick_name, tick_modulus = TICK_CHANNEL, TICK_MODULUS
    elif SEQ_CHANNEL in channels:
        tick_name, tick_modulus = SEQ_CHANNEL, SEQ_MODULUS
    else:
        raise mlvlg.MlvlgError(
            f"{path}: no {SEQ_CHANNEL!r} or {TICK_CHANNEL!r} channel to retime from"
        )
    for name in (ELAPSED_CHANNEL, DATE_CHANNEL):
        if name not in channels:
            raise mlvlg.MlvlgError(f"{path}: no {name!r} channel to retime from")
    return channels[tick_name], tick_modulus, channels[ELAPSED_CHANNEL], channels[DATE_CHANNEL]


def _collect_record_starts(
    data: bytearray,
    path: Path,
    data_begin: int,
    record_length: int,
) -> list[int]:
    block = record_length + 5
    starts: list[int] = []
    offset = data_begin
    while offset + block <= len(data):
        if data[offset] != 0x00:
            raise mlvlg.MlvlgError(f"{path}: only field-data blocks can be retimed")
        starts.append(offset + 4)
        offset += block
    if len(starts) < 2:
        raise mlvlg.MlvlgError(f"{path}: too few records to retime")
    return starts


@dataclass(frozen=True)
class _PatchSpec:
    elapsed: _Channel
    date: _Channel
    start_epoch: int
    record_length: int


def _patch_retimed_records(
    data: bytearray,
    starts: Sequence[int],
    times: Sequence[float],
    spec: _PatchSpec,
) -> None:
    for base, value in zip(starts, times, strict=True):
        struct.pack_into(spec.elapsed.format, data, base + spec.elapsed.offset, value)
        struct.pack_into(
            spec.date.format,
            data,
            base + spec.date.offset,
            math.floor(spec.start_epoch + value + 1e-9),
        )
        payload = bytes(data[base : base + spec.record_length])
        struct.pack_into(
            ">H",
            data,
            base - 2,
            round(value * mlvlg.TIMESTAMP_TICKS_PER_SECOND) & 0xFFFF,
        )
        data[base + spec.record_length] = sum(payload) & 0xFF


def retime(
    path: Path,
    output: Path,
    *,
    period_seconds: float | None = None,
    dry_run: bool = False,
) -> RetimeSummary:
    path = Path(path)
    output = Path(output)
    if output == path:
        raise ValueError("retimed output must be a new file")
    mlvlg.validate_mlg(path)

    data = bytearray(path.read_bytes())
    (
        _format,
        _version,
        start_epoch,
        _info_start,
        data_begin,
        record_length,
        field_count,
    ) = struct.unpack(">6sHIIIHH", bytes(data[: mlvlg.MLG_HEADER_SIZE]))
    specs = mlvlg.read_fields(path)
    if len(specs) != field_count:
        raise mlvlg.MlvlgError(f"{path}: field count does not match the header")
    tick, tick_modulus, elapsed, date = _resolve_retime_channels(_channels(specs), path)
    starts = _collect_record_starts(data, path, data_begin, record_length)

    recorded = [_read(data, base, elapsed) for base in starts]
    ticks = unwrap_ticks(
        (_read(data, base, tick) for base in starts),
        recorded,
        modulus=tick_modulus,
    )
    repeats = sum(1 for before, after in itertools.pairwise(ticks) if after <= before)
    if repeats:
        raise mlvlg.MlvlgError(
            f"{path}: {repeats} records repeat a telemetry tick, so the tick "
            "index cannot order them"
        )
    collapsed_before = sum(1 for before, after in itertools.pairwise(recorded) if after == before)

    if period_seconds is None:
        period_seconds = measure_period(ticks, recorded)
    if not math.isfinite(period_seconds) or period_seconds <= 0:
        raise mlvlg.MlvlgError(f"tick period must be positive: {period_seconds!r}")
    pauses = can_telemetry.stream_pauses(ticks, recorded, period_seconds)

    times = [
        recorded[0] + (value - ticks[0]) * period_seconds + offset
        for value, offset in zip(ticks, itertools.accumulate(pauses), strict=True)
    ]
    collapsed_after = sum(
        1
        for before, after in itertools.pairwise(times)
        if round(after * mlvlg.TIMESTAMP_TICKS_PER_SECOND)
        == round(before * mlvlg.TIMESTAMP_TICKS_PER_SECOND)
    )

    if not dry_run:
        _patch_retimed_records(
            data,
            starts,
            times,
            _PatchSpec(
                elapsed=elapsed,
                date=date,
                start_epoch=start_epoch,
                record_length=record_length,
            ),
        )
        _write(output, bytes(data))

    return RetimeSummary(
        source=path,
        output=output,
        records=len(starts),
        period_seconds=period_seconds,
        span_seconds=times[-1] - times[0],
        pauses=sum(1 for pause in pauses if pause),
        pause_seconds=sum(pauses),
        collapsed_before=collapsed_before,
        collapsed_after=collapsed_after,
        written=not dry_run,
    )


def _write(output: Path, payload: bytes) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        mlvlg.validate_mlg(temporary)
        temporary.replace(output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def default_output(path: Path) -> Path:
    return path.with_name(f"{path.stem}{OUTPUT_SUFFIX}{path.suffix}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="MLVLG files")
    parser.add_argument(
        "--output",
        type=Path,
        help="destination for a single input log",
    )
    parser.add_argument(
        "--period-ms",
        type=float,
        help="telemetry tick period; measured over running snapshots when omitted",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the reconstruction without writing",
    )
    args = parser.parse_args(argv)
    if args.output is not None and len(args.logs) != 1:
        parser.error("--output accepts a single input log")

    period = None if args.period_ms is None else args.period_ms / 1000.0
    try:
        for source in args.logs:
            summary = retime(
                source,
                args.output or default_output(source),
                period_seconds=period,
                dry_run=args.dry_run,
            )
            state = "would write" if args.dry_run else "wrote"
            print(
                f"{summary.source}: {state} {summary.output.name}, "
                f"{summary.records} records, "
                f"period {summary.period_seconds * 1000:.4f} ms, "
                f"span {summary.span_seconds:.3f} s, "
                f"{summary.pauses} stream pauses of "
                f"{summary.pause_seconds:.3f} s"
            )
            print(
                f"  records sharing a block timestamp: "
                f"{summary.collapsed_before} -> {summary.collapsed_after}"
            )
    except (mlvlg.MlvlgError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
