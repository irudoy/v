#!/usr/bin/env python3
"""Parse, verify, decrypt, and convert Nissan CONSULT-III Plus .dat files.

Supported container formats:
- ecm_can: Hitachi SH-2E CAN ECM reprogramming files (SH7058/SH7059/2 MiB).
  0xA1 0x15 header, 0x8B 0x15 part records, framed 0x80 0x15 FC 88 34 82
  128-byte blocks encrypted with the two-round 16-bit Feistel cipher, CRC-16/X.25
  + sum8 per frame, and a 4-byte CRC-16/XMODEM file trailer.
- tcm_rnds_m32r: Hitachi/Jatco 7AT TCM reprogramming files (RNDS_SC003, Renesas
  M32186). 0xA1 0x19 header, framed 0x80 0x19 FC 88 34 82/81 128-byte Feistel
  blocks, CRC-16/X.25 + sum8 per frame, no file trailer.
- tcm_ik2_mpc555: Bosch 5AT RE5R05A TCM reprogramming files (AT_IK2_SC005,
  Motorola MPC555). Three 0x86 0x18 0x00 header records, one 0x28 0x34 0x80
  metadata frame carrying the 16-bit application byte sum, and 0x28 0x34 0x82
  32-byte plaintext blocks with CRC-16/XMODEM over addr+len+payload + sum8.
- tcm_ik2_m32r: Hitachi/Jatco 5AT RE5R05A IRR TCM reprogramming files
  (AT_IK2_IRR_SC010, Renesas M32186). One 0x86 0x18 0x00 header record, 256
  0x28 0x34 0x80 RAM flasher stub frames (0x806000..0x807FFF), and 0x28 0x34
  0x81 32-byte Feistel-encrypted flash blocks with CRC-16/XMODEM + sum8.

The bootloader below the application start address is never sent in the
reprogramming file. Final SH7058/SH7059 ECM checksums are verified through
patches.rom_checksums and tools.rom_triage.audit_checksums.
"""

from __future__ import annotations

import argparse
import binascii
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import rom_checksums
from tools import rom_triage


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


def crc16_x25(data: bytes | memoryview) -> int:
    """Compute CRC-16/X.25 (reflected poly 0x8408, init 0xFFFF, xorout 0xFFFF)."""
    crc = 0xFFFF
    table = _CRC16_X25_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return (crc ^ 0xFFFF) & 0xFFFF


def crc16_xmodem(data: bytes | memoryview) -> int:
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


def _parse_tcm_rnds_dat(data: bytes, *, verify_integrity: bool = True) -> DatContainer:
    """Parse a Hitachi/Jatco 7AT TCM RNDS_SC003 .dat file (0xA1 0x19 + 0x80 0x19 frames)."""
    size = len(data)
    if size < HEADER_LEN + 13:
        raise ConsultDatError(f"input too small ({size} bytes) to be a 7AT RNDS .dat container")

    hdr = data[:HEADER_LEN]
    if verify_integrity and (sum(hdr[:-1]) & 0xFF) != hdr[-1]:
        raise ConsultDatError(
            f"0xA1 header sum8 mismatch at 0x0: stored {hdr[-1]:#04x}, "
            f"calculated {sum(hdr[:-1]) & 0xFF:#04x}"
        )
    software_id = hdr[3:8].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()

    pos = HEADER_LEN
    frames: list[DatFrame] = []
    while pos < size:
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
        frames.append(
            DatFrame(
                address=addr,
                payload=bytes(rec[10 : 10 + blen]),
                crc16=stored_crc,
                sum8=stored_sum,
            )
        )
        pos += rec_len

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


