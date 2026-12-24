"""Synthetic CAN Telemetry v3 and stock Nissan CAN demo source for ``nulz.vq``.

Emits RX-only ``FrameRecord`` batches for ``0x6F0..0x6F8`` (or configured base
CAN ID) and all 16 stock Nissan powertrain/chassis CAN frames through the
standard ``TelemetryModel.ingest_frame() -> VqCanFrameDecoder`` pipeline.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

import nulz.sdk as _nulz_sdk  # ty: ignore[import-not-found]
from nulz_telemetry import load_telemetry_def

from .data_pack import VqDataPack, discover_default_data_pack
from .demo_model import VQ_DEMO_CYCLE_SECONDS, DriveState, build_drive_state, clamp_int
from .protocols import VQ_DEFAULT_CAN_ID

if TYPE_CHECKING:
    from collections.abc import Callable

VQ_DEMO_SOURCE_ID = "nulz.vq.can_v3_demo"
VQ_DEMO_DISPLAY_NAME = "VQ HR CAN Telemetry v3 + Stock CAN"
VQ_DEMO_DEFAULT_SCENARIO = "full_cycle"
VQ_DEMO_INTERVAL_SECONDS = 0.02

_DEFAULT_PROTOCOL_VERSION = 3
_DEFAULT_SCHEMA_CRC16 = 0x94E7
_THROTTLE_TARGET_SCALE = 0.030773387235753676

_STOCK_FAST_IDS: tuple[int, ...] = (0x180, 0x280, 0x284, 0x285, 0x2A0, 0x002)
_STOCK_MED_EVEN_IDS: tuple[int, ...] = (0x160, 0x174, 0x176, 0x182, 0x2B4)
_STOCK_MED_ODD_IDS: tuple[int, ...] = (0x177, 0x239, 0x354, 0x421, 0x551)


def _pack_msb0(buf: bytearray, bit_offset: int, bit_length: int, value: int) -> None:
    """Pack an unsigned integer using ``nulz_telemetry`` ``msb0`` bit numbering."""
    v = int(value) & ((1 << bit_length) - 1)
    for idx in range(bit_length):
        bit = (v >> (bit_length - 1 - idx)) & 1
        pos = bit_offset + idx
        byte_idx = pos >> 3
        bit_in_byte = 7 - (pos & 7)
        if bit:
            buf[byte_idx] |= 1 << bit_in_byte
        else:
            buf[byte_idx] &= ~(1 << bit_in_byte)


class _FrameLike(Protocol):
    arbitration_id: int
    data: bytes
    timestamp: float | None
    is_extended_id: bool
    dlc: int | None


def _make_frame(can_id: int, data: bytes, timestamp: float) -> _FrameLike:
    frame_cls = getattr(_nulz_sdk, "FrameRecord", None)
    if frame_cls is None:
        raise RuntimeError("nulz.sdk.FrameRecord is required by VqDemoSourceProvider")
    return cast(
        "_FrameLike",
        frame_cls(
            arbitration_id=int(can_id) & 0x7FF,
            data=bytes(data),
            timestamp=float(timestamp),
            is_extended_id=False,
            dlc=len(data),
        ),
    )


def _make_scenario_spec(
    scenario_id: str,
    label: str,
    description: str,
    duration_seconds: float,
) -> Any:  # noqa: ANN401
    spec_cls = getattr(_nulz_sdk, "DemoScenarioSpec", None)
    if spec_cls is None:
        return {
            "scenario_id": scenario_id,
            "label": label,
            "description": description,
            "duration_seconds": duration_seconds,
        }
    return spec_cls(
        scenario_id=scenario_id,
        label=label,
        description=description,
        duration_seconds=duration_seconds,
    )


def _parse_wire_int(value: object, *, minimum: int, maximum: int) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = int(text, 0)
        except ValueError:
            return None
    else:
        return None
    return parsed if minimum <= parsed <= maximum else None


def _resolve_wire_identity(data_pack: VqDataPack) -> tuple[int, int]:
    raw_doc = data_pack.load_telemetry_def()
    if raw_doc is not None:
        tdef = load_telemetry_def(raw_doc)
        if tdef.wire_identity is not None and tdef.wire_identity.expected_crc16 is not None:
            return (
                int(tdef.wire_identity.protocol_version),
                int(tdef.wire_identity.expected_crc16),
            )
    schema = data_pack.load_telemetry_schema()
    if isinstance(schema, dict):
        ver = _parse_wire_int(schema.get("protocol_version"), minimum=0, maximum=0xFF)
        crc = _parse_wire_int(schema.get("schema_crc16"), minimum=0, maximum=0xFFFF)
        if ver is not None and crc is not None:
            return ver, crc
    return _DEFAULT_PROTOCOL_VERSION, _DEFAULT_SCHEMA_CRC16


def _encode_ecu_frames(
    st: DriveState,
    *,
    seq8: int,
    protocol_version: int,
    schema_crc16: int,
) -> dict[int, bytes]:
    kin, fc = st.kin, st.fc
    return {
        0: struct.pack(
            ">BHBBbh",
            seq8 & 0xFF,
            clamp_int(st.bfs_ms * 2048.0, 0, 65535),
            clamp_int(st.normalized_load_pct / 0.78125, 0, 255),
            clamp_int(110.0 - st.apc_command_deg, 0, 255),
            clamp_int(st.final_timing_deg, -128, 127),
            clamp_int(st.knock_timing_deg * 256.0, -32768, 32767),
        ),
        1: struct.pack(
            ">HHBBBB",
            clamp_int(st.maf_total_gps * 100.0, 0, 65535),
            clamp_int(st.thr_tgt_pct / _THROTTLE_TARGET_SCALE, 0, 65535),
            clamp_int(kin.tps_pct * 2.55, 0, 255),
            kin.fuel_inhibit_mask & 0x3F,
            st.knock_count & 0xFF,
            st.knock_channel_mask & 0xFF,
        ),
        2: struct.pack(
            ">HHHBB",
            clamp_int(fc.inj_0_ms * 100.0, 0, 65535),
            clamp_int(fc.inj_1_ms * 100.0, 0, 65535),
            st.request_flow & 0xFFFF,
            st.knock_surface_raw & 0xFF,
            kin.launch_phase & 0xFF,
        ),
        3: struct.pack(
            ">HHHBB",
            clamp_int(fc.afr_b1 * 500.0, 0, 65535),
            clamp_int(fc.afr_b2 * 500.0, 0, 65535),
            clamp_int(fc.af_state_factor * 16384.0, 0, 65535),
            st.alpha_n_flow & 0xFF,
            kin.active_map_index & 0xFF,
        ),
        4: struct.pack(">hhhh", *st.knock_margins_raw),
        5: struct.pack(
            ">BBBBBBBB",
            clamp_int((fc.cvtc_in_tgt + 64.0) * 2.0, 0, 255),
            clamp_int((fc.cvtc_in_b1 + 64.0) * 2.0, 0, 255),
            clamp_int((fc.cvtc_in_b2 + 64.0) * 2.0, 0, 255),
            clamp_int(fc.cvtc_duty_b1 / 0.39, 0, 255),
            clamp_int(fc.cvtc_duty_b2 / 0.39, 0, 255),
            clamp_int((fc.cvtc_ex_tgt + 64.0) * 2.0, 0, 255),
            clamp_int((fc.cvtc_ex_b1 + 64.0) * 2.0, 0, 255),
            clamp_int((fc.cvtc_ex_b2 + 64.0) * 2.0, 0, 255),
        ),
        6: struct.pack(
            ">HHhh",
            clamp_int(st.maf_b1_v * 200.0, 0, 65535),
            clamp_int(st.maf_b2_v * 200.0, 0, 65535),
            clamp_int((fc.stft_b1_pct + 100.0) * 256.0, -32768, 32767),
            clamp_int((fc.stft_b2_pct + 100.0) * 256.0, -32768, 32767),
        ),
        7: struct.pack(
            ">BBBBhh",
            clamp_int(st.iat_c + 50.0, 0, 255),
            clamp_int(st.oil_c + 50.0, 0, 255),
            clamp_int(st.battery_v / 0.08, 0, 255),
            kin.launch_reason & 0xFF,
            clamp_int((fc.ltft_b1_pct + 100.0) * 256.0, -32768, 32767),
            clamp_int((fc.ltft_b2_pct + 100.0) * 256.0, -32768, 32767),
        ),
        8: struct.pack(
            ">BHBBBBB",
            protocol_version & 0xFF,
            schema_crc16 & 0xFFFF,
            0x01,
            0,
            0,
            0,
            0,
        ),
    }


def _encode_stock_powertrain_frames(st: DriveState) -> dict[int, bytes]:
    kin = st.kin
    b160 = bytearray(8)
    _pack_msb0(b160, 0, 12, st.can_limited_request)
    _pack_msb0(b160, 12, 12, st.can_parallel_torque)

    b174 = bytearray(8)
    _pack_msb0(b174, 0, 12, clamp_int(st.can_actual_torque * 0.5, 0, 4094))
    _pack_msb0(b174, 12, 12, clamp_int(st.can_limited_request * 0.5, 0, 4094))
    _pack_msb0(b174, 24, 4, kin.tcm_target_gear)
    _pack_msb0(b174, 28, 4, kin.tcm_gear)
    _pack_msb0(b174, 32, 3, 1 if kin.tcm_shift_flag else 0)

    b176 = struct.pack(">HHHH", st.tcm_output_speed, st.tcm_turbine_speed, 0, 0)

    b177 = bytearray(8)
    _pack_msb0(b177, 21, 3, kin.tcm_gear & 0x07)
    b177[4] = 32 if kin.tcm_shift_flag else 0
    _pack_msb0(b177, 40, 1, kin.tcm_shift_flag)
    _pack_msb0(b177, 41, 4, kin.tcm_shift_raw)

    b180 = bytearray(8)
    b180[0:2] = struct.pack(">H", clamp_int(kin.rpm * 8.0, 0, 65534))
    _pack_msb0(b180, 16, 12, st.can_actual_torque)
    _pack_msb0(b180, 28, 12, st.can_request)
    _pack_msb0(b180, 40, 10, clamp_int(kin.app_pct * 8.0, 0, 1023))

    b182 = bytearray(8)
    b182[4] = clamp_int(kin.tps_pct * 2.55, 0, 255)

    b239 = bytearray(8)
    b239[3] = kin.ascd_button & 0xFF

    b421 = bytearray(8)
    b421[0] = kin.selector_raw & 0xFF

    b551 = bytearray(8)
    b551[0] = clamp_int(st.coolant_c + 40.0, 0, 255)
    _pack_msb0(b551, 26, 1, 0)
    b551[5] = kin.dashboard_state & 0xFF

    return {
        0x160: bytes(b160),
        0x174: bytes(b174),
        0x176: b176,
        0x177: bytes(b177),
        0x180: bytes(b180),
        0x182: bytes(b182),
        0x239: bytes(b239),
        0x421: bytes(b421),
        0x551: bytes(b551),
    }


def _encode_stock_chassis_frames(st: DriveState) -> dict[int, bytes]:
    kin = st.kin
    b002 = bytearray(8)
    b002[0:2] = struct.pack("<h", clamp_int(st.steering_deg * 10.0, -32768, 32767))
    b002[2] = st.steering_rate_raw & 0xFF

    b280 = bytearray(8)
    b280[4:6] = struct.pack(">H", clamp_int(kin.vss_kmh * 100.0, 0, 65534))

    b284 = struct.pack(
        ">HHHH",
        clamp_int(st.wheel_fl_kmh * 200.0, 0, 65534),
        clamp_int(st.wheel_fr_kmh * 200.0, 0, 65534),
        clamp_int(kin.vss_kmh * 100.0, 0, 65534),
        0,
    )
    b285 = struct.pack(
        ">HHHH",
        clamp_int(st.wheel_rl_kmh * 200.0, 0, 65534),
        clamp_int(st.wheel_rr_kmh * 200.0, 0, 65534),
        0,
        0,
    )

    lat_raw = clamp_int((163.84 - st.lateral_g) / 0.005, 0, 65535)
    yaw_raw = clamp_int((6553.6 - st.yaw_rate_deg_s) / 0.2, 0, 65535)
    b2a0 = struct.pack(">BHHBBB", 0, lat_raw, yaw_raw, 0, 0, 0)
    b2b4 = struct.pack(">HHHH", kin.brake_pressure_raw & 0xFFFF, 0, 0, 0)

    b354 = bytearray(8)
    b354[5] = kin.vdc_status_raw & 0xFF
    _pack_msb0(b354, 51, 1, kin.brake_switch)

    return {
        0x002: bytes(b002),
        0x280: bytes(b280),
        0x284: b284,
        0x285: b285,
        0x2A0: b2a0,
        0x2B4: b2b4,
        0x354: bytes(b354),
    }


class VqDemoSourceProvider:
    """``DemoSourceProvider`` generating CAN Telemetry v3 (0x6F0..0x6F8) + stock Nissan frames."""

    source_id: str = VQ_DEMO_SOURCE_ID
    display_name: str = VQ_DEMO_DISPLAY_NAME
    mode: Literal["frames", "snapshots"] = "frames"
    priority: int = 20
    interval_seconds: float = VQ_DEMO_INTERVAL_SECONDS
    default_scenario: str = VQ_DEMO_DEFAULT_SCENARIO
    description: str = (
        "Deterministic 32-second VQ HR drive cycle emitting CAN Telemetry v3 frames "
        "(0x6F0..0x6F8) and all 16 stock Nissan powertrain/chassis CAN IDs."
    )

    def __init__(
        self,
        *,
        base_can_id_getter: Callable[[], int] | None = None,
        data_pack: VqDataPack | None = None,
    ) -> None:
        self._base_can_id_getter = base_can_id_getter
        self._data_pack = data_pack or discover_default_data_pack()
        self._protocol_version, self._schema_crc16 = _resolve_wire_identity(self._data_pack)
        self._tick: int = 0
        self._seq8: int = 0
        self._scenario: str = VQ_DEMO_DEFAULT_SCENARIO

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._protocol_version, self._schema_crc16 = _resolve_wire_identity(data_pack)

    def scenarios(self) -> tuple[object, ...]:
        return (
            _make_scenario_spec(
                VQ_DEMO_DEFAULT_SCENARIO,
                "VQ HR Full Drive Cycle (32s)",
                (
                    "Warm idle, ASCD MAP 1 <-> MAP 2 switching, Rolling Launch, "
                    "WOT pull with knock retard and HIGH_DETONATION, cruise S-curves, "
                    "and DFCO braking."
                ),
                VQ_DEMO_CYCLE_SECONDS,
            ),
        )

    def reset(self, *, scenario: str | None = None) -> None:
        cleaned = str(scenario or "").strip().lower()
        if cleaned and cleaned != VQ_DEMO_DEFAULT_SCENARIO:
            raise ValueError(
                f"unknown VQ demo scenario {scenario!r}; expected {VQ_DEMO_DEFAULT_SCENARIO!r}"
            )
        self._scenario = VQ_DEMO_DEFAULT_SCENARIO
        self._tick = 0
        self._seq8 = 0

    def _base_can_id(self) -> int:
        if self._base_can_id_getter is not None:
            return int(self._base_can_id_getter()) & 0x7FF
        return VQ_DEFAULT_CAN_ID

    def step(self, elapsed_s: float, dt_s: float) -> tuple[_FrameLike, ...]:
        del dt_s
        ts = max(0.0, float(elapsed_s))
        tick = self._tick
        seq8 = self._seq8 & 0xFF
        self._tick += 1
        self._seq8 = (self._seq8 + 1) & 0xFF

        base_id = self._base_can_id()
        st = build_drive_state(ts, initial_tick=(tick == 0))

        if tick == 0:
            # Emit 0x6F8 health identity first so schema_verified turns True before frame 0..7.
            ecu_offsets: tuple[int, ...] = (8, 0, 1, 2, 3, 4, 5, 6, 7)
            stock_ids: tuple[int, ...] = (
                *_STOCK_FAST_IDS,
                *_STOCK_MED_EVEN_IDS,
                *_STOCK_MED_ODD_IDS,
            )
        else:
            ecu_list = [0, 1, 2]
            ecu_list.extend((3, 5) if tick % 2 == 0 else (4, 6))
            if tick % 8 == 3:
                ecu_list.append(7)
            if tick % 8 == 7:
                ecu_list.append(8)
            ecu_offsets = tuple(ecu_list)
            stock_ids = (
                (*_STOCK_FAST_IDS, *_STOCK_MED_EVEN_IDS)
                if tick % 2 == 0
                else (*_STOCK_FAST_IDS, *_STOCK_MED_ODD_IDS)
            )

        ecu_payloads = _encode_ecu_frames(
            st,
            seq8=seq8,
            protocol_version=self._protocol_version,
            schema_crc16=self._schema_crc16,
        )
        stock_payloads = _encode_stock_powertrain_frames(st) | _encode_stock_chassis_frames(st)
        return (
            *(_make_frame(base_id + off, ecu_payloads[off], ts) for off in ecu_offsets),
            *(_make_frame(cid, stock_payloads[cid], ts) for cid in stock_ids),
        )


__all__ = [
    "VQ_DEMO_CYCLE_SECONDS",
    "VQ_DEMO_DEFAULT_SCENARIO",
    "VQ_DEMO_DISPLAY_NAME",
    "VQ_DEMO_INTERVAL_SECONDS",
    "VQ_DEMO_SOURCE_ID",
    "VqDemoSourceProvider",
]
