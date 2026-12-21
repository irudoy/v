"""Silicon-verified crypto, integrity, and image primitives for Hitachi SH7058/SH7059 CAN flashing.

Every algorithm in this module matches the low-ROM bootloader disassembly of
SH7058 (``JK08A`` / ``JK00C`` / ``JK00D`` / ``JK78C``) and SH7059
(``1ME3B`` / ``1ND0A``), and has been verified bit-for-bit against live bench
CAN traces on ``1ME3B``:

- Reflected CRC-16-CCITT (poly ``0x8408``, init ``0xFFFF``, residual ``0xF0B8``;
  ``0x000015CC``).
- CAN SecurityAccess ``0x27`` key derivation (dual LCG + raw CRC-16; ``0x00002082``).
- 2-round Nissan Feistel block cipher for ``34 81``/``34 82`` (``0x000044B8`` on
  SH7058, ``0x000044B0`` on SH7059, key ``*(u32*)0x00005FE0``).
- Dual ``SUM16`` application ROM checksums verified by ``31 82`` (``0x00002C68``
  on SH7058, ``0x00002C60`` on SH7059).
- Standard unkeyed RIPEMD-160 (``0x00000830``) and ``10 FA`` / ``34 80``
  RAM-kernel image framing (``0xFFFF8500..0xFFFFBD00``).
"""

from __future__ import annotations

import struct
import sys
from array import array
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Constants verified across SH7058 (JK08A/JK78C) and SH7059 (1ME3B/1ND0A)
# ---------------------------------------------------------------------------

LOW_ROM_IMMUTABLE_END = (
    0x00007000  # 0x0000..0x6FFF: immutable low-ROM code, keys, and factory 21 F1 record
)
# 0x0000..0x81FF is never erased by 34 81 / 34 82 (0x7000..0x81FF holds 34 83 log + boot flags)
LOW_ROM_END = 0x00008200
CAL_START = 0x00008200
CAL_END = 0x00020000
CODE_START = 0x00020000
EMBEDDED_ROM_ID_START = 0x00008204
EMBEDDED_ROM_ID_END = 0x0000820F
EMBEDDED_ROM_ID_BLOCK_END = 0x0000821A

FEISTEL_KEY_OFFSET = 0x00005FE0
SEC27_A_OFFSET = 0x00006F2E
SEC27_FA_SLOT_OFFSET = 0x00006080
SEC27_NERS_SLOT_OFFSETS = (0x00006280, 0x00006300, 0x00006380)
SEC27_DEFAULT_C = 0x6543

TAIL_MAGIC = b"\x4e\x48\x55\xf9"  # "NHU\xF9"
TAIL_MAGIC_FROM_END = 0x7C  # located at ROM_END - 0x7C
KNOWN_ROM_SIZES: tuple[int, ...] = (
    0x080000,  # 512 KiB (SH7055)
    0x100000,  # 1 MiB   (SH7058)
    0x140000,  # 1.25 MiB
    0x180000,  # 1.5 MiB (SH7059)
)

CRC16_RESIDUAL = 0xF0B8
TRANSFER_BLOCK_SIZE = 0x80  # 128 bytes for 34 81 / 34 82

RAM_KERNEL_BASE = 0xFFFF8500
RAM_KERNEL_END = 0xFFFFBD00
RAM_KERNEL_MAX_SIZE = RAM_KERNEL_END - RAM_KERNEL_BASE  # 0x3800 = 14 KiB
RAM_KERNEL_VBR = 0xFFFF8504
RAM_KERNEL_ENTRY_VECTOR_OFFSET = 0xFC  # *(u32*)0xFFFF85FC (VBR + 62*4)


# ---------------------------------------------------------------------------
# Reflected CRC-16-CCITT (0x000015CC)
# ---------------------------------------------------------------------------


def _build_crc16_table() -> list[int]:
    tbl: list[int] = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0x8408
            else:
                crc >>= 1
        tbl.append(crc & 0xFFFF)
    return tbl


