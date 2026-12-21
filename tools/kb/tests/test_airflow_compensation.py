"""Bind bank initialization, prior-word compensation, and word wrap to stock."""

import pytest

from kb import compile, derive, repo, sh2
from tools.kb.tests.stock_corruption import slice_word_ids, slice_word_samples
from kb.model import SymbolKey


SLICES = (
    (0x9586, "014f"),
    (0x958C, "0050"),
    (
        0x3AE8A,
        "2fc62fd62fe64f224f124f13d098401e7ffcd297654cc40e6d534d007204670c60d3062d6253720127288f082f61d2917501275b722c02656073a035c00ede8d60d3d48d62e3722c072d8543e4ff677d6c0d627332cc644d32478b01a0046743d3868533660d376c27788b01a016e5ff0412d381743060534008054e6073673162534229677d0727655d041a0757021a4229342cd27a420b6143650366f17e2c60d3666d36580e657f044f174f164f266ef66df6000b6cf6",
    ),
    (0x3B0F8, "ffff3968ffff1018ffff1e1c0000958600021ce0"),
    (
        0x21CE0,
        "2f2620088941620d30208b440019401830168b0b"
        + "3104" * 8
        + "412462f6000b601c2f36631d40184129"
        + "3104" * 16
        + "621d212a322e4228313c"
        + "3104" * 16
        + "4124601d302c63f6000b62f6d117d2172122e000000b62f6"
        + "0019621d422841294224"
        + "31044224" * 16
        + "6023000b62f6",
    ),
    (0x21DC8, "ffff98180000044e"),
)


def verify_compensation(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert instruction(0x3AE96).value == ("pool", 0x3B0F8, 4)
    assert instruction(0x3AE98).gbr == ("copy", 0)
    assert instruction(0x3AE9E).value == ("extu", 8, 4)
    assert word(0x3B0F8, 4) + 0xE == 0xFFFF3976
    assert instruction(0x3AEA0).access == sh2.Access("gbr", 0xE, 1, "load")
    assert instruction(0x3AEA4).value == ("shl", 1)
    assert word(0x3B0FC, 4) + 4 == 0xFFFF101C
    assert word(0x3B0FC, 4) + 6 == 0xFFFF101E
    assert instruction(0x3AEAC).access == sh2.Access(2, 0, 2, "load", indexed=True)
    assert instruction(0x3AEB0).value == ("addi", 1)
    assert word(0x3AEB2) == 0x2728  # TST R2,R7 tests mask bank+1, not a bit number.
    assert instruction(0x3AEB4).target == 0x3AEC8 and instruction(0x3AEB4).delayed
    assert instruction(0x3AEB6).access == sh2.Access(15, 0, 2, "store")
    assert instruction(0x3AEBA).value == ("addi", 1)
    assert word(0x3AEBC) == 0x275B  # OR R5,R7 preserves the other flag bits.
    assert instruction(0x3AEC0).access == sh2.Access(2, 0, 2, "store", indexed=True)
    assert instruction(0x3AEC4).target == 0x3AF32 and instruction(0x3AEC4).delayed
    assert instruction(0x3AEC6).access == sh2.Access("gbr", 0xE, 1, "store")
    assert word(0x3B100, 4) + 0x2C == 0xFFFF1E48
    assert word(0x3B100, 4) + 0x2E == 0xFFFF1E4A
    assert instruction(0x3AED2).access == sh2.Access(2, 0, 2, "load", indexed=True)
    assert word(0x3B104, 4) == 0x9586
    assert instruction(0x3AED4).access == sh2.Access(4, 6, 2, "load")
    assert word(0x958C) == 80
    assert instruction(0x3AED8).value == ("extu", 16, 7)
    assert instruction(0x3AEDA).value == ("extu", 16, 0)
    assert instruction(0x3AEDE).value == ("add", 12)
    assert instruction(0x3AEE0).value == ("extu", 16, 4)
    assert word(0x3AEE2) == 0x3247 and instruction(0x3AEE4).target == 0x3AEEA
    assert instruction(0x3AEE8).value == ("copy", 4)
    assert word(0x3AEF2) == 0x2778 and instruction(0x3AEF4).target == 0x3AEFA
    assert instruction(0x3AEF6).target == 0x3AF26 and instruction(0x3AEF6).delayed
    assert instruction(0x3AEF8).value == ("const", 0xFFFFFFFF)
    assert word(0x3B0F8, 4) + 0x30 == 0xFFFF3998
    assert word(0x3B0F8, 4) + 0x34 == 0xFFFF399C
    assert instruction(0x3AF02).value == ("shl", 2)
    assert instruction(0x3AF04).access == sh2.Access(4, 0, 4, "load", indexed=True)
    assert word(0x9586) == 335
    assert instruction(0x3AF0C).value == ("shr", 16)
    assert instruction(0x3AF0E).value == ("extu", 16, 7)
    assert word(0x3AF10) == 0x0727 and word(0x3AF16) == 0x0757
    assert instruction(0x3AF12).value == ("extu", 16, 5)
    assert word(0x3AF14) == 0x041A and word(0x3AF18) == 0x021A
    assert instruction(0x3AF1A).value == ("shr", 16)
    assert instruction(0x3AF1C).value == ("add", 2)
    assert word(0x3B108, 4) == 0x21CE0
    assert instruction(0x3AF20).flow == "call" and instruction(0x3AF20).delayed
    assert instruction(0x3AF22).value == ("copy", 4)
    assert instruction(0x3AF2C).value == ("extu", 16, 6)
    assert word(0x3AF2E) == 0x3658
    assert instruction(0x3AF30).access == sh2.Access(14, 0, 2, "store", indexed=True)
    assert word(0x3AF34) == 0x4F17 and word(0x3AF36) == 0x4F16
    assert word(0x3AF38) == 0x4F26
    assert instruction(0x3AF3E).flow == "return" and instruction(0x3AF3E).delayed
    assert word(0x3AF40) == 0x6CF6
    assert instruction(0x21CE4).target == 0x21D6A
    assert word(0x21DC8, 4) == 0xFFFF9818 and word(0x21DCC, 4) == 0x44E


def test_maf_initialization_previous_word_numerator_and_wrap_match_stock():
    verify_compensation(derive.image_bytes(repo.layout("7mfk")))
