"""ROM checksum audit, identity extraction, and pairwise homology measurement."""

from __future__ import annotations

import csv
import io
import re
import sys
from array import array
from collections import Counter
from dataclasses import dataclass
from functools import reduce
from operator import xor
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

STAGE_ACTIVE = "active"
STAGE_PARKED = "parked"
STAGES = frozenset({STAGE_ACTIVE, STAGE_PARKED})
SH7058_SIZE = 0x100000
SH7059_SIZE = 0x180000
CALIBRATION_END = 0x020000
SUPPORTED_FLASH_SIZES = frozenset({SH7058_SIZE, SH7059_SIZE})
SWID_RE = re.compile(r"^[0-9A-Z]{6,11}$")
RETAINED_VECTOR_SUM16_IDS = frozenset({"2FZ35YN21"})

# The identity blocks hold an eleven-byte software string nine bytes in.
# The header uses either a legacy marker or a part suffix and four tag bytes.
CALIBRATION_OFFSET = 0x008204
IDENTITY_WIDTH = 11
IDENTITY_BLOCKS = ((0x006F00, b"12345", 0x006F09), (0x007000, b"000000", 0x007009))
PART_IDENTITY_HEADER = re.compile(rb"1[A-Z0-9]{4}\x01A\x06\x04")


class HomologyError(ValueError):
    """Raised when ROM evidence or a homology declaration is inconsistent."""


@dataclass(frozen=True)
class Settings:
    code_start: int
    window_size: int
    source_stride: int
    target_stride: int
    page_size: int
    min_distinct_bytes: int
    max_dominant_fraction: float


@dataclass(frozen=True)
class Image:
    label: str
    path: Path
    registry_path: str
    sha256: str
    data: bytes
    stage: str = STAGE_ACTIVE


@dataclass(frozen=True)
class PairMetrics:
    left: str
    right: str
    left_size: int
    right_size: int
    compared_bytes: int
    same_offset_bytes: int
    differing_bytes: int
    differing_runs: int
    first_diff: int | None
    last_diff: int | None
    tail_bytes: int
    exact_pages: int
    compared_pages: int
    left_code_windows: int
    left_windows_found_in_right: int
    right_code_windows: int
    right_windows_found_in_left: int


@dataclass(frozen=True)
class ChecksumAudit:
    sum16_a_ok: bool
    sum16_b_ok: bool
    boot_sum16_ok: bool | None
    vector_sum16_ok: bool | None
    vector_sum16_retained: bool
    runtime_a_variant: str | None
    runtime_a_xor_field: int | None
    runtime_a_sum_field: int | None
    runtime_b_end: int | None
    valid: bool
    failures: tuple[str, ...]


