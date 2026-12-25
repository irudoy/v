"""Stream, scalar, and read command handler mixin for ``LiveTuningModel``."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from patches.live_tuning._live_tuning_config import _check_axis_monotonic, _ranges_overlap
from patches.live_tuning._live_tuning_specs import (
    JK08A_MS_THROTTLE_SHADOW_OFFSET,
    ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET,
    ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET,
    ME3B_MS_THROTTLE_SHADOW_OFFSET,
)
from tools.protocols.live_tuning_protocol import (
    COMMIT_MODE_PING_PONG,
    COMMIT_MODE_STAGING,
    COMMIT_MODE_VERIFY_ONLY,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_AXIS_U16_MONO,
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

if TYPE_CHECKING:
    from patches.live_tuning._live_tuning_config import LiveTuningConfig
    from patches.live_tuning._live_tuning_specs import DirectScalarSpec

_ZERO4 = b"\x00\x00\x00\x00"
_AXIS_MONO_MASK = MAP_FLAG_AXIS_U8_MONO | MAP_FLAG_AXIS_U16_MONO


@dataclass(frozen=True)
class _StreamSnapshot:
    mode: int
    pool_off: int
    length: int
    pos: int
    crc: int


@dataclass(frozen=True)
class _ScalarWrite:
    scalar_id: int
    sub_off: int
    val0: int
    val1: int
    width: int


class _LiveTuningCommandHandlersMixin:
    """Map, write-small, stream, scalar, and read opcode handlers for ``LiveTuningModel``."""

    if TYPE_CHECKING:
        rom: str
        config: LiveTuningConfig
        pool_base: int
        _direct_scalars: dict[int, DirectScalarSpec]
        ms_slot_count: int
        ms_fuel_cut_tables: tuple[bytes, ...]
        ms_fuel_cut_caps: tuple[bytes, ...]
        ms_fuel_cut_curves: tuple[bytes, ...]
        ms_throttle_values: tuple[int, ...]
        active_map_slot: int
        pool: bytearray
        scalar_shadow: bytearray
        redirect_table: bytearray
        redirect_meta: bytearray
        staging: bytearray
        ms_limiter_shadow: bytearray
        throttle_runtime_mirror: bytearray
        scan_limit: int
        active_count: int
        prep_valid: bool
        prep_slot: int
        prep_rom_addr: int
        prep_flags: int
        stream_active: bool
        stream_mode: int
        stream_pool_off: int
        stream_length: int
        stream_pos: int
        stream_seq: int
        stream_crc: int

        @property
        def mscf_present(self) -> bool: ...

        def _read_rom(self, addr: int, length: int) -> bytes: ...

        def _restore_direct_scalar(self, scalar_id: int) -> None: ...

        def _restore_all_direct_scalars(self) -> None: ...

        def _normalized_ms_slot(self, slot: int | None = None) -> int: ...

        def limiter_commit(self, slot: int | None = None, *, _record_call: bool = True) -> int: ...

        def slot_info(self, slot: int) -> tuple[int, int, int, int, int]: ...

        def _active_slots(self) -> list[tuple[int, int, int, int, int]]: ...

        def _overlaps_active_slot(self, pool_off: int, length: int) -> bool: ...

        def _within_allowed_window(self, rom_addr: int, length: int) -> bool: ...

        def _recompute_scan_limit(self) -> None: ...

    def _handle_map_prep(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        self.prep_valid = False
        slot = args[0]
        rom_addr = (args[1] << 16) | (args[2] << 8) | args[3]
        flags = args[4]

        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, _ZERO4
        if (
            (flags & ~MAP_FLAG_VALID_MASK) != 0
            or ((flags & MAP_FLAG_AXIS_U8_MONO) and (flags & MAP_FLAG_AXIS_U16_MONO))
            or rom_addr == 0
        ):
            return Status.ERR_ARG, _ZERO4

        existing_rom, _, _, _, _ = self.slot_info(slot)
        if existing_rom != 0 or any(
            active_rom == rom_addr for _, active_rom, _, _, _ in self._active_slots()
        ):
            return Status.ERR_SLOT_STATE, _ZERO4

        self.prep_valid = True
        self.prep_slot = slot
        self.prep_rom_addr = rom_addr
        self.prep_flags = flags
        return Status.OK, _ZERO4

    def _check_map_commit_slot(self, slot: int, *, prep_ok: bool) -> tuple[Status | None, int]:
        if not prep_ok:
            return Status.ERR_SLOT_STATE, 0
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, 0
        existing_rom, _, _, _, old_gen = self.slot_info(slot)
        if existing_rom != 0:
            return Status.ERR_SLOT_STATE, 0
        return None, old_gen

    def _check_map_commit_bounds(
        self,
        pool_off: int,
        length: int,
        rom_addr: int,
        flags: int,
    ) -> Status | None:
        if not (1 <= length <= MAX_SLOT_LENGTH):
            return Status.ERR_BOUNDS
        if (pool_off & 3) != 0:
            return Status.ERR_ARG
        if pool_off + length > self.config.pool_size:
            return Status.ERR_BOUNDS
        if ((flags & MAP_FLAG_AXIS_U8_MONO) and length < 2) or (
            (flags & MAP_FLAG_AXIS_U16_MONO) and (length < 4 or (length & 1) != 0)
        ):
            return Status.ERR_ARG
        if not self._within_allowed_window(rom_addr, length) or self._overlaps_active_slot(
            pool_off, length
        ):
            return Status.ERR_BOUNDS
        return None

    def _handle_map_commit(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        slot, pool_off, length = struct.unpack(">BHH", args)
        prep_ok = self.prep_valid and self.prep_slot == slot
        rom_addr = self.prep_rom_addr
        flags = self.prep_flags
        self.prep_valid = False

        slot_err, old_gen = self._check_map_commit_slot(slot, prep_ok=prep_ok)
        if slot_err is not None:
            return slot_err, _ZERO4
        bounds_err = self._check_map_commit_bounds(pool_off, length, rom_addr, flags)
        if bounds_err is not None:
            return bounds_err, _ZERO4

        if flags & MAP_FLAG_COPY_FLASH:
            self.pool[pool_off : pool_off + length] = self._read_rom(rom_addr, length)
        elif (flags & _AXIS_MONO_MASK) and not _check_axis_monotonic(
            self.pool[pool_off : pool_off + length], flags
        ):
            return Status.ERR_ARG, _ZERO4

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
        self.scan_limit = max(self.scan_limit, slot + 1)
        return Status.OK, _ZERO4

    def _handle_unmap(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        slot = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, _ZERO4
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS, _ZERO4
        existing_rom, _, _, _, _ = self.slot_info(slot)
        if existing_rom == 0:
            return Status.ERR_SLOT_STATE, _ZERO4

        self.redirect_table[slot * 8 : slot * 8 + 8] = b"\x00" * 8
        self.redirect_meta[slot * 4 : slot * 4 + 3] = b"\x00\x00\x00"
        self.active_count -= 1
        self._recompute_scan_limit()
        return Status.OK, _ZERO4

    def _handle_write_small(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        hdr, seq, val0, val1 = struct.unpack(">HBBB", args)
        pool_off = hdr >> 1
        w2 = hdr & 1
        width = 2 if w2 else 1

        if not w2 and val1 != 0:
            return Status.ERR_ARG, _ZERO4
        if w2 and (pool_off & 1) != 0:
            return Status.ERR_ARG, _ZERO4
        if pool_off + width > self.config.pool_size:
            return Status.ERR_BOUNDS, _ZERO4

        for _, _, s_off, s_len, s_flags in self._active_slots():
            if (s_flags & _AXIS_MONO_MASK) and _ranges_overlap(pool_off, width, s_off, s_len):
                return Status.ERR_ARG, _ZERO4

        if w2:
            self.pool[pool_off] = val0
            self.pool[pool_off + 1] = val1
        else:
            self.pool[pool_off] = val0
        return Status.OK, bytes((seq, 0, 0, 0))

    def _validate_stream_set(self, pool_off: int, length: int, mode: int) -> Status | None:
        if mode == STREAM_MODE_STAGING:
            out_of_bounds = (
                not (1 <= length <= STAGING_SIZE) or pool_off + length > self.config.pool_size
            )
            return Status.ERR_BOUNDS if out_of_bounds else None
        if mode != STREAM_MODE_INACTIVE_POOL:
            return Status.ERR_ARG
        if not (1 <= length <= MAX_SLOT_LENGTH):
            return Status.ERR_BOUNDS
        if (pool_off & 3) != 0:
            return Status.ERR_ARG
        if pool_off + length > self.config.pool_size or self._overlaps_active_slot(
            pool_off, length
        ):
            return Status.ERR_BOUNDS
        return None

    def _handle_stream_set(self, args: bytes) -> tuple[Status, bytes]:
        self.stream_active = False
        pool_off, length, mode = struct.unpack(">HHB", args)

        err = self._validate_stream_set(pool_off, length, mode)
        if err is not None:
            return err, _ZERO4

        self.stream_active = True
        self.stream_mode = mode
        self.stream_pool_off = pool_off
        self.stream_length = length
        self.stream_pos = 0
        self.stream_seq = 0
        self.stream_crc = 0xFFFF
        return Status.OK, _ZERO4

    def _handle_stream_data(self, args: bytes) -> tuple[Status, bytes]:
        if not self.stream_active:
            return Status.ERR_SLOT_STATE, _ZERO4
        seq = args[0]
        chunk = args[1:5]
        remaining = self.stream_length - self.stream_pos
        if remaining <= 0:
            return Status.ERR_BOUNDS, _ZERO4
        if seq != self.stream_seq:
            return Status.ERR_SEQ, _ZERO4
        count = min(4, remaining)
        if any(chunk[count:4]):
            return Status.ERR_ARG, _ZERO4

        if self.stream_mode == STREAM_MODE_STAGING:
            self.staging[self.stream_pos : self.stream_pos + count] = chunk[:count]
        else:
            dst = self.stream_pool_off + self.stream_pos
            self.pool[dst : dst + count] = chunk[:count]

        self.stream_crc = crc16_ccitt_false_update(self.stream_crc, chunk[:count])
        self.stream_pos += count
        self.stream_seq = (self.stream_seq + 1) & 0xFF
        return Status.OK, bytes((seq, 0, 0, 0))

    def _validate_staging_slot(self, stream: _StreamSnapshot, slot: int) -> Status | None:
        if slot == SLOT_NONE:
            return (
                Status.ERR_BOUNDS
                if self._overlaps_active_slot(stream.pool_off, stream.length)
                else None
            )
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS
        s_rom, s_ram, s_len, s_flags, _ = self.slot_info(slot)
        if s_rom == 0:
            return Status.ERR_SLOT_STATE
        s_off = s_ram - self.pool_base
        if stream.pool_off < s_off or (stream.pool_off + stream.length) > (s_off + s_len):
            return Status.ERR_BOUNDS
        if (s_flags & _AXIS_MONO_MASK) and (
            stream.pool_off != s_off
            or stream.length != s_len
            or not _check_axis_monotonic(self.staging[: stream.length], s_flags)
        ):
            return Status.ERR_ARG
        return None

    def _commit_stream_staging(self, stream: _StreamSnapshot, slot: int) -> Status:
        if stream.mode != STREAM_MODE_STAGING:
            return Status.ERR_ARG
        err = self._validate_staging_slot(stream, slot)
        if err is not None:
            return err
        self.pool[stream.pool_off : stream.pool_off + stream.length] = self.staging[: stream.length]
        return Status.OK

    def _commit_stream_ping_pong(self, stream: _StreamSnapshot, slot: int) -> Status:
        if stream.mode != STREAM_MODE_INACTIVE_POOL:
            return Status.ERR_ARG
        if slot >= self.config.max_slots:
            return Status.ERR_BOUNDS
        s_rom, _, s_len, s_flags, old_gen = self.slot_info(slot)
        if s_rom == 0:
            return Status.ERR_SLOT_STATE
        if stream.length != s_len:
            return Status.ERR_ARG
        if (s_flags & _AXIS_MONO_MASK) and not _check_axis_monotonic(
            self.pool[stream.pool_off : stream.pool_off + stream.length], s_flags
        ):
            return Status.ERR_ARG
        new_ram = self.pool_base + stream.pool_off
        struct.pack_into(">II", self.redirect_table, slot * 8, s_rom, new_ram)
        self.redirect_meta[slot * 4 + 3] = (old_gen + 1) & 0xFF
        return Status.OK

    def _dispatch_stream_commit(
        self,
        stream: _StreamSnapshot,
        slot: int,
        commit_mode: int,
    ) -> Status:
        if commit_mode == COMMIT_MODE_STAGING:
            return self._commit_stream_staging(stream, slot)
        if commit_mode == COMMIT_MODE_PING_PONG:
            return self._commit_stream_ping_pong(stream, slot)
        if commit_mode == COMMIT_MODE_VERIFY_ONLY:
            if stream.mode != STREAM_MODE_INACTIVE_POOL or slot != SLOT_NONE:
                return Status.ERR_ARG
            return Status.OK
        return Status.ERR_ARG

    def _handle_stream_commit(self, args: bytes) -> tuple[Status, bytes]:
        if not self.stream_active:
            return Status.ERR_SLOT_STATE, _ZERO4

        crc16, slot, commit_mode, pad = struct.unpack(">HBBB", args)
        stream = _StreamSnapshot(
            mode=self.stream_mode,
            pool_off=self.stream_pool_off,
            length=self.stream_length,
            pos=self.stream_pos,
            crc=self.stream_crc,
        )
        self.stream_active = False

        if pad != 0:
            return Status.ERR_ARG, _ZERO4
        if stream.pos != stream.length:
            return Status.ERR_BOUNDS, _ZERO4
        if stream.crc != crc16:
            return Status.ERR_STREAM_CRC, _ZERO4
        return self._dispatch_stream_commit(stream, slot, commit_mode), _ZERO4

    def _set_direct_scalar(self, write: _ScalarWrite) -> Status:
        spec = self._direct_scalars[write.scalar_id]
        value = ((write.val0 << 8) | write.val1) if write.width == 2 else write.val0
        if write.width != spec.width or write.sub_off not in spec.allowed_sub_offs:
            return Status.ERR_ARG
        if spec.reject_zero and value == 0:
            return Status.ERR_ARG
        dst = spec.shadow_off + write.sub_off
        self.scalar_shadow[dst] = write.val0
        if write.width == 2:
            self.scalar_shadow[dst + 1] = write.val1
        return Status.OK

    def _set_mscf_scalar_1me3b(self, write: _ScalarWrite) -> Status:
        if write.width != 2:
            return Status.ERR_ARG
        if write.scalar_id == 7:
            if write.sub_off not in (0, 2):
                return Status.ERR_ARG
            dst = ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET + write.sub_off
        elif write.scalar_id == 8:
            if write.sub_off != 0:
                return Status.ERR_ARG
            dst = ME3B_MS_THROTTLE_SHADOW_OFFSET
        else:
            if write.sub_off >= 32 or (write.sub_off & 1) != 0:
                return Status.ERR_ARG
            dst = ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET + write.sub_off
        self.ms_limiter_shadow[dst] = write.val0
        self.ms_limiter_shadow[dst + 1] = write.val1
        return Status.OK

    def _set_mscf_scalar_jk08a(self, write: _ScalarWrite) -> Status:
        if write.width != 2:
            return Status.ERR_ARG
        if write.scalar_id == 7:
            if write.sub_off not in (0, 2, 4, 6):
                return Status.ERR_ARG
            self.ms_limiter_shadow[write.sub_off] = write.val0
            self.ms_limiter_shadow[write.sub_off + 1] = write.val1
            return Status.OK
        if write.sub_off != 8:
            return Status.ERR_ARG
        dst = JK08A_MS_THROTTLE_SHADOW_OFFSET + write.sub_off
        self.ms_limiter_shadow[dst] = write.val0
        self.ms_limiter_shadow[dst + 1] = write.val1
        self.throttle_runtime_mirror[0] = write.val0
        self.throttle_runtime_mirror[1] = write.val1
        return Status.OK

    def _handle_scalar_set(self, args: bytes) -> tuple[Status, bytes]:
        scalar_id, sub_off, val0, val1, width_seq = struct.unpack(">BBBBB", args)
        width = 2 if (width_seq & 0x80) else 1
        seq = width_seq & 0x7F
        if width == 1 and val1 != 0:
            return Status.ERR_ARG, _ZERO4

        write = _ScalarWrite(
            scalar_id=scalar_id,
            sub_off=sub_off,
            val0=val0,
            val1=val1,
            width=width,
        )
        if scalar_id < self.config.scalar_count:
            status = self._set_direct_scalar(write)
        elif scalar_id in (7, 8) or (scalar_id == 9 and self.rom == "1ME3B"):
            if not self.mscf_present:
                status = Status.ERR_UNAVAILABLE
            elif self.rom == "1ME3B":
                status = self._set_mscf_scalar_1me3b(write)
            else:
                status = self._set_mscf_scalar_jk08a(write)
        else:
            status = Status.ERR_ARG

        if status != Status.OK:
            return status, _ZERO4
        return Status.OK, bytes((seq, 0, 0, 0))

    def _revert_mscf_scalar(self, scalar_id: int) -> Status:
        if not self.mscf_present:
            return Status.ERR_UNAVAILABLE
        slot = self._normalized_ms_slot()
        if scalar_id == 7:
            if self.rom == "1ME3B":
                self.ms_limiter_shadow[0:4] = self.ms_fuel_cut_caps[slot]
            else:
                self.ms_limiter_shadow[0:8] = self.ms_fuel_cut_tables[slot]
        elif scalar_id == 8:
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[slot])
            if self.rom == "1ME3B":
                self.ms_limiter_shadow[40:42] = throttle_bytes
            else:
                self.ms_limiter_shadow[24:26] = throttle_bytes
                self.throttle_runtime_mirror[0:2] = throttle_bytes
        else:
            self.ms_limiter_shadow[4:36] = self.ms_fuel_cut_curves[slot]
        return Status.OK

    def _handle_scalar_revert(self, args: bytes) -> tuple[Status, bytes]:
        scalar_id = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, _ZERO4

        if scalar_id < self.config.scalar_count:
            self._restore_direct_scalar(scalar_id)
            return Status.OK, _ZERO4
        if scalar_id in (7, 8) or (scalar_id == 9 and self.rom == "1ME3B"):
            return self._revert_mscf_scalar(scalar_id), _ZERO4
        if scalar_id == SCALAR_REVERT_ALL:
            self._restore_all_direct_scalars()
            if self.mscf_present:
                self.limiter_commit(self.active_map_slot)
            return Status.OK, _ZERO4
        return Status.ERR_ARG, _ZERO4

    def _handle_read(self, args: bytes) -> tuple[Status, bytes]:
        region, offset, length, _seq = struct.unpack(">BHBB", args)
        if not (1 <= length <= 4):
            return Status.ERR_ARG, _ZERO4

        if region == READ_REGION_POOL:
            buf: bytes | bytearray = self.pool
        elif region == READ_REGION_SCALARS:
            buf = self.scalar_shadow
        elif region == READ_REGION_MS_LIMITERS:
            if not self.mscf_present:
                return Status.ERR_UNAVAILABLE, _ZERO4
            buf = self.ms_limiter_shadow
        elif region == READ_REGION_REDIRECT_TABLE:
            buf = bytes(self.redirect_table) + bytes(self.redirect_meta)
        else:
            return Status.ERR_ARG, _ZERO4

        if offset + length > len(buf):
            return Status.ERR_BOUNDS, _ZERO4

        chunk = bytes(buf[offset : offset + length]).ljust(4, b"\x00")
        return Status.OK, chunk
