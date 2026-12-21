"""Bind the RPM override conditions to the registered 7mfk stock image."""

import pytest

from kb import derive, repo


WORDS = {
    0x3DEF0: 0xD093,  # GBR base from the literal pool.
    0x3DEF2: 0x401E,
    0x3DEF6: 0xD693,
    0x3DEF8: 0x6060,
    0x3DEFA: 0xC820,
    0x3DEFC: 0x8B0F,  # Bit 5 set selects zero.
    0x3DEFE: 0xD692,
    0x3DF00: 0x8461,
    0x3DF02: 0xC820,
    0x3DF04: 0x8902,  # Bit 5 clear selects conversion.
    0x3DF06: 0xC570,
    0x3DF08: 0xA00A,
    0x3DF0A: 0x2F02,
    0x3DF0C: 0xD68F,
    0x3DF0E: 0x9083,
    0x3DF10: 0xD18F,
    0x3DF12: 0x026D,
    0x3DF14: 0xD68F,
    0x3DF16: 0x460B,
    0x3DF18: 0x602D,
    0x3DF1A: 0xA001,
    0x3DF1C: 0x0009,
    0x3DF1E: 0xE000,
    0x3DF20: 0xC11B,
}
POOLS = {
    0x3E140: 0xFFFF1114,
    0x3E144: 0xFFFF417F,
    0x3E148: 0xFFFF24C8,
    0x3E14C: 0xFFFF1FF4,
    0x3E150: 0x0000A2C2,
    0x3E154: 0x00021BBC,
}


def verify_words(data):
    for address, word in WORDS.items():
        assert int.from_bytes(data[address : address + 2], "big") == word, f"{address:08x}"
    for address, pointer in POOLS.items():
        assert int.from_bytes(data[address : address + 4], "big") == pointer, f"{address:08x}"
    assert int.from_bytes(data[0x3E018:0x3E01A], "big") == 0x02C8
    assert 0xFFFF1114 + 0x36 == 0xFFFF114A
    assert 0xFFFF1114 + 0xE0 == 0xFFFF11F4
    assert 0xFFFF1FF4 + 0x02C8 == 0xFFFF22BC
    assert 0x3DEFC + 4 + 2 * (WORDS[0x3DEFC] & 0xFF) == 0x3DF1E
    assert 0x3DF04 + 4 + 2 * (WORDS[0x3DF04] & 0xFF) == 0x3DF0C


def test_rpm_override_masks_branches_and_operands_match_stock():
    verify_words(derive.image_bytes(repo.layout("7mfk")))
