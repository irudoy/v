"""Fast block-wise byte comparison helpers for ROM images."""

from __future__ import annotations

CHUNK_SIZE = 4096

_BytesLike = bytes | bytearray | memoryview


def diff_offsets_sorted(left: _BytesLike, right: _BytesLike) -> list[int]:
    """Return sorted byte offsets where ``left`` and ``right`` differ."""
    left_view = memoryview(left)
    right_view = memoryview(right)
    limit = min(len(left_view), len(right_view))
    changed: list[int] = []
    for start in range(0, limit, CHUNK_SIZE):
        end = min(start + CHUNK_SIZE, limit)
        left_chunk = left_view[start:end]
        right_chunk = right_view[start:end]
        if left_chunk != right_chunk:
            changed.extend(
                start + index
                for index in range(end - start)
                if left_chunk[index] != right_chunk[index]
            )
    return changed


def diff_offsets(left: _BytesLike, right: _BytesLike) -> set[int]:
    """Return the set of byte offsets where ``left`` and ``right`` differ."""
    return set(diff_offsets_sorted(left, right))


def first_diff_offset(left: _BytesLike, right: _BytesLike) -> int | None:
    """Return the first byte offset where ``left`` and ``right`` differ, or None."""
    left_view = memoryview(left)
    right_view = memoryview(right)
    limit = min(len(left_view), len(right_view))
    for start in range(0, limit, CHUNK_SIZE):
        end = min(start + CHUNK_SIZE, limit)
        left_chunk = left_view[start:end]
        right_chunk = right_view[start:end]
        if left_chunk != right_chunk:
            for index in range(end - start):
                if left_chunk[index] != right_chunk[index]:
                    return start + index
    return None
