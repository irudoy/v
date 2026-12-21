"""Convert long-form diagnostic CSV logs to MLVLG v2 files."""

from __future__ import annotations

import argparse
import math
import os
import struct
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.logs import mlvlg  # noqa: E402
from tools.logs.csv_to_mlg_scan import (  # noqa: E402
    DATE_PREFIX,
    MLG_DATE,
    MLG_F32,
    MLG_FIELD_CATEGORY_SIZE,
    MLG_FIELD_NAME_SIZE,
    MLG_FIELD_SIZE,
    MLG_FIELD_UNITS_SIZE,
    MLG_FLOAT,
    MLG_FORMAT_VERSION,
    MLG_HEADER_SIZE,
    MLG_ON_OFF,
    MLG_U32,
    REQUIRED_COLUMNS,
    UNIT_DIGITS,
    ConversionError,
    ConversionSummary,
    FieldSpec,
    ScanResult,
    SourceField,
    ValidationSummary,
    _ascii_text,
    _compact_text,
    _normalise_source_name,
    _normalise_units,
    _open_reader,
    _optional_coordinate,
    _optional_number,
    _parse_number,
    _unique_name,
    build_field_specs,
    scan_csv,
)

__all__ = [
    "BLOCK_COUNTER_MODULUS",
    "DATE_PREFIX",
    "DEFAULT_MAX_GAP_SECONDS",
    "MAX_SAFE_GAP_SECONDS",
    "MLG_DATE",
    "MLG_F32",
    "MLG_FIELD_CATEGORY_SIZE",
    "MLG_FIELD_NAME_SIZE",
    "MLG_FIELD_SIZE",
    "MLG_FIELD_UNITS_SIZE",
    "MLG_FLOAT",
    "MLG_FORMAT_VERSION",
    "MLG_HEADER_SIZE",
    "MLG_ON_OFF",
    "MLG_U32",
    "REQUIRED_COLUMNS",
    "ROOT",
    "TIMESTAMP_TICKS_PER_SECOND",
    "UNIT_DIGITS",
    "ConversionError",
    "ConversionSummary",
    "FieldSpec",
    "ScanResult",
    "SourceField",
    "ValidationSummary",
    "_ascii_text",
    "_compact_text",
    "_normalise_source_name",
    "_normalise_units",
    "_open_reader",
    "_optional_coordinate",
    "_optional_number",
    "_parse_number",
    "_unique_name",
    "build_field_specs",
    "convert_csv",
    "main",
    "scan_csv",
    "validate_mlg",
]

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import BinaryIO

# UltraLog recognizes a u16 timestamp wrap only when the raw drop exceeds
# 30,000 ticks. Keeping every interval at or below 0.3 seconds makes each
# wrapped drop at least 35,536 ticks and therefore unambiguous to its parser.
DEFAULT_MAX_GAP_SECONDS = 0.3
MAX_SAFE_GAP_SECONDS = 0.3
TIMESTAMP_TICKS_PER_SECOND = mlvlg.TIMESTAMP_TICKS_PER_SECOND
BLOCK_COUNTER_MODULUS = mlvlg.BLOCK_COUNTER_MODULUS


def _wire_field(field: FieldSpec) -> mlvlg.FieldSpec:
    return mlvlg.FieldSpec(
        name=field.name,
        units=field.units,
        category=field.category,
        field_type=field.field_type,
        display_style=field.display_style,
        digits=field.digits,
    )


def _encode_field(field: FieldSpec) -> bytes:
    try:
        return mlvlg.encode_field(_wire_field(field))
    except mlvlg.MlvlgError as error:
        raise ConversionError(str(error)) from error


def _source_date(path: Path, override: date | None) -> date:
    if override is not None:
        return override
    match = DATE_PREFIX.match(path.name)
    if match is None:
        raise ConversionError(f"{path}: filename does not start with YYYY-MM-DD; use --date")
    try:
        return date.fromisoformat(match.group("date"))
    except ValueError as exc:
        raise ConversionError(f"{path}: invalid date in filename") from exc


def _midnight_epoch(log_date: date, zone: ZoneInfo) -> float:
    return datetime.combine(log_date, time.min, tzinfo=zone).timestamp()