def _parse_tcm_ik2_dat(data: bytes, *, verify_integrity: bool = True) -> DatContainer:
    """Parse a 5AT RE5R05A AT_IK2 .dat file (Bosch MPC555 SC005 or Renesas M32186 IRR_SC010)."""
    size = len(data)
    pos = 0
    headers: list[bytes] = []
    while pos + IK2_HEADER_LEN <= size and data[pos] == IK2_HEADER_TAG and data[pos + 1] == 0x18:
        rec = data[pos : pos + IK2_HEADER_LEN]
        if verify_integrity and (sum(rec[:-1]) & 0xFF) != rec[-1]:
            raise ConsultDatError(
                f"0x86 header sum8 mismatch at {pos:#x}: stored {rec[-1]:#04x}, "
                f"calculated {sum(rec[:-1]) & 0xFF:#04x}"
            )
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

    frames: list[DatFrame] = []
    stub_frames: list[DatFrame] = []
    expected_sum16: int | None = None
    seen_banks: set[int] = set()

    while pos < size:
        if pos + IK2_FRAME_LEN > size or data[pos] != IK2_FRAME_TAG or data[pos + 1] != 0x34:
            raise ConsultDatError(
                f"unexpected AT_IK2 frame header at {pos:#x}: {data[pos : pos + 8].hex()}"
            )
        rec = memoryview(data)[pos : pos + IK2_FRAME_LEN]
        bank = rec[2]
        addr = (rec[3] << 16) | (rec[4] << 8) | rec[5]
        blen = rec[6]
        if blen != 0x20:
            raise ConsultDatError(f"unsupported AT_IK2 block length {blen:#x} at {pos:#x}")
        stored_crc = (rec[-3] << 8) | rec[-2]
        stored_sum = rec[-1]
        if verify_integrity:
            calc_sum = sum(rec[:-1]) & 0xFF
            if stored_sum != calc_sum:
                raise ConsultDatError(
                    f"AT_IK2 frame sum8 mismatch at {pos:#x} (addr {addr:#08x}): "
                    f"stored {stored_sum:#04x}, calculated {calc_sum:#04x}"
                )
        payload = bytes(rec[7 : 7 + blen])
        is_meta0 = bank == 0x80 and addr == 0x000000
        if is_meta0:
            expected_sum16 = struct.unpack(">H", payload[:2])[0]
        else:
            if verify_integrity:
                calc_crc = crc16_xmodem(rec[3:-3])
                if stored_crc != calc_crc:
                    raise ConsultDatError(
                        f"AT_IK2 frame CRC-16/XMODEM mismatch at {pos:#x} (addr {addr:#08x}): "
                        f"stored {stored_crc:#06x}, calculated {calc_crc:#06x}"
                    )
            df = DatFrame(address=addr, payload=payload, crc16=stored_crc, sum8=stored_sum)
            if bank == 0x80:
                stub_frames.append(df)
            else:
                seen_banks.add(bank)
                frames.append(df)
        pos += IK2_FRAME_LEN

    if not frames:
        raise ConsultDatError("AT_IK2 container has no flash data frames")

    if 0x82 in seen_banks and expected_sum16 is not None:
        fmt = FORMAT_TCM_IK2_MPC555
        encrypted = False
    elif 0x81 in seen_banks:
        fmt = FORMAT_TCM_IK2_M32R
        encrypted = True
    else:
        raise ConsultDatError(f"unrecognized AT_IK2 bank set: {[hex(b) for b in sorted(seen_banks)]}")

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

    pos = 0
    header_raw = b""
    software_id = ""
    part_numbers: list[str] = []
    frames: list[DatFrame] = []
    limit = size - TRAILER_LEN

    while pos < limit:
        tag = data[pos]
        if tag == HEADER_TAG:
            if pos + HEADER_LEN > limit:
                raise ConsultDatError(f"truncated 0xA1 header at {pos:#x}")
            rec = data[pos : pos + HEADER_LEN]
            if verify_integrity and (sum(rec[:-1]) & 0xFF) != rec[-1]:
                raise ConsultDatError(
                    f"0xA1 header sum8 mismatch at {pos:#x}: stored {rec[-1]:#04x}, "
                    f"calculated {sum(rec[:-1]) & 0xFF:#04x}"
                )
            header_raw = rec
            software_id = rec[12:24].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
            pos += HEADER_LEN
        elif tag == PART_TAG:
            if pos + PART_LEN > limit:
                raise ConsultDatError(f"truncated 0x8B part-number record at {pos:#x}")
            rec = data[pos : pos + PART_LEN]
            if verify_integrity and (sum(rec[:-1]) & 0xFF) != rec[-1]:
                raise ConsultDatError(
                    f"0x8B record sum8 mismatch at {pos:#x}: stored {rec[-1]:#04x}, "
                    f"calculated {sum(rec[:-1]) & 0xFF:#04x}"
                )
            pn = rec[3:14].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
            part_numbers.append(pn)
            pos += PART_LEN
        elif tag == FRAME_TAG:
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
            frames.append(
                DatFrame(
                    address=addr,
                    payload=bytes(rec[10 : 10 + blen]),
                    crc16=stored_crc,
                    sum8=stored_sum,
                )
            )
            pos += rec_len
        else:
            raise ConsultDatError(f"unexpected record tag {tag:#04x} at {pos:#x}")

    if pos != limit:
        raise ConsultDatError(f"parser stopped at {pos:#x}, expected trailer at {limit:#x}")
    if data[limit : limit + 2] != b"\x00\x00":
        raise ConsultDatError(
            f"unexpected trailer prefix {data[limit : limit + 2].hex()} at {limit:#x}"
        )
    if not frames:
        raise ConsultDatError("container has no 0x80 data frames")

    start_address = min(f.address for f in frames)
    end_address = max(f.address + len(f.payload) for f in frames)
    trailer_crc16 = struct.unpack(">H", data[-2:])[0]

    return DatContainer(
        software_id=software_id,
        header_raw=header_raw,
        part_numbers=tuple(part_numbers),
        frames=tuple(frames),
        start_address=start_address,
        end_address=end_address,
        trailer_crc16=trailer_crc16,
        file_size=size,
    )


