"""Bind the primary RPM division, saturation, and zero paths to stock bytes."""

import re

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (0x38272, "4f22d63e6060c8208b0bd63dd23ed13e420b506ae6ff666d30668f036203a0016263e200d53a4f26000b2521"),
    (0x38370, "ffff417fffff11d400021ce001e84800ffff1196"),
    (0x21ce0, "2f2620088941620d3020"),
    (0x21d6a, "d117d2172122e000000b62f6"),
    (0x21dc8, "ffff98180000044e"),
)
FORMULA = 'ffff1196 = min(65535, floor(32000000 / ffff11fc))'


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address:address + len(expected)] == expected, f'{address:08x}'

    def word(address, size=2):
        return int.from_bytes(data[address:address + size], 'big')

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x38370, 4) == 0xffff417f
    assert word(0x38374, 4) + 0x28 == 0xffff11fc
    assert word(0x38378, 4) == 0x21ce0
    assert word(0x3837c, 4) == 32000000
    assert word(0x38380, 4) == 0xffff1196
    assert word(0x38278) == 0xc820  # tst #0x20,r0
    assert instruction(0x3827a).target == 0x38294
    assert instruction(0x38282).flow == 'call'
    assert instruction(0x38284).access == sh2.Access(6, 0x28, 4, 'load')
    assert instruction(0x38288).value == ('extu', 16, 6)
    assert word(0x3828a) == 0x3066  # cmp/hi r6,r0
    assert instruction(0x3828c).target == 0x38296
    assert instruction(0x38290).target == 0x38296
    assert instruction(0x38292).value == ('copy', 6)
    assert instruction(0x38294).value == ('const', 0)
    assert instruction(0x3829c).access == sh2.Access(5, 0, 2, 'store')
    assert word(0x21ce2) == 0x2008  # tst r0,r0
    assert instruction(0x21ce4).target == 0x21d6a
    assert instruction(0x21d6a).value == ('pool', 0x21dc8, 4)
    assert instruction(0x21d6c).value == ('pool', 0x21dcc, 4)
    assert instruction(0x21d6e).access == sh2.Access(1, 0, 4, 'store')
    assert instruction(0x21d70).value == ('const', 0)


def test_rpm_division_modes_zero_and_saturation_match_stock():
    verify_conditions(derive.image_bytes(repo.layout('7mfk')))
