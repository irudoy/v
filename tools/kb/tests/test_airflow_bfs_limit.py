"""Bind signed BFS correction, byte interpolation, mode bypass, and publication."""

import hashlib

import pytest

from kb import compile, derive, repo, sh2
from tools.kb.tests.stock_corruption import byte_span_ids, byte_span_samples
from kb.model import SymbolKey


SPANS = (
    (0x26388, 0x2639A, "bd2d19bd68628b952304bac3a270d93ba1472fffda43513acc2567e612a3ee2d"),
    (0x26740, 0x2676E, "e5ebb39cde98cd32ad8cbf753572029a70a828ea592d112b2d4d5cef40cd2cb0"),
    (0x26A84, 0x26ABA, "3f4b5d0003e44f4906306807e0f0a71a5e4b60589c210693dfdb07cadd676300"),
    (0x3BB86, 0x3BBC2, "9427ebfc5ea3747ffbb4703cc824a2529576b936ac6bb6ce30359cbf00f2a633"),
    (0x3BBEC, 0x3BC80, "34ad1b4184dccaf27abdd4887c436caad17562abe435c5f14b74d4b291f67b2b"),
    (0x974E, 0x975A, "bf38d583ed3d968eb29ed6ec954f18d7c5c6c5c94f07b871d203bdbda6063333"),
    (0x12C9E, 0x12CAE, "971040adb5e332bb1722fb274cb26dbf5b6d402891d7fc0407ee90f18d7ae1de"),
    (0x2639A, 0x263A0, "ba559afb3cddf9a7a43ee9e236ce20c17456e969a57c72a93ef7bf3f6d20fbfc"),
    (0x26ABC, 0x26AC0, "cfc4959a72f2784595ed1bfa65612a0fdc2966ab3dbd24318f13a22dfce67f8d"),
    (0x3BBD0, 0x3BBD4, "fa8ecf96d6d5b535bdd6283fabba73ea930d1ba40489269a69f9315fb79c7c74"),
    (0x3BDE4, 0x3BE04, "1076627f55e605eca63960b7a423cb7be2e0b7dfe36547311c5dfe7f0b55d09a"),
    (0x3BB24, 0x3BB86, "87c56f687a40efe966b9e716a7d3a27558a256fe19862fa0a999dabc407c4e91"),
    (0x3BA5A, 0x3BA5C, "559a548aa93c6aa088d3a0b13cc493a17443d28e22410942a42fb9dc8755c077"),
    (0x3BBD8, 0x3BBDC, "d54b557e5675e2987978bd8f7b153653999fb01d5bd6c4fd2f340cdc929c0ccd"),
    (0x3BBE8, 0x3BBEC, "f625a609f83a83b85985f13c75d420ecaa437394300d7587cdb1caf4bac7a090"),
    (0x8D92, 0x8D93, "594e519ae499312b29433b7dd8a97ff068defcba9755b6d5d00e84c524d67b06"),
)


def verify_limit(data):
    for start, end, expected in SPANS:
        assert hashlib.sha256(data[start:end]).hexdigest() == expected, f"{start:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert word(0x2639A) == 240 and word(0x2639C, 4) == 0x26A84
    assert instruction(0x2638A).value == ("extu", 8, 5)
    assert instruction(0x26398).access == sh2.Access(4, 15, 1, "load")
    assert [word(address) for address in range(0x26A84, 0x26A94, 2)] == [0x4501, 0x4325] * 4
    assert word(0x26ABC, 4) == 0x26740
    assert instruction(0x26AA0).access == sh2.Access(4, 0, 2, "load")
    assert instruction(0x26AAA).dest == 4 and instruction(0x26AAA).value == ("add", 5)
    assert instruction(0x26AAC).access == sh2.Access(4, 0, 1, "load")
    assert word(0x3BBD0, 4) + 1 == 0xFFFF2449
    assert instruction(0x3BB88).access == sh2.Access(6, 1, 1, "load")
    assert word(0x3BB8A) == 0xC880 and instruction(0x3BB8C).target == 0x3BC16
    assert instruction(0x3BB92).access == sh2.Access("gbr", 2, 2, "load")
    assert instruction(0x3BBB0).access == sh2.Access("gbr", 0, 2, "load")
    assert word(0x3BB94) == word(0x3BBEC) == 0x677F
    assert instruction(0x3BBFE).flow == "call" and instruction(0x3BBFE).delayed
    assert instruction(0x3BC00).value == ("extu", 8, 6)
    assert word(0x3BDE8, 4) == 0x12C9E and word(0x3BDEC, 4) == 0x26388
    assert instruction(0x3BC04).access == sh2.Access("gbr", 0x5A, 1, "store")
    assert word(0x3BC06) == 0x4218 and word(0x3BC08) == 0x3E26
    assert word(0x3BDF8, 4) == 0x974E
    assert instruction(0x3BC1C).access == sh2.Access(7, 0, 1, "load", indexed=True)
    assert instruction(0x3BC44).access == sh2.Access(4, 3, 1, "load")
    assert word(0x3BDF4, 4) + 3 == 0xFFFF1075
    assert instruction(0x3BC7E).access == sh2.Access(9, 2, 2, "store")
    assert word(0x3BDF0, 4) + 2 == 0xFFFF1026
    assert word(0x3BA5A) == 0xDD5F and word(0x3BBD8, 4) == 0x8D92
    assert data[0x8D92] == 0x7A and word(0x3BB3E) == 0xC910
    assert word(0x3BBE8, 4) + 0x18 == 0xFFFF1060
    assert word(0x3BB32) == 0x6763 and word(0x3BB36) == 0xE700


def test_bfs_limit_signed_correction_byte_interpolation_diagnostic_bypass_and_word_store_match_stock():
    verify_limit(derive.image_bytes(repo.layout("7mfk")))
