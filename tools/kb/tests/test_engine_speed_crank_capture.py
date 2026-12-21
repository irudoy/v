"""Bind the OSBR1 word capture and first-sample interval to stock bytes."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x28F16,
        "907ad648058d85bb64039075084590740c9d8461c8408d056603906f34586d43a0070945906aedffd23f09d56063cb4080219062966309d5",
    ),
    (0x28F0E, "9b7d"),
    (0x2900C, "f44002fe02c602a084e8"),
    (0x2903C, "ffff24c0"),
    (0x28ED0, "d9548566da54"),
    (0x28F06, "d846"),
    (0x29020, "ffff128cffff1ff4ffff24c80002a294"),
    (0x28EE8, "092684a1c8408902d34e432b0009"),
)
CAPTURE = "prev = ffff158a; ffff158a = fffff456"
PERIOD = "ffff22ba = uint16(ffff158a - prev)"


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    mmio_base = int.from_bytes(data[0x2900C:0x2900E], "big", signed=True) & 0xFFFFFFFF
    assert mmio_base == 0xFFFFF440 and mmio_base + 0x16 == 0xFFFFF456
    assert mmio_base + 0x16 != 0xFFFFF434
    assert instruction(0x28F0E).value == ("pool", 0x2900C, 2)
    assert word(0x29020, 4) + word(0x2900E) == 0xFFFF158A
    assert word(0x29024, 4) + word(0x29010) == 0xFFFF22BA
    assert word(0x29024, 4) + word(0x29012) == 0xFFFF2294
    assert word(0x2903C, 4) + 1 == 0xFFFF24C1
    assert word(0x29028, 4) + 1 == 0xFFFF24C9
    assert word(0x2902C, 4) == 0x2A294
    assert word(0x28EEC) == 0xC840
    assert instruction(0x28EEE).target == 0x28EF6
    assert instruction(0x28F18).value == instruction(0x28F3E).value == ("pool", 0x2903C, 4)
    assert instruction(0x28F1A).access == sh2.Access(8, 0, 2, "load", indexed=True)
    assert instruction(0x28F1C).access == sh2.Access(11, 0x16, 2, "load")
    assert instruction(0x28F1E).value == ("copy", 0)
    assert instruction(0x28F22).access == sh2.Access(8, 0, 2, "store", indexed=True)
    assert instruction(0x28F26).access == sh2.Access(9, 0, 2, "load", indexed=True)
    assert instruction(0x28F28).access == sh2.Access(6, 1, 1, "load")
    assert word(0x28F2A) == 0xC840
    assert instruction(0x28F2C).target == 0x28F3A and instruction(0x28F2C).delayed
    assert instruction(0x28F2E).value == ("copy", 0)
    assert instruction(0x28F32).value == ("sub", 5)
    assert instruction(0x28F34).value == ("copy", 4)
    assert instruction(0x28F36).target == 0x28F48 and instruction(0x28F36).delayed
    assert (
        instruction(0x28F38).access
        == instruction(0x28F40).access
        == sh2.Access(9, 0, 2, "store", indexed=True)
    )
    assert instruction(0x28F3C).value == ("const", 0xFFFFFFFF)
    assert instruction(0x28F42).value == ("copy", 6)
    assert word(0x28F44) == 0xCB40
    assert instruction(0x28F46).access == sh2.Access(2, 1, 1, "store")
    assert instruction(0x28F4C).access == sh2.Access(9, 0, 2, "store", indexed=True)


def test_osbr1_word_capture_first_sample_and_interval_match_stock():
    verify_conditions(derive.image_bytes(repo.layout("7mfk")))
