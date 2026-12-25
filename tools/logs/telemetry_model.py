"""Pure live-data model, derived math channels, and v3 demo generator."""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.logs import can_telemetry, can_telemetry_schema
from tools.logs import telemetry_def as stock
from tools.logs.acceleration import AccelerationTimer
from tools.logs.selected_map import MAP_COUNT, MapTracker
from tools.logs.telemetry_model_demo import DemoGenerator
from tools.logs.telemetry_model_records import _DashboardRecordsMixin
from tools.logs.telemetry_model_support import (
    _INJECTION_KEYS,
    _STOCK_FIELD_KEYS,
    ASCD_BUTTON_CODES,
    ASCD_BUTTON_ID,
    BASE_TICK_SECONDS,
    CMD_ERROR_LABELS,
    CODE_DISPLAYS,
    DASHBOARD_STATE_CODES,
    DASHBOARD_STATE_ID,
    DEFAULT_BITRATE,
    DERIVED_KEYS,
    DERIVED_SPECS,
    FRAME_CLOCK_TOLERANCE_SECONDS,
    FUEL_INHIBIT_ALL,
    GRAVITY_M_S2,
    HIGH_DETONATION_MASK,
    KNOCK_MARGIN_FIELDS,
    KNOCK_MARGIN_FIELDS_SET,
    KNOCK_MARGIN_IDLE,
    OBSERVED_IDS,
    PRND_CODES,
    PRND_ID,
    RATE_WINDOW_SECONDS,
    RPM_PER_COUNT,
    STOCK_RPM_ID,
    STOICH_AFR,
    TCM_GEAR_ID,
    TCM_GEARS,
    VEHICLE_SPEED_ID,
    DriveObserver,
    FrameClock,
    FrameRecord,
    LiveStats,
    SnapshotRecord,
    _finite,
    _packed_display,
    _set_bits,
    _spelled,
    _trim_window,
    _window_rate,
    field_display,
    format_cmd_status,
    format_watch_state,
    inhibited_cylinders,
    knock_channels,
    knock_surface_mode,
    rpm_counts,
    speed_counts,
)
from tools.logs.telemetry_model_values import _DashboardValuesMixin

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

DEFAULT_CAN_ID = can_telemetry_schema.MAX_BASE_CAN_ID

__all__ = [
    "ASCD_BUTTON_CODES",
    "ASCD_BUTTON_ID",
    "BASE_TICK_SECONDS",
    "CMD_ERROR_LABELS",
    "CODE_DISPLAYS",
    "DASHBOARD_STATE_CODES",
    "DASHBOARD_STATE_ID",
    "DEFAULT_BITRATE",
    "DEFAULT_CAN_ID",
    "DERIVED_KEYS",
    "DERIVED_SPECS",
    "FRAME_CLOCK_TOLERANCE_SECONDS",
    "FUEL_INHIBIT_ALL",
    "GRAVITY_M_S2",
    "HIGH_DETONATION_MASK",
    "KNOCK_MARGIN_FIELDS",
    "KNOCK_MARGIN_FIELDS_SET",
    "KNOCK_MARGIN_IDLE",
    "MAP_COUNT",
    "OBSERVED_IDS",
    "PRND_CODES",
    "PRND_ID",
    "RATE_WINDOW_SECONDS",
    "RPM_PER_COUNT",
    "STOCK_RPM_ID",
    "STOICH_AFR",
    "TCM_GEARS",
    "TCM_GEAR_ID",
    "VEHICLE_SPEED_ID",
    "_INJECTION_KEYS",
    "_STOCK_FIELD_KEYS",
    "AccelerationTimer",
    "DashboardModel",
    "DemoGenerator",
    "DriveObserver",
    "FrameClock",
    "FrameRecord",
    "LiveStats",
    "MapTracker",
    "SnapshotRecord",
    "_finite",
    "_packed_display",
    "_set_bits",
    "_spelled",
    "_trim_window",
    "_window_rate",
    "can_telemetry_schema",
    "field_display",
    "format_cmd_status",
    "format_watch_state",
    "inhibited_cylinders",
    "knock_channels",
    "knock_surface_mode",
    "rpm_counts",
    "speed_counts",
]


