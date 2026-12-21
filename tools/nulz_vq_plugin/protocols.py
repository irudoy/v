"""VQ HR CAN Telemetry v3, stock Nissan CAN decoder, and Nissan NCS/KWP2000 protocols.

Built strictly on ``nulz.sdk`` and ``nulz.protocols.uds`` with zero dependencies
on repository-internal packages.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import struct
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from nulz.protocols.uds import (
    UDS_DDDI_DEFAULT_ID,
    UDS_DEFAULT_RX_ID,
    UDS_DEFAULT_TX_ID,
    UDS_STANDARD_INFO_DIDS,
    UdsDidSpec,
    UdsProtocol,
    UdsSession,
)
from nulz.sdk import (
    DtcEntry,
    EcuInfo,
    IsoTpRequestClient,
    NegativeResponseError,
    ProtocolCapabilities,
    ProtocolError,
    ProtocolParameter,
    ProtocolProvider,
    ProtocolSample,
    ProtocolSession,
    TransportConnection,
    decode_j2012_dtc,
)
from nulz.transport.isotp import IsoTpTimeoutError

from .data_pack import VqDataPack, discover_default_data_pack

VQ_TELEMETRY_V3_PROTOCOL_ID = "vq-telemetry-v3"
VQ_CAN_DECODER_ID = "nulz.vq.can_v3"
NISSAN_NCS_PROTOCOL_ID = "nissan_ncs"

VQ_DEFAULT_CAN_ID = 0x6F0
VQ_DYNAMIC_WATCH_OFFSET = 9
VQ_LIVE_TUNING_RESPONSE_OFFSET = 0x0E
VQ_CONTROL_OFFSET = 0x0F

VQ_STOCK_CAN_IDS: tuple[int, ...] = (
    0x002,
    0x160,
    0x174,
    0x176,
    0x177,
    0x180,
    0x182,
    0x239,
    0x280,
    0x284,
    0x285,
    0x2A0,
    0x2B4,
    0x354,
    0x421,
    0x551,
)

NISSAN_NCS_SESSION_DEFAULT = 0x81
NISSAN_NCS_SESSION_EXTENDED = 0xC0
NISSAN_NCS_SESSION_ENGINEERING = 0xFB
NISSAN_DYNAMIC_LID = 0x81
NISSAN_DYNAMIC_LID_MAX_BYTES = 62
NISSAN_DYNAMIC_TXM_SINGLE = 0x04
NISSAN_DYNAMIC_TXM_CONTINUOUS = 0x06
NISSAN_WORK_SUPPORT_APPLY = 0x00
NISSAN_WORK_SUPPORT_STORE = 0x55
NISSAN_WORK_SUPPORT_FINISH = 0xFF

_DISPLAY_UNITS: dict[str, str] = {"percent": "%", "ratio": "", "count": "cnt"}

_SELECTOR_LEVER_MAP: dict[int, str] = {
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

_ASCD_BUTTON_MAP: dict[int, str] = {
    0x20: "RELEASE",
    0x10: "RES",
    0x08: "SET",
    0x02: "CANCEL",
    0x01: "MAIN",
}


def _engineering_key(raw_name: str) -> str:
    return raw_name[:-4] if raw_name.endswith("_raw") else raw_name


def _display_unit(field: Mapping[str, Any]) -> str:
    dashboard = field.get("dashboard") or {}
    if isinstance(dashboard, Mapping) and dashboard.get("unit"):
        return str(dashboard["unit"])
    raw_u = str(field.get("unit") or "")
    return _DISPLAY_UNITS.get(raw_u, raw_u)


def _word_pair(data: bytes) -> tuple[int, int]:
    return (data[0] << 4) | (data[1] >> 4), ((data[1] & 0x0F) << 8) | data[2]


def _wheel_speed(raw: int) -> float | None:
    return None if raw == 0xFFFF else raw / 200.0


def _clean_ascii(raw: bytes) -> str:
    return bytes(b for b in raw if 0x20 <= b <= 0x7E).decode("ascii", errors="ignore").strip()


def _decode_kwp_dtc_status_label(status_byte: int) -> str:
    """Decode ISO 14230-3 KWP2000 statusOfDTC (with UDS low-bit fallback)."""
    st = int(status_byte) & 0xFF
    storage = (st >> 5) & 0x03
    if storage == 0x03:
        return "active"
    if storage == 0x02 or (st & 0x80):
        return "confirmed"
    if storage == 0x01:
        return "pending"
    if st & 0x08:
        return "confirmed"
    if st & 0x04:
        return "pending"
    if st & 0x01:
        return "active"
    return "stored"


@dataclass(frozen=True)
class _StockChannelSpec:
    key: str
    label: str
    group: str
    unit: str = ""
    digits: int = 1
    numeric: bool = True


_STOCK_CHANNEL_SPECS: tuple[_StockChannelSpec, ...] = (
    _StockChannelSpec("rpm", "Engine speed", "Engine", "RPM", 0, True),
    _StockChannelSpec("stock_rpm", "Stock CAN RPM", "Stock CAN", "RPM", 0, True),
    _StockChannelSpec("vehicle_speed_kmh", "Vehicle speed", "Vehicle", "km/h", 1, True),
    _StockChannelSpec("coolant", "Coolant temperature", "Temperatures", "degC", 0, True),
    _StockChannelSpec("coolant_551_c", "Coolant temperature 0x551", "Temperatures", "degC", 0, True),
    _StockChannelSpec("app_180_pct", "Accelerator pedal 0x180", "Throttle", "%", 1, True),
    _StockChannelSpec("throttle_monitor_182", "Throttle monitor 0x182", "Throttle", "cnt", 0, True),
    _StockChannelSpec("mil_on_551", "MIL active", "Diagnostics", "", 0, True),
    _StockChannelSpec("gear", "Selector", "Transmission", "", 0, False),
    _StockChannelSpec("tcm_gear", "TCM gear", "Transmission", "", 0, True),
    _StockChannelSpec("tcm_target_gear", "TCM target gear", "Transmission", "", 0, True),
    _StockChannelSpec("tcm_output_speed", "TCM output speed", "Transmission", "cnt", 0, True),
    _StockChannelSpec("tcm_turbine_speed", "TCM turbine speed", "Transmission", "cnt", 0, True),
    _StockChannelSpec("tcm_speed_ratio", "TCM speed ratio", "Transmission", "ratio", 4, True),
    _StockChannelSpec("can_actual_torque", "CAN actual torque", "Torque", "cnt", 0, True),
    _StockChannelSpec("can_request", "CAN request torque", "Torque", "cnt", 0, True),
    _StockChannelSpec("can_limited_request", "CAN limited request", "Torque", "cnt", 0, True),
    _StockChannelSpec("can_parallel_torque", "CAN parallel torque", "Torque", "cnt", 0, True),
    _StockChannelSpec("ascd_button", "ASCD button", "Context", "", 0, False),
    _StockChannelSpec("dashboard_state", "Dashboard state", "Context", "", 0, True),
    _StockChannelSpec("wheel_speed_fl_kmh", "Wheel speed FL", "Vehicle dynamics", "km/h", 2, True),
    _StockChannelSpec("wheel_speed_fr_kmh", "Wheel speed FR", "Vehicle dynamics", "km/h", 2, True),
    _StockChannelSpec("wheel_speed_rl_kmh", "Wheel speed RL", "Vehicle dynamics", "km/h", 2, True),
    _StockChannelSpec("wheel_speed_rr_kmh", "Wheel speed RR", "Vehicle dynamics", "km/h", 2, True),
    _StockChannelSpec("vehicle_speed_284_kmh", "Vehicle speed 0x284", "Vehicle dynamics", "km/h", 2, True),
    _StockChannelSpec("steering_angle_deg", "Steering angle", "Vehicle dynamics", "deg", 1, True),
    _StockChannelSpec("steering_rate_raw", "Steering rate", "Vehicle dynamics", "raw", 0, True),
    _StockChannelSpec("lateral_g", "Lateral G", "Vehicle dynamics", "g", 3, True),
    _StockChannelSpec("yaw_rate_deg_s", "Yaw rate", "Vehicle dynamics", "deg/s", 2, True),
    _StockChannelSpec("brake_pressure_raw", "Brake pressure", "Vehicle dynamics", "raw", 0, True),
    _StockChannelSpec("brake_switch", "Brake switch", "Vehicle dynamics", "", 0, True),
    _StockChannelSpec("vdc_status_raw", "VDC status", "Vehicle dynamics", "raw", 0, True),
)


def decode_stock_nissan_frame(can_id: int, data: bytes) -> dict[str, Any]:
    """Decode one standard 11-bit stock Nissan powertrain/chassis CAN frame."""
    if can_id == 0x002 and len(data) >= 3:
        angle = int.from_bytes(data[0:2], "little", signed=True) * 0.1
        return {"steering_angle_deg": angle, "steering_rate_raw": data[2]}
    if can_id == 0x160 and len(data) >= 3:
        a, b = _word_pair(data[:3])
        return {
            "can_limited_request": None if a == 4095 else a,
            "can_parallel_torque": None if b == 4095 else b,
        }
    if can_id == 0x174 and len(data) >= 4:
        a, b = _word_pair(data)
        cur = data[3] & 0x0F
        target = (data[3] >> 4) & 0x0F
        return {
            "tcm_gear": cur if 1 <= cur <= 7 else None,
            "tcm_target_gear": target if 1 <= target <= 7 else None,
            "tcm_word_a": a,
            "tcm_word_b": b,
            "tcm_status": (data[4] >> 5) if len(data) >= 5 else None,
        }
    if can_id == 0x176 and len(data) >= 4:
        output = int.from_bytes(data[:2], "big")
        turbine = int.from_bytes(data[2:4], "big")
        return {
            "tcm_output_speed": output,
            "tcm_turbine_speed": turbine,
            "tcm_speed_ratio": (output / turbine) if turbine else None,
        }
    if can_id == 0x177 and len(data) >= 6:
        return {
            "tcm_gear_phase": data[2] & 0x07,
            "tcm_reduction": data[4],
            "tcm_shift_code": 15 if (data[5] & 0x80) else ((data[5] >> 3) & 0x0F),
        }
    if can_id == 0x180 and len(data) >= 5:
        rpm_raw = int.from_bytes(data[0:2], "big")
        rpm_val = None if rpm_raw == 0xFFFF else rpm_raw / 8.0
        a, b = _word_pair(data[2:5])
        out: dict[str, Any] = {
            "rpm": rpm_val,
            "stock_rpm": rpm_val,
            "can_actual_torque": None if a == 4095 else a,
            "can_request": None if b == 4095 else b,
        }
        if len(data) >= 7:
            app_raw = (data[5] << 2) | (data[6] >> 6)
            out["app_180_pct"] = app_raw / 8.0
        return out
    if can_id == 0x182 and len(data) >= 5:
        return {"throttle_monitor_182": data[4]}
    if can_id == 0x239 and len(data) >= 4:
        raw_btn = data[3]
        return {"ascd_button": _ASCD_BUTTON_MAP.get(raw_btn, f"0x{raw_btn:02X}")}
    if can_id == 0x280 and len(data) >= 6:
        raw_vss = int.from_bytes(data[4:6], "big")
        return {"vehicle_speed_kmh": None if raw_vss == 0xFFFF else raw_vss * 0.01}
    if can_id == 0x284 and len(data) >= 6:
        fl = int.from_bytes(data[0:2], "big")
        fr = int.from_bytes(data[2:4], "big")
        vss = int.from_bytes(data[4:6], "big")
        return {
            "wheel_speed_fl_kmh": _wheel_speed(fl),
            "wheel_speed_fr_kmh": _wheel_speed(fr),
            "vehicle_speed_284_kmh": None if vss == 0xFFFF else vss / 100.0,
        }
    if can_id == 0x285 and len(data) >= 4:
        rl = int.from_bytes(data[0:2], "big")
        rr = int.from_bytes(data[2:4], "big")
        return {
            "wheel_speed_rl_kmh": _wheel_speed(rl),
            "wheel_speed_rr_kmh": _wheel_speed(rr),
        }
    if can_id == 0x2A0 and len(data) >= 5:
        lat_raw = int.from_bytes(data[1:3], "big")
        yaw_raw = int.from_bytes(data[3:5], "big")
        return {
            "lateral_g": -(lat_raw - 0x8000) * 0.005,
            "yaw_rate_deg_s": -(yaw_raw - 0x8000) * 0.20,
        }
    if can_id == 0x2B4 and len(data) >= 2:
        return {"brake_pressure_raw": int.from_bytes(data[0:2], "big")}
    if can_id == 0x354 and len(data) >= 7:
        return {
            "vdc_status_raw": data[5],
            "brake_switch": (data[6] >> 4) & 1,
        }
    if can_id == 0x421 and len(data) >= 1:
        return {"gear": _SELECTOR_LEVER_MAP.get(data[0], "TRANSITION")}
    if can_id == 0x551 and len(data) >= 4:
        ect = float(data[0] - 40)
        out = {
            "coolant": ect,
            "coolant_551_c": ect,
            "mil_on_551": (data[3] >> 5) & 1,
        }
        if len(data) >= 6:
            out["dashboard_state"] = data[5]
        return out
    return {}


class VqCanFrameDecoder:
    """``CanFrameDecoderProvider`` decoding VQ Telemetry v3 (0x6F0..0x6F9) and stock Nissan CAN."""

    decoder_id: str = VQ_CAN_DECODER_ID
    display_name: str = "VQ HR CAN Telemetry v3 (0x6F0..0x6F9 + Stock Nissan CAN)"
    priority: int = 20

    def __init__(
        self,
        *,
        base_can_id: int = VQ_DEFAULT_CAN_ID,
        data_pack: VqDataPack | None = None,
    ) -> None:
        self.base_can_id = int(base_can_id) & 0x7FF
        self._data_pack = data_pack or discover_default_data_pack()
        self._schema: dict[str, Any] | None = None
        self._fields_by_frame: dict[int, tuple[Mapping[str, Any], ...]] = {}
        self._frame_count: int = 9
        self._watch_offset: int = VQ_DYNAMIC_WATCH_OFFSET
        self._control_commands: dict[str, bytes] = {
            "start": bytes.fromhex("0100000000004BB0"),
            "stop": bytes.fromhex("0200000000008550"),
            "autostart_on": bytes.fromhex("0301000000006AA1"),
            "autostart_off": bytes.fromhex("030000000000C0F0"),
            "watch_clear": bytes.fromhex("1000000000001494"),
        }
        self._expected_protocol_version: int = 3
        self._expected_schema_crc16: int = 0
        self._reported_protocol_version: int | None = None
        self._reported_schema_crc16: int | None = None
        self._schema_verified: bool = False
        self._latest_values: dict[str, Any] = {}
        self._watch_generation: int | None = None
        self._watch_groups: tuple[tuple[Mapping[str, Any], ...], ...] = ()
        self._load_schema()

    def _load_schema(self) -> None:
        schema = self._data_pack.load_telemetry_schema()
        self._schema = schema
        self._fields_by_frame = {}
        if not isinstance(schema, Mapping):
            return
        frames = schema.get("frames")
        if isinstance(frames, list) and frames:
            self._frame_count = len(frames)
        watch = schema.get("watch")
        if isinstance(watch, Mapping) and isinstance(watch.get("frame_offset"), int):
            self._watch_offset = int(watch["frame_offset"])
        if isinstance(schema.get("protocol_version"), int):
            self._expected_protocol_version = int(schema["protocol_version"])
        raw_crc = schema.get("schema_crc16")
        if isinstance(raw_crc, (int, str)):
            try:
                self._expected_schema_crc16 = int(raw_crc, 0) if isinstance(raw_crc, str) else int(raw_crc)
            except ValueError:
                pass
        ctrl = schema.get("control")
        if isinstance(ctrl, Mapping) and isinstance(ctrl.get("commands"), Mapping):
            for cmd_name, hex_val in ctrl["commands"].items():
                if isinstance(hex_val, str):
                    try:
                        self._control_commands[str(cmd_name)] = bytes.fromhex(hex_val)
                    except ValueError:
                        pass
        grouped: dict[int, list[Mapping[str, Any]]] = {}
        for fld in schema.get("fields", ()):
            if not isinstance(fld, Mapping):
                continue
            fidx = fld.get("frame")
            if isinstance(fidx, int):
                grouped.setdefault(fidx, []).append(fld)
        self._fields_by_frame = {
            fidx: tuple(sorted(rows, key=lambda r: int(r.get("offset", 0))))
            for fidx, rows in grouped.items()
        }

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._load_schema()

    def set_watch_session(
        self,
        generation: int | None,
        groups: Sequence[Sequence[Mapping[str, Any]]] = (),
    ) -> None:
        self._watch_generation = None if generation is None else (int(generation) & 0x3F)
        self._watch_groups = tuple(tuple(dict(slot) for slot in grp) for grp in groups)

    @property
    def expected_identity(self) -> tuple[int, int]:
        return (self._expected_protocol_version, self._expected_schema_crc16)

    @property
    def reported_identity(self) -> tuple[int, int] | None:
        if self._reported_protocol_version is None or self._reported_schema_crc16 is None:
            return None
        return (self._reported_protocol_version, self._reported_schema_crc16)

    @property
    def schema_verified(self) -> bool:
        return self._schema_verified

    def supported_can_ids(self) -> frozenset[int]:
        telem_ids = {self.base_can_id + i for i in range(self._frame_count)}
        telem_ids.add(self.base_can_id + self._watch_offset)
        return frozenset(telem_ids | set(VQ_STOCK_CAN_IDS))

    def can_handle_frame(self, can_id: int, *, is_extended_id: bool = False) -> bool:
        if is_extended_id:
            return False
        return can_id in self.supported_can_ids()

    def reset(self) -> None:
        self._reported_protocol_version = None
        self._reported_schema_crc16 = None
        self._schema_verified = False
        self._latest_values.clear()

    def _decode_schema_field(self, field: Mapping[str, Any], payload: bytes) -> tuple[str, Any]:
        raw_name = str(field["name"])
        key = _engineering_key(raw_name)
        offset = int(field["offset"])
        width = int(field["width"])
        signed = bool(field.get("signed", False))
        raw_int = int.from_bytes(payload[offset : offset + width], "big", signed=signed)

        conv = field.get("conversion")
        if isinstance(conv, Mapping):
            factor = float(conv.get("factor", 1.0))
            bias = float(conv.get("offset", 0.0))
            return key, float(raw_int) * factor + bias

        values_map = field.get("values")
        if isinstance(values_map, Mapping):
            str_k = str(raw_int)
            if str_k in values_map:
                return key, values_map[str_k]

        bits_map = field.get("bits")
        if isinstance(bits_map, Mapping):
            active = [
                str(label)
                for bit_idx, label in sorted(bits_map.items(), key=lambda kv: int(kv[0]))
                if raw_int & (1 << int(bit_idx))
            ]
            return key, (" | ".join(active) if active else "NONE")

        return key, raw_int

    def _decode_watch_frame(self, payload: bytes) -> dict[str, Any]:
        if len(payload) != 8 or self._watch_generation is None:
            return {}
        header = payload[0]
        gen = header & 0x3F
        sub_group = (header >> 6) & 0x03
        if gen != self._watch_generation or sub_group >= len(self._watch_groups):
            return {}
        out: dict[str, Any] = {}
        offset = 1
        for slot in self._watch_groups[sub_group]:
            width = int(slot.get("width", 1))
            if offset + width > 8:
                break
            val = int.from_bytes(
                payload[offset : offset + width],
                "big",
                signed=bool(slot.get("signed", False)),
            )
            name = str(slot.get("name", f"slot_{offset}"))
            out[f"watch:{name}"] = val
            offset += width
        return out

    def _compute_derived(self, updated: dict[str, Any]) -> None:
        vals = self._latest_values
        af_factor = vals.get("af_state_factor")
        if isinstance(af_factor, (int, float)) and af_factor > 0.1:
            updated["target_afr"] = 14.7 / float(af_factor)
        inj0 = vals.get("injection_0")
        inj1 = vals.get("injection_1")
        if isinstance(inj0, (int, float)) and isinstance(inj1, (int, float)):
            updated["injection_average_ms"] = (float(inj0) + float(inj1)) * 0.5
        for bank in ("b1", "b2"):
            stft = vals.get(f"stft_{bank}")
            ltft = vals.get(f"ltft_{bank}")
            if isinstance(stft, (int, float)) and isinstance(ltft, (int, float)):
                updated[f"total_fuel_trim_{bank}_pct"] = float(stft) + float(ltft)
        fl = vals.get("wheel_speed_fl_kmh")
        fr = vals.get("wheel_speed_fr_kmh")
        rl = vals.get("wheel_speed_rl_kmh")
        rr = vals.get("wheel_speed_rr_kmh")
        if all(isinstance(v, (int, float)) for v in (fl, fr, rl, rr)):
            front_avg = (float(fl) + float(fr)) * 0.5
            rear_avg = (float(rl) + float(rr)) * 0.5
            if front_avg > 1.0:
                updated["rear_wheel_slip_pct"] = ((rear_avg - front_avg) / front_avg) * 100.0

    def decode_frame(
        self,
        can_id: int,
        data: bytes,
        *,
        is_extended_id: bool = False,
        timestamp: float = 0.0,
    ) -> Mapping[str, Any] | None:
        del timestamp
        if is_extended_id:
            return None
        payload = bytes(data)
        decoded: dict[str, Any] = {}

        if self.base_can_id <= can_id < self.base_can_id + self._frame_count:
            if len(payload) != 8:
                return None
            frame_idx = can_id - self.base_can_id
            fields = self._fields_by_frame.get(frame_idx, ())
            for fld in fields:
                k, v = self._decode_schema_field(fld, payload)
                decoded[k] = v
            if "protocol_version" in decoded and "schema_crc16" in decoded:
                pv = decoded["protocol_version"]
                crc = decoded["schema_crc16"]
                if isinstance(pv, int) and isinstance(crc, int):
                    self._reported_protocol_version = pv
                    self._reported_schema_crc16 = crc
                    self._schema_verified = (
                        pv == self._expected_protocol_version
                        and crc == self._expected_schema_crc16
                    )
        elif can_id == self.base_can_id + self._watch_offset:
            decoded = self._decode_watch_frame(payload)
        elif can_id in VQ_STOCK_CAN_IDS:
            decoded = decode_stock_nissan_frame(can_id, payload)
        else:
            return None

        if not decoded:
            return None
        for k, v in decoded.items():
            if v is not None:
                self._latest_values[k] = v
        self._compute_derived(decoded)
        for k, v in decoded.items():
            if v is not None:
                self._latest_values[k] = v
        return decoded

    def start_stream(self, connection: Any, **options: Any) -> bool:
        del options
        cmd = self._control_commands.get("start")
        if cmd is None or not hasattr(connection, "send_frame"):
            return False
        connection.send_frame(self.base_can_id + VQ_CONTROL_OFFSET, cmd)
        return True

    def stop_stream(self, connection: Any) -> None:
        cmd = self._control_commands.get("stop")
        if cmd is not None and hasattr(connection, "send_frame"):
            connection.send_frame(self.base_can_id + VQ_CONTROL_OFFSET, cmd)

    def handle_control(self, command: str, payload: Any = None) -> bytes | None:
        del payload
        return self._control_commands.get(str(command or "").strip().lower())


class VqTelemetryV3Session(ProtocolSession):
    """ProtocolSession binding a CAN transport to ``VqCanFrameDecoder``."""

    protocol_id = VQ_TELEMETRY_V3_PROTOCOL_ID

    def __init__(
        self,
        connection: TransportConnection,
        *,
        can_id: int = VQ_DEFAULT_CAN_ID,
        data_pack: VqDataPack | None = None,
        parameters: tuple[ProtocolParameter, ...] = (),
    ) -> None:
        super().__init__(connection)
        self.can_id = int(can_id) & 0x7FF
        self.data_pack = data_pack or discover_default_data_pack()
        self._parameters = parameters
        self.decoder = VqCanFrameDecoder(
            base_can_id=self.can_id,
            data_pack=self.data_pack,
        )

    def available_parameters(self) -> tuple[ProtocolParameter, ...]:
        return self._parameters

    def read_ecu_info(self, *, timeout_s: float = 1.0) -> EcuInfo:
        """Probe ECU calibration/part identity via OBD 09 04 -> Nissan 21 10 -> 10 C0 / 21 10."""
        client = IsoTpRequestClient(
            self.connection,
            tx_id=UDS_DEFAULT_TX_ID,
            rx_id=UDS_DEFAULT_RX_ID,
            pad_byte=0x00,
        )
        per_step = max(0.05, min(0.4, float(timeout_s) / 3.0))
        # 1. Try OBD-II Mode 09 PID 04 (Calibration ID)
        try:
            resp = client.request(b"\x09\x04", timeout_s=per_step, handle_nrc78=False)
            if len(resp) >= 4 and resp[0] == 0x49 and resp[1] == 0x04:
                cal = _clean_ascii(resp[3:])
                if cal:
                    return EcuInfo(
                        protocol_id=self.protocol_id,
                        cal_id=cal,
                        ecu_id=cal,
                    )
        except Exception:
            pass
        # 2. Try Nissan KWP2000 0x21 0x10 (optionally opening 0x10 0xC0 session first)
        session_opened = False
        try:
            for open_ncs in (False, True):
                if open_ncs:
                    try:
                        sresp = client.request(
                            bytes((0x10, NISSAN_NCS_SESSION_EXTENDED)),
                            timeout_s=per_step,
                        )
                        if len(sresp) >= 2 and sresp[0] == 0x50:
                            session_opened = True
                    except Exception:
                        break
                try:
                    resp = client.request(b"\x21\x10", timeout_s=per_step)
                    if len(resp) >= 3 and resp[0] == 0x61 and resp[1] == 0x10:
                        txt = _clean_ascii(resp[2:]) or resp[2:].hex().upper()
                        return EcuInfo(
                            protocol_id=self.protocol_id,
                            cal_id=txt,
                            ecu_id=txt,
                            part_number=txt,
                        )
                except Exception:
                    continue
        finally:
            if session_opened:
                try:
                    client.send_only(bytes((0x10, NISSAN_NCS_SESSION_DEFAULT)))
                except Exception:
                    pass
        return EcuInfo(protocol_id=self.protocol_id)

    def poll_once(self, *, timeout_s: float = 1.0) -> ProtocolSample:
        """Drain waiting CAN frames through ``VqCanFrameDecoder`` and return numeric channels."""
        now = time.monotonic()
        first_timeout = min(0.02, max(0.0, float(timeout_s)))
        for idx in range(32):
            try:
                frame = self.connection.recv_frame(
                    timeout_s=first_timeout if idx == 0 else 0.0
                )
            except Exception as exc:
                raise ProtocolError(f"failed to read CAN frame: {exc}") from exc
            if frame is None:
                break
            if frame.is_remote_frame or frame.is_error_frame:
                continue
            self.decoder.decode_frame(
                frame.arbitration_id,
                bytes(frame.data),
                is_extended_id=frame.is_extended_id,
                timestamp=frame.timestamp or now,
            )
        selected = self.selected_parameters() or tuple(p.key for p in self._parameters)
        values: dict[str, float] = {}
        for key in selected:
            val = self.decoder._latest_values.get(key)
            if (
                isinstance(val, (int, float))
                and not isinstance(val, bool)
                and math.isfinite(val)
            ):
                values[key] = float(val)
        return ProtocolSample(
            protocol_id=self.protocol_id,
            timestamp=now,
            values=values,
            logparam_values=dict(values),
        )


class VqTelemetryV3Protocol(ProtocolProvider):
    """ProtocolProvider for Nissan/Infiniti VQ HR CAN Telemetry v3 + Stock CAN."""

    protocol_id = VQ_TELEMETRY_V3_PROTOCOL_ID
    display_name = "VQ HR CAN Telemetry v3 (0x6F0..0x6F9 + Stock CAN)"
    capabilities = ProtocolCapabilities(
        live_polling=True,
        fast_poll=True,
        read_dtc=False,
        clear_dtc=False,
        read_ecu_info=True,
        read_memory=False,
        active_tests=False,
        work_support=False,
        supported_transports=("can",),
    )

    def __init__(self, *, data_pack: VqDataPack | None = None) -> None:
        self._data_pack = data_pack or discover_default_data_pack()
        self._cached_params: tuple[ProtocolParameter, ...] | None = None

    @property
    def data_pack(self) -> VqDataPack:
        return self._data_pack

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._cached_params = None

    def create_session(
        self,
        connection: TransportConnection,
        **options: Any,
    ) -> VqTelemetryV3Session:
        return VqTelemetryV3Session(
            connection,
            can_id=int(options.get("can_id", VQ_DEFAULT_CAN_ID)),
            data_pack=self._data_pack,
            parameters=self.supported_parameters(),
        )

    def supported_parameters(self) -> tuple[ProtocolParameter, ...]:
        if self._cached_params is not None:
            return self._cached_params
        params: list[ProtocolParameter] = []
        seen: set[str] = set()
        for spec in _STOCK_CHANNEL_SPECS:
            seen.add(spec.key)
            params.append(
                ProtocolParameter(
                    key=spec.key,
                    param_id=spec.key,
                    label=spec.label,
                    group=spec.group,
                    unit=spec.unit,
                    digits=spec.digits,
                    numeric=spec.numeric,
                    logparam=spec.key,
                )
            )
        schema = self._data_pack.load_telemetry_schema()
        if isinstance(schema, Mapping):
            for fld in schema.get("fields", ()):
                if not isinstance(fld, Mapping) or "name" not in fld:
                    continue
                key = _engineering_key(str(fld["name"]))
                if key in seen:
                    continue
                seen.add(key)
                dash = fld.get("dashboard") or {}
                label = str(
                    dash.get("panel_label") or dash.get("label") or key
                    if isinstance(dash, Mapping)
                    else key
                )
                group = str(dash.get("group") or "Telemetry") if isinstance(dash, Mapping) else "Telemetry"
                digits = int(dash.get("digits", 0)) if isinstance(dash, Mapping) else 0
                desc = str(dash.get("description") or "") if isinstance(dash, Mapping) else ""
                numeric = ("conversion" in fld) or not any(
                    tag in fld for tag in ("values", "bits", "field")
                )
                params.append(
                    ProtocolParameter(
                        key=key,
                        param_id=str(fld["name"]),
                        label=label,
                        group=group,
                        unit=_display_unit(fld),
                        digits=digits,
                        numeric=numeric,
                        description=desc,
                        logparam=key,
                    )
                )
        self._cached_params = tuple(params)
        return self._cached_params

    def metadata(self) -> Mapping[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "default_can_id": VQ_DEFAULT_CAN_ID,
            "watch_offset": VQ_DYNAMIC_WATCH_OFFSET,
            "live_tuning_response_offset": VQ_LIVE_TUNING_RESPONSE_OFFSET,
            "control_offset": VQ_CONTROL_OFFSET,
            "stock_can_ids": VQ_STOCK_CAN_IDS,
            "data_pack_id": self._data_pack.pack_id,
            "data_pack_version": self._data_pack.version,
        }


# ---------------------------------------------------------------------------
# Nissan NCS / KWP2000 Protocol (0x10 0xC0 / 0x22 / 0x21 / 0xAC / 0x30 / 0x3B)
# ---------------------------------------------------------------------------

NISSAN_NCS_STANDARD_DIDS: tuple[UdsDidSpec, ...] = (
    UdsDidSpec("rpm", "Engine Speed", "Nissan NCS / Engine", "RPM", 0, did=0x1201, length=2, scale=12.5, logparam="P8"),
    UdsDidSpec("coolant", "Coolant Temperature", "Nissan NCS / Temperatures", "degC", 1, did=0x1101, length=1, scale=1.0, offset=-50.0, logparam="P2"),
    UdsDidSpec("vss", "Vehicle Speed", "Nissan NCS / Vehicle", "km/h", 1, did=0x1102, length=1, scale=2.0, logparam="P9"),
    UdsDidSpec("battery_voltage", "Battery Voltage", "Nissan NCS / Electrical", "V", 2, did=0x1103, length=1, scale=0.08, logparam="P17"),
    UdsDidSpec("iat", "Intake Air Temperature", "Nissan NCS / Temperatures", "degC", 1, did=0x1106, length=1, scale=1.0, offset=-50.0, logparam="P11"),
    UdsDidSpec("ignition_timing", "Ignition Timing", "Nissan NCS / Ignition", "degBTDC", 1, did=0x110A, length=1, decoder=lambda b: 110.0 - float(b[0]), logparam="P10"),
    UdsDidSpec("stft_b1", "STFT Bank 1", "Nissan NCS / Fuel", "%", 1, did=0x1123, length=1, scale=1.0, offset=-100.0, logparam="P3"),
    UdsDidSpec("stft_b2", "STFT Bank 2", "Nissan NCS / Fuel", "%", 1, did=0x1124, length=1, scale=1.0, offset=-100.0, logparam="P5"),
    UdsDidSpec("ltft_b1", "LTFT Bank 1", "Nissan NCS / Fuel", "%", 1, did=0x1125, length=1, scale=1.0, offset=-100.0, logparam="P4"),
    UdsDidSpec("ltft_b2", "LTFT Bank 2", "Nissan NCS / Fuel", "%", 1, did=0x1126, length=1, scale=1.0, offset=-100.0, logparam="P6"),
    UdsDidSpec("exhaust_cvtc_b1", "Exhaust CVTC B1", "Nissan NCS / Valve Timing", "degCA", 1, did=0x1164, length=1, scale=0.5, offset=-64.0),
    UdsDidSpec("exhaust_cvtc_b2", "Exhaust CVTC B2", "Nissan NCS / Valve Timing", "degCA", 1, did=0x1165, length=1, scale=0.5, offset=-64.0),
    UdsDidSpec("exhaust_cvtc_target", "Exhaust CVTC Target", "Nissan NCS / Valve Timing", "degCA", 1, did=0x1166, length=1, scale=0.5, offset=-64.0),
    UdsDidSpec("maf_total", "Mass Air Flow", "Nissan NCS / Airflow", "g/s", 2, did=0x1209, length=2, scale=0.01, logparam="P12"),
    UdsDidSpec("exhaust_vtc_duty_b1", "Exhaust VTC Duty B1", "Nissan NCS / Valve Timing", "%", 1, did=0x122F, length=2, scale=100.0 / 1024.0),
    UdsDidSpec("exhaust_vtc_duty_b2", "Exhaust VTC Duty B2", "Nissan NCS / Valve Timing", "%", 1, did=0x1230, length=2, scale=100.0 / 1024.0),
)


class NissanNcsSession(UdsSession):
    """Nissan NCS / KWP2000 diagnostic & fast-poll session built on ``UdsSession``."""

    protocol_id = NISSAN_NCS_PROTOCOL_ID

    def __init__(
        self,
        connection: TransportConnection,
        *,
        tx_id: int = UDS_DEFAULT_TX_ID,
        rx_id: int = UDS_DEFAULT_RX_ID,
        is_extended_id: bool = False,
        use_hardware_isotp: bool | None = None,
        dids: Sequence[UdsDidSpec] = (),
        dddi_id: int = UDS_DDDI_DEFAULT_ID,
        fast_poll_mode: str = "auto",
        tester_present_interval_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        eff_dids = tuple(dids) if dids else NISSAN_NCS_STANDARD_DIDS
        super().__init__(
            connection,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_extended_id,
            use_hardware_isotp=use_hardware_isotp,
            dids=eff_dids,
            dddi_id=dddi_id,
            fast_poll_mode=fast_poll_mode,
            tester_present_interval_s=tester_present_interval_s,
            clock=clock,
            sleep=sleep,
        )
        self.protocol_id = NISSAN_NCS_PROTOCOL_ID
        self._active_session = NISSAN_NCS_SESSION_DEFAULT
        self._nissan_lid_configured_sig: tuple[tuple[str, int | None, int | None, int], ...] = ()
        self._nissan_lid_supported: bool | None = None
        # Re-index parameters under "ncs:" prefix.
        self._specs_by_key = {}
        for spec in eff_dids:
            param = spec.to_parameter(prefix="ncs")
            self._specs_by_key[param.key] = (spec, param)

    def close(self) -> None:
        with self._lock:
            was_extended = (
                self.is_open
                and self._active_session not in (0x01, NISSAN_NCS_SESSION_DEFAULT)
                and getattr(self.connection, "is_open", False)
                and not getattr(self.connection.config, "listen_only", True)
            )
            if was_extended:
                try:
                    self.uds_request(0x10, bytes((NISSAN_NCS_SESSION_DEFAULT,)), timeout_s=0.25)
                except Exception:
                    pass
            self._nissan_lid_configured_sig = ()
            self._nissan_lid_supported = None
            super().close()
            self._active_session = NISSAN_NCS_SESSION_DEFAULT

    def start_diagnostic_session(
        self,
        session_type: int | None = None,
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        sess = NISSAN_NCS_SESSION_EXTENDED if session_type is None else int(session_type)
        body = super().start_diagnostic_session(sess, timeout_s=timeout_s)
        self._nissan_lid_configured_sig = ()
        self._nissan_lid_supported = None
        return body

    def tester_present(
        self,
        *,
        suppress_response: bool = False,
        timeout_s: float = 0.5,
    ) -> None:
        with self._lock:
            sub = 0x02 if suppress_response else 0x01
            if suppress_response:
                self._client.send_only(bytes([0x3E, sub]))
            else:
                self.uds_request(0x3E, bytes([sub]), timeout_s=timeout_s)
            self._last_tester_present_at = self._clock()

    def maybe_send_tester_present(self, *, timeout_s: float = 0.5) -> bool:
        with self._lock:
            if self._active_session in (0x01, NISSAN_NCS_SESSION_DEFAULT):
                return False
            now = self._clock()
            if (
                self._last_tester_present_at is not None
                and (now - self._last_tester_present_at) < self.tester_present_interval_s
            ):
                return False
            self.tester_present(suppress_response=False, timeout_s=timeout_s)
            return True

    def read_data_by_local_identifier(
        self,
        lid: int,
        params: bytes = b"",
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        with self._lock:
            lid_byte = int(lid)
            if not (0 <= lid_byte <= 0xFF):
                raise ProtocolError(f"LID out of range (0..0xFF): {lid}")
            body = self.uds_request(
                0x21, bytes([lid_byte]) + bytes(params), timeout_s=timeout_s
            )
            if not body or body[0] != lid_byte:
                raise ProtocolError(
                    f"unexpected 0x21 response for LID 0x{lid_byte:02X}: {body.hex(' ')}"
                )
            return bytes(body[1:])

    def read_memory_by_address(
        self,
        address: int,
        size: int,
        *,
        addr_bytes: int = 4,
        size_bytes: int | None = None,
        use_alfid: bool = False,
        timeout_s: float = 1.0,
    ) -> bytes:
        if use_alfid:
            return super().read_memory_by_address(
                address,
                size,
                addr_bytes=addr_bytes,
                size_bytes=1 if size_bytes is None else size_bytes,
                timeout_s=timeout_s,
            )
        with self._lock:
            eff_size_bytes = 2 if size_bytes is None else int(size_bytes)
            addr_i = int(address)
            size_i = int(size)
            if not (1 <= addr_bytes <= 4) or not (1 <= eff_size_bytes <= 4):
                raise ProtocolError("addr_bytes and size_bytes must be in 1..4")
            req = addr_i.to_bytes(addr_bytes, "big") + size_i.to_bytes(eff_size_bytes, "big")
            return self.uds_request(0x23, req, timeout_s=timeout_s)

    def nissan_define_dynamic_lid(
        self,
        addresses: Sequence[int],
        *,
        lid: int = NISSAN_DYNAMIC_LID,
        timeout_s: float = 1.0,
    ) -> None:
        with self._lock:
            if not addresses:
                raise ProtocolError("nissan_define_dynamic_lid requires at least one byte address")
            if len(addresses) > NISSAN_DYNAMIC_LID_MAX_BYTES:
                raise ProtocolError(
                    f"Nissan dynamic LID supports at most {NISSAN_DYNAMIC_LID_MAX_BYTES} bytes"
                )
            lid_byte = int(lid) & 0xFF
            req = bytearray([lid_byte])
            for addr in addresses:
                req.append(0x83)
                req.extend(struct.pack(">I", int(addr)))
            self._nissan_lid_configured_sig = ()
            body = self.uds_request(0xAC, bytes(req), timeout_s=timeout_s)
            if not body or body[0] != lid_byte:
                raise ProtocolError(f"unexpected 0xAC response: {body.hex(' ')}")

    def nissan_read_dynamic_lid(
        self,
        *,
        lid: int = NISSAN_DYNAMIC_LID,
        txm: int = NISSAN_DYNAMIC_TXM_SINGLE,
        nrs: int = 1,
        timeout_s: float = 1.0,
    ) -> bytes:
        return self.read_data_by_local_identifier(
            lid, bytes([int(txm) & 0xFF, int(nrs) & 0xFF]), timeout_s=timeout_s
        )

    def nissan_io_control(
        self,
        lid: int,
        control_option: int,
        state: bytes = b"",
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        with self._lock:
            if getattr(self.connection.config, "listen_only", False):
                raise ProtocolError("cannot run Active Test (0x30) in listen-only mode")
            req = bytes([int(lid) & 0xFF, int(control_option) & 0xFF]) + bytes(state)
            return self.uds_request(0x30, req, timeout_s=timeout_s)

    def nissan_work_support(
        self,
        lid: int,
        value: int = 0,
        control: int = NISSAN_WORK_SUPPORT_APPLY,
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        with self._lock:
            if getattr(self.connection.config, "listen_only", False):
                raise ProtocolError("cannot access Work Support (0x3B) in listen-only mode")
            lid_byte = int(lid) & 0xFF
            if lid_byte == 0x00:
                body = self.uds_request(0x3B, b"\x00", timeout_s=timeout_s)
                if not body or body[0] != 0x00:
                    raise ProtocolError(f"unexpected 0x3B 0x00 response: {body.hex(' ')}")
                return bytes(body[1:])
            ctrl_byte = int(control)
            if ctrl_byte not in (
                NISSAN_WORK_SUPPORT_APPLY,
                NISSAN_WORK_SUPPORT_STORE,
                NISSAN_WORK_SUPPORT_FINISH,
            ):
                raise ProtocolError(f"invalid Work Support control byte 0x{ctrl_byte:X}")
            body = self.uds_request(
                0x3B, bytes([lid_byte, int(value) & 0xFF, ctrl_byte]), timeout_s=timeout_s
            )
            if not body or body[0] != lid_byte:
                raise ProtocolError(f"unexpected 0x3B response for LID 0x{lid_byte:02X}")
            return bytes(body[1:])

    def _enter_after_sales_session_best_effort(self, *, timeout_s: float = 1.0) -> None:
        if self._active_session not in (0x01, NISSAN_NCS_SESSION_DEFAULT):
            return
        try:
            self.start_diagnostic_session(NISSAN_NCS_SESSION_EXTENDED, timeout_s=timeout_s)
        except NegativeResponseError:
            # Module stays in default session when 0x10 0xC0 is not supported/needed.
            pass

    @staticmethod
    def _decode_kwp_dtc_records(body: bytes) -> list[DtcEntry]:
        if not body:
            return []
        count = min(body[0], len(body[1:]) // 3)
        records = body[1:]
        out: list[DtcEntry] = []
        for idx in range(count):
            off = idx * 3
            raw16 = (records[off] << 8) | records[off + 1]
            code = decode_j2012_dtc(raw16)
            if code is None:
                continue
            st = records[off + 2]
            out.append(
                DtcEntry(
                    code=code,
                    raw_code=raw16,
                    status=_decode_kwp_dtc_status_label(st),
                    status_byte=st,
                )
            )
        return out

    def _is_listen_only(self) -> bool:
        cfg = getattr(self.connection, "config", None)
        return True if cfg is None else bool(getattr(cfg, "listen_only", True))

    def read_dtcs(
        self,
        *,
        status_mask: int = 0xFF,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 1.0,
    ) -> list[DtcEntry]:
        with self._lock:
            if self._is_listen_only():
                raise ProtocolError("cannot read DTCs in listen-only mode")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            group_bytes = (int(group_of_dtc) & 0xFFFF).to_bytes(2, "big")
            fallback_nrcs = (0x11, 0x12, 0x13, 0x31, 0x7E, 0x7F)
            try:
                body = self.uds_request(0x17, group_bytes, timeout_s=timeout_s)
                return self._decode_kwp_dtc_records(body)
            except NegativeResponseError as exc:
                if exc.nrc not in fallback_nrcs:
                    raise
            for mask in (0x00, 0x02):
                try:
                    body = self.uds_request(0x18, bytes((mask,)) + group_bytes, timeout_s=timeout_s)
                    return self._decode_kwp_dtc_records(body)
                except NegativeResponseError as exc:
                    if exc.nrc in (0x11, 0x7F):
                        break
                    if exc.nrc not in fallback_nrcs:
                        raise
                    if exc.nrc != 0x12:
                        break
            return super().read_dtcs(status_mask=status_mask, timeout_s=timeout_s)

    def clear_dtcs(
        self,
        *,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 2.0,
    ) -> bool:
        with self._lock:
            if self._is_listen_only():
                raise ProtocolError("cannot clear DTCs in listen-only mode")
            self._enter_after_sales_session_best_effort(timeout_s=min(timeout_s, 1.0))
            grp = int(group_of_dtc)
            req = grp.to_bytes(2 if grp <= 0xFFFF else 3, "big")
            try:
                self.uds_request(0x14, req, timeout_s=timeout_s)
                return True
            except NegativeResponseError as exc:
                if grp <= 0xFFFF and exc.nrc in (0x13, 0x31):
                    self.uds_request(0x14, b"\xFF\xFF\xFF", timeout_s=timeout_s)
                    return True
                # Hitachi SH7058/SH7059 ECM gates SID 0x14 in session 0xC0 behind NATS
                # authorization (returning NRC 0x22 on a bench without BCM/key), while
                # allowing the exact same 0x14 FF 00 clear in engineering session 0x10 0xFB.
                # Restore the previous session afterward because SID 0x17/0x22/0x30/0x3B
                # are only permitted in 0xC0 (flags 0x0100 in CAN App service table).
                if (
                    exc.nrc == 0x22
                    and self._active_session != NISSAN_NCS_SESSION_ENGINEERING
                ):
                    prev_session = self._active_session
                    try:
                        self.start_diagnostic_session(
                            NISSAN_NCS_SESSION_ENGINEERING,
                            timeout_s=min(timeout_s, 1.0),
                        )
                    except (NegativeResponseError, ProtocolError, IsoTpTimeoutError):
                        raise exc from None
                    try:
                        self.uds_request(0x14, req, timeout_s=timeout_s)
                        return True
                    finally:
                        if prev_session != NISSAN_NCS_SESSION_ENGINEERING:
                            try:
                                self.start_diagnostic_session(
                                    prev_session,
                                    timeout_s=min(timeout_s, 0.5),
                                )
                            except Exception:
                                pass
                raise

    def read_ecu_info(self, *, timeout_s: float = 1.0) -> EcuInfo:
        with self._lock:
            part_number = ""
            ecu_id = ""
            saw_reply = False
            try:
                raw_id = self.read_data_by_local_identifier(0x10, timeout_s=timeout_s)
                saw_reply = True
                part_number = _clean_ascii(raw_id) or raw_id.hex().upper()
                ecu_id = part_number
            except NegativeResponseError:
                saw_reply = True
            except ProtocolError as exc:
                if not isinstance(exc.__cause__, IsoTpTimeoutError):
                    raise
            vin = ""
            cal_id = ""
            extra: dict[str, str] = {}
            for field_name, did in UDS_STANDARD_INFO_DIDS.items():
                try:
                    body = self.read_data_by_identifier([did], timeout_s=timeout_s)
                    saw_reply = True
                    if len(body) >= 2 and struct.unpack(">H", body[:2])[0] == did:
                        val = _clean_ascii(body[2:])
                        if val:
                            if field_name == "vin":
                                vin = val[:17]
                            elif field_name == "cal_id":
                                cal_id = val
                            elif field_name == "part_number" and not part_number:
                                part_number = val
                            else:
                                extra[field_name] = val
                except (NegativeResponseError, ProtocolError):
                    continue
            if not saw_reply and not (vin or cal_id or ecu_id or part_number):
                return EcuInfo(protocol_id=self.protocol_id)
            return EcuInfo(
                protocol_id=self.protocol_id,
                vin=vin,
                cal_id=cal_id,
                ecu_id=ecu_id,
                part_number=part_number,
                extra=extra,
            )


class NissanNcsProtocol(UdsProtocol):
    """ProtocolProvider for Nissan NCS / KWP2000 over ISO-TP CAN."""

    protocol_id = NISSAN_NCS_PROTOCOL_ID
    display_name = "Nissan NCS / KWP2000 (0x10 0xC0 / 0x22 / 0x21 / 0xAC)"
    capabilities = ProtocolCapabilities(
        live_polling=True,
        fast_poll=True,
        read_dtc=True,
        clear_dtc=True,
        read_ecu_info=True,
        read_memory=True,
        active_tests=True,
        work_support=True,
        supported_transports=("can", "iso15765"),
    )

    def create_session(
        self,
        connection: TransportConnection,
        **options: Any,
    ) -> NissanNcsSession:
        return NissanNcsSession(
            connection,
            tx_id=int(options.get("tx_id", UDS_DEFAULT_TX_ID)),
            rx_id=int(options.get("rx_id", UDS_DEFAULT_RX_ID)),
            is_extended_id=bool(options.get("is_extended_id", False)),
            use_hardware_isotp=options.get("use_hardware_isotp"),
            dids=tuple(options.get("dids", ())),
            dddi_id=int(options.get("dddi_id", UDS_DDDI_DEFAULT_ID)),
            fast_poll_mode=str(options.get("fast_poll_mode", "auto")),
            tester_present_interval_s=float(options.get("tester_present_interval_s", 2.0)),
        )


NISSAN_TCM_KLINE_PROTOCOL_ID = "nissan-tcm-kline"


class NissanTcmKlineSession(ProtocolSession):
    """ISO 14230-2/3 KWP2000 K-Line diagnostic session for Nissan RE5R05A Bosch MPC555 TCM."""

    protocol_id = NISSAN_TCM_KLINE_PROTOCOL_ID

    def __init__(
        self,
        connection: TransportConnection,
        *,
        target_addr: int = 0x18,
        source_addr: int = 0xF1,
        init_baudrate: int = 10_400,
        session_type: int = 0x81,
        timeout_s: float = 1.5,
        idle_before_init_s: float = 0.35,
        post_baud_delay_s: float = 0.05,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(connection)
        self.target_addr = int(target_addr) & 0xFF
        self.source_addr = int(source_addr) & 0xFF
        self.init_baudrate = int(init_baudrate)
        self.session_type = int(session_type) & 0xFF
        self.timeout_s = float(timeout_s)
        self._idle_before_init_s = float(idle_before_init_s)
        self._post_baud_delay_s = float(post_baud_delay_s)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.RLock()
        self._client: Any = None
        self._comm_started = False

    def open(self) -> None:
        with self._lock:
            from .flashers import Kwp2000KlineClient

            self._client = Kwp2000KlineClient(
                self.connection,
                target_addr=self.target_addr,
                source_addr=self.source_addr,
                init_baudrate=self.init_baudrate,
                timeout_s=self.timeout_s,
                idle_before_init_s=self._idle_before_init_s,
                post_baud_delay_s=self._post_baud_delay_s,
                clock=self._clock,
                sleep=self._sleep,
            )
            self._comm_started = False
            self._open = True

    def _is_listen_only(self) -> bool:
        cfg = getattr(self.connection, "config", None)
        return True if cfg is None else bool(getattr(cfg, "listen_only", True))

    def close(self) -> None:
        with self._lock:
            client = self._client
            was_started = self._comm_started
            self._comm_started = False
            self._client = None
            self._open = False
            if (
                client is not None
                and was_started
                and getattr(self.connection, "is_open", False)
                and not self._is_listen_only()
            ):
                try:
                    client.stop_communication()
                except Exception:
                    pass

    def _require_open_tx(self, action: str) -> Any:
        if not self._open or self._client is None:
            raise ProtocolError(f"Nissan TCM K-Line session is closed ({action})")
        if self._is_listen_only():
            raise ProtocolError(f"cannot {action} in listen-only mode")
        if not getattr(self.connection, "is_open", False):
            raise ProtocolError(f"K-Line transport connection is not open ({action})")
        return self._client

    def _ensure_started(self, *, timeout_s: float) -> Any:
        client = self._require_open_tx("communicate with TCM")
        if not self._comm_started:
            client.start_communication()
            self._comm_started = True
            # StartCommunication (0x81) already enters default session 0x81 on RE5R05A;
            # only issue 0x10 when an explicit non-default session type was requested.
            if self.session_type != 0x81:
                try:
                    client.request(
                        bytes((0x10, self.session_type)),
                        timeout_s=min(float(timeout_s), 1.0),
                    )
                except Exception:
                    pass
        return client

    def _kwp_request(self, sid: int, data: bytes = b"", *, timeout_s: float) -> bytes:
        client = self._ensure_started(timeout_s=timeout_s)
        req = bytes((sid & 0xFF,)) + bytes(data)
        resp = client.request(req, timeout_s=timeout_s)
        if not resp:
            raise ProtocolError(f"empty KWP2000 response for SID 0x{sid:02X}")
        if resp[0] == 0x7F:
            err_sid = resp[1] if len(resp) >= 2 else sid
            nrc = resp[2] if len(resp) >= 3 else 0x00
            raise NegativeResponseError(err_sid, nrc)
        expected = (sid + 0x40) & 0xFF
        if resp[0] != expected:
            raise ProtocolError(
                f"unexpected KWP2000 response SID 0x{resp[0]:02X} for request 0x{sid:02X}"
            )
        return bytes(resp[1:])

    def available_parameters(self) -> tuple[ProtocolParameter, ...]:
        return ()

    def poll_once(
        self,
        *,
        timeout_s: float = 1.0,
    ) -> ProtocolSample:
        del timeout_s
        return ProtocolSample(
            protocol_id=self.protocol_id,
            timestamp=self._clock(),
            values={},
        )

    def read_dtcs(
        self,
        *,
        status_mask: int = 0x00,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 1.5,
    ) -> list[DtcEntry]:
        with self._lock:
            self._require_open_tx("read TCM DTCs")
            group_bytes = (int(group_of_dtc) & 0xFFFF).to_bytes(2, "big")
            fallback_nrcs = (0x11, 0x12, 0x13, 0x31, 0x7E, 0x7F)
            masks = [int(status_mask) & 0xFF]
            if masks[0] == 0x00:
                masks.append(0x02)
            for mask in masks:
                try:
                    body = self._kwp_request(
                        0x18, bytes((mask,)) + group_bytes, timeout_s=timeout_s
                    )
                    return NissanNcsSession._decode_kwp_dtc_records(body)
                except NegativeResponseError as exc:
                    if exc.nrc in (0x11, 0x7F):
                        break
                    if exc.nrc not in fallback_nrcs:
                        raise
            body = self._kwp_request(0x17, group_bytes, timeout_s=timeout_s)
            return NissanNcsSession._decode_kwp_dtc_records(body)

    def clear_dtcs(
        self,
        *,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 2.0,
    ) -> bool:
        with self._lock:
            self._require_open_tx("clear TCM DTCs")
            grp = int(group_of_dtc)
            req = grp.to_bytes(2 if grp <= 0xFFFF else 3, "big")
            try:
                self._kwp_request(0x14, req, timeout_s=timeout_s)
                return True
            except NegativeResponseError as exc:
                if grp <= 0xFFFF and exc.nrc in (0x13, 0x31):
                    self._kwp_request(0x14, b"\xFF\xFF\xFF", timeout_s=timeout_s)
                    return True
                raise

    def read_ecu_info(self, *, timeout_s: float = 1.5) -> EcuInfo:
        with self._lock:
            self._require_open_tx("read TCM ECU info")
            self._ensure_started(timeout_s=timeout_s)
            part_number = ""
            extra: dict[str, str] = {}
            for label, sid, sub in (
                ("part_number", 0x1A, 0x80),
                ("hw_id", 0x1A, 0x81),
                ("cal_id", 0x1A, 0x84),
                ("nissan_id", 0x21, 0x83),
            ):
                try:
                    body = self._kwp_request(sid, bytes((sub,)), timeout_s=timeout_s)
                    payload = body[1:] if (body and body[0] == sub) else body
                    text = _clean_ascii(payload)
                    if not text:
                        continue
                    if not part_number:
                        part_number = text
                    else:
                        extra[label] = text
                except NegativeResponseError:
                    continue
                except ProtocolError:
                    continue
            return EcuInfo(
                protocol_id=self.protocol_id,
                ecu_id=part_number,
                part_number=part_number,
                extra=extra,
            )


class NissanTcmKlineProtocol(ProtocolProvider):
    """ProtocolProvider for Nissan RE5R05A 5AT TCM K-Line KWP2000 diagnostics (target 0x18)."""

    protocol_id = NISSAN_TCM_KLINE_PROTOCOL_ID
    display_name = "Nissan RE5R05A TCM K-Line KWP2000 (0x18)"
    capabilities = ProtocolCapabilities(
        read_dtc=True,
        clear_dtc=True,
        read_ecu_info=True,
        supported_transports=("kline", "iso14230"),
    )

    def create_session(
        self,
        connection: TransportConnection,
        **options: Any,
    ) -> NissanTcmKlineSession:
        return NissanTcmKlineSession(
            connection,
            target_addr=int(options.get("target_addr", 0x18)),
            source_addr=int(options.get("source_addr", 0xF1)),
            init_baudrate=int(options.get("init_baudrate", 10_400)),
            session_type=int(options.get("session_type", 0x81)),
            timeout_s=float(options.get("timeout_s", 1.5)),
        )


__all__ = [
    "NISSAN_NCS_PROTOCOL_ID",
    "NISSAN_NCS_STANDARD_DIDS",
    "NISSAN_TCM_KLINE_PROTOCOL_ID",
    "NissanNcsProtocol",
    "NissanNcsSession",
    "NissanTcmKlineProtocol",
    "NissanTcmKlineSession",
    "VQ_CAN_DECODER_ID",
    "VQ_CONTROL_OFFSET",
    "VQ_DEFAULT_CAN_ID",
    "VQ_DYNAMIC_WATCH_OFFSET",
    "VQ_LIVE_TUNING_RESPONSE_OFFSET",
    "VQ_STOCK_CAN_IDS",
    "VQ_TELEMETRY_V3_PROTOCOL_ID",
    "VqCanFrameDecoder",
    "VqTelemetryV3Protocol",
    "VqTelemetryV3Session",
    "decode_stock_nissan_frame",
]
