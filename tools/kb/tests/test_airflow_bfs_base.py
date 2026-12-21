"""Bind primary quarter-BFS selection, bounded split multiplication, and Q7 publication."""

import hashlib
import re

import pytest

from kb import compile, derive, repo, sh2
from tools.kb.tests.stock_corruption import byte_span_ids, byte_span_samples
from kb.model import SymbolKey


SPANS = (
    (0x21CE0, 0x21DC6, "e77ecbefb7c84f7f75e93b1e704bb8b0fad41a5c1c9b63214097a0da3cd166df"),
    (0x21F40, 0x2202E, "2ed1116dc2b8e51a6e4a4c4cf0682b41d7ccd81ae42ab7a197beb3b2b9fd78b9"),
    (0x3B7C6, 0x3B8B8, "ade06cce609925e1c3648768ca33f4cccc2a0115ea0be820b5b71933d6161c5c"),
    (0x3B8DA, 0x3B908, "e14247203e885b1fb1c6891d388f9f6c138d03fb5a6eaac746f5395fb4fb13bb"),
    (0x88FB, 0x88FC, "084fed08b978af4d7d196a7446a86b58009e636b611db16211b65a9aadff29c5"),
    (0x8A27, 0x8A28, "62c66a7a5dd70c3146618063c344e531e6d4b59e379808443ce962b3abd63c5a"),
    (0x9284, 0x9286, "e9a3919b0a99cfad0dfb2e5797ebef91b8bf86b8e669a46adba618e11c236eaa"),
    (0x21DC8, 0x21DD0, "eb7fb46dde2694e213d4f0999632d1b7f61dce5d56c3d71f2e5ca125e3c9f565"),
    (0x22030, 0x22038, "eb7fb46dde2694e213d4f0999632d1b7f61dce5d56c3d71f2e5ca125e3c9f565"),
    (0x3B8B8, 0x3B8BC, "eba7becf8e7c0d77aae9f01b15efa2731455043211f626f836ad3651057a3ea0"),
    (0x3B98C, 0x3B990, "1f90d4097fc8764f4d05298ef31b0c6baf272cf19e8af38b17dfcfae8776b238"),
    (0x3B9A0, 0x3B9C0, "de7d12161a36b77e476d6d50b3f31563948cc05132e16e516204d2fd4bccef3e"),
    (0x3B9CC, 0x3B9D8, "7ea244625d34929f52790e56f56e94c646a9efc7ce71cc3c2a8361b9397b29d9"),
    (0x3B770, 0x3B7C6, "82b4e40a15aa33ee94c09362df9a1b137b034762df19206844ebf3e1e4f9c034"),
    (0x3B990, 0x3B9A0, "2e06c850a7b1bd342b00a42b0d8deabda65c9c159fc3ac09bde066edd76785bc"),
)


def verify_base(data):
    for start, end, expected in SPANS:
        assert hashlib.sha256(data[start:end]).hexdigest() == expected, f"{start:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert instruction(0x3B770).value == ("pool", 0x3B98C, 4)
    assert word(0x3B98C, 4) == 0xFFFF1DEC
    assert word(0x3B7B8) == 0xC940 and word(0x3B7BE) == 0x6403
    assert instruction(0x3B7CE).access == sh2.Access(12, 1, 1, "load")
    assert word(0x3B7D0) == 0xC820
    assert instruction(0x3B7D4).access == sh2.Access(7, 8, 2, "load")
    assert instruction(0x3B7E2).access == sh2.Access(7, 20, 2, "load")
    assert word(0x3B9A4, 4) + 8 == 0xFFFF11DC
    assert word(0x3B9A4, 4) + 20 == 0xFFFF11E8
    assert instruction(0x3B802).access == sh2.Access("gbr", 0x4C, 4, "load")
    assert word(0x3B804) == 0x4015 and instruction(0x3B806).target == 0x3B80E
    assert word(0x3B9A8, 4) == 0x9284 and word(0x9284) == 26806
    assert instruction(0x3B814).access == sh2.Access(5, 0, 2, "load")
    assert word(0x3B9AC, 4) == 0x8A27 and data[0x8A27] == 109
    assert instruction(0x3B824).access == sh2.Access(4, 0, 1, "load")
    assert word(0x3B9B0, 4) == 0x88FB and data[0x88FB] == 3
    for address in (0x3B872, 0x3B888, 0x3B894):
        assert instruction(address).flow == "call" and instruction(address).delayed
    assert word(0x3B9B8, 4) == 0x21CE0 and word(0x3B9BC, 4) == 0x21F40
    assert word(0x3B9B4, 4) == 0x726F9 and word(0x3B8B8) == 0x727
    assert word(0x3B8BA) == 9163 and (0x726F9 * 9163) >> 16 == 65535
    assert instruction(0x3B8B6).access == sh2.Access("gbr", 0x54, 4, "store")
    assert instruction(0x3B8E0).access == sh2.Access(8, 0, 1, "load", indexed=True)
    assert word(0x3B9CC, 4) + 0x4C == 0xFFFF1160
    assert instruction(0x3B906).access == sh2.Access(10, 0x1A, 2, "store")
    assert word(0x3B9D4, 4) + 0x1A == 0xFFFF1062
    assert word(0x21DC8, 4) == word(0x22030, 4) == 0xFFFF9818
    assert word(0x21DCC, 4) == word(0x22034, 4) == 0x44E


def test_primary_bfs_speed_selection_split_product_unsigned_divisions_and_q7_store_match_stock():
    verify_base(derive.image_bytes(repo.layout("7mfk")))