class DashboardModel(_DashboardValuesMixin, _DashboardRecordsMixin):
    """Retain latest Multi-ID core fields, Dynamic Watch slots, stock bus, and derived math."""

    def __init__(
        self,
        can_id: int = DEFAULT_CAN_ID,
        tick_divisor: int = 1,
        schema_path: Path | str = can_telemetry.DEFAULT_SCHEMA,
        timer_ranges: Sequence[tuple[float, float]] | None = None,
        watch_session: can_telemetry.WatchSession | None = None,
    ) -> None:
        if type(tick_divisor) is not int or not 1 <= tick_divisor <= 0xFF:
            raise ValueError("tick_divisor must be in 1..255")
        self.can_id = can_id
        self.tick_divisor = tick_divisor
        self.schema_path = Path(schema_path)
        self.decoder = can_telemetry.Decoder(can_id, self.schema_path, watch_session=watch_session)
        self._init_telemetry_state()
        self._init_context_state(can_id, timer_ranges)
        self._init_schema_displays()
        self._snapshot_times: deque[float] = deque()
        self._telemetry_frame_times: deque[float] = deque()
        if watch_session is not None:
            self.set_watch_session(watch_session)

    def _init_telemetry_state(self) -> None:
        self.raw: dict[str, int] = {}
        self.engineering: dict[str, object] = {}
        self.updated_at: dict[str, float] = {}
        self.watch_raw: dict[str, int] = {}
        self.watch_engineering: dict[str, object] = {}
        self.watch_updated_at: dict[str, float] = {}
        self.external_values: dict[str, float] = {}
        self.external_updated_at: dict[str, float] = {}
        self.protocol_values: dict[str, float] = {}
        self.protocol_updated_at: dict[str, float] = {}
        self.logparam_values: dict[str, float] = {}
        self._watch_calibrations: dict[str, can_telemetry.Calibration] = {}
        self._numeric_cache: dict[str, float] | None = None
        self.schema_verified = False
        self.protocol_version: int | None = None
        self.schema_crc16: int | None = None
        self.watch_state: int | None = None
        self.cmd_status: int | None = None
        self.last_tick: int | None = None
        self.last_run: int | None = None
        self.last_snapshot_monotonic: float | None = None
        self.missed_snapshots = 0
        self.unexpected_tick_steps = 0
        self.error_frames = 0

    def _init_context_state(
        self,
        can_id: int,
        timer_ranges: Sequence[tuple[float, float]] | None,
    ) -> None:
        self.stock_rpm: float | None = None
        self.vehicle_speed_raw: int | None = None
        self.vehicle_speed_kmh: float | None = None
        self.gear = "?"
        self.gear_raw: int | None = None
        self.tcm_gear: int | None = None
        for field in stock.STOCK_FIELDS:
            setattr(self, field.key, None)
        self.ascd_button = "?"
        self.ascd_button_raw: int | None = None
        self.dashboard_state = "?"
        self.dashboard_state_raw: int | None = None
        self.gps_lat: float | None = None
        self.gps_lon: float | None = None
        self.gps_status = "not observed on primary CAN"
        self.longitudinal_g: float | None = None
        self._last_speed_sample: tuple[float, float] | None = None
        self.drive = DriveObserver(can_id, timer_ranges=timer_ranges)
        self.clock: FrameClock | None = None
        self.recorded_groups = 0
        self._recorded_selected_map: int | None = None
        self._record_seq8: int | None = None
        self._record_time: float | None = None
        self._record_run = 0
        self._record_unwrapped: int | None = None

    def _init_schema_displays(self) -> None:
        fields = can_telemetry.schema_fields(self.decoder.schema)
        self._field_names: tuple[str, ...] = tuple(field["name"] for field in fields)
        self._csv_meta_keys: frozenset[str] = frozenset(
            set(_STOCK_FIELD_KEYS)
            | {
                "seq8",
                "schema_verified",
                "date",
                "elapsed",
                "stock_rpm",
                "rpm",
                "coolant",
                "coolant_551_c",
                "selected_map",
                "vehicle_speed_kmh",
                "gear_raw",
                "tcm_gear",
                "ascd_button_raw",
                "dashboard_state_raw",
            }
        )
        self._known_stock_or_meta: frozenset[str] = self._csv_meta_keys | frozenset(
            self._field_names
        )
        self._displays: dict[str, tuple[str, Callable[[int], Any]]] = {}
        self._displays_by_raw: dict[str, tuple[str, Callable[[int], Any]]] = {}
        self._raw_keys: dict[str, str] = {}
        for field in fields:
            name = field["name"]
            key = can_telemetry.engineering_key(name)
            display = field_display(field, self.decoder.calibrations.get(name))
            if display is None:
                self._raw_keys[key] = name
            else:
                self._displays[key] = (name, display)
                self._displays_by_raw[name] = (key, display)

    @property
    def watch_session(self) -> can_telemetry.WatchSession | None:
        return self.decoder.watch_session

    def set_watch_session(self, session: can_telemetry.WatchSession | None) -> None:
        self.decoder.watch_session = session
        self.watch_raw.clear()
        self.watch_engineering.clear()
        self.watch_updated_at.clear()
        self._watch_calibrations.clear()
        if session is not None:
            self._watch_calibrations = can_telemetry.watch_calibrations(session)
        self._numeric_cache = None

    def is_telemetry_id(self, can_id: int) -> bool:
        return bool(self.can_id <= can_id <= self.can_id + int(self.decoder.watch_offset))

    def _update_longitudinal_g(self, event_time: float | None, speed_kmh: float) -> None:
        if event_time is None or not _finite(event_time):
            return
        prev = self._last_speed_sample
        self._last_speed_sample = (event_time, speed_kmh)
        if prev is None:
            return
        dt = event_time - prev[0]
        if not 0.005 <= dt <= 0.5:
            return
        dv_m_s = (speed_kmh - prev[1]) / 3.6
        raw_g = (dv_m_s / dt) / GRAVITY_M_S2
        if abs(raw_g) > 3.0:
            return
        if self.longitudinal_g is None:
            self.longitudinal_g = raw_g
        else:
            self.longitudinal_g = 0.7 * self.longitudinal_g + 0.3 * raw_g

    def process_frame(
        self,
        frame: FrameRecord,
        now: float | None = None,
    ) -> can_telemetry.Snapshot | None:
        """Consume a source-neutral frame and return a completed snapshot."""
        if not isinstance(frame, FrameRecord):
            raise TypeError("frame must be FrameRecord")
        if now is None:
            now = (
                frame.received_monotonic
                if frame.received_monotonic is not None
                else time.monotonic()
            )
        if frame.is_error_frame:
            self.error_frames += 1
            return None
        if frame.is_extended_id or frame.is_remote_frame:
            return None

        self._numeric_cache = None
        can_id = frame.arbitration_id
        data = frame.data if type(frame.data) is bytes else bytes(frame.data)
        event_time = self._event_time(frame, now)
        if event_time is not None:
            self.drive.frame(event_time, can_id, data)
        is_telem = self.is_telemetry_id(can_id)
        if not is_telem:
            self._decode_stock_context_raw(can_id, data, event_time=event_time)
            return None
        self._telemetry_frame_times.append(now)
        _trim_window(self._telemetry_frame_times, now)
        snapshot = self.decoder.feed(
            can_id,
            data,
            frame.timestamp,
        )
        if snapshot is None:
            if self.schema_verified and not self.decoder.schema_verified:
                self._clear_telemetry()
            self.schema_verified = self.decoder.schema_verified
            return None
        self._accept_snapshot(snapshot, now)
        return snapshot

    def process_frame_raw(
        self,
        can_id: int,
        data: bytes,
        timestamp: float,
        is_error: bool,  # noqa: FBT001
        now: float,
    ) -> can_telemetry.Snapshot | None:
        """Fast allocation-free frame ingestion for bulk TRC replay analysis."""
        if is_error:
            self.error_frames += 1
            return None
        self._numeric_cache = None
        self.drive.frame(timestamp, can_id, data)
        if not self.is_telemetry_id(can_id):
            self._decode_stock_context_raw(can_id, data, event_time=timestamp)
            return None
        self._telemetry_frame_times.append(now)
        _trim_window(self._telemetry_frame_times, now)
        snapshot = self.decoder.feed(can_id, data, timestamp)
        if snapshot is None:
            if self.schema_verified and not self.decoder.schema_verified:
                self._clear_telemetry()
            self.schema_verified = self.decoder.schema_verified
            return None
        self._accept_snapshot(snapshot, now)
        return snapshot

    def _event_time(self, frame: FrameRecord, now: float) -> float | None:
        if self.clock is not None:
            return self.clock.elapsed(frame, now)
        return frame.timestamp if _finite(frame.timestamp) else now

    def _update_snapshot_counters(self, snapshot: can_telemetry.Snapshot, now: float) -> None:
        if snapshot.run != self.last_run or snapshot.schema_verified != self.schema_verified:
            self._clear_telemetry()
        if self.last_run is not None and snapshot.run != self.last_run:
            self.last_tick = None
        self.last_run = snapshot.run
        if self.last_tick is not None:
            delta = snapshot.unwrapped_tick - self.last_tick
            if delta % self.tick_divisor:
                self.unexpected_tick_steps += 1
            if delta > self.tick_divisor:
                self.missed_snapshots += max(0, delta // self.tick_divisor - 1)
        self.last_tick = snapshot.unwrapped_tick
        self.last_snapshot_monotonic = now
        self._snapshot_times.append(now)
        _trim_window(self._snapshot_times, now)
        self.schema_verified = snapshot.schema_verified

    def _update_snapshot_metadata(self, snap_fields: Mapping[str, int]) -> None:
        if "protocol_version" in snap_fields:
            self.protocol_version = snap_fields["protocol_version"]
        if "schema_crc16" in snap_fields:
            self.schema_crc16 = snap_fields["schema_crc16"]
        if "watch_state" in snap_fields:
            prev_ws = self.watch_state
            self.watch_state = snap_fields["watch_state"]
            if prev_ws is not None and (prev_ws & 0x3F) != (self.watch_state & 0x3F):
                self.watch_raw.clear()
                self.watch_engineering.clear()
                self.watch_updated_at.clear()
        if "cmd_status" in snap_fields:
            self.cmd_status = snap_fields["cmd_status"]

    def _store_snapshot_fields(self, snapshot: can_telemetry.Snapshot, now: float) -> None:
        knock_set = KNOCK_MARGIN_FIELDS_SET
        idle = KNOCK_MARGIN_IDLE
        raw = self.raw
        updated_at = self.updated_at
        if self.schema_verified:
            eng = self.engineering
            displays_by_raw = self._displays_by_raw
            for name, value in snapshot.fields.items():
                if name in knock_set and value == idle:
                    continue
                prev = raw.get(name)
                raw[name] = value
                updated_at[name] = now
                entry = displays_by_raw.get(name)
                if entry is not None and (prev != value or entry[0] not in eng):
                    eng[entry[0]] = entry[1](value)
            for name, value in snapshot.watch_fields.items():
                self.watch_raw[name] = value
                self.watch_updated_at[name] = now
                cal = self._watch_calibrations.get(name)
                self.watch_engineering[name] = cal.apply(value) if cal is not None else value
            return
        for name, value in snapshot.fields.items():
            if name in knock_set and value == idle:
                continue
            raw[name] = value
            updated_at[name] = now

    def _accept_snapshot(self, snapshot: can_telemetry.Snapshot, now: float) -> None:
        self._update_snapshot_counters(snapshot, now)
        self._update_snapshot_metadata(snapshot.fields)
        self._store_snapshot_fields(snapshot, now)

    def _clear_telemetry(self) -> None:
        self.raw.clear()
        self.engineering.clear()
        self.updated_at.clear()
        self.watch_raw.clear()
        self.watch_engineering.clear()
        self.watch_updated_at.clear()
        self.protocol_version = None
        self.schema_crc16 = None
        self.watch_state = None
        self.cmd_status = None
        self._numeric_cache = None

    @property
    def watch_active_generation(self) -> int | None:
        if not self.schema_verified or self.watch_state is None:
            return None
        return self.watch_state & 0x3F

    @property
    def watch_active_groups(self) -> int:
        gen = self.watch_active_generation
        if gen is None or gen == 0 or self.watch_state is None:
            return 0
        return ((self.watch_state >> 6) & 0x03) + 1

    @property
    def cmd_last_error(self) -> int | None:
        if not self.schema_verified or self.cmd_status is None:
            return None
        return self.cmd_status & 0x0F

    @property
    def cmd_reject_count(self) -> int | None:
        if not self.schema_verified or self.cmd_status is None:
            return None
        return (self.cmd_status >> 4) & 0x0F

    def _set_gear(self, code: int) -> None:
        self.gear_raw = code
        self.gear = "TRANSITION" if code == 0 else PRND_CODES.get(code, f"0x{code:02X}")

    def _set_tcm_gear(self, code: int) -> None:
        current = code & 0x0F
        self.tcm_gear = current if current in TCM_GEARS else None

    def _set_ascd_button(self, code: int) -> None:
        self.ascd_button_raw = code
        self.ascd_button = ASCD_BUTTON_CODES.get(code, f"0x{code:02X}")

    def _set_dashboard_state(self, code: int) -> None:
        self.dashboard_state_raw = code
        self.dashboard_state = DASHBOARD_STATE_CODES.get(code, f"0x{code:02X}")

    def stats(self, now: float | None = None) -> LiveStats:
        now = time.monotonic() if now is None else now
        snapshot_hz = _window_rate(self._snapshot_times, now)
        frame_hz = _window_rate(self._telemetry_frame_times, now)
        age = None
        if self.last_snapshot_monotonic is not None:
            age = max(0.0, now - self.last_snapshot_monotonic)
        return LiveStats(
            snapshot_hz=snapshot_hz,
            telemetry_frame_hz=frame_hz,
            completed_groups=(self.decoder.completed_groups + self.recorded_groups),
            missed_snapshots=self.missed_snapshots,
            unexpected_tick_steps=self.unexpected_tick_steps,
            producer_restarts=(self.decoder.producer_restarts + self._record_run),
            incomplete_groups=self.decoder.incomplete_groups,
            malformed_frames=self.decoder.malformed_frames,
            schema_mismatches=self.decoder.schema_mismatches,
            error_frames=self.error_frames,
            last_snapshot_age=age,
        )

    def field_age(self, name: str, now: float | None = None) -> float | None:
        now = time.monotonic() if now is None else now
        updated = self.updated_at.get(name)
        if updated is None:
            updated = self.watch_updated_at.get(name)
        if updated is None:
            updated = self.external_updated_at.get(name)
        if updated is None:
            updated = self.protocol_updated_at.get(name)
        return None if updated is None else max(0.0, now - updated)
