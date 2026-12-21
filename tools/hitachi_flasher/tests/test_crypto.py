"""Golden cryptographic, integrity, and real-stock-ROM tests for ``tools.hitachi_flasher.crypto``."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from tools.hitachi_flasher.crypto import (
    CRC16_RESIDUAL,
    RAM_KERNEL_BASE,
    RAM_KERNEL_ENTRY_VECTOR_OFFSET,
    RAM_KERNEL_MAX_SIZE,
    append_crc16_f0b8,
    build_ram_kernel_image,
    crc16_ccitt_reflected,
    derive_key_27,
    extract_ners_slot_c,
    extract_rom_security_params,
    feistel_decrypt,
    feistel_encrypt,
    has_valid_boot_header_flags,
    has_valid_tail_magic,
    ripemd160,
    verify_crc16_f0b8,
    verify_dual_sum16,
    verify_ram_kernel_image,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
JK08A_STOCK = REPO_ROOT / "rom-images" / "23710-JK08A" / "1JK08A-20260726-stock.bin"
ME3B_STOCK = REPO_ROOT / "rom-images" / "23710-1ME3B" / "11ME3B-20260825-stock.bin"


def test_crc16_ccitt_reflected_and_f0b8_live_vector() -> None:
    # Exact 34 83 PDU from live 1ME3B bench trace:
    # 34 83 00 00 00 30 <48 x FF> b9 bc -> residual 0xF0B8
    body = bytes.fromhex("348300000030") + (b"\xff" * 48)
    pdu = append_crc16_f0b8(body)
    assert pdu[-2:] == bytes.fromhex("b9bc")
    assert crc16_ccitt_reflected(pdu) == CRC16_RESIDUAL
    assert verify_crc16_f0b8(pdu) is True

    # Single-bit flip breaks CRC check.
    bad = bytearray(pdu)
    bad[10] ^= 0x01
    assert verify_crc16_f0b8(bytes(bad)) is False


def test_sec27_live_1me3b_vector() -> None:
    # Verified live pair from 1ME3B trace: seed=58 F6 05 8C -> key=9D 11 74 67 (a=0xFFFF, c=0x6543).
    seed = bytes.fromhex("58f6058c")
    assert derive_key_27(seed, a=0xFFFF, c=0x6543) == bytes.fromhex("9d117467")
    with pytest.raises(ValueError):
        derive_key_27(b"\x01\x02\x03")


def test_feistel_live_1me3b_vectors_and_roundtrip() -> None:
    key_1me3b = 0x04C9BD9F
    # Live 1ME3B wire pattern for 0xFFFFFFFF blank flash tail (0x17F500..0x17FF7F):
    # plaintext FF FF FF FF <-> ciphertext 1C 85 E8 18
    assert feistel_encrypt(b"\xff\xff\xff\xff", key_1me3b) == bytes.fromhex("1c85e818")
    assert feistel_decrypt(bytes.fromhex("1c85e818"), key_1me3b) == b"\xff\xff\xff\xff"

    # Arbitrary 128-byte round-trip for JK08A and 1ME3B keys.
    sample = bytes((i * 37 + 13) & 0xFF for i in range(128))
    for key in (0xCA908466, 0x04C9BD9F, 0x6E6C2EE9, 0x7B793BF7, 0x00000000, 0xFFFFFFFF):
        enc = feistel_encrypt(sample, key)
        assert enc != sample
        assert feistel_decrypt(enc, key) == sample

    with pytest.raises(ValueError):
        feistel_encrypt(b"\x01\x02\x03", key_1me3b)


@pytest.mark.parametrize(
    ("msg", "expected_hex"),
    [
        (b"", "9c1185a5c5e9fc54612808977ee8f548b2258d31"),
        (b"a", "0bdc9d2d256b3ee9daae347be6f4dc835a467ffe"),
        (b"abc", "8eb208f7e05d987a9b044a8e98c6b087f15a0bfc"),
        (b"message digest", "5d0689ef49d2fae572b881b123a85ffa21595f36"),
        (b"abcdefghijklmnopqrstuvwxyz", "f71c27109c692c1b56bbdceb5b9d2865b3708dbc"),
        (
            b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
            "b0e20b6e3116640286ed3a87a5713079b21f5189",
        ),
    ],
)
def test_ripemd160_rfc_vectors(msg: bytes, expected_hex: str) -> None:
    assert ripemd160(msg).hex() == expected_hex


def test_ram_kernel_image_build_verify_and_tamper() -> None:
    body = bytearray(0x200)
    entry = RAM_KERNEL_BASE + 0x100
    struct.pack_into(">I", body, RAM_KERNEL_ENTRY_VECTOR_OFFSET, entry)
    body[0x100:0x104] = b"\x00\x0b\x00\x09"  # rts; nop
    img = build_ram_kernel_image(body)
    assert len(img) == 0x200 + 20
    assert struct.unpack_from(">I", img, 0)[0] == 0x200
    ok, parsed_entry = verify_ram_kernel_image(img)
    assert ok is True
    assert parsed_entry == entry

    # Corrupt one byte -> verification fails.
    bad = bytearray(img)
    bad[0x102] ^= 0x80
    assert verify_ram_kernel_image(bytes(bad))[0] is False

    # Oversized image rejected.
    with pytest.raises(ValueError):
        build_ram_kernel_image(bytes(RAM_KERNEL_MAX_SIZE))


@pytest.mark.parametrize(
    ("rom_path", "expected_size", "expected_key32"),
    [
        (JK08A_STOCK, 0x100000, 0xCA908466),
        (ME3B_STOCK, 0x180000, 0x04C9BD9F),
    ],
)
def test_real_stock_rom_low_rom_invariants(
    rom_path: Path, expected_size: int, expected_key32: int
) -> None:
    if not rom_path.is_file():
        pytest.skip(f"stock ROM not present: {rom_path}")
    rom = rom_path.read_bytes()
    assert len(rom) == expected_size
    assert has_valid_tail_magic(rom) is True
    rep = verify_dual_sum16(rom)
    assert rep.ok is True
    assert rep.status_byte == 0x02
    key32, a_val, c_fa, c_ners = extract_rom_security_params(rom)
    assert key32 == expected_key32
    assert a_val == 0xFFFF
    assert c_fa == 0xFFFF
    assert c_ners == 0xFFFF
    assert has_valid_boot_header_flags(rom) is True


def test_extract_ners_slot_c_stops_at_first_ffff() -> None:
    rom = bytearray(b"\xff" * 0x7000)
    # 0x6280 unprogrammed (0xFFFF), 0x6300 programmed -> silicon 0x00002A34 stops at 0x6280!
    struct.pack_into(">H", rom, 0x6300, 0x1234)
    assert extract_ners_slot_c(rom) == 0xFFFF
    # 0x6280 programmed, 0x6300 programmed, 0x6380 unprogrammed -> returns 0x6300.
    struct.pack_into(">H", rom, 0x6280, 0x1111)
    assert extract_ners_slot_c(rom) == 0x1234
    # All three programmed -> returns 0x6380.
    struct.pack_into(">H", rom, 0x6380, 0x5678)
    assert extract_ners_slot_c(rom) == 0x5678
