"""Wire-valid CAN Telemetry v3 Multi-ID and stock-bus demo generator."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from tools.logs import can_telemetry, can_telemetry_schema
from tools.logs.telemetry_model_support import (
    ASCD_BUTTON_ID,
    BASE_TICK_SECONDS,
    DASHBOARD_STATE_ID,
    KNOCK_MARGIN_IDLE,
    PRND_ID,
    STOCK_RPM_ID,
    TCM_GEAR_ID,
    VEHICLE_SPEED_ID,
    FrameRecord,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


class DemoGenerator:
    """Generate wire-valid v3 Multi-ID groups (`0x6F0..0x6F9`) and stock bus frames."""

    def __init__(
        self,
        can_id: int = can_telemetry_schema.MAX_BASE_CAN_ID,
        schema_path: Path | str = can_telemetry.DEFAULT_SCHEMA,
    ) -> None:
        self.can_id = can_id
        self.schema = can_telemetry.load_schema(schema_path)
        self.fields = can_telemetry.schema_fields(self.schema)
        self._fields_by_frame = self.schema["_fields_by_frame"]
        self._phase_frames = self.schema["_phase_frames"]
        self._watch_offset = self.schema["_watch_offset"]
        self.autostart_enabled = False
        self.autostart_saved = True
        self.stream_enabled = True
        # Dynamic Watch simulated ECU state
        self.watch_gen = 0
        self.watch_groups: tuple[tuple[tuple[int, int], ...], ...] = ()
        self.watch_div_mask = 0
        self.watch_sub_group = 0
        self._staged_gen = 0
        self._staged_slots: dict[tuple[int, int], tuple[int, int]] = {}
        self.cmd_status = 0

    def _record_cmd_error(self, code: int) -> bool:
        self._staged_gen = 0
        self._staged_slots.clear()
        rej = ((self.cmd_status >> 4) + 1) & 0x0F
        self.cmd_status = (rej << 4) | (code & 0x0F)
        return False

    def _record_cmd_ok(self) -> bool:
        self.cmd_status &= 0xF0
        return True

    def _control_simple(self, op: int, data: bytes) -> bool | None:
        if op in (
            can_telemetry_schema.OPCODE_START,
            can_telemetry_schema.OPCODE_STOP,
            can_telemetry_schema.OPCODE_WATCH_CLEAR,
        ):
            if any(data[1:6]):
                return self._record_cmd_error(3)
            if op == can_telemetry_schema.OPCODE_START:
                self.stream_enabled = True
            elif op == can_telemetry_schema.OPCODE_STOP:
                self.stream_enabled = False
            else:
                self.watch_gen = 0
                self.watch_groups = ()
                self.watch_sub_group = 0
                self._staged_gen = 0
                self._staged_slots.clear()
            return self._record_cmd_ok()
        if op == can_telemetry_schema.OPCODE_AUTOSTART:
            if any(data[2:6]) or data[1] not in (0, 1):
                return self._record_cmd_error(3)
            self.autostart_enabled = bool(data[1])
            self.autostart_saved = True
            return self._record_cmd_ok()
        return None

    def _control_watch_slot(self, data: bytes) -> bool:
        gen = data[1]
        meta = data[2]
        grp = (meta >> 6) & 0x03
        idx = (meta >> 3) & 0x07
        width = meta & 0x07
        addr24 = int.from_bytes(data[3:6], "big")
        if (
            not 1 <= gen <= 63
            or idx >= 7
            or width not in (1, 2, 4)
            or (addr24 & (width - 1)) != 0
            or not 0x00FF0000 <= addr24 <= 0x00FFC000 - width
        ):
            return self._record_cmd_error(4)
        if self._staged_gen != gen:
            self._staged_gen = gen
            self._staged_slots.clear()
        self._staged_slots[(grp, idx)] = (width, 0xFF000000 | addr24)
        return self._record_cmd_ok()

    def _control_watch_commit(self, data: bytes) -> bool:
        gen = data[1]
        div_pow2 = (data[2] >> 4) & 0x0F
        groups = data[2] & 0x0F
        counts = (
            (data[3] >> 4) & 0x0F,
            data[3] & 0x0F,
            (data[4] >> 4) & 0x0F,
            data[4] & 0x0F,
        )
        if (
            not 1 <= gen <= 63
            or gen != self._staged_gen
            or data[5] != 0
            or div_pow2 > 3
            or not 1 <= groups <= 4
        ):
            return self._record_cmd_error(5)
        built = []
        for g in range(4):
            cnt = counts[g]
            present = sorted(idx for (grp, idx) in self._staged_slots if grp == g)
            if g >= groups:
                if cnt != 0 or present:
                    return self._record_cmd_error(5)
                continue
            if not 1 <= cnt <= 7 or present != list(range(cnt)):
                return self._record_cmd_error(5)
            slots = tuple(self._staged_slots[(g, idx)] for idx in range(cnt))
            if sum(w for w, _a in slots) > 7:
                return self._record_cmd_error(5)
            built.append(slots)
        self.watch_gen = gen
        self.watch_groups = tuple(built)
        self.watch_div_mask = (1 << div_pow2) - 1
        self.watch_sub_group = 0
        self._staged_gen = 0
        self._staged_slots.clear()
        return self._record_cmd_ok()

    def control(self, payload: bytes | bytearray | memoryview) -> bool:
        """Apply one v3 unified `0x6FF` control frame identically to SH-2E firmware."""
        data = bytes(payload)
        if len(data) != 8:
            return False
        crc = can_telemetry_schema.crc16_ccitt_false(data[:6])
        if crc != int.from_bytes(data[6:8], "big"):
            return self._record_cmd_error(1)
        op = data[0]
        simple = self._control_simple(op, data)
        if simple is not None:
            return simple
        if op == can_telemetry_schema.OPCODE_WATCH_SLOT:
            return self._control_watch_slot(data)
        if op == can_telemetry_schema.OPCODE_WATCH_COMMIT:
            return self._control_watch_commit(data)
        return self._record_cmd_error(2)

    @property
    def watch_state_byte(self) -> int:
        if not self.watch_gen or not self.watch_groups:
            return 0
        return ((len(self.watch_groups) - 1) << 6) | (self.watch_gen & 0x3F)

    @staticmethod
    def _encode(
        payload: bytearray,
        offset: int,
        field: Mapping[str, Any],
        value: float,
    ) -> None:
        width = field["width"]
        signed = field["signed"]
        minimum = -(1 << (width * 8 - 1)) if signed else 0
        maximum = (1 << (width * 8 - (1 if signed else 0))) - 1
        encoded = max(minimum, min(maximum, round(value)))
        payload[offset : offset + width] = encoded.to_bytes(width, "big", signed=signed)

    def _values(self, elapsed: float) -> dict[str, float]:
        wave = (math.sin(elapsed * 0.9) + 1.0) / 2.0
        rpm = 850.0 + 3100.0 * wave
        load = 18.0 + 62.0 * wave
        maf_total = 4.0 + rpm * load / 28_000.0
        injection = 1.4 + load / 28.0
        cvtc = 4.0 + 27.0 * wave
        timing = round(8.0 + 12.0 * (1.0 - wave))
        bfs_ms = 2.0 + 4.0 * wave
        launch = wave > 0.97
        return {
            "stock_rpm": rpm,
            "bfs_raw": bfs_ms * 2048.0,
            "normalized_load_raw": min(255.0, bfs_ms * 2048.0 * 128.0 / 27226.0),
            "apc_command_raw": 110 - timing,
            "final_timing_raw": timing,
            "knock_timing_state_raw": 0x1020,
            "maf_total_raw": maf_total * 100.0,
            "throttle_target_channel_0_raw": 60.0 + 2200.0 * wave,
            "absolute_throttle_raw": 20.0 + 180.0 * wave,
            "fuel_inhibit_mask": 0,
            "knock_count_latched": 1 if wave > 0.94 else 0,
            "knock_channel_mask_latched": 0x04 if wave > 0.94 else 0,
            "injection_0_raw": injection * 100.0,
            "injection_1_raw": (injection + 0.02) * 100.0,
            "request_flow_raw": 655.0 * load,
            "knock_surface_state": 0x40 if wave > 0.5 else 0,
            "rolling_launch_phase": 1 if launch else 0,
            "measured_afr_b1_raw": (14.70 - 2.2 * wave + 0.12 * math.sin(elapsed * 2.1)) * 500.0,
            "measured_afr_b2_raw": (14.72 - 2.2 * wave + 0.11 * math.sin(elapsed * 2.0 + 0.2))
            * 500.0,
            "af_state_factor_raw": 16_384,
            "alpha_n_flow_raw": 16.0 + 2.39 * load,
            "active_map_index": 0,
            "knock_margin_min_ch1_raw": 900.0 - 650.0 * wave,
            "knock_margin_min_ch2_raw": 935.0 - 650.0 * wave,
            "knock_margin_min_ch4_raw": -120 if wave > 0.94 else 970.0 - 650.0 * wave,
            "knock_margin_min_ch6_raw": KNOCK_MARGIN_IDLE if wave < 0.5 else 1010.0 - 650.0 * wave,
            "intake_cvtc_target_raw": (5.0 + 35.0 * wave + 64.0) * 2.0,
            "intake_cvtc_actual_b1_raw": (cvtc + 64.0) * 2.0,
            "intake_cvtc_actual_b2_raw": (cvtc - 0.5 + 64.0) * 2.0,
            "intake_cvtc_duty_b1_raw": (18.0 + 55.0 * wave) * 256.0 / 100.0,
            "intake_cvtc_duty_b2_raw": (19.0 + 54.0 * wave) * 256.0 / 100.0,
            "exhaust_cvtc_target_raw": (20.0 * wave + 64.0) * 2.0,
            "exhaust_cvtc_actual_b1_raw": (2.0 + 18.0 * wave + 64.0) * 2.0,
            "exhaust_cvtc_actual_b2_raw": (1.5 + 17.5 * wave + 64.0) * 2.0,
            "maf_b1_raw": (1.05 + 2.2 * wave) * 200.0,
            "maf_b2_raw": (1.08 + 2.15 * wave) * 200.0,
            "stft_b1_raw": (100.0 + 1.7 * math.sin(elapsed * 0.4)) * 256.0,
            "stft_b2_raw": (100.0 + 1.4 * math.sin(elapsed * 0.4 + 0.3)) * 256.0,
            "iat_raw": 32 + 50,
            "oil_temperature_did_source_raw": 126,
            "battery_voltage_raw": 175,
            "rolling_launch_abort_reason": 0 if launch else 8,
            "ltft_b1_raw": 102.1 * 256.0,
            "ltft_b2_raw": 101.6 * 256.0,
            "protocol_version": can_telemetry_schema.PROTOCOL_VERSION,
            "schema_crc16": self.schema["_crc16"],
            "telemetry_status": (
                (0x10 if self.autostart_enabled else 0) | (0x20 if self.autostart_saved else 0)
            ),
            "snapshot_overrun_count": 0,
            "tx_abort_count": 0,
            "watch_state": self.watch_state_byte,
            "cmd_status": self.cmd_status,
        }

    def _watch_frame(self, seq8: int, elapsed: float) -> FrameRecord | None:
        if not self.watch_gen or not self.watch_groups:
            return None
        if (seq8 & self.watch_div_mask) != 0:
            return None
        sub = self.watch_sub_group
        self.watch_sub_group = (sub + 1) % len(self.watch_groups)
        payload = bytearray(8)
        payload[0] = (sub << 6) | (self.watch_gen & 0x3F)
        offset = 1
        wave = (math.sin(elapsed * 1.1) + 1.0) / 2.0
        for width, addr in self.watch_groups[sub]:
            raw = round((addr & 0xFF) + 100.0 * wave) & ((1 << (8 * width)) - 1)
            payload[offset : offset + width] = raw.to_bytes(width, "big")
            offset += width
        return FrameRecord(self.can_id + self._watch_offset, bytes(payload), elapsed)

    def group(self, tick: int, elapsed: float | None = None) -> tuple[FrameRecord, ...]:
        """Emit the staggered v3 Multi-ID frames for one tick (`seq8 = tick & 0xFF`)."""
        if not self.stream_enabled:
            return ()
        elapsed = tick * BASE_TICK_SECONDS if elapsed is None else elapsed
        seq8 = tick & 0xFF
        phase = seq8 & 7
        values = self._values(elapsed)
        values["seq8"] = seq8
        frame_indices = self._phase_frames[phase]
        watch_frame = self._watch_frame(seq8, elapsed)
        records = []
        for idx in frame_indices:
            if idx == frame_indices[-1] and watch_frame is not None:
                records.append(watch_frame)
            payload = bytearray(8)
            for field in self._fields_by_frame[idx]:
                self._encode(
                    payload,
                    field["offset"],
                    field,
                    values.get(field["name"], 0),
                )
            records.append(FrameRecord(self.can_id + idx, bytes(payload), elapsed))
        return tuple(records)

    def stock_context(
        self,
        tick: int,
        elapsed: float | None = None,
        *,
        bus_detail: bool = False,
    ) -> tuple[FrameRecord, ...]:
        elapsed = tick * BASE_TICK_SECONDS if elapsed is None else elapsed
        wave = (math.sin(elapsed * 0.9) + 1.0) / 2.0
        rpm = int(850.0 + 3100.0 * wave)
        app_raw = round((10.0 + 75.0 * wave) * 8.0)
        rpm_payload = bytearray(8)
        rpm_payload[0:2] = int(rpm * 8).to_bytes(2, "big")
        rpm_payload[5] = (app_raw >> 2) & 0xFF
        rpm_payload[6] = (app_raw & 0x03) << 6
        prnd = bytearray(8)
        prnd[0] = 0x20
        button = bytearray(8)
        button[3] = 0x20
        speed_kmh = 55.0 * wave
        speed = bytearray(8)
        speed[4:6] = int(speed_kmh * 100.0).to_bytes(2, "big")
        w284 = bytearray(8)
        w284[0:2] = int(speed_kmh * 200.0).to_bytes(2, "big")
        w284[2:4] = int(speed_kmh * 200.0).to_bytes(2, "big")
        w284[4:6] = int(speed_kmh * 100.0).to_bytes(2, "big")
        w285 = bytearray(8)
        rear_kmh = speed_kmh * (1.03 if wave > 0.85 else 1.0)
        w285[0:2] = int(rear_kmh * 200.0).to_bytes(2, "big")
        w285[2:4] = int(rear_kmh * 200.0).to_bytes(2, "big")
        steer = bytearray(8)
        steer[0:2] = round(35.0 * math.sin(elapsed * 0.7) * 10.0).to_bytes(2, "little", signed=True)
        steer[2] = 4
        gsens = bytearray(8)
        lat_raw = round(0x8000 - (0.45 * math.sin(elapsed * 0.7)) / 0.005)
        yaw_raw = round(0x8000 - (12.0 * math.sin(elapsed * 0.7)) / 0.20)
        gsens[1:3] = lat_raw.to_bytes(2, "big")
        gsens[3:5] = yaw_raw.to_bytes(2, "big")
        brake_p = bytearray(8)
        brake_p[0:2] = (120 if wave < 0.15 else 0).to_bytes(2, "big")
        vdc = bytearray(8)
        vdc[6] = 0x10 if wave < 0.15 else 0x00
        dashboard = bytearray(8)
        dashboard[0] = 90 + 40  # coolant_551_c = 90 degC
        dashboard[5] = 0x72 if rpm > 3200 else 0x02
        tcm = bytearray(8)
        gear = min(5, 1 + int(speed_kmh // 12))
        tcm[3] = gear << 4 | gear
        details = (
            (
                FrameRecord(
                    0x176, (500).to_bytes(2, "big") + (1000).to_bytes(2, "big") + bytes(3), elapsed
                ),
                FrameRecord(0x177, bytes((0, 0, gear - 1, 0, 0, 0x78)), elapsed),
                FrameRecord(0x160, bytes.fromhex("32032000000000"), elapsed),
                FrameRecord(0x182, bytes((0, 0, 0, 0, int(20 + 180 * wave), 0, 0, 0)), elapsed),
                FrameRecord(0x002, bytes(steer), elapsed),
                FrameRecord(0x284, bytes(w284), elapsed),
                FrameRecord(0x285, bytes(w285), elapsed),
                FrameRecord(0x2A0, bytes(gsens), elapsed),
                FrameRecord(0x2B4, bytes(brake_p), elapsed),
                FrameRecord(0x354, bytes(vdc), elapsed),
            )
            if bus_detail
            else ()
        )
        return (
            FrameRecord(TCM_GEAR_ID, bytes(tcm), elapsed),
            *details,
            FrameRecord(STOCK_RPM_ID, bytes(rpm_payload), elapsed),
            FrameRecord(PRND_ID, bytes(prnd), elapsed),
            FrameRecord(ASCD_BUTTON_ID, bytes(button), elapsed),
            FrameRecord(VEHICLE_SPEED_ID, bytes(speed), elapsed),
            FrameRecord(DASHBOARD_STATE_ID, bytes(dashboard), elapsed),
        )
