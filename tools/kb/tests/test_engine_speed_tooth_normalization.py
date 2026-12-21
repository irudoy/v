"""Bind tooth normalization, sync selection, and fallback word width to stock."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x2911C,
        "84f42008891c9013008c88088b1896136ddd901206d7021a42290925900e079d900d677d0677021a4229a00f0925",
    ),
    (0x2915C, "905709d59056079d90550975"),
    (0x2914A, "84fb0126012706e084e8555502a202c602c8"),
    (0x2920E, "02a202c602c8"),
    (0x28ED0, "d9548566da54"),
    (0x28EE8, "092684a1c8408902d34e432b0009"),
    (0x28F06, "d846"),
    (0x29020, "ffff128cffff1ff4ffff24c80002a294"),
    (0x29060, "84e6c98080f4"),
    (0x28FEA, "9e18400896110844e400900f084484e6cb8080e6"),
    (0x2901E, "84fb"),
    (0x2B7A0, "da34"),
    (
        0x2B7A4,
        "905805ac655c6253720132c78b01a002e2ff75016253904d3678666d65230a2446089048460846000b75346890444409440902ae655c44011a24e20235238d020a46a258000950a688ff8967",
    ),
    (0x2B858, "02b8"),
    (0x2B8C0, "964d6eec954c6060cb802600"),
    (0x2B95E, "8501"),
    (0x2B800, "dc1d6163902b52cad41c0a66e00c2f22440b1c6a62039023d5190a2590210a25"),
    (0x2B85E, "02e002c802c6"),
    (0x2B874, "ffff1ff4ffff11d400021ce0ffff2465"),
    (0x21CE0, "2f2620088941620d3020"),
    (0x21DC8, "ffff98180000044e"),
)


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x29020, 4) + word(0x2914C) == 0xFFFF13B2
    assert word(0x29024, 4) + word(0x29158) == 0xFFFF22BA
    assert word(0x29024, 4) + word(0x2915A) == 0xFFFF22BC
    assert word(0x29028, 4) + 1 == 0xFFFF24C9
    assert word(0x2902C, 4) == 0x2A294
    assert word(0x28EEC) == 0xC840 and instruction(0x28EEE).target == 0x28EF6
    assert (
        int.from_bytes(data[0x2914A:0x2914C], "big", signed=True) & 0xFFFFFFFF
    ) + 6 == 0xFFFF8501
    assert word(0x29062) == 0xC980
    assert instruction(0x29064).access == sh2.Access(15, 4, 1, "store")
    assert int.from_bytes(data[0x2901E:0x29020], "big", signed=True) + 6 == -0x7AFF
    assert word(0x28FFA) == word(0x2B8C8) == 0xCB80
    assert instruction(0x28FFC).access == sh2.Access(14, 6, 1, "store")
    assert int.from_bytes(data[0x2B95E:0x2B960], "big", signed=True) & 0xFFFFFFFF == 0xFFFF8501
    assert instruction(0x2B8CA).access == sh2.Access(6, 0, 1, "store")
    assert instruction(0x2911C).access == sh2.Access(15, 4, 1, "load")
    assert instruction(0x29120).target == instruction(0x29128).target == 0x2915C
    assert word(0x29126) == 0x8808
    assert word(0x29154) == 21845
    assert instruction(0x2912C).value == ("extu", 16, 13)
    assert instruction(0x2913E).value == ("extu", 16, 7)
    assert word(0x29130) == 0x06D7 and word(0x29140) == 0x0677
    assert instruction(0x29134).value == instruction(0x29144).value == ("shr", 16)
    assert instruction(0x29146).delayed and instruction(0x29146).target == 0x29168
    assert instruction(0x29148).access == sh2.Access(9, 0, 2, "store", indexed=True)
    assert instruction(0x29166).access == sh2.Access(9, 0, 2, "store", indexed=True)
    assert word(0x2B874, 4) == word(0x29024, 4)
    assert word(0x2B874, 4) + word(0x2B858) == 0xFFFF22AC
    assert instruction(0x2B7A6).access == sh2.Access(10, 0, 1, "load", indexed=True)
    assert instruction(0x2B7BA).value == ("pool", 0x2B858, 2)
    assert instruction(0x2B7C2).access == sh2.Access(10, 0, 1, "store", indexed=True)
    assert word(0x2B7DE) == 0xE202 and word(0x2B7E0) == 0x3523
    assert instruction(0x2B7E2).target == 0x2B7EA and instruction(0x2B7E2).delayed
    assert instruction(0x2B7E6).target == 0x2BC9A
    assert word(0x2B874, 4) + 0x18 == 0xFFFF200C
    assert instruction(0x2B7EA).access == sh2.Access(10, 0x18, 4, "load")
    assert word(0x2B7EC) == 0x88FF and instruction(0x2B7EE).target == 0x2B8C0
    assert word(0x2B878, 4) + 0x28 == 0xFFFF11FC
    assert word(0x2B874, 4) + word(0x2B85E) == 0xFFFF22D4
    assert word(0x2B874, 4) + word(0x2B860) == 0xFFFF22BC
    assert word(0x2B874, 4) + word(0x2B862) == 0xFFFF22BA
    assert instruction(0x2B802).value == ("copy", 6)
    assert instruction(0x2B80C).value == ("const", 12)
    assert instruction(0x2B810).flow == "call" and instruction(0x2B810).delayed
    assert word(0x2B87C, 4) == 0x21CE0
    assert instruction(0x2B812).access == sh2.Access(12, 0x28, 4, "store")
    assert (
        instruction(0x2B81A).access
        == instruction(0x2B81E).access
        == sh2.Access(10, 0, 2, "store", indexed=True)
    )


def test_tooth_normalization_sync_multiplier_and_fallback_match_stock():
    verify_conditions(derive.image_bytes(repo.layout("7mfk")))
