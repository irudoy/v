"""Constants, display helpers, frame clock, and drive observer for ``telemetry_model``."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeGuard

from tools.logs import can_telemetry, can_telemetry_schema
from tools.logs import telemetry_def as stock
from tools.logs.acceleration import AccelerationTimer
from tools.logs.selected_map import MapTracker

if TYPE_CHECKING:
    from collections import deque
    from collections.abc import Callable, Mapping, Sequence

TCM_GEAR_ID = 0x174
STOCK_RPM_ID = 0x180
ASCD_BUTTON_ID = 0x239
VEHICLE_SPEED_ID = 0x280
PRND_ID = 0x421
DASHBOARD_STATE_ID = 0x551
DEFAULT_BITRATE = 500_000
BASE_TICK_SECONDS = can_telemetry.TICK_SECONDS
OBSERVED_IDS = tuple(
    dict.fromkeys(
        (
            *stock.STOCK_IDS,
            TCM_GEAR_ID,
            STOCK_RPM_ID,
            ASCD_BUTTON_ID,
            VEHICLE_SPEED_ID,
            PRND_ID,
            DASHBOARD_STATE_ID,
        )
    )
)

PRND_CODES = {
    0x08: "P",
    0x10: "R",
    0x18: "N",
    0x20: "D",
    0x28: "DS",
    0x80: "M1",
    0x88: "M2",
    0x90: "M3",
    0x98: "M4",
    0xA0: "M5",
}
TCM_GEARS = range(1, 8)
ASCD_BUTTON_CODES = {
    0x20: "RELEASE",
    0x10: "RES",
    0x08: "SET",
    0x02: "CANCEL",
    0x01: "MAIN",
}
DASHBOARD_STATE_CODES = {
    0x02: "STOCK",
    0x42: "ASCD STATE 4",
    0x52: "ASCD STATE 5",
    0x62: "ASCD STATE 6",
    0x72: "ASCD STATE 7",
}

KNOCK_MARGIN_IDLE = 0x7FFF
KNOCK_MARGIN_FIELDS = (
    "knock_margin_min_ch1_raw",
    "knock_margin_min_ch2_raw",
    "knock_margin_min_ch4_raw",
    "knock_margin_min_ch6_raw",
)
KNOCK_MARGIN_FIELDS_SET = frozenset(KNOCK_MARGIN_FIELDS)
_INJECTION_KEYS = ("injection_0", "injection_1")
_STOCK_FIELD_KEYS = tuple(field.key for field in stock.STOCK_FIELDS)
HIGH_DETONATION_MASK = 0x40
FUEL_INHIBIT_ALL = 0x3F
STOICH_AFR = 14.7
GRAVITY_M_S2 = 9.80665

CMD_ERROR_LABELS = {
    0: "OK",
    1: "CRC error",
    2: "Unknown opcode",
    3: "Bad argument",
    4: "Bad watch slot",
    5: "Bad watch commit",
}

DERIVED_SPECS = (
    ("injection_average_ms", "Injection pulse avg", "ms", 2, "Injection"),
    ("target_afr", "Target AFR", "AFR", 2, "Air and fuel"),
    ("lambda_error_b1_pct", "Lambda error B1", "%", 1, "Air and fuel"),
    ("lambda_error_b2_pct", "Lambda error B2", "%", 1, "Air and fuel"),
    ("total_fuel_trim_b1_pct", "Total fuel trim B1", "%", 1, "Fuel trims"),
    ("total_fuel_trim_b2_pct", "Total fuel trim B2", "%", 1, "Fuel trims"),
    ("idc_b1_pct", "Injector duty B1", "%", 1, "Injection"),
    ("idc_b2_pct", "Injector duty B2", "%", 1, "Injection"),
    ("rear_wheel_slip_pct", "Rear wheel slip", "%", 1, "Vehicle dynamics"),
    ("longitudinal_g", "Longitudinal G", "g", 3, "Vehicle dynamics"),
)
DERIVED_KEYS = frozenset(spec[0] for spec in DERIVED_SPECS)


def _set_bits(mask: int) -> str:
    return " ".join(str(bit + 1) for bit in range(8) if mask >> bit & 1)


def inhibited_cylinders(mask: int) -> str:
    """Name the cylinders a fuel inhibit mask cuts; bit k is cylinder k + 1."""
    if mask == 0:
        return "none"
    if mask == FUEL_INHIBIT_ALL:
        return "all"
    return f"cyl {_set_bits(mask)}"


def knock_channels(mask: int) -> str:
    """Name the knock channels a latched mask holds; bit c - 1 is channel c."""
    return "none" if mask == 0 else f"ch {_set_bits(mask)}"


def knock_surface_mode(state: int) -> str:
    """Name the ignition surface a knock surface state selects."""
    return "HIGH DETONATION" if state & HIGH_DETONATION_MASK else "HIGH OCTANE"


def format_watch_state(value: int) -> str:
    gen = value & 0x3F
    if gen == 0:
        return "OFF"
    groups = ((value >> 6) & 0x03) + 1
    return f"gen {gen} ({groups} grp)"


def format_cmd_status(value: int) -> str:
    err = value & 0x0F
    rej = (value >> 4) & 0x0F
    name = CMD_ERROR_LABELS.get(err, f"err {err}")
    return f"{name} (rej {rej})" if rej else name


CODE_DISPLAYS: dict[str, Callable[[int], str]] = {
    "fuel_inhibit_mask": inhibited_cylinders,
    "knock_channel_mask_latched": knock_channels,
    "knock_surface_state": knock_surface_mode,
    "watch_state": format_watch_state,
    "cmd_status": format_cmd_status,
}


def _spelled(name: str) -> str:
    return name.replace("_", " ")


def _packed_display(field: Mapping[str, Any]) -> Callable[[int], str]:
    packed = field["field"]
    mask = (1 << (packed["high"] - packed["low"] + 1)) - 1
    bits = tuple((entry["bit"], _spelled(entry["name"])) for entry in field["bits"])
    if "values" in packed:
        names = {entry["value"]: _spelled(entry["name"]) for entry in packed["values"]}

        def value_text(value: int) -> str:
            return names.get(value, f"0x{value:02X}")
    else:
        conversion = packed["conversion"]
        digits = field.get("dashboard", {}).get("digits", 0)
        unit = can_telemetry.DISPLAY_UNITS.get(packed.get("unit", ""), packed.get("unit", ""))

        def value_text(value: int) -> str:
            number = value * conversion["factor"] + conversion["offset"]
            return f"{number:.{digits}f}" + (f" {unit}" if unit else "")

    return lambda raw: ", ".join(
        (
            value_text(raw >> packed["low"] & mask),
            *(name for bit, name in bits if raw >> bit & 1),
        )
    )


def field_display(
    field: Mapping[str, Any],
    calibration: can_telemetry.Calibration | None = None,
) -> Callable[[int], Any] | None:
    """Return the function from raw value to display value, or None if shown raw."""
    if field["name"] in CODE_DISPLAYS:
        return CODE_DISPLAYS[field["name"]]
    if calibration is not None:
        return calibration.apply
    if "field" in field:
        return _packed_display(field)
    if "values" in field:
        names = {entry["value"]: _spelled(entry["name"]) for entry in field["values"]}
        return lambda code: names.get(code, f"0x{code:02X}")
    if "bits" in field:
        bits = tuple((entry["bit"], _spelled(entry["name"])) for entry in field["bits"])
        return lambda mask: ", ".join(name for bit, name in bits if mask >> bit & 1) or "none"
    return None


@dataclass(frozen=True, slots=True)
class FrameRecord:
    arbitration_id: int
    data: bytes
    timestamp: float | None = None
    received_monotonic: float | None = None
    is_extended_id: bool = False
    is_remote_frame: bool = False
    is_error_frame: bool = False
    dlc: int | None = None
    recording_started: float | None = None
    recording_elapsed: float | None = None


@dataclass(frozen=True)
class SnapshotRecord:
    """One snapshot of a dashboard MLG or CSV recording."""

    timestamp: float
    values: dict[str, Any]
    received_monotonic: float | None = None
    logparam_values: dict[str, float] | None = None
    decoded: bool = False


FRAME_CLOCK_TOLERANCE_SECONDS = 1.0


def _finite(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and math.isfinite(value)


def _as_finite_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def speed_counts(stock_rpm: float | None) -> int | None:
    rpm = _as_finite_float(stock_rpm)
    if rpm is None:
        return None
    return round(rpm * 8) // 25


RPM_PER_COUNT = 12.5


def rpm_counts(stock_rpm: float | None) -> int | None:
    counts = speed_counts(stock_rpm)
    return None if counts is None else counts >> 2


class FrameClock:
    """Elapsed seconds of one source session, measured on the frame clock."""

    def __init__(self, started: float) -> None:
        self.started = started
        self.source_clock = False
        self._source_time: float | None = None
        self._host_time: float | None = None
        self._elapsed = 0.0

    def elapsed(self, frame: FrameRecord, fallback: float | None) -> float | None:
        host_time = _as_finite_float(frame.received_monotonic)
        if host_time is None:
            host_time = _as_finite_float(fallback)
        started = _as_finite_float(self.started)
        if started is None or host_time is None or host_time < started:
            return None
        raw_source = _as_finite_float(frame.timestamp)
        source_time = raw_source if raw_source is not None and raw_source >= 0.0 else None
        if (
            self._host_time is not None
            and self.source_clock
            and self._source_time is not None
            and self._source_time > 0.0
            and source_time == 0.0
            and getattr(frame, "is_error_frame", False)
        ):
            host_step = max(host_time - self._host_time, 0.0)
            self._host_time = host_time
            self._elapsed += host_step
            return self._elapsed
        if self._host_time is None:
            self.source_clock = source_time is not None
            self._source_time = source_time
            self._host_time = host_time
            self._elapsed = host_time - started
            return self._elapsed
        host_step = max(host_time - self._host_time, 0.0)
        source_step = (
            source_time - self._source_time
            if self.source_clock and source_time is not None and self._source_time is not None
            else None
        )
        if source_step is None:
            step = host_step
        elif 0.0 <= source_step <= host_step + FRAME_CLOCK_TOLERANCE_SECONDS:
            step = source_step
        elif -0.005 <= source_step < 0.0:
            step = 0.0
            source_time = self._source_time
        else:
            self.source_clock = False
            step = host_step
        self._source_time = source_time
        self._host_time = host_time
        self._elapsed += step
        return self._elapsed


class DriveObserver:
    """Feed the selected-map tracker and the acceleration timer."""

    def __init__(
        self,
        can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
        timer_ranges: Sequence[tuple[float, float]] | None = None,
    ) -> None:
        self.can_id = can_id
        self.map = MapTracker()
        self.acceleration = AccelerationTimer(timer_ranges)

    def clone(self) -> DriveObserver:
        """Return a fast copy of map tracker and acceleration timers for replay checkpoints."""
        copy_obj = DriveObserver.__new__(DriveObserver)
        copy_obj.can_id = self.can_id
        copy_obj.map = self.map.clone()
        copy_obj.acceleration = self.acceleration.clone()
        return copy_obj

    def frame(self, time: float, can_id: int, data: bytes) -> None:
        self.map.activity(time)
        if can_id == self.can_id and len(data) == 8:
            self.map.tick(time, data[0])
        elif can_id == VEHICLE_SPEED_ID and len(data) >= 6:
            self.acceleration.speed(time, int.from_bytes(data[4:6], "big") / 100.0)
        elif can_id == ASCD_BUTTON_ID and len(data) >= 4:
            self.map.button(time, data[3])
        elif can_id == DASHBOARD_STATE_ID and len(data) >= 6:
            self.map.dashboard(time, data[5])

    def record(self, time: float, values: Mapping[str, Any]) -> None:
        self.map.activity(time)
        seq = values.get("seq8")
        if _finite(seq):
            self.map.tick(time, int(seq))
        speed = values.get("vehicle_speed_kmh")
        if _finite(speed):
            self.acceleration.speed(time, float(speed))
        button = values.get("ascd_button_raw")
        if _finite(button):
            self.map.button(time, int(button))
        dashboard = values.get("dashboard_state_raw")
        if _finite(dashboard):
            self.map.dashboard(time, int(dashboard))


@dataclass(frozen=True)
class LiveStats:
    snapshot_hz: float
    telemetry_frame_hz: float
    completed_groups: int
    missed_snapshots: int
    unexpected_tick_steps: int
    producer_restarts: int
    incomplete_groups: int
    malformed_frames: int
    schema_mismatches: int
    error_frames: int
    last_snapshot_age: float | None


RATE_WINDOW_SECONDS = 2.0


def _trim_window(samples: deque[float], now: float, window: float = RATE_WINDOW_SECONDS) -> None:
    while samples and now - samples[0] > window:
        samples.popleft()


def _window_rate(samples: deque[float], now: float, window: float = RATE_WINDOW_SECONDS) -> float:
    _trim_window(samples, now, window)
    if len(samples) < 2:
        return 0.0
    elapsed = samples[-1] - samples[0]
    return (len(samples) - 1) / elapsed if elapsed > 0 else 0.0
