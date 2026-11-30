"""Bind primary quarter-BFS selection, bounded split multiplication, and Q7 publication."""

import hashlib
import re

import pytest

from kb import compile, derive, repo, sh2
from tools.kb.tests.stock_corruption import byte_span_ids, byte_span_samples
from kb.model import SymbolKey


SPANS = (
    (0x21ce0, 0x21dc6, 'e77ecbefb7c84f7f75e93b1e704bb8b0fad41a5c1c9b63214097a0da3cd166df'),
    (0x21f40, 0x2202e, '2ed1116dc2b8e51a6e4a4c4cf0682b41d7ccd81ae42ab7a197beb3b2b9fd78b9'),
    (0x3b7c6, 0x3b8b8, 'ade06cce609925e1c3648768ca33f4cccc2a0115ea0be820b5b71933d6161c5c'),
    (0x3b8da, 0x3b908, 'e14247203e885b1fb1c6891d388f9f6c138d03fb5a6eaac746f5395fb4fb13bb'),
    (0x88fb, 0x88fc, '084fed08b978af4d7d196a7446a86b58009e636b611db16211b65a9aadff29c5'),
    (0x8a27, 0x8a28, '62c66a7a5dd70c3146618063c344e531e6d4b59e379808443ce962b3abd63c5a'),
    (0x9284, 0x9286, 'e9a3919b0a99cfad0dfb2e5797ebef91b8bf86b8e669a46adba618e11c236eaa'),
    (0x21dc8, 0x21dd0, 'eb7fb46dde2694e213d4f0999632d1b7f61dce5d56c3d71f2e5ca125e3c9f565'),
    (0x22030, 0x22038, 'eb7fb46dde2694e213d4f0999632d1b7f61dce5d56c3d71f2e5ca125e3c9f565'),
    (0x3b8b8, 0x3b8bc, 'eba7becf8e7c0d77aae9f01b15efa2731455043211f626f836ad3651057a3ea0'),
    (0x3b98c, 0x3b990, '1f90d4097fc8764f4d05298ef31b0c6baf272cf19e8af38b17dfcfae8776b238'),
    (0x3b9a0, 0x3b9c0, 'de7d12161a36b77e476d6d50b3f31563948cc05132e16e516204d2fd4bccef3e'),
    (0x3b9cc, 0x3b9d8, '7ea244625d34929f52790e56f56e94c646a9efc7ce71cc3c2a8361b9397b29d9'),
    (0x3b770, 0x3b7c6, '82b4e40a15aa33ee94c09362df9a1b137b034762df19206844ebf3e1e4f9c034'),
    (0x3b990, 0x3b9a0, '2e06c850a7b1bd342b00a42b0d8deabda65c9c159fc3ac09bde066edd76785bc'),
)


def verify_base(data):
    for start, end, expected in SPANS:
        assert hashlib.sha256(data[start:end]).hexdigest() == expected, f'{start:08x}'

    def word(address, size=2):
        return int.from_bytes(data[address:address+size], 'big')

    def instruction(address):
        return sh2.decode(word(address), address)

    assert instruction(0x3b770).value == ('pool',0x3b98c,4)
    assert word(0x3b98c,4) == 0xffff1dec
    assert word(0x3b7b8) == 0xc940 and word(0x3b7be) == 0x6403
    assert instruction(0x3b7ce).access == sh2.Access(12,1,1,'load')
    assert word(0x3b7d0) == 0xc820
    assert instruction(0x3b7d4).access == sh2.Access(7,8,2,'load')
    assert instruction(0x3b7e2).access == sh2.Access(7,20,2,'load')
    assert word(0x3b9a4,4)+8 == 0xffff11dc
    assert word(0x3b9a4,4)+20 == 0xffff11e8
    assert instruction(0x3b802).access == sh2.Access('gbr',0x4c,4,'load')
    assert word(0x3b804) == 0x4015 and instruction(0x3b806).target == 0x3b80e
    assert word(0x3b9a8,4) == 0x9284 and word(0x9284) == 26806
    assert instruction(0x3b814).access == sh2.Access(5,0,2,'load')
    assert word(0x3b9ac,4) == 0x8a27 and data[0x8a27] == 109
    assert instruction(0x3b824).access == sh2.Access(4,0,1,'load')
    assert word(0x3b9b0,4) == 0x88fb and data[0x88fb] == 3
    for address in (0x3b872,0x3b888,0x3b894):
        assert instruction(address).flow == 'call' and instruction(address).delayed
    assert word(0x3b9b8,4) == 0x21ce0 and word(0x3b9bc,4) == 0x21f40
    assert word(0x3b9b4,4) == 0x726f9 and word(0x3b8b8) == 0x727
    assert word(0x3b8ba) == 9163 and (0x726f9*9163)>>16 == 65535
    assert instruction(0x3b8b6).access == sh2.Access('gbr',0x54,4,'store')
    assert instruction(0x3b8e0).access == sh2.Access(8,0,1,'load',indexed=True)
    assert word(0x3b9cc,4)+0x4c == 0xffff1160
    assert instruction(0x3b906).access == sh2.Access(10,0x1a,2,'store')
    assert word(0x3b9d4,4)+0x1a == 0xffff1062
    assert word(0x21dc8,4) == word(0x22030,4) == 0xffff9818
    assert word(0x21dcc,4) == word(0x22034,4) == 0x44e


def test_primary_bfs_speed_selection_split_product_unsigned_divisions_and_q7_store_match_stock():
    verify_base(derive.image_bytes(repo.layout('7mfk')))
