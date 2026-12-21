"""Bind MAF bank selection, guard modes, arithmetic, and returns to stock."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (0x87F8, "8779"),
    (0x92BE, "8000"),
    (
        0x3C408,
        "2fd62fe64f227ffcd21ede1f420b6d4c4d0062e3722e60d3042d65f3d21b420b7e2e60d302ed9321622d32308b0263f173012f3165f1e6ff666d655d356789006653d21360d3720402657f044f266ef6000b6df6",
    ),
    (0x3C474, "03ff"),
    (0x3C48C, "00067188ffff1d34000671d8ffff1018"),
    (
        0x67188,
        "d60f8466620c6023c8088b16d70d9016d40d057d8441655d620c421835238b066240662c461835678901a006e255d607900562610725e2aa622c000b6023",
    ),
    (0x671C6, "0418ffff424cffff4558000087f8000092be"),
    (
        0x671D8,
        "4f12d624644d9044026d662d0647e6ff666d021a4219420942094209420132668b0062632521000b4f16",
    ),
    (0x6726A, "0418ffff4558"),
)


def verify_scaling(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert instruction(0x3C410).value == ("pool", 0x3C48C, 4)
    assert word(0x3C48C, 4) == 0x67188
    assert instruction(0x3C412).value == ("pool", 0x3C490, 4)
    assert word(0x3C490, 4) + 0x2E == 0xFFFF1D62
    assert word(0x3C490, 4) + 0x30 == 0xFFFF1D64
    assert instruction(0x3C416).value == ("extu", 8, 4)
    assert instruction(0x3C418).value == ("shl", 1)
    assert instruction(0x3C420).access == sh2.Access(2, 0, 2, "load", indexed=True)
    assert instruction(0x3C424).value == ("pool", 0x3C494, 4)
    assert word(0x3C494, 4) == 0x671D8
    for address in (0x3C414, 0x3C426):
        assert instruction(address).flow == "call" and instruction(address).delayed
    assert instruction(0x3C42C).access == sh2.Access(14, 0, 2, "load", indexed=True)
    assert instruction(0x3C42E).value == ("pool", 0x3C474, 2)
    assert word(0x3C474) == 0x03FF
    assert instruction(0x3C434).target == 0x3C43C
    assert instruction(0x3C438).value == ("addi", 1)
    assert instruction(0x3C43A).access == sh2.Access(15, 0, 2, "store")
    assert instruction(0x3C442).value == ("extu", 16, 5)
    assert word(0x3C444) == 0x3567  # Signed CMP/GT follows the unsigned-word extension.
    assert instruction(0x3C446).target == 0x3C44A
    assert instruction(0x3C44A).value == ("pool", 0x3C498, 4)
    assert word(0x3C498, 4) + 4 == 0xFFFF101C
    assert word(0x3C498, 4) + 6 == 0xFFFF101E
    assert instruction(0x3C450).access == sh2.Access(2, 0, 2, "store", indexed=True)

    assert instruction(0x67188).value == ("pool", 0x671C8, 4)
    assert word(0x671C8, 4) + 6 == 0xFFFF4252
    assert instruction(0x6718A).access == sh2.Access(6, 6, 1, "load")
    assert word(0x67190) == 0xC808  # TST #8,R0 selects guard bypass.
    assert instruction(0x67192).target == 0x671C2
    assert instruction(0x67196).value == ("pool", 0x671C6, 2)
    assert word(0x671CC, 4) + word(0x671C6) == 0xFFFF4970
    assert instruction(0x6719A).access == sh2.Access(7, 0, 2, "load", indexed=True)
    assert instruction(0x6719E).value == ("extu", 16, 5)
    assert word(0x671D0, 4) == 0x87F8
    assert instruction(0x6719C).access == sh2.Access(4, 1, 1, "load")
    assert word(0x87F9, 1) << 8 == 0x7900
    assert word(0x87F8, 1) << 8 == 0x8700
    assert word(0x671A4) == 0x3523  # Inclusive lower CMP/GE.
    assert word(0x671AE) == 0x3567  # Strict upper CMP/GT.
    assert instruction(0x671A6).target == instruction(0x671B0).target == 0x671B6
    assert instruction(0x671B2).target == 0x671C2 and instruction(0x671B2).delayed
    assert instruction(0x671B4).value == ("const", 0x55)
    assert word(0x671D4, 4) == 0x92BE and word(0x92BE) == 0x8000
    assert instruction(0x671BC).access == sh2.Access(7, 0, 2, "store", indexed=True)
    assert instruction(0x671C0).value == ("extu", 8, 2)

    assert word(0x671D8) == 0x4F12  # STS.L MACL,@-R15.
    assert instruction(0x671DC).value == ("extu", 16, 4)
    assert word(0x6726C, 4) + word(0x6726A) == 0xFFFF4970
    assert instruction(0x671E0).access == sh2.Access(6, 0, 2, "load", indexed=True)
    assert instruction(0x671E2).value == ("extu", 16, 2)
    assert word(0x671E4) == 0x0647  # MUL.L R4,R6; both operands are unsigned words.
    assert word(0x671EA) == 0x021A  # STS MACL,R2.
    for address, shift in ((0x671EC, 8), (0x671EE, 2), (0x671F0, 2), (0x671F2, 2), (0x671F4, 1)):
        assert instruction(address).value == ("shr", shift)
    assert word(0x671F6) == 0x3266  # Unsigned CMP/HI clamps at 0xffff.
    assert instruction(0x671F8).target == 0x671FC
    assert instruction(0x671FC).access == sh2.Access(5, 0, 2, "store")
    for address in (0x3C458, 0x671C2, 0x671FE):
        assert instruction(address).flow == "return" and instruction(address).delayed
    assert word(0x67200) == 0x4F16  # LDS.L @R15+,MACL in the scaler's return delay slot.


def test_maf_scaling_guard_and_order_match_stock():
    verify_scaling(derive.image_bytes(repo.layout("7mfk")))
