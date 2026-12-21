"""Stream, scalar, and read command handler mixin for ``LiveTuningModel``."""

from __future__ import annotations

import struct

from patches._live_tuning_config import _check_axis_monotonic, _ranges_overlap
from patches._live_tuning_specs import (
    JK08A_MS_THROTTLE_SHADOW_OFFSET,
    ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET,
    ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET,
    ME3B_MS_THROTTLE_SHADOW_OFFSET,
)
from tools.logs.live_tuning_protocol import (
    COMMIT_MODE_PING_PONG,
    COMMIT_MODE_STAGING,
    COMMIT_MODE_VERIFY_ONLY,
    MAP_FLAG_AXIS_U16_MONO,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_COPY_FLASH,
    MAP_FLAG_VALID_MASK,
    MAX_SLOT_LENGTH,
    READ_REGION_MS_LIMITERS,
    READ_REGION_POOL,
    READ_REGION_REDIRECT_TABLE,
    READ_REGION_SCALARS,
    SCALAR_REVERT_ALL,
    SLOT_NONE,
    STAGING_SIZE,
    STREAM_MODE_INACTIVE_POOL,
    STREAM_MODE_STAGING,
    Status,
    crc16_ccitt_false_update,
)


class _LiveTuningCommandHandlersMixin:
    """Map, write-small, stream, scalar, and read opcode handlers for ``LiveTuningModel``."""

    def _handle_map_prep(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        self.prep_valid = False
        slot = args[0]
        rom_addr = (args[1] << 16) | (args[2] << 8) | args[3]
        flags = args[4]

        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if (flags & ~MAP_FLAG_VALID_MASK) != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if (flags & MAP_FLAG_AXIS_U8_MONO) and (flags & MAP_FLAG_AXIS_U16_MONO):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if rom_addr == 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        existing_rom, _, _, _, _ = self.slot_info(slot)
        if existing_rom != 0:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        for _, active_rom, _, _, _ in self._active_slots():
            if active_rom == rom_addr:
                return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"

        self.prep_valid = True
        self.prep_slot = slot
        self.prep_rom_addr = rom_addr
        self.prep_flags = flags
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_map_commit(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        slot, pool_off, length = struct.unpack(">BHH", args)
        prep_ok = self.prep_valid and self.prep_slot == slot
        rom_addr = self.prep_rom_addr
        flags = self.prep_flags
        self.prep_valid = False

        if not prep_ok:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        existing_rom, _, _, _, old_gen = self.slot_info(slot)
        if existing_rom != 0:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        if not (1 <= length <= MAX_SLOT_LENGTH):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if (pool_off & 3) != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if pool_off + length > self.config.pool_size:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if (flags & MAP_FLAG_AXIS_U8_MONO) and length < 2:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if (flags & MAP_FLAG_AXIS_U16_MONO) and (length < 4 or (length & 1) != 0):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if not self._within_allowed_window(rom_addr, length):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if self._overlaps_active_slot(pool_off, length):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"

        if flags & MAP_FLAG_COPY_FLASH:
            self.pool[pool_off : pool_off + length] = self._read_rom(rom_addr, length)
        elif flags & (MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO):
            if not _check_axis_monotonic(self.pool[pool_off : pool_off + length], flags):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"

        ram_addr = self.pool_base + pool_off
        struct.pack_into(">II", self.redirect_table, slot * 8, rom_addr, ram_addr)
        struct.pack_into(
            ">HBB",
            self.redirect_meta,
            slot * 4,
            length,
            flags,
            (old_gen + 1) & 0xFF,
        )
        self.active_count += 1
        if slot + 1 > self.scan_limit:
            self.scan_limit = slot + 1
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_unmap(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        slot = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        existing_rom, _, _, _, _ = self.slot_info(slot)
        if existing_rom == 0:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"

        self.redirect_table[slot * 8 : slot * 8 + 8] = b"\x00" * 8
        self.redirect_meta[slot * 4 : slot * 4 + 3] = b"\x00\x00\x00"
        self.active_count -= 1
        self._recompute_scan_limit()
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_write_small(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        hdr, seq, val0, val1 = struct.unpack(">HBBB", args)
        pool_off = hdr >> 1
        w2 = hdr & 1
        width = 2 if w2 else 1

        if not w2 and val1 != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if w2 and (pool_off & 1) != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if pool_off + width > self.config.pool_size:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"

        axis_mask = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO
        for _, _, s_off, s_len, s_flags in self._active_slots():
            if (s_flags & axis_mask) and _ranges_overlap(pool_off, width, s_off, s_len):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if w2:
            self.pool[pool_off] = val0
            self.pool[pool_off + 1] = val1
        else:
            self.pool[pool_off] = val0
        return Status.OK, bytes((seq, 0, 0, 0))

    def _handle_stream_set(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        pool_off, length, mode = struct.unpack(">HHB", args)

        if mode == STREAM_MODE_STAGING:
            if not (1 <= length <= STAGING_SIZE):
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            if pool_off + length > self.config.pool_size:
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        elif mode == STREAM_MODE_INACTIVE_POOL:
            if not (1 <= length <= MAX_SLOT_LENGTH):
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            if (pool_off & 3) != 0:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if pool_off + length > self.config.pool_size:
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            if self._overlaps_active_slot(pool_off, length):
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        else:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        self.stream_active = True
        self.stream_mode = mode
        self.stream_pool_off = pool_off
        self.stream_length = length
        self.stream_pos = 0
        self.stream_seq = 0
        self.stream_crc = 0xFFFF
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_stream_data(self, args: bytes) -> tuple[Status, bytes]:
        if not self.stream_active:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
        seq = args[0]
        chunk = args[1:5]
        remaining = self.stream_length - self.stream_pos
        if remaining <= 0:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if seq != self.stream_seq:
            return Status.ERR_SEQ, b"\x00\x00\x00\x00"
        count = min(4, remaining)
        if any(chunk[count:4]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if self.stream_mode == STREAM_MODE_STAGING:
            self.staging[self.stream_pos : self.stream_pos + count] = chunk[:count]
        else:
            dst = self.stream_pool_off + self.stream_pos
            self.pool[dst : dst + count] = chunk[:count]

        self.stream_crc = crc16_ccitt_false_update(self.stream_crc, chunk[:count])
        self.stream_pos += count
        self.stream_seq = (self.stream_seq + 1) & 0xFF
        return Status.OK, bytes((seq, 0, 0, 0))

    def _handle_stream_commit(self, args: bytes) -> tuple[Status, bytes]:
        if not self.stream_active:
            return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"

        crc16, slot, commit_mode, pad = struct.unpack(">HBBB", args)
        mode = self.stream_mode
        pool_off = self.stream_pool_off
        length = self.stream_length
        pos = self.stream_pos
        running_crc = self.stream_crc
        self.stream_active = False

        if pad != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if pos != length:
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
        if running_crc != crc16:
            return Status.ERR_STREAM_CRC, b"\x00\x00\x00\x00"

        axis_mask = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO

        if commit_mode == COMMIT_MODE_STAGING:
            if mode != STREAM_MODE_STAGING:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if slot == SLOT_NONE:
                if self._overlaps_active_slot(pool_off, length):
                    return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            else:
                if slot >= self.config.max_slots:
                    return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
                s_rom, s_ram, s_len, s_flags, _ = self.slot_info(slot)
                if s_rom == 0:
                    return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
                s_off = s_ram - self.pool_base
                if pool_off < s_off or (pool_off + length) > (s_off + s_len):
                    return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
                if s_flags & axis_mask:
                    if pool_off != s_off or length != s_len:
                        return Status.ERR_ARG, b"\x00\x00\x00\x00"
                    if not _check_axis_monotonic(self.staging[:length], s_flags):
                        return Status.ERR_ARG, b"\x00\x00\x00\x00"
            self.pool[pool_off : pool_off + length] = self.staging[:length]
            return Status.OK, b"\x00\x00\x00\x00"

        if commit_mode == COMMIT_MODE_PING_PONG:
            if mode != STREAM_MODE_INACTIVE_POOL:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if slot >= self.config.max_slots:
                return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"
            s_rom, _, s_len, s_flags, old_gen = self.slot_info(slot)
            if s_rom == 0:
                return Status.ERR_SLOT_STATE, b"\x00\x00\x00\x00"
            if length != s_len:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if (s_flags & axis_mask) and not _check_axis_monotonic(
                self.pool[pool_off : pool_off + length], s_flags
            ):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            new_ram = self.pool_base + pool_off
            struct.pack_into(">II", self.redirect_table, slot * 8, s_rom, new_ram)
            self.redirect_meta[slot * 4 + 3] = (old_gen + 1) & 0xFF
            return Status.OK, b"\x00\x00\x00\x00"

        if commit_mode == COMMIT_MODE_VERIFY_ONLY:
            if mode != STREAM_MODE_INACTIVE_POOL or slot != SLOT_NONE:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            return Status.OK, b"\x00\x00\x00\x00"

        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_scalar_set(self, args: bytes) -> tuple[Status, bytes]:
        scalar_id, sub_off, val0, val1, width_seq = struct.unpack(">BBBBB", args)
        width = 2 if (width_seq & 0x80) else 1
        seq = width_seq & 0x7F
        if width == 1 and val1 != 0:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        value = ((val0 << 8) | val1) if width == 2 else val0

        if scalar_id < self.config.scalar_count:
            spec = self._direct_scalars[scalar_id]
            if width != spec.width or sub_off not in spec.allowed_sub_offs:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            if spec.reject_zero and value == 0:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            dst = spec.shadow_off + sub_off
            if width == 1:
                self.scalar_shadow[dst] = val0
            else:
                self.scalar_shadow[dst] = val0
                self.scalar_shadow[dst + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if scalar_id == 7:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            if self.rom == "1ME3B":
                if width != 2 or sub_off not in (0, 2):
                    return Status.ERR_ARG, b"\x00\x00\x00\x00"
                dst = ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET + sub_off
                self.ms_limiter_shadow[dst] = val0
                self.ms_limiter_shadow[dst + 1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            if width != 2 or sub_off not in (0, 2, 4, 6):
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            self.ms_limiter_shadow[sub_off] = val0
            self.ms_limiter_shadow[sub_off + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if scalar_id == 8:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            if self.rom == "1ME3B":
                if width != 2 or sub_off != 0:
                    return Status.ERR_ARG, b"\x00\x00\x00\x00"
                dst = ME3B_MS_THROTTLE_SHADOW_OFFSET
                self.ms_limiter_shadow[dst] = val0
                self.ms_limiter_shadow[dst + 1] = val1
                return Status.OK, bytes((seq, 0, 0, 0))
            if width != 2 or sub_off != 8:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            dst = JK08A_MS_THROTTLE_SHADOW_OFFSET + sub_off
            self.ms_limiter_shadow[dst] = val0
            self.ms_limiter_shadow[dst + 1] = val1
            self.throttle_runtime_mirror[0] = val0
            self.throttle_runtime_mirror[1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        if scalar_id == 9 and self.rom == "1ME3B":
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            if width != 2 or sub_off >= 32 or (sub_off & 1) != 0:
                return Status.ERR_ARG, b"\x00\x00\x00\x00"
            dst = ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET + sub_off
            self.ms_limiter_shadow[dst] = val0
            self.ms_limiter_shadow[dst + 1] = val1
            return Status.OK, bytes((seq, 0, 0, 0))

        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_scalar_revert(self, args: bytes) -> tuple[Status, bytes]:
        scalar_id = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if scalar_id < self.config.scalar_count:
            self._restore_direct_scalar(scalar_id)
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == 7:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            slot = self._normalized_ms_slot()
            if self.rom == "1ME3B":
                self.ms_limiter_shadow[0:4] = self.ms_fuel_cut_caps[slot]
            else:
                self.ms_limiter_shadow[0:8] = self.ms_fuel_cut_tables[slot]
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == 8:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            slot = self._normalized_ms_slot()
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[slot])
            if self.rom == "1ME3B":
                self.ms_limiter_shadow[40:42] = throttle_bytes
            else:
                self.ms_limiter_shadow[24:26] = throttle_bytes
                self.throttle_runtime_mirror[0:2] = throttle_bytes
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == 9 and self.rom == "1ME3B":
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            slot = self._normalized_ms_slot()
            self.ms_limiter_shadow[4:36] = self.ms_fuel_cut_curves[slot]
            return Status.OK, b"\x00\x00\x00\x00"

        if scalar_id == SCALAR_REVERT_ALL:
            self._restore_all_direct_scalars()
            if self.mscf_present:
                self.limiter_commit(self.active_map_slot)
            return Status.OK, b"\x00\x00\x00\x00"

        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_read(self, args: bytes) -> tuple[Status, bytes]:
        region, offset, length, _seq = struct.unpack(">BHBB", args)
        if not (1 <= length <= 4):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if region == READ_REGION_POOL:
            buf: bytes | bytearray = self.pool
        elif region == READ_REGION_SCALARS:
            buf = self.scalar_shadow
        elif region == READ_REGION_MS_LIMITERS:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, b"\x00\x00\x00\x00"
            buf = self.ms_limiter_shadow
        elif region == READ_REGION_REDIRECT_TABLE:
            buf = bytes(self.redirect_table) + bytes(self.redirect_meta)
        else:
            return Status.ERR_ARG, b"\x00\x00\x00\x00"

        if offset + length > len(buf):
            return Status.ERR_BOUNDS, b"\x00\x00\x00\x00"

        chunk = bytes(buf[offset : offset + length]).ljust(4, b"\x00")
        return Status.OK, chunk