CSV_FIELDS = (
    "left",
    "right",
    "left_size",
    "right_size",
    "compared_bytes",
    "same_offset_bytes",
    "same_offset_ratio",
    "differing_bytes",
    "differing_runs",
    "first_diff",
    "last_diff",
    "tail_bytes",
    "exact_pages",
    "compared_pages",
    "exact_page_ratio",
    "left_code_windows",
    "left_windows_found_in_right",
    "left_to_right_window_ratio",
    "right_code_windows",
    "right_windows_found_in_left",
    "right_to_left_window_ratio",
    "symmetric_window_ratio",
)


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def _sum16(
    data: bytes,
    start: int,
    end: int,
    exclusions: frozenset[int] = frozenset(),
) -> int:
    words = array("H")
    words.frombytes(memoryview(data)[start:end])
    if sys.byteorder != "big":
        words.byteswap()
    for off in exclusions:
        if start <= off < end and (off - start) % 2 == 0:
            words[(off - start) // 2] = 0
    return sum(words) & 0xFFFF


def _find_runtime_a(data: bytes) -> tuple[str, int, int] | None:
    sz = len(data)
    if sz not in SUPPORTED_FLASH_SIZES:
        return None
    variants = (
        ("sh7058", 0x8204, (0x20000,)),
        ("sh7059", 0x8200, (0x8200, 0x20000)),
    )
    preferred = variants if sz == SH7058_SIZE else (variants[1], variants[0])
    scan_end = min(sz, 0x10000)
    for tag, start, base_excl in preferred:
        words = array("I")
        words.frombytes(memoryview(data)[start:sz])
        if sys.byteorder != "big":
            words.byteswap()
        for off in base_excl:
            if start <= off < sz:
                words[(off - start) // 4] = 0
        total_xor = reduce(xor, words, 0)
        total_sum = sum(words) & 0xFFFFFFFF
        target_s = total_xor
        target_x = (total_sum - 2 * target_s) & 0xFFFFFFFF
        for s_off in range(0x8204, scan_end, 4):
            if _u32(data, s_off) != target_s:
                continue
            for delta in (-16, -12, -8, -4, 4, 8, 12, 16):
                x_off = s_off + delta
                if 0x8204 <= x_off < scan_end and _u32(data, x_off) == target_x:
                    return tag, x_off, s_off
    return None


def _find_runtime_b_end(data: bytes) -> int | None:
    if len(data) not in SUPPORTED_FLASH_SIZES:
        return None
    stored_sum = _u32(data, 0x20404)
    stored_xor = _u32(data, 0x20408)
    acc_sum = 0
    acc_xor = 0
    for off in range(0x2040C, 0x24000, 4):
        word = _u32(data, off)
        acc_sum = (acc_sum + word) & 0xFFFFFFFF
        acc_xor ^= word
        if acc_sum == stored_sum and acc_xor == stored_xor:
            return off + 4
    return None


def extract_app_software_id(data: bytes | bytearray) -> str | None:
    """Extract the application-code SWID at ``DATABASE - 0x11`` in ``[0x20000..0x26000)``."""
    raw = bytes(data)
    if len(raw) < 0x20020:
        return None
    scan_end = min(len(raw), 0x26000)
    idx = raw.find(b"DATABASE", 0x20000, scan_end)
    if idx < 0x20011:
        return None
    token = raw[idx - 0x11 : idx].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    return token if SWID_RE.fullmatch(token) else None


def read_identity(data: bytes | bytearray) -> tuple[str, tuple[str, ...]]:
    """Return the calibration string and the software string of each block."""

    calibration = data[CALIBRATION_OFFSET : CALIBRATION_OFFSET + IDENTITY_WIDTH].decode(
        "ascii", "replace"
    )
    blocks = []
    for marker_offset, marker, offset in IDENTITY_BLOCKS:
        header = data[marker_offset:offset]
        if not header.startswith(marker) and not PART_IDENTITY_HEADER.fullmatch(header):
            blocks.append("")
            continue
        field = data[offset : offset + IDENTITY_WIDTH].split(b"\x00", 1)[0]
        blocks.append(field.decode("ascii", "replace").strip())
    return calibration.strip(), tuple(blocks)


def extract_software_ids(data: bytes | bytearray) -> tuple[str, ...]:
    """Return software identifiers from identity blocks, falling back to fixed offsets."""
    _, raw_ids = read_identity(data)
    found = [item for item in raw_ids if item]
    if found:
        return tuple(dict.fromkeys(found))
    fallback = []
    for off in (0x6F09, 0x7009):
        if off + 11 <= len(data):
            token = (
                data[off : off + 11].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
            )
            if SWID_RE.fullmatch(token):
                fallback.append(token)
    return tuple(dict.fromkeys(fallback))


def audit_checksums(data: bytes, software_ids: tuple[str, ...]) -> ChecksumAudit:
    """Verify factory SUM16 and runtime XOR/SUM domains of an SH7058/SH7059 image."""
    sz = len(data)
    if sz not in SUPPORTED_FLASH_SIZES:
        return ChecksumAudit(
            sum16_a_ok=False,
            sum16_b_ok=False,
            boot_sum16_ok=None,
            vector_sum16_ok=None,
            vector_sum16_retained=False,
            runtime_a_variant=None,
            runtime_a_xor_field=None,
            runtime_a_sum_field=None,
            runtime_b_end=None,
            valid=False,
            failures=("unsupported_flash_size",),
        )

    s16_a = _sum16(data, 0x8202, CALIBRATION_END) == _u16(data, 0x8200)
    s16_b = _sum16(data, CALIBRATION_END + 2, sz) == _u16(data, CALIBRATION_END)
    boot_ok = None
    vec_ok = None
    vec_retained = False
    if sz == SH7059_SIZE:
        boot_ok = _sum16(data, 0x0000, 0x5FFE) == _u16(data, 0x5FFE)
        vec_ok = _sum16(data, 0x6000, 0x8200, frozenset({0x6EFE})) == _u16(data, 0x6EFE)
        if not vec_ok and any(sid in RETAINED_VECTOR_SUM16_IDS for sid in software_ids):
            vec_retained = True

    rt_a = _find_runtime_a(data)
    rt_b_end = _find_runtime_b_end(data)

    failures = []
    if not s16_a:
        failures.append("sum16_a")
    if not s16_b:
        failures.append("sum16_b")
    if boot_ok is False:
        failures.append("boot_sum16")
    if vec_ok is False and not vec_retained:
        failures.append("vector_sum16")
    if rt_a is None:
        failures.append("runtime_a")
    if rt_b_end is None:
        failures.append("runtime_b")

    return ChecksumAudit(
        sum16_a_ok=s16_a,
        sum16_b_ok=s16_b,
        boot_sum16_ok=boot_ok,
        vector_sum16_ok=vec_ok,
        vector_sum16_retained=vec_retained,
        runtime_a_variant=rt_a[0] if rt_a else None,
        runtime_a_xor_field=rt_a[1] if rt_a else None,
        runtime_a_sum_field=rt_a[2] if rt_a else None,
        runtime_b_end=rt_b_end,
        valid=not failures,
        failures=tuple(failures),
    )


def _meaningful(block: bytes, settings: Settings) -> bool:
    counts = Counter(block)
    return (
        len(counts) >= settings.min_distinct_bytes
        and max(counts.values()) / len(block) < settings.max_dominant_fraction
    )


def source_windows(data: bytes, settings: Settings) -> tuple[bytes, ...]:
    width = settings.window_size
    return tuple(
        block
        for start in range(
            settings.code_start,
            len(data) - width + 1,
            settings.source_stride,
        )
        if _meaningful((block := data[start : start + width]), settings)
    )


def target_window_index(data: bytes, settings: Settings) -> set[bytes]:
    width = settings.window_size
    return {
        data[start : start + width]
        for start in range(
            settings.code_start,
            len(data) - width + 1,
            settings.target_stride,
        )
    }


@dataclass
class _DiffAccumulator:
    same: int = 0
    differing: int = 0
    runs: int = 0
    first: int | None = None
    last: int | None = None
    previous_diff: int = -2

    def scan(self, left_slice: bytes, right_slice: bytes, start: int) -> None:
        for offset, (left_byte, right_byte) in enumerate(
            zip(left_slice, right_slice, strict=True), start
        ):
            if left_byte == right_byte:
                self.same += 1
                continue
            self.differing += 1
            if offset != self.previous_diff + 1:
                self.runs += 1
            if self.first is None:
                self.first = offset
            self.last = offset
            self.previous_diff = offset


def _offset_metrics(
    left: bytes,
    right: bytes,
    page_size: int,
) -> tuple[int, int, int, int, int | None, int | None, int, int]:
    compared = min(len(left), len(right))
    pages = compared // page_size
    acc = _DiffAccumulator()
    exact_pages = 0

    for start in range(0, pages * page_size, page_size):
        end = start + page_size
        left_slice = left[start:end]
        right_slice = right[start:end]
        if left_slice == right_slice:
            acc.same += page_size
            exact_pages += 1
            continue
        acc.scan(left_slice, right_slice, start)

    tail_start = pages * page_size
    if tail_start < compared:
        acc.scan(left[tail_start:compared], right[tail_start:compared], tail_start)

    return compared, acc.same, acc.differing, acc.runs, acc.first, acc.last, pages, exact_pages


def _exact_canonical_map(
    families: Mapping[str, Mapping[str, object]] | None,
) -> dict[str, str]:
    exact_canonical: dict[str, str] = {}
    if families is None:
        return exact_canonical
    for row in families.values():
        if row.get("kind") != "exact-code" or not row.get("same_address_inheritance"):
            continue
        canonical = row.get("canonical")
        members = row.get("members")
        if not isinstance(canonical, str) or not isinstance(members, (list, tuple)):
            continue
        for member in members:
            if isinstance(member, str) and member != canonical:
                exact_canonical[member] = canonical
    return exact_canonical


def select_pairs(
    images: dict[str, Image],
    anchors: tuple[str, ...] | list[str] | set[str] | None = None,
    *,
    families: Mapping[str, Mapping[str, object]] | None = None,
) -> list[tuple[str, str]]:
    """Select deterministic comparison pairs: O(K^2) anchor pairs plus O(N*K) anchor pairs."""
    labels = sorted(images)
    if anchors is None:
        return [(left, right) for idx, left in enumerate(labels) for right in labels[idx + 1 :]]
    anchor_list = sorted(set(anchors) & set(images))
    anchor_set = set(anchor_list)
    exact_canonical = _exact_canonical_map(families)
    pairs: set[tuple[str, str]] = {
        (left, right) for idx, left in enumerate(anchor_list) for right in anchor_list[idx + 1 :]
    }
    for label in labels:
        if label in anchor_set:
            continue
        canonical = exact_canonical.get(label)
        if canonical is not None and canonical in images:
            pairs.add((label, canonical) if label < canonical else (canonical, label))
            continue
        size = len(images[label].data)
        for anchor in anchor_list:
            if len(images[anchor].data) == size:
                pairs.add((label, anchor) if label < anchor else (anchor, label))
    return sorted(pairs)


def measure_pairs(
    images: dict[str, Image],
    settings: Settings,
    *,
    anchors: tuple[str, ...] | list[str] | set[str] | None = None,
    families: Mapping[str, Mapping[str, object]] | None = None,
) -> list[PairMetrics]:
    pairs = select_pairs(images, anchors=anchors, families=families)
    partners: dict[str, set[str]] = {}
    for left_label, right_label in pairs:
        partners.setdefault(left_label, set()).add(right_label)
        partners.setdefault(right_label, set()).add(left_label)

    involved = sorted(partners)
    source = {label: source_windows(images[label].data, settings) for label in involved}
    directional = {}
    for target_label in involved:
        index = target_window_index(images[target_label].data, settings)
        for source_label in sorted(partners[target_label]):
            directional[source_label, target_label] = sum(
                block in index for block in source[source_label]
            )

    rows = []
    for left_label, right_label in pairs:
        left = images[left_label].data
        right = images[right_label].data
        (
            compared,
            same,
            differing,
            runs,
            first,
            last,
            pages,
            exact_pages,
        ) = _offset_metrics(left, right, settings.page_size)
        rows.append(
            PairMetrics(
                left=left_label,
                right=right_label,
                left_size=len(left),
                right_size=len(right),
                compared_bytes=compared,
                same_offset_bytes=same,
                differing_bytes=differing,
                differing_runs=runs,
                first_diff=first,
                last_diff=last,
                tail_bytes=abs(len(left) - len(right)),
                exact_pages=exact_pages,
                compared_pages=pages,
                left_code_windows=len(source[left_label]),
                left_windows_found_in_right=directional[left_label, right_label],
                right_code_windows=len(source[right_label]),
                right_windows_found_in_left=directional[right_label, left_label],
            )
        )
    return rows


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _hex_or_empty(value: int | None) -> str:
    return "" if value is None else f"0x{value:06x}"


def render_csv(rows: list[PairMetrics]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        left_ratio = _ratio(row.left_windows_found_in_right, row.left_code_windows)
        right_ratio = _ratio(row.right_windows_found_in_left, row.right_code_windows)
        writer.writerow(
            {
                "left": row.left,
                "right": row.right,
                "left_size": row.left_size,
                "right_size": row.right_size,
                "compared_bytes": row.compared_bytes,
                "same_offset_bytes": row.same_offset_bytes,
                "same_offset_ratio": f"{_ratio(row.same_offset_bytes, row.compared_bytes):.6f}",
                "differing_bytes": row.differing_bytes,
                "differing_runs": row.differing_runs,
                "first_diff": _hex_or_empty(row.first_diff),
                "last_diff": _hex_or_empty(row.last_diff),
                "tail_bytes": row.tail_bytes,
                "exact_pages": row.exact_pages,
                "compared_pages": row.compared_pages,
                "exact_page_ratio": f"{_ratio(row.exact_pages, row.compared_pages):.6f}",
                "left_code_windows": row.left_code_windows,
                "left_windows_found_in_right": row.left_windows_found_in_right,
                "left_to_right_window_ratio": f"{left_ratio:.6f}",
                "right_code_windows": row.right_code_windows,
                "right_windows_found_in_left": row.right_windows_found_in_left,
                "right_to_left_window_ratio": f"{right_ratio:.6f}",
                "symmetric_window_ratio": f"{min(left_ratio, right_ratio):.6f}",
            }
        )
    return output.getvalue()
