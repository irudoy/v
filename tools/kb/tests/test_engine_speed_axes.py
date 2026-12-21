"""Bind RPM row arguments, axis element widths, and fraction scaling to stock."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x26984,
        "6343014d611d3510891635168b103340891235184528304c61018501611d600d4f22d2063018420b61534f26000b650374fe441189e5e400000be500",
    ),
    (
        0x269C4,
        "6343014c611c4108315089183156891233408914351845286343330c61308431611c600c4f22d20730184008420b61534f26000b650374ff441189e2e400000be500",
    ),
    (0x26C78, "200889462f26e20000194124" + "32044124" * 32 + "62f6000b6013000be000"),
    (0x269C0, "00026c78"),
    (0x26A08, "00026c78"),
    (0x11CF0, "08101820283840485860687880848c94"),
    (0x11ECE, "080c1018202830384048586878808894"),
    (0x14B4A, "0080010001800200028003000380040004800500058006000680078008800980"),
    (0x2CC8C, "d39f80f3e0200e3dd49ed59fd69fd2a0420b67ed"),
    (0x2CF0C, "ffff11d40000a29a00011cf000011d4c000261f0"),
    (0x3C092, "d96d6073"),
    (0x3C248, "ffff11d4"),
    (0x3C0C4, "e02065200c9d625c02676ccd"),
    (0x3C284, "e05cd43d00ac67c3d53cd63dd23d420b80f3"),
    (0x3C37C, "0000a29a00011cf000011d4c000261f0"),
    (
        0x495E4,
        "d82060a0d43280f3e020028ddc31de32672ddd3265c34d0b66e3c97fd43080fc65c360a066e380f3e020028d4d0b672d",
    ),
    (0x49668, "ffff119c"),
    (0x496B4, "00009a1a00011ece00011ebe0002623000009b1a"),
    (0x4E1D2, "d09f401e"),
    (0x4E450, "00011ebe"),
    (0x4E290, "db77622cd47ae010d3760f24602e80f3e020051202bd75100612672d430b1f33"),
    (0x4E304, "db5a60a0d45d80f3e020051202bd75100612d357672d430b1f33"),
    (0x4E470, "ffff119c00026230ffff128cffff102c0000991a"),
    (0x6597E, "d7480d25602381f1857dd454d555d255420b670d"),
    (0x65AA0, "ffff119c"),
    (0x65ADC, "00010b8e00014b4a000262a8"),
    (0x261F0, "4f222f46677d60536573d70c470be40f"),
    (0x2622C, "000269c4"),
    (0x26230, "4f222f46677d60536573d70c470be40f"),
    (0x2626C, "000269c4"),
    (0x262A8, "4f222f46677d60536573d70a470be41e"),
    (0x262DC, "00026984"),
)


def verify_arguments(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert instruction(0x26986).access == sh2.Access(4, 0, 2, "load", indexed=True)
    assert instruction(0x26988).value == ("extu", 16, 1)
    assert instruction(0x269C6).access == sh2.Access(4, 0, 1, "load", indexed=True)
    assert instruction(0x269C8).value == ("extu", 8, 1)
    assert instruction(0x269CA).value == instruction(0x269EE).value == ("shl", 2)
    assert instruction(0x269B4).value == ("addi", -2)
    assert instruction(0x269FA).value == ("addi", -1)
    for address, pool, last_offset, core in (
        (0x261F0, 0x2622C, 15, 0x269C4),
        (0x26230, 0x2626C, 15, 0x269C4),
        (0x262A8, 0x262DC, 30, 0x26984),
    ):
        assert instruction(address + 4).value == ("extu", 16, 7)
        assert instruction(address + 6).value == ("copy", 5)
        assert instruction(address + 8).value == ("copy", 7)
        assert word(pool, 4) == core
        assert instruction(address + 12).flow == "call"
        assert instruction(address + 14).value == ("const", last_offset)
    assert word(0x2CF0C, 4) + 0x20 == word(0x3C248, 4) + 0x20 == 0xFFFF11F4
    assert instruction(0x2CC92).access == sh2.Access(3, 0, 2, "load", indexed=True)
    assert instruction(0x2CC9C).flow == "call"
    assert instruction(0x2CC9E).value == ("extu", 16, 14)
    assert instruction(0x3C0C8).access == sh2.Access(9, 0, 2, "load", indexed=True)
    assert instruction(0x3C0CE).value == ("extu", 16, 12)
    assert instruction(0x3C28A).value == ("copy", 12)
    assert word(0x2CF14, 4) == word(0x3C380, 4) == 0x11CF0
    assert word(0x2CF1C, 4) == word(0x3C388, 4) == 0x261F0
    assert word(0x49668, 4) + 0x20 == 0xFFFF11BC
    assert (
        instruction(0x495EE).access
        == instruction(0x4960E).access
        == sh2.Access(8, 0, 2, "load", indexed=True)
    )
    assert instruction(0x495F4).value == instruction(0x49612).value == ("extu", 16, 2)
    assert word(0x496B8, 4) == 0x11ECE and word(0x496C0, 4) == 0x26230
    assert instruction(0x4E1D2).value == ("pool", 0x4E450, 4)
    assert word(0x4E450, 4) + 0x10 == 0x11ECE
    assert word(0x4E470, 4) + 0x20 == 0xFFFF11BC
    assert word(0x4E474, 4) == 0x26230 and word(0x4E480, 4) == 0x991A
    assert (
        instruction(0x4E2A4).access
        == instruction(0x4E310).access
        == sh2.Access(11, 0, 2, "load", indexed=True)
    )
    assert instruction(0x4E2AA).value == instruction(0x4E318).value == ("extu", 16, 2)
    assert instruction(0x4E2AC).flow == instruction(0x4E31A).flow == "call"
    assert word(0x65AA0, 4) + 0x1A == 0xFFFF11B6
    assert instruction(0x65986).access == sh2.Access(7, 0x1A, 2, "load")
    assert instruction(0x65990).value == ("extu", 16, 0)
    assert word(0x65AE0, 4) == 0x14B4A and word(0x65AE4, 4) == 0x262A8


def test_rpm_axis_arguments_widths_and_fraction_scaling_match_stock():
    verify_arguments(derive.image_bytes(repo.layout("7mfk")))
