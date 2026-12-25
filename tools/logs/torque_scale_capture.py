"""Capture loading, vehicle/torque models, and kinematic helpers for torque-scale audits."""

from __future__ import annotations

import hashlib
import itertools
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from tools.logs import (
    can_telemetry,
    can_telemetry_schema,
    mlg_relation_audit,
    peak_trc_audit,
)
from tools.logs.telemetry_model import (
    BASE_TICK_SECONDS,
    DashboardModel,
    FrameRecord,
)
from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

_T = TypeVar("_T")

# RE5R05A gear ratios, 2007 Infiniti G35 Sedan service manual, section TM,
# Service Data and Specifications.
RE5R05A_RATIOS = {1: 3.842, 2: 2.353, 3: 1.529, 4: 1.000, 5: 0.839}
LOCKED_GEAR = 5
SELECTOR_NEUTRAL = 0x18
# Frame 0x421 byte 0 codes of the manual positions (defs/analysis/can/JK08A.can.md).
MANUAL_SELECTOR_GEAR = {0x80: 1, 0x88: 2, 0x90: 3, 0x98: 4, 0xA0: 5}
G = 9.80665
TICK_MODULUS = 0x10000

BASE_TABLE_ADDRESS = 0x154A0
BASE_AXIS_ADDRESS = 0x14ABA
BASE_POINTS = 8
BFS_TERM_NUMERATOR_ADDRESS = 0x92AC
BFS_SCALER_ADDRESS = 0x9534
CAN_TORQUE_DIVISOR = 5
CAN_TORQUE_ZERO = 800
CAN_TORQUE_INVALID = 4095
ACTUAL_TORQUE_ID = 0x180

CANDIDATE_SCALE_NM = 0.1
CANDIDATE_SCALES_NM = (0.0625, 0.08, 0.1, 0.125)

FULL_PEDAL_APP1 = 900
MIN_SEGMENT_SECONDS = 1.5
POINT_STEP_SECONDS = 0.1
FIT_HALF_SECONDS = 0.2
COUPLING_RANGE = (0.90, 1.0)
MIN_POINT_RPM = 2500.0
MIN_TIMING_RAW = 15
SHIFT_DROP_RPM_PER_S = -1500.0
SHIFT_FIT_HALF_SECONDS = 0.05
SHIFT_GUARD_SECONDS = (0.5, 0.7)
REMAINDER_MIN_APP1 = 600
REMAINDER_MIN_TIMING_RAW = 20
LOCKED_MIN_SPEED_KMH = 60.0
LOCKED_WINDOW_SECONDS = 1.0
LOCKED_RATIO_TOLERANCE = 0.005
COAST_MIN_SPEED_KMH = 40.0
COAST_MAX_APP1 = 200
COAST_MIN_SECONDS = 5.0
COAST_WINDOW_SECONDS = 1.0
RPM_BANDS = tuple(range(2500, 7500, 500))


@dataclass(frozen=True)
class Vehicle:
    """Vehicle constants of the force balance; none of them is measured here."""

    mass_kg: float = 1700.0
    rotating_mass_kg: float = 50.0
    efficiency: float = 0.89
    engine_inertia: float = 0.18
    turbine_inertia: float = 0.06
    speed_scale: float = 1.0
    rolling_n: float = 180.0
    aero_n_per_m2s2: float = 0.37


NOMINAL = Vehicle()
VEHICLE_BOX = {
    "mass_kg": (1650.0, 1750.0),
    "rotating_mass_kg": (40.0, 60.0),
    "efficiency": (0.85, 0.93),
    "engine_inertia": (0.12, 0.25),
    "turbine_inertia": (0.03, 0.10),
    "speed_scale": (0.965, 1.035),
    "rolling_n": (150.0, 220.0),
    "aero_n_per_m2s2": (0.33, 0.41),
}


