"""JK08A calibration constants, firmware replay formulas, and MLG recording loader."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import statistics
import struct

from tools.logs import mlvlg
from tools.logs import telemetry_recording as recording
from tools.logs.load_axis_audit import (
    CALCULATED_LOAD_REFERENCE_ADDRESS,
    CALCULATED_LOAD_REFERENCE_POINTS,
    INTERNAL_LOAD_SCALER_ADDRESS,
    calculated_load_raw,
    interpolate_implicit_u16,
)
from tools.logs.telemetry_model import rpm_counts
from tools.mapkit import rom as romkit

MAF_CURVE_B1_ADDRESS = 0x14274
MAF_CURVE_B2_ADDRESS = 0x141F4
MAF_CURVE_POINTS = 64
MAF_CURVE_STEP = 16
MAF_SUM_OFFSET_ADDRESS = 0x93CE
MAF_DID_FACTOR_ADDRESS = 0x83EC
BFS_F_ADDRESS = 0x8A27
BFS_K_ADDRESS = 0x9284
BFS_E_ADDRESS = 0x88FB
BFS_FIXED_LIMIT = 0x726F9
BFS_OUTPUT_FACTOR = 9163
BFS_SPEED_FLOOR = 64
PULSE_GAIN_LOAD_CURVE_ADDRESS = 0x129E2
PULSE_GAIN_SPEED_CURVE_ADDRESS = 0x129F2
PULSE_GAIN_CURVE_POINTS = 16
PULSE_GAIN_CURVE_STEP = 16
PULSE_GAIN_CURVE_LIMIT = 240
PULSE_GAIN_PRESSURE_ADDRESS = 0x93C6
PULSE_GAIN_PRESSURE_SLOPE_ADDRESS = 0x89FE
PULSE_GAIN_PRESSURE_DIVISOR = 0xCA99
PULSE_GAIN_RATIO_FLOOR_ADDRESS = 0x83C4
PULSE_GAIN_TEMPERATURE_FLOOR_ADDRESS = 0x83C5
PULSE_GAIN_TEMPERATURE_CEILING_ADDRESS = 0x83C6
PULSE_GAIN_TEMPERATURE_NUMERATOR = 0x12A00
PULSE_GAIN_TEMPERATURE_OFFSET = 0xDF
PULSE_GAIN_RAIL_ADDRESS = 0x8AE7
PULSE_GAIN_AFFINE_SLOPE = 5259
PULSE_GAIN_AFFINE_OFFSET = 0x128500
PULSE_GAIN_AFFINE_DIVISOR = 10000
PULSE_GAIN_SCALAR_ADDRESS = 0x9332
PULSE_PRECURSOR_FLOOR_ADDRESS = 0x94E8
PULSE_OPENING_SLOPE_ADDRESS = 0x84F6
PULSE_OPENING_BASE_ADDRESS = 0x8C9E
PULSE_OPENING_BATTERY_REFERENCE = 175
TRIM_NEUTRAL_SUM = 0xC800
STFT_NEUTRAL = 0x6400
AF_STATE_NEUTRAL = 0x4000
APC_COMMAND_BASE = 110
KNOCK_EVENT_STEP = -307
KNOCK_RECOVERY_STEP = 13

DUTY_TOLERANCE = 3
CVTC_TOLERANCE = 2


@dataclass(frozen=True)
class RelationCalibration:
    image_source: Path
    image_sha256: str
    maf_curve_b1: tuple[int, ...]
    maf_curve_b2: tuple[int, ...]
    maf_sum_offset: int
    maf_did_factor: int
    bfs_f: int
    bfs_k: int
    bfs_e: int
    load_scaler: int
    calculated_load_reference: tuple[int, ...]
    pulse_gain_load_curve: tuple[int, ...]
    pulse_gain_speed_curve: tuple[int, ...]
    pulse_gain_pressure: int
    pulse_gain_pressure_slope: int
    pulse_gain_ratio_floor: int
    pulse_gain_temperature_floor: int
    pulse_gain_temperature_ceiling: int
    pulse_gain_rail: int
    pulse_gain_scalar: int
    pulse_precursor_floor: int
    pulse_opening_slope: int
    pulse_opening_base: int


@dataclass(frozen=True)
class Recording:
    path: Path
    sha256: str
    fields: tuple[mlvlg.FieldSpec, ...]
    columns: dict[str, list[float]]
    record_count: int


def load_calibration(
    rom: str = "JK08A",
    calibration_image: Path | None = None,
) -> RelationCalibration:
    if calibration_image is None:
        image = romkit.load(rom)
        image_source = Path(image.path)
    else:
        image_source = Path(calibration_image).resolve()
        image = romkit.Image(
            image_source.name, str(image_source), image_source.read_bytes()
        )
    return RelationCalibration(
        image_source=image_source,
        image_sha256=hashlib.sha256(image.data).hexdigest(),
        maf_curve_b1=tuple(
            image.values(MAF_CURVE_B1_ADDRESS, MAF_CURVE_POINTS, "uint16")
        ),
        maf_curve_b2=tuple(
            image.values(MAF_CURVE_B2_ADDRESS, MAF_CURVE_POINTS, "uint16")
        ),
        maf_sum_offset=image.values(MAF_SUM_OFFSET_ADDRESS, 1, "uint16")[0],
        maf_did_factor=image.values(MAF_DID_FACTOR_ADDRESS, 1, "uint8")[0],
        bfs_f=image.values(BFS_F_ADDRESS, 1, "uint8")[0],
        bfs_k=image.values(BFS_K_ADDRESS, 1, "uint16")[0],
        bfs_e=image.values(BFS_E_ADDRESS, 1, "uint8")[0],
        load_scaler=image.values(INTERNAL_LOAD_SCALER_ADDRESS, 1, "uint16")[0],
        calculated_load_reference=tuple(
            image.values(
                CALCULATED_LOAD_REFERENCE_ADDRESS,
                CALCULATED_LOAD_REFERENCE_POINTS,
                "uint16",
            )
        ),
        pulse_gain_load_curve=tuple(
            image.values(
                PULSE_GAIN_LOAD_CURVE_ADDRESS, PULSE_GAIN_CURVE_POINTS, "uint8"
            )
        ),
        pulse_gain_speed_curve=tuple(
            image.values(
                PULSE_GAIN_SPEED_CURVE_ADDRESS, PULSE_GAIN_CURVE_POINTS, "uint8"
            )
        ),
        pulse_gain_pressure=image.values(
            PULSE_GAIN_PRESSURE_ADDRESS, 1, "uint16"
        )[0],
        pulse_gain_pressure_slope=image.values(
            PULSE_GAIN_PRESSURE_SLOPE_ADDRESS, 1, "uint8"
        )[0],
        pulse_gain_ratio_floor=image.values(
            PULSE_GAIN_RATIO_FLOOR_ADDRESS, 1, "uint8"
        )[0],
        pulse_gain_temperature_floor=image.values(
            PULSE_GAIN_TEMPERATURE_FLOOR_ADDRESS, 1, "uint8"
        )[0],
        pulse_gain_temperature_ceiling=image.values(
            PULSE_GAIN_TEMPERATURE_CEILING_ADDRESS, 1, "uint8"
        )[0],
        pulse_gain_rail=image.values(PULSE_GAIN_RAIL_ADDRESS, 1, "uint8")[0],
        pulse_gain_scalar=image.values(PULSE_GAIN_SCALAR_ADDRESS, 1, "uint16")[0],
        pulse_precursor_floor=image.values(
            PULSE_PRECURSOR_FLOOR_ADDRESS, 1, "uint16"
        )[0],
        pulse_opening_slope=image.values(
            PULSE_OPENING_SLOPE_ADDRESS, 1, "uint8"
        )[0],
        pulse_opening_base=image.values(PULSE_OPENING_BASE_ADDRESS, 1, "uint8")[0],
    )


def maf_total_raw(
    calibration: RelationCalibration, maf_b1_raw: int, maf_b2_raw: int
) -> tuple[int, int, int]:
    """Return transfer outputs A and B and the published total word."""
    output_a = interpolate_implicit_u16(
        calibration.maf_curve_b1, maf_b1_raw, MAF_CURVE_STEP
    )
    output_b = interpolate_implicit_u16(
        calibration.maf_curve_b2, maf_b2_raw, MAF_CURVE_STEP
    )
    aggregate = max(output_a + output_b - calibration.maf_sum_offset, 0)
    total = min(0xFFFF, calibration.maf_did_factor * aggregate // 256)
    return output_a, output_b, total


def bfs_reference_raw(
    calibration: RelationCalibration, aggregate: int, speed_count: int
) -> int:
    """Return the primary-branch producer word for aggregate Q and count N."""
    count = max(speed_count, BFS_SPEED_FLOOR)
    fixed = (calibration.bfs_f * calibration.bfs_k * aggregate // 256) // (
        calibration.bfs_e * count
    )
    fixed = min(fixed, BFS_FIXED_LIMIT)
    return fixed * BFS_OUTPUT_FACTOR // 65536


def common_pulse_gain_raw(
    calibration: RelationCalibration,
    bfs_raw: int,
    intake_temperature_raw: int,
    speed_byte: int,
) -> int:
    """Return common Q14 gain 0xFFFF165E of FUN_00053698.

    The stage is reproduced for the stock configuration in which the pressure
    slope byte is zero, so the pressure word equals its ROM reference.
    """
    if calibration.pulse_gain_pressure_slope:
        raise ValueError("a nonzero pressure slope needs unstreamed word 0xFFFF4524")
    pressure = calibration.pulse_gain_pressure
    ratio = (pressure << 8) // PULSE_GAIN_PRESSURE_DIVISOR
    ratio = min(max(ratio, calibration.pulse_gain_ratio_floor), 0x100)
    temperature = PULSE_GAIN_TEMPERATURE_NUMERATOR // (
        intake_temperature_raw + PULSE_GAIN_TEMPERATURE_OFFSET
    )
    temperature = min(
        max(temperature, calibration.pulse_gain_temperature_floor + 0x80),
        calibration.pulse_gain_temperature_ceiling + 0x80,
    )
    load = min(0xFF, ((bfs_raw * ratio >> 8) * temperature) >> 15)
    fraction = min(
        0xFF,
        interpolate_implicit_u16(
            calibration.pulse_gain_load_curve,
            min(load, PULSE_GAIN_CURVE_LIMIT),
            PULSE_GAIN_CURVE_STEP,
        )
        + interpolate_implicit_u16(
            calibration.pulse_gain_speed_curve,
            min(speed_byte, PULSE_GAIN_CURVE_LIMIT),
            PULSE_GAIN_CURVE_STEP,
        ),
    )
    difference = min(0xFFFF, pressure * (0x100 - fraction) >> 8)
    denominator = (calibration.pulse_gain_rail << 10) + difference
    quotient = (
        min(0xFF, (calibration.pulse_gain_rail << 18) // denominator)
        if denominator
        else 0
    )
    factor = min(
        0xFF,
        (quotient * PULSE_GAIN_AFFINE_SLOPE + PULSE_GAIN_AFFINE_OFFSET)
        // PULSE_GAIN_AFFINE_DIVISOR,
    )
    return factor * calibration.pulse_gain_scalar >> 8


def pulse_reference_raw(
    calibration: RelationCalibration,
    bfs_raw: int,
    gain_raw: int,
    stft_raw: int,
    ltft_raw: int,
    battery_raw: int,
) -> int:
    """Return the closed-loop pulse word for unity multipliers and no transient.

    The published multiplier is 0x4000, the bank multiplier and the third trim
    word are 0x6400, and signed transient word 0xFFFF2300 is zero.
    """
    scheduled = bfs_raw * AF_STATE_NEUTRAL >> 17
    precursor = min(0xFFFF, scheduled * gain_raw >> 14)
    precursor = max(precursor, calibration.pulse_precursor_floor)
    delta = max(0, stft_raw + ltft_raw + STFT_NEUTRAL - TRIM_NEUTRAL_SUM)
    opening = (
        (PULSE_OPENING_BATTERY_REFERENCE - battery_raw)
        * calibration.pulse_opening_slope
        >> 7
    ) + calibration.pulse_opening_base
    return min(0xFFFF, (precursor * delta >> 16) + max(0, opening))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# Channel names that earlier recordings carry, by the source they record.
LEGACY_CHANNEL_SOURCES = {
    # Profile 5 recordings retain the scheduler-latch channels.
    "Intake CVTC duty command B1": "intake_cvtc_duty_command_b1_raw",
    "Intake CVTC duty command B2": "intake_cvtc_duty_command_b2_raw",
    # Profiles 5 through 9 carry the raw front A/F sensor voltage words in
    # page 10 tag 2 before profile 10 replaced them with measured AFR B1/B2.
    "Front A/F sensor B1": "front_af_sensor_b1_word_raw",
    "Front A/F sensor B2": "front_af_sensor_b2_word_raw",
    # Recordings made before commit 693ac83c name these fields by their
    # earlier labels. The channels hold the same raw words under another
    # label and header scale.
    "Engine torque state": "engine_torque_state_raw",
    "Gross torque-model count": "engine_torque_state_raw",
    "Bounded throttle request": "throttle_request_bounded_raw",
    "Shared throttle target": "throttle_target_shared_raw",
    "QH0 flow potential": "request_flow_raw",
    "QH0 flow quantity": "alpha_n_flow_raw",
    "Telemetry tick": "tick16",
    "Calculated load": "calculated_load_raw",
    "Coolant temp raw": "coolant_raw",
    "Coolant": "coolant_raw",
    "APP 1": "app1_raw",
    "APP 2": "app2_raw",
    "LTFT learned B1": "ltft_learned_b1_raw",
    "LTFT learned bank 1": "ltft_learned_b1_raw",
    "LTFT adjustment B1": "ltft_adjustment_b1_raw",
    "LTFT adjustment bank 1": "ltft_adjustment_b1_raw",
    "LTFT learned B2": "ltft_learned_b2_raw",
    "LTFT learned bank 2": "ltft_learned_b2_raw",
    "LTFT adjustment B2": "ltft_adjustment_b2_raw",
    "LTFT adjustment bank 2": "ltft_adjustment_b2_raw",
    "End of injection after intake TDC": "injection_end_angle_raw",
    "Fuel learning permit A": "fuel_learning_permit_a_raw",
    "Fuel learning permit B": "fuel_learning_permit_b_raw",
    "LTFT publication neutral control": "ltft_publication_neutral_control_raw",
    "A/F adjustment B1": "af_adjustment_b1_raw",
    "A/F adjustment B2": "af_adjustment_b2_raw",
}


def _source_by_channel_name() -> dict[str, str]:
    return {
        **LEGACY_CHANNEL_SOURCES,
        **{binding.spec.name: binding.source
           for binding in recording.build_bindings()},
    }


def missing_channels(recording_: Recording, sources) -> list[str]:
    """Name each source that a recording lacks with its expected channel.

    The channel is the current label of the source, or the earlier label
    for a source that only earlier recordings carry.
    """
    labels = {source: name for name, source in LEGACY_CHANNEL_SOURCES.items()}
    labels.update(
        (binding.source, binding.spec.name)
        for binding in recording.build_bindings()
    )
    return [
        f'{source} (channel "{labels[source]}")' if source in labels else source
        for source in sources
        if source not in recording_.columns
    ]


def read_recording(path: Path, *, extra_sources: dict[str, str] | None = None) -> Recording:
    """Decode every data block of one MLVLG file into raw columns by source."""
    path = Path(path)
    mlvlg.validate_mlg(path)
    fields = mlvlg.read_fields(path)
    data = path.read_bytes()
    _signature, _version, _stamp, _info, data_begin, record_length, _count = (
        struct.unpack(">6sHIIIHH", data[:mlvlg.MLG_HEADER_SIZE])
    )
    record_struct = struct.Struct(
        ">" + "".join(mlvlg.FIELD_STRUCTS[field.field_type][1:] for field in fields)
    )
    columns: dict[str, list[float]] = {}
    source_names = _source_by_channel_name()
    if extra_sources:
        source_names.update(extra_sources)
    sources = []
    for field in fields:
        source = source_names.get(field.name.replace("*", ""))
        sources.append(source)
        if source is not None:
            columns[source] = []
    offset = data_begin
    records = 0
    while offset < len(data):
        block_type = data[offset]
        if block_type == 0:
            payload = data[offset + 4 : offset + 4 + record_length]
            values = record_struct.unpack(payload)
            for source, value in zip(sources, values):
                if source is not None:
                    columns[source].append(value)
            records += 1
            offset += 4 + record_length + 1
        else:
            offset += 4 + mlvlg.MLG_MARKER_MESSAGE_SIZE
    return Recording(path, _sha256_file(path), fields, columns, records)


def _ints(recording_: Recording, source: str) -> list[int | None] | None:
    """Raw integers of one channel per record, or None for an absent channel.

    The recorder writes NaN into a record that carries no value of a channel,
    such as a dynamic-page field outside the active configuration or a field
    before its first frame. Such a record holds None, and a channel without
    any value is absent.
    """
    column = recording_.columns.get(source)
    if column is None:
        return None
    values = [
        int(round(value)) if math.isfinite(value) else None for value in column
    ]
    if all(value is None for value in values):
        return None
    return values


def _present(*values) -> bool:
    return all(value is not None for value in values)


def _values(column: list[int | None]) -> list[int]:
    return [value for value in column if value is not None]


def engine_speed_counts(recording_: Recording) -> list[int | None] | None:
    """Engine speed per record in the RPM/12.5 counts of FFFF11F4.

    The stock engine-speed channel carries the word the coordinate is a shift
    of. A record without that value, such as one written before the first
    stock engine-speed frame, holds no count.
    """
    stock = recording_.columns.get("stock_rpm")
    if stock is None:
        return None
    return [rpm_counts(value) for value in stock]


def steady_mask(columns: list[list[int | None]], hold: int) -> list[bool]:
    """Mark records whose listed inputs are present and unchanged over the
    previous hold records."""
    length = len(columns[0])
    mask = [False] * length
    for index in range(hold, length):
        mask[index] = all(
            column[index] is not None
            and all(
                column[index - back] == column[index]
                for back in range(1, hold + 1)
            )
            for column in columns
        )
    return mask


def percentile_nearest_rank(values: list[int | float], percentile: float):
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile / 100 * len(ordered)))
    return ordered[rank - 1]


def _share(count: int, total: int) -> float:
    return count / total if total else 0.0


def pearson(xs: list[float], ys: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    mean_x = statistics.fmean(xs)
    mean_y = statistics.fmean(ys)
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    variance_x = sum((x - mean_x) ** 2 for x in xs)
    variance_y = sum((y - mean_y) ** 2 for y in ys)
    if variance_x == 0 or variance_y == 0:
        return 0.0
    return covariance / math.sqrt(variance_x * variance_y)


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
    mean_x = statistics.fmean(xs)
    mean_y = statistics.fmean(ys)
    variance = sum((x - mean_x) ** 2 for x in xs)
    if variance == 0:
        return 0.0, mean_y
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / variance
    return slope, mean_y - slope * mean_x