def _iter_groups(path: Path) -> Iterator[tuple[float, list[dict[str, str]]]]:
    stream, reader = _open_reader(path)
    try:
        group_seconds: float | None = None
        group: list[dict[str, str]] = []
        for line_number, row in enumerate(reader, start=2):
            seconds = _parse_number(row["SECONDS"], "SECONDS", line_number)
            row["_line_number"] = str(line_number)
            if group_seconds is None:
                group_seconds = seconds
            if seconds != group_seconds:
                yield group_seconds, group
                group_seconds = seconds
                group = []
            group.append(row)
        if group_seconds is not None:
            yield group_seconds, group
    finally:
        stream.close()


@dataclass(frozen=True)
class _BlockContext:
    fields: tuple[FieldSpec, ...]
    first_seconds: float
    midnight_epoch: float


@dataclass
class _RowState:
    current: dict[str, float]
    latitude: float = math.nan
    longitude: float = math.nan


def _record_data(ctx: _BlockContext, state: _RowState, seconds: float) -> bytes:
    unix_seconds = math.floor(ctx.midnight_epoch + seconds + 1e-9)
    if not 0 <= unix_seconds <= 0xFFFFFFFF:
        raise ConversionError(f"Unix timestamp is outside the MLG U32 range: {unix_seconds}")

    parts = [struct.pack(">I", unix_seconds)]
    for field in ctx.fields[1:]:
        if field.name == "Elapsed":
            value = seconds - ctx.first_seconds
        elif field.name == "gps_lat":
            value = state.latitude
        elif field.name == "gps_lon":
            value = state.longitude
        elif field.source_name is not None:
            value = state.current[field.source_name]
        else:
            raise AssertionError(f"unknown synthetic field: {field.name}")
        parts.append(struct.pack(">f", value))
    return b"".join(parts)


def _write_block(
    output: BinaryIO,
    ctx: _BlockContext,
    state: _RowState,
    seconds: float,
    record_index: int,
) -> None:
    data = _record_data(ctx, state, seconds)
    output.write(
        mlvlg.encode_payload_block(
            data,
            record_index,
            seconds - ctx.first_seconds,
        )
    )


def validate_mlg(path: Path) -> ValidationSummary:
    try:
        summary = mlvlg.validate_mlg(path)
    except mlvlg.MlvlgError as error:
        raise ConversionError(str(error)) from error
    return ValidationSummary(
        fields=summary.fields,
        record_length=summary.record_length,
        records=summary.data_records,
    )


def _resolve_zone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ConversionError(f"unknown timezone: {timezone_name}") from exc


def _apply_rows(state: _RowState, rows: list[dict[str, str]]) -> None:
    for row in rows:
        line_number = int(row["_line_number"])
        source_name = row["PID"].strip()
        state.current[source_name] = _parse_number(row["VALUE"], "VALUE", line_number)
        row_latitude = _optional_coordinate(row["LATITUDE"], "LATITUDE", line_number, -90.0, 90.0)
        row_longitude = _optional_coordinate(
            row["LONGTITUDE"], "LONGTITUDE", line_number, -180.0, 180.0
        )
        if row_latitude is not None:
            state.latitude = row_latitude
        if row_longitude is not None:
            state.longitude = row_longitude


def _write_mlg_records(
    source: Path,
    destination: BinaryIO,
    ctx: _BlockContext,
    max_gap_seconds: float,
) -> tuple[int, int, int]:
    state = _RowState(
        current={
            field.source_name: math.nan for field in ctx.fields if field.source_name is not None
        }
    )
    event_records = 0
    bridge_records = 0
    record_index = 0
    previous_seconds: float | None = None

    for seconds, rows in _iter_groups(source):
        if previous_seconds is not None:
            bridge_seconds = previous_seconds + max_gap_seconds
            while bridge_seconds < seconds - 1e-12:
                _write_block(destination, ctx, state, bridge_seconds, record_index)
                record_index += 1
                bridge_records += 1
                bridge_seconds += max_gap_seconds

        _apply_rows(state, rows)
        _write_block(destination, ctx, state, seconds, record_index)
        record_index += 1
        event_records += 1
        previous_seconds = seconds

    destination.flush()
    os.fsync(destination.fileno())
    return event_records, bridge_records, record_index


def _verify_and_publish(
    temporary: Path,
    output: Path,
    source: Path,
    expected: tuple[int, int, int],
    *,
    force: bool,
) -> None:
    expected_fields, expected_record_length, expected_records = expected
    validated = validate_mlg(temporary)
    if validated.fields != expected_fields:
        raise AssertionError("validated MLG field count changed")
    if validated.record_length != expected_record_length:
        raise AssertionError("validated MLG record length changed")
    if validated.records != expected_records:
        raise AssertionError("validated MLG record count changed")
    if output.exists() and not force:
        raise ConversionError(f"{output}: output appeared during conversion; use --force")
    output_mode = source.stat().st_mode & 0o666
    temporary.chmod(output_mode or 0o600)
    temporary.replace(output)


