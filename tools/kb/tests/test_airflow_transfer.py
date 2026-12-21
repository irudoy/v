"""Bind both MAF coordinates, word interpolation, and delay-slot publication."""

import pytest

from kb import compile, derive, repo, sh2
from tools.kb.tests.stock_corruption import slice_byte_ids, slice_byte_samples
from kb.model import SymbolKey


CURVE_ONE = (
    211,
    211,
    211,
    211,
    211,
    211,
    211,
    224,
    249,
    288,
    341,
    410,
    494,
    595,
    715,
    853,
    1011,
    1191,
    1394,
    1620,
    1871,
    2148,
    2454,
    2788,
    3153,
    3550,
    3981,
    4446,
    4949,
    5490,
    6072,
    6696,
    7363,
    8076,
    8837,
    9647,
    10509,
    11424,
    12396,
    13424,
    14513,
    15664,
    16879,
    18161,
    19512,
    20935,
    22431,
    24004,
    25655,
    27388,
    29206,
    31109,
    33102,
    35188,
    37368,
    39646,
    42025,
    44507,
    47095,
    49794,
    52604,
    55531,
    58576,
    61744,
)
CURVE_TWO = (
    222,
    222,
    222,
    222,
    222,
    222,
    222,
    231,
    253,
    290,
    341,
    408,
    491,
    592,
    711,
    850,
    1009,
    1189,
    1391,
    1618,
    1869,
    2146,
    2451,
    2784,
    3148,
    3544,
    3972,
    4436,
    4936,
    5473,
    6051,
    6670,
    7332,
    8039,
    8793,
    9597,
    10451,
    11358,
    12320,
    13339,
    14418,
    15558,
    16762,
    18032,
    19371,
    20781,
    22265,
    23824,
    25462,
    27182,
    28985,
    30875,
    32854,
    34925,
    37091,
    39356,
    41721,
    44190,
    46766,
    49452,
    52252,
    55168,
    58203,
    61362,
)
SLICES = (
    (0x86F9, bytes.fromhex("dc")),
    (0x8782, bytes.fromhex("00")),
    (0x8B3F, bytes.fromhex("18")),
    (0x141F4, b"".join(point.to_bytes(2, "big") for point in CURVE_TWO + CURVE_ONE)),
    (0x26410, bytes.fromhex("9008655d35028902d603462be300747e000b6041")),
    (0x26424, bytes.fromhex("3f00")),
    (0x26428, bytes.fromhex("00026a74")),
    (
        0x26740,
        bytes.fromhex(
            "3202890b2f063028011a0037001a411a600962f6600d3208000b60233208011a0237021a411a6229622d000b302c"
        ),
    ),
    (
        0x26A74,
        bytes.fromhex(
            "45014325" * 8
            + "63394019200889064500345c61418541620da005601d345c61408441620c601cd601462b0009"
        ),
    ),
    (0x26ABC, bytes.fromhex("00026740")),
    (
        0x3A922,
        bytes.fromhex(
            "e02cd48e02edd78e622d42084208470b652dd68cd48d8166e02e02edd789652d45084508470b655dd687b4e88167"
        ),
    ),
    (0x3AB60, bytes.fromhex("0001427400026410ffff1048000141f4")),
    (
        0x3B320,
        bytes.fromhex(
            "4f124f13d021401ed621d5226060c90162036050c820894122288b51c413e505660c36538b09e57b36538906d51a626f66507285666ca0390627e585655c36538b3be5fb655c36538937d51362509501a001622c"
        ),
    ),
    (0x3B374, bytes.fromhex("ff7b")),
    (0x3B376, bytes.fromhex("365ca0280267")),
    (0x3B3AC, bytes.fromhex("ffff1e6000008b3f000086f900008782")),
    (
        0x3B3BC,
        bytes.fromhex(
            "2228890cd5096250d509622c84580207001a4021402140214021a0014021e000d50481574f17000b4f16"
        ),
    ),
    (0x3B3E8, bytes.fromhex("00008782ffff56b2ffff1e1c")),
)