_CRC16_TABLE: list[int] = _build_crc16_table()


def crc16_ccitt_reflected(data: bytes | bytearray | memoryview, *, init: int = 0xFFFF) -> int:
    """Reflected LSB-first CRC-16-CCITT (poly ``0x8408``, init ``0xFFFF``).

    Returns the raw (uninverted) 16-bit register value matching ``0x000015CC``.
    """
    crc = init & 0xFFFF
    table = _CRC16_TABLE
    raw = data if isinstance(data, bytes) else bytes(data)
    for byte in raw:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    if not isinstance(crc, int):
        raise TypeError(f"unexpected CRC-16 accumulator type: {type(crc)!r}")
    return crc & 0xFFFF


def append_crc16_f0b8(pdu_without_crc: bytes | bytearray) -> bytes:
    """Append 2-byte little-endian ``~crc`` so ``crc16_ccitt_reflected(pdu) == 0xF0B8``."""
    raw = bytes(pdu_without_crc)
    fcs = (~crc16_ccitt_reflected(raw)) & 0xFFFF
    return raw + struct.pack("<H", fcs)


def verify_crc16_f0b8(pdu_with_crc: bytes | bytearray) -> bool:
    """Return True iff the full PDU (starting at SID byte) checks to ``0xF0B8``."""
    return len(pdu_with_crc) >= 3 and crc16_ccitt_reflected(pdu_with_crc) == CRC16_RESIDUAL


# ---------------------------------------------------------------------------
# CAN SecurityAccess 0x27 key derivation (0x00002082)
# ---------------------------------------------------------------------------


def _sec27_f1(x: int) -> int:
    return (170 * (x & 0xFFFF)) % 30323


def _sec27_f2(x: int) -> int:
    return (171 * (x & 0xFFFF)) % 30269


def derive_key_27(
    seed4: bytes | bytearray,
    *,
    a: int = 0xFFFF,
    c: int = SEC27_DEFAULT_C,
) -> bytes:
    """Derive 4-byte CAN SecurityAccess key for ``27 FA/FB`` and ``27 81/82``.

    Matches low-ROM ``0x00002082`` on both SH7058 and SH7059:
    ``key_hi = crc16([f1(seed_hi), f2(seed_lo), c])``
    ``key_lo = crc16([a, f1(seed_lo), f2(c)])``
    (raw uninverted CRC-16).
    """
    if len(seed4) != 4:
        raise ValueError(f"0x27 seed must be exactly 4 bytes, got {len(seed4)}")
    s_hi, s_lo = struct.unpack(">HH", seed4)
    a16 = a & 0xFFFF
    c16 = c & 0xFFFF
    k_hi = crc16_ccitt_reflected(struct.pack(">HHH", _sec27_f1(s_hi), _sec27_f2(s_lo), c16))
    k_lo = crc16_ccitt_reflected(struct.pack(">HHH", a16, _sec27_f1(s_lo), _sec27_f2(c16)))
    return struct.pack(">HH", k_hi, k_lo)


def extract_ners_slot_c(rom: bytes | bytearray) -> int:
    """Extract the active ``c`` word for ``27 81/82`` from ``0x6280/0x6300/0x6380``.

    Matches low-ROM ``0x00002A34``: walks slots in order and stops at the first
    unprogrammed ``0xFFFF`` word.
    """
    active = 0xFFFF
    for off in SEC27_NERS_SLOT_OFFSETS:
        if off + 2 <= len(rom):
            val = struct.unpack_from(">H", rom, off)[0]
            if val == 0xFFFF:
                break
            active = val
    return active


def extract_rom_security_params(rom: bytes | bytearray) -> tuple[int, int, int, int]:
    """Return ``(key32_5fe0, a_6f2e, c_fa_6080, c_ners)`` from a ROM image."""
    if len(rom) < 0x7000:
        raise ValueError(f"ROM too short to contain low-ROM security parameters ({len(rom)} bytes)")
    key32 = struct.unpack_from(">I", rom, FEISTEL_KEY_OFFSET)[0]
    a_val = struct.unpack_from(">H", rom, SEC27_A_OFFSET)[0]
    c_fa = struct.unpack_from(">H", rom, SEC27_FA_SLOT_OFFSET)[0]
    c_ners = extract_ners_slot_c(rom)
    return key32, a_val, c_fa, c_ners


