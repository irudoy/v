"""Bind the OSBR1 word capture and first-sample interval to stock bytes."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (0x28f16, "907ad648058d85bb64039075084590740c9d8461c8408d056603906f34586d43a0070945906aedffd23f09d56063cb4080219062966309d5"),
    (0x28f0e, "9b7d"),
    (0x2900c, "f44002fe02c602a084e8"),
    (0x2903c, "ffff24c0"),
    (0x28ed0, "d9548566da54"),
    (0x28f06, "d846"),
    (0x29020, "ffff128cffff1ff4ffff24c80002a294"),
    (0x28ee8, "092684a1c8408902d34e432b0009"),
)
CAPTURE = 'prev = ffff158a; ffff158a = fffff456'
PERIOD = 'ffff22ba = uint16(ffff158a - prev)'


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address:address + len(expected)] == expected, f'{address:08x}'

    def word(address, size=2):
        return int.from_bytes(data[address:address + size], 'big')

    def instruction(address):
        return sh2.decode(word(address), address)

    mmio_base = int.from_bytes(data[0x2900c:0x2900e], 'big', signed=True) & 0xffffffff
    assert mmio_base == 0xfffff440 and mmio_base + 0x16 == 0xfffff456
    assert mmio_base + 0x16 != 0xfffff434
    assert instruction(0x28f0e).value == ('pool', 0x2900c, 2)
    assert word(0x29020, 4) + word(0x2900e) == 0xffff158a
    assert word(0x29024, 4) + word(0x29010) == 0xffff22ba
    assert word(0x29024, 4) + word(0x29012) == 0xffff2294
    assert word(0x2903c, 4) + 1 == 0xffff24c1
    assert word(0x29028, 4) + 1 == 0xffff24c9
    assert word(0x2902c, 4) == 0x2a294
    assert word(0x28eec) == 0xc840
    assert instruction(0x28eee).target == 0x28ef6
    assert instruction(0x28f18).value == instruction(0x28f3e).value == ('pool', 0x2903c, 4)
    assert instruction(0x28f1a).access == sh2.Access(8, 0, 2, 'load', indexed=True)
    assert instruction(0x28f1c).access == sh2.Access(11, 0x16, 2, 'load')
    assert instruction(0x28f1e).value == ('copy', 0)
    assert instruction(0x28f22).access == sh2.Access(8, 0, 2, 'store', indexed=True)
    assert instruction(0x28f26).access == sh2.Access(9, 0, 2, 'load', indexed=True)
    assert instruction(0x28f28).access == sh2.Access(6, 1, 1, 'load')
    assert word(0x28f2a) == 0xc840
    assert instruction(0x28f2c).target == 0x28f3a and instruction(0x28f2c).delayed
    assert instruction(0x28f2e).value == ('copy', 0)
    assert instruction(0x28f32).value == ('sub', 5)
    assert instruction(0x28f34).value == ('copy', 4)
    assert instruction(0x28f36).target == 0x28f48 and instruction(0x28f36).delayed
    assert instruction(0x28f38).access == instruction(0x28f40).access == sh2.Access(
        9, 0, 2, 'store', indexed=True)
    assert instruction(0x28f3c).value == ('const', 0xffffffff)
    assert instruction(0x28f42).value == ('copy', 6)
    assert word(0x28f44) == 0xcb40
    assert instruction(0x28f46).access == sh2.Access(2, 1, 1, 'store')
    assert instruction(0x28f4c).access == sh2.Access(9, 0, 2, 'store', indexed=True)


def test_osbr1_word_capture_first_sample_and_interval_match_stock():
    verify_conditions(derive.image_bytes(repo.layout('7mfk')))
