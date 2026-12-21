"""Bind both MAF ADC word inputs, unsigned shifts, and word stores to stock."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x28098,
        "e4f8d5d244188542600d40094009400981558543600d40094009400981548544d5cb620d420942094209e02e0525e026024de030622d420942094209000b0525",
    ),
    (0x283E4, "ffff362cffff1d34"),
)


def verify_adc(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert instruction(0x28098).value == ("const", 0xFFFFFFF8)
    assert instruction(0x2809C).value == ("shl", 8)
    assert (0xFFFFFFF8 << 8) & 0xFFFFFFFF == 0xFFFFF800
    assert instruction(0x280B6).access == sh2.Access(4, 8, 2, "load")
    assert instruction(0x280BA).value == ("extu", 16, 0)
    assert instruction(0x280C6).value == ("const", 0x26)
    assert instruction(0x280C8).access == sh2.Access(4, 0, 2, "load", indexed=True)
    assert instruction(0x280CC).value == ("extu", 16, 2)
    for address in (0x280BC, 0x280BE, 0x280C0, 0x280CE, 0x280D0, 0x280D2):
        assert instruction(address).value == ("shr", 2)
    assert instruction(0x280B8).value == ("pool", 0x283E8, 4)
    assert word(0x283E8, 4) + 0x2E == 0xFFFF1D62
    assert word(0x283E8, 4) + 0x30 == 0xFFFF1D64
    assert instruction(0x280C2).value == ("const", 0x2E)
    assert instruction(0x280CA).value == ("const", 0x30)
    assert (
        instruction(0x280C4).access
        == instruction(0x280D6).access
        == sh2.Access(5, 0, 2, "store", indexed=True)
    )
    assert instruction(0x280D4).flow == "return" and instruction(0x280D4).delayed


def test_maf_adc_unsigned_word_sources_and_shifts_match_stock():
    verify_adc(derive.image_bytes(repo.layout("7mfk")))
