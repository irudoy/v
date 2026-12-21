"""Bind median ordering, mode selection, and zero-period behavior to stock bytes."""

import re

import pytest

from kb import compile, derive, repo, sh2
from kb.model import SymbolKey


SLICES = (
    (
        0x3DF2C,
        "2fe64f22d6858461c8208907d687e016026ce086d686600ca03c0624de859066d67f04ec9064d17f0e44906202ec905e0e24905b026dd67c460b602de5ff660d625c3627890062639053652c662c0e54904d04ec644c364089189049354307ec8d06677c34778b073573890fa009000935778b0b34738b04d66de086600ca0090644d66be086600ca0040674d668e086600c06544f26000b6ef6",
    ),
    (0x3E018, "02c8047104720470"),
    (0x3E148, "ffff24c8ffff1ff40000a2c200021bbcffff11d4ffff277effff39c4"),
    (0x21BBC, "2f26200889562f36210703294015890170ff60074115890171ff6117620d30208b4e"),
    (0x21C70, "d119d21a2122e000000b62f6"),
    (0x21CD8, "ffff98180000044e"),
)
FORMULA = (
    "ffff3e36 = ffff3e35; ffff3e35 = ffff3e34; "
    "ffff3e34 = min(255, floor(0xA2C2 / ffff22bc)); "
    "ffff2804 = median(ffff3e34, ffff3e35, ffff3e36)"
)


def verify_conditions(data):
    for address, text in SLICES:
        expected = bytes.fromhex(text)
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x3E148, 4) + 1 == 0xFFFF24C9
    assert word(0x3E14C, 4) + word(0x3E018) == 0xFFFF22BC
    assert word(0x3E150, 4) == 41666
    assert word(0x3E154, 4) == 0x21BBC
    assert word(0x3E158, 4) + 0x16 == 0xFFFF11EA
    assert word(0x3E15C, 4) + 0x86 == 0xFFFF2804
    assert [word(0x3E160, 4) + word(address) for address in (0x3E01E, 0x3E01A, 0x3E01C)] == [
        0xFFFF3E34,
        0xFFFF3E35,
        0xFFFF3E36,
    ]
    assert word(0x3DF34) == 0xC820
    assert instruction(0x3DF36).target == 0x3DF48
    assert instruction(0x3DF44).target == 0x3DFC0
    assert instruction(0x3DF64).flow == "call"
    assert instruction(0x3DF66).value == ("extu", 16, 2)
    assert instruction(0x3DF6A).value == ("extu", 16, 0)
    assert instruction(0x3DF70).target == 0x3DF74
    assert instruction(0x3DF72).value == ("copy", 6)
    for site, target in (
        (0x3DF84, 0x3DFB8),
        (0x3DF8C, 0x3DF9C),
        (0x3DF92, 0x3DFA4),
        (0x3DF96, 0x3DFB8),
        (0x3DF9E, 0x3DFB8),
        (0x3DFA2, 0x3DFAE),
    ):
        assert instruction(site).target == target
    assert instruction(0x21BC0).target == 0x21C70
    assert instruction(0x21C70).value == ("pool", 0x21CD8, 4)
    assert instruction(0x21C72).value == ("pool", 0x21CDC, 4)
    assert instruction(0x21C74).access == sh2.Access(1, 0, 4, "store")
    assert instruction(0x21C76).value == ("const", 0)


def test_rpm_median_history_modes_and_zero_period_match_stock():
    verify_conditions(derive.image_bytes(repo.layout("7mfk")))