# ---------------------------------------------------------------------------
# 2-round Nissan Feistel cipher for 34 81 / 34 82 (0x000044B8 / 0x000044B0)
# ---------------------------------------------------------------------------


def _feistel_f1(r: int, k_hi: int) -> int:
    """Round function F1 (0x00004556 on JK08A / 0x0000454E on 1ME3B)."""
    x = (r + k_hi) & 0xFFFF
    t = x << 2
    return (t + (t >> 16) + x - 1) & 0xFFFF


def _feistel_f2(r: int, k_lo: int) -> int:
    """Round function F2 (0x00004580 on JK08A / 0x00004578 on 1ME3B)."""
    x = (r + k_lo) & 0xFFFF
    t = x << 1
    y = (t + (t >> 16) + x - 1) & 0xFFFF
    t4 = y << 4
    rol4 = (t4 + (t4 >> 16)) & 0xFFFF
    return (y ^ rol4) & 0xFFFF


def feistel_decrypt(data: bytes | bytearray, key32: int) -> bytes:
    """Decrypt ``34 81`` / ``34 82`` payload (exact replica of low-ROM ``0x44B8``/``0x44B0``)."""
    if len(data) % 4 != 0:
        raise ValueError(f"Feistel block input must be 4-byte aligned, got {len(data)} bytes")
    k_hi = (key32 >> 16) & 0xFFFF
    k_lo = key32 & 0xFFFF
    out = bytearray(len(data))
    for off in range(0, len(data), 4):
        left, right = struct.unpack_from(">HH", data, off)
        left ^= _feistel_f2(right, k_lo)
        left, right = right, left
        left ^= _feistel_f1(right, k_hi)
        struct.pack_into(">HH", out, off, left, right)
    return bytes(out)


def feistel_encrypt(data: bytes | bytearray, key32: int) -> bytes:
    """Encrypt plaintext ROM chunk for ``34 81`` / ``34 82`` (inverse of ``feistel_decrypt``)."""
    if len(data) % 4 != 0:
        raise ValueError(f"Feistel block input must be 4-byte aligned, got {len(data)} bytes")
    k_hi = (key32 >> 16) & 0xFFFF
    k_lo = key32 & 0xFFFF
    out = bytearray(len(data))
    for off in range(0, len(data), 4):
        left, right = struct.unpack_from(">HH", data, off)
        left ^= _feistel_f1(right, k_hi)
        left, right = right, left
        left ^= _feistel_f2(right, k_lo)
        struct.pack_into(">HH", out, off, left, right)
    return bytes(out)


# ---------------------------------------------------------------------------
# Dual SUM16 verification matching low-ROM 31 82 (0x00002C68 / 0x00002C60)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DualSum16Report:
    """Result of the exact low-ROM ``31 82`` dual-``SUM16`` verification."""

    cal_stored: int
    cal_calculated: int
    code_stored: int
    code_calculated: int

    @property
    def cal_ok(self) -> bool:
        return self.cal_stored == self.cal_calculated

    @property
    def code_ok(self) -> bool:
        return self.code_stored == self.code_calculated

    @property
    def ok(self) -> bool:
        return self.cal_ok and self.code_ok

    @property
    def status_byte(self) -> int:
        """Return the exact low-ROM ``31 82`` status byte (0x02 OK, 0x08 code bad, 0x04 cal bad)."""
        if not self.code_ok:
            return 0x08
        if not self.cal_ok:
            return 0x04
        return 0x02


