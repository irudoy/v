"""Configuration model and reference runtime oracle for Live Tuning (`LTCF` v1).

Mirrors the exact binary `LTCF v1` configuration record (`0x000DBF00`), the
direct-scalar descriptor table (`0x000DBF80`), and the complete `0x20..0x2C`
wire command state machine specified in `patches/live_tuning/live-tuning.md`.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from patches.live_tuning._live_tuning_config import (
    LiveTuningConfig,
    _ranges_overlap,
    decode_config,
    decode_scalar_table,
    default_1me3b_config,
    default_config_for_rom,
    default_jk08a_config,
    encode_config,
    encode_scalar_table,
    require_1me3b_structural_config,
    require_jk08a_structural_config,
    require_structural_config_for_rom,
    validate_config,
)
from patches.live_tuning._live_tuning_handlers import _LiveTuningCommandHandlersMixin
from patches.live_tuning._live_tuning_specs import (
    CONFIG_INTEGRITY,
    CONFIG_MAGIC,
    CONFIG_SIZE,
    JK08A_ALLOWED_WINDOWS,
    JK08A_COMPAT_ROMS,
    JK08A_CONFIG_ADDR,
    JK08A_DEFAULT_BUILD_FINGERPRINT,
    JK08A_DIRECT_SCALARS,
    JK08A_MS_LIMITER_SHADOW_BASE,
    JK08A_MS_LIMITER_SHADOW_SIZE,
    JK08A_MS_SLOT_COUNT,
    JK08A_MS_THROTTLE_MIRROR_ADDR,
    JK08A_MS_THROTTLE_SHADOW_OFFSET,
    JK08A_POOL_BASE,
    JK08A_POOL_SIZE,
    JK08A_REDIRECT_META_BASE,
    JK08A_REDIRECT_META_SIZE,
    JK08A_REDIRECT_TABLE_BASE,
    JK08A_REDIRECT_TABLE_SIZE,
    JK08A_SCALAR_SHADOW_BASE,
    JK08A_SCALAR_SHADOW_SIZE,
    JK08A_SCALAR_TABLE_ADDR,
    JK08A_STAGING_BASE,
    JK08A_STATE_BASE,
    JK08A_STATIC_SCALAR_COUNT,
    MAX_SCALAR_RECORDS,
    MAX_WINDOWS,
    ME3B_ALLOWED_WINDOWS,
    ME3B_CONFIG_ADDR,
    ME3B_CONFIG_ADDRESS,
    ME3B_DEFAULT_BUILD_FINGERPRINT,
    ME3B_DIRECT_SCALARS,
    ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET,
    ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET,
    ME3B_MS_LIMITER_SHADOW_BASE,
    ME3B_MS_LIMITER_SHADOW_SIZE,
    ME3B_MS_SLOT_COUNT,
    ME3B_MS_THROTTLE_SHADOW_OFFSET,
    ME3B_POOL_BASE,
    ME3B_POOL_SIZE,
    ME3B_REDIRECT_META_BASE,
    ME3B_REDIRECT_META_SIZE,
    ME3B_REDIRECT_TABLE_BASE,
    ME3B_REDIRECT_TABLE_SIZE,
    ME3B_SCALAR_COUNT,
    ME3B_SCALAR_SHADOW_BASE,
    ME3B_SCALAR_SHADOW_SIZE,
    ME3B_SCALAR_TABLE_ADDR,
    ME3B_SCALAR_TABLE_ADDRESS,
    ME3B_STAGING_BASE,
    ME3B_STATE_BASE,
    ME3B_STATIC_SCALAR_COUNT,
    REDIRECT_META_SIZE,
    REDIRECT_TABLE_SIZE,
    SCALAR_FLAG_REJECT_ZERO,
    SCALAR_RECORD_SIZE,
    SCALAR_SHADOW_SIZE,
    SCALAR_TABLE_SIZE,
    SUPPORTED_LIVE_TUNING_ROMS,
    DirectScalarSpec,
    derive_session_key,
    normalize_rom,
    scalars_for_rom,
    static_scalars_for_rom,
)
from tools.protocols.live_tuning_protocol import (
    CAP_AXIS_MONO_CHECK,
    CAP_DUAL_MAF,
    CAP_MSCF_PRESENT,
    CAP_VALID_MASK,
    COMMIT_MODE_PING_PONG,
    COMMIT_MODE_STAGING,
    COMMIT_MODE_VERIFY_ONLY,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_AXIS_U16_MONO,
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
    crc16_ccitt_false_update,
    decode_request,
    encode_hello_page0,
    encode_hello_page1,
    encode_hello_page2,
    encode_response,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_normalize_rom = normalize_rom

__all__ = [
    "CAP_AXIS_MONO_CHECK",
    "CAP_DUAL_MAF",
    "CAP_MSCF_PRESENT",
    "CAP_VALID_MASK",
    "COMMIT_MODE_PING_PONG",
    "COMMIT_MODE_STAGING",
    "COMMIT_MODE_VERIFY_ONLY",
    "CONFIG_INTEGRITY",
    "CONFIG_MAGIC",
    "CONFIG_SIZE",
    "JK08A_ALLOWED_WINDOWS",
    "JK08A_COMPAT_ROMS",
    "JK08A_CONFIG_ADDR",
    "JK08A_DEFAULT_BUILD_FINGERPRINT",
    "JK08A_DIRECT_SCALARS",
    "JK08A_MS_LIMITER_SHADOW_BASE",
    "JK08A_MS_LIMITER_SHADOW_SIZE",
    "JK08A_MS_SLOT_COUNT",
    "JK08A_MS_THROTTLE_MIRROR_ADDR",
    "JK08A_MS_THROTTLE_SHADOW_OFFSET",
    "JK08A_POOL_BASE",
    "JK08A_POOL_SIZE",
    "JK08A_REDIRECT_META_BASE",
    "JK08A_REDIRECT_META_SIZE",
    "JK08A_REDIRECT_TABLE_BASE",
    "JK08A_REDIRECT_TABLE_SIZE",
    "JK08A_SCALAR_SHADOW_BASE",
    "JK08A_SCALAR_SHADOW_SIZE",
    "JK08A_SCALAR_TABLE_ADDR",
    "JK08A_STAGING_BASE",
    "JK08A_STATE_BASE",
    "JK08A_STATIC_SCALAR_COUNT",
    "MAP_FLAG_AXIS_U8_MONO",
    "MAP_FLAG_AXIS_U16_MONO",
    "MAP_FLAG_COPY_FLASH",
    "MAP_FLAG_VALID_MASK",
    "MAX_SCALAR_RECORDS",
    "MAX_SLOTS",
    "MAX_SLOT_LENGTH",
    "MAX_WINDOWS",
    "ME3B_ALLOWED_WINDOWS",
    "ME3B_CONFIG_ADDR",
    "ME3B_CONFIG_ADDRESS",
    "ME3B_DEFAULT_BUILD_FINGERPRINT",
    "ME3B_DIRECT_SCALARS",
    "ME3B_MS_FUEL_CUT_CAPS_SHADOW_OFFSET",
    "ME3B_MS_FUEL_CUT_CURVES_SHADOW_OFFSET",
    "ME3B_MS_LIMITER_SHADOW_BASE",
    "ME3B_MS_LIMITER_SHADOW_SIZE",
    "ME3B_MS_SLOT_COUNT",
    "ME3B_MS_THROTTLE_SHADOW_OFFSET",
    "ME3B_POOL_BASE",
    "ME3B_POOL_SIZE",
    "ME3B_REDIRECT_META_BASE",
    "ME3B_REDIRECT_META_SIZE",
    "ME3B_REDIRECT_TABLE_BASE",
    "ME3B_REDIRECT_TABLE_SIZE",
    "ME3B_SCALAR_COUNT",
    "ME3B_SCALAR_SHADOW_BASE",
    "ME3B_SCALAR_SHADOW_SIZE",
    "ME3B_SCALAR_TABLE_ADDR",
    "ME3B_SCALAR_TABLE_ADDRESS",
    "ME3B_STAGING_BASE",
    "ME3B_STATE_BASE",
    "ME3B_STATIC_SCALAR_COUNT",
    "PROTOCOL_VERSION",
    "READ_REGION_MS_LIMITERS",
    "READ_REGION_POOL",
    "READ_REGION_REDIRECT_TABLE",
    "READ_REGION_SCALARS",
    "REDIRECT_META_SIZE",
    "REDIRECT_TABLE_SIZE",
    "SCALAR_FLAG_REJECT_ZERO",
    "SCALAR_RECORD_SIZE",
    "SCALAR_REVERT_ALL",
    "SCALAR_SHADOW_SIZE",
    "SCALAR_TABLE_SIZE",
    "SLOT_NONE",
    "STAGING_SIZE",
    "STREAM_MODE_INACTIVE_POOL",
    "STREAM_MODE_STAGING",
    "SUPPORTED_LIVE_TUNING_ROMS",
    "UNLOCK_MODE_LOCK_KEEP_RAM",
    "UNLOCK_MODE_UNLOCK",
    "DirectScalarSpec",
    "LiveTuningConfig",
    "LiveTuningModel",
    "Opcode",
    "Status",
    "crc16_ccitt_false_update",
    "decode_config",
    "decode_request",
    "decode_scalar_table",
    "default_1me3b_config",
    "default_config_for_rom",
    "default_jk08a_config",
    "derive_session_key",
    "encode_config",
    "encode_hello_page0",
    "encode_hello_page1",
    "encode_hello_page2",
    "encode_response",
    "encode_scalar_table",
    "normalize_rom",
    "require_1me3b_structural_config",
    "require_jk08a_structural_config",
    "require_structural_config_for_rom",
    "scalars_for_rom",
    "static_scalars_for_rom",
    "validate_config",
]


def _build_direct_scalars(
    resolved_scalars: tuple[DirectScalarSpec, ...],
    scalar_count: int,
) -> dict[int, DirectScalarSpec]:
    direct: dict[int, DirectScalarSpec] = {
        spec.scalar_id: spec for spec in resolved_scalars if not spec.requires_mscf
    }
    for sid in range(scalar_count):
        if sid not in direct:
            raise ValueError(f"missing DirectScalarSpec for scalar_id {sid}")
    return direct


def _validate_slot_tables(
    tables: tuple[bytes, ...] | None,
    *,
    slot_count: int,
    entry_size: int,
    name: str,
) -> tuple[bytes, ...]:
    if tables is None:
        return tuple(b"\x00" * entry_size for _ in range(slot_count))
    if len(tables) != slot_count or any(len(tbl) != entry_size for tbl in tables):
        raise ValueError(f"{name} must be {slot_count} x {entry_size}-byte entries")
    return tuple(bytes(tbl) for tbl in tables)


def _validate_fixed_bytes(value: bytes, expected_size: int, name: str) -> bytes:
    if len(value) != expected_size:
        raise ValueError(f"{name} must be {expected_size} bytes")
    return bytes(value)


def _validate_throttle_values(
    values: tuple[int, ...] | None,
    slot_count: int,
) -> tuple[int, ...]:
    if values is None:
        return (0,) * slot_count
    if len(values) != slot_count or any(not (0 <= val <= 0xFFFF) for val in values):
        raise ValueError(f"ms_throttle_values must be {slot_count} u16 values")
    return tuple(values)


class LiveTuningModel(_LiveTuningCommandHandlersMixin):
    """Pure-Python reference oracle for the SH-2E Live Tuning runtime."""

    def __init__(  # noqa: PLR0913
        self,
        config: LiveTuningConfig | None = None,
        *,
        rom: str = "JK08A",
        rom_bytes: bytes | bytearray | None = None,
        pool_base: int | None = None,
        scalars: tuple[DirectScalarSpec, ...] | None = None,
        ms_fuel_cut_tables: tuple[bytes, ...] | None = None,
        ms_fuel_cut_stock_tail: bytes = b"\x00" * 4,
        ms_throttle_stock_cluster: bytes = b"\x00" * 28,
        ms_throttle_values: tuple[int, ...] | None = None,
        ms_fuel_cut_caps: tuple[bytes, ...] | None = None,
        ms_fuel_cut_curves: tuple[bytes, ...] | None = None,
        active_map_slot: int = 0,
    ) -> None:
        self.rom = normalize_rom(rom)
        self.config = default_config_for_rom(self.rom) if config is None else config
        validate_config(self.config)
        default_pool = JK08A_POOL_BASE if self.rom == "JK08A" else ME3B_POOL_BASE
        self.pool_base = default_pool if pool_base is None else pool_base
        resolved_scalars = scalars_for_rom(self.rom) if scalars is None else scalars
        self._rom: bytes | None = bytes(rom_bytes) if rom_bytes is not None else None
        self._sparse_rom: dict[int, int] = {}
        self._direct_scalars = _build_direct_scalars(resolved_scalars, self.config.scalar_count)

        self.ms_slot_count = JK08A_MS_SLOT_COUNT if self.rom == "JK08A" else ME3B_MS_SLOT_COUNT
        slot_count = self.ms_slot_count
        self.ms_fuel_cut_tables = _validate_slot_tables(
            ms_fuel_cut_tables,
            slot_count=slot_count,
            entry_size=8,
            name="ms_fuel_cut_tables",
        )
        self.ms_fuel_cut_caps = _validate_slot_tables(
            ms_fuel_cut_caps,
            slot_count=slot_count,
            entry_size=4,
            name="ms_fuel_cut_caps",
        )
        self.ms_fuel_cut_curves = _validate_slot_tables(
            ms_fuel_cut_curves,
            slot_count=slot_count,
            entry_size=32,
            name="ms_fuel_cut_curves",
        )
        self.ms_fuel_cut_stock_tail = _validate_fixed_bytes(
            ms_fuel_cut_stock_tail, 4, "ms_fuel_cut_stock_tail"
        )
        self.ms_throttle_stock_cluster = _validate_fixed_bytes(
            ms_throttle_stock_cluster, 28, "ms_throttle_stock_cluster"
        )
        self.ms_throttle_values = _validate_throttle_values(ms_throttle_values, slot_count)

        self.active_map_slot: int = active_map_slot
        self.limiter_commit_calls: int = 0

        ms_limiter_size = (
            JK08A_MS_LIMITER_SHADOW_SIZE if self.rom == "JK08A" else ME3B_MS_LIMITER_SHADOW_SIZE
        )
        self.pool = bytearray(self.config.pool_size)
        self.scalar_shadow = bytearray(SCALAR_SHADOW_SIZE)
        self.redirect_table = bytearray(REDIRECT_TABLE_SIZE)
        self.redirect_meta = bytearray(REDIRECT_META_SIZE)
        self.staging = bytearray(STAGING_SIZE)
        self.ms_limiter_shadow = bytearray(ms_limiter_size)
        self.throttle_runtime_mirror = bytearray(2)

        self.locked = True
        self.scan_limit = 0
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

        self.startup_reset()

    @property
    def mscf_present(self) -> bool:
        return self.config.mscf_present

    def set_rom_bytes(self, addr: int, data: bytes) -> None:
        """Populate synthetic ROM bytes when no full ROM image was supplied."""
        if self._rom is not None:
            buf = bytearray(self._rom)
            buf[addr : addr + len(data)] = data
            self._rom = bytes(buf)
        else:
            for offset, byte in enumerate(bytes(data)):
                self._sparse_rom[addr + offset] = byte

    def _read_rom(self, addr: int, length: int) -> bytes:
        if self._rom is not None:
            if addr < 0 or addr + length > len(self._rom):
                raise IndexError(f"ROM read [{addr:#x}, {addr + length:#x}) out of image bounds")
            return self._rom[addr : addr + length]
        return bytes(self._sparse_rom.get(addr + i, 0) for i in range(length))

    def _restore_direct_scalar(self, scalar_id: int) -> None:
        spec = self._direct_scalars[scalar_id]
        if spec.rom_addr is None:
            raise RuntimeError(f"direct scalar {scalar_id} missing rom_addr")
        total = spec.total_bytes if spec.total_bytes is not None else spec.width
        flash_bytes = self._read_rom(spec.rom_addr, total)
        self.scalar_shadow[spec.shadow_off : spec.shadow_off + total] = flash_bytes

    def _restore_all_direct_scalars(self) -> None:
        for sid in range(self.config.scalar_count):
            self._restore_direct_scalar(sid)

    def _normalized_ms_slot(self, slot: int | None = None) -> int:
        raw = self.active_map_slot if slot is None else slot
        idx = raw & 0xFF
        return idx if idx < self.ms_slot_count else 0

    def limiter_commit(self, slot: int | None = None, *, _record_call: bool = True) -> int:
        """Mirror ``limiter_commit`` with fail-closed slot clamp."""
        normalized = self._normalized_ms_slot(slot)
        if self.rom == "1ME3B":
            self.ms_limiter_shadow[0:4] = self.ms_fuel_cut_caps[normalized]
            self.ms_limiter_shadow[4:36] = self.ms_fuel_cut_curves[normalized]
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[normalized])
            self.ms_limiter_shadow[40:42] = throttle_bytes
        else:
            self.ms_limiter_shadow[0:8] = self.ms_fuel_cut_tables[normalized]
            self.ms_limiter_shadow[8:12] = self.ms_fuel_cut_stock_tail
            self.ms_limiter_shadow[16:44] = self.ms_throttle_stock_cluster
            throttle_bytes = struct.pack(">H", self.ms_throttle_values[normalized])
            self.ms_limiter_shadow[24:26] = throttle_bytes
            self.throttle_runtime_mirror[0:2] = throttle_bytes
        self.active_map_slot = normalized
        if _record_call:
            self.limiter_commit_calls += 1
        return normalized

    def startup_reset(self) -> None:
        """Reset all Live Tuning RAM and reload direct scalars from Flash."""
        self.pool[:] = b"\x00" * len(self.pool)
        self.scalar_shadow[:] = b"\x00" * len(self.scalar_shadow)
        self.redirect_table[:] = b"\x00" * len(self.redirect_table)
        self.redirect_meta[:] = b"\x00" * len(self.redirect_meta)
        self.staging[:] = b"\x00" * len(self.staging)

        self.locked = True
        self.scan_limit = 0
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

        self._restore_all_direct_scalars()
        if self.mscf_present:
            self.limiter_commit(self.active_map_slot, _record_call=False)

    def slot_info(self, slot: int) -> tuple[int, int, int, int, int]:
        """Return ``(rom_addr, ram_addr, length, flags, gen)`` for ``slot``."""
        if not (0 <= slot < MAX_SLOTS):
            raise ValueError(f"slot out of range: {slot}")
        rom_addr, ram_addr = struct.unpack_from(">II", self.redirect_table, slot * 8)
        length, flags, gen = struct.unpack_from(">HBB", self.redirect_meta, slot * 4)
        return rom_addr, ram_addr, length, flags, gen

    def _active_slots(self) -> list[tuple[int, int, int, int, int]]:
        out: list[tuple[int, int, int, int, int]] = []
        for slot in range(self.config.max_slots):
            rom_addr, ram_addr, length, flags, _ = self.slot_info(slot)
            if rom_addr != 0:
                out.append((slot, rom_addr, ram_addr - self.pool_base, length, flags))
        return out

    def _overlaps_active_slot(self, pool_off: int, length: int) -> bool:
        for _, _, s_off, s_len, _ in self._active_slots():
            if _ranges_overlap(pool_off, length, s_off, s_len):
                return True
        return False

    def _within_allowed_window(self, rom_addr: int, length: int) -> bool:
        end = rom_addr + length
        for win_start, win_end in self.config.allowed_windows:
            if win_start <= rom_addr and end <= win_end:
                return True
        return False

    def _recompute_scan_limit(self) -> None:
        highest = 0
        for slot in range(self.config.max_slots):
            rom_addr, _ = struct.unpack_from(">II", self.redirect_table, slot * 8)
            if rom_addr != 0:
                highest = slot + 1
        self.scan_limit = highest

    def lookup_redirect(self, rom_addr: int) -> int:
        """Hot-path ROM-to-RAM redirect lookup matching SH-2E finisher/axis hooks."""
        if self.scan_limit == 0:
            return rom_addr
        for slot in range(self.scan_limit):
            entry_rom, entry_ram = struct.unpack_from(">II", self.redirect_table, slot * 8)
            if entry_rom != 0 and entry_rom == rom_addr:
                return entry_ram
        return rom_addr

    def handle_frame(self, frame: bytes) -> bytes:
        """Process one 8-byte ``0x6FF`` request through the Live Tuning dispatcher.

        Models the ``0x20..0x2F`` command namespace intercepted by
        ``lt_main_wrapper`` and returns the 8-byte ``0x6FE`` reply, rejecting
        unimplemented opcodes with ``Status.ERR_OPCODE``.
        """
        opcode, args, crc_ok = decode_request(frame)
        if not crc_ok:
            return encode_response(opcode & 0x7F, Status.ERR_CRC)
        if not (Opcode.LT_HELLO <= opcode <= Opcode.LT_READ):
            return encode_response(opcode & 0x7F, Status.ERR_OPCODE)

        status, data = self._dispatch(Opcode(opcode), args)
        return encode_response(opcode, status, data)

    def _dispatch(self, opcode: Opcode, args: bytes) -> tuple[Status, bytes]:
        zero4 = b"\x00\x00\x00\x00"
        public_handlers: dict[Opcode, Callable[[bytes], tuple[Status, bytes]]] = {
            Opcode.LT_HELLO: self._handle_hello,
            Opcode.LT_UNLOCK: self._handle_unlock,
            Opcode.LT_READ: self._handle_read,
        }
        public_handler = public_handlers.get(opcode)
        if public_handler is not None:
            return public_handler(args)

        if self.locked:
            return Status.ERR_LOCKED, zero4

        locked_handlers: dict[Opcode, Callable[[bytes], tuple[Status, bytes]]] = {
            Opcode.LT_REVERT_ALL: self._handle_revert_all,
            Opcode.LT_MAP_PREP: self._handle_map_prep,
            Opcode.LT_MAP_COMMIT: self._handle_map_commit,
            Opcode.LT_UNMAP: self._handle_unmap,
            Opcode.LT_WRITE_SMALL: self._handle_write_small,
            Opcode.LT_STREAM_SET: self._handle_stream_set,
            Opcode.LT_STREAM_DATA: self._handle_stream_data,
            Opcode.LT_STREAM_COMMIT: self._handle_stream_commit,
            Opcode.LT_SCALAR_SET: self._handle_scalar_set,
            Opcode.LT_SCALAR_REVERT: self._handle_scalar_revert,
        }
        handler = locked_handlers.get(opcode)
        if handler is None:
            return Status.ERR_OPCODE, zero4
        return handler(args)

    def _handle_hello(self, args: bytes) -> tuple[Status, bytes]:
        page = args[0]
        if any(args[1:5]):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if page == 0:
            data = encode_hello_page0(
                self.config.protocol_version,
                self.config.pool_size,
                locked=self.locked,
                stream_active=self.stream_active,
                resp_overrun=self.resp_overrun,
                active_count=self.active_count,
            )
            return Status.OK, data
        if page == 1:
            return Status.OK, encode_hello_page1(self.config.build_fingerprint)
        if page == 2:
            return Status.OK, encode_hello_page2(
                self.config.max_slots,
                self.config.scalar_count,
                self.config.cap_flags,
            )
        return Status.ERR_ARG, b"\x00\x00\x00\x00"

    def _handle_unlock(self, args: bytes) -> tuple[Status, bytes]:
        self.prep_valid = False
        self.stream_active = False
        key, mode = struct.unpack(">IB", args)
        if mode not in (UNLOCK_MODE_UNLOCK, UNLOCK_MODE_LOCK_KEEP_RAM):
            self.locked = True
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        if key != self.config.session_key:
            self.locked = True
            return Status.ERR_LOCKED, b"\x00\x00\x00\x00"
        self.locked = mode == UNLOCK_MODE_LOCK_KEEP_RAM
        return Status.OK, b"\x00\x00\x00\x00"

    def _handle_revert_all(self, args: bytes) -> tuple[Status, bytes]:
        if any(args):
            return Status.ERR_ARG, b"\x00\x00\x00\x00"
        self.scan_limit = 0
        self.active_count = 0
        self.redirect_table[:] = b"\x00" * len(self.redirect_table)
        self.redirect_meta[:] = b"\x00" * len(self.redirect_meta)
        self.prep_valid = False
        self.stream_active = False
        self._restore_all_direct_scalars()
        if self.mscf_present:
            self.limiter_commit(self.active_map_slot)
        self.locked = True
        return Status.OK, b"\x00\x00\x00\x00"
