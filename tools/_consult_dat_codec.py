"""Container framing, CRC-16, and Feistel cipher helpers for CONSULT-III Plus .dat files."""

from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass

HEADER_TAG = 0xA1
HEADER_LEN = 37
PART_TAG = 0x8B
PART_LEN = 15
FRAME_TAG = 0x80
FRAME_PREFIX = b"\x15\xfc\x88\x34\x82"
TCM_RNDS_PREFIX = b"\x19\xfc\x88\x34"
IK2_HEADER_TAG = 0x86
IK2_HEADER_LEN = 10
IK2_FRAME_TAG = 0x28
IK2_FRAME_LEN = 42
TRAILER_LEN = 4

FORMAT_ECM_CAN = "ecm_can"
FORMAT_TCM_RNDS_M32R = "tcm_rnds_m32r"
FORMAT_TCM_IK2_MPC555 = "tcm_ik2_mpc555"
FORMAT_TCM_IK2_M32R = "tcm_ik2_m32r"

SH7058_SIZE = 0x100000
SH7059_SIZE = 0x180000
FLASH_2MB_SIZE = 0x200000
SUPPORTED_FLASH_SIZES = frozenset({SH7058_SIZE, SH7059_SIZE, FLASH_2MB_SIZE})


class ConsultDatError(ValueError):
    """Raised when a CONSULT .dat file fails framing, integrity, or key checks."""


def _make_crc16_x25_table() -> tuple[int, ...]:
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8408) if (crc & 1) else (crc >> 1)
        table.append(crc & 0xFFFF)
    return tuple(table)


_CRC16_X25_TABLE = _make_crc16_x25_table()