def convert_csv(  # noqa: PLR0913
    source: Path,
    output: Path,
    *,
    timezone_name: str = "Asia/Vladivostok",
    max_gap_seconds: float = DEFAULT_MAX_GAP_SECONDS,
    date_override: date | None = None,
    force: bool = False,
) -> ConversionSummary:
    if not 0 < max_gap_seconds <= MAX_SAFE_GAP_SECONDS:
        raise ConversionError(
            f"max gap must be greater than 0 and no more than {MAX_SAFE_GAP_SECONDS} seconds"
        )
    if not source.is_file():
        raise ConversionError(f"{source}: source file does not exist")
    if output.exists() and not force:
        raise ConversionError(f"{output}: output already exists; use --force to replace it")
    zone = _resolve_zone(timezone_name)

    scan = scan_csv(source)
    fields = build_field_specs(scan)
    record_length = sum(field.data_size for field in fields)
    if record_length > 0xFFFF:
        raise ConversionError(f"MLG record is too large: {record_length} bytes")
    if len(fields) > 0xFFFF:
        raise ConversionError(f"too many MLG fields: {len(fields)}")

    log_date = _source_date(source, date_override)
    midnight_epoch = _midnight_epoch(log_date, zone)
    start_timestamp = math.floor(midnight_epoch + scan.first_seconds + 1e-9)
    try:
        header = mlvlg.encode_header(
            tuple(_wire_field(field) for field in fields),
            start_timestamp,
        )
    except mlvlg.MlvlgError as error:
        raise ConversionError(str(error)) from error

    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.",
        suffix=".tmp",
        dir=output.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    ctx = _BlockContext(
        fields=fields,
        first_seconds=scan.first_seconds,
        midnight_epoch=midnight_epoch,
    )

    try:
        with temporary.open("wb") as destination:
            destination.write(header)
            for field in fields:
                destination.write(_encode_field(field))
            event_records, bridge_records, record_index = _write_mlg_records(
                source, destination, ctx, max_gap_seconds
            )
        _verify_and_publish(
            temporary,
            output,
            source,
            (len(fields), record_length, record_index),
            force=force,
        )
    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    return ConversionSummary(
        source=source,
        output=output,
        source_rows=scan.row_count,
        source_fields=len(scan.source_fields),
        mlg_fields=len(fields),
        event_records=event_records,
        bridge_records=bridge_records,
        record_length=record_length,
        output_size=output.stat().st_size,
    )


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must use YYYY-MM-DD format") from exc


def _output_path(
    source: Path,
    explicit_output: Path | None,
    output_directory: Path | None,
) -> Path:
    if explicit_output is not None:
        return explicit_output
    if output_directory is not None:
        return output_directory / source.with_suffix(".mlg").name
    return source.with_suffix(".mlg")


def _format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output path; valid only with one input",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="write every MLG file to this directory",
    )
    parser.add_argument(
        "--timezone",
        default="Asia/Vladivostok",
        help="IANA timezone used to reconstruct Unix time",
    )
    parser.add_argument(
        "--date",
        type=_parse_date,
        help="log date override in YYYY-MM-DD format",
    )
    parser.add_argument(
        "--max-gap",
        type=float,
        default=DEFAULT_MAX_GAP_SECONDS,
        help="maximum interval between emitted MLG records in seconds",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="replace existing output files",
    )
    args = parser.parse_args(argv)

    if args.output is not None and len(args.inputs) != 1:
        parser.error("--output requires exactly one input")
    if args.output is not None and args.output_dir is not None:
        parser.error("--output and --output-dir are mutually exclusive")

    try:
        for source in args.inputs:
            output = _output_path(source, args.output, args.output_dir)
            summary = convert_csv(
                source,
                output,
                timezone_name=args.timezone,
                max_gap_seconds=args.max_gap,
                date_override=args.date,
                force=args.force,
            )
            print(
                f"{summary.source} -> {summary.output}: "
                f"{summary.source_rows} rows, "
                f"{summary.source_fields} source fields, "
                f"{summary.mlg_fields} MLG fields, "
                f"{summary.event_records} event records + "
                f"{summary.bridge_records} bridge records, "
                f"{_format_size(summary.output_size)}"
            )
    except (ConversionError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