def _sum16_range(data: bytes | bytearray, start: int, end: int) -> int:
    if not (0 <= start <= end <= len(data)) or (end - start) % 2 != 0:
        raise ValueError(f"invalid SUM16 range [0x{start:X}, 0x{end:X}) for length 0x{len(data):X}")
    buf = array("H")
    buf.frombytes(memoryview(data)[start:end])
    if sys.byteorder != "big":
        buf.byteswap()
    return sum(buf) & 0xFFFF


def verify_dual_sum16(rom: bytes | bytearray) -> DualSum16Report:
    """Verify both low-ROM ``31 82`` ``SUM16`` fields (``0x008200`` and ``0x020000``)."""
    if len(rom) <= CODE_START + 2 or len(rom) % 2 != 0:
        raise ValueError(f"ROM length 0x{len(rom):X} is invalid for dual-SUM16 verification")
    cal_stored = struct.unpack_from(">H", rom, CAL_START)[0]
    cal_calc = _sum16_range(rom, CAL_START + 2, CAL_END)
    code_stored = struct.unpack_from(">H", rom, CODE_START)[0]
    code_calc = _sum16_range(rom, CODE_START + 2, len(rom))
    return DualSum16Report(
        cal_stored=cal_stored,
        cal_calculated=cal_calc,
        code_stored=code_stored,
        code_calculated=code_calc,
    )


def has_valid_tail_magic(rom: bytes | bytearray) -> bool:
    """Return True iff the ROM ends with ``NHU\\xF9`` at ``len(rom) - 0x7C``."""
    if len(rom) < TAIL_MAGIC_FROM_END + 4:
        return False
    off = len(rom) - TAIL_MAGIC_FROM_END
    return bytes(rom[off : off + 4]) == TAIL_MAGIC


def has_valid_boot_header_flags(rom: bytes | bytearray) -> bool:
    """Return True iff low-ROM ``0x0000261C`` boot flags at ``0x8000``/``0x8080`` pass."""
    if len(rom) <= 0x8080:
        return False
    r6 = rom[0x8000] & (rom[0x8080] | 0xF0)
    return r6 != 0xFF and r6 >= 0xF0


# ---------------------------------------------------------------------------
# Standard unkeyed RIPEMD-160 (pure Python; independent of OpenSSL 3 legacy)
# Matches low-ROM 0x00000830 used by 10 FA / 34 80 / 31 82 RAM-kernel loader.
# ---------------------------------------------------------------------------

