"""Record-replay and stock-context ingestion mixin for ``DashboardModel``."""

from __future__ import annotations

import math
import time

from tools.logs import can_telemetry
from tools.logs import telemetry_def as stock
from tools.logs.telemetry_model_support import (
    ASCD_BUTTON_ID,
    DASHBOARD_STATE_ID,
    PRND_ID,
    STOCK_RPM_ID,
    TCM_GEAR_ID,
    TCM_GEARS,
    VEHICLE_SPEED_ID,
    SnapshotRecord,
    _STOCK_FIELD_KEYS,
    _finite,
    _trim_window,
)


class _DashboardRecordsMixin:
    """MLG/CSV record ingestion and stock CAN context decoding for ``DashboardModel``."""

    def process_record(self, record, now=None):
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
        # Synchronize canonical RPM / coolant aliases when replaying CSV or protocol-only records.
        if not _finite(values.get("stock_rpm")) and "rpm" in values:
            rpm_val = values["rpm"]
            self.stock_rpm = float(rpm_val) if _finite(rpm_val) else None
        if not _finite(values.get("coolant_551_c")) and "coolant" in values:
            cool_val = values["coolant"]
            self.coolant_551_c = float(cool_val) if _finite(cool_val) else None

        seq = values.get("seq8")
        has_seq = _finite(seq)
        ext_updates: dict[str, float] = {}
        proto_updates: dict[str, float] = {}
        if record.decoded:
            for k, v in values.items():
                if not isinstance(k, str) or isinstance(v, bool):
                    continue
                if k.startswith("ext:"):
                    if _finite(v) or (isinstance(v, float) and math.isnan(v)):
                        ext_updates[k] = float(v)
                elif k not in self._csv_meta_keys:
                    if _finite(v) or (isinstance(v, float) and math.isnan(v)):
                        proto_updates[k] = float(v)
            if ext_updates:
                self.update_external_values(ext_updates, now=now)
            if proto_updates or record.logparam_values:
                self.update_protocol_values(
                    proto_updates,
                    logparam_values=record.logparam_values,
                    now=now,
                )
            self.recorded_groups += 1
            self.last_snapshot_monotonic = now
            self._snapshot_times.append(now)
            _trim_window(self._snapshot_times, now)
            return record

        for k, v in values.items():
            if not isinstance(k, str) or isinstance(v, bool):
                continue
            if k.startswith("ext:"):
                if _finite(v) or (isinstance(v, float) and math.isnan(v)):
                    ext_updates[k] = float(v)
            elif k.startswith(("obd:", "uds:", "ncs:", "ssm:", "csv:", "mlg:")) or (
                not has_seq and k not in self._known_stock_or_meta
            ):
                if _finite(v) or (isinstance(v, float) and math.isnan(v)):
                    proto_updates[k] = float(v)
        if ext_updates:
            self.update_external_values(ext_updates, now=now)
        if proto_updates or record.logparam_values:
            self.update_protocol_values(
                proto_updates,
                logparam_values=record.logparam_values,
                now=now,
            )

        if not has_seq:
            return None
        seq8 = int(seq) & 0xFF
        if self._record_seq8 is None:
            unwrapped = seq8
        else:
            step = can_telemetry.tick_step(
                self._record_seq8,
                seq8,
                can_telemetry.receive_gap(self._record_time, record.timestamp),
            )
            if step is can_telemetry.TickStep.STALE:
                return None
            if step is can_telemetry.TickStep.RESTART:
                self._record_run += 1
                unwrapped = seq8
            else:
                unwrapped = self._record_unwrapped + ((seq8 - self._record_seq8) & 0xFF)
        self._record_seq8 = seq8
        self._record_time = record.timestamp
        self._record_unwrapped = unwrapped
        verified = values.get("schema_verified") == 1
        fields = {}
        for name in self._field_names:
            value = values.get(name)
            if _finite(value):
                fields[name] = int(round(value))
        watch_fields = {}
        if self.watch_session is not None:
            for slot in self.watch_session.slots:
                value = values.get(f"watch:{slot.name}")
                if value is None:
                    value = values.get(slot.name)
                if _finite(value):
                    watch_fields[slot.name] = int(round(value))
        snapshot = can_telemetry.Snapshot(
            seq8=seq8,
            phase=seq8 & 7,
            run=self._record_run,
            unwrapped_tick=unwrapped,
            fields=fields,
            schema_verified=verified,
            timestamp=record.timestamp,
            watch_fields=watch_fields,
        )
        self.recorded_groups += 1
        self._accept_snapshot(snapshot, now)
        return snapshot

    def process_record_columns(
        self,
        timestamp: float,
        index: int,
        *,
        seq_col,
        verified_col,
        speed_col,
        rpm_col,
        gear_col,
        tcm_gear_col,
        ascd_col,
        dash_col,
        stock_cols: tuple[tuple[str, object], ...],
        field_cols: tuple[tuple[str, object], ...],
        watch_cols: tuple[tuple[str, object], ...] = (),
        now: float,
    ):
        """Fast columnar variant of ``process_record`` for bulk MLG analysis."""
        self._numeric_cache = None
        isfinite = math.isfinite
        drive = self.drive
        drive_map = drive.map
        drive_map.activity(timestamp)
        seq = seq_col[index] if seq_col is not None else None
        seq_ok = seq is not None and seq == seq and isfinite(seq)
        if seq_ok:
            drive_map.tick(timestamp, int(seq))
        speed = speed_col[index] if speed_col is not None else None
        speed_ok = speed is not None and speed == speed and isfinite(speed)
        if speed_ok:
            drive.acceleration.speed(timestamp, speed)
            self.vehicle_speed_raw = int(round(speed * 100))
            self.vehicle_speed_kmh = self.vehicle_speed_raw / 100.0
            self._update_longitudinal_g(timestamp, self.vehicle_speed_kmh)
        ascd = ascd_col[index] if ascd_col is not None else None
        if ascd is not None and ascd == ascd and isfinite(ascd):
            ascd_i = int(ascd)
            drive_map.button(timestamp, ascd_i)
            self._set_ascd_button(ascd_i)
        dash = dash_col[index] if dash_col is not None else None
        if dash is not None and dash == dash and isfinite(dash):
            dash_i = int(dash)
            drive_map.dashboard(timestamp, dash_i)
            self._set_dashboard_state(dash_i)

        inst_dict = self.__dict__
        for skey, scol in stock_cols:
            sval = scol[index]
            inst_dict[skey] = sval if (sval == sval and isfinite(sval)) else None
        if rpm_col is not None:
            rpm = rpm_col[index]
            if rpm == rpm and isfinite(rpm):
                self.stock_rpm = rpm
        if gear_col is not None:
            gv = gear_col[index]
            if gv == gv and isfinite(gv):
                self._set_gear(int(gv))
        if tcm_gear_col is not None:
            tg = tcm_gear_col[index]
            if tg == tg and isfinite(tg):
                tgi = int(tg)
                self.tcm_gear = tgi if tgi in TCM_GEARS else None
            else:
                self.tcm_gear = None

        if not seq_ok:
            return None
        seq8 = int(seq) & 0xFF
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
                unwrapped = self._record_unwrapped + ((seq8 - self._record_seq8) & 0xFF)
        self._record_seq8 = seq8
        self._record_time = timestamp
        self._record_unwrapped = unwrapped
        verified = (verified_col[index] == 1) if verified_col is not None else False
        fields = {}
        for name, col in field_cols:
            val = col[index]
            if val == val and isfinite(val):
                fields[name] = int(round(val))
        watch_fields = {}
        for name, col in watch_cols:
            val = col[index]
            if val == val and isfinite(val):
                watch_fields[name] = int(round(val))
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

    def _decode_stock_context(self, frame, *, event_time=None):
        data = frame.data if type(frame.data) is bytes else bytes(frame.data)
        self._decode_stock_context_raw(frame.arbitration_id, data, event_time=event_time)

    def _decode_stock_context_raw(self, can_id: int, data: bytes, *, event_time=None):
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

    def _record_stock_context(self, values, *, event_time=None):
        for field in stock.STOCK_FIELDS:
            value = values.get(field.key)
            setattr(self, field.key, value if _finite(value) else None)
        if "stock_rpm" in values:
            rpm = values["stock_rpm"]
            self.stock_rpm = float(rpm) if _finite(rpm) else None
        if "vehicle_speed_kmh" in values:
            speed = values["vehicle_speed_kmh"]
            if _finite(speed):
                self.vehicle_speed_raw = int(round(speed * 100))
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
                code = values[name]
                if _finite(code):
                    setter(int(code))
                else:
                    setattr(self, name, None)
                    setattr(self, label_attr, "?")
        if "tcm_gear" in values:
            gear = values["tcm_gear"]
            self.tcm_gear = (
                int(gear) if _finite(gear) and int(gear) in TCM_GEARS else None
            )
        if "selected_map" in values:
            raw_map = values["selected_map"]
            self._recorded_selected_map = (
                int(round(raw_map)) if _finite(raw_map) else None
            )
