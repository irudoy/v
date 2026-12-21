"""Record-replay and stock-context ingestion mixin for ``DashboardModel``."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Any

from tools.logs import can_telemetry
from tools.logs import telemetry_def as stock
from tools.logs.telemetry_model_support import (
    _STOCK_FIELD_KEYS,
    ASCD_BUTTON_ID,
    DASHBOARD_STATE_ID,
    PRND_ID,
    STOCK_RPM_ID,
    TCM_GEAR_ID,
    TCM_GEARS,
    VEHICLE_SPEED_ID,
    FrameRecord,
    SnapshotRecord,
    _as_finite_float,
    _finite,
    _trim_window,
)

if TYPE_CHECKING:
    from collections import deque
    from collections.abc import Mapping, Sequence

    from tools.logs.telemetry_model_support import DriveObserver

    _NumericColumn = Sequence[float | None]


_PROTO_PREFIXES = ("obd:", "uds:", "ncs:", "ssm:", "csv:", "mlg:")


def _is_overlay_float(value: object) -> bool:
    return _finite(value) or (isinstance(value, float) and math.isnan(value))


class _DashboardRecordsMixin:
    """MLG/CSV record ingestion and stock CAN context decoding for ``DashboardModel``."""

    if TYPE_CHECKING:
        _numeric_cache: dict[str, float] | None
        drive: DriveObserver
        stock_rpm: float | None
        coolant_551_c: float | None
        _csv_meta_keys: frozenset[str]
        _known_stock_or_meta: frozenset[str]
        recorded_groups: int
        last_snapshot_monotonic: float | None
        _snapshot_times: deque[float]
        _record_seq8: int | None
        _record_time: float | None
        _record_run: int
        _record_unwrapped: int | None
        _field_names: tuple[str, ...]
        vehicle_speed_raw: int | None
        vehicle_speed_kmh: float | None
        tcm_gear: int | None
        _last_speed_sample: tuple[float, float] | None
        longitudinal_g: float | None
        _recorded_selected_map: int | None

        @property
        def watch_session(self) -> can_telemetry.WatchSession | None: ...

        def update_external_values(
            self, values: Mapping[str, float], now: float | None = None
        ) -> bool: ...

        def update_protocol_values(
            self,
            values: Mapping[str, float],
            *,
            logparam_values: Mapping[str, float] | None = None,
            now: float | None = None,
        ) -> bool: ...

        def _accept_snapshot(self, snapshot: can_telemetry.Snapshot, now: float) -> None: ...
        def _update_longitudinal_g(self, event_time: float | None, speed_kmh: float) -> None: ...
        def _set_gear(self, code: int) -> None: ...
        def _set_tcm_gear(self, code: int) -> None: ...
        def _set_ascd_button(self, code: int) -> None: ...
        def _set_dashboard_state(self, code: int) -> None: ...

    def _sync_record_aliases(self, values: Mapping[str, Any]) -> None:
        # Synchronize canonical RPM / coolant aliases when replaying CSV or protocol-only records.
        if not _finite(values.get("stock_rpm")) and "rpm" in values:
            self.stock_rpm = _as_finite_float(values["rpm"])
        if not _finite(values.get("coolant_551_c")) and "coolant" in values:
            self.coolant_551_c = _as_finite_float(values["coolant"])

    def _collect_record_overlays(
        self,
        values: Mapping[Any, Any],
        *,
        decoded: bool,
        has_seq: bool,
    ) -> tuple[dict[str, float], dict[str, float]]:
        ext_updates: dict[str, float] = {}
        proto_updates: dict[str, float] = {}
        for k, v in values.items():
            if not isinstance(k, str) or isinstance(v, bool) or not _is_overlay_float(v):
                continue
            if k.startswith("ext:"):
                ext_updates[k] = float(v)
            elif decoded:
                if k not in self._csv_meta_keys:
                    proto_updates[k] = float(v)
            elif k.startswith(_PROTO_PREFIXES) or (
                not has_seq and k not in self._known_stock_or_meta
            ):
                proto_updates[k] = float(v)
        return ext_updates, proto_updates

    def _apply_record_overlays(
        self,
        ext_updates: dict[str, float],
        proto_updates: dict[str, float],
        logparam_values: Mapping[str, float] | None,
        *,
        now: float,
    ) -> None:
        if ext_updates:
            self.update_external_values(ext_updates, now=now)
        if proto_updates or bool(logparam_values):
            self.update_protocol_values(
                proto_updates,
                logparam_values=logparam_values,
                now=now,
            )

    def _advance_record_tick(self, seq8: int, timestamp: float) -> int | None:
        if self._record_seq8 is None:
            unwrapped = seq8
        else:
            step = can_telemetry.tick_step(
                self._record_seq8,
                seq8,
                can_telemetry.receive_gap(self._record_time, timestamp),
            )
            if step is can_telemetry.TickStep.STALE:
                return None
            if step is can_telemetry.TickStep.RESTART:
                self._record_run += 1
                unwrapped = seq8
            else:
                base = 0 if self._record_unwrapped is None else self._record_unwrapped
                unwrapped = base + ((seq8 - self._record_seq8) & 0xFF)
        self._record_seq8 = seq8
        self._record_time = timestamp
        self._record_unwrapped = unwrapped
        return unwrapped

    def _build_record_snapshot(
        self,
        seq8: int,
        unwrapped: int,
        timestamp: float,
        values: Mapping[str, Any],
    ) -> can_telemetry.Snapshot:
        verified = values.get("schema_verified") == 1
        fields: dict[str, int] = {}
        for name in self._field_names:
            value = _as_finite_float(values.get(name))
            if value is not None:
                fields[name] = round(value)
        watch_fields: dict[str, int] = {}
        if self.watch_session is not None:
            for slot in self.watch_session.slots:
                raw_value = values.get(f"watch:{slot.name}")
                if raw_value is None:
                    raw_value = values.get(slot.name)
                value = _as_finite_float(raw_value)
                if value is not None:
                    watch_fields[slot.name] = round(value)
        return can_telemetry.Snapshot(
            seq8=seq8,
            phase=seq8 & 7,
            run=self._record_run,
            unwrapped_tick=unwrapped,
            fields=fields,
            schema_verified=verified,
            timestamp=timestamp,
            watch_fields=watch_fields,
        )

    def process_record(
        self,
        record: SnapshotRecord,
        now: float | None = None,
    ) -> SnapshotRecord | can_telemetry.Snapshot | None:
        """Consume one snapshot of a dashboard MLG recording."""
        if not isinstance(record, SnapshotRecord):
            raise TypeError("record must be SnapshotRecord")
        if now is None:
            now = (
                record.received_monotonic
                if record.received_monotonic is not None
                else time.monotonic()
            )
        values = record.values
        self._numeric_cache = None
        self.drive.record(record.timestamp, values)
        self._record_stock_context(values, event_time=record.timestamp)
        self._sync_record_aliases(values)

        seq = _as_finite_float(values.get("seq8"))
        ext_updates, proto_updates = self._collect_record_overlays(
            values,
            decoded=record.decoded,
            has_seq=seq is not None,
        )
        self._apply_record_overlays(
            ext_updates,
            proto_updates,
            record.logparam_values,
            now=now,
        )
        if record.decoded:
            self.recorded_groups += 1
            self.last_snapshot_monotonic = now
            self._snapshot_times.append(now)
            _trim_window(self._snapshot_times, now)
            return record

        if seq is None:
            return None
        seq8 = int(seq) & 0xFF
        unwrapped = self._advance_record_tick(seq8, record.timestamp)
        if unwrapped is None:
            return None
        snapshot = self._build_record_snapshot(seq8, unwrapped, record.timestamp, values)
        self.recorded_groups += 1
        self._accept_snapshot(snapshot, now)
        return snapshot

    def _apply_column_drive_context(
        self,
        timestamp: float,
        index: int,
        *,
        speed_col: _NumericColumn | None,
        ascd_col: _NumericColumn | None,
        dash_col: _NumericColumn | None,
    ) -> None:
        speed = _as_finite_float(speed_col[index]) if speed_col is not None else None
        if speed is not None:
            self.drive.acceleration.speed(timestamp, speed)
            self.vehicle_speed_raw = round(speed * 100)
            self.vehicle_speed_kmh = self.vehicle_speed_raw / 100.0
            self._update_longitudinal_g(timestamp, self.vehicle_speed_kmh)
        ascd = _as_finite_float(ascd_col[index]) if ascd_col is not None else None
        if ascd is not None:
            ascd_i = int(ascd)
            self.drive.map.button(timestamp, ascd_i)
            self._set_ascd_button(ascd_i)
        dash = _as_finite_float(dash_col[index]) if dash_col is not None else None
        if dash is not None:
            dash_i = int(dash)
            self.drive.map.dashboard(timestamp, dash_i)
            self._set_dashboard_state(dash_i)

    def _apply_column_stock_context(
        self,
        index: int,
        *,
        rpm_col: _NumericColumn | None,
        gear_col: _NumericColumn | None,
        tcm_gear_col: _NumericColumn | None,
        stock_cols: tuple[tuple[str, _NumericColumn], ...],
    ) -> None:
        inst_dict = self.__dict__
        for skey, scol in stock_cols:
            sval = _as_finite_float(scol[index])
            inst_dict[skey] = sval
        if rpm_col is not None:
            rpm = _as_finite_float(rpm_col[index])
            if rpm is not None:
                self.stock_rpm = rpm
        if gear_col is not None:
            gv = _as_finite_float(gear_col[index])
            if gv is not None:
                self._set_gear(int(gv))
        if tcm_gear_col is not None:
            tg = _as_finite_float(tcm_gear_col[index])
            if tg is not None:
                tgi = int(tg)
                self.tcm_gear = tgi if tgi in TCM_GEARS else None
            else:
                self.tcm_gear = None

    def process_record_columns(  # noqa: PLR0913
        self,
        timestamp: float,
        index: int,
        *,
        seq_col: _NumericColumn | None,
        verified_col: _NumericColumn | None,
        speed_col: _NumericColumn | None,
        rpm_col: _NumericColumn | None,
        gear_col: _NumericColumn | None,
        tcm_gear_col: _NumericColumn | None,
        ascd_col: _NumericColumn | None,
        dash_col: _NumericColumn | None,
        stock_cols: tuple[tuple[str, _NumericColumn], ...],
        field_cols: tuple[tuple[str, _NumericColumn], ...],
        watch_cols: tuple[tuple[str, _NumericColumn], ...] = (),
        now: float,
    ) -> can_telemetry.Snapshot | None:
        """Fast columnar variant of ``process_record`` for bulk MLG analysis."""
        self._numeric_cache = None
        self.drive.map.activity(timestamp)
        seq = _as_finite_float(seq_col[index]) if seq_col is not None else None
        if seq is not None:
            self.drive.map.tick(timestamp, int(seq))
        self._apply_column_drive_context(
            timestamp,
            index,
            speed_col=speed_col,
            ascd_col=ascd_col,
            dash_col=dash_col,
        )
        self._apply_column_stock_context(
            index,
            rpm_col=rpm_col,
            gear_col=gear_col,
            tcm_gear_col=tcm_gear_col,
            stock_cols=stock_cols,
        )

        if seq is None:
            return None
        seq8 = int(seq) & 0xFF
        unwrapped = self._advance_record_tick(seq8, timestamp)
        if unwrapped is None:
            return None
        verified = (verified_col[index] == 1) if verified_col is not None else False
        fields: dict[str, int] = {}
        for name, col in field_cols:
            val = _as_finite_float(col[index])
            if val is not None:
                fields[name] = round(val)
        watch_fields: dict[str, int] = {}
        for name, col in watch_cols:
            val = _as_finite_float(col[index])
            if val is not None:
                watch_fields[name] = round(val)
        snapshot = can_telemetry.Snapshot(
            seq8=seq8,
            phase=seq8 & 7,
            run=self._record_run,
            unwrapped_tick=unwrapped,
            fields=fields,
            schema_verified=verified,
            timestamp=timestamp,
            watch_fields=watch_fields,
        )
        self.recorded_groups += 1
        self._accept_snapshot(snapshot, now)
        return snapshot

    def _decode_stock_context(
        self,
        frame: FrameRecord,
        *,
        event_time: float | None = None,
    ) -> None:
        data = frame.data if type(frame.data) is bytes else bytes(frame.data)
        self._decode_stock_context_raw(frame.arbitration_id, data, event_time=event_time)

    def _decode_stock_context_raw(
        self,
        can_id: int,
        data: bytes,
        *,
        event_time: float | None = None,
    ) -> None:
        decoded = stock.decode_stock_frame(can_id, data)
        if decoded:
            inst = self.__dict__
            for key in _STOCK_FIELD_KEYS:
                if key in decoded:
                    inst[key] = decoded[key]
        if can_id == STOCK_RPM_ID and len(data) >= 2:
            self.stock_rpm = ((data[0] << 8) | data[1]) / 8.0
        elif can_id == TCM_GEAR_ID and len(data) >= 4:
            self._set_tcm_gear(data[3])
        elif can_id == VEHICLE_SPEED_ID and len(data) >= 6:
            self.vehicle_speed_raw = (data[4] << 8) | data[5]
            self.vehicle_speed_kmh = self.vehicle_speed_raw / 100.0
            self._update_longitudinal_g(event_time, self.vehicle_speed_kmh)
        elif can_id == ASCD_BUTTON_ID and len(data) >= 4:
            self._set_ascd_button(data[3])
        elif can_id == PRND_ID and data:
            self._set_gear(data[0])
        elif can_id == DASHBOARD_STATE_ID and len(data) >= 6:
            self._set_dashboard_state(data[5])

    def _record_stock_context(
        self,
        values: Mapping[str, Any],
        *,
        event_time: float | None = None,
    ) -> None:
        for field in stock.STOCK_FIELDS:
            value = values.get(field.key)
            setattr(self, field.key, value if _finite(value) else None)
        if "stock_rpm" in values:
            self.stock_rpm = _as_finite_float(values["stock_rpm"])
        if "vehicle_speed_kmh" in values:
            speed = _as_finite_float(values["vehicle_speed_kmh"])
            if speed is not None:
                self.vehicle_speed_raw = round(speed * 100)
                self.vehicle_speed_kmh = self.vehicle_speed_raw / 100.0
                self._update_longitudinal_g(event_time, self.vehicle_speed_kmh)
            else:
                self.vehicle_speed_raw = None
                self.vehicle_speed_kmh = None
                self._last_speed_sample = None
                self.longitudinal_g = None
        for name, label_attr, setter in (
            ("gear_raw", "gear", self._set_gear),
            ("ascd_button_raw", "ascd_button", self._set_ascd_button),
            ("dashboard_state_raw", "dashboard_state", self._set_dashboard_state),
        ):
            if name in values:
                code = _as_finite_float(values[name])
                if code is not None:
                    setter(int(code))
                else:
                    setattr(self, name, None)
                    setattr(self, label_attr, "?")
        if "tcm_gear" in values:
            gear = _as_finite_float(values["tcm_gear"])
            self.tcm_gear = int(gear) if gear is not None and int(gear) in TCM_GEARS else None
        if "selected_map" in values:
            raw_map = _as_finite_float(values["selected_map"])
            self._recorded_selected_map = round(raw_map) if raw_map is not None else None