def crc16_x25(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/X.25 (reflected poly 0x8408, init 0xFFFF, xorout 0xFFFF)."""
    crc = 0xFFFF
    table = _CRC16_X25_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ int(byte)) & 0xFF]
    return int((crc ^ 0xFFFF) & 0xFFFF)


def crc16_xmodem(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/XMODEM (MSB poly 0x1021, init 0x0000)."""
    return binascii.crc_hqx(data, 0) & 0xFFFF


def _f1(r_word: int, k_hi: int) -> int:
    a2 = (r_word + k_hi) & 0xFFFF
    a1 = a2 << 2
    return ((a1 >> 16) + a1 + a2 - 1) & 0xFFFF


def _f2(r_word: int, k_lo: int) -> int:
    r5 = (r_word + k_lo) & 0xFFFF
    r6 = r5 << 1
    r1 = ((r6 >> 16) + r6 + r5 - 1) & 0xFFFF
    r2 = r1 << 4
    r5b = ((r2 >> 16) + r2) & 0xFFFF
    return (r1 ^ r5b) & 0xFFFF


def decrypt_word(word: int, key: int) -> int:
    """Decrypt one 32-bit big-endian flash word using the bootloader Feistel cipher."""
    k_hi = (key >> 16) & 0xFFFF
    k_lo = key & 0xFFFF
    left = (word >> 16) & 0xFFFF
    right = word & 0xFFFF
    left ^= _f2(right, k_lo)
    left, right = right, left
    left ^= _f1(right, k_hi)
    return (left << 16) | right


def encrypt_word(word: int, key: int) -> int:
    """Encrypt one 32-bit big-endian flash word (exact inverse of decrypt_word)."""
    k_hi = (key >> 16) & 0xFFFF
    k_lo = key & 0xFFFF
    left = (word >> 16) & 0xFFFF
    right = word & 0xFFFF
    left ^= _f1(right, k_hi)
    left, right = right, left
    left ^= _f2(right, k_lo)
    return (left << 16) | right


def decrypt_bytes(data: bytes, key: int) -> bytes:
    """Decrypt a 4-byte-aligned payload block."""
    if len(data) % 4:
        raise ConsultDatError(f"encrypted payload length {len(data)} is not 4-byte aligned")
    nwords = len(data) // 4
    words = struct.unpack(f">{nwords}I", data)
    return struct.pack(f">{nwords}I", *(decrypt_word(w, key) for w in words))


def encrypt_bytes(data: bytes, key: int) -> bytes:
    """Encrypt a 4-byte-aligned payload block."""
    if len(data) % 4:
        raise ConsultDatError(f"plaintext payload length {len(data)} is not 4-byte aligned")
    nwords = len(data) // 4
    words = struct.unpack(f">{nwords}I", data)
    return struct.pack(f">{nwords}I", *(encrypt_word(w, key) for w in words))


@dataclass(frozen=True)
class DatFrame:
    address: int
    payload: bytes
    crc16: int
    sum8: int


@dataclass(frozen=True)
class DatContainer:
    software_id: str
    header_raw: bytes
    part_numbers: tuple[str, ...]
    frames: tuple[DatFrame, ...]
    start_address: int
    end_address: int
    trailer_crc16: int | None
    file_size: int
    container_format: str = FORMAT_ECM_CAN
    encrypted: bool = True
    stub_frames: tuple[DatFrame, ...] = ()
    expected_sum16: int | None = None


@dataclass(frozen=True)
class RomChecksumReport:
    mode: str
    valid: bool
    registered_rom: str | None
    mismatches: tuple[str, ...]
    skipped: tuple[str, ...]
    runtime_a_variant: str | None
    runtime_a_xor_field: int | None
    runtime_a_sum_field: int | None
    runtime_b_end: int | None


@dataclass(frozen=True)
class DecryptedImage:
    software_id: str
    part_numbers: tuple[str, ...]
    key: int | None
    start_address: int
    image_size: int
    calibration_id: str
    part_suffix: str | None
    has_bootloader: bool
    image: bytes
    checksum_report: RomChecksumReport
    container_format: str = FORMAT_ECM_CAN


def _verify_sum8(rec: bytes | memoryview, label: str, pos: int) -> None:
    calc = sum(rec[:-1]) & 0xFF
    if calc != rec[-1]:
        raise ConsultDatError(
            f"{label} sum8 mismatch at {pos:#x}: stored {rec[-1]:#04x}, calculated {calc:#04x}"
        )


def _verify_x25_frame(
    rec: memoryview,
    pos: int,
    addr: int,
    *,
    stored_crc: int,
    stored_sum: int,
) -> None:
    calc_crc = crc16_x25(rec[4:-3])
    if stored_crc != calc_crc:
        raise ConsultDatError(
            f"frame CRC-16/X.25 mismatch at {pos:#x} (addr {addr:#08x}): "
            f"stored {stored_crc:#06x}, calculated {calc_crc:#06x}"
        )
    calc_sum = sum(rec[:-1]) & 0xFF
    if stored_sum != calc_sum:
        raise ConsultDatError(
            f"frame sum8 mismatch at {pos:#x} (addr {addr:#08x}): "
            f"stored {stored_sum:#04x}, calculated {calc_sum:#04x}"
        )


def _parse_tcm_rnds_frame(
    data: bytes,
    pos: int,
    size: int,
    *,
    verify_integrity: bool,
) -> tuple[DatFrame, int]:
    if pos + 10 > size or data[pos] != FRAME_TAG or data[pos + 1 : pos + 5] != TCM_RNDS_PREFIX:
        raise ConsultDatError(
            f"unsupported 7AT RNDS frame prefix at {pos:#x}: {data[pos : pos + 10].hex()}"
        )
    bank = data[pos + 5]
    if bank not in (0x81, 0x82):
        raise ConsultDatError(f"unexpected 7AT RNDS bank {bank:#04x} at {pos:#x}")
    addr = (data[pos + 6] << 16) | (data[pos + 7] << 8) | data[pos + 8]
    blen = data[pos + 9]
    rec_len = 10 + blen + 3
    if blen == 0 or blen % 4 != 0 or pos + rec_len > size:
        raise ConsultDatError(f"invalid 7AT RNDS frame length {blen} at {pos:#x}")
    rec = memoryview(data)[pos : pos + rec_len]
    stored_crc = rec[-3] | (rec[-2] << 8)
    stored_sum = rec[-1]
    if verify_integrity:
        _verify_x25_frame(rec, pos, addr, stored_crc=stored_crc, stored_sum=stored_sum)
    frame = DatFrame(
        address=addr,
        payload=bytes(rec[10 : 10 + blen]),
        crc16=stored_crc,
        sum8=stored_sum,
    )
    return frame, pos + rec_len


def _parse_tcm_rnds_dat(data: bytes, *, verify_integrity: bool = True) -> DatContainer:
    """Parse a Hitachi/Jatco 7AT TCM RNDS_SC003 .dat file (0xA1 0x19 + 0x80 0x19 frames)."""
    size = len(data)
    if size < HEADER_LEN + 13:
        raise ConsultDatError(f"input too small ({size} bytes) to be a 7AT RNDS .dat container")

    hdr = data[:HEADER_LEN]
    if verify_integrity:
        _verify_sum8(hdr, "0xA1 header", 0)
    software_id = hdr[3:8].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()

    pos = HEADER_LEN
    frames: list[DatFrame] = []
    while pos < size:
        frame, pos = _parse_tcm_rnds_frame(data, pos, size, verify_integrity=verify_integrity)
        frames.append(frame)

    if not frames:
        raise ConsultDatError("7AT RNDS container has no data frames")

    return DatContainer(
        software_id=software_id,
        header_raw=hdr,
        part_numbers=(software_id,) if software_id else (),
        frames=tuple(frames),
        start_address=min(f.address for f in frames),
        end_address=max(f.address + len(f.payload) for f in frames),
        trailer_crc16=None,
        file_size=size,
        container_format=FORMAT_TCM_RNDS_M32R,
        encrypted=True,
    )


def _parse_ik2_headers(
    data: bytes,
    *,
    verify_integrity: bool,
) -> tuple[list[bytes], str, int]:
    size = len(data)
    pos = 0
    headers: list[bytes] = []
    while pos + IK2_HEADER_LEN <= size and data[pos] == IK2_HEADER_TAG and data[pos + 1] == 0x18:
        rec = data[pos : pos + IK2_HEADER_LEN]
        if verify_integrity:
            _verify_sum8(rec, "0x86 header", pos)
        headers.append(rec)
        pos += IK2_HEADER_LEN
    if not headers:
        raise ConsultDatError("AT_IK2 container missing 0x86 0x18 header record")
    software_id = ""
    for hdr in headers:
        txt = hdr[3:9].decode("ascii", errors="ignore").strip()
        if txt and txt.isalnum():
            software_id = txt
            break
    return headers, software_id, pos


def _parse_ik2_frame(
    data: bytes,
    pos: int,
    *,
    verify_integrity: bool,
) -> tuple[int, DatFrame | None, int | None]:
    if pos + IK2_FRAME_LEN > len(data) or data[pos] != IK2_FRAME_TAG or data[pos + 1] != 0x34:
        raise ConsultDatError(
            f"unexpected AT_IK2 frame header at {pos:#x}: {data[pos : pos + 8].hex()}"
        )
    rec = memoryview(data)[pos : pos + IK2_FRAME_LEN]
    bank = int(rec[2])
    addr = (int(rec[3]) << 16) | (int(rec[4]) << 8) | int(rec[5])
    blen = int(rec[6])
    if blen != 0x20:
        raise ConsultDatError(f"unsupported AT_IK2 block length {blen:#x} at {pos:#x}")
    stored_crc = (int(rec[-3]) << 8) | int(rec[-2])
    stored_sum = int(rec[-1])
    if verify_integrity:
        calc_sum = sum(rec[:-1]) & 0xFF
        if stored_sum != calc_sum:
            raise ConsultDatError(
                f"AT_IK2 frame sum8 mismatch at {pos:#x} (addr {addr:#08x}): "
                f"stored {stored_sum:#04x}, calculated {calc_sum:#04x}"
            )
    payload = bytes(rec[7 : 7 + blen])
    if bank == 0x80 and addr == 0x000000:
        return bank, None, int(struct.unpack(">H", payload[:2])[0])
    if verify_integrity:
        calc_crc = crc16_xmodem(rec[3:-3])
        if stored_crc != calc_crc:
            raise ConsultDatError(
                f"AT_IK2 frame CRC-16/XMODEM mismatch at {pos:#x} (addr {addr:#08x}): "
                f"stored {stored_crc:#06x}, calculated {calc_crc:#06x}"
            )
    return bank, DatFrame(address=addr, payload=payload, crc16=stored_crc, sum8=stored_sum), None


def _classify_ik2_format(seen_banks: set[int], expected_sum16: int | None) -> tuple[str, bool]:
    if 0x82 in seen_banks and expected_sum16 is not None:
        return FORMAT_TCM_IK2_MPC555, False
    if 0x81 in seen_banks:
        return FORMAT_TCM_IK2_M32R, True
    raise ConsultDatError(f"unrecognized AT_IK2 bank set: {[hex(b) for b in sorted(seen_banks)]}")


def _parse_tcm_ik2_dat(data: bytes, *, verify_integrity: bool = True) -> DatContainer:
    """Parse a 5AT RE5R05A AT_IK2 .dat file (Bosch MPC555 SC005 or Renesas M32186 IRR_SC010)."""
    size = len(data)
    headers, software_id, pos = _parse_ik2_headers(data, verify_integrity=verify_integrity)

    frames: list[DatFrame] = []
    stub_frames: list[DatFrame] = []
    expected_sum16: int | None = None
    seen_banks: set[int] = set()

    while pos < size:
        bank, frame, meta_sum16 = _parse_ik2_frame(data, pos, verify_integrity=verify_integrity)
        if meta_sum16 is not None:
            expected_sum16 = meta_sum16
        elif frame is not None:
            if bank == 0x80:
                stub_frames.append(frame)
            else:
                seen_banks.add(bank)
                frames.append(frame)
        pos += IK2_FRAME_LEN

    if not frames:
        raise ConsultDatError("AT_IK2 container has no flash data frames")

    fmt, encrypted = _classify_ik2_format(seen_banks, expected_sum16)
    return DatContainer(
        software_id=software_id,
        header_raw=b"".join(headers),
        part_numbers=(software_id,) if software_id else (),
        frames=tuple(frames),
        start_address=min(f.address for f in frames),
        end_address=max(f.address + len(f.payload) for f in frames),
        trailer_crc16=None,
        file_size=size,
        container_format=fmt,
        encrypted=encrypted,
        stub_frames=tuple(stub_frames),
        expected_sum16=expected_sum16,
    )


def _parse_ecm_header(
    data: bytes,
    pos: int,
    limit: int,
    *,
    verify_integrity: bool,
) -> tuple[bytes, str, int]:
    if pos + HEADER_LEN > limit:
        raise ConsultDatError(f"truncated 0xA1 header at {pos:#x}")
    rec = data[pos : pos + HEADER_LEN]
    if verify_integrity:
        _verify_sum8(rec, "0xA1 header", pos)
    software_id = rec[12:24].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    return rec, software_id, pos + HEADER_LEN


def _parse_ecm_part(
    data: bytes,
    pos: int,
    limit: int,
    *,
    verify_integrity: bool,
) -> tuple[str, int]:
    if pos + PART_LEN > limit:
        raise ConsultDatError(f"truncated 0x8B part-number record at {pos:#x}")
    rec = data[pos : pos + PART_LEN]
    if verify_integrity:
        _verify_sum8(rec, "0x8B record", pos)
    pn = rec[3:14].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    return pn, pos + PART_LEN


def _parse_ecm_frame(
    data: bytes,
    pos: int,
    limit: int,
    *,
    verify_integrity: bool,
) -> tuple[DatFrame, int]:
    if pos + 10 > limit or data[pos + 1 : pos + 6] != FRAME_PREFIX:
        raise ConsultDatError(
            f"unsupported 0x80 frame prefix at {pos:#x}: {data[pos : pos + 10].hex()}"
        )
    addr = (data[pos + 6] << 16) | (data[pos + 7] << 8) | data[pos + 8]
    blen = data[pos + 9]
    rec_len = 10 + blen + 3
    if blen == 0 or blen % 4 != 0 or pos + rec_len > limit:
        raise ConsultDatError(f"invalid 0x80 frame length {blen} at {pos:#x}")
    rec = memoryview(data)[pos : pos + rec_len]
    stored_crc = rec[-3] | (rec[-2] << 8)
    stored_sum = rec[-1]
    if verify_integrity:
        _verify_x25_frame(rec, pos, addr, stored_crc=stored_crc, stored_sum=stored_sum)
    frame = DatFrame(
        address=addr,
        payload=bytes(rec[10 : 10 + blen]),
        crc16=stored_crc,
        sum8=stored_sum,
    )
    return frame, pos + rec_len


def _parse_ecm_records(
    data: bytes,
    limit: int,
    *,
    verify_integrity: bool,
) -> tuple[bytes, str, list[str], list[DatFrame]]:
    pos = 0
    header_raw = b""
    software_id = ""
    part_numbers: list[str] = []
    frames: list[DatFrame] = []
    while pos < limit:
        tag = data[pos]
        if tag == HEADER_TAG:
            header_raw, software_id, pos = _parse_ecm_header(
                data, pos, limit, verify_integrity=verify_integrity
            )
        elif tag == PART_TAG:
            pn, pos = _parse_ecm_part(data, pos, limit, verify_integrity=verify_integrity)
            part_numbers.append(pn)
        elif tag == FRAME_TAG:
            frame, pos = _parse_ecm_frame(data, pos, limit, verify_integrity=verify_integrity)
            frames.append(frame)
        else:
            raise ConsultDatError(f"unexpected record tag {tag:#04x} at {pos:#x}")
    return header_raw, software_id, part_numbers, frames


def parse_dat(data: bytes, *, verify_integrity: bool = True) -> DatContainer:
    """Parse a CONSULT-III Plus ECM or TCM .dat container and verify all checksums."""
    size = len(data)
    if size >= IK2_HEADER_LEN + IK2_FRAME_LEN and data[0] == IK2_HEADER_TAG and data[1] == 0x18:
        return _parse_tcm_ik2_dat(data, verify_integrity=verify_integrity)
    if size >= HEADER_LEN + 13 and data[0] == HEADER_TAG and data[1] == 0x19:
        return _parse_tcm_rnds_dat(data, verify_integrity=verify_integrity)
    if size < HEADER_LEN + TRAILER_LEN:
        raise ConsultDatError(f"input too small ({size} bytes) to be a Hitachi .dat container")

    if verify_integrity:
        stored_tail = struct.unpack(">H", data[-2:])[0]
        calc_tail = crc16_xmodem(memoryview(data)[:-2])
        if stored_tail != calc_tail:
            raise ConsultDatError(
                f"file trailer CRC-16/XMODEM mismatch: stored {stored_tail:#06x}, "
                f"calculated {calc_tail:#06x}"
            )

    limit = size - TRAILER_LEN
    header_raw, software_id, part_numbers, frames = _parse_ecm_records(
        data, limit, verify_integrity=verify_integrity
    )
    if data[limit : limit + 2] != b"\x00\x00":
        raise ConsultDatError(
            f"unexpected trailer prefix {data[limit : limit + 2].hex()} at {limit:#x}"
        )
    if not frames:
        raise ConsultDatError("container has no 0x80 data frames")

    return DatContainer(
        software_id=software_id,
        header_raw=header_raw,
        part_numbers=tuple(part_numbers),
        frames=tuple(frames),
        start_address=min(f.address for f in frames),
        end_address=max(f.address + len(f.payload) for f in frames),
        trailer_crc16=int(struct.unpack(">H", data[-2:])[0]),
        file_size=size,
    )


def build_dat(  # noqa: PLR0913
    image: bytes,
    *,
    key: int,
    software_id: str,
    part_numbers: tuple[str, ...],
    start_address: int = 0x8200,
    block_size: int = 0x80,
) -> bytes:
    """Encode an application flash region into a valid Hitachi CAN ECM .dat file.

    Useful for roundtrip verification and deterministic test fixtures.
    """
    if start_address < 0 or start_address >= len(image) or start_address % 4 != 0:
        raise ConsultDatError(f"invalid start_address {start_address:#x}")
    if (len(image) - start_address) % block_size != 0 or block_size % 4 != 0 or block_size > 0xFF:
        raise ConsultDatError(f"invalid block_size {block_size} for image length {len(image):#x}")

    out = bytearray()
    sw_bytes = software_id.encode("ascii")[:11].ljust(11, b" ")
    hdr = bytearray(b"\xa1\x15\x00000000A\x06\x04" + sw_bytes + b"\x00" * 9 + b"\x82\x00\x00\x00")
    if len(hdr) != HEADER_LEN - 1:
        raise ConsultDatError(f"unexpected 0xA1 header length {len(hdr)}")
    hdr.append(sum(hdr) & 0xFF)
    out.extend(hdr)

    for pn in part_numbers:
        pn_bytes = pn.encode("ascii")[:11].ljust(11, b"0")
        rec = bytearray(b"\x8b\x15\x00" + pn_bytes)
        rec.append(sum(rec) & 0xFF)
        out.extend(rec)

    for addr in range(start_address, len(image), block_size):
        enc_payload = encrypt_bytes(image[addr : addr + block_size], key)
        rec = bytearray(
            bytes([FRAME_TAG])
            + FRAME_PREFIX
            + bytes([(addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF, block_size])
            + enc_payload
        )
        crc = crc16_x25(memoryview(rec)[4:])
        rec.append(crc & 0xFF)
        rec.append((crc >> 8) & 0xFF)
        rec.append(sum(rec) & 0xFF)
        out.extend(rec)

    out.extend(b"\x00\x00")
    tail_crc = crc16_xmodem(out)
    out.extend(struct.pack(">H", tail_crc))
    return bytes(out)
