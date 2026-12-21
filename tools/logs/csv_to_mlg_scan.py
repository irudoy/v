"""CSV scanning and MLG field specification helpers for ``csv_to_mlg``."""

from __future__ import annotations

import csv
import hashlib
import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tools.logs import mlvlg

if TYPE_CHECKING:
    from pathlib import Path
    from typing import TextIO

MLG_FORMAT_VERSION = mlvlg.MLG_FORMAT_VERSION
MLG_HEADER_SIZE = mlvlg.MLG_HEADER_SIZE
MLG_FIELD_SIZE = mlvlg.MLG_FIELD_SIZE
MLG_FIELD_NAME_SIZE = mlvlg.MLG_FIELD_NAME_SIZE
MLG_FIELD_UNITS_SIZE = mlvlg.MLG_FIELD_UNITS_SIZE
MLG_FIELD_CATEGORY_SIZE = mlvlg.MLG_FIELD_CATEGORY_SIZE

MLG_U32 = mlvlg.MLG_U32
MLG_F32 = mlvlg.MLG_F32

MLG_FLOAT = mlvlg.MLG_FLOAT
MLG_DATE = mlvlg.MLG_DATE
MLG_ON_OFF = mlvlg.MLG_ON_OFF

REQUIRED_COLUMNS = {
    "SECONDS",
    "PID",
    "VALUE",
    "UNITS",
    "LATITUDE",
    "LONGTITUDE",
}
DATE_PREFIX = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})")

UNIT_DIGITS = {
    "": 3,
    "$": 2,
    "%": 1,
    "L": 3,
    "L/100km": 2,
    "L/h": 2,
    "V": 3,
    "bar": 3,
    "deg": 1,
    "degC": 1,
    "g": 3,
    "g/sec": 2,
    "hp": 1,
    "km": 3,
    "km/h": 2,
    "m": 1,
    "ms": 3,
    "mV": 0,
    "rpm": 1,
    "s": 4,
}


class ConversionError(ValueError):
    """Raised when a source log cannot be converted without ambiguity."""


@dataclass
class SourceField:
    source_name: str
    units: str
    all_binary: bool = True
    all_integer: bool = True

    def observe(self, value: float) -> None:
        if value not in (0.0, 1.0):
            self.all_binary = False
        if isinstance(value, float) and not value.is_integer():
            self.all_integer = False


@dataclass(frozen=True)
class FieldSpec:
    name: str
    units: str
    category: str
    field_type: int
    display_style: int
    digits: int
    source_name: str | None = None

    @property
    def data_size(self) -> int:
        if self.field_type in (MLG_U32, MLG_F32):
            return 4
        raise ConversionError(f"Unsupported MLG field type: {self.field_type}")


@dataclass(frozen=True)
class ScanResult:
    row_count: int
    unique_timestamps: int
    duplicate_pid_updates: int
    first_seconds: float
    last_seconds: float
    source_fields: tuple[SourceField, ...]
    has_latitude: bool
    has_longitude: bool


@dataclass(frozen=True)
class ConversionSummary:
    source: Path
    output: Path
    source_rows: int
    source_fields: int
    mlg_fields: int
    event_records: int
    bridge_records: int
    record_length: int
    output_size: int

    @property
    def records(self) -> int:
        return self.event_records + self.bridge_records


@dataclass(frozen=True)
class ValidationSummary:
    fields: int
    record_length: int
    records: int


def _parse_number(raw: str, label: str, line_number: int) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ConversionError(f"line {line_number}: {label} is not numeric: {raw!r}") from exc
    if not math.isfinite(value):
        raise ConversionError(f"line {line_number}: {label} is not finite: {raw!r}")
    return value


def _optional_number(raw: str | None, label: str, line_number: int) -> float | None:
    if raw is None or not raw.strip():
        return None
    return _parse_number(raw, label, line_number)


def _optional_coordinate(
    raw: str | None,
    label: str,
    line_number: int,
    minimum: float,
    maximum: float,
) -> float | None:
    value = _optional_number(raw, label, line_number)
    if value is not None and not minimum <= value <= maximum:
        raise ConversionError(
            f"line {line_number}: {label} is outside [{minimum}, {maximum}]: {value}"
        )
    return value


def _open_reader(path: Path) -> tuple[TextIO, csv.DictReader[str]]:
    stream = path.open(encoding="utf-8-sig", newline="")
    reader = csv.DictReader(stream, delimiter=";")
    missing = REQUIRED_COLUMNS - set(reader.fieldnames or ())
    if missing:
        stream.close()
        names = ", ".join(sorted(missing))
        raise ConversionError(f"{path}: missing CSV columns: {names}")
    return stream, reader


def _observe_row_field(
    fields: dict[str, SourceField],
    row: dict[str, str],
    line_number: int,
) -> str:
    source_name = row["PID"].strip()
    if not source_name:
        raise ConversionError(f"line {line_number}: PID is empty")
    units = row["UNITS"].strip()
    field = fields.get(source_name)
    if field is None:
        field = SourceField(source_name=source_name, units=units)
        fields[source_name] = field
    elif field.units != units:
        raise ConversionError(
            f"line {line_number}: PID {source_name!r} changed units "
            f"from {field.units!r} to {units!r}"
        )
    field.observe(_parse_number(row["VALUE"], "VALUE", line_number))
    return source_name


