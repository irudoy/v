"""Bind the cached BFS context, unsigned divider, byte cap, and publication."""

import pytest

from kb import compile, derive, repo, sh2
from tools.kb.tests.stock_corruption import slice_byte_ids, slice_byte_samples
from kb.model import SymbolKey


SLICES = (
    (0x9534, bytes.fromhex("6a5a")),
    (
        0x21CE0,
        bytes.fromhex(
            "2f2620088941620d30208b440019401830168b0b"
            + "3104" * 8
            + "412462f6000b601c2f36631d40184129"
            + "3104" * 16
            + "621d212a322e4228313c"
            + "3104" * 16
            + "4124601d302c63f6000b62f6d117d2172122e000000b62f60019621d422841294224"
            + "31044224" * 16
            + "6023000b62f6"
        ),
    ),
    (0x21DC8, bytes.fromhex("ffff98180000044e")),
    (0x3BC76, bytes.fromhex("d95e")),
    (
        0x3BCBE,
        bytes.fromhex(
            "8591650d3652890236c08b007601606381a2606dd34f401980a2c501660d853d640d44083462890360d3d245a003cb8060d3c97fd243d64280238463c8800029d640ca01640c8464c8800029ca01660c34608904d63bd43a8465cb208045"
        ),
    ),
    (
        0x3BD1C,
        bytes.fromhex(
            "d63d6153410841086261410841004b0b602de6ff666c3066890ed62ed53685616651610dd2354108410841084100656d420b6053a0016203e2ff6623d22d2260"
        ),
    ),
    (0x3BDF0, bytes.fromhex("ffff1024")),
    (0x3BE10, bytes.fromhex("ffff10480000953400021ce0")),
)


def verify_normalization(data):
    for address, expected in SLICES:
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x9534) == 27226
    assert instruction(0x3BC76).value == ("pool", 0x3BDF0, 4)
    assert instruction(0x3BC76).dest == 9 and word(0x3BDF0, 4) + 2 == 0xFFFF1026
    assert instruction(0x3BCBE).access == sh2.Access(9, 2, 2, "load")
    assert instruction(0x3BCC0).dest == 5 and instruction(0x3BCC0).value == ("extu", 16, 0)
    for address in range(0x3BCC2, 0x3BD1C, 2):
        assert 5 not in instruction(address).writes
        assert instruction(address).flow != "call"
    assert instruction(0x3BD1C).value == ("pool", 0x3BE14, 4)
    assert word(0x3BE14, 4) == 0x9534
    assert instruction(0x3BD1E).value == ("copy", 5)
    for address in (0x3BD20, 0x3BD22, 0x3BD26):
        assert instruction(address).value == ("shl", 2)
    assert instruction(0x3BD28).value == ("shl", 1)
    assert instruction(0x3BD24).access == sh2.Access(6, 0, 2, "load")
    assert word(0x3BD2A) == 0x4B0B and instruction(0x3BD2A).delayed
    assert instruction(0x3BD2C).value == ("extu", 16, 2)
    assert instruction(0x3BD2E).value == ("const", 0xFFFFFFFF)
    assert instruction(0x3BD30).value == ("extu", 8, 6)
    assert word(0x3BD32) == 0x3066
    assert instruction(0x3BD34).target == 0x3BD54
    assert instruction(0x3BD36).value == ("pool", 0x3BDF0, 4)
    assert instruction(0x3BD3A).access == sh2.Access(6, 2, 2, "load")
    assert instruction(0x3BD3C).access == sh2.Access(5, 0, 2, "load")
    assert instruction(0x3BD3E).value == ("extu", 16, 0)
    assert instruction(0x3BD40).value == ("pool", 0x3BE18, 4)
    assert word(0x3BE18, 4) == 0x21CE0
    for address in (0x3BD42, 0x3BD44, 0x3BD46):
        assert instruction(address).value == ("shl", 2)
    assert instruction(0x3BD48).value == ("shl", 1)
    assert instruction(0x3BD4A).value == ("extu", 16, 6)
    assert word(0x3BD4C) == 0x420B and instruction(0x3BD4C).delayed
    assert instruction(0x3BD4E).value == ("copy", 5)
    assert instruction(0x3BD50).target == 0x3BD56 and instruction(0x3BD50).delayed
    assert instruction(0x3BD52).value == ("copy", 0)
    assert instruction(0x3BD54).value == ("const", 0xFFFFFFFF)
    assert instruction(0x3BD58).value == ("pool", 0x3BE10, 4)
    assert word(0x3BE10, 4) == 0xFFFF1048
    assert instruction(0x3BD5A).access == sh2.Access(2, 0, 1, "store")
    assert word(0x21DC8, 4) == 0xFFFF9818 and word(0x21DCC, 4) == 0x44E


def test_normalized_bfs_cached_word_division_byte_cap_and_store_match_stock():
    verify_normalization(derive.image_bytes(repo.layout("7mfk")))
