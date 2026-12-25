"""MLVLG channel bindings, streaming telemetry tracker/recorder, and MLG reader."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.logs import mlvlg
from tools.logs import telemetry_def as stock_def
from tools.protocols import can_telemetry, can_telemetry_schema
from tools.protocols.can_telemetry import load_watch_sidecar, watch_sidecar_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from tools.protocols.can_telemetry_schema import WatchSlotSpec

__all__ = [
    "DEFAULT_SCHEMA",
    "MAX_GAP_SECONDS",
    "FieldBinding",
    "MlgRecording",
    "RecordingSummary",
    "RecoverySummary",
    "TelemetryMlgRecorder",
    "TelemetryStreamTracker",
    "build_bindings",
    "current_channel_name",
    "load_watch_sidecar",
    "mlg_scaling",
    "read_mlg_recording",
    "watch_sidecar_path",
]

DEFAULT_SCHEMA = can_telemetry.DEFAULT_SCHEMA
MAX_GAP_SECONDS = 0.3
SYNC_RECORD_INTERVAL = 500
LOG = logging.getLogger(__name__)

_STOCK_RPM_ID, _TCM_GEAR_ID, _ASCD_BUTTON_ID = 0x180, 0x174, 0x239
_VEHICLE_SPEED_ID, _PRND_ID, _DASHBOARD_STATE_ID = 0x280, 0x421, 0x551
_TCM_GEARS = range(1, 8)
_HIGH_DETONATION_MASK = 0x40
_STOICH_AFR = 14.7
_GRAVITY_M_S2 = 9.80665
_KNOCK_MARGIN_IDLE = 0x7FFF
_KNOCK_MARGIN_FIELDS = frozenset(
    {
        "knock_margin_min_ch1_raw",
        "knock_margin_min_ch2_raw",
        "knock_margin_min_ch4_raw",
        "knock_margin_min_ch6_raw",
    }
)
_STOCK_FIELD_KEYS = frozenset(field.key for field in stock_def.STOCK_FIELDS)

_DERIVED_SPECS = (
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
_CONTEXT_SPECS = (
    (
        "high_detonation_selected",
        "High-detonation surface selected",
        "",
        "Knock",
        mlvlg.MLG_ON_OFF,
        0,
    ),
    ("stock_rpm", "Stock CAN RPM", "rpm", "Context", mlvlg.MLG_FLOAT, 0),
    ("vehicle_speed_kmh", "Vehicle speed", "km/h", "Context", mlvlg.MLG_FLOAT, 2),
    ("gear_raw", "Selector code", "raw", "Context", mlvlg.MLG_FLOAT, 0),
    ("tcm_gear", "Gear", "gear", "Context", mlvlg.MLG_FLOAT, 0),
    ("ascd_button_raw", "ASCD input code", "raw", "Context", mlvlg.MLG_FLOAT, 0),
    ("dashboard_state_raw", "Dashboard state code", "raw", "Context", mlvlg.MLG_FLOAT, 0),
)
_LEGACY_CHANNEL_SOURCES = {
    "Intake CVTC duty command B1": "intake_cvtc_duty_command_b1_raw",
    "Intake CVTC duty command B2": "intake_cvtc_duty_command_b2_raw",
    "Front A/F sensor B1": "front_af_sensor_b1_word_raw",
    "Front A/F sensor B2": "front_af_sensor_b2_word_raw",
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


@dataclass(frozen=True)
class FieldBinding:
    spec: mlvlg.FieldSpec
    source: str
    source_kind: str = "raw"


@dataclass(frozen=True)
class RecordingSummary:
    output: Path
    output_existed: bool
    fields: int
    event_records: int
    bridge_records: int
    record_length: int
    output_size: int
    marker_records: int = 0

    @property
    def records(self) -> int:
        return self.event_records + self.bridge_records


@dataclass(frozen=True)
class RecoverySummary:
    source: Path
    output: Path
    validation: mlvlg.ValidationSummary
    excluded_bytes: int
    tail_error: str | None


@dataclass(frozen=True)
class MlgRecording:
    path: Path
    sha256: str
    record_count: int
    columns: dict[str, list[float]]


def current_channel_name(name: str) -> str:
    """Return the identity of a recorded channel without candidate marks."""
    return name.replace("*", "").strip()


def mlg_scaling(calibration: can_telemetry.Calibration | None) -> tuple[float, float]:
    """Return MLVLG ``(scale, transform)`` for ``(raw + transform) * scale``."""
    return (
        (1.0, 0.0)
        if calibration is None
        else (calibration.factor, calibration.offset / calibration.factor)
    )


def _field_binding(field: Mapping[str, Any], cal: can_telemetry.Calibration | None) -> FieldBinding:
    dash = field.get("dashboard", {})
    scale, transform = mlg_scaling(cal)
    spec = mlvlg.FieldSpec(
        name=dash.get("label", field["name"]),
        units=can_telemetry.display_unit(field),
        category=dash.get("group", "Telemetry"),
        field_type=mlvlg.MLG_F32,
        display_style=mlvlg.MLG_FLOAT,
        scale=scale,
        transform=transform,
        digits=dash.get("digits", 0),
    )
    return FieldBinding(spec=spec, source=field["name"])


def _watch_binding(slot: WatchSlotSpec, cal: can_telemetry.Calibration | None) -> FieldBinding:
    scale, transform = mlg_scaling(cal)
    spec = mlvlg.FieldSpec(
        name=slot.label or slot.name,
        units=slot.unit,
        category=slot.group or "Dynamic Watch",
        field_type=mlvlg.MLG_F32,
        display_style=mlvlg.MLG_FLOAT,
        scale=scale,
        transform=transform,
        digits=slot.digits,
    )
    return FieldBinding(spec=spec, source=f"watch:{slot.name}", source_kind="watch")


def build_bindings(
    schema_path: Path = DEFAULT_SCHEMA,
    *,
    watch_session: can_telemetry.WatchSession | None = None,
) -> tuple[FieldBinding, ...]:
    """Return ordered MLVLG field bindings for the wire schema and stock bus."""
    schema = can_telemetry.load_schema(schema_path)
    cals = can_telemetry.calibrations(schema)
    bindings = [
        FieldBinding(
            mlvlg.FieldSpec("Date", "sec", "Time", mlvlg.MLG_U32, mlvlg.MLG_DATE, digits=0),
            "date",
            "synthetic",
        ),
        FieldBinding(
            mlvlg.FieldSpec("Elapsed", "s", "Time", mlvlg.MLG_F32, digits=4), "elapsed", "synthetic"
        ),
        FieldBinding(
            mlvlg.FieldSpec(
                "Schema verified", "", "Transport", mlvlg.MLG_F32, mlvlg.MLG_ON_OFF, digits=0
            ),
            "schema_verified",
            "attribute",
        ),
    ]
    bindings.extend(
        _field_binding(f, cals.get(f["name"])) for f in can_telemetry.schema_fields(schema)
    )
    bindings.extend(
        FieldBinding(
            mlvlg.FieldSpec(label, unit, cat, mlvlg.MLG_F32, digits=digits), key, "attribute"
        )
        for key, label, unit, digits, cat in _DERIVED_SPECS
    )
    bindings.extend(
        FieldBinding(
            mlvlg.FieldSpec(label, unit, cat, mlvlg.MLG_F32, style, digits=digits), key, "attribute"
        )
        for key, label, unit, cat, style, digits in _CONTEXT_SPECS
    )
    bindings.extend(
        FieldBinding(
            mlvlg.FieldSpec(f.label, f.unit, f.category, mlvlg.MLG_F32, digits=f.digits),
            f.key,
            "attribute",
        )
        for f in stock_def.STOCK_FIELDS
    )
    if watch_session is not None:
        wcals = can_telemetry.watch_calibrations(watch_session)
        bindings.extend(_watch_binding(slot, wcals.get(slot.name)) for slot in watch_session.slots)
    return tuple(bindings)


def _finite(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _numeric(value: object) -> int | float:
    return value if isinstance(value, (int, float)) else math.nan


class TelemetryStreamTracker:
    """Lightweight streaming tracker for CAN Telemetry v3 and stock Nissan frames."""

    def __init__(
        self,
        can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
        tick_divisor: int = 1,
        schema_path: Path | str = DEFAULT_SCHEMA,
        *,
        watch_session: can_telemetry.WatchSession | None = None,
    ) -> None:
        if type(tick_divisor) is not int or not 1 <= tick_divisor <= 0xFF:
            raise ValueError("tick_divisor must be in 1..255")
        self.can_id = can_id
        self.tick_divisor = tick_divisor
        self.schema_path = Path(schema_path)
        self.decoder = can_telemetry.Decoder(can_id, self.schema_path, watch_session=watch_session)
        self.raw: dict[str, int] = {}
        self.watch_raw: dict[str, int] = {}
        self.stock: dict[str, Any] = {f.key: None for f in stock_def.STOCK_FIELDS}
        self.schema_verified = False
        self.missed_snapshots = self.unexpected_tick_steps = 0
        self.last_tick: int | None = None
        self.last_run: int | None = None
        self.watch_state: int | None = None
        self.stock_rpm: float | None = None
        self.vehicle_speed_kmh: float | None = None
        self.gear_raw: int | None = None
        self.tcm_gear: int | None = None
        self.ascd_button_raw: int | None = None
        self.dashboard_state_raw: int | None = None
        self.longitudinal_g: float | None = None
        self._last_speed_sample: tuple[float, float] | None = None
        self._cals = self.decoder.calibrations
        self._raw_name_by_key = {
            can_telemetry.engineering_key(f["name"]): f["name"]
            for f in can_telemetry.schema_fields(self.decoder.schema)
        }

    def is_telemetry_id(self, can_id: int) -> bool:
        return bool(self.can_id <= can_id <= self.can_id + int(self.decoder.watch_offset))

    def _clear(self) -> None:
        self.raw.clear()
        self.watch_raw.clear()
        self.watch_state = None

    def _update_longitudinal_g(self, event_time: float | None, speed_kmh: float) -> None:
        ts = _finite(event_time)
        if ts is None:
            return
        prev = self._last_speed_sample
        self._last_speed_sample = (ts, speed_kmh)
        if prev is None or not 0.005 <= (dt := ts - prev[0]) <= 0.5:
            return
        raw_g = ((speed_kmh - prev[1]) / 3.6 / dt) / _GRAVITY_M_S2
        if abs(raw_g) <= 3.0:
            self.longitudinal_g = (
                raw_g if self.longitudinal_g is None else 0.7 * self.longitudinal_g + 0.3 * raw_g
            )

    def _decode_stock_frame(self, can_id: int, data: bytes, timestamp: float | None) -> None:
        decoded = stock_def.decode_stock_frame(can_id, data)
        if decoded:
            for key in _STOCK_FIELD_KEYS & decoded.keys():
                self.stock[key] = decoded[key]
        if can_id == _STOCK_RPM_ID and len(data) >= 2:
            self.stock_rpm = ((data[0] << 8) | data[1]) / 8.0
        elif can_id == _TCM_GEAR_ID and len(data) >= 4:
            self.tcm_gear = gear if (gear := data[3] & 0x0F) in _TCM_GEARS else None
        elif can_id == _VEHICLE_SPEED_ID and len(data) >= 6:
            self.vehicle_speed_kmh = ((data[4] << 8) | data[5]) / 100.0
            self._update_longitudinal_g(timestamp, self.vehicle_speed_kmh)
        elif can_id == _ASCD_BUTTON_ID and len(data) >= 4:
            self.ascd_button_raw = data[3]
        elif can_id == _PRND_ID and data:
            self.gear_raw = data[0]
        elif can_id == _DASHBOARD_STATE_ID and len(data) >= 6:
            self.dashboard_state_raw = data[5]

    def _accept_snapshot(self, snapshot: can_telemetry.Snapshot) -> None:
        if snapshot.run != self.last_run or snapshot.schema_verified != self.schema_verified:
            self._clear()
        if self.last_run is not None and snapshot.run != self.last_run:
            self.last_tick = None
        self.last_run = snapshot.run
        if self.last_tick is not None:
            delta = snapshot.unwrapped_tick - self.last_tick
            self.unexpected_tick_steps += bool(delta % self.tick_divisor)
            self.missed_snapshots += (
                max(0, delta // self.tick_divisor - 1) if delta > self.tick_divisor else 0
            )
        self.last_tick = snapshot.unwrapped_tick
        self.schema_verified = snapshot.schema_verified
        if "watch_state" in snapshot.fields:
            prev_ws, self.watch_state = self.watch_state, snapshot.fields["watch_state"]
            if prev_ws is not None and (prev_ws & 0x3F) != (self.watch_state & 0x3F):
                self.watch_raw.clear()
        for name, value in snapshot.fields.items():
            if not (name in _KNOCK_MARGIN_FIELDS and value == _KNOCK_MARGIN_IDLE):
                self.raw[name] = value
        if self.schema_verified:
            self.watch_raw.update(snapshot.watch_fields)

    def process_frame(
        self,
        can_id: int,
        data: bytes,
        timestamp: float | None,
        *,
        is_extended_id: bool = False,
        is_remote_frame: bool = False,
    ) -> can_telemetry.Snapshot | None:
        """Ingest one frame and return a completed telemetry snapshot when due."""
        if is_extended_id or is_remote_frame:
            return None
        payload = data if type(data) is bytes else bytes(data)
        if not self.is_telemetry_id(can_id):
            self._decode_stock_frame(can_id, payload, timestamp)
            return None
        snapshot = self.decoder.feed(can_id, payload, timestamp)
        if snapshot is None:
            if self.schema_verified and not self.decoder.schema_verified:
                self._clear()
            self.schema_verified = self.decoder.schema_verified
            return None
        self._accept_snapshot(snapshot)
        return snapshot

    def _eng(self, key: str) -> float | None:
        if not self.schema_verified:
            return None
        raw_name = self._raw_name_by_key.get(key)
        raw_val = None if raw_name is None else self.raw.get(raw_name)
        cal = None if raw_name is None else self._cals.get(raw_name)
        return None if raw_val is None or cal is None else _finite(cal.apply(raw_val))

    def attribute_value(self, key: str) -> object:
        """Resolve one non-raw, non-watch MLG binding attribute value."""
        if key in _STOCK_FIELD_KEYS:
            return self.stock.get(key)
        if key == "high_detonation_selected":
            if not self.schema_verified or "knock_surface_state" not in self.raw:
                return None
            return int(bool(self.raw["knock_surface_state"] & _HIGH_DETONATION_MASK))
        derived = self._derived_value(key)
        return getattr(self, key, None) if derived is None else derived

    def _derived_value(self, key: str) -> float | None:  # noqa: PLR0911
        if key == "rear_wheel_slip_pct":
            wheels = [
                _finite(self.stock.get(f"wheel_speed_{w}_kmh")) for w in ("fl", "fr", "rl", "rr")
            ]
            if any(w is None for w in wheels):
                return None
            fl, fr, rl, rr = (float(w) for w in wheels if w is not None)
            front = 0.5 * (fl + fr)
            return 0.0 if front < 5.0 else ((0.5 * (rl + rr) - front) / front) * 100.0
        if not self.schema_verified:
            return None
        if key == "injection_average_ms":
            vals = [v for k in ("injection_0", "injection_1") if (v := self._eng(k)) is not None]
            return sum(vals) / len(vals) if vals else None
        if key == "target_afr":
            factor = self._eng("af_state_factor")
            return _STOICH_AFR / factor if factor is not None and factor > 0.0 else None
        if key in ("lambda_error_b1_pct", "lambda_error_b2_pct"):
            tgt = self._derived_value("target_afr")
            meas = self._eng("measured_afr_b1" if key.endswith("b1_pct") else "measured_afr_b2")
            return (
                ((meas / tgt) - 1.0) * 100.0
                if tgt is not None and tgt > 0.0 and meas is not None
                else None
            )
        if key in ("total_fuel_trim_b1_pct", "total_fuel_trim_b2_pct"):
            bank = "b1" if key.endswith("b1_pct") else "b2"
            stft, ltft = self._eng(f"stft_{bank}"), self._eng(f"ltft_{bank}")
            return stft + ltft if stft is not None and ltft is not None else None
        if key in ("idc_b1_pct", "idc_b2_pct"):
            rpm = _finite(self.stock_rpm)
            pw = self._eng("injection_0" if key.endswith("b1_pct") else "injection_1")
            return pw * rpm / 1200.0 if rpm is not None and pw is not None else None
        return None


def _sample_row(
    bindings: tuple[FieldBinding, ...],
    start_epoch: float,
    tracker: TelemetryStreamTracker,
    elapsed: float,
) -> tuple[int | float, ...]:
    out: list[int | float] = []
    for b in bindings:
        if b.source_kind == "synthetic":
            out.append(math.floor(start_epoch + elapsed + 1e-9) if b.source == "date" else elapsed)
        elif b.source_kind == "attribute":
            out.append(_numeric(tracker.attribute_value(b.source)))
        elif b.source_kind == "watch":
            out.append(_numeric(tracker.watch_raw.get(b.source.removeprefix("watch:"), math.nan)))
        else:
            out.append(_numeric(tracker.raw.get(b.source, math.nan)))
    return tuple(out)


class TelemetryMlgRecorder:
    """Write atomic MLVLG v2 files from streaming telemetry snapshots."""

    def __init__(
        self,
        output: Path,
        start_epoch: float,
        *,
        force: bool = False,
        schema_path: Path = DEFAULT_SCHEMA,
        watch_session: can_telemetry.WatchSession | None = None,
    ) -> None:
        if not math.isfinite(start_epoch) or start_epoch < 0:
            raise ValueError(f"invalid recording start time: {start_epoch!r}")
        self.output, self.start_epoch, self.force = Path(output), float(start_epoch), force
        self.watch_session = watch_session
        self.bindings = build_bindings(schema_path, watch_session=watch_session)
        self.fields = tuple(b.spec for b in self.bindings)
        self.output_existed = self.output.exists()
        if self.output_existed and not force:
            raise FileExistsError(f"output already exists: {self.output}")
        self.output.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix=f".{self.output.name}.", suffix=".tmp", dir=self.output.parent
        )
        self.temporary = Path(tmp)
        stream = os.fdopen(fd, "wb")
        try:
            writer = mlvlg.StreamWriter(stream, self.fields, math.floor(self.start_epoch))
        except Exception:
            stream.close()
            self.temporary.unlink(missing_ok=True)
            raise
        self._stream, self._writer = stream, writer
        self.event_records = self.bridge_records = self.marker_records = 0
        self._last_elapsed: float | None = None
        self._last_values: tuple[int | float, ...] | None = None
        self._closed = False
        self.retained_path: Path | None = self.temporary
        self.close_error: OSError | None = None

    def append(self, tracker: TelemetryStreamTracker, elapsed_seconds: float) -> None:
        if self._closed:
            raise ValueError("recording is already closed")
        if not math.isfinite(elapsed_seconds) or elapsed_seconds < 0:
            raise ValueError(f"invalid recording elapsed time: {elapsed_seconds!r}")
        if self._last_elapsed is not None and elapsed_seconds < self._last_elapsed:
            raise ValueError(
                f"recording time decreased from {self._last_elapsed} to {elapsed_seconds}"
            )
        values = _sample_row(self.bindings, self.start_epoch, tracker, elapsed_seconds)
        try:
            if self._last_elapsed is not None and self._last_values is not None:
                bridge = self._last_elapsed + MAX_GAP_SECONDS
                while bridge < elapsed_seconds - 1e-12:
                    row = list(self._last_values)
                    row[0], row[1] = math.floor(self.start_epoch + bridge + 1e-9), bridge
                    self._writer.write(tuple(row), bridge)
                    self.bridge_records += 1
                    bridge += MAX_GAP_SECONDS
            self._writer.write(values, elapsed_seconds)
            self.event_records += 1
            self._last_elapsed, self._last_values = elapsed_seconds, values
            if self._writer.data_records % SYNC_RECORD_INTERVAL == 0:
                self._stream.flush()
                os.fsync(self._stream.fileno())
        except (OSError, ValueError):
            self.abort()
            raise

    def _validate_and_publish(self) -> None:
        val = mlvlg.validate_mlg(self.temporary)
        if (val.fields, val.record_length, val.data_records, val.marker_records) != (
            len(self.fields),
            self._writer.record_length,
            self._writer.data_records,
            self._writer.marker_records,
        ):
            raise mlvlg.MlvlgError("validated MLVLG layout differs from the writer")
        if self.force:
            self.temporary.replace(self.output)
        else:
            os.link(self.temporary, self.output)
            self.temporary.unlink()
        self.retained_path = self.output.absolute()
        if self.watch_session is not None:
            watch_sidecar_path(self.output).write_text(
                json.dumps(self.watch_session.to_dict(), indent=2) + "\n", encoding="utf-8"
            )

    def close(self) -> RecordingSummary:
        if self._closed:
            raise ValueError("recording is already closed")
        self._closed = True
        try:
            self._stream.flush()
            os.fsync(self._stream.fileno())
            self._stream.close()
        except OSError:
            self.abort()
            raise
        if self.event_records == 0:
            self.temporary.unlink(missing_ok=True)
            self.retained_path = None
            return RecordingSummary(
                self.output,
                self.output_existed,
                len(self.fields),
                0,
                0,
                self._writer.record_length,
                self.output.stat().st_size if self.output.exists() else 0,
            )
        try:
            self._validate_and_publish()
        except Exception:
            self.abort()
            raise
        return RecordingSummary(
            self.output,
            self.output_existed,
            len(self.fields),
            self.event_records,
            self.bridge_records,
            self._writer.record_length,
            self.output.stat().st_size,
            self.marker_records,
        )

    def abort(self) -> Path | None:
        self._closed = True
        try:
            self._stream.close()
        except OSError as error:
            self.close_error = error
        return self.retained_path


def read_mlg_recording(
    path: Path | str, *, extra_sources: Mapping[str, str] | None = None
) -> MlgRecording:
    """Decode every data block of an MLVLG v2 file into raw columns by source."""
    path = Path(path)
    mlvlg.validate_mlg(path)
    fields = mlvlg.read_fields(path)
    data = path.read_bytes()
    _sig, _ver, _stamp, _info, begin, length, _count = struct.unpack(
        ">6sHIIIHH", data[: mlvlg.MLG_HEADER_SIZE]
    )
    record_struct = struct.Struct(
        ">" + "".join(mlvlg.FIELD_STRUCTS[f.field_type][1:] for f in fields)
    )
    names = {**_LEGACY_CHANNEL_SOURCES, **{b.spec.name: b.source for b in build_bindings()}}
    if extra_sources is not None:
        names.update(extra_sources)
    columns: dict[str, list[float]] = {}
    sources = [names.get(f.name.replace("*", "")) for f in fields]
    for src in sources:
        if src is not None:
            columns[src] = []
    offset, records = begin, 0
    while offset < len(data):
        if data[offset] == 0:
            for src, val in zip(
                sources, record_struct.unpack(data[offset + 4 : offset + 4 + length]), strict=True
            ):
                if src is not None:
                    columns[src].append(float(val))
            records += 1
            offset += 4 + length + 1
        else:
            offset += 4 + mlvlg.MLG_MARKER_MESSAGE_SIZE
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return MlgRecording(path=path, sha256=digest, record_count=records, columns=columns)
