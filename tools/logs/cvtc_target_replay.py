"""JK08A CVTC map calibration, dataclasses, and exact fixed-point replay logic."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

from tools.logs.load_axis_audit import (
    internal_load_raw,
    interpolate_implicit_u16,
)
from tools.mapkit import rom as romkit


INTERNAL_LOAD_SCALER_ADDRESS = 0x9534
CVTC_MAIN_MAP_ADDRESS = 0xB43A
CVTC_MAIN_RPM_AXIS_ADDRESS = 0x12F3E
CVTC_MAIN_LOAD_AXIS_ADDRESS = 0x12F1E
CVTC_MAIN_SIZE = 16
CVTC_COLD_MAP_ADDRESS = 0xB53A
CVTC_COLD_RPM_AXIS_ADDRESS = 0x12ECA
CVTC_COLD_LOAD_AXIS_ADDRESS = 0x12EAA
CVTC_COLD_SIZE = 8
CVTC_CORRECTION_MAP_ADDRESS = 0xAB5A
CVTC_CORRECTION_RPM_AXIS_ADDRESS = 0x12F9A
CVTC_CORRECTION_LOAD_AXIS_ADDRESS = 0x12F92
CVTC_CORRECTION_SIZE = 4
CVTC_CORRECTION_STATE_MASK = 0x40
CVTC_WARM_THRESHOLD_ADDRESS = 0x8D2D
CVTC_COLD_THRESHOLD_ADDRESS = 0x8D2E

EXHAUST_CVTC_MAIN_MAP_ADDRESS = 0xB33A
EXHAUST_CVTC_MAIN_RPM_AXIS_ADDRESS = 0x12F2E
EXHAUST_CVTC_MAIN_LOAD_AXIS_ADDRESS = 0x12F0E
EXHAUST_CVTC_COLD_MAP_ADDRESS = 0xB2FA
EXHAUST_CVTC_COLD_RPM_AXIS_ADDRESS = 0x12EC2
EXHAUST_CVTC_COLD_LOAD_AXIS_ADDRESS = 0x12EA2
EXHAUST_CVTC_CORRECTION_MAP_ADDRESS = 0xAB4A
EXHAUST_CVTC_CORRECTION_RPM_AXIS_ADDRESS = 0x12F96
EXHAUST_CVTC_CORRECTION_LOAD_AXIS_ADDRESS = 0x12F8E

# FUN_000BDB66 forms byte 0xFFFF1553 from engine-speed table 0x122EA and
# coolant-index weight 0x122F2. FUN_000BDC66 conditions it in place of the
# coolant-selected intake byte while 0xFFFF24A7 bit 1 is set.
INTAKE_ALTERNATE_TABLE_ADDRESS = 0x122EA
INTAKE_ALTERNATE_AXIS_ADDRESS = 0x12F66
INTAKE_ALTERNATE_POINTS = 8
INTAKE_ALTERNATE_WEIGHT_ADDRESS = 0x122F2
INTAKE_ALTERNATE_WEIGHT_POINTS = 16
INTAKE_ALTERNATE_WEIGHT_STEP = 16

COOLANT_BANDS = ("cold", "blend", "warm")
CVTC_INPUT_FIELDS = (
    "bfs_raw",
    "coolant_raw",
    "knock_surface_state",
    "intake_cvtc_target_raw",
    "exhaust_cvtc_target_raw",
    "intake_cvtc_actual_b1_raw",
    "intake_cvtc_actual_b2_raw",
)
MLG_SIGNATURE = b"MLVLG\x00"
# A hold-last bridge record of the dashboard recorder rewrites only these
# channels and repeats every other channel of the preceding record.
MLG_BRIDGE_TIME_SOURCES = ("date", "elapsed")


@dataclass(frozen=True)
class ExplicitU8Map:
    address: int
    row_axis: tuple[int, ...]
    column_axis: tuple[int, ...]
    table: tuple[tuple[int, ...], ...]


@dataclass(frozen=True)
class IntakeAlternateSource:
    speed_axis: tuple[int, ...]
    speed_table: tuple[int, ...]
    coolant_weight: tuple[int, ...]


@dataclass(frozen=True)
class CvtcCalibration:
    image_source: Path
    image_sha256: str
    load_scaler: int
    main: ExplicitU8Map
    cold: ExplicitU8Map
    correction: ExplicitU8Map
    cold_threshold: int
    warm_threshold: int
    target: str
    conditioned_reference: str
    alternate_source: IntakeAlternateSource | None = None


@dataclass(frozen=True)
class CvtcSample:
    timestamp: float
    run: int
    tick: int
    bfs_raw: int
    rpm_raw: int
    coolant_raw: int
    coolant_age_ms: float
    knock_surface_state: int
    reference_a_raw: int
    reference_b_raw: int
    intake_actual_b1_raw: int
    intake_actual_b2_raw: int
    # Index of the MLG record that carries the snapshot; None for a TRC.
    record_index: int | None = None


@dataclass(frozen=True)
class ReplayPoint:
    load_raw: int
    rpm50_raw: int
    cold_raw: int
    main_base_raw: int
    correction_raw: int
    main_selected_raw: int
    coolant_selected_raw: int
    coolant_band: str
    correction_active: bool
    alternate_source_raw: int | None = None


@dataclass(frozen=True)
class ErrorSummary:
    comparisons: int
    exact: int
    within_one: int
    within_two: int
    mean_signed: float
    mean_absolute: float
    median_absolute: float
    p95_absolute: int
    maximum_absolute: int
    common_signed_errors: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class StableActiveSummary:
    unchanged_source_cycles: int
    errors: ErrorSummary


@dataclass(frozen=True)
class AlignmentSummary:
    source_lag: int
    comparisons: int
    selected_to_reference_a: ErrorSummary
    selected_to_reference_b: ErrorSummary
    selected_to_intake_actual_b1: ErrorSummary
    selected_to_intake_actual_b2: ErrorSummary
    without_conditioned_neutralization: ErrorSummary | None
    active_to_active: ErrorSummary | None
    conditioned_neutralization_count: int
    conditioned_neutralization_runs: int
    stable_active: tuple[StableActiveSummary, ...]
    correction_active_count: int
    coolant_band_counts: tuple[tuple[str, int], ...]
    selected_raw_range: tuple[int, int]
    alternate_source_to_reference: ErrorSummary | None = None
    alternate_source_active_to_active: ErrorSummary | None = None
    cold_dependent_active_to_active: ErrorSummary | None = None


@dataclass(frozen=True)
class TraceCvtcAudit:
    source: Path
    source_sha256: str
    source_format: str
    target: str
    calibration_image_source: Path
    calibration_image_sha256: str
    source_frames: int | None
    source_records: int | None
    bridge_records: int | None
    complete_snapshots: int
    analyzed_snapshots: int
    coolant_bands: tuple[str, ...]
    load_scaler: int
    cold_threshold: int
    warm_threshold: int
    coolant_raw_range: tuple[int, int]
    coolant_age_max_ms: float | None
    reference_a_raw_range: tuple[int, int]
    reference_b_raw_range: tuple[int, int]
    intake_actual_b1_raw_range: tuple[int, int]
    intake_actual_b2_raw_range: tuple[int, int]
    alignments: tuple[AlignmentSummary, ...]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_map(image, address, size, row_axis_address, column_axis_address):
    return ExplicitU8Map(
        address=address,
        row_axis=tuple(image.values(row_axis_address, size, "uint8")),
        column_axis=tuple(image.values(column_axis_address, size, "uint8")),
        table=tuple(
            tuple(row)
            for row in image.table(address, size, size, "uint8")
        ),
    )


def load_calibration(
    rom: str = "JK08A",
    calibration_image: Path | None = None,
    target: str = "intake",
) -> CvtcCalibration:
    if calibration_image is None:
        image = romkit.load(rom)
        image_source = Path(image.path)
    else:
        image_source = Path(calibration_image).resolve()
        data = image_source.read_bytes()
        image = romkit.Image(image_source.name, str(image_source), data)
    if target == "intake":
        main = (
            CVTC_MAIN_MAP_ADDRESS,
            CVTC_MAIN_SIZE,
            CVTC_MAIN_RPM_AXIS_ADDRESS,
            CVTC_MAIN_LOAD_AXIS_ADDRESS,
        )
        cold = (
            CVTC_COLD_MAP_ADDRESS,
            CVTC_COLD_SIZE,
            CVTC_COLD_RPM_AXIS_ADDRESS,
            CVTC_COLD_LOAD_AXIS_ADDRESS,
        )
        correction = (
            CVTC_CORRECTION_MAP_ADDRESS,
            CVTC_CORRECTION_SIZE,
            CVTC_CORRECTION_RPM_AXIS_ADDRESS,
            CVTC_CORRECTION_LOAD_AXIS_ADDRESS,
        )
        conditioned_reference = "reference_a_raw"
        alternate_source = IntakeAlternateSource(
            speed_axis=tuple(
                image.values(
                    INTAKE_ALTERNATE_AXIS_ADDRESS,
                    INTAKE_ALTERNATE_POINTS,
                    "uint8",
                )
            ),
            speed_table=tuple(
                image.values(
                    INTAKE_ALTERNATE_TABLE_ADDRESS,
                    INTAKE_ALTERNATE_POINTS,
                    "uint8",
                )
            ),
            coolant_weight=tuple(
                image.values(
                    INTAKE_ALTERNATE_WEIGHT_ADDRESS,
                    INTAKE_ALTERNATE_WEIGHT_POINTS,
                    "uint8",
                )
            ),
        )
    elif target == "exhaust":
        main = (
            EXHAUST_CVTC_MAIN_MAP_ADDRESS,
            CVTC_MAIN_SIZE,
            EXHAUST_CVTC_MAIN_RPM_AXIS_ADDRESS,
            EXHAUST_CVTC_MAIN_LOAD_AXIS_ADDRESS,
        )
        cold = (
            EXHAUST_CVTC_COLD_MAP_ADDRESS,
            CVTC_COLD_SIZE,
            EXHAUST_CVTC_COLD_RPM_AXIS_ADDRESS,
            EXHAUST_CVTC_COLD_LOAD_AXIS_ADDRESS,
        )
        correction = (
            EXHAUST_CVTC_CORRECTION_MAP_ADDRESS,
            CVTC_CORRECTION_SIZE,
            EXHAUST_CVTC_CORRECTION_RPM_AXIS_ADDRESS,
            EXHAUST_CVTC_CORRECTION_LOAD_AXIS_ADDRESS,
        )
        conditioned_reference = "reference_b_raw"
        alternate_source = None
    else:
        raise ValueError(f"unknown CVTC target {target!r}")

    return CvtcCalibration(
        image_source=image_source,
        image_sha256=hashlib.sha256(image.data).hexdigest(),
        load_scaler=image.values(
            INTERNAL_LOAD_SCALER_ADDRESS, 1, "uint16"
        )[0],
        main=_load_map(image, *main),
        cold=_load_map(image, *cold),
        correction=_load_map(image, *correction),
        cold_threshold=image.values(
            CVTC_COLD_THRESHOLD_ADDRESS, 1, "uint8"
        )[0],
        warm_threshold=image.values(
            CVTC_WARM_THRESHOLD_ADDRESS, 1, "uint8"
        )[0],
        target=target,
        conditioned_reference=conditioned_reference,
        alternate_source=alternate_source,
    )


def _require_u8(value: int, name: str) -> None:
    if type(value) is not int or not 0 <= value <= 0xFF:
        raise ValueError(f"{name} must be an unsigned 8-bit integer")


def _require_u16(value: int, name: str) -> None:
    if type(value) is not int or not 0 <= value <= 0xFFFF:
        raise ValueError(f"{name} must be an unsigned 16-bit integer")


def _linear_u8(first: int, second: int, fraction: int) -> int:
    _require_u8(first, "first")
    _require_u8(second, "second")
    if type(fraction) is not int or not 0 <= fraction <= 0xFFFF:
        raise ValueError("fraction must be a Q0.16 unsigned integer")
    if second < first:
        return first - ((first - second) * fraction >> 16)
    return first + ((second - first) * fraction >> 16)


def _axis_position(
    axis: tuple[int, ...], key: int, *, axis_shift: int
) -> tuple[int, int]:
    if len(axis) < 2 or len(axis) > 256:
        raise ValueError("axis must contain 2..256 points")
    if any(type(value) is not int or not 0 <= value <= 0xFF for value in axis):
        raise ValueError("axis points must be unsigned 8-bit integers")
    if any(first > second for first, second in zip(axis, axis[1:])):
        raise ValueError("axis points must be nondecreasing")

    first = axis[0] << axis_shift
    last = axis[-1] << axis_shift
    if key <= first:
        return 0, 0
    if key >= last:
        return len(axis) - 1, 0
    for index in range(len(axis) - 2, -1, -1):
        lower = axis[index] << axis_shift
        if key == lower:
            return index, 0
        if key > lower:
            delta = (axis[index + 1] << axis_shift) - lower
            if delta == 0:
                return index, 0
            return index, ((key - lower) << 16) // delta
    return 0, 0


def explicit_axis_position(axis: tuple[int, ...], key: int) -> tuple[int, int]:
    """Return the stock byte-axis lower index and Q0.16 fraction (0x26944)."""
    _require_u8(key, "key")
    return _axis_position(axis, key, axis_shift=0)


def scaled_rpm_axis_position(
    axis: tuple[int, ...], rpm_key: int
) -> tuple[int, int]:
    """Return the stock scaled-byte RPM axis position for a u16 RPM/12.5 key (0x269C4)."""
    _require_u16(rpm_key, "rpm_key")
    return _axis_position(axis, rpm_key, axis_shift=2)


def interpolate_explicit_u8(
    calibration: ExplicitU8Map,
    row_key: int,
    column_key: int,
) -> int:
    """Reproduce wrappers 0x26084/0x26140/0x261B8 and finisher 0x26770."""
    rows = len(calibration.row_axis)
    columns = len(calibration.column_axis)
    if len(calibration.table) != rows or any(
        len(row) != columns for row in calibration.table
    ):
        raise ValueError("map geometry differs from its axes")
    row_index, row_fraction = explicit_axis_position(
        calibration.row_axis, row_key
    )
    column_index, column_fraction = explicit_axis_position(
        calibration.column_axis, column_key
    )
    first = calibration.table[row_index][column_index]
    if column_fraction:
        first = _linear_u8(
            first,
            calibration.table[row_index][column_index + 1],
            column_fraction,
        )
    if not row_fraction:
        return first
    second = calibration.table[row_index + 1][column_index]
    if column_fraction:
        second = _linear_u8(
            second,
            calibration.table[row_index + 1][column_index + 1],
            column_fraction,
        )
    return _linear_u8(first, second, row_fraction)


def conditional_main_target(
    main_raw: int,
    correction_raw: int,
    knock_surface_state: int,
) -> int:
    _require_u8(main_raw, "main_raw")
    _require_u8(correction_raw, "correction_raw")
    _require_u8(knock_surface_state, "knock_surface_state")
    if not knock_surface_state & CVTC_CORRECTION_STATE_MASK:
        return main_raw
    return min(0xFF, max(0, main_raw - correction_raw + 0x80))


def _trunc_div(dividend: int, divisor: int) -> int:
    if divisor == 0:
        return 0
    quotient = abs(dividend) // abs(divisor)
    return -quotient if (dividend < 0) != (divisor < 0) else quotient


def coolant_selected_target(
    cold_raw: int,
    main_raw: int,
    coolant_raw: int,
    cold_threshold: int,
    warm_threshold: int,
) -> tuple[int, str]:
    """Reproduce the exact cold/main selector at 0xBDD80..0xBDE04."""
    for value, name in (
        (cold_raw, "cold_raw"),
        (main_raw, "main_raw"),
        (coolant_raw, "coolant_raw"),
        (cold_threshold, "cold_threshold"),
        (warm_threshold, "warm_threshold"),
    ):
        _require_u8(value, name)
    if cold_threshold >= warm_threshold:
        raise ValueError("cold threshold must be below warm threshold")
    if coolant_raw <= cold_threshold:
        return cold_raw, "cold"
    if coolant_raw > warm_threshold:
        return main_raw, "warm"
    span = warm_threshold - cold_threshold
    delta = _trunc_div(
        (coolant_raw - cold_threshold) * (main_raw - cold_raw),
        span,
    )
    return min(0xFF, max(0, cold_raw + delta)), "blend"


def coolant_index(coolant_raw: int) -> int:
    """Reproduce FUN_00039634, the producer of coolant index 0xFFFF1077."""
    _require_u8(coolant_raw, "coolant_raw")
    if coolant_raw < 10:
        return 0
    if coolant_raw >= 170:
        return 0xFF
    return 240 * (coolant_raw - 10) // 150


def intake_alternate_target(
    source: IntakeAlternateSource,
    rpm50_raw: int,
    coolant_raw: int,
) -> int:
    """Reproduce byte 0xFFFF1553 of FUN_000BDB66.

    The engine-speed lookup is centered on 0x80, weighted by the Q0.7
    coolant-index lookup, divided by 128 toward zero, recentered, and
    saturated to a byte.
    """
    if len(source.speed_table) != len(source.speed_axis):
        raise ValueError("alternate table geometry differs from its axis")
    index, fraction = explicit_axis_position(source.speed_axis, rpm50_raw)
    speed_raw = source.speed_table[index]
    if fraction:
        speed_raw = _linear_u8(
            speed_raw, source.speed_table[index + 1], fraction
        )
    weight = interpolate_implicit_u16(
        source.coolant_weight,
        coolant_index(coolant_raw),
        INTAKE_ALTERNATE_WEIGHT_STEP,
    )
    value = 0x80 + _trunc_div((speed_raw - 0x80) * weight, 0x80)
    return min(0xFF, max(0, value))


def replay_point(calibration: CvtcCalibration, sample: CvtcSample) -> ReplayPoint:
    load_raw = internal_load_raw(sample.bfs_raw, calibration.load_scaler)
    rpm50_raw = min(0xFF, sample.rpm_raw >> 2)
    cold_raw = interpolate_explicit_u8(
        calibration.cold, rpm50_raw, load_raw
    )
    main_base_raw = interpolate_explicit_u8(
        calibration.main, rpm50_raw, load_raw
    )
    correction_raw = interpolate_explicit_u8(
        calibration.correction, rpm50_raw, load_raw
    )
    main_selected_raw = conditional_main_target(
        main_base_raw, correction_raw, sample.knock_surface_state
    )
    selected_raw, coolant_band = coolant_selected_target(
        cold_raw,
        main_selected_raw,
        sample.coolant_raw,
        calibration.cold_threshold,
        calibration.warm_threshold,
    )
    return ReplayPoint(
        load_raw=load_raw,
        rpm50_raw=rpm50_raw,
        cold_raw=cold_raw,
        main_base_raw=main_base_raw,
        correction_raw=correction_raw,
        main_selected_raw=main_selected_raw,
        coolant_selected_raw=selected_raw,
        coolant_band=coolant_band,
        correction_active=bool(
            sample.knock_surface_state & CVTC_CORRECTION_STATE_MASK
        ),
        alternate_source_raw=(
            None
            if calibration.alternate_source is None
            else intake_alternate_target(
                calibration.alternate_source, rpm50_raw, sample.coolant_raw
            )
        ),
    )