def build_dat(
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
    assert len(hdr) == HEADER_LEN - 1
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


def find_candidate_keys_for_erased_word(enc_ffff: int) -> list[int]:
    """Return all 32-bit keys that decrypt enc_ffff to 0xFFFFFFFF.

    Because F2 (3*x mod 65535 combined with x ^ rol4(x)) and F1 (5*x mod 65535)
    are many-to-one, an erased 0xFFFFFFFF word leaves a small finite candidate
    set (typically 15..80 keys) that is disambiguated against the application
    header at start_address.
    """
    left0 = (enc_ffff >> 16) & 0xFFFF
    right0 = enc_ffff & 0xFFFF
    cands_lo = [
        k_lo for k_lo in range(65536) if (left0 ^ _f2(right0, k_lo)) == 0xFFFF
    ]
    target_a7 = right0 ^ 0xFFFF
    cands_hi = [
        k_hi for k_hi in range(65536) if _f1(0xFFFF, k_hi) == target_a7
    ]
    return [(k_hi << 16) | k_lo for k_hi in cands_hi for k_lo in cands_lo]


def _recover_m32r_key(container: DatContainer, candidates: list[int]) -> int:
    """Disambiguate Feistel key candidates for Renesas M32R (M32186) 5AT/7AT TCM images."""
    first_frame = min(container.frames, key=lambda f: f.address)
    first_payload = first_frame.payload
    scored: list[tuple[int, int]] = []
    for key in candidates:
        dec0 = decrypt_bytes(first_payload[:32], key)
        ws = struct.unpack(">8I", dec0)
        score = 0
        if first_frame.address == 0x000000:
            if (ws[0] >> 16) == 0xFF00 and (ws[4] >> 16) == 0xFF00:
                score += 60
            score += sum(15 for w in ws if w == 0x00000000)
        else:
            score += sum(10 for w in ws if 0x00010000 <= w <= 0x0002FFFF and (w & 3) == 0)
            if ws[0] == ws[3] == ws[4] == ws[5] and ws[0] != 0:
                score += 50
        scored.append((score, key))
    scored.sort(reverse=True)
    top_score = scored[0][0]
    top_keys = [k for s, k in scored if s == top_score]
    if len(top_keys) == 1 and top_score > 0:
        return top_keys[0]

    # Tie-break (typically 2 keys sharing k_lo and differing in k_hi) using clean M32R markers.
    sw_bytes = container.software_id.encode("ascii", errors="ignore")
    tie_scores: list[tuple[int, int]] = []
    for key in top_keys:
        hits = 0
        for frame in container.frames:
            dec = decrypt_bytes(frame.payload, key)
            if b"M32186" in dec:
                hits += 200
            if sw_bytes and len(sw_bytes) >= 5 and sw_bytes in dec:
                hits += 100
            if b"0123456789" in dec or b"ABCDEFGH" in dec:
                hits += 40
            hits += dec.count(b"\x00\x00\x00\x00")
        tie_scores.append((hits, key))
    tie_scores.sort(reverse=True)
    if len(tie_scores) >= 2 and tie_scores[0][0] == tie_scores[1][0]:
        raise ConsultDatError(
            f"ambiguous M32R key recovery across {len(top_keys)} candidates; pass --key explicitly"
        )
    return tie_scores[0][1]


def recover_key(container: DatContainer) -> int:
    """Automatically recover the 32-bit Feistel key for an encrypted CONSULT .dat file."""
    if not container.encrypted:
        raise ConsultDatError(f"container format {container.container_format} is plaintext (not encrypted)")
    ordered = sorted(container.frames, key=lambda f: f.address)
    tail_frames = ordered[-32:]
    word_counts: Counter[int] = Counter()
    for frame in tail_frames:
        nwords = len(frame.payload) // 4
        word_counts.update(struct.unpack(f">{nwords}I", frame.payload))
    enc_ffff, count = word_counts.most_common(1)[0]
    if count < 4:
        raise ConsultDatError(
            "could not locate repeated erased 0xFFFFFFFF tail words to recover key; "
            "pass --key explicitly"
        )

    candidates = find_candidate_keys_for_erased_word(enc_ffff)
    if not candidates:
        raise ConsultDatError(
            f"no Feistel key maps {enc_ffff:#010x} to 0xFFFFFFFF; pass --key explicitly"
        )
    if len(candidates) == 1:
        return candidates[0]

    if container.container_format in (FORMAT_TCM_IK2_M32R, FORMAT_TCM_RNDS_M32R):
        return _recover_m32r_key(container, candidates)

    first_frame = ordered[0]
    first_payload = first_frame.payload
    pn_bytes = [pn.encode("ascii", errors="ignore") for pn in container.part_numbers if pn]

    best_key: int | None = None
    best_score = -1
    second_score = -1
    for key in candidates:
        dec0 = decrypt_bytes(first_payload[:32], key)
        score = 0
        for pn in pn_bytes:
            if len(pn) >= 6 and pn[:6] in dec0:
                score += 100
        if dec0[2:4] == b"\xff\xff":
            score += 20
        score += sum(1 for b in dec0[4:26] if 0x30 <= b <= 0x5A)
        if score > best_score:
            second_score = best_score
            best_score = score
            best_key = key
        elif score > second_score:
            second_score = score

    if best_key is None or best_score <= second_score:
        raise ConsultDatError(
            f"ambiguous key recovery across {len(candidates)} candidates; pass --key explicitly"
        )
    return best_key


def _extract_cal_identity(
    image: bytes, start_address: int, container_format: str = FORMAT_ECM_CAN
) -> tuple[str, str | None]:
    if container_format == FORMAT_TCM_IK2_MPC555:
        cal = image[0x6FFEC:0x6FFF4].decode("ascii", errors="ignore").strip() if len(image) >= 0x6FFF4 else ""
        return cal, None
    if container_format in (FORMAT_TCM_IK2_M32R, FORMAT_TCM_RNDS_M32R):
        if b"M32186" in image:
            idx = image.index(b"M32186")
            cal = image[idx : idx + 20].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
            return cal, None
        return "M32R", None
    raw = image[start_address + 4 : start_address + 15]
    cal = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    suffix: str | None = None
    if len(cal) >= 6 and cal[0] == "1":
        cand = cal[1:6]
        if cand.isalnum() and cand.isupper():
            suffix = cand
    return cal, suffix


def verify_rom_checksums(
    image: bytes,
    *,
    software_id: str = "",
    rom: str | None = None,
    has_bootloader: bool = False,
) -> RomChecksumReport:
    """Verify ROM checksums using patches.rom_checksums or tools.rom_triage."""
    _layouts, by_rom = rom_checksums.load_registry()
    if rom is not None and rom in by_rom:
        layout = rom_checksums.layout_for_rom(rom, for_build=has_bootloader)
        ver = rom_checksums.verify(image, layout)
        boot_keys = {"boot_sum16", "vector_sum16"}
        if has_bootloader:
            mismatches = ver.mismatches
            skipped: tuple[str, ...] = ver.retained
        else:
            mismatches = tuple(m for m in ver.mismatches if m not in boot_keys)
            skipped = tuple(sorted(set(ver.retained) | (set(ver.mismatches) & boot_keys)))
        rt_a = next((d for d in layout.runtime32_domains if d.key == "runtime_a"), None)
        rt_b = next((d for d in layout.runtime32_domains if d.key == "runtime_b"), None)
        return RomChecksumReport(
            mode="registered_layout",
            valid=not mismatches,
            registered_rom=rom,
            mismatches=mismatches,
            skipped=skipped,
            runtime_a_variant=layout.key if rt_a else None,
            runtime_a_xor_field=rt_a.xor_field if rt_a else None,
            runtime_a_sum_field=rt_a.sum_field if rt_a else None,
            runtime_b_end=rt_b.end if rt_b else None,
        )

    if len(image) in (SH7058_SIZE, SH7059_SIZE):
        sw_ids = (software_id,) if software_id else ()
        audit = rom_triage.audit_checksums(image, sw_ids)
        boot_keys = {"boot_sum16", "vector_sum16"}
        if has_bootloader:
            mismatches = audit.failures
            skipped = ("vector_sum16",) if audit.vector_sum16_retained else ()
        else:
            mismatches = tuple(f for f in audit.failures if f not in boot_keys)
            skipped = tuple(sorted(set(audit.failures) & boot_keys))
        return RomChecksumReport(
            mode="triage_audit",
            valid=not mismatches,
            registered_rom=None,
            mismatches=mismatches,
            skipped=skipped,
            runtime_a_variant=audit.runtime_a_variant,
            runtime_a_xor_field=audit.runtime_a_xor_field,
            runtime_a_sum_field=audit.runtime_a_sum_field,
            runtime_b_end=audit.runtime_b_end,
        )

    # 2 MiB images are outside SH7058/SH7059 rom_triage coverage.
    return RomChecksumReport(
        mode="unregistered_size",
        valid=True,
        registered_rom=None,
        mismatches=(),
        skipped=("rom_checksums_unregistered_2mb",),
        runtime_a_variant=None,
        runtime_a_xor_field=None,
        runtime_a_sum_field=None,
        runtime_b_end=None,
    )


def decrypt_container(
    container: DatContainer,
    *,
    key: int | None = None,
    bootloader: bytes | None = None,
    rom: str | None = None,
) -> DecryptedImage:
    """Decrypt (or unpack plaintext) frames into a full-sized flash image and audit checksums."""
    if container.encrypted:
        resolved_key: int | None = recover_key(container) if key is None else key
    else:
        resolved_key = None

    image_size = container.end_address
    buf = bytearray(b"\xff" * image_size)

    has_bootloader = bootloader is not None
    if bootloader is not None:
        if len(bootloader) < container.start_address:
            raise ConsultDatError(
                f"bootloader source has {len(bootloader)} bytes, need at least "
                f"{container.start_address:#x}"
            )
        if (
            container.container_format == FORMAT_ECM_CAN
            and len(bootloader) in SUPPORTED_FLASH_SIZES
            and len(bootloader) != image_size
        ):
            raise ConsultDatError(
                f"bootloader donor size ({len(bootloader):#x}) does not match .dat "
                f"target flash size ({image_size:#x})"
            )
        buf[: container.start_address] = bootloader[: container.start_address]

    for frame in container.frames:
        dec = decrypt_bytes(frame.payload, resolved_key) if resolved_key is not None else frame.payload
        buf[frame.address : frame.address + len(dec)] = dec

    image = bytes(buf)
    cal_id, part_suffix = _extract_cal_identity(
        image, container.start_address, container.container_format
    )
    if container.container_format == FORMAT_TCM_IK2_MPC555:
        calc_sum16 = sum(image[container.start_address : container.end_address]) & 0xFFFF
        sum_ok = container.expected_sum16 is None or calc_sum16 == container.expected_sum16
        report = RomChecksumReport(
            mode="tcm_mpc555_sum16",
            valid=sum_ok,
            registered_rom=None,
            mismatches=() if sum_ok else ("tcm_app_sum16",),
            skipped=(),
            runtime_a_variant=None,
            runtime_a_xor_field=None,
            runtime_a_sum_field=None,
            runtime_b_end=None,
        )
    elif container.container_format in (FORMAT_TCM_IK2_M32R, FORMAT_TCM_RNDS_M32R):
        report = RomChecksumReport(
            mode="tcm_m32r_unregistered",
            valid=True,
            registered_rom=None,
            mismatches=(),
            skipped=("tcm_m32r_checksum_unregistered",),
            runtime_a_variant=None,
            runtime_a_xor_field=None,
            runtime_a_sum_field=None,
            runtime_b_end=None,
        )
    else:
        target_rom = rom or part_suffix
        report = verify_rom_checksums(
            image,
            software_id=container.software_id,
            rom=target_rom,
            has_bootloader=has_bootloader,
        )

    return DecryptedImage(
        software_id=container.software_id,
        part_numbers=container.part_numbers,
        key=resolved_key,
        start_address=container.start_address,
        image_size=image_size,
        calibration_id=cal_id,
        part_suffix=part_suffix,
        has_bootloader=has_bootloader,
        image=image,
        checksum_report=report,
        container_format=container.container_format,
    )


def convert_dat_file(
    dat_path: Path,
    *,
    key: int | None = None,
    bootloader_path: Path | None = None,
    rom: str | None = None,
    verify_integrity: bool = True,
) -> tuple[DatContainer, DecryptedImage]:
    """Read, verify, decrypt, and optionally attach a bootloader to a .dat file."""
    raw = dat_path.read_bytes()
    container = parse_dat(raw, verify_integrity=verify_integrity)
    bl_bytes = bootloader_path.read_bytes() if bootloader_path is not None else None
    decrypted = decrypt_container(container, key=key, bootloader=bl_bytes, rom=rom)
    return container, decrypted


def _parse_hex_int(value: str) -> int:
    return int(value, 0)


def _format_summary(path: Path, container: DatContainer, dec: DecryptedImage) -> dict[str, object]:
    chk = dec.checksum_report
    return {
        "input": str(path),
        "container_format": container.container_format,
        "file_size": container.file_size,
        "software_id": dec.software_id,
        "part_numbers": list(dec.part_numbers),
        "calibration_id": dec.calibration_id,
        "part_suffix": dec.part_suffix,
        "key": f"{dec.key:#010x}" if dec.key is not None else None,
        "start_address": f"{dec.start_address:#x}",
        "image_size": f"{dec.image_size:#x}",
        "frame_count": len(container.frames),
        "stub_frame_count": len(container.stub_frames),
        "trailer_crc16": (
            f"{container.trailer_crc16:#06x}" if container.trailer_crc16 is not None else None
        ),
        "has_bootloader": dec.has_bootloader,
        "output_sha256": hashlib.sha256(dec.image).hexdigest(),
        "rom_checksums": {
            "mode": chk.mode,
            "valid": chk.valid,
            "registered_rom": chk.registered_rom,
            "mismatches": list(chk.mismatches),
            "skipped": list(chk.skipped),
            "runtime_a_variant": chk.runtime_a_variant,
            "runtime_a_xor_field": (
                f"{chk.runtime_a_xor_field:#x}" if chk.runtime_a_xor_field is not None else None
            ),
            "runtime_a_sum_field": (
                f"{chk.runtime_a_sum_field:#x}" if chk.runtime_a_sum_field is not None else None
            ),
            "runtime_b_end": f"{chk.runtime_b_end:#x}" if chk.runtime_b_end is not None else None,
        },
    }


def _print_summary(summary: dict[str, object]) -> None:
    chk = summary["rom_checksums"]
    assert isinstance(chk, dict)
    print(f"Input:          {summary['input']} ({summary['file_size']} bytes)")
    print(f"Format:         {summary['container_format']}")
    print(f"Software ID:    {summary['software_id']}")
    print(f"Part numbers:   {', '.join(summary['part_numbers'])}")
    print(f"Calibration ID: {summary['calibration_id']} (suffix={summary['part_suffix']})")
    print(f"Feistel key:    {summary['key'] or 'none (plaintext)'}")
    stub_note = f", stub_frames={summary['stub_frame_count']}" if summary.get("stub_frame_count") else ""
    print(
        f"Flash layout:   start={summary['start_address']}, size={summary['image_size']}, "
        f"frames={summary['frame_count']}{stub_note}, "
        f"bootloader={'attached' if summary['has_bootloader'] else 'none (0xFF)'}"
    )
    print(
        f"ROM checksums:  valid={chk['valid']} (mode={chk['mode']}, "
        f"mismatches={chk['mismatches']}, skipped={chk['skipped']})"
    )
    if chk["runtime_a_xor_field"]:
        print(
            f"Runtime A:      {chk['runtime_a_variant']} "
            f"xor={chk['runtime_a_xor_field']} sum={chk['runtime_a_sum_field']}"
            + (f" | Runtime B end={chk['runtime_b_end']}" if chk["runtime_b_end"] else "")
        )
    print(f"Image SHA-256:  {summary['output_sha256']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect and convert Nissan CONSULT-III Plus ECM and TCM .dat files to raw .bin images."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_insp = sub.add_parser("inspect", help="Verify .dat framing, recover key, and audit ROM checksums")
    p_insp.add_argument("dat", type=Path, help="Path to input .dat file")
    p_insp.add_argument("--key", type=_parse_hex_int, default=None, help="Explicit 32-bit Feistel key (0x...)")
    p_insp.add_argument("--bootloader", type=Path, default=None, help="Optional stock .bin donor for bootloader 0x0..start")
    p_insp.add_argument("--rom", default=None, help="Optional registered ROM key for patches/checksum-layouts.toml")
    p_insp.add_argument("--json", action="store_true", help="Emit JSON summary")

    p_conv = sub.add_parser("convert", help="Decrypt .dat into a raw PCMFlash-compatible .bin image")
    p_conv.add_argument("dat", type=Path, help="Path to input .dat file")
    p_conv.add_argument("-o", "--output", type=Path, required=True, help="Output .bin path")
    p_conv.add_argument(
        "--bootloader",
        type=Path,
        default=None,
        help=(
            "Stock .bin dump supplying 0x0000..start_address. Required for PCMFlash-ready "
            "output unless --allow-no-bootloader is set (use the target ECU's own backup "
            "before flashing hardware)."
        ),
    )
    p_conv.add_argument(
        "--allow-no-bootloader",
        action="store_true",
        help="Fill 0x0000..start_address with 0xFF (analysis-only image; not for flashing)",
    )
    p_conv.add_argument("--key", type=_parse_hex_int, default=None, help="Explicit 32-bit Feistel key (0x...)")
    p_conv.add_argument("--rom", default=None, help="Optional registered ROM key for checksum verification")
    p_conv.add_argument(
        "--allow-checksum-mismatch",
        action="store_true",
        help="Write output even if ROM checksum audit reports mismatches",
    )
    p_conv.add_argument("--json", action="store_true", help="Emit JSON summary")

    args = parser.parse_args(argv)

    if args.cmd == "convert" and args.bootloader is None and not args.allow_no_bootloader:
        parser.error(
            "convert requires --bootloader <donor.bin> for a PCMFlash-compatible image, "
            "or --allow-no-bootloader for an analysis-only 0xFF-prefixed image"
        )

    container, dec = convert_dat_file(
        args.dat,
        key=args.key,
        bootloader_path=args.bootloader,
        rom=args.rom,
    )
    summary = _format_summary(args.dat, container, dec)

    if args.cmd == "convert":
        if not dec.checksum_report.valid and not args.allow_checksum_mismatch:
            if args.json:
                print(json.dumps(summary, indent=2))
            else:
                _print_summary(summary)
            print("ERROR: ROM checksum verification failed; refusing to write output.", file=sys.stderr)
            return 2
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(dec.image)
        summary["output"] = str(args.output)

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        _print_summary(summary)
        if args.cmd == "convert":
            print(f"Wrote:          {args.output}")

    return 0 if dec.checksum_report.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
