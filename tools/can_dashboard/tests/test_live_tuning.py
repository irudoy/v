"""Toolkit-free unit and end-to-end tests for Live Tuning (Dynamic RamTune, #250)."""

from __future__ import annotations

import ast
import csv
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from tools.can_dashboard import controller as dashboard_controller
from tools.can_dashboard import model, settings as dashboard_settings, sources
from tools.can_dashboard.inbox import Inbox
from tools.can_dashboard.plugins import create_plugin_host
from tools.can_dashboard.plugins.vq_hr import VqHrPlugin
from tools.can_dashboard.plugins.vq_hr.live_tuning import (
    VQ_LIVE_TUNING_PROVIDER_ID,
    VQ_LIVE_TUNING_SUPPORTED_ECUS,
    VqLiveTuningProvider,
    VqLiveTuningTransport,
    default_session_key_for_fingerprint,
)
from tools.can_dashboard.rom.defs import (
    default_definition_pack_path,
    load_definition_pack,
    load_json_definition_pack,
)
from tools.can_dashboard.rom.engine import RomSession
from tools.can_dashboard.rom.live_tuning import (
    DEFAULT_POOL_BASE,
    LiveSyncState,
    LiveTuningError,
    LiveTuningManager,
)
from tools.can_dashboard.transport.base import (
    TransportCapabilities,
    TransportConfig,
    TransportConnection,
    TransportProvider,
    TransportRegistry,
)
from tools.logs.live_tuning_protocol import (
    CAP_AXIS_MONO_CHECK,
    CAP_DUAL_MAF,
    CAP_MSCF_PRESENT,
    COMMIT_MODE_PING_PONG,
    COMMIT_MODE_STAGING,
    COMMIT_MODE_VERIFY_ONLY,
    MAP_FLAG_AXIS_U16_MONO,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_COPY_FLASH,
    MAP_FLAG_VALID_MASK,
    MAX_SLOT_LENGTH,
    MAX_SLOTS,
    PROTOCOL_VERSION,
    READ_REGION_MS_LIMITERS,
    READ_REGION_POOL,
    READ_REGION_REDIRECT_TABLE,
    READ_REGION_SCALARS,
    SCALAR_REVERT_ALL,
    SLOT_NONE,
    STAGING_SIZE,
    STREAM_MODE_INACTIVE_POOL,
    STREAM_MODE_STAGING,
    UNLOCK_MODE_LOCK_KEEP_RAM,
    UNLOCK_MODE_UNLOCK,
    Opcode,
    Status,
    control_can_id,
    crc16_ccitt_false_update,
    decode_request,
    encode_hello_page0,
    encode_hello_page1,
    encode_hello_page2,
    encode_response,
    response_can_id,
)

ROOT = Path(__file__).resolve().parents[3]

_DEFAULT_FINGERPRINT = 0x374D464B  # "7MFK"
_DUAL_MAF_BANK1_ADDR = 0x00014274
_DUAL_MAF_BANK2_ADDR = 0x000141F4

_EXACT_7MFK_ALLOWED_WINDOWS: tuple[tuple[int, int], ...] = (
    (0x00008200, 0x00020000),
    (0x000D2400, 0x000D2480),
    (0x000D2500, 0x000D3500),
    (0x000D3F80, 0x000D4000),
    (0x000D4080, 0x000D40C0),
)

# Direct scalar table mirroring vq_ramtune_v1 wire spec (no patches/ import).
# (scalar_id, rom_addr, shadow_off, width, total_bytes, allowed_sub_offs, reject_zero)
_SIM_DIRECT_SCALARS: dict[int, tuple[int, int, int, int, tuple[int, ...], bool]] = {
    0: (0x00009284, 0x00, 2, 2, (0,), True),
    1: (0x00008A27, 0x02, 1, 1, (0,), True),
    2: (0x00009534, 0x04, 2, 2, (0,), True),
    3: (0x00008C9E, 0x06, 1, 1, (0,), False),
    4: (0x000084F6, 0x07, 1, 1, (0,), False),
    5: (0x000094E8, 0x08, 2, 2, (0,), False),
    6: (0x000091DA, 0x0A, 2, 8, (0, 2, 4, 6), False),
}


def _stock_rom_path(rom_label: str) -> Path:
    registry = ROOT / "rom-images/roms.csv"
    with registry.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("rom") == rom_label:
                return registry.parent / row["path"]
    raise KeyError(f"ROM {rom_label!r} not found in rom-images/roms.csv")


def _ranges_overlap(a_start: int, a_len: int, b_start: int, b_len: int) -> bool:
    return a_start < (b_start + b_len) and b_start < (a_start + a_len)


def _is_mono(data: bytes | bytearray, flags: int) -> bool:
    if flags & MAP_FLAG_AXIS_U8_MONO:
        if len(data) < 2:
            return False
        return all(data[i] <= data[i + 1] for i in range(len(data) - 1))
    if flags & MAP_FLAG_AXIS_U16_MONO:
        if len(data) < 4 or (len(data) & 1) != 0:
            return False
        vals = struct.unpack(f">{len(data) // 2}H", data)
        return all(vals[i] <= vals[i + 1] for i in range(len(vals) - 1))
    return True