_RMD_R1 = (
    0,
    1,
    2,
    3,
    4,
    5,
    6,
    7,
    8,
    9,
    10,
    11,
    12,
    13,
    14,
    15,
    7,
    4,
    13,
    1,
    10,
    6,
    15,
    3,
    12,
    0,
    9,
    5,
    2,
    14,
    11,
    8,
    3,
    10,
    14,
    4,
    9,
    15,
    8,
    1,
    2,
    7,
    0,
    6,
    13,
    11,
    5,
    12,
    1,
    9,
    11,
    10,
    0,
    8,
    12,
    4,
    13,
    3,
    7,
    15,
    14,
    5,
    6,
    2,
    4,
    0,
    5,
    9,
    7,
    12,
    2,
    10,
    14,
    1,
    3,
    8,
    11,
    6,
    15,
    13,
)
_RMD_R2 = (
    5,
    14,
    7,
    0,
    9,
    2,
    11,
    4,
    13,
    6,
    15,
    8,
    1,
    10,
    3,
    12,
    6,
    11,
    3,
    7,
    0,
    13,
    5,
    10,
    14,
    15,
    8,
    12,
    4,
    9,
    1,
    2,
    15,
    5,
    1,
    3,
    7,
    14,
    6,
    9,
    11,
    8,
    12,
    2,
    10,
    0,
    4,
    13,
    8,
    6,
    4,
    1,
    3,
    11,
    15,
    0,
    5,
    12,
    2,
    13,
    9,
    7,
    10,
    14,
    12,
    15,
    10,
    4,
    1,
    5,
    8,
    7,
    6,
    2,
    13,
    14,
    0,
    3,
    9,
    11,
)
_RMD_S1 = (
    11,
    14,
    15,
    12,
    5,
    8,
    7,
    9,
    11,
    13,
    14,
    15,
    6,
    7,
    9,
    8,
    7,
    6,
    8,
    13,
    11,
    9,
    7,
    15,
    7,
    12,
    15,
    9,
    11,
    7,
    13,
    12,
    11,
    13,
    6,
    7,
    14,
    9,
    13,
    15,
    14,
    8,
    13,
    6,
    5,
    12,
    7,
    5,
    11,
    12,
    14,
    15,
    14,
    15,
    9,
    8,
    9,
    14,
    5,
    6,
    8,
    6,
    5,
    12,
    9,
    15,
    5,
    11,
    6,
    8,
    13,
    12,
    5,
    12,
    13,
    14,
    11,
    8,
    5,
    6,
)
_RMD_S2 = (
    8,
    9,
    9,
    11,
    13,
    15,
    15,
    5,
    7,
    7,
    8,
    11,
    14,
    14,
    12,
    6,
    9,
    13,
    15,
    7,
    12,
    8,
    9,
    11,
    7,
    7,
    12,
    7,
    6,
    15,
    13,
    11,
    9,
    7,
    15,
    11,
    8,
    6,
    6,
    14,
    12,
    13,
    5,
    14,
    13,
    13,
    7,
    5,
    15,
    5,
    8,
    11,
    14,
    14,
    6,
    14,
    6,
    9,
    12,
    9,
    12,
    5,
    15,
    8,
    8,
    5,
    12,
    9,
    12,
    5,
    14,
    6,
    8,
    13,
    6,
    5,
    15,
    13,
    11,
    11,
)
_RMD_K1 = (0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E)
_RMD_K2 = (0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0x00000000)


def _rol32(x: int, n: int) -> int:
    x &= 0xFFFFFFFF
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def _rmd_f(j: int, x: int, y: int, z: int) -> int:
    if j < 16:
        return x ^ y ^ z
    if j < 32:
        return (x & y) | ((~x & 0xFFFFFFFF) & z)
    if j < 48:
        return (x | (~y & 0xFFFFFFFF)) ^ z
    if j < 64:
        return (x & z) | (y & (~z & 0xFFFFFFFF))
    return x ^ (y | (~z & 0xFFFFFFFF))


def ripemd160(data: bytes | bytearray) -> bytes:
    """Compute standard 20-byte RIPEMD-160 digest (matches low-ROM ``0x00000830``)."""
    msg = bytearray(data)
    bit_len = len(msg) * 8
    msg.append(0x80)
    while (len(msg) % 64) != 56:
        msg.append(0x00)
    msg.extend(struct.pack("<Q", bit_len))

    h0 = 0x67452301
    h1 = 0xEFCDAB89
    h2 = 0x98BADCFE
    h3 = 0x10325476
    h4 = 0xC3D2E1F0

    for off in range(0, len(msg), 64):
        x = struct.unpack_from("<16I", msg, off)
        al, bl, cl, dl, el = h0, h1, h2, h3, h4
        ar, br, cr, dr, er = h0, h1, h2, h3, h4

        for j in range(80):
            rnd = j // 16
            t = (
                _rol32(al + _rmd_f(j, bl, cl, dl) + x[_RMD_R1[j]] + _RMD_K1[rnd], _RMD_S1[j]) + el
            ) & 0xFFFFFFFF
            al, el, dl, cl, bl = el, dl, _rol32(cl, 10), bl, t

            t = (
                _rol32(ar + _rmd_f(79 - j, br, cr, dr) + x[_RMD_R2[j]] + _RMD_K2[rnd], _RMD_S2[j])
                + er
            ) & 0xFFFFFFFF
            ar, er, dr, cr, br = er, dr, _rol32(cr, 10), br, t

        t = (h1 + cl + dr) & 0xFFFFFFFF
        h1 = (h2 + dl + er) & 0xFFFFFFFF
        h2 = (h3 + el + ar) & 0xFFFFFFFF
        h3 = (h4 + al + br) & 0xFFFFFFFF
        h4 = (h0 + bl + cr) & 0xFFFFFFFF
        h0 = t

    return struct.pack("<5I", h0, h1, h2, h3, h4)


