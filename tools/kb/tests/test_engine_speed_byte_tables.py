"""Bind the final RPM byte-table inputs and the CVTC load alternative."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (0xBDA72, "d013401e7ffcd6128464c8088925d011cc018922a023eeff"),
    (
        0xBDACC,
        "d68b6e60db8b60e380f3e01205120dbc7520d4890612d289da89420b67dc620390a7e694d48705120a24666c60e380f3e012d285356c0dbc06127674420b67dc",
    ),
    (0xBDAC0, "00012eaaffff2464ffff576b"),
    (0xBDCFC, "ffff102cffff119c0000b53a00026140ffff128c0000b43a000261b8"),
    (0x8615, "ab"),
    (
        0x261B8,
        "4f222f46677c60536573d70a470be40f2f462f56606355f4655c470be40f61f660f66243635364f64f26d701472be5100002677000026944",
    ),
    (
        0x26944,
        "6343014c611c3510891635168b103340891235184528304c61008401611c600c4f22d2063018420b61534f26000b650374ff441189e5e400000be50000026c78",
    ),
    (0x26370, "9007655c35028902d602462be300000b844700e000026a80"),
    (
        0x26A80,
        "450143254501432545014325450143254501432563394019200889064500345c61418541620da005601d345c61408441620c601cd601462b0009000900026740",
    ),
    (
        0x26740,
        "3202890b2f063028011a0037001a411a600962f6600d3208000b60233208011a0237021a411a6229622d000b302c0000",
    ),
    (
        0x56E2C,
        "d552e017d452065cd252420b656c620cd34d9094053c665c326ce5d2622d655c32538b01e6d1626c662dd24b908846000265",
    ),
    (0x56F6A, "0b1406a2102c"),
    (0x56F74, "ffff28f8ffff119c0001230200026370ffff128c"),
    (0x4B0AE, "dc5be016d46002ccde5b4e0b652cd552660c8453c9046503626eda4b900b7280dc5a0a24"),
    (0x4B21C, "ffff119c000121a600026370"),
    (0x4B234, "00012196"),
    (0x4B1F8, "ffff128c"),
    (0x4B0E4, "0285"),
    (0x12302, "8585858585858585"),
    (0x12196, "808989898a8c8f91"),
    (0x12F1E, "08101820283038404850586068707880"),
    (0x12F3E, "101214181c2028303840485058607080"),
)


def verify_byte_inputs(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0xBDD00, 4) + 0x12 == 0xFFFF11AE
    assert instruction(0xBDB02).access == sh2.Access(11, 0, 1, "load", indexed=True)
    assert instruction(0xBDB0A).value == ("extu", 8, 13)
    assert word(0xBDD10, 4) == 0xB43A and word(0xBDD14, 4) == 0x261B8
    assert word(0xBDAC0, 4) + 0x94 == 0x12F3E
    assert word(0xBDAC0, 4) + 0x74 == 0x12F1E
    assert word(0xBDAC4, 4) + 4 == 0xFFFF2468
    assert instruction(0xBDA7A).access == sh2.Access(6, 4, 1, "load")
    assert word(0xBDA7C) == 0xC808
    assert (word(0xBDAC0, 4) + word(0xBDAC8, 4)) & 0xFFFFFFFF == 0x8615
    assert data[0x8615] & 1 == 1
    assert instruction(0xBDA88).value == ("const", 0xFFFFFFFF)
    assert word(0xBDCFC, 4) == 0xFFFF102C
    assert instruction(0xBDACE).access == sh2.Access(6, 0, 1, "load")
    assert instruction(0xBDAFA).access == sh2.Access(15, 3, 1, "store")
    assert instruction(0x261BC).value == ("extu", 8, 7)
    assert instruction(0x261CE).access == sh2.Access(15, 16, 4, "load")
    assert instruction(0x261D0).value == ("extu", 8, 5)
    assert word(0x261EC, 4) == 0x26944
    assert instruction(0x26946).access == sh2.Access(4, 0, 1, "load", indexed=True)
    assert instruction(0x26948).value == ("extu", 8, 1)
    assert instruction(0x26372).value == ("extu", 8, 5)
    assert word(0x26382) == 224 and word(0x26384, 4) == 0x26A80
    assert word(0x26ABC, 4) == 0x26740
    assert word(0x56F78, 4) + 0x17 == 0xFFFF11B3
    assert instruction(0x56E32).access == sh2.Access(5, 0, 1, "load", indexed=True)
    assert instruction(0x56E38).value == ("extu", 8, 6)
    assert word(0x56F7C, 4) == 0x12302 and word(0x56F80, 4) == 0x26370
    assert word(0x56F74, 4) + word(0x56F6A) == 0xFFFF340C
    assert instruction(0x56E40).access == sh2.Access(3, 0, 1, "load", indexed=True)
    assert instruction(0x56E42).value == ("extu", 8, 5)
    assert instruction(0x56E44).value == ("add", 6)
    assert instruction(0x56E50).value == ("const", 0xFFFFFFD1)
    assert instruction(0x56E5A).value == ("shl", 1)
    assert word(0x56F84, 4) + word(0x56F6C) == 0xFFFF192E
    assert instruction(0x56E5C).access == sh2.Access(2, 0, 2, "store", indexed=True)
    assert word(0x4B21C, 4) + 0x16 == 0xFFFF11B2
    assert instruction(0x4B0B4).access == sh2.Access(12, 0, 1, "load", indexed=True)
    assert instruction(0x4B0BA).value == ("extu", 8, 2)
    assert word(0x4B234, 4) == 0x12196 and word(0x4B224, 4) == 0x26370
    assert word(0x4B1F8, 4) + word(0x4B0E4) == 0xFFFF1511
    assert instruction(0x4B0CC).value == ("addi", -128)
    assert instruction(0x4B0D0).access == sh2.Access(10, 0, 1, "store", indexed=True)


def test_last_rpm_byte_inputs_and_cvtc_load_selection_match_stock():
    verify_byte_inputs(derive.image_bytes(repo.layout("7mfk")))