def verify_transfer(data):
    for address, expected in SLICES:
        assert data[address : address + len(expected)] == expected, f"{address:08x}"

    def word(address, size=2):
        return int.from_bytes(data[address : address + size], "big")

    def instruction(address):
        return sh2.decode(word(address), address)

    assert len(CURVE_ONE) == len(CURVE_TWO) == 64
    assert instruction(0x3A922).value == ("const", 0x2C)
    assert instruction(0x3A924).value == ("pool", 0x3AB60, 4)
    assert word(0x3AB60, 4) == 0x14274
    assert instruction(0x3A926).access == sh2.Access(14, 0, 2, "load", indexed=True)
    assert instruction(0x3A92A).value == ("extu", 16, 2)
    assert instruction(0x3A92C).value == instruction(0x3A92E).value == ("shl", 2)
    assert instruction(0x3A930).flow == "call" and instruction(0x3A930).delayed
    assert instruction(0x3A932).value == ("extu", 16, 2)
    assert word(0x3AB64, 4) == 0x26410
    assert instruction(0x3A934).value == ("pool", 0x3AB68, 4)
    assert word(0x3AB68, 4) + 0xC == 0xFFFF1054
    assert instruction(0x3A938).access == sh2.Access(6, 0xC, 2, "store")
    assert instruction(0x3A93A).value == ("const", 0x2E)
    assert instruction(0x3A93C).access == sh2.Access(14, 0, 2, "load", indexed=True)
    assert word(0x3AB6C, 4) == 0x141F4
    assert instruction(0x3A940).value == ("extu", 16, 2)
    assert instruction(0x3A942).value == instruction(0x3A944).value == ("shl", 2)
    assert instruction(0x3A946).flow == "call" and instruction(0x3A946).delayed
    assert instruction(0x3A948).value == ("extu", 16, 5)
    assert instruction(0x3A94A).value == ("pool", 0x3AB68, 4)
    assert instruction(0x3A94C).flow == "call" and instruction(0x3A94C).target == 0x3B320
    assert instruction(0x3A94C).delayed
    assert word(0x3AB68, 4) + 0xE == 0xFFFF1056
    assert instruction(0x3A94E).access == sh2.Access(6, 0xE, 2, "store")

    assert instruction(0x26410).value == ("pool", 0x26424, 2)
    assert word(0x26424) == 63 * 256
    assert instruction(0x26412).value == ("extu", 16, 5)
    assert word(0x26414) == 0x3502 and instruction(0x26416).target == 0x2641E
    assert word(0x26428, 4) == 0x26A74
    assert instruction(0x2641A).flow == "jump" and instruction(0x2641A).delayed
    assert instruction(0x2641C).value == ("const", 0)
    assert instruction(0x2641E).value == ("addi", 126)
    assert instruction(0x26420).flow == "return" and instruction(0x26420).delayed
    assert instruction(0x26422).access == sh2.Access(4, 0, 2, "load")
    for address in range(0x26A74, 0x26A94, 4):
        assert instruction(address).value == ("shr", 1)
        assert word(address + 2) == 0x4325
    assert word(0x26A94) == 0x6339  # SWAP.W R3,R3 aligns the Q0.16 fraction.
    assert instruction(0x26A96).value == ("shr", 8)
    assert instruction(0x26A9A).target == 0x26AAA
    assert instruction(0x26A9C).value == ("shl", 1)
    assert instruction(0x26AA0).access == sh2.Access(4, 0, 2, "load")
    assert instruction(0x26AA2).access == sh2.Access(4, 2, 2, "load")
    assert instruction(0x26AA4).value == ("extu", 16, 0)
    assert instruction(0x26AA8).value == ("extu", 16, 1)
    assert word(0x26ABC, 4) == 0x26740
    assert instruction(0x26740).target is None and word(0x26740) == 0x3202
    assert instruction(0x26742).target == 0x2675C
    assert word(0x26748) == 0x011A and word(0x2674E) == 0x411A
    assert word(0x2675E) == 0x011A and word(0x26764) == 0x411A

    assert word(0x86F9, 1) & 0x20 == 0 and word(0x8B3F, 1) & 1 == 0
    assert instruction(0x3B336).target == 0x3B3BC
    assert instruction(0x3B3BE).target == 0x3B3DA
    assert instruction(0x3B3DA).value == ("const", 0)
    assert word(0x3B3F0, 4) + 0xE == 0xFFFF1E2A
    assert instruction(0x3B3DE).access == sh2.Access(5, 0xE, 2, "store")
    assert instruction(0x3B3E2).flow == "return" and instruction(0x3B3E2).delayed


def test_maf_coordinate_word_curve_and_both_publications_match_stock():
    verify_transfer(derive.image_bytes(repo.layout("7mfk")))