def build_ram_kernel_image(payload_from_base: bytes | bytearray) -> bytes:
    """Wrap a ``0xFFFF8500``-based RAM-kernel image with its ``len`` header and RIPEMD-160 trailer.

    ``payload_from_base`` must start at offset ``0x0000`` (``0xFFFF8500``) with
    4 placeholder bytes for the big-endian length header and include the
    ``trapa #62`` entry vector at offset ``0x00FC`` (``0xFFFF85FC``).
    """
    body = bytearray(payload_from_base)
    if len(body) < RAM_KERNEL_ENTRY_VECTOR_OFFSET + 4:
        raise ValueError(
            f"RAM-kernel body must be at least 0x{RAM_KERNEL_ENTRY_VECTOR_OFFSET + 4:X} bytes "
            f"to include the 0xFFFF85FC entry vector, got {len(body)}"
        )
    total_with_digest = len(body) + 20
    if total_with_digest > RAM_KERNEL_MAX_SIZE:
        raise ValueError(
            f"RAM-kernel image + 20-byte RIPEMD-160 digest ({total_with_digest} bytes) "
            f"exceeds 14 KiB window (0x{RAM_KERNEL_MAX_SIZE:X} bytes)"
        )
    struct.pack_into(">I", body, 0, len(body))
    digest = ripemd160(body)
    return bytes(body) + digest


def verify_ram_kernel_image(image: bytes | bytearray) -> tuple[bool, int]:
    """Verify a ``0xFFFF8500`` RAM-kernel image exactly as low-ROM ``0x00000400`` does.

    Returns ``(ok, entry_vector)``.
    """
    if len(image) < RAM_KERNEL_ENTRY_VECTOR_OFFSET + 4 + 20:
        return False, 0
    declared_len = struct.unpack_from(">I", image, 0)[0]
    if declared_len < RAM_KERNEL_ENTRY_VECTOR_OFFSET + 4 or declared_len + 20 > len(image):
        return False, 0
    expected_digest = bytes(image[declared_len : declared_len + 20])
    actual_digest = ripemd160(image[:declared_len])
    entry = struct.unpack_from(">I", image, RAM_KERNEL_ENTRY_VECTOR_OFFSET)[0]
    return actual_digest == expected_digest, entry


__all__ = [
    "CAL_END",
    "CAL_START",
    "CODE_START",
    "CRC16_RESIDUAL",
    "FEISTEL_KEY_OFFSET",
    "KNOWN_ROM_SIZES",
    "LOW_ROM_END",
    "LOW_ROM_IMMUTABLE_END",
    "RAM_KERNEL_BASE",
    "RAM_KERNEL_END",
    "RAM_KERNEL_ENTRY_VECTOR_OFFSET",
    "RAM_KERNEL_MAX_SIZE",
    "RAM_KERNEL_VBR",
    "SEC27_A_OFFSET",
    "SEC27_DEFAULT_C",
    "SEC27_FA_SLOT_OFFSET",
    "SEC27_NERS_SLOT_OFFSETS",
    "TAIL_MAGIC",
    "TAIL_MAGIC_FROM_END",
    "TRANSFER_BLOCK_SIZE",
    "DualSum16Report",
    "append_crc16_f0b8",
    "build_ram_kernel_image",
    "crc16_ccitt_reflected",
    "derive_key_27",
    "extract_ners_slot_c",
    "extract_rom_security_params",
    "feistel_decrypt",
    "feistel_encrypt",
    "has_valid_boot_header_flags",
    "has_valid_tail_magic",
    "ripemd160",
    "verify_crc16_f0b8",
    "verify_dual_sum16",
    "verify_ram_kernel_image",
]
