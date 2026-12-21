"""Bind MAF word copies, bit5 selection, weighted history, and anti-stall."""

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (0x870A, bytes.fromhex("1a")),
    (
        0x3A982,
        bytes.fromhex(
            "d579644c44006253720c6043062d626de6ff666d32678b00626342118900e20075106043000b0525"
        ),
    ),
    (
        0x3A9AA,
        bytes.fromhex(
            "4f124f13d070401ed26d614cd56f410072106013062d84510212c820666d72048d1e6013042dd269644d6720e2014218677c07673278051a0247021a352c4519675d3670890734708b0536478b01a002770177ff677d021272046013a001027502654f17000b4f16"
        ),
    ),
    (0x3AB68, bytes.fromhex("ffff1048")),
    (0x3AB70, bytes.fromhex("ffff1decffff24600000870a")),
)


def verify_filter(data):
    for address, expected in SLICES:
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x870A, 1) == 26
    assert instruction(0x3A982).value == ("pool", 0x3AB68, 4)
    assert word(0x3AB68, 4) + 12 == 0xFFFF1054
    assert word(0x3AB68, 4) + 14 == 0xFFFF1056
    assert instruction(0x3A984).value == ("extu", 8, 4)
    assert instruction(0x3A986).value == ("shl", 1)
    assert instruction(0x3A98E).access == sh2.Access(2, 0, 2, "load", indexed=True)
    assert instruction(0x3A990).value == ("extu", 16, 6)
    assert instruction(0x3A992).value == ("const", 0xFFFFFFFF)
    assert instruction(0x3A994).value == ("extu", 16, 6)
    assert word(0x3A996) == 0x3267 and instruction(0x3A998).target == 0x3A99C
    assert word(0x3A99C) == 0x4211 and instruction(0x3A99E).target == 0x3A9A2
    assert instruction(0x3A9A0).value == ("const", 0)
    assert word(0x3AB68, 4) + 16 == 0xFFFF1058
    assert word(0x3AB68, 4) + 18 == 0xFFFF105A
    assert instruction(0x3A9A6).flow == "return" and instruction(0x3A9A6).delayed
    assert instruction(0x3A9A8).access == sh2.Access(5, 0, 2, "store", indexed=True)

    assert word(0x3A9AA) == 0x4F12 and word(0x3A9AC) == 0x4F13
    assert instruction(0x3A9AE).value == ("pool", 0x3AB70, 4)
    assert word(0x3AB70, 4) + 4 == 0xFFFF1DF0
    assert word(0x3AB70, 4) + 6 == 0xFFFF1DF2
    assert instruction(0x3A9B4).value == ("extu", 8, 4)
    assert instruction(0x3A9B8).value == ("shl", 1)
    assert instruction(0x3A9BE).access == sh2.Access(2, 0, 2, "load", indexed=True)
    assert word(0x3AB74, 4) + 1 == 0xFFFF2461
    assert instruction(0x3A9C0).access == sh2.Access(5, 1, 1, "load")
    assert word(0x3A9C4) == 0xC820
    assert instruction(0x3A9C6).value == ("extu", 16, 6)
    assert instruction(0x3A9CA).target == 0x3AA0A and instruction(0x3A9CA).delayed
    assert instruction(0x3A9CC).value == ("copy", 1)
    assert instruction(0x3A9CE).access == sh2.Access(2, 0, 2, "load", indexed=True)
    assert instruction(0x3A9D2).value == ("extu", 16, 4)
    assert word(0x3AB78, 4) == 0x870A
    assert instruction(0x3A9D4).access == sh2.Access(2, 0, 1, "load")
    assert instruction(0x3A9D6).value == ("const", 1)
    assert instruction(0x3A9D8).value == ("shl", 8)
    assert instruction(0x3A9DA).value == ("extu", 8, 7)
    assert word(0x3A9DC) == 0x0767 and word(0x3A9DE) == 0x3278
    assert word(0x3A9E0) == 0x051A and word(0x3A9E2) == 0x0247
    assert instruction(0x3A9E6).value == ("add", 2)
    assert instruction(0x3A9E8).value == ("shr", 8)
    assert instruction(0x3A9EA).value == ("extu", 16, 5)
    assert word(0x3A9EC) == 0x3670 and instruction(0x3A9EE).target == 0x3AA00
    assert word(0x3A9F0) == 0x3470 and instruction(0x3A9F2).target == 0x3AA00
    assert word(0x3A9F4) == 0x3647 and instruction(0x3A9F6).target == 0x3A9FC
    assert instruction(0x3A9F8).target == 0x3AA00 and instruction(0x3A9F8).delayed
    assert instruction(0x3A9FA).value == ("addi", 1)
    assert instruction(0x3A9FC).value == ("addi", -1)
    assert instruction(0x3A9FE).value == ("extu", 16, 7)
    assert instruction(0x3AA06).target == 0x3AA0C and instruction(0x3AA06).delayed
    assert instruction(0x3AA08).access == sh2.Access(2, 0, 2, "store", indexed=True)
    assert instruction(0x3AA0A).access == sh2.Access(2, 0, 2, "store", indexed=True)
    assert word(0x3AA0C) == 0x4F17
    assert instruction(0x3AA0E).flow == "return" and instruction(0x3AA0E).delayed
    assert word(0x3AA10) == 0x4F16


def test_maf_working_copy_mode_previous_word_weight_and_anti_stall_match_stock():
    verify_filter(derive.image_bytes(repo.layout("7mfk")))
