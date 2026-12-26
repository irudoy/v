"""CAN App diagnostic services mixin (0x30/0x31/0x32/0x3B/0x2C/0x22) for HitachiEcuSimulator."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

_GROUP1_CONCURRENT_LIDS: frozenset[int] = frozenset(
    {0x05, 0x06, 0x0C, 0x0D, 0x0E, 0x0F, 0x2B, 0x33, 0x34, 0x41, 0x42, 0x61, 0x62}
)
_ALLOWED_2C_DID_HI: frozenset[int] = frozenset({0x11, 0x12, 0x13, 0x15})


class _HitachiAppDiagnosticsMixin:
    """Stateful CAN Application diagnostic simulator mixed into ``HitachiEcuSimulator``."""

    if TYPE_CHECKING:
        session: int
        rom_size: int
        battery_voltage_v: float
        engine_rpm: float
        diag_gen2: bool
        diag_nats_locked: bool
        diag_bm30: tuple[bytes, bytes, bytes, bytes]
        diag_bm31: bytes
        diag_bm3b: tuple[bytes, ...]
        diag_bm22: dict[int, bytes]
        diag_did_values: dict[int, bytes]
        diag_app_ram: dict[int, int]
        diag_vin_record: bytearray
        diag_active_io: dict[int, bytes]
        diag_ws_ram: dict[int, int]
        diag_ws_eeprom: dict[int, int]
        diag_active_routine: int | None
        diag_routine_polls_left: int
        diag_routine_outcome: int
        diag_routine_stop_busy_left: int
        diag_dyn_lids: dict[int, list[tuple[str, int, int]]]
        diag_active_dyn_lid: int | None

        def _enqueue_response(self, pdu: bytes) -> None: ...
        def _nrc(self, sid: int, nrc: int) -> None: ...

    def _init_app_diag_state(
        self,
        *,
        gen2: bool = False,
        nats_locked: bool = False,
        four_bank_3b: bool = False,
    ) -> None:
        self.diag_gen2 = bool(gen2)
        self.diag_nats_locked = bool(nats_locked)
        # Default bitmaps modeled on 1EK7A (Gen2 VQ37) vs JK08A (Gen1 VQ25HR).
        self.diag_bm30 = (
            bytes.fromhex("e0d00081"),
            bytes.fromhex("00280041"),
            bytes.fromhex("00060000"),
            bytes.fromhex("00000000"),
        )
        self.diag_bm31 = bytes.fromhex("be020000" if gen2 else "ae100000")
        self.diag_bm3b = (
            (
                bytes.fromhex("c0000000"),
                bytes.fromhex("00000000"),
                bytes.fromhex("00000000"),
                bytes.fromhex("20000000"),
            )
            if four_bank_3b
            else (bytes.fromhex("c0000000"),)
        )
        self.diag_bm22 = {
            0x1100: bytes.fromhex("e4400001"),  # 1101, 1102, 1103, 1106, 110A + next
            0x1120: bytes.fromhex("3c000001"),  # 1123..1126 + next
            0x1140: bytes.fromhex("00000001"),
            0x1160: bytes.fromhex("18000000"),  # 1164, 1165 (1166 unadvertised)
            0x1200: bytes.fromhex("80000000"),  # 1201 (1209/1203 unadvertised for probe test)
            0x1300: bytes.fromhex("00000000"),
            0x1500: bytes.fromhex("00000000"),
        }
        self.diag_did_values = {
            0x1101: bytes((135,)),  # 85 degC
            0x1102: bytes((0,)),  # 0 km/h
            0x1106: bytes((75,)),  # 25 degC
            0x110A: bytes((95,)),  # 15 degBTDC
            0x1117: bytes((32,)),  # unadvertised calculated_load
            0x1123: bytes((100,)),  # 0% STFT B1
            0x1124: bytes((100,)),
            0x1125: bytes((100,)),
            0x1126: bytes((100,)),
            0x1164: bytes((128,)),
            0x1165: bytes((128,)),
            0x1166: bytes((128,)),  # unadvertised exhaust_cvtc_target
            0x1203: struct.pack(">H", 0),  # unadvertised mil_distance
            0x1209: struct.pack(">H", 350),  # unadvertised maf_total (3.50 g/s)
        }
        self.diag_app_ram = {}
        self.diag_vin_record = bytearray(19)
        self.diag_ws_ram = {}
        self.diag_ws_eeprom = {}
        self._reset_app_diag_volatile()

    def _reset_app_diag_volatile(self) -> None:
        self.diag_active_io = {}
        self.diag_active_routine = None
        self.diag_routine_polls_left = 1
        self.diag_routine_outcome = 0x02
        self.diag_routine_stop_busy_left = 0
        self.diag_dyn_lids = {}
        self.diag_active_dyn_lid = None

    def _require_c0_session(self, sid: int) -> bool:
        if self.session != 0xC0:
            self._nrc(sid, 0x80)
            return False
        return True

    def _read_did_payload(self, did: int) -> bytes | None:
        if did in self.diag_bm22:
            return self.diag_bm22[did]
        if did == 0x1103:
            raw_v = max(0, min(255, round(self.battery_voltage_v / 0.08)))
            return bytes((raw_v,))
        if did == 0x1201:
            raw_rpm = max(0, min(0xFFFF, round(self.engine_rpm / 12.5)))
            return struct.pack(">H", raw_rpm)
        if did == 0x112D:
            return bytes((self.diag_ws_ram.get(0x01, 0) & 0xFF,))
        if did == 0x112E:
            return bytes((self.diag_ws_ram.get(0x02, 0) & 0xFF,))
        return self.diag_did_values.get(did)

    def _handle_app_22_extended(self, did: int) -> None:
        if not self._require_c0_session(0x22):
            return
        payload = self._read_did_payload(did)
        if payload is None:
            self._nrc(0x22, 0x31)
            return
        self._enqueue_response(bytes((0x62, (did >> 8) & 0xFF, did & 0xFF)) + payload)

    def _handle_app_30_short_term(self, lid: int, pdu: bytes) -> None:
        exp_len = 5 if 0x61 <= lid <= 0x80 else 4
        if len(pdu) != exp_len:
            self._nrc(0x30, 0x12)
            return
        others = set(self.diag_active_io) - {lid}
        conflict = bool(others) and not (
            lid in _GROUP1_CONCURRENT_LIDS and others <= _GROUP1_CONCURRENT_LIDS
        )
        if conflict:
            # Silicon 0x0002E76E resets ALL active 0x30 tests on conflict.
            self.diag_active_io.clear()
            self._nrc(0x30, 0x22)
            return
        self.diag_active_io[lid] = bytes(pdu[3:])
        self._enqueue_response(bytes((0x70, lid, 0x01)))

    def _handle_app_30(self, pdu: bytes) -> None:
        if not self._require_c0_session(0x30):
            return
        if self.diag_nats_locked:
            self._nrc(0x30, 0x22)
            return
        if len(pdu) < 2:
            self._nrc(0x30, 0x12)
            return
        lid = pdu[1]
        if len(pdu) == 2 and lid in (0x00, 0x20, 0x40, 0x60):
            self._enqueue_response(bytes((0x70, lid)) + self.diag_bm30[lid // 0x20])
            return
        opt = pdu[2] if len(pdu) >= 3 else -1
        if opt == 0x11 and len(pdu) == 3:
            self.diag_active_io.pop(lid, None)
            self._enqueue_response(bytes((0x70, lid, 0x11)))
        elif opt == 0x01 and len(pdu) == 3:
            self._enqueue_response(bytes((0x70, lid, 0x01 if lid in self.diag_active_io else 0x11)))
        elif opt == 0x20:
            self._handle_app_30_short_term(lid, pdu)
        else:
            self._nrc(0x30, 0x12)

    def _handle_app_31_op(self, rid: int, opt: int) -> None:
        if opt == 0x00:
            if self.diag_active_routine is not None and self.diag_active_routine != rid:
                self._nrc(0x31, 0x21)
                return
            self.diag_active_routine = rid
            self._enqueue_response(bytes((0x71, rid, 0x01)))
            return
        if opt != 0x01:
            self._nrc(0x31, 0x12)
            return
        if self.diag_active_routine != rid:
            self._enqueue_response(bytes((0x71, rid, 0x04)))
        elif self.diag_routine_polls_left > 0:
            self.diag_routine_polls_left -= 1
            self._enqueue_response(bytes((0x71, rid, 0x01)))
        else:
            outcome = self.diag_routine_outcome
            self.diag_active_routine = None
            self._enqueue_response(bytes((0x71, rid, outcome)))

    def _handle_app_31(self, pdu: bytes) -> None:
        if not self._require_c0_session(0x31):
            return
        if len(pdu) < 2:
            self._nrc(0x31, 0x12)
            return
        rid = pdu[1]
        if len(pdu) == 2 and rid == 0x00:
            self._enqueue_response(b"\x71\x00" + self.diag_bm31)
        elif rid >= 0x02 and self.diag_nats_locked:
            self._nrc(0x31, 0x22)
        elif len(pdu) < 3:
            self._nrc(0x31, 0x12)
        else:
            self._handle_app_31_op(rid, pdu[2])

    def _handle_app_32(self, pdu: bytes) -> None:
        if not self._require_c0_session(0x32):
            return
        if len(pdu) == 2 and pdu[1] == 0x00:
            self._enqueue_response(b"\x72\x00" + self.diag_bm31)
            return
        if len(pdu) != 3 or pdu[2] != 0x00:
            self._nrc(0x32, 0x12)
            return
        rid = pdu[1]
        if self.diag_routine_stop_busy_left > 0:
            self.diag_routine_stop_busy_left -= 1
            self._nrc(0x32, 0x23)
            return
        if self.diag_active_routine == rid:
            self.diag_active_routine = None
        self._enqueue_response(bytes((0x72, rid, 0x00)))

    def _apply_ws_control(self, lid: int, val: int, ctrl: int) -> None:
        if ctrl == 0x00:
            self.diag_ws_ram[lid] = val
        elif ctrl == 0x55:
            self.diag_ws_ram[lid] = val
            self.diag_ws_eeprom[lid] = val
        elif ctrl == 0xFF:
            self.diag_ws_ram.pop(lid, None)
        else:
            self._nrc(0x3B, 0x12)
            return
        self._enqueue_response(bytes((0x7B, lid)))

    def _handle_app_3b_payload(self, lid: int, pdu: bytes) -> None:
        if lid == 0x81 and len(pdu) == 21:
            self.diag_vin_record[:] = pdu[2:21]
            self._enqueue_response(b"\x7b\x81")
        elif lid == 0x63 and len(self.diag_bm3b) >= 4 and len(pdu) == 5:
            val16, ctrl = struct.unpack_from(">HB", pdu, 2)
            self._apply_ws_control(lid, val16, ctrl)
        elif lid in (0x01, 0x02, 0x03) and len(pdu) == 4:
            self._apply_ws_control(lid, pdu[2], pdu[3])
        else:
            self._nrc(0x3B, 0x12)

    def _handle_app_3b(self, pdu: bytes) -> None:
        if not self._require_c0_session(0x3B):
            return
        if self.diag_nats_locked:
            self._nrc(0x3B, 0x22)
            return
        if len(pdu) < 2:
            self._nrc(0x3B, 0x12)
            return
        lid = pdu[1]
        if len(pdu) == 2 and lid in (0x00, 0x20, 0x40, 0x60):
            bank_idx = lid // 0x20
            if bank_idx >= len(self.diag_bm3b):
                self._nrc(0x3B, 0x12)
            else:
                self._enqueue_response(bytes((0x7B, lid)) + self.diag_bm3b[bank_idx])
            return
        self._handle_app_3b_payload(lid, pdu)

    def _parse_2c_entries(self, pdu: bytes) -> list[tuple[str, int, int]] | None:
        entries: list[tuple[str, int, int]] = []
        pos = 2
        while pos < len(pdu):
            mode = pdu[pos]
            if mode == 0x01 and pos + 5 <= len(pdu):
                src_lid = pdu[pos + 3]
                prev = self.diag_dyn_lids.get(src_lid)
                if prev is None:
                    return None
                entries.extend(prev)
                pos += 5
            elif mode == 0x02 and pos + 6 <= len(pdu):
                did_hi, did_lo = pdu[pos + 3], pdu[pos + 4]
                if did_hi not in _ALLOWED_2C_DID_HI:
                    return None
                entries.append(("did", (did_hi << 8) | did_lo, pdu[pos + 2]))
                pos += 6
            elif mode == 0x03 and pos + 7 <= len(pdu):
                size = pdu[pos + 2]
                addr = struct.unpack_from(">I", pdu, pos + 3)[0]
                entries.append(("ram", addr, size))
                pos += 7
            else:
                return None
        return entries

    def _handle_app_2c(self, pdu: bytes) -> None:
        if not self._require_c0_session(0x2C):
            return
        if self.diag_nats_locked:
            self._nrc(0x2C, 0x22)
            return
        if len(pdu) < 3 or len(pdu) > 100:
            self._nrc(0x2C, 0x12)
            return
        lid = pdu[1]
        if not (0xE0 <= lid <= 0xEF):
            self._nrc(0x2C, 0x12)
            return
        if len(pdu) == 3 and pdu[2] == 0x04:
            self.diag_dyn_lids.pop(lid, None)
            if self.diag_active_dyn_lid == lid:
                self.diag_active_dyn_lid = None
            self._enqueue_response(bytes((0x6C, lid)))
            return
        entries = self._parse_2c_entries(pdu)
        if entries is None or not (1 <= sum(sz for _, _, sz in entries) <= 62):
            self._nrc(0x2C, 0x12)
            return
        self.diag_dyn_lids[lid] = entries
        self.diag_active_dyn_lid = lid
        self._enqueue_response(bytes((0x6C, lid)))

    def _handle_app_21_dynamic(self, lid: int) -> bool:
        if not (0xE0 <= lid <= 0xEF):
            return False
        entries = self.diag_dyn_lids.get(lid)
        if entries is None:
            self._nrc(0x21, 0x12)
            return True
        buf = bytearray()
        for kind, target, size in entries:
            if kind == "did":
                raw = self._read_did_payload(target)
                if raw is None or len(raw) < size:
                    self._nrc(0x21, 0x22)
                    return True
                buf.extend(raw[:size])
            else:
                for off in range(size):
                    buf.append(self.diag_app_ram.get(target + off, 0) & 0xFF)
        self._enqueue_response(bytes((0x61, lid)) + bytes(buf))
        return True
