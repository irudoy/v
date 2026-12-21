"""Bind event timing, unsigned wrap correction, and holdoff to stock bytes."""

import re

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x28AF8,
        "9123d6138461c8208b1dd612846420088903d511e2ffa011152ad6109016046e601234028d01340874ffd60d44094409d50960604401154acb202600d6079005006e000b2102000b0009",
    ),
    (0x28B42, "84cc05d0"),
    (0x28B48, "ffff24c8ffff25fbffff11d4ffff128cffff2465"),
    (0x20908, "d28a420b0009"),
    (0x20B34, "00028af8"),
    (0x2093E, "d5816253720735228d0c6653626022288903626072ff622c262076016253720736228bf3"),
    (0x20B44, "ffff25fb"),
    (0x2C92E, "d6a40124e0018064"),
    (0x2CBC0, "ffff25fb"),
    (0x2966A, "88078b01a09e0009"),
    (0x29838, "d239420b0009"),
    (0x29920, "000208f8"),
)
FORMULA = "ffff11fc = uint32(ffff185c - ffff84cc) >> 5; ffff84cc = ffff185c"


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert int.from_bytes(data[0x28B42:0x28B44], "big", signed=True) & 0xFFFFFFFF == 0xFFFF84CC
    assert word(0x28B48, 4) + 1 == 0xFFFF24C9
    assert word(0x28B4C, 4) + 4 == 0xFFFF25FF
    assert word(0x28B50, 4) + 0x28 == 0xFFFF11FC
    assert word(0x28B54, 4) + word(0x28B44) == 0xFFFF185C
    assert word(0x28B58, 4) == 0xFFFF2465
    assert word(0x28AFE) == 0xC820
    assert instruction(0x28B00).target == 0x28B3E
    assert word(0x28B06) == 0x2008
    assert instruction(0x28B08).target == 0x28B12
    assert instruction(0x28B0C).value == ("const", 0xFFFFFFFF)
    assert instruction(0x28B0E).target == 0x28B34
    assert instruction(0x28B10).access == sh2.Access(5, 0x28, 4, "store")
    assert word(0x28B1A) == 0x3402  # cmp/hs r0,r4
    assert instruction(0x28B1C).target == 0x28B22
    assert word(0x28B1E) == 0x3408  # sub r0,r4 in the delay slot
    assert instruction(0x28B20).value == ("addi", -1)
    assert [instruction(address).value for address in (0x28B24, 0x28B26, 0x28B2C)] == [
        ("shr", 2),
        ("shr", 2),
        ("shr", 1),
    ]
    assert instruction(0x28B2E).access == sh2.Access(5, 0x28, 4, "store")
    assert word(0x28B30) == 0xCB20
    assert instruction(0x28B3C).access == sh2.Access(1, 0, 4, "store")
    assert instruction(0x2090A).flow == "call" and word(0x20B34, 4) == 0x28AF8
    assert instruction(0x2093E).value == ("pool", 0x20B44, 4)
    assert word(0x20B44, 4) == 0xFFFF25FB
    assert instruction(0x20942).value == ("addi", 7)
    assert instruction(0x2094E).target == 0x20958
    assert instruction(0x20952).value == ("addi", -1)
    assert instruction(0x20960).target == 0x2094A
    assert instruction(0x2C92E).value == ("pool", 0x2CBC0, 4)
    assert word(0x2CBC0, 4) + 4 == 0xFFFF25FF
    assert instruction(0x2C932).value == ("const", 1)
    assert instruction(0x2C934).access == sh2.Access(6, 4, 1, "store")
    assert instruction(0x2966E).target == 0x297AE
    assert instruction(0x2983A).flow == "call" and word(0x29920, 4) == 0x208F8


def test_event_interval_modes_wrap_holdoff_and_calls_match_stock():
    verify_conditions(derive.image_bytes(repo.layout("7mfk")))