def scan_csv(path: Path) -> ScanResult:
    fields: dict[str, SourceField] = {}
    row_count = 0
    unique_timestamps = 0
    duplicate_pid_updates = 0
    first_seconds: float | None = None
    last_seconds: float | None = None
    current_seconds: float | None = None
    current_pids: set[str] = set()
    has_latitude = False
    has_longitude = False

    stream, reader = _open_reader(path)
    try:
        for line_number, row in enumerate(reader, start=2):
            row_count += 1
            seconds = _parse_number(row["SECONDS"], "SECONDS", line_number)
            if last_seconds is not None and seconds < last_seconds:
                raise ConversionError(
                    f"line {line_number}: SECONDS decreased from {last_seconds} to {seconds}"
                )
            if first_seconds is None:
                first_seconds = seconds
            last_seconds = seconds

            if current_seconds != seconds:
                unique_timestamps += 1
                current_seconds = seconds
                current_pids.clear()

            source_name = _observe_row_field(fields, row, line_number)
            if source_name in current_pids:
                duplicate_pid_updates += 1
            current_pids.add(source_name)

            if (
                _optional_coordinate(row["LATITUDE"], "LATITUDE", line_number, -90.0, 90.0)
                is not None
            ):
                has_latitude = True
            if (
                _optional_coordinate(
                    row["LONGTITUDE"],
                    "LONGTITUDE",
                    line_number,
                    -180.0,
                    180.0,
                )
                is not None
            ):
                has_longitude = True
    finally:
        stream.close()

    if first_seconds is None or last_seconds is None:
        raise ConversionError(f"{path}: CSV contains no data rows")

    return ScanResult(
        row_count=row_count,
        unique_timestamps=unique_timestamps,
        duplicate_pid_updates=duplicate_pid_updates,
        first_seconds=first_seconds,
        last_seconds=last_seconds,
        source_fields=tuple(fields.values()),
        has_latitude=has_latitude,
        has_longitude=has_longitude,
    )


def _ascii_text(value: str) -> str:
    replacements = {
        "\u00b0": "deg",
        "\u2103": "degC",
        "\u2013": "-",
        "\u2014": "-",
        "\u2192": "->",
        "\u2190": "<-",
    }
    for source, replacement in replacements.items():
        value = value.replace(source, replacement)
    value = value.replace("\x00", "")
    return value.encode("ascii", "replace").decode("ascii")


def _compact_text(value: str, limit: int) -> str:
    value = _ascii_text(value).strip()
    if len(value) <= limit:
        return value
    head = (limit - 1) // 2
    tail = limit - 1 - head
    return f"{value[:head]}~{value[-tail:]}"


def _unique_name(value: str, source_identity: str, used: set[str]) -> str:
    candidate = _compact_text(value, MLG_FIELD_NAME_SIZE - 1)
    if not candidate:
        candidate = "Field"
    if candidate not in used:
        used.add(candidate)
        return candidate

    digest = hashlib.sha1(source_identity.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    suffix = f"~{digest}"
    prefix_limit = MLG_FIELD_NAME_SIZE - 1 - len(suffix)
    candidate = f"{_ascii_text(value)[:prefix_limit]}{suffix}"
    if candidate in used:
        raise ConversionError(f"MLG field-name collision after shortening: {source_identity!r}")
    used.add(candidate)
    return candidate


def _normalise_source_name(source_name: str) -> tuple[str, str]:
    if source_name.startswith("[NC] "):
        return source_name[5:], "Nissan Consult"
    if "(GPS)" in source_name:
        return source_name, "GPS"
    return source_name, "Calculated"


def _normalise_units(units: str) -> str:
    return _compact_text(units, MLG_FIELD_UNITS_SIZE - 1)


def build_field_specs(scan: ScanResult) -> tuple[FieldSpec, ...]:
    used = {"Date", "Elapsed", "gps_lat", "gps_lon"}
    fields = [
        FieldSpec(
            name="Date",
            units="sec",
            category="Time",
            field_type=MLG_U32,
            display_style=MLG_DATE,
            digits=0,
        ),
        FieldSpec(
            name="Elapsed",
            units="s",
            category="Time",
            field_type=MLG_F32,
            display_style=MLG_FLOAT,
            digits=4,
        ),
    ]
    if scan.has_latitude:
        # Matches the canlogger GPS contract used by the local UltraLog map.
        fields.append(
            FieldSpec(
                name="gps_lat",
                units="deg",
                category="GPS",
                field_type=MLG_F32,
                display_style=MLG_FLOAT,
                digits=6,
            )
        )
    if scan.has_longitude:
        # Matches the canlogger GPS contract used by the local UltraLog map.
        fields.append(
            FieldSpec(
                name="gps_lon",
                units="deg",
                category="GPS",
                field_type=MLG_F32,
                display_style=MLG_FLOAT,
                digits=6,
            )
        )

    for source in scan.source_fields:
        base_name, category = _normalise_source_name(source.source_name)
        units = _normalise_units(source.units)
        display_style = MLG_ON_OFF if source.all_binary and not units else MLG_FLOAT
        if display_style == MLG_ON_OFF:
            digits = 0
        elif units in UNIT_DIGITS:
            digits = UNIT_DIGITS[units]
        elif source.all_integer:
            digits = 0
        else:
            digits = 3
        fields.append(
            FieldSpec(
                name=_unique_name(base_name, source.source_name, used),
                units=units,
                category=_compact_text(category, MLG_FIELD_CATEGORY_SIZE - 1),
                field_type=MLG_F32,
                display_style=display_style,
                digits=digits,
                source_name=source.source_name,
            )
        )

    return tuple(fields)