class _SimulatedLiveTuningEcu:
    """Self-contained ``vq_ramtune_v1`` ECU simulator built strictly on ``live_tuning_protocol``."""

    def __init__(
        self,
        rom_bytes: bytes,
        *,
        fingerprint: int = _DEFAULT_FINGERPRINT,
        pool_size: int = 3008,
        pool_base: int = DEFAULT_POOL_BASE,
        max_slots: int = MAX_SLOTS,
        mscf_present: bool = True,
        allowed_windows: tuple[tuple[int, int], ...] = _EXACT_7MFK_ALLOWED_WINDOWS,
    ) -> None:
        self.rom_bytes = bytes(rom_bytes)
        self.fingerprint = fingerprint
        self.session_key = default_session_key_for_fingerprint(fingerprint)
        self.pool_size = pool_size
        self.pool_base = pool_base
        self.max_slots = max_slots
        self.mscf_present = mscf_present
        self.allowed_windows = allowed_windows
        self.cap_flags = (
            (CAP_MSCF_PRESENT if mscf_present else 0)
            | CAP_DUAL_MAF
            | CAP_AXIS_MONO_CHECK
        )

        self.pool = bytearray(pool_size)
        self.scalar_shadow = bytearray(64)
        self.ms_limiter_shadow = bytearray(44)
        self.throttle_mirror = bytearray(2)
        self.redirect_table = bytearray(MAX_SLOTS * 8)
        self.redirect_meta = bytearray(MAX_SLOTS * 4)
        self.staging = bytearray(STAGING_SIZE)

        self.locked = True
        self.active_count = 0
        self.resp_overrun = False
        self.prep_valid = False
        self.prep_slot = 0
        self.prep_rom_addr = 0
        self.prep_flags = 0

        self.stream_active = False
        self.stream_mode = 0
        self.stream_pool_off = 0
        self.stream_length = 0
        self.stream_pos = 0
        self.stream_seq = 0
        self.stream_crc = 0xFFFF

        self.tx_frames: list[tuple[int, bytes]] = []
        self.opcodes_seen: list[int] = []
        self.reset_ecu()

    @property
    def tx_count(self) -> int:
        return len(self.tx_frames)

    def reset_ecu(self) -> None:
        """Simulate ECU reset: clear redirect slots/pool and reload shadows from Flash."""
        self.pool[:] = b"\x00" * len(self.pool)
        self.redirect_table[:] = b"\x00" * len(self.redirect_table)
        self.redirect_meta[:] = b"\x00" * len(self.redirect_meta)
        self.staging[:] = b"\x00" * len(self.staging)
        self.locked = True
        self.active_count = 0
        self.prep_valid = False
        self.stream_active = False
        self._restore_scalars_from_flash()
        self._restore_ms_limiters_from_flash()

    def _restore_scalars_from_flash(self) -> None:
        self.scalar_shadow[:] = b"\x00" * len(self.scalar_shadow)
        for _sid, (rom_addr, shadow_off, _w, total, _subs, _rz) in _SIM_DIRECT_SCALARS.items():
            self.scalar_shadow[shadow_off : shadow_off + total] = self.rom_bytes[
                rom_addr : rom_addr + total
            ]

    def _restore_ms_limiters_from_flash(self) -> None:
        self.ms_limiter_shadow[:] = b"\x00" * len(self.ms_limiter_shadow)
        # Map 1 Fuel Cut (8 B at 0x934E) and Throttle Cut (2 B at 0x942C -> shadow 0x10 + 8).
        self.ms_limiter_shadow[0:8] = self.rom_bytes[0x0000934E : 0x0000934E + 8]
        thr = self.rom_bytes[0x0000942C : 0x0000942C + 2]
        self.ms_limiter_shadow[24:26] = thr
        self.throttle_mirror[:] = thr

    def slot_info(self, slot: int) -> tuple[int, int, int, int, int]:
        rom_addr, ram_addr = struct.unpack_from(">II", self.redirect_table, slot * 8)
        length, flags, gen = struct.unpack_from(">HBB", self.redirect_meta, slot * 4)
        return rom_addr, ram_addr, length, flags, gen

    def active_slots(self) -> list[tuple[int, int, int, int, int]]:
        out: list[tuple[int, int, int, int, int]] = []
        for slot in range(self.max_slots):
            rom_addr, ram_addr, length, flags, _gen = self.slot_info(slot)
            if rom_addr != 0:
                out.append((slot, rom_addr, ram_addr - self.pool_base, length, flags))
        return out

    def active_rom_addresses(self) -> set[int]:
        return {rom_addr for _s, rom_addr, _off, _len, _fl in self.active_slots()}

    def _overlaps_active(self, pool_off: int, length: int) -> bool:
        return any(
            _ranges_overlap(pool_off, length, s_off, s_len)
            for _s, _rom, s_off, s_len, _fl in self.active_slots()
        )

    def _in_windows(self, rom_addr: int, length: int) -> bool:
        return any(
            start <= rom_addr and rom_addr + length <= end
            for start, end in self.allowed_windows
        )

    def handle_frame(self, arb_id: int, frame: bytes) -> bytes:
        self.tx_frames.append((arb_id, bytes(frame)))
        opcode, args, crc_ok = decode_request(frame)
        if not crc_ok:
            return encode_response(opcode & 0x7F, Status.ERR_CRC)
        if not (Opcode.LT_HELLO <= opcode <= Opcode.LT_READ):
            return encode_response(opcode & 0x7F, Status.ERR_OPCODE)
        self.opcodes_seen.append(opcode)
        status, data = self._dispatch(Opcode(opcode), args)
        return encode_response(opcode, status, data)

    def _dispatch(self, op: Opcode, args: bytes) -> tuple[Status, bytes]:
        z = b"\x00\x00\x00\x00"
        if op == Opcode.LT_HELLO:
            page = args[0]
            if any(args[1:5]):
                return Status.ERR_ARG, z
            if page == 0:
                return Status.OK, encode_hello_page0(
                    PROTOCOL_VERSION,
                    self.pool_size,
                    locked=self.locked,
                    stream_active=self.stream_active,
                    resp_overrun=self.resp_overrun,
                    active_count=self.active_count,
                )
            if page == 1:
                return Status.OK, encode_hello_page1(self.fingerprint)
            if page == 2:
                return Status.OK, encode_hello_page2(
                    self.max_slots, len(_SIM_DIRECT_SCALARS), self.cap_flags
                )
            return Status.ERR_ARG, z

        if op == Opcode.LT_UNLOCK:
            self.prep_valid = False
            self.stream_active = False
            key, mode = struct.unpack(">IB", args)
            if mode not in (UNLOCK_MODE_UNLOCK, UNLOCK_MODE_LOCK_KEEP_RAM):
                self.locked = True
                return Status.ERR_ARG, z
            if key != self.session_key:
                self.locked = True
                return Status.ERR_LOCKED, z
            self.locked = mode == UNLOCK_MODE_LOCK_KEEP_RAM
            return Status.OK, z

        if op == Opcode.LT_READ:
            region, offset, length, _seq = struct.unpack(">BHBB", args)
            if not (1 <= length <= 4):
                return Status.ERR_ARG, z
            if region == READ_REGION_POOL:
                buf: bytes | bytearray = self.pool
            elif region == READ_REGION_SCALARS:
                buf = self.scalar_shadow
            elif region == READ_REGION_MS_LIMITERS:
                if not self.mscf_present:
                    return Status.ERR_UNAVAILABLE, z
                buf = self.ms_limiter_shadow
            elif region == READ_REGION_REDIRECT_TABLE:
                buf = bytes(self.redirect_table) + bytes(self.redirect_meta)
            else:
                return Status.ERR_ARG, z
            if offset + length > len(buf):
                return Status.ERR_BOUNDS, z
            return Status.OK, bytes(buf[offset : offset + length]).ljust(4, b"\x00")

        if self.locked:
            return Status.ERR_LOCKED, z

        if op == Opcode.LT_REVERT_ALL:
            if any(args):
                return Status.ERR_ARG, z
            self.redirect_table[:] = b"\x00" * len(self.redirect_table)
            self.redirect_meta[:] = b"\x00" * len(self.redirect_meta)
            self.active_count = 0
            self.prep_valid = False
            self.stream_active = False
            self._restore_scalars_from_flash()
            if self.mscf_present:
                self._restore_ms_limiters_from_flash()
            self.locked = True
            return Status.OK, z

        if op == Opcode.LT_MAP_PREP:
            self.stream_active = False
            self.prep_valid = False
            slot = args[0]
            rom_addr = (args[1] << 16) | (args[2] << 8) | args[3]
            flags = args[4]
            if slot >= self.max_slots:
                return Status.ERR_BOUNDS, z
            if (flags & ~MAP_FLAG_VALID_MASK) != 0 or rom_addr == 0:
                return Status.ERR_ARG, z
            if (flags & MAP_FLAG_AXIS_U8_MONO) and (flags & MAP_FLAG_AXIS_U16_MONO):
                return Status.ERR_ARG, z
            if self.slot_info(slot)[0] != 0 or rom_addr in self.active_rom_addresses():
                return Status.ERR_SLOT_STATE, z
            self.prep_valid = True
            self.prep_slot = slot
            self.prep_rom_addr = rom_addr
            self.prep_flags = flags
            return Status.OK, z

        if op == Opcode.LT_MAP_COMMIT:
            self.stream_active = False
            slot, pool_off, length = struct.unpack(">BHH", args)
            prep_ok = self.prep_valid and self.prep_slot == slot
            rom_addr = self.prep_rom_addr
            flags = self.prep_flags
            self.prep_valid = False
            if not prep_ok or self.slot_info(slot)[0] != 0:
                return Status.ERR_SLOT_STATE, z
            if not (1 <= length <= MAX_SLOT_LENGTH) or pool_off + length > self.pool_size:
                return Status.ERR_BOUNDS, z
            if (pool_off & 3) != 0:
                return Status.ERR_ARG, z
            if not self._in_windows(rom_addr, length) or self._overlaps_active(pool_off, length):
                return Status.ERR_BOUNDS, z
            if flags & MAP_FLAG_COPY_FLASH:
                self.pool[pool_off : pool_off + length] = self.rom_bytes[
                    rom_addr : rom_addr + length
                ]
            elif flags & (MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO):
                if not _is_mono(self.pool[pool_off : pool_off + length], flags):
                    return Status.ERR_ARG, z
            old_gen = self.slot_info(slot)[4]
            struct.pack_into(
                ">II", self.redirect_table, slot * 8, rom_addr, self.pool_base + pool_off
            )
            struct.pack_into(
                ">HBB", self.redirect_meta, slot * 4, length, flags, (old_gen + 1) & 0xFF
            )
            self.active_count += 1
            return Status.OK, z

        if op == Opcode.LT_UNMAP:
            slot = args[0]
            if any(args[1:5]):
                return Status.ERR_ARG, z
            if slot >= self.max_slots:
                return Status.ERR_BOUNDS, z
            if self.slot_info(slot)[0] == 0:
                return Status.ERR_SLOT_STATE, z
            self.redirect_table[slot * 8 : slot * 8 + 8] = b"\x00" * 8
            self.redirect_meta[slot * 4 : slot * 4 + 3] = b"\x00\x00\x00"
            self.active_count -= 1
            return Status.OK, z

        if op == Opcode.LT_WRITE_SMALL:
            self.stream_active = False
            hdr, seq, val0, val1 = struct.unpack(">HBBB", args)
            pool_off = hdr >> 1
            w2 = hdr & 1
            width = 2 if w2 else 1
            if (not w2 and val1 != 0) or (w2 and (pool_off & 1) != 0):
                return Status.ERR_ARG, z
            if pool_off + width > self.pool_size:
                return Status.ERR_BOUNDS, z
            axis_mask = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO
            for _s, _rom, s_off, s_len, s_flags in self.active_slots():
                if (s_flags & axis_mask) and _ranges_overlap(pool_off, width, s_off, s_len):
                    return Status.ERR_ARG, z
            self.pool[pool_off] = val0
            if w2:
                self.pool[pool_off + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if op == Opcode.LT_STREAM_SET:
            self.stream_active = False
            pool_off, length, mode = struct.unpack(">HHB", args)
            if mode == STREAM_MODE_STAGING:
                if not (1 <= length <= STAGING_SIZE) or pool_off + length > self.pool_size:
                    return Status.ERR_BOUNDS, z
            elif mode == STREAM_MODE_INACTIVE_POOL:
                if (pool_off & 3) != 0:
                    return Status.ERR_ARG, z
                if (
                    not (1 <= length <= MAX_SLOT_LENGTH)
                    or pool_off + length > self.pool_size
                    or self._overlaps_active(pool_off, length)
                ):
                    return Status.ERR_BOUNDS, z
            else:
                return Status.ERR_ARG, z
            self.stream_active = True
            self.stream_mode = mode
            self.stream_pool_off = pool_off
            self.stream_length = length
            self.stream_pos = 0
            self.stream_seq = 0
            self.stream_crc = 0xFFFF
            return Status.OK, z

        if op == Opcode.LT_STREAM_DATA:
            if not self.stream_active:
                return Status.ERR_SLOT_STATE, z
            seq = args[0]
            chunk = args[1:5]
            rem = self.stream_length - self.stream_pos
            if rem <= 0:
                return Status.ERR_BOUNDS, z
            if seq != self.stream_seq:
                return Status.ERR_SEQ, z
            count = min(4, rem)
            if any(chunk[count:4]):
                return Status.ERR_ARG, z
            if self.stream_mode == STREAM_MODE_STAGING:
                self.staging[self.stream_pos : self.stream_pos + count] = chunk[:count]
            else:
                dst = self.stream_pool_off + self.stream_pos
                self.pool[dst : dst + count] = chunk[:count]
            self.stream_crc = crc16_ccitt_false_update(self.stream_crc, chunk[:count])
            self.stream_pos += count
            self.stream_seq = (self.stream_seq + 1) & 0xFF
            return Status.OK, bytes((seq, 0, 0, 0))

        if op == Opcode.LT_STREAM_COMMIT:
            if not self.stream_active:
                return Status.ERR_SLOT_STATE, z
            crc16, slot, commit_mode, pad = struct.unpack(">HBBB", args)
            mode = self.stream_mode
            pool_off = self.stream_pool_off
            length = self.stream_length
            pos = self.stream_pos
            running_crc = self.stream_crc
            self.stream_active = False
            if pad != 0:
                return Status.ERR_ARG, z
            if pos != length:
                return Status.ERR_BOUNDS, z
            if running_crc != crc16:
                return Status.ERR_STREAM_CRC, z
            axis_mask = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO
            if commit_mode == COMMIT_MODE_STAGING:
                if mode != STREAM_MODE_STAGING:
                    return Status.ERR_ARG, z
                if slot != SLOT_NONE:
                    s_rom, s_ram, s_len, s_flags, _ = self.slot_info(slot)
                    if s_rom == 0:
                        return Status.ERR_SLOT_STATE, z
                    s_off = s_ram - self.pool_base
                    if pool_off < s_off or pool_off + length > s_off + s_len:
                        return Status.ERR_BOUNDS, z
                    if s_flags & axis_mask:
                        if pool_off != s_off or length != s_len:
                            return Status.ERR_ARG, z
                        if not _is_mono(self.staging[:length], s_flags):
                            return Status.ERR_ARG, z
                self.pool[pool_off : pool_off + length] = self.staging[:length]
                return Status.OK, z
            if commit_mode == COMMIT_MODE_PING_PONG:
                if mode != STREAM_MODE_INACTIVE_POOL:
                    return Status.ERR_ARG, z
                s_rom, _s_ram, s_len, s_flags, old_gen = self.slot_info(slot)
                if s_rom == 0:
                    return Status.ERR_SLOT_STATE, z
                if length != s_len:
                    return Status.ERR_ARG, z
                if (s_flags & axis_mask) and not _is_mono(
                    self.pool[pool_off : pool_off + length], s_flags
                ):
                    return Status.ERR_ARG, z
                struct.pack_into(
                    ">II", self.redirect_table, slot * 8, s_rom, self.pool_base + pool_off
                )
                self.redirect_meta[slot * 4 + 3] = (old_gen + 1) & 0xFF
                return Status.OK, z
            if commit_mode == COMMIT_MODE_VERIFY_ONLY:
                if mode != STREAM_MODE_INACTIVE_POOL or slot != SLOT_NONE:
                    return Status.ERR_ARG, z
                return Status.OK, z
            return Status.ERR_ARG, z

        if op == Opcode.LT_SCALAR_SET:
            scalar_id, sub_off, val0, val1, width_seq = struct.unpack(">BBBBB", args)
            width = 2 if (width_seq & 0x80) else 1
            seq = width_seq & 0x7F
            if width == 1 and val1 != 0:
                return Status.ERR_ARG, z
            val = ((val0 << 8) | val1) if width == 2 else val0
            if scalar_id in _SIM_DIRECT_SCALARS:
                _rom_addr, shadow_off, exp_w, _tot, allowed_subs, reject_zero = (
                    _SIM_DIRECT_SCALARS[scalar_id]
                )
                if width != exp_w or sub_off not in allowed_subs:
                    return Status.ERR_ARG, z
                if reject_zero and val == 0:
                    return Status.ERR_ARG, z
                dst = shadow_off + sub_off
                self.scalar_shadow[dst] = val0
                if width == 2:
                    self.scalar_shadow[dst + 1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            if scalar_id == 7:
                if not self.mscf_present:
                    return Status.ERR_UNAVAILABLE, z
                if width != 2 or sub_off not in (0, 2, 4, 6):
                    return Status.ERR_ARG, z
                self.ms_limiter_shadow[sub_off] = val0
                self.ms_limiter_shadow[sub_off + 1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            if scalar_id == 8:
                if not self.mscf_present:
                    return Status.ERR_UNAVAILABLE, z
                if width != 2 or sub_off != 8:
                    return Status.ERR_ARG, z
                dst = 0x10 + sub_off
                self.ms_limiter_shadow[dst] = val0
                self.ms_limiter_shadow[dst + 1] = val1
                self.throttle_mirror[0] = val0
                self.throttle_mirror[1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            return Status.ERR_ARG, z

        if op == Opcode.LT_SCALAR_REVERT:
            scalar_id = args[0]
            if any(args[1:5]):
                return Status.ERR_ARG, z
            if scalar_id in _SIM_DIRECT_SCALARS:
                rom_addr, shadow_off, _w, total, _subs, _rz = _SIM_DIRECT_SCALARS[scalar_id]
                self.scalar_shadow[shadow_off : shadow_off + total] = self.rom_bytes[
                    rom_addr : rom_addr + total
                ]
                return Status.OK, z
            if scalar_id == 7:
                if not self.mscf_present:
                    return Status.ERR_UNAVAILABLE, z
                self.ms_limiter_shadow[0:8] = self.rom_bytes[0x0000934E : 0x0000934E + 8]
                return Status.OK, z
            if scalar_id == 8:
                if not self.mscf_present:
                    return Status.ERR_UNAVAILABLE, z
                thr = self.rom_bytes[0x0000942C : 0x0000942C + 2]
                self.ms_limiter_shadow[24:26] = thr
                self.throttle_mirror[:] = thr
                return Status.OK, z
            if scalar_id == SCALAR_REVERT_ALL:
                self._restore_scalars_from_flash()
                if self.mscf_present:
                    self._restore_ms_limiters_from_flash()
                return Status.OK, z
            return Status.ERR_ARG, z

        return Status.ERR_OPCODE, z


class _LiveControllerHarness:
    """Wires DashboardController + ControlMailbox + source_capture + VqLiveTuningTransport + ECU."""

    def __init__(
        self,
        session: RomSession,
        *,
        base_can_id: int = 0x6F0,
        mscf_present: bool = True,
        pool_size: int = 3008,
        initial_active_map_slot: int | None = None,
    ) -> None:
        self.base_can_id = base_can_id
        self.session = session
        self.ecu = _SimulatedLiveTuningEcu(
            session.stock_bytes,
            mscf_present=mscf_present,
            pool_size=pool_size,
        )
        self.controller = dashboard_controller.DashboardController(
            model=model.DashboardModel(base_can_id, 1),
            settings=dashboard_settings.Settings(),
            inbox=Inbox(),
        )
        self.controller.generation = 1
        self.controller.source_state = "connected"
        self.controller.control_requests = sources.ControlMailbox(capacity=64)
        self.controller.control_active = True
        self.controller.demo_source = False
        self._capture = self.controller.source_capture()
        self._stop = threading.Event()
        self._worker = threading.Thread(
            target=self._run_bus_loop, daemon=True, name="sim-lt-bus"
        )
        self.controller.worker = self._worker
        self._worker.start()

        self.transport = VqLiveTuningTransport(
            self.controller,
            base_can_id=base_can_id,
            timeout_s=1.0,
            max_retries=1,
        )
        self.manager = LiveTuningManager(
            self.session,
            self.transport,
            expected_fingerprint=self.ecu.fingerprint,
            initial_active_map_slot=initial_active_map_slot,
        )
        self._lifecycle_cb = self._on_lifecycle
        self.controller.add_bus_lifecycle_listener(self._lifecycle_cb)

    def _on_lifecycle(self, event_name: str) -> None:
        if event_name == "disconnected":
            self.manager.on_bus_disconnect()
        elif event_name == "ecu_reset":
            self.ecu.reset_ecu()
            self.manager.on_ecu_reset()
        elif event_name == "map_slot_changed":
            selected = getattr(self.controller.model, "selected_map", None)
            self.manager.on_active_map_slot_changed(
                selected - 1 if isinstance(selected, int) else None
            )

    def _run_bus_loop(self) -> None:
        ctrl_id = control_can_id(self.base_can_id)
        resp_id = response_can_id(self.base_can_id)
        mailbox = self.controller.control_requests
        assert isinstance(mailbox, sources.ControlMailbox)
        while not self._stop.is_set():
            req = mailbox.pop_for_send()
            if req is None:
                time.sleep(0.0005)
                continue
            try:
                if req.can_id == ctrl_id:
                    reply = self.ecu.handle_frame(req.can_id, req.payload)
                    now = time.monotonic()
                    self._capture(model.FrameRecord(resp_id, reply, now, now))
            finally:
                mailbox.release_held()

    def close(self) -> None:
        self._stop.set()
        self.controller.remove_bus_lifecycle_listener(self._lifecycle_cb)
        self.transport.close()
        self._worker.join(timeout=1.0)
        self.controller.close(timeout=1.0)


class _ConfigurableMapDemoGenerator(model.DemoGenerator):
    """DemoGenerator allowing tests to vary ``active_map_index`` cleanly."""

    def __init__(self, can_id: int = 0x6F0, *, active_map_index: int = 0) -> None:
        super().__init__(can_id)
        self.active_map_index = active_map_index

    def _values(self, elapsed):
        vals = super()._values(elapsed)
        vals["active_map_index"] = self.active_map_index
        return vals


class LiveTuningBoundaryTest(unittest.TestCase):
    def test_live_tuning_modules_are_toolkit_free_and_do_not_import_patches(self):
        forbidden = {"PySide6", "tkinter", "patches"}
        targets = (
            ROOT / "tools/can_dashboard/rom/live_tuning.py",
            ROOT / "tools/can_dashboard/plugins/vq_hr/live_tuning.py",
            Path(__file__).resolve(),
        )
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        self.assertNotIn(top, forbidden, f"{path.name} imports {top}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".", 1)[0]
                    self.assertNotIn(top, forbidden, f"{path.name} imports {top}")


class RealRomDefsLiveTuningMetadataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        pack_path = default_definition_pack_path()
        assert pack_path is not None
        cls.pack = load_json_definition_pack(pack_path)
        cls.mixed_pack = load_definition_pack(pack_path)

    def test_exact_7mfk_roms_publish_complete_ramtune_v1_metadata(self):
        for xmlid in ("JK08A", "JK00A", "JK03A", "JK03B"):
            with self.subTest(rom=xmlid):
                rom = self.pack.by_id(xmlid)
                self.assertIsNotNone(rom)
                assert rom is not None
                lt = rom.live_tuning
                self.assertIsNotNone(lt)
                assert lt is not None
                self.assertEqual(lt.protocol, "vq_ramtune_v1")
                self.assertEqual(lt.pool_size, 3008)
                self.assertEqual(lt.max_slots, 16)
                self.assertEqual(len(lt.allowed_windows), 5)
                self.assertEqual(
                    tuple(s.scalar_id for s in lt.direct_scalars),
                    tuple(range(9)),
                )
                # Verify loader parity through load_definition_pack() as well.
                mixed_rom = self.mixed_pack.by_id(xmlid)
                self.assertIsNotNone(mixed_rom)
                assert mixed_rom is not None
                self.assertEqual(mixed_rom.live_tuning, lt)

    def test_jk08a_key_tables_are_accurately_classified(self):
        jk08a = self.pack.by_id("JK08A")
        assert jk08a is not None

        timing = jk08a.table_by_name(
            "Map 1 - Ignition Timing Surface - High-Octane State"
        )
        self.assertIsNotNone(timing)
        assert timing is not None
        self.assertIsNotNone(timing.live_tuning)
        assert timing.live_tuning is not None
        self.assertEqual(timing.live_tuning.capability, "2d_finisher")
        self.assertIsNotNone(timing.x_axis)
        assert timing.x_axis is not None and timing.x_axis.live_tuning is not None
        self.assertEqual(timing.x_axis.live_tuning.capability, "explicit_axis")
        self.assertEqual(timing.x_axis.live_tuning.axis_mono, "u8")

        maf_b1 = jk08a.table_by_name("MAF Sensor Transfer - Bank 1")
        maf_b2 = jk08a.table_by_name("MAF Sensor Transfer - Bank 2")
        assert maf_b1 is not None and maf_b2 is not None
        assert maf_b1.live_tuning is not None and maf_b2.live_tuning is not None
        self.assertEqual(maf_b1.address, _DUAL_MAF_BANK1_ADDR)
        self.assertEqual(maf_b2.address, _DUAL_MAF_BANK2_ADDR)
        self.assertEqual(maf_b1.live_tuning.capability, "hooked_implicit_1d")
        self.assertEqual(maf_b2.live_tuning.capability, "hooked_implicit_1d")
        self.assertEqual(maf_b1.live_tuning.linked_addresses, (_DUAL_MAF_BANK2_ADDR,))
        self.assertEqual(maf_b2.live_tuning.linked_addresses, (_DUAL_MAF_BANK1_ADDR,))

        k_val = jk08a.table_by_name("Base Fuel Schedule K-Value")
        maf_fac = jk08a.table_by_name("MAF Factor")
        bfs_ref = jk08a.table_by_name("Internal Load Normalization Reference")
        assert k_val is not None and maf_fac is not None and bfs_ref is not None
        assert k_val.live_tuning is not None
        assert maf_fac.live_tuning is not None
        assert bfs_ref.live_tuning is not None
        self.assertEqual(k_val.live_tuning.capability, "direct_scalar")
        self.assertEqual(k_val.live_tuning.scalar_id, 0)
        self.assertEqual(maf_fac.live_tuning.capability, "direct_scalar")
        self.assertEqual(maf_fac.live_tuning.scalar_id, 1)
        self.assertEqual(bfs_ref.live_tuning.capability, "direct_scalar")
        self.assertEqual(bfs_ref.live_tuning.scalar_id, 2)

        fuel_cut = jk08a.table_by_name("Map 1 - Engine Speed Limit - Fuel Cut")
        thr_cut = jk08a.table_by_name("Map 1 - Engine Speed Limit - Throttle Request")
        assert fuel_cut is not None and thr_cut is not None
        assert fuel_cut.live_tuning is not None and thr_cut.live_tuning is not None
        self.assertEqual(fuel_cut.live_tuning.capability, "ms_limiter_shadow")
        self.assertEqual(fuel_cut.live_tuning.scalar_id, 7)
        self.assertEqual(fuel_cut.live_tuning.sub_off, 0)
        self.assertEqual(fuel_cut.live_tuning.map_slot, 0)
        self.assertEqual(thr_cut.live_tuning.capability, "ms_limiter_shadow")
        self.assertEqual(thr_cut.live_tuning.scalar_id, 8)
        self.assertEqual(thr_cut.live_tuning.sub_off, 8)
        self.assertEqual(thr_cut.live_tuning.map_slot, 0)

        ms_limiter_slots_by_sid: dict[int, set[int | None]] = {7: set(), 8: set()}
        for tbl in jk08a.tables:
            lt = tbl.live_tuning
            if lt is not None and lt.capability == "ms_limiter_shadow":
                assert lt.scalar_id in (7, 8)
                ms_limiter_slots_by_sid[lt.scalar_id].add(lt.map_slot)
        self.assertEqual(ms_limiter_slots_by_sid[7], {0, 1, 2, 3, 4})
        self.assertEqual(ms_limiter_slots_by_sid[8], {0, 1, 2, 3, 4})

        switches = [t for t in jk08a.tables if t.is_switch or t.is_bitwise]
        self.assertGreater(len(switches), 0)
        for sw in switches:
            self.assertIsNotNone(sw.live_tuning)
            assert sw.live_tuning is not None
            self.assertEqual(sw.live_tuning.capability, "flash_only")

    def test_relocated_roms_have_no_live_tuning_and_fail_closed(self):
        for xmlid in ("1ME3B", "JK00D", "JK78C", "1ND0A"):
            with self.subTest(rom=xmlid):
                rom = self.pack.by_id(xmlid)
                self.assertIsNotNone(rom)
                assert rom is not None
                self.assertIsNone(rom.live_tuning)
                for tbl in rom.tables:
                    self.assertTrue(
                        tbl.live_tuning is None
                        or tbl.live_tuning.capability == "flash_only"
                    )
        # Verify arming on a relocated ROM fails closed with zero CAN frames.
        reloc_session = RomSession.open_image(_stock_rom_path("1ND0A"), self.pack)
        harness = _LiveControllerHarness(reloc_session)
        try:
            with self.assertRaises(LiveTuningError):
                harness.manager.arm()
            self.assertFalse(harness.manager.armed)
            self.assertEqual(harness.ecu.tx_count, 0)
        finally:
            harness.close()


class LiveTuningEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        pack_path = default_definition_pack_path()
        assert pack_path is not None
        cls.pack = load_json_definition_pack(pack_path)
        cls.jk08a_path = _stock_rom_path("JK08A")

    def _open_harness(
        self,
        *,
        mscf_present: bool = True,
        pool_size: int = 3008,
        initial_active_map_slot: int | None = None,
    ) -> _LiveControllerHarness:
        session = RomSession.open_image(self.jk08a_path, self.pack)
        return _LiveControllerHarness(
            session,
            mscf_present=mscf_present,
            pool_size=pool_size,
            initial_active_map_slot=initial_active_map_slot,
        )

    def test_cell_edit_undo_redo_and_save_as_checksum_filtering(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu

            status = mgr.arm()
            self.assertTrue(status.armed)
            self.assertTrue(status.connected)
            self.assertFalse(status.ram_diverged)
            self.assertEqual(status.fingerprint_hex, f"0x{ecu.fingerprint:08X}")

            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert timing is not None
            row, col = 4, 5
            cell_off = timing.address + timing.storage_index(row, col) * timing.element_width
            orig_val = session.read_cell(timing.id, row, col)
            orig_byte = session.working[cell_off]

            # Edit cell -> 0x6FF TX -> simulated ECU -> 0x6FE RX -> readback -> SYNCED.
            self.assertTrue(session.write_table_cells(timing.id, {(row, col): orig_val + 2.0}))
            new_byte = session.working[cell_off]
            self.assertNotEqual(new_byte, orig_byte)
            self.assertTrue(mgr.is_table_mapped(timing.id))
            self.assertEqual(mgr.cell_state(cell_off), LiveSyncState.SYNCED)
            self.assertEqual(mgr.table_state(timing.id), LiveSyncState.SYNCED)
            self.assertEqual(len(mgr.active_slots), 1)
            alloc = mgr.active_slots[0]
            self.assertEqual(
                ecu.pool[alloc.pool_off + (cell_off - timing.address)], new_byte
            )
            self.assertTrue(mgr.readback_verify_all())

            # save_as() checksum recalculation must produce ZERO ECU RAM writes.
            tx_before_save = ecu.tx_count
            with tempfile.TemporaryDirectory() as tmp:
                out_path = session.save_as(
                    Path(tmp) / "jk08a-tuned.bin", recalculate_checksums=True
                )
                self.assertTrue(out_path.is_file())
            self.assertEqual(ecu.tx_count, tx_before_save)
            self.assertTrue(session.checksum_offsets())

            # Undo (which also contains folded save_as checksum changes!) must filter
            # checksum offsets and cleanly synchronize the cell back to stock in ECU RAM.
            self.assertIsNotNone(session.undo())
            self.assertEqual(session.working[cell_off], orig_byte)
            self.assertEqual(
                ecu.pool[alloc.pool_off + (cell_off - timing.address)], orig_byte
            )
            self.assertEqual(mgr.cell_state(cell_off), LiveSyncState.SYNCED)
            self.assertEqual(mgr.last_error, "")
            self.assertTrue(mgr.readback_verify_all())

            # Redo re-applies edited byte to ECU RAM and passes readback verification.
            self.assertIsNotNone(session.redo())
            self.assertEqual(session.working[cell_off], new_byte)
            self.assertEqual(
                ecu.pool[alloc.pool_off + (cell_off - timing.address)], new_byte
            )
            self.assertEqual(mgr.cell_state(cell_off), LiveSyncState.SYNCED)
            self.assertTrue(mgr.readback_verify_all())
        finally:
            harness.close()

    def test_dual_maf_bank1_edit_auto_maps_both_banks(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            maf_b1 = session.definition.table_by_name("MAF Sensor Transfer - Bank 1")
            assert maf_b1 is not None
            orig = session.read_cell(maf_b1.id, 0, 10)
            self.assertTrue(session.write_table_cells(maf_b1.id, {(0, 10): orig + 5.0}))

            self.assertEqual(
                ecu.active_rom_addresses(),
                {_DUAL_MAF_BANK1_ADDR, _DUAL_MAF_BANK2_ADDR},
            )
            mapped_addrs = {slot.rom_addr for slot in mgr.active_slots}
            self.assertEqual(mapped_addrs, {_DUAL_MAF_BANK1_ADDR, _DUAL_MAF_BANK2_ADDR})
            self.assertEqual(mgr.table_state(maf_b1.id), LiveSyncState.SYNCED)
            self.assertTrue(mgr.readback_verify_all())
        finally:
            harness.close()

    def test_direct_scalars_zero_divisor_rejection_and_ms_limiter_shadow_invalidation(self):
        harness = self._open_harness(mscf_present=True)
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            k_val = session.definition.table_by_name("Base Fuel Schedule K-Value")
            maf_fac = session.definition.table_by_name("MAF Factor")
            bfs_ref = session.definition.table_by_name(
                "Internal Load Normalization Reference"
            )
            fuel_cut = session.definition.table_by_name(
                "Map 1 - Engine Speed Limit - Fuel Cut"
            )
            thr_cut = session.definition.table_by_name(
                "Map 1 - Engine Speed Limit - Throttle Request"
            )
            assert (
                k_val is not None
                and maf_fac is not None
                and bfs_ref is not None
                and fuel_cut is not None
                and thr_cut is not None
            )

            # Valid non-zero edits to direct scalars 0, 1, 2.
            k_orig = session.read_cell(k_val.id, 0, 0)
            self.assertTrue(session.write_table_cells(k_val.id, {(0, 0): k_orig + 5.0}))
            self.assertEqual(mgr.table_state(k_val.id), LiveSyncState.SYNCED)
            self.assertEqual(
                bytes(ecu.scalar_shadow[0:2]),
                bytes(session.working[k_val.address : k_val.address + 2]),
            )

            mf_orig = session.read_cell(maf_fac.id, 0, 0)
            self.assertTrue(
                session.write_table_cells(maf_fac.id, {(0, 0): mf_orig + 0.0005})
            )
            self.assertEqual(mgr.table_state(maf_fac.id), LiveSyncState.SYNCED)
            self.assertEqual(
                ecu.scalar_shadow[2],
                session.working[maf_fac.address],
            )

            bfs_orig = session.read_cell(bfs_ref.id, 0, 0)
            self.assertTrue(
                session.write_table_cells(bfs_ref.id, {(0, 0): bfs_orig + 0.05})
            )
            self.assertEqual(mgr.table_state(bfs_ref.id), LiveSyncState.SYNCED)
            self.assertEqual(
                bytes(ecu.scalar_shadow[4:6]),
                bytes(session.working[bfs_ref.address : bfs_ref.address + 2]),
            )

            # Zero-divisor rejection at manager pre-flight: zero CAN frames sent, state FAILED.
            tx_before_zero = ecu.tx_count
            self.assertTrue(session.write_table_cells(k_val.id, {(0, 0): 0.0}))
            self.assertEqual(ecu.tx_count, tx_before_zero)
            self.assertEqual(mgr.table_state(k_val.id), LiveSyncState.FAILED)
            self.assertIn("zero", mgr.last_error.lower())
            # Restore K-Value to non-zero so subsequent checks stay clean.
            self.assertIsNotNone(session.undo())
            self.assertEqual(mgr.table_state(k_val.id), LiveSyncState.SYNCED)

            # Zero-divisor rejection on the ECU wire path: ERR_ARG -> FAILED.
            self.assertEqual(
                harness.transport.scalar_set(0, 0, b"\x00\x00", 1),
                Status.ERR_ARG,
            )
            # Also verify manager handles ECU ERR_ARG -> FAILED if client spec did not block zero.
            orig_scalar_spec = mgr._scalar_spec
            no_client_zero = types.SimpleNamespace(
                scalar_id=0,
                name="maf_fuel_k_value",
                rom_addr=k_val.address,
                shadow_off=0,
                width=2,
                total_bytes=2,
                allowed_sub_offs=(0,),
                reject_zero=False,
                requires_mscf=False,
            )
            with mock.patch.object(
                mgr,
                "_scalar_spec",
                side_effect=lambda sid: no_client_zero if sid == 0 else orig_scalar_spec(sid),
            ):
                self.assertTrue(session.write_table_cells(k_val.id, {(0, 0): 0.0}))
            self.assertEqual(mgr.table_state(k_val.id), LiveSyncState.FAILED)
            self.assertIn("ERR_ARG", mgr.last_error)
            self.assertIsNotNone(session.undo())
            self.assertEqual(mgr.table_state(k_val.id), LiveSyncState.SYNCED)

            # Map Switching limiter shadow edits (scalar_id 7, 8):
            # 1) While active_map_slot is unknown (None), editing Map 1 limiter must fail closed
            #    with ZERO CAN frames, FAILED state, and ram_diverged = True.
            fc_orig = session.read_cell(fuel_cut.id, 0, 0)
            tx_before_unknown_ms = ecu.tx_count
            self.assertTrue(
                session.write_table_cells(fuel_cut.id, {(0, 0): fc_orig + 125.0})
            )
            self.assertEqual(ecu.tx_count, tx_before_unknown_ms)
            self.assertEqual(mgr.cell_state(fuel_cut.address), LiveSyncState.FAILED)
            self.assertTrue(mgr.ram_diverged)
            self.assertIn("unknown", mgr.last_error.lower())
            # Undo back to stock clears FAILED -> IDLE and ram_diverged -> False with zero CAN frames.
            self.assertIsNotNone(session.undo())
            self.assertEqual(ecu.tx_count, tx_before_unknown_ms)
            self.assertEqual(mgr.cell_state(fuel_cut.address), LiveSyncState.IDLE)
            self.assertFalse(mgr.ram_diverged)

            # 2) With ECU active map slot = 0 (Map 1), Map 1 limiters sync normally.
            mgr.on_active_map_slot_changed(0)
            self.assertTrue(
                session.write_table_cells(fuel_cut.id, {(0, 0): fc_orig + 125.0})
            )
            self.assertEqual(mgr.cell_state(fuel_cut.address), LiveSyncState.SYNCED)
            self.assertEqual(
                bytes(ecu.ms_limiter_shadow[0:2]),
                bytes(session.working[fuel_cut.address : fuel_cut.address + 2]),
            )

            tc_orig = session.read_cell(thr_cut.id, 0, 0)
            self.assertTrue(
                session.write_table_cells(thr_cut.id, {(0, 0): tc_orig + 50.0})
            )
            self.assertEqual(mgr.cell_state(thr_cut.address), LiveSyncState.SYNCED)
            self.assertEqual(
                bytes(ecu.ms_limiter_shadow[24:26]),
                bytes(session.working[thr_cut.address : thr_cut.address + 2]),
            )
            self.assertEqual(bytes(ecu.throttle_mirror), bytes(ecu.ms_limiter_shadow[24:26]))
            self.assertTrue(mgr.readback_verify_all())

            # 3) Editing Map 2 limiter while ECU is on Map 1 (slot 0) must be rejected fail-closed
            #    with ZERO CAN frames, FAILED state, and ram_diverged = True.
            map2_fuel_cut = next(
                t
                for t in session.definition.tables
                if t.live_tuning is not None
                and t.live_tuning.capability == "ms_limiter_shadow"
                and t.live_tuning.scalar_id == 7
                and t.live_tuning.map_slot == 1
            )
            m2_orig = session.read_cell(map2_fuel_cut.id, 0, 0)
            m2_target = m2_orig - 125.0 if m2_orig > 1000.0 else m2_orig + 125.0
            tx_before_m2 = ecu.tx_count
            self.assertTrue(
                session.write_table_cells(map2_fuel_cut.id, {(0, 0): m2_target})
            )
            self.assertEqual(ecu.tx_count, tx_before_m2)
            self.assertEqual(mgr.table_state(map2_fuel_cut.id), LiveSyncState.FAILED)
            self.assertTrue(mgr.ram_diverged)
            self.assertIn("Map 2 limiter edit skipped", mgr.last_error)
            self.assertFalse(mgr.readback_verify_all())
            # Undo Map 2 edit cleanly recovers IDLE and ram_diverged = False with zero CAN frames.
            tx_before_m2_undo = ecu.tx_count
            self.assertIsNotNone(session.undo())
            self.assertEqual(ecu.tx_count, tx_before_m2_undo)
            self.assertEqual(mgr.table_state(map2_fuel_cut.id), LiveSyncState.IDLE)
            self.assertFalse(mgr.ram_diverged)
            self.assertTrue(mgr.readback_verify_all())

            # Changing active Map Switching slot clears limiter SYNCED badges -> IDLE,
            # while leaving direct scalars (K-Value) SYNCED.
            mgr.on_active_map_slot_changed(1)
            self.assertEqual(mgr.cell_state(fuel_cut.address), LiveSyncState.IDLE)
            self.assertEqual(mgr.cell_state(thr_cut.address), LiveSyncState.IDLE)
            self.assertEqual(mgr.table_state(k_val.id), LiveSyncState.SYNCED)
        finally:
            harness.close()

    def test_explicit_monotonic_axis_commits_via_staging_and_rejects_decreasing(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert timing is not None and timing.x_axis is not None
            ax = timing.x_axis
            assert ax.address is not None
            orig_vals = [float(v) for v in session.read_axis_values(timing.id, "x")]
            self.assertGreaterEqual(len(orig_vals), 4)

            # Pick an index where raising the value stays strictly non-decreasing.
            edit_idx = 2
            new_val = (orig_vals[2] + orig_vals[3]) / 2.0
            if new_val == orig_vals[2]:
                for idx in range(len(orig_vals) - 1):
                    if orig_vals[idx + 1] > orig_vals[idx]:
                        edit_idx = idx
                        new_val = (orig_vals[idx] + orig_vals[idx + 1]) / 2.0
                        break

            ecu.opcodes_seen.clear()
            self.assertTrue(
                session.write_axis_values(timing.id, "x", {edit_idx: new_val})
            )
            self.assertIn(Opcode.LT_STREAM_SET, ecu.opcodes_seen)
            self.assertIn(Opcode.LT_STREAM_DATA, ecu.opcodes_seen)
            self.assertIn(Opcode.LT_STREAM_COMMIT, ecu.opcodes_seen)
            self.assertEqual(mgr.cell_state(ax.address), LiveSyncState.SYNCED)
            self.assertTrue(mgr.readback_verify_all())

            # Snapshot valid pool bytes before attempting a decreasing axis edit.
            alloc = next(s for s in mgr.active_slots if s.rom_addr == ax.address)
            expected_valid_pool = bytes(
                ecu.pool[alloc.pool_off : alloc.pool_off + alloc.length]
            )

            # Decreasing axis edit must fail closed with ZERO CAN frames transmitted.
            bad_val = orig_vals[edit_idx + 1] + 20.0
            tx_before_bad = ecu.tx_count
            self.assertTrue(
                session.write_axis_values(timing.id, "x", {edit_idx: bad_val})
            )
            self.assertEqual(ecu.tx_count, tx_before_bad)
            self.assertEqual(mgr.cell_state(ax.address + edit_idx), LiveSyncState.FAILED)
            self.assertIn("monotonic", mgr.last_error.lower())
            # ECU RAM still holds the last valid monotonic axis.
            self.assertEqual(
                bytes(ecu.pool[alloc.pool_off : alloc.pool_off + alloc.length]),
                expected_valid_pool,
            )
        finally:
            harness.close()

    def test_flash_only_switch_edit_rejected_with_zero_can_frames(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            sw = session.definition.table_by_name("Developer Immobilizer")
            assert sw is not None
            tx_before = ecu.tx_count
            self.assertTrue(session.write_switch_state(sw.id, "Disabled (IMMO OFF)"))
            self.assertEqual(ecu.tx_count, tx_before)
            self.assertEqual(mgr.table_state(sw.id), LiveSyncState.FAILED)
            self.assertIn("flash_only", mgr.last_error)
        finally:
            harness.close()

    def test_disarm_lock_keep_ram_and_reconnect_sync_recovers_slots(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert timing is not None
            orig = session.read_cell(timing.id, 2, 3)
            self.assertTrue(session.write_table_cells(timing.id, {(2, 3): orig + 3.0}))
            orig_slots = mgr.active_slots
            self.assertEqual(len(orig_slots), 1)

            # Disarm with revert=False -> LOCK_KEEP_RAM, overlays stay intact on ECU.
            disarmed = mgr.disarm(revert=False)
            self.assertFalse(disarmed.armed)
            self.assertTrue(disarmed.locked_keep_ram)
            self.assertTrue(ecu.locked)
            self.assertEqual(ecu.active_rom_addresses(), {timing.address})

            # Reconnect using a brand-new LiveTuningManager instance: arm() -> reconnect_sync()
            # discovers active slots from ECU region 3 and passes readback verification.
            mgr2 = LiveTuningManager(
                session,
                harness.transport,
                expected_fingerprint=ecu.fingerprint,
            )
            self.assertEqual(mgr2.active_slots, ())
            rearmed = mgr2.arm()
            self.assertTrue(rearmed.armed)
            self.assertFalse(rearmed.locked_keep_ram)
            self.assertEqual(len(rearmed.active_slots), 1)
            self.assertEqual(rearmed.active_slots[0].rom_addr, orig_slots[0].rom_addr)
            self.assertEqual(rearmed.active_slots[0].pool_off, orig_slots[0].pool_off)
            self.assertEqual(rearmed.active_slots[0].length, orig_slots[0].length)
            self.assertEqual(rearmed.active_slots[0].slot, orig_slots[0].slot)
            self.assertTrue(mgr2.readback_verify_all())
            mgr2.disarm(revert=False)
        finally:
            harness.close()

    def test_controller_lifecycle_bus_disconnect_ecu_reset_and_map_slot_change(self):
        # 1) Real controller disconnect (SourceStatus error pumped through controller) disarms.
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ctrl = harness.controller
            mgr.arm()

            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert timing is not None
            orig = session.read_cell(timing.id, 1, 1)
            self.assertTrue(session.write_table_cells(timing.id, {(1, 1): orig + 1.0}))
            self.assertTrue(mgr.armed)

            port = ctrl.allocate_source_port()
            port.post(sources.SourceStatus("error", "bus disconnected"))
            ctrl.pump()

            self.assertFalse(mgr.armed)
            self.assertFalse(mgr.connected)
            self.assertTrue(mgr.ram_diverged)
        finally:
            harness.close()

        # 2) Real controller ECU reset (telemetry producer restart) & map_slot_changed.
        harness2 = self._open_harness()
        try:
            mgr = harness2.manager
            session = harness2.session
            ctrl = harness2.controller
            mgr.arm(initial_active_map_slot=0)

            fuel_cut = session.definition.table_by_name(
                "Map 1 - Engine Speed Limit - Fuel Cut"
            )
            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert fuel_cut is not None and timing is not None
            fc_orig = session.read_cell(fuel_cut.id, 0, 0)
            self.assertTrue(
                session.write_table_cells(fuel_cut.id, {(0, 0): fc_orig + 125.0})
            )
            t_orig = session.read_cell(timing.id, 0, 0)
            self.assertTrue(session.write_table_cells(timing.id, {(0, 0): t_orig + 2.0}))
            self.assertEqual(mgr.cell_state(fuel_cut.address), LiveSyncState.SYNCED)
            self.assertEqual(mgr.cell_state(timing.address), LiveSyncState.SYNCED)

            # Pump normal telemetry frames at map slot 0 -> then switch active_map_index to 1.
            port = ctrl.allocate_source_port()
            gen = _ConfigurableMapDemoGenerator(ctrl.model.can_id, active_map_index=0)
            t = 10.0
            for tick in range(1, 12):
                t += 0.01
                for frame in gen.group(tick, t):
                    port.post(model.FrameRecord(frame.arbitration_id, frame.data, t, t))
            ctrl.pump()
            self.assertEqual(ctrl.model.selected_map, 1)

            gen.active_map_index = 1
            for tick in range(12, 24):
                t += 0.01
                for frame in gen.group(tick, t):
                    port.post(model.FrameRecord(frame.arbitration_id, frame.data, t, t))
            ctrl.pump()
            self.assertEqual(ctrl.model.selected_map, 2)
            self.assertEqual(mgr.cell_state(fuel_cut.address), LiveSyncState.IDLE)
            self.assertTrue(mgr.armed)

            # Trigger ECU reset via producer restart (large time jump + tick reset to 1).
            t_reset = t + 5.0
            for tick in range(1, 12):
                t_reset += 0.01
                for frame in gen.group(tick, t_reset):
                    port.post(
                        model.FrameRecord(frame.arbitration_id, frame.data, t_reset, t_reset)
                    )
            ctrl.pump()

            self.assertFalse(mgr.armed)
            self.assertEqual(mgr.active_slots, ())
            self.assertTrue(mgr.ram_diverged)
            self.assertEqual(mgr.cell_state(timing.address), LiveSyncState.FAILED)
        finally:
            harness2.close()

    def test_readback_verify_all_detects_silent_ram_divergence_and_revert_all_recovers(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            k_val = session.definition.table_by_name("Base Fuel Schedule K-Value")
            assert timing is not None and k_val is not None

            cell_off = timing.address + timing.storage_index(1, 2) * timing.element_width
            orig_t = session.read_cell(timing.id, 1, 2)
            self.assertTrue(session.write_table_cells(timing.id, {(1, 2): orig_t + 2.0}))
            orig_k = session.read_cell(k_val.id, 0, 0)
            self.assertTrue(session.write_table_cells(k_val.id, {(0, 0): orig_k + 4.0}))
            self.assertTrue(mgr.readback_verify_all())
            self.assertFalse(mgr.ram_diverged)

            # Silently corrupt one byte inside ECU RAM pool.
            alloc = mgr.active_slots[0]
            rel = cell_off - timing.address
            ecu.pool[alloc.pool_off + rel] ^= 0x01

            self.assertFalse(mgr.readback_verify_all())
            self.assertTrue(mgr.ram_diverged)
            self.assertEqual(mgr.cell_state(cell_off), LiveSyncState.FAILED)

            # Silently corrupt direct scalar shadow as well -> also caught.
            ecu.scalar_shadow[0] ^= 0xFF
            self.assertFalse(mgr.readback_verify_all())
            self.assertEqual(mgr.cell_state(k_val.address), LiveSyncState.FAILED)

            # revert_all() sends LT_REVERT_ALL, clears slots/states/ram_diverged, and locks ECU.
            reverted = mgr.revert_all()
            self.assertIn(Opcode.LT_REVERT_ALL, ecu.opcodes_seen)
            self.assertFalse(reverted.armed)
            self.assertFalse(reverted.ram_diverged)
            self.assertEqual(reverted.active_slots, ())
            self.assertEqual(ecu.active_rom_addresses(), set())
            self.assertTrue(ecu.locked)
            self.assertEqual(mgr.cell_state(cell_off), LiveSyncState.IDLE)
            self.assertEqual(mgr.cell_state(k_val.address), LiveSyncState.IDLE)
            self.assertEqual(
                bytes(ecu.scalar_shadow[0:2]),
                bytes(session.stock_bytes[k_val.address : k_val.address + 2]),
            )
        finally:
            harness.close()

    def test_flash_only_edit_sets_ram_diverged_and_undo_clears_failed_to_idle(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            sw = session.definition.table_by_name("Developer Immobilizer")
            assert sw is not None
            tx_before = ecu.tx_count
            self.assertTrue(session.write_switch_state(sw.id, "Disabled (IMMO OFF)"))
            self.assertEqual(ecu.tx_count, tx_before)
            self.assertEqual(mgr.table_state(sw.id), LiveSyncState.FAILED)
            self.assertTrue(mgr.ram_diverged)
            # readback_verify_all() must report False while rejected edit differs from stock.
            self.assertFalse(mgr.readback_verify_all())
            self.assertTrue(mgr.ram_diverged)

            # Undo back to stock clears FAILED -> IDLE and ram_diverged -> False with zero CAN frames.
            tx_before_undo = ecu.tx_count
            self.assertIsNotNone(session.undo())
            self.assertEqual(ecu.tx_count, tx_before_undo)
            self.assertEqual(mgr.table_state(sw.id), LiveSyncState.IDLE)
            self.assertFalse(mgr.ram_diverged)
            self.assertEqual(mgr.last_error, "")
            self.assertTrue(mgr.readback_verify_all())
        finally:
            harness.close()

    def test_preflight_rejects_dual_maf_and_mirrored_table_when_pool_fits_only_one_copy(self):
        # 1) Dual MAF: each bank is 128 B; pool_size=192 fits 1 bank but NOT both banks (256 B).
        harness_maf = self._open_harness(pool_size=192)
        try:
            mgr = harness_maf.manager
            session = harness_maf.session
            ecu = harness_maf.ecu
            mgr.arm()

            maf_b1 = session.definition.table_by_name("MAF Sensor Transfer - Bank 1")
            assert maf_b1 is not None
            orig = session.read_cell(maf_b1.id, 0, 10)
            tx_before = ecu.tx_count
            self.assertTrue(session.write_table_cells(maf_b1.id, {(0, 10): orig + 5.0}))
            # Must reject atomically before mapping either bank: ZERO CAN frames, ZERO slots!
            self.assertEqual(ecu.tx_count, tx_before)
            self.assertEqual(mgr.active_slots, ())
            self.assertEqual(ecu.active_rom_addresses(), set())
            self.assertEqual(mgr.table_state(maf_b1.id), LiveSyncState.FAILED)
            self.assertTrue(mgr.ram_diverged)

            # Undo returns unmapped Dual MAF to stock: IDLE, zero CAN frames, zero slots allocated.
            self.assertIsNotNone(session.undo())
            self.assertEqual(ecu.tx_count, tx_before)
            self.assertEqual(mgr.active_slots, ())
            self.assertEqual(mgr.table_state(maf_b1.id), LiveSyncState.IDLE)
            self.assertFalse(mgr.ram_diverged)
        finally:
            harness_maf.close()

        # 2) Mirrored pool table (e.g. DBW primary + validation copy): pool fits 1 copy, not 2.
        probe_session = RomSession.open_image(self.jk08a_path, self.pack)
        mirrored_tbl = next(
            t
            for t in probe_session.definition.tables
            if t.mirrors
            and t.live_tuning is not None
            and t.live_tuning.capability in ("2d_finisher", "explicit_1d", "hooked_implicit_1d")
        )
        # Pool fits 1 copy (byte_length) plus 16 B, strictly less than 2 copies.
        one_copy_pool = ((mirrored_tbl.byte_length + 16) + 3) & ~3
        self.assertLess(one_copy_pool, mirrored_tbl.byte_length * mirrored_tbl.copy_count)

        harness_mir = self._open_harness(pool_size=one_copy_pool)
        try:
            mgr = harness_mir.manager
            session = harness_mir.session
            ecu = harness_mir.ecu
            mgr.arm()

            orig = session.read_cell(mirrored_tbl.id, 0, 0)
            step = (
                mirrored_tbl.scaling.fine_step()
                if mirrored_tbl.scaling is not None
                else 1.0
            )
            tx_before = ecu.tx_count
            self.assertTrue(
                session.write_table_cells(mirrored_tbl.id, {(0, 0): orig + step * 2.0})
            )
            self.assertEqual(ecu.tx_count, tx_before)
            self.assertEqual(mgr.active_slots, ())
            self.assertEqual(ecu.active_rom_addresses(), set())
            self.assertFalse(mgr.is_table_mapped(mirrored_tbl.id))
            self.assertEqual(mgr.table_state(mirrored_tbl.id), LiveSyncState.FAILED)
            self.assertTrue(mgr.ram_diverged)
        finally:
            harness_mir.close()

    def test_unmap_slot_atomically_unmaps_linked_and_mirrored_peers(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm()

            # 1) Dual MAF linked pair: unmap Bank 1 slot -> both Bank 1 and Bank 2 unmapped.
            maf_b1 = session.definition.table_by_name("MAF Sensor Transfer - Bank 1")
            maf_b2 = session.definition.table_by_name("MAF Sensor Transfer - Bank 2")
            assert maf_b1 is not None and maf_b2 is not None
            orig = session.read_cell(maf_b1.id, 0, 10)
            self.assertTrue(session.write_table_cells(maf_b1.id, {(0, 10): orig + 5.0}))
            self.assertTrue(mgr.is_table_mapped(maf_b1.id))
            self.assertTrue(mgr.is_table_mapped(maf_b2.id))
            self.assertEqual(len(mgr.active_slots), 2)

            b1_slot = next(s.slot for s in mgr.active_slots if s.rom_addr == maf_b1.address)
            mgr.unmap_slot(b1_slot)
            self.assertEqual(mgr.active_slots, ())
            self.assertEqual(ecu.active_rom_addresses(), set())
            self.assertFalse(mgr.is_table_mapped(maf_b1.id))
            self.assertFalse(mgr.is_table_mapped(maf_b2.id))

            # 2) Mirrored table: unmap primary slot -> all mirror copies unmapped together.
            mirrored_tbl = next(
                t
                for t in session.definition.tables
                if t.mirrors
                and t.live_tuning is not None
                and t.live_tuning.capability in ("2d_finisher", "explicit_1d", "hooked_implicit_1d")
            )
            m_orig = session.read_cell(mirrored_tbl.id, 0, 0)
            step = (
                mirrored_tbl.scaling.fine_step()
                if mirrored_tbl.scaling is not None
                else 1.0
            )
            self.assertTrue(
                session.write_table_cells(mirrored_tbl.id, {(0, 0): m_orig + step * 2.0})
            )
            self.assertTrue(mgr.is_table_mapped(mirrored_tbl.id))
            self.assertEqual(
                ecu.active_rom_addresses(), set(mirrored_tbl.all_addresses)
            )
            # Simulate partial mapping check: is_table_mapped requires ALL all_addresses.
            mirror_addr = mirrored_tbl.mirrors[0]
            saved_slot = mgr._slot_by_rom_addr.pop(mirror_addr)
            self.assertFalse(mgr.is_table_mapped(mirrored_tbl.id))
            mgr._slot_by_rom_addr[mirror_addr] = saved_slot
            self.assertTrue(mgr.is_table_mapped(mirrored_tbl.id))

            prim_slot = next(
                s.slot for s in mgr.active_slots if s.rom_addr == mirrored_tbl.address
            )
            mgr.unmap_slot(prim_slot)
            self.assertEqual(mgr.active_slots, ())
            self.assertEqual(ecu.active_rom_addresses(), set())
            self.assertFalse(mgr.is_table_mapped(mirrored_tbl.id))
        finally:
            harness.close()

    def test_controller_capture_dedup_handles_over_128_rx_frames_without_stale_replay(self):
        ctrl = dashboard_controller.DashboardController(
            model=model.DashboardModel(0x6F0, 1),
            settings=dashboard_settings.Settings(),
            inbox=Inbox(),
        )
        try:
            ctrl.generation = 1
            received: list[bytes] = []
            ctrl.add_live_tuning_rx_listener(
                lambda _arb, payload: received.append(payload)
            )
            capture = ctrl.source_capture()
            port = ctrl.allocate_source_port()
            resp_id = response_can_id(0x6F0)

            total = 250
            for idx in range(total):
                payload = encode_response(
                    Opcode.LT_READ, Status.OK, struct.pack(">I", idx)
                )
                frame = model.FrameRecord(resp_id, payload, 1.0 + idx * 0.001, 1.0 + idx * 0.001)
                stamped = capture(frame)
                port.post(stamped)

            self.assertEqual(len(received), total)
            # Draining all 250 frames via pump() must NOT replay any frame!
            ctrl.pump()
            self.assertEqual(len(received), total)
            self.assertEqual(len(ctrl._lt_capture_seen), 0)

            # Manual inbox.post() without source_capture() must still dispatch once.
            manual_payload = encode_response(Opcode.LT_HELLO, Status.OK, b"\x01\x02\x03\x04")
            port.post(model.FrameRecord(resp_id, manual_payload, 5.0, 5.0))
            ctrl.pump()
            self.assertEqual(len(received), total + 1)
            self.assertEqual(received[-1], manual_payload)
        finally:
            ctrl.close(timeout=1.0)

    def test_lifecycle_silent_while_disarmed_and_ecu_reset_probes_hello_for_stall(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu

            events_seen: list[object] = []
            mgr.add_state_listener(events_seen.append)

            # While disarmed & never connected, disconnect/reset must be completely silent.
            mgr.on_bus_disconnect()
            mgr.on_ecu_reset()
            self.assertEqual(events_seen, [])
            self.assertEqual(mgr.last_error, "")
            self.assertFalse(mgr.ram_diverged)

            # Arm and edit a table.
            mgr.arm()
            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert timing is not None
            orig = session.read_cell(timing.id, 3, 3)
            self.assertTrue(session.write_table_cells(timing.id, {(3, 3): orig + 2.0}))
            self.assertEqual(len(mgr.active_slots), 1)
            events_seen.clear()

            # Transient telemetry stall: ECU did NOT reset (still unlocked & active_count == 1).
            # on_ecu_reset() probes LT_HELLO(0) and ignores the false reset!
            mgr.on_ecu_reset()
            self.assertTrue(mgr.armed)
            self.assertEqual(len(mgr.active_slots), 1)
            self.assertFalse(mgr.ram_diverged)
            self.assertEqual(mgr.last_error, "")
            self.assertEqual(events_seen, [])

            # Real ECU reset: ECU clears slots and re-locks -> LT_HELLO(0) confirms reset!
            ecu.reset_ecu()
            mgr.on_ecu_reset()
            self.assertFalse(mgr.armed)
            self.assertEqual(mgr.active_slots, ())
            self.assertTrue(mgr.ram_diverged)
            self.assertIn("ECU reset", mgr.last_error)
            self.assertGreaterEqual(len(events_seen), 1)
        finally:
            harness.close()

    def test_reconnect_sync_recovers_slot_cell_states_and_region1_region2_scalars(self):
        harness = self._open_harness(mscf_present=True)
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu
            mgr.arm(initial_active_map_slot=0)

            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            k_val = session.definition.table_by_name("Base Fuel Schedule K-Value")
            fuel_cut = session.definition.table_by_name(
                "Map 1 - Engine Speed Limit - Fuel Cut"
            )
            assert timing is not None and k_val is not None and fuel_cut is not None

            t_off = timing.address + timing.storage_index(2, 2) * timing.element_width
            self.assertTrue(
                session.write_table_cells(
                    timing.id, {(2, 2): session.read_cell(timing.id, 2, 2) + 2.0}
                )
            )
            self.assertTrue(
                session.write_table_cells(
                    k_val.id, {(0, 0): session.read_cell(k_val.id, 0, 0) + 5.0}
                )
            )
            self.assertTrue(
                session.write_table_cells(
                    fuel_cut.id, {(0, 0): session.read_cell(fuel_cut.id, 0, 0) + 125.0}
                )
            )
            mgr.disarm(revert=False)

            # Brand-new manager reconnects to ECU with matching working ROM:
            # must recover slot _cell_states, Region 1 K-Value, and Region 2 fuel_cut!
            mgr2 = LiveTuningManager(
                session,
                harness.transport,
                expected_fingerprint=ecu.fingerprint,
                initial_active_map_slot=0,
            )
            status2 = mgr2.arm()
            self.assertTrue(status2.armed)
            self.assertFalse(status2.ram_diverged)
            self.assertEqual(mgr2.cell_state(t_off), LiveSyncState.SYNCED)
            self.assertEqual(mgr2.table_state(k_val.id), LiveSyncState.SYNCED)
            self.assertEqual(mgr2.cell_state(fuel_cut.address), LiveSyncState.SYNCED)
            self.assertTrue(mgr2.readback_verify_all())
            mgr2.disarm(revert=False)

            # Now reconnect with a fresh stock session (working != ECU RAM):
            # reconnect_sync() must flag mismatched pool & scalar cells FAILED + ram_diverged!
            stock_session = RomSession.open_image(self.jk08a_path, self.pack)
            mgr3 = LiveTuningManager(
                stock_session,
                harness.transport,
                expected_fingerprint=ecu.fingerprint,
                initial_active_map_slot=0,
            )
            status3 = mgr3.arm()
            self.assertTrue(status3.armed)
            self.assertTrue(status3.ram_diverged)
            self.assertEqual(mgr3.cell_state(t_off), LiveSyncState.FAILED)
            self.assertEqual(mgr3.table_state(k_val.id), LiveSyncState.FAILED)
            self.assertEqual(mgr3.cell_state(fuel_cut.address), LiveSyncState.FAILED)
            mgr3.disarm(revert=False)
        finally:
            harness.close()

    def test_table_state_surfaces_axis_state_max_slots_property_and_arm_relocks_on_failure(self):
        harness = self._open_harness()
        try:
            mgr = harness.manager
            session = harness.session
            ecu = harness.ecu

            # Verify arm() best-effort relocks ECU if reconnect_sync() raises after LT_UNLOCK.
            with mock.patch.object(
                harness.transport,
                "discover_slots",
                side_effect=RuntimeError("simulated discover failure"),
            ):
                with self.assertRaises(LiveTuningError):
                    mgr.arm()
            self.assertFalse(mgr.armed)
            self.assertTrue(ecu.locked)

            # Normal arm succeeds and exposes max_slots publicly.
            mgr.arm()
            self.assertEqual(mgr.max_slots, 16)

            # Editing explicit x_axis surfaces SYNCED (and FAILED on non-monotonic edit)
            # through table_state(timing.id).
            timing = session.definition.table_by_name(
                "Map 1 - Ignition Timing Surface - High-Octane State"
            )
            assert timing is not None and timing.x_axis is not None
            orig_vals = [float(v) for v in session.read_axis_values(timing.id, "x")]
            edit_idx = 2
            new_val = (orig_vals[2] + orig_vals[3]) / 2.0
            if new_val == orig_vals[2]:
                for idx in range(len(orig_vals) - 1):
                    if orig_vals[idx + 1] > orig_vals[idx]:
                        edit_idx = idx
                        new_val = (orig_vals[idx] + orig_vals[idx + 1]) / 2.0
                        break
            self.assertTrue(
                session.write_axis_values(timing.id, "x", {edit_idx: new_val})
            )
            self.assertEqual(mgr.table_state(timing.id), LiveSyncState.SYNCED)

            self.assertTrue(
                session.write_axis_values(
                    timing.id, "x", {edit_idx: orig_vals[edit_idx + 1] + 20.0}
                )
            )
            self.assertEqual(mgr.table_state(timing.id), LiveSyncState.FAILED)
        finally:
            harness.close()

    def test_transport_quiet_bus_drain_captures_late_read_reply_without_phase_slip(self):
        ctrl = dashboard_controller.DashboardController(
            model=model.DashboardModel(0x6F0, 1),
            settings=dashboard_settings.Settings(),
            inbox=Inbox(),
        )
        try:
            ctrl.generation = 1
            ctrl.source_state = "connected"
            ctrl.control_requests = sources.ControlMailbox(capacity=16)
            ctrl.control_active = True
            ctrl.demo_source = False
            capture = ctrl.source_capture()
            resp_id = response_can_id(0x6F0)

            tx_frames: list[bytes] = []

            def _delayed_submit(payload: bytes, **_kwargs) -> bool:
                tx_frames.append(bytes(payload))
                if len(tx_frames) == 1:
                    # timeout_s=0.20 -> quiet_s = min(0.06, 0.05) = 0.05s.
                    # Delay 0.22s lands cleanly inside the quiet-bus drain window [0.20, 0.25].
                    def _late_reply() -> None:
                        time.sleep(0.22)
                        reply = encode_response(
                            Opcode.LT_READ, Status.OK, b"\xDE\xAD\xBE\xEF"
                        )
                        now = time.monotonic()
                        capture(model.FrameRecord(resp_id, reply, now, now))

                    threading.Thread(target=_late_reply, daemon=True).start()
                elif len(tx_frames) == 2:
                    # For LT_WRITE_SMALL (expected_seq=7): first emit a stale OK reply
                    # with d0=6, then emit the matching reply with d0=7.
                    def _stale_then_good() -> None:
                        now = time.monotonic()
                        stale = encode_response(
                            Opcode.LT_WRITE_SMALL, Status.OK, b"\x06\x00\x00\x00"
                        )
                        capture(model.FrameRecord(resp_id, stale, now, now))
                        good = encode_response(
                            Opcode.LT_WRITE_SMALL, Status.OK, b"\x07\x00\x00\x00"
                        )
                        capture(model.FrameRecord(resp_id, good, now, now))

                    threading.Thread(target=_stale_then_good, daemon=True).start()
                return True

            ctrl.submit_live_tuning_frame = _delayed_submit  # type: ignore[method-assign]
            transport = VqLiveTuningTransport(
                ctrl, base_can_id=0x6F0, timeout_s=0.20, max_retries=1
            )
            try:
                data = transport.read_bytes(READ_REGION_POOL, 0, 4)
                self.assertEqual(data, b"\xDE\xAD\xBE\xEF")
                # Late reply was caught in quiet-bus drain window without sending a duplicate!
                self.assertEqual(len(tx_frames), 1)

                st = transport.write_small(0, b"\x42", seq=7)
                self.assertEqual(st, Status.OK)
                self.assertEqual(len(tx_frames), 2)
            finally:
                transport.close()
        finally:
            ctrl.close(timeout=1.0)

    def test_chunked_staging_fallback_aligns_16bit_table_runs_without_tearing(self):
        # Find a 16-bit pool-backed table > 64 bytes (e.g. Dual MAF Bank 1 = 128 B u16).
        # Size the pool so Dual MAF (2x 128 B = 256 B) fits once, leaving < 128 B free
        # so multi-cell edit > 64 B falls back to chunked staging instead of ping-pong!
        harness = self._open_harness(pool_size=280)
        try:
            mgr = harness.manager
            session = harness.session
            mgr.arm()

            maf_b1 = session.definition.table_by_name("MAF Sensor Transfer - Bank 1")
            assert maf_b1 is not None
            self.assertEqual(maf_b1.element_width, 2)
            self.assertGreater(maf_b1.byte_length, STAGING_SIZE)

            # Spy on transport.write_staging calls to verify even offset & even length (no tearing).
            staging_calls: list[tuple[int, int, int]] = []
            orig_write_staging = harness.transport.write_staging

            def _spy_write_staging(slot: int, pool_off: int, data: bytes) -> int:
                staging_calls.append((slot, pool_off, len(data)))
                return orig_write_staging(slot, pool_off, data)

            # Edit 35 cells (70 bytes > 64 B staging_size) on Bank 1.
            updates = {}
            for col in range(35):
                updates[(0, col)] = session.read_cell(maf_b1.id, 0, col) + 1.0
            with mock.patch.object(
                harness.transport, "write_staging", side_effect=_spy_write_staging
            ):
                self.assertTrue(session.write_table_cells(maf_b1.id, updates))

            self.assertGreaterEqual(len(staging_calls), 2)
            for _slot, pool_off, length in staging_calls:
                self.assertEqual(pool_off % 2, 0)
                self.assertEqual(length % 2, 0)
            self.assertEqual(mgr.table_state(maf_b1.id), LiveSyncState.SYNCED)
            self.assertTrue(mgr.readback_verify_all())
        finally:
            harness.close()


class SourcesLiveTuningResponseIdTest(unittest.TestCase):
    def test_run_pcan_data_ids_includes_live_tuning_response_id(self):
        base_id = 0x6E0
        resp_id = response_can_id(base_id)
        self.assertEqual(resp_id, 0x6EE)

        stop = threading.Event()
        events: list[object] = []
        frames = [
            model.FrameRecord(0x123, b"\x01" * 8, 1.0),
            model.FrameRecord(resp_id, b"\xA0\x00\x01\x0B\xC0\x80\x00\x00", 1.01),
        ]

        class _FakePcanBus:
            def __init__(self, **_kwargs):
                self._iter = iter(frames)

            def recv(self, timeout):
                del timeout
                try:
                    return next(self._iter)
                except StopIteration:
                    stop.set()
                    return None

            def shutdown(self):
                pass

        fake_can = types.SimpleNamespace(
            Bus=_FakePcanBus,
            BusState=types.SimpleNamespace(PASSIVE="passive", ACTIVE="active"),
        )
        with mock.patch.dict(sys.modules, {"can": fake_can}):
            sources.run_pcan(
                sources.PcanConfiguration(can_id=base_id, listen_only=False),
                stop,
                events.append,
            )

        emitted_ids = [
            e.arbitration_id for e in events if isinstance(e, model.FrameRecord)
        ]
        self.assertIn(resp_id, emitted_ids)
        self.assertNotIn(0x123, emitted_ids)

    def test_run_transport_data_ids_includes_live_tuning_response_id(self):
        base_id = 0x6E0
        resp_id = response_can_id(base_id)
        self.assertEqual(resp_id, 0x6EE)

        stop = threading.Event()
        events: list[object] = []
        frames = [
            model.FrameRecord(0x123, b"\x01" * 8, 1.0),
            model.FrameRecord(resp_id, b"\xA0\x00\x01\x0B\xC0\x80\x00\x00", 1.01),
        ]

        class _FakeConn(TransportConnection):
            def __init__(self, config: TransportConfig) -> None:
                super().__init__(config)
                self._iter = iter(frames)

            def open(self) -> None:
                self._open = True

            def close(self) -> None:
                self._open = False

            def recv_frame(self, timeout_s: float = 0.1):
                del timeout_s
                try:
                    return next(self._iter)
                except StopIteration:
                    stop.set()
                    return None

        class _FakeProvider(TransportProvider):
            provider_id = "fake-lt-can"
            display_name = "Fake Live Tuning CAN"
            kind = "can"
            capabilities = TransportCapabilities(can_frames=True)

            def live_can_interfaces(self) -> tuple[str, ...]:
                return ("fake",)

            def open(self, config: TransportConfig) -> TransportConnection:
                conn = _FakeConn(config)
                conn.open()
                return conn

        reg = TransportRegistry()
        reg.register(_FakeProvider())

        sources.run_transport(
            sources.PcanConfiguration(
                channel="CH0",
                can_id=base_id,
                listen_only=False,
                provider_id="fake-lt-can",
                interface="fake",
                protocol="fake",
            ),
            stop,
            events.append,
            registry=reg,
        )

        emitted_ids = [
            e.arbitration_id for e in events if isinstance(e, model.FrameRecord)
        ]
        self.assertIn(resp_id, emitted_ids)
        self.assertNotIn(0x123, emitted_ids)


class VqHrPluginLiveTuningRegistrationTest(unittest.TestCase):
    def test_vq_hr_plugin_registers_live_tuning_provider_and_capability(self):
        self.assertIn("live_tuning", VqHrPlugin.manifest.capabilities)

        host = create_plugin_host(include_vq_defaults=True)
        provider = host.live_tuning_providers.get(VQ_LIVE_TUNING_PROVIDER_ID)
        self.assertIsNotNone(provider)
        self.assertIsInstance(provider, VqLiveTuningProvider)
        self.assertEqual(provider.provider_id, "vq_hr.ramtune_v1")
        self.assertTrue(provider.supports_live_ram)
        self.assertEqual(provider.supported_ecus, VQ_LIVE_TUNING_SUPPORTED_ECUS)
        self.assertEqual(provider.supported_ecus, ("JK08A", "JK00A", "JK03A", "JK03B"))

        ctrl = dashboard_controller.DashboardController(
            model=model.DashboardModel(0x6F0, 1),
            settings=dashboard_settings.Settings(),
            inbox=Inbox(),
            plugin_host=host,
        )
        try:
            transport = provider.create_transport(ctrl)
            try:
                self.assertIsInstance(transport, VqLiveTuningTransport)
                self.assertEqual(transport.control_id, 0x6FF)
                self.assertEqual(transport.response_id, 0x6FE)
            finally:
                transport.close()
        finally:
            ctrl.close(timeout=1.0)


if __name__ == "__main__":
    unittest.main()
