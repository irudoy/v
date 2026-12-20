"""Shared wire constants and frame codec for Live Tuning (Dynamic RamTune).

Usable by ``patches/``, ``tools/sh-elf-run/``, and ``tools/nulz_vq_plugin/``
without importing any dashboard modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
import struct

from tools.logs.can_telemetry_schema import crc16_ccitt_false


PROTOCOL_VERSION = 1

LIVE_TUNING_RESPONSE_OFFSET = 0x0E
LIVE_TUNING_CONTROL_OFFSET = 0x0F
MAX_BASE_CAN_ID = 0x7F0

OPCODE_MIN = 0x20
OPCODE_MAX = 0x2F
RESPONSE_OPCODE_BIT = 0x80

MAX_SLOTS = 16
MAX_SLOT_LENGTH = 1024
STAGING_SIZE = 64

MAP_FLAG_COPY_FLASH = 0x01
MAP_FLAG_AXIS_U8_MONO = 0x02
MAP_FLAG_AXIS_U16_MONO = 0x04
MAP_FLAG_VALID_MASK = 0x07

HELLO_FLAG_LOCKED = 0x80
HELLO_FLAG_STREAM_ACTIVE = 0x40
HELLO_FLAG_RESP_OVERRUN = 0x20
HELLO_ACTIVE_COUNT_MASK = 0x1F

CAP_MSCF_PRESENT = 0x0001
CAP_DUAL_MAF = 0x0002
CAP_AXIS_MONO_CHECK = 0x0004
CAP_VALID_MASK = CAP_MSCF_PRESENT | CAP_DUAL_MAF | CAP_AXIS_MONO_CHECK

UNLOCK_MODE_UNLOCK = 0
UNLOCK_MODE_LOCK_KEEP_RAM = 1

STREAM_MODE_STAGING = 0
STREAM_MODE_INACTIVE_POOL = 1

COMMIT_MODE_STAGING = 0
COMMIT_MODE_PING_PONG = 1
COMMIT_MODE_VERIFY_ONLY = 2

READ_REGION_POOL = 0
READ_REGION_SCALARS = 1
READ_REGION_MS_LIMITERS = 2
READ_REGION_REDIRECT_TABLE = 3

SLOT_NONE = 0xFF
SCALAR_REVERT_ALL = 0xFF


class Opcode(IntEnum):
    LT_HELLO = 0x20
    LT_UNLOCK = 0x21
    LT_REVERT_ALL = 0x22
    LT_MAP_PREP = 0x23
    LT_MAP_COMMIT = 0x24
    LT_UNMAP = 0x25
    LT_WRITE_SMALL = 0x26
    LT_STREAM_SET = 0x27
    LT_STREAM_DATA = 0x28
    LT_STREAM_COMMIT = 0x29
    LT_SCALAR_SET = 0x2A
    LT_SCALAR_REVERT = 0x2B
    LT_READ = 0x2C


class Status(IntEnum):
    OK = 0
    ERR_CRC = 1
    ERR_OPCODE = 2
    ERR_LOCKED = 3
    ERR_ARG = 4
    ERR_BOUNDS = 5
    ERR_SLOT_STATE = 6
    ERR_SEQ = 7
    ERR_STREAM_CRC = 8
    ERR_UNAVAILABLE = 9


def response_can_id(base_can_id: int) -> int:
    """Return the Live Tuning response CAN ID (``base_can_id + 0x0E``)."""
    if type(base_can_id) is not int or not (0 <= base_can_id <= MAX_BASE_CAN_ID):
        raise ValueError(f"base CAN ID out of range: {base_can_id!r}")
    return base_can_id + LIVE_TUNING_RESPONSE_OFFSET


def control_can_id(base_can_id: int) -> int:
    """Return the Live Tuning control CAN ID (``base_can_id + 0x0F``)."""
    if type(base_can_id) is not int or not (0 <= base_can_id <= MAX_BASE_CAN_ID):
        raise ValueError(f"base CAN ID out of range: {base_can_id!r}")
    return base_can_id + LIVE_TUNING_CONTROL_OFFSET


def crc16_ccitt_false_update(crc: int, data: bytes) -> int:
    """Incrementally update a CRC-16/CCITT-FALSE accumulator."""
    value = crc & 0xFFFF
    for byte in bytes(data):
        value ^= byte << 8
        for _ in range(8):
            value = (
                ((value << 1) ^ 0x1021) & 0xFFFF
                if value & 0x8000
                else (value << 1) & 0xFFFF
            )
    return value


def encode_request(opcode: int, args: bytes = b"\x00\x00\x00\x00\x00") -> bytes:
    """Encode an 8-byte Live Tuning request frame ``[op, arg0..4, crc16]``."""
    op = int(opcode)
    if not (0 <= op <= 0xFF):
        raise ValueError(f"opcode out of range: {op:#x}")
    arg_bytes = bytes(args)
    if len(arg_bytes) != 5:
        raise ValueError(f"request args must be 5 bytes, got {len(arg_bytes)}")
    body = bytes((op,)) + arg_bytes
    return body + crc16_ccitt_false(body).to_bytes(2, "big")


def decode_request(frame: bytes) -> tuple[int, bytes, bool]:
    """Decode an 8-byte Live Tuning request frame into ``(opcode, args5, crc_ok)``."""
    raw = bytes(frame)
    if len(raw) != 8:
        raise ValueError(f"request frame must be 8 bytes, got {len(raw)}")
    crc_ok = crc16_ccitt_false(raw[:6]) == int.from_bytes(raw[6:8], "big")
    return raw[0], raw[1:6], crc_ok


def encode_response(
    opcode: int,
    status: int,
    data: bytes = b"\x00\x00\x00\x00",
) -> bytes:
    """Encode an 8-byte Live Tuning response frame ``[op|0x80, status, d0..3, crc16]``."""
    op = int(opcode)
    st = int(status)
    if not (0 <= op <= 0x7F):
        raise ValueError(f"response opcode must be 0x00..0x7F, got {op:#x}")
    if not (0 <= st <= 0xFF):
        raise ValueError(f"status out of range: {st:#x}")
    data_bytes = bytes(data)
    if len(data_bytes) != 4:
        raise ValueError(f"response data must be 4 bytes, got {len(data_bytes)}")
    body = bytes((op | RESPONSE_OPCODE_BIT, st)) + data_bytes
    return body + crc16_ccitt_false(body).to_bytes(2, "big")


def decode_response(frame: bytes) -> tuple[int, int, bytes, bool]:
    """Decode an 8-byte response into ``(opcode_without_0x80, status, data4, crc_ok)``."""
    raw = bytes(frame)
    if len(raw) != 8:
        raise ValueError(f"response frame must be 8 bytes, got {len(raw)}")
    if (raw[0] & RESPONSE_OPCODE_BIT) == 0:
        raise ValueError(f"response opcode byte missing 0x80 bit: {raw[0]:#04x}")
    crc_ok = crc16_ccitt_false(raw[:6]) == int.from_bytes(raw[6:8], "big")
    return raw[0] & 0x7F, raw[1], raw[2:6], crc_ok


def build_hello(page: int = 0) -> bytes:
    """Build ``LT_HELLO`` request for page 0, 1, or 2."""
    if not (0 <= page <= 0xFF):
        raise ValueError(f"hello page out of range: {page}")
    return encode_request(Opcode.LT_HELLO, struct.pack(">B4x", page))


def build_unlock(key: int, mode: int = UNLOCK_MODE_UNLOCK) -> bytes:
    """Build ``LT_UNLOCK`` request with 32-bit key and mode."""
    if not (0 <= key <= 0xFFFFFFFF):
        raise ValueError(f"session key out of range: {key:#x}")
    if not (0 <= mode <= 0xFF):
        raise ValueError(f"unlock mode out of range: {mode}")
    return encode_request(Opcode.LT_UNLOCK, struct.pack(">IB", key, mode))


def build_revert_all() -> bytes:
    """Build ``LT_REVERT_ALL`` request."""
    return encode_request(Opcode.LT_REVERT_ALL, b"\x00\x00\x00\x00\x00")


def build_map_prep(
    slot: int,
    rom_addr: int,
    flags: int = MAP_FLAG_COPY_FLASH,
) -> bytes:
    """Build ``LT_MAP_PREP`` request."""
    if not (0 <= slot <= 0xFF):
        raise ValueError(f"slot out of range: {slot}")
    if not (0 <= rom_addr <= 0xFFFFFF):
        raise ValueError(f"24-bit rom_addr out of range: {rom_addr:#x}")
    if not (0 <= flags <= 0xFF):
        raise ValueError(f"flags out of range: {flags:#x}")
    args = bytes((
        slot,
        (rom_addr >> 16) & 0xFF,
        (rom_addr >> 8) & 0xFF,
        rom_addr & 0xFF,
        flags,
    ))
    return encode_request(Opcode.LT_MAP_PREP, args)


def build_map_commit(slot: int, pool_off: int, length: int) -> bytes:
    """Build ``LT_MAP_COMMIT`` request."""
    if not (0 <= slot <= 0xFF):
        raise ValueError(f"slot out of range: {slot}")
    if not (0 <= pool_off <= 0xFFFF):
        raise ValueError(f"pool_off out of range: {pool_off}")
    if not (0 <= length <= 0xFFFF):
        raise ValueError(f"length out of range: {length}")
    return encode_request(
        Opcode.LT_MAP_COMMIT,
        struct.pack(">BHH", slot, pool_off, length),
    )


def build_unmap(slot: int) -> bytes:
    """Build ``LT_UNMAP`` request."""
    if not (0 <= slot <= 0xFF):
        raise ValueError(f"slot out of range: {slot}")
    return encode_request(Opcode.LT_UNMAP, struct.pack(">B4x", slot))


def build_write_small(
    pool_off: int,
    value: int,
    width: int = 1,
    seq: int = 0,
) -> bytes:
    """Build ``LT_WRITE_SMALL`` request for 1-byte or 2-byte big-endian write."""
    if width not in (1, 2):
        raise ValueError(f"width must be 1 or 2, got {width}")
    if not (0 <= pool_off <= 0x7FFF):
        raise ValueError(f"15-bit pool_off out of range: {pool_off}")
    if not (0 <= seq <= 0xFF):
        raise ValueError(f"seq out of range: {seq}")
    if width == 1:
        if not (0 <= value <= 0xFF):
            raise ValueError(f"u8 value out of range: {value}")
        hdr = (pool_off << 1) | 0
        args = struct.pack(">HBBB", hdr, seq, value, 0)
    else:
        if not (0 <= value <= 0xFFFF):
            raise ValueError(f"u16 value out of range: {value}")
        hdr = (pool_off << 1) | 1
        args = struct.pack(">HBH", hdr, seq, value)
    return encode_request(Opcode.LT_WRITE_SMALL, args)


def build_stream_set(
    pool_off: int,
    length: int,
    mode: int = STREAM_MODE_STAGING,
) -> bytes:
    """Build ``LT_STREAM_SET`` request."""
    if not (0 <= pool_off <= 0xFFFF):
        raise ValueError(f"pool_off out of range: {pool_off}")
    if not (0 <= length <= 0xFFFF):
        raise ValueError(f"length out of range: {length}")
    if not (0 <= mode <= 0xFF):
        raise ValueError(f"stream mode out of range: {mode}")
    return encode_request(
        Opcode.LT_STREAM_SET,
        struct.pack(">HHB", pool_off, length, mode),
    )


def build_stream_data(seq: int, data: bytes) -> bytes:
    """Build ``LT_STREAM_DATA`` request; chunks shorter than 4 B are zero-padded."""
    if not (0 <= seq <= 0xFF):
        raise ValueError(f"stream seq out of range: {seq}")
    chunk = bytes(data)
    if not (1 <= len(chunk) <= 4):
        raise ValueError(f"stream data chunk must be 1..4 bytes, got {len(chunk)}")
    padded = chunk.ljust(4, b"\x00")
    return encode_request(Opcode.LT_STREAM_DATA, bytes((seq,)) + padded)


def build_stream_commit(
    crc16: int,
    slot: int = SLOT_NONE,
    commit_mode: int = COMMIT_MODE_STAGING,
) -> bytes:
    """Build ``LT_STREAM_COMMIT`` request."""
    if not (0 <= crc16 <= 0xFFFF):
        raise ValueError(f"crc16 out of range: {crc16:#x}")
    if not (0 <= slot <= 0xFF):
        raise ValueError(f"slot out of range: {slot}")
    if not (0 <= commit_mode <= 0xFF):
        raise ValueError(f"commit_mode out of range: {commit_mode}")
    return encode_request(
        Opcode.LT_STREAM_COMMIT,
        struct.pack(">HBBx", crc16, slot, commit_mode),
    )


def build_scalar_set(
    scalar_id: int,
    sub_off: int,
    value: int,
    width: int = 2,
    seq: int = 0,
) -> bytes:
    """Build ``LT_SCALAR_SET`` request."""
    if width not in (1, 2):
        raise ValueError(f"width must be 1 or 2, got {width}")
    if not (0 <= scalar_id <= 0xFF):
        raise ValueError(f"scalar_id out of range: {scalar_id}")
    if not (0 <= sub_off <= 0xFF):
        raise ValueError(f"sub_off out of range: {sub_off}")
    if not (0 <= seq <= 0x7F):
        raise ValueError(f"7-bit seq out of range: {seq}")
    if width == 1:
        if not (0 <= value <= 0xFF):
            raise ValueError(f"u8 scalar value out of range: {value}")
        width_seq = seq & 0x7F
        args = struct.pack(">BBBBB", scalar_id, sub_off, value, 0, width_seq)
    else:
        if not (0 <= value <= 0xFFFF):
            raise ValueError(f"u16 scalar value out of range: {value}")
        width_seq = 0x80 | (seq & 0x7F)
        args = struct.pack(">BBHB", scalar_id, sub_off, value, width_seq)
    return encode_request(Opcode.LT_SCALAR_SET, args)


def build_scalar_revert(scalar_id: int) -> bytes:
    """Build ``LT_SCALAR_REVERT`` request."""
    if not (0 <= scalar_id <= 0xFF):
        raise ValueError(f"scalar_id out of range: {scalar_id}")
    return encode_request(Opcode.LT_SCALAR_REVERT, struct.pack(">B4x", scalar_id))


def build_read(
    region: int,
    offset: int,
    length: int = 4,
    seq: int = 0,
) -> bytes:
    """Build ``LT_READ`` request."""
    if not (0 <= region <= 0xFF):
        raise ValueError(f"region out of range: {region}")
    if not (0 <= offset <= 0xFFFF):
        raise ValueError(f"offset out of range: {offset}")
    if not (0 <= length <= 0xFF):
        raise ValueError(f"length out of range: {length}")
    if not (0 <= seq <= 0xFF):
        raise ValueError(f"seq out of range: {seq}")
    return encode_request(
        Opcode.LT_READ,
        struct.pack(">BHBB", region, offset, length, seq),
    )


@dataclass(frozen=True)
class HelloPage0:
    protocol_version: int
    pool_size: int
    locked: bool
    stream_active: bool
    resp_overrun: bool
    active_count: int


@dataclass(frozen=True)
class HelloPage1:
    build_fingerprint: int


@dataclass(frozen=True)
class HelloPage2:
    max_slots: int
    scalar_count: int
    cap_flags: int

    @property
    def mscf_present(self) -> bool:
        return bool(self.cap_flags & CAP_MSCF_PRESENT)

    @property
    def dual_maf(self) -> bool:
        return bool(self.cap_flags & CAP_DUAL_MAF)

    @property
    def axis_mono_check(self) -> bool:
        return bool(self.cap_flags & CAP_AXIS_MONO_CHECK)


def encode_hello_page0(
    protocol_version: int,
    pool_size: int,
    *,
    locked: bool,
    stream_active: bool,
    resp_overrun: bool,
    active_count: int,
) -> bytes:
    """Encode 4-byte ``LT_HELLO`` page 0 response payload."""
    status_byte = active_count & HELLO_ACTIVE_COUNT_MASK
    if locked:
        status_byte |= HELLO_FLAG_LOCKED
    if stream_active:
        status_byte |= HELLO_FLAG_STREAM_ACTIVE
    if resp_overrun:
        status_byte |= HELLO_FLAG_RESP_OVERRUN
    return struct.pack(">BHB", protocol_version, pool_size, status_byte)


def parse_hello_page0(data: bytes) -> HelloPage0:
    """Parse 4-byte ``LT_HELLO`` page 0 response payload."""
    raw = bytes(data)
    if len(raw) != 4:
        raise ValueError(f"hello page 0 data must be 4 bytes, got {len(raw)}")
    proto_ver, pool_size, status_byte = struct.unpack(">BHB", raw)
    return HelloPage0(
        protocol_version=proto_ver,
        pool_size=pool_size,
        locked=bool(status_byte & HELLO_FLAG_LOCKED),
        stream_active=bool(status_byte & HELLO_FLAG_STREAM_ACTIVE),
        resp_overrun=bool(status_byte & HELLO_FLAG_RESP_OVERRUN),
        active_count=status_byte & HELLO_ACTIVE_COUNT_MASK,
    )


def encode_hello_page1(build_fingerprint: int) -> bytes:
    """Encode 4-byte ``LT_HELLO`` page 1 response payload."""
    return struct.pack(">I", build_fingerprint)


def parse_hello_page1(data: bytes) -> HelloPage1:
    """Parse 4-byte ``LT_HELLO`` page 1 response payload."""
    raw = bytes(data)
    if len(raw) != 4:
        raise ValueError(f"hello page 1 data must be 4 bytes, got {len(raw)}")
    (fingerprint,) = struct.unpack(">I", raw)
    return HelloPage1(build_fingerprint=fingerprint)


def encode_hello_page2(max_slots: int, scalar_count: int, cap_flags: int) -> bytes:
    """Encode 4-byte ``LT_HELLO`` page 2 response payload."""
    return struct.pack(">BBH", max_slots, scalar_count, cap_flags)


def parse_hello_page2(data: bytes) -> HelloPage2:
    """Parse 4-byte ``LT_HELLO`` page 2 response payload."""
    raw = bytes(data)
    if len(raw) != 4:
        raise ValueError(f"hello page 2 data must be 4 bytes, got {len(raw)}")
    max_slots, scalar_count, cap_flags = struct.unpack(">BBH", raw)
    return HelloPage2(
        max_slots=max_slots,
        scalar_count=scalar_count,
        cap_flags=cap_flags,
    )


def parse_seq_response(data: bytes) -> int:
    """Extract echoed sequence byte ``d0`` from a 4-byte response payload."""
    raw = bytes(data)
    if len(raw) != 4:
        raise ValueError(f"response data must be 4 bytes, got {len(raw)}")
    return raw[0]


def parse_read_response(data: bytes, length: int) -> bytes:
    """Slice ``length`` (1..4) read bytes from a 4-byte ``LT_READ`` payload."""
    raw = bytes(data)
    if len(raw) != 4:
        raise ValueError(f"read response data must be 4 bytes, got {len(raw)}")
    if not (1 <= length <= 4):
        raise ValueError(f"read length must be 1..4, got {length}")
    return raw[:length]


def parse_redirect_entry(entry: bytes) -> tuple[int, int]:
    """Decode one 8-byte redirect table entry ``(rom_addr, ram_addr)``."""
    raw = bytes(entry)
    if len(raw) != 8:
        raise ValueError(f"redirect entry must be 8 bytes, got {len(raw)}")
    return struct.unpack(">II", raw)


def parse_redirect_meta(meta: bytes) -> tuple[int, int, int]:
    """Decode one 4-byte redirect metadata entry ``(length, flags, gen)``."""
    raw = bytes(meta)
    if len(raw) != 4:
        raise ValueError(f"redirect meta must be 4 bytes, got {len(raw)}")
    return struct.unpack(">HBB", raw)
