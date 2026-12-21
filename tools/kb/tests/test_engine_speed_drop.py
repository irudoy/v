"""Bind the RPM-drop branch conditions and recurrence to stock bytes."""

import re

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x3E1E2,
        "d07b401e7ff0d27a420b000920088b4ed6798464c8408b01a04de000c593d272660de036052d655d36538b2cc593e701d1724718660d647384113658620c61033428620cc5040267620d061a04274618021a362ce2ff4619622d36268911c593d166660d84113658620c0267640cc5043748660d6103021a07674218061a326c4219a0016023e000c100c5922f02c193c5911f01c192c5901f02c191c58fa0121f03024e024c024a024802c87a12d3526230602c4018d24cc100e036052d6053c193c192c191de4dc1906053c18f",
    ),
    (0x3E3CC, "ffff1114ffff1e5000025e4effff24b4000084a3"),
    (0x84A3, "ff40"),
)
FORMULA = "ffff1e50 = min(65535, 64*(ffff1f76 - ffff114a) + floor(192*ffff1e58/256))"


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x3E3D0, 4) == 0xFFFF1E50
    assert word(0x3E3CC, 4) + 0x36 == 0xFFFF114A
    assert word(0x3E3D8, 4) + 4 == 0xFFFF24B8
    assert instruction(0x3E1E8).value == ("pool", 0x3E3D4, 4)
    assert word(0x3E3D4, 4) == 0x25E4E
    assert instruction(0x3E1EA).flow == "call"
    assert word(0x3E1EE) == 0x2008  # tst r0,r0
    assert instruction(0x3E1F0).target == 0x3E290
    assert word(0x3E1F6) == 0xC840  # tst #0x40,r0
    assert instruction(0x3E1F8).target == 0x3E1FE
    assert instruction(0x3E1FA).target == 0x3E298
    assert instruction(0x3E1FC).value == ("const", 0)
    assert instruction(0x3E202).value == ("extu", 16, 0)
    assert instruction(0x3E208).value == ("extu", 16, 5)
    assert word(0x3E20A) == 0x3653  # cmp/ge r5,r6
    assert instruction(0x3E20C).target == 0x3E268
    assert instruction(0x3E268).value == ("const", 0)
    assert instruction(0x3E26A).access == sh2.Access("gbr", 0, 2, "store")
    assert instruction(0x3E23E).target == 0x3E264
    assert instruction(0x3E264).target == 0x3E26A
    assert instruction(0x3E290).value == ("pool", 0x3E3DC, 4)
    assert instruction(0x3E296).value == ("shl", 8)
    assert word(0x84A3, 1) == 255 and word(0x84A4, 1) == 64
    assert instruction(0x3E29A).access == sh2.Access("gbr", 0, 2, "store")


def test_rpm_drop_modes_rising_branch_and_operands_match_stock():
    verify_conditions(derive.image_bytes(repo.layout("7mfk")))