@dataclass(frozen=True)
class Sample:
    seconds: float
    run: int
    speed_kmh: float | None
    stock_rpm: float | None
    rpm_raw: int
    app1_raw: int
    timing_raw: int
    torque_raw: int
    bfs_raw: int
    selector: int | None
    actual_word: int | None
    fuel_inhibit_mask: int = 0
    # The snapshot follows a stream pause, so no sample covers the time since
    # the previous one.
    paused: bool = False
    # TRC offset of the snapshot and the latest 0x180 request word.
    offset_s: float | None = None
    request_word: int | None = None


@dataclass(frozen=True)
class Capture:
    path: Path
    sha256: str
    samples: tuple[Sample, ...]


@dataclass(frozen=True)
class BaseTerm:
    """Replay of base term 0xFFFF2408 from the calibration image."""

    axis: tuple[int, ...]
    table: tuple[int, ...]
    bfs_numerator: int
    bfs_scaler: int

    @classmethod
    def from_image(cls, path: Path) -> BaseTerm:
        path = Path(path)
        image = romkit.Image(path.name, str(path), path.read_bytes())
        return cls(
            axis=tuple(image.values(BASE_AXIS_ADDRESS, BASE_POINTS, "uint16")),
            table=tuple(image.values(BASE_TABLE_ADDRESS, BASE_POINTS, "uint16")),
            bfs_numerator=image.values(BFS_TERM_NUMERATOR_ADDRESS, 1, "uint16")[0],
            bfs_scaler=image.values(BFS_SCALER_ADDRESS, 1, "uint16")[0],
        )

    def lookup(self, rpm_raw: int) -> int:
        """Descending-search u16 interpolation with a Q0.16 fraction."""
        axis, table = self.axis, self.table
        if rpm_raw <= axis[0]:
            return table[0]
        if rpm_raw >= axis[-1]:
            return table[-1]
        for index in range(len(axis) - 2, -1, -1):
            low = axis[index]
            if rpm_raw == low:
                return table[index]
            if rpm_raw > low:
                fraction = ((rpm_raw - low) << 16) // (axis[index + 1] - low)
                a, b = table[index], table[index + 1]
                if b < a:
                    return a - ((a - b) * fraction >> 16)
                return a + ((b - a) * fraction >> 16)
        return table[0]

    def value(self, rpm_raw: int, bfs_raw: int) -> int:
        bfs_term = min(0xFFFF, bfs_raw * self.bfs_numerator // self.bfs_scaler)
        return max(0, min(0xFFFF, self.lookup(rpm_raw) - bfs_term))


@dataclass(frozen=True)
class Point:
    capture: str
    segment: int
    seconds: float
    speed_mps: float
    accel: float
    rpm: float
    engine_accel: float
    gear: int
    speed_ratio: float
    gross: float
    base: float
    net: float
    actual_word_torque: float | None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional(value: float | str | None, kind: Callable[[float | str], _T]) -> _T | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return kind(value)


def new_tick_records(
    ticks: Iterable[int | float], times: Sequence[float] | None = None
) -> Iterator[tuple[int, int, int]]:
    """Yield (index, run, unwrapped tick) for each record with a new tick.

    A bridge record repeats the preceding tick. A producer restart opens a new
    run whose tick count starts again; ``times``, the recorded seconds of the
    records, lets can_telemetry.tick_step find a restart past the opening
    window.
    """
    run = 0
    offset = 0
    previous = previous_time = None
    for index, value in enumerate(ticks):
        tick = int(value)
        time = None if times is None else times[index]
        if previous is not None:
            if tick == previous:
                continue
            step = can_telemetry.tick_step(
                previous,
                tick,
                can_telemetry.receive_gap(previous_time, time),
                modulus=TICK_MODULUS,
            )
            if step is can_telemetry.TickStep.RESTART:
                run += 1
                offset = 0
            elif tick < previous:
                offset += TICK_MODULUS
        previous, previous_time = tick, time
        yield index, run, offset + tick


def timed_samples(rows: Iterable[tuple[int, int, float, dict[str, Any]]]) -> tuple[Sample, ...]:
    """Samples of (run, tick, recorded seconds, fields) rows in capture order.

    The tick times the samples of a running stream; a stream pause keeps its
    recorded duration.
    """
    samples: list[Sample] = []
    for run, raw_group in itertools.groupby(rows, key=lambda row: row[0]):
        group = list(raw_group)
        ticks = [tick for _run, tick, _time, _fields in group]
        times = [time for _run, _tick, time, _fields in group]
        pauses = can_telemetry.stream_pauses(ticks, times, BASE_TICK_SECONDS)
        offsets = itertools.accumulate(pauses)
        for (_run, tick, _time, values), pause, offset in zip(group, pauses, offsets, strict=True):
            samples.append(
                Sample(
                    seconds=tick * BASE_TICK_SECONDS + offset,
                    run=run,
                    paused=pause > 0,
                    **values,
                )
            )
    return tuple(samples)


def read_mlg(path: Path) -> Capture:
    recording_ = mlg_relation_audit.read_recording(path)
    columns = recording_.columns
    required = (
        "tick16",
        "elapsed",
        "schema_verified",
        "app1_raw",
        "final_timing_raw",
        "engine_torque_state_raw",
        "bfs_raw",
        "vehicle_speed_kmh",
        "stock_rpm",
        "gear_raw",
        "fuel_inhibit_mask",
    )
    missing = mlg_relation_audit.missing_channels(recording_, required)
    rpm = mlg_relation_audit.engine_speed_counts(recording_)
    if rpm is None:
        missing.append("engine speed")
    if missing or rpm is None:
        raise ValueError(f"{path}: missing channels {', '.join(missing)}")
    rows: list[tuple[int, int, float, dict[str, Any]]] = []
    for index, run, tick in new_tick_records(columns["tick16"], columns["elapsed"]):
        rpm_raw = rpm[index]
        if columns["schema_verified"][index] != 1 or rpm_raw is None:
            continue
        rows.append(
            (
                run,
                tick,
                float(columns["elapsed"][index]),
                {
                    "speed_kmh": _optional(columns["vehicle_speed_kmh"][index], float),
                    "stock_rpm": _optional(columns["stock_rpm"][index], float),
                    "rpm_raw": rpm_raw,
                    "app1_raw": int(columns["app1_raw"][index]),
                    "timing_raw": int(columns["final_timing_raw"][index]),
                    "torque_raw": int(columns["engine_torque_state_raw"][index]),
                    "bfs_raw": int(columns["bfs_raw"][index]),
                    "selector": _optional(columns["gear_raw"][index], int),
                    "actual_word": None,
                    "fuel_inhibit_mask": int(columns["fuel_inhibit_mask"][index]),
                },
            )
        )
    return Capture(Path(path), recording_.sha256, timed_samples(rows))


def actual_torque_word(data: bytes) -> int:
    """0x180 byte 2 and the high nibble of byte 3."""
    return data[2] << 4 | data[3] >> 4


def request_torque_word(data: bytes) -> int:
    """0x180 low nibble of byte 3 and byte 4."""
    return (data[3] & 0x0F) << 8 | data[4]


def word_torque(word: int) -> float:
    """Midpoint of the raw net-torque interval that a 0x180 word encodes."""
    counts = word - CAN_TORQUE_ZERO
    if counts > 0:
        return counts * CAN_TORQUE_DIVISOR + (CAN_TORQUE_DIVISOR - 1) / 2
    if counts < 0:
        return counts * CAN_TORQUE_DIVISOR - (CAN_TORQUE_DIVISOR - 1) / 2
    return 0.0


def read_trc(
    path: Path,
    *,
    profile: str = "tuning",
    can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
    tick_divisor: int = 1,
) -> Capture:
    """Replay a PEAK TRC into snapshots with the latest 0x180 actual-torque word."""
    path = Path(path)
    model = DashboardModel(can_id=can_id, tick_divisor=tick_divisor)
    core_names = ("final_timing_raw", "bfs_raw", "fuel_inhibit_mask")
    rows: list[tuple[int, int, float, dict[str, Any]]] = []
    word = None
    request = None
    pedal_180 = None
    for frame in peak_trc_audit.iter_records(path):
        if isinstance(frame, peak_trc_audit.StatusRecord):
            continue
        if frame.can_id == ACTUAL_TORQUE_ID and not frame.remote and len(frame.data) >= 4:
            word = actual_torque_word(bytes(frame.data))
            request = request_torque_word(bytes(frame.data)) if len(frame.data) >= 5 else None
            if len(frame.data) >= 7:
                pedal_180 = (frame.data[5] << 2) | (frame.data[6] >> 6)
        timestamp = frame.offset_ms / 1000.0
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
        if snapshot is None or not model.schema_verified:
            continue
        if any(name not in model.raw for name in core_names):
            continue
        app1_raw = model.raw.get("app1_raw", model.watch_raw.get("app1_raw", pedal_180))
        torque_raw = model.raw.get(
            "engine_torque_state_raw",
            model.watch_raw.get(
                "engine_torque_state_raw",
                model.raw.get("request_flow_raw"),
            ),
        )
        if app1_raw is None or torque_raw is None:
            continue
        rpm_raw = model.engine_speed_counts
        if rpm_raw is None:
            continue
        rows.append(
            (
                snapshot.run,
                snapshot.unwrapped_tick,
                timestamp,
                {
                    "speed_kmh": model.vehicle_speed_kmh,
                    "stock_rpm": model.stock_rpm,
                    "rpm_raw": rpm_raw,
                    "app1_raw": int(app1_raw),
                    "timing_raw": int(model.raw["final_timing_raw"]),
                    "torque_raw": int(torque_raw),
                    "bfs_raw": int(model.raw["bfs_raw"]),
                    "selector": model.gear_raw,
                    "actual_word": word,
                    "fuel_inhibit_mask": int(model.raw["fuel_inhibit_mask"]),
                    "offset_s": timestamp,
                    "request_word": request,
                },
            )
        )
    if not rows:
        raise ValueError(f"{path}: no verified snapshot of telemetry profile {profile!r}")
    return Capture(path, sha256_file(path), timed_samples(rows))


def read_capture(path: Path) -> Capture:
    if Path(path).suffix.lower() == ".trc":
        return read_trc(path)
    return read_mlg(path)


def line_fit(
    ts: Sequence[float],
    xs: Sequence[float],
    center: float,
    half: float,
    minimum: int = 5,
) -> tuple[float, float] | None:
    """Least-squares line over |t - center| <= half: (value at center, slope)."""
    pairs = [(t, x) for t, x in zip(ts, xs, strict=True) if abs(t - center) <= half]
    if len(pairs) < minimum:
        return None
    mean_t = sum(t for t, _ in pairs) / len(pairs)
    mean_x = sum(x for _, x in pairs) / len(pairs)
    sxx = sum((t - mean_t) ** 2 for t, _ in pairs)
    if sxx == 0:
        return None
    slope = sum((t - mean_t) * (x - mean_x) for t, x in pairs) / sxx
    return mean_x + slope * (center - mean_t), slope


def gear_speed_ratios(
    locked_rpm_per_kmh: float,
    ratios: Mapping[int, float] = RE5R05A_RATIOS,
    locked_gear: int = LOCKED_GEAR,
) -> dict[int, float]:
    """Engine RPM per CAN km/h of a coupled turbine in every gear."""
    return {
        gear: locked_rpm_per_kmh * ratio / ratios[locked_gear] for gear, ratio in ratios.items()
    }


def engine_rad_per_metre(rpm_per_kmh: float) -> float:
    return rpm_per_kmh * 3.6 * 2 * math.pi / 60


def classify_gear(
    speed_kmh: float | None,
    rpm: float,
    rpm_per_kmh: Mapping[int, float],
    coupling: tuple[float, float] = COUPLING_RANGE,
) -> tuple[int, float] | None:
    """Return (gear, turbine/engine speed ratio) inside the coupling range, or None."""
    if speed_kmh is None or rpm <= 0:
        return None
    for gear, ratio in rpm_per_kmh.items():
        speed_ratio = ratio * speed_kmh / rpm
        if coupling[0] <= speed_ratio <= coupling[1]:
            return gear, speed_ratio
    return None


def runs(flags: Sequence[bool]) -> list[tuple[int, int]]:
    """Maximal half-open index runs where the flag is set."""
    result: list[tuple[int, int]] = []
    start = None
    for index, flag in enumerate(flags):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            result.append((start, index))
            start = None
    if start is not None:
        result.append((start, len(flags)))
    return result


def stream_runs(samples: Sequence[Sample], flags: Sequence[bool]) -> list[tuple[int, int]]:
    """Maximal half-open index runs where the flag is set and the stream did not pause."""
    result: list[tuple[int, int]] = []
    for run_start, stop in runs(flags):
        start = run_start
        for index in range(run_start + 1, stop):
            if samples[index].paused:
                result.append((start, index))
                start = index
        result.append((start, stop))
    return result


def run_samples(capture: Capture) -> list[list[Sample]]:
    by_run: dict[int, list[Sample]] = {}
    for sample in capture.samples:
        by_run.setdefault(sample.run, []).append(sample)
    return [by_run[run] for run in sorted(by_run)]


def full_pedal_segments(
    samples: Sequence[Sample],
    app1_min: int = FULL_PEDAL_APP1,
    min_seconds: float = MIN_SEGMENT_SECONDS,
) -> list[tuple[float, float]]:
    """(start, end) seconds of full-pedal intervals of one producer run."""
    result: list[tuple[float, float]] = []
    for start, stop in stream_runs(samples, [s.app1_raw >= app1_min for s in samples]):
        first, last = samples[start].seconds, samples[stop - 1].seconds
        if last - first >= min_seconds:
            result.append((first, last))
    return result


def locked_ratio(
    samples: Sequence[Sample],
    *,
    min_speed: float = LOCKED_MIN_SPEED_KMH,
    window: float = LOCKED_WINDOW_SECONDS,
    tolerance: float = LOCKED_RATIO_TOLERANCE,
) -> dict[str, int | float] | None:
    """Median stock RPM per CAN km/h over steady converter-locked windows.

    A window qualifies when every sample carries speed and stock RPM, the speed
    stays at or above min_speed, and every sample ratio lies within the
    relative tolerance of the window median.
    """
    usable = [
        (s.seconds, s.speed_kmh, s.stock_rpm)
        for s in samples
        if s.speed_kmh is not None
        and s.speed_kmh != 0.0
        and s.stock_rpm is not None
        and s.stock_rpm != 0.0
    ]
    if not usable:
        return None
    ratios: list[list[tuple[float, float, float]]] = []
    start = usable[0][0]
    block: list[tuple[float, float, float]] = []
    for item in usable:
        if item[0] - start >= window:
            ratios.append(block)
            block = []
            start = item[0]
        block.append(item)
    ratios.append(block)
    medians: list[float] = []
    for block in ratios:
        if len(block) < 10 or any(speed < min_speed for _, speed, _ in block):
            continue
        values = [rpm / speed for _, speed, rpm in block]
        centre = statistics.median(values)
        if all(abs(v / centre - 1) <= tolerance for v in values):
            medians.append(centre)
    if not medians:
        return None
    return {
        "window_count": len(medians),
        "median": statistics.median(medians),
        "stdev": statistics.pstdev(medians),
        "minimum": min(medians),
        "maximum": max(medians),
    }
