"""Block-wise ROM byte comparison matches exact scalar byte offsets."""

import pytest

from patches import byte_diff


def test_identical_buffers_report_no_differences():
    data = bytes(range(256)) * 32
    assert byte_diff.diff_offsets(data, bytes(data)) == set()
    assert byte_diff.diff_offsets_sorted(data, bytes(data)) == []
    assert byte_diff.first_diff_offset(data, bytes(data)) is None


@pytest.mark.parametrize(
    "positions",
    (
        (0,),
        (4095, 4096),
        (1, 4097, 8191, 8192, 9000),
    ),
)
def test_differences_across_chunk_boundaries_match_scalar(positions):
    left = bytearray(10000)
    right = bytearray(10000)
    for pos in positions:
        right[pos] = 0x5A
    expected = sorted(positions)
    assert byte_diff.diff_offsets_sorted(left, right) == expected
    assert byte_diff.diff_offsets(left, right) == set(expected)
    assert byte_diff.first_diff_offset(left, right) == expected[0]


def test_different_lengths_compare_common_prefix():
    assert byte_diff.diff_offsets_sorted(b"abcd", b"axcdzz") == [1]
    assert byte_diff.first_diff_offset(b"abcd", b"axcdzz") == 1
