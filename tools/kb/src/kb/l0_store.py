"""Unified reader for tracked L0 exports (both v1 and compact v2 layouts).

Supports both the legacy v1 format (`function_tokens.csv`, `function_sites.csv`,
8-column `function_references.csv`) and the compact v2 format
(`function_ranges.csv`, derived call sites, 4-column `function_references.csv`
with lossless `-read` tombstones for elided PC-relative ROM pool reads).
"""

from __future__ import annotations

import bisect
from collections import defaultdict
import csv
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import io
from pathlib import Path
import re
import tomllib
from typing import Iterable, Iterator

from kb import repo, sh2

# Bounds copied from tools/ghidra/ExportFunctionSignatures.java.
ROM_HI = 0x180000
RAM_LO = 0xFFFE8000

RANGE_FIELDS = ("func_addr", "start", "len")
REFERENCE_FIELDS_V1 = (
    "func_addr",
    "ins_addr",
    "ordinal",
    "mnemonic",
    "ref_addr",
    "width",
    "value_hex",
    "ref_type",
)
REFERENCE_FIELDS_V2 = ("func_addr", "ins_addr", "ref_addr", "ref_type")
SITE_FIELDS = ("func_addr", "ins_addr", "ordinal", "mnemonic")
TOMBSTONE_READ = "-read"

_ADDR_RE = re.compile(r"^[0-9a-f]{8}$")


class L0StoreError(repo.KbError, ValueError):
    """Raised when an L0 export or image input is malformed or inconsistent."""


@dataclass(frozen=True, slots=True)
class Reference:
    """One reconstructed 8-column instruction reference."""

    func_addr: str
    ins_addr: str
    ordinal: int | None
    mnemonic: str
    ref_addr: str
    width: int
    value_hex: str
    ref_type: str

    def to_csv_row(self) -> tuple[str, ...]:
        return (
            self.func_addr,
            self.ins_addr,
            "" if self.ordinal is None else str(self.ordinal),
            self.mnemonic,
            self.ref_addr,
            str(self.width),
            self.value_hex,
            self.ref_type,
        )


def _is_delayed(word: int) -> bool:
    """Fast equivalent of `sh2.decode(word, 0).delayed`."""
    if word == 0x000B or word == 0x002B:
        return True
    top = word >> 12
    if top == 0xA or top == 0xB:
        return True
    if top == 0x8:
        return ((word >> 8) & 0xF) in (0xD, 0xF)
    masked = word & 0xF0FF
    return masked in (0x0003, 0x0023, 0x400B, 0x402B)


def _pool_read_target(word: int, pc: int, data_len: int) -> int | None:
    """Target ROM address of a trivial PC-relative `mov.w`/`mov.l` pool read, or None."""
    top = word >> 12
    if top == 0x9:
        pool = (pc + 4 + (word & 0xFF) * 2) & sh2.MASK
        if pool < ROM_HI and pool + 2 <= data_len:
            return pool
    elif top == 0xD:
        pool = ((pc & ~3) + 4 + (word & 0xFF) * 4) & sh2.MASK
        if pool < ROM_HI and pool + 4 <= data_len:
            return pool
    return None


def _iter_range_insns(start: int, length: int, image_data: bytes | None) -> Iterator[int]:
    """Yield instruction start addresses inside one byte range `[start, start + length)`."""
    end = start + length
    if image_data is None:
        yield from range(start, end, 2)
        return
    data_len = len(image_data)
    pc = start
    while pc < end:
        yield pc
        if pc + 2 <= data_len:
            word = (image_data[pc] << 8) | image_data[pc + 1]
            step = sh2.insn_length(word)
            if pc + step > end:
                step = end - pc
        else:
            step = 2
        pc += step


def _parse_addr(text: str, context: str) -> int:
    if not _ADDR_RE.fullmatch(text):
        raise L0StoreError(f"{context}: invalid 8-hex address {text!r}")
    return int(text, 16)


@lru_cache(maxsize=16)
def _load_verified_image(path: Path, expected_sha256: str) -> bytes:
    try:
        data = path.read_bytes()
    except OSError as error:
        raise L0StoreError(f"{path}: cannot read ROM image") from error
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise L0StoreError(
            f"{path}: image digest {digest} differs from expected {expected_sha256}"
        )
    return data


def resolve_image_bytes(export_dir: str | Path, root: str | Path = repo.ROOT) -> bytes:
    """Resolve and verify the ROM image bytes corresponding to an L0 export directory."""
    export_dir = Path(export_dir)
    root = Path(root)
    manifest_path = export_dir / "manifest.toml"
    catalog = repo.images(root, include_parked=True)

    if manifest_path.is_file():
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise L0StoreError(f"{manifest_path}: cannot read manifest") from error
        image_name = manifest.get("image")
        if not image_name or image_name not in catalog:
            raise L0StoreError(
                f"{manifest_path}: unknown ROM image {image_name!r}"
            )
        image = catalog[image_name]
        recorded_sha = manifest.get("image_sha256")
        if recorded_sha is not None and recorded_sha != image.sha256:
            raise L0StoreError(
                f"{manifest_path}: image_sha256 {recorded_sha} differs from catalog {image.sha256}"
            )
        return _load_verified_image(image.path.resolve(), image.sha256)

    layouts = repo.layouts(root)
    if export_dir.name in layouts:
        image_name = layouts[export_dir.name].image
        image = catalog[image_name]
        return _load_verified_image(image.path.resolve(), image.sha256)

    raise L0StoreError(
        f"{export_dir}: cannot resolve ROM image (no manifest.toml and unknown layout name)"
    )


def _maybe_image_bytes(
    export_dir: Path, image_data: bytes | None, root: str | Path
) -> bytes | None:
    if image_data is not None:
        return image_data
    if (export_dir / "manifest.toml").is_file():
        return resolve_image_bytes(export_dir, root)
    root_path = Path(root)
    if (root_path / repo.HOMOLOGY).is_file() and export_dir.name in repo.layouts(root_path):
        return resolve_image_bytes(export_dir, root_path)
    return None


def ranges_from_tokens(export_dir: str | Path) -> dict[int, tuple[tuple[int, int], ...]]:
    """Collapse v1 `function_tokens.csv` instruction rows into maximal `(start, len)` ranges."""
    path = Path(export_dir) / "function_tokens.csv"
    by_func: dict[int, list[tuple[int, int]]] = defaultdict(list)
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if not {"func_addr", "ins_addr", "mnemonic"} <= set(reader.fieldnames or ()):
                raise L0StoreError(f"{path}: unexpected function_tokens.csv header")
            for row_num, row in enumerate(reader, 2):
                context = f"{path}:{row_num}"
                fa = _parse_addr(row["func_addr"], context)
                ia = _parse_addr(row["ins_addr"], context)
                base_mn = row["mnemonic"].lstrip("_")
                insn_len = 4 if base_mn in ("movi20", "movi20s") else 2
                by_func[fa].append((ia, insn_len))
    except OSError as error:
        raise L0StoreError(f"{path}: cannot read function_tokens.csv") from error

    result: dict[int, tuple[tuple[int, int], ...]] = {}
    for fa in sorted(by_func):
        items = sorted(by_func[fa])
        merged: list[tuple[int, int]] = []
        for ia, insn_len in items:
            if merged:
                prev_start, prev_len = merged[-1]
                prev_end = prev_start + prev_len
                if ia == prev_end:
                    merged[-1] = (prev_start, prev_len + insn_len)
                    continue
                if ia < prev_end:
                    raise L0StoreError(
                        f"{path}: overlapping instructions in {fa:08x} at {ia:08x}"
                    )
            merged.append((ia, insn_len))
        result[fa] = tuple(merged)
    return result


def read_ranges(export_dir: str | Path) -> dict[int, tuple[tuple[int, int], ...]]:
    """Read `{func_addr: ((start, len), ...)}` from `function_ranges.csv` or v1 tokens.

    Validates that every range has `len > 0`, `len % 2 == 0`, and that ranges
    within each function are strictly sorted, non-overlapping, and maximal
    (non-adjacent).
    """
    export_dir = Path(export_dir)
    ranges_path = export_dir / "function_ranges.csv"
    if not ranges_path.is_file():
        if (export_dir / "function_tokens.csv").is_file():
            return ranges_from_tokens(export_dir)
        raise L0StoreError(
            f"{export_dir}: missing both function_ranges.csv and function_tokens.csv"
        )

    by_func: dict[int, list[tuple[int, int]]] = {}
    try:
        with ranges_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = next(reader, None)
            if header is None or tuple(header) != RANGE_FIELDS:
                raise L0StoreError(
                    f"{ranges_path}: header {header!r}; expected {list(RANGE_FIELDS)}"
                )
            for row_num, raw in enumerate(reader, 2):
                context = f"{ranges_path}:{row_num}"
                if len(raw) != 3:
                    raise L0StoreError(f"{context}: expected 3 columns, got {len(raw)}")
                fa = _parse_addr(raw[0], context)
                start = _parse_addr(raw[1], context)
                try:
                    length = int(raw[2])
                except ValueError as error:
                    raise L0StoreError(
                        f"{context}: len must be a decimal integer, got {raw[2]!r}"
                    ) from error
                if length <= 0 or (length & 1) != 0:
                    raise L0StoreError(
                        f"{context}: invalid range length {length} (must be positive and even)"
                    )
                entries = by_func.setdefault(fa, [])
                if entries:
                    prev_start, prev_len = entries[-1]
                    prev_end = prev_start + prev_len
                    if start < prev_start:
                        raise L0StoreError(
                            f"{context}: unsorted range {start:08x} after {prev_start:08x} "
                            f"in function {fa:08x}"
                        )
                    if start < prev_end:
                        raise L0StoreError(
                            f"{context}: overlapping range {start:08x} inside "
                            f"[{prev_start:08x}, {prev_end:08x}) in function {fa:08x}"
                        )
                    if start == prev_end:
                        raise L0StoreError(
                            f"{context}: adjacent non-maximal range {start:08x} touches "
                            f"[{prev_start:08x}, {prev_end:08x}) in function {fa:08x}"
                        )
                entries.append((start, length))
    except OSError as error:
        raise L0StoreError(f"{ranges_path}: cannot read function_ranges.csv") from error

    return {fa: tuple(by_func[fa]) for fa in sorted(by_func)}


def expand_ranges(
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes | None = None,
) -> dict[int, tuple[int, ...]]:
    """Expand `{func_addr: ((start, len), ...)}` into `{func_addr: (ins_addr, ...)}`."""
    result: dict[int, tuple[int, ...]] = {}
    for fa, spans in ranges.items():
        addrs: list[int] = []
        for start, length in spans:
            addrs.extend(_iter_range_insns(start, length, image_data))
        result[fa] = tuple(addrs)
    return result


def bodies_from_dir(
    export_dir: str | Path,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> dict[int, tuple[int, ...]]:
    """Return `{func_addr: sorted instruction addresses}` from an L0 export directory."""
    export_dir = Path(export_dir)
    if (export_dir / "function_ranges.csv").is_file():
        ranges = read_ranges(export_dir)
        data = _maybe_image_bytes(export_dir, image_data, root)
        return expand_ranges(ranges, data)
    tokens_path = export_dir / "function_tokens.csv"
    if tokens_path.is_file():
        by_func: dict[int, list[int]] = defaultdict(list)
        try:
            with tokens_path.open(newline="", encoding="utf-8") as source:
                for row in csv.DictReader(source):
                    by_func[int(row["func_addr"], 16)].append(int(row["ins_addr"], 16))
        except (OSError, KeyError, ValueError) as error:
            raise L0StoreError(f"{tokens_path}: cannot read function_tokens.csv") from error
        return {fa: tuple(sorted(addrs)) for fa, addrs in sorted(by_func.items())}
    raise L0StoreError(
        f"{export_dir}: missing both function_ranges.csv and function_tokens.csv"
    )


def bodies(layout_id: str, root: str | Path = repo.ROOT) -> dict[int, tuple[int, ...]]:
    """Return `{func_addr: sorted instruction addresses}` for a layout."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}
    return bodies_from_dir(root / repo.L0 / layout_id, root=root)


def owners_of_addresses_from_dir(
    export_dir: str | Path,
    addresses: Iterable[int],
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> dict[int, list[int]]:
    """Return `{address: sorted owning function entries}` for queried addresses."""
    wanted = sorted(set(addresses))
    if not wanted:
        return {}
    export_dir = Path(export_dir)
    ranges = read_ranges(export_dir)
    data = _maybe_image_bytes(export_dir, image_data, root)
    found: dict[int, list[int]] = {}
    for fa, spans in ranges.items():
        for start, length in spans:
            end = start + length
            lo = bisect.bisect_left(wanted, start)
            hi = bisect.bisect_left(wanted, end)
            if lo >= hi:
                continue
            candidates = [a for a in wanted[lo:hi] if ((a - start) & 1) == 0]
            if not candidates:
                continue
            if data is None:
                matched = candidates
            else:
                insns = set(_iter_range_insns(start, length, data))
                matched = [a for a in candidates if a in insns]
            for addr in matched:
                found.setdefault(addr, []).append(fa)
    for addr in found:
        found[addr].sort()
    return found


def owners_of_addresses(
    layout_id: str,
    addresses: Iterable[int],
    root: str | Path = repo.ROOT,
) -> dict[int, list[int]]:
    """Return `{address: sorted owning function entries}` for queried addresses."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}
    return owners_of_addresses_from_dir(root / repo.L0 / layout_id, addresses, root=root)


def instructions_at_from_dir(
    export_dir: str | Path,
    address: int,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> list[tuple[int, int, str]]:
    """Return `[(func_entry, ordinal, disasm)]` for every function owning `address`."""
    export_dir = Path(export_dir)
    ranges = read_ranges(export_dir)
    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    results: list[tuple[int, int, str]] = []
    for fa, spans in ranges.items():
        if not any(start <= address < start + length for start, length in spans):
            continue
        ordinal = 0
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                if pc == address:
                    word = (data[pc] << 8) | data[pc + 1]
                    results.append((fa, ordinal, sh2.disasm(word, pc)))
                ordinal += 1
    results.sort()
    return results


def instructions_at(
    layout_id: str,
    address: int,
    root: str | Path = repo.ROOT,
) -> list[tuple[int, int, str]]:
    """Return `[(func_entry, ordinal, disasm)]` for every L0 function owning `address`."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return []
    return instructions_at_from_dir(root / repo.L0 / layout_id, address, root=root)


def derive_sites(
    export_dir: str | Path,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> dict[tuple[str, str], tuple[int, str]]:
    """Derive `{(func_addr_hex, ins_addr_hex): (ordinal, mnemonic)}` for `jsr` and `bsr`.

    Matches `ExportFunctionSignatures.java:98` (`jsr` `0x4n0B` and `bsr` `0xBnnn` only).
    """
    export_dir = Path(export_dir)
    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    ranges = read_ranges(export_dir)
    sites: dict[tuple[str, str], tuple[int, str]] = {}
    for fa, spans in ranges.items():
        fa_hex = f"{fa:08x}"
        ordinal = 0
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                word = (data[pc] << 8) | data[pc + 1]
                if (word & 0xF0FF) == 0x400B:
                    sites[(fa_hex, f"{pc:08x}")] = (ordinal, "jsr")
                elif (word & 0xF000) == 0xB000:
                    sites[(fa_hex, f"{pc:08x}")] = (ordinal, "bsr")
                ordinal += 1
    return sites


def _extract_raw_ref_quad(row) -> tuple[int, int, int, str]:
    if isinstance(row, Reference):
        return (
            int(row.func_addr, 16),
            int(row.ins_addr, 16),
            int(row.ref_addr, 16),
            row.ref_type,
        )
    if isinstance(row, dict):
        return (
            int(row["func_addr"], 16),
            int(row["ins_addr"], 16),
            int(row["ref_addr"], 16),
            row["ref_type"],
        )
    if len(row) == 8:
        fa, ia, _ord, _mn, ra, _w, _val, rt = row
    elif len(row) == 4:
        fa, ia, ra, rt = row
    else:
        raise L0StoreError(f"unsupported reference row shape of length {len(row)}")
    return (
        fa if isinstance(fa, int) else int(fa, 16),
        ia if isinstance(ia, int) else int(ia, 16),
        ra if isinstance(ra, int) else int(ra, 16),
        rt,
    )


def compact_references(
    raw_rows: Iterable,
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes,
) -> list[tuple[str, str, str, str]]:
    """Compact full instruction references to 4 columns with lossless `-read` tombstones.

    Elides trivial PC-relative ROM pool `read` rows (`0x9xxx` / `0xDxxx` with
    target `< ROM_HI`). If a PC-relative pool load lacks that `read` row in
    `raw_rows`, emits a `-read` tombstone so expansion is 100% lossless.
    """
    data_len = len(image_data)
    expected_pool: dict[tuple[int, int], int] = {}
    for fa, spans in ranges.items():
        for start, length in spans:
            for pc in _iter_range_insns(start, length, image_data):
                if pc + 2 > data_len:
                    continue
                word = (image_data[pc] << 8) | image_data[pc + 1]
                pool = _pool_read_target(word, pc, data_len)
                if pool is not None:
                    expected_pool[(fa, pc)] = pool

    seen_pool_reads: set[tuple[int, int]] = set()
    kept: set[tuple[str, str, str, str]] = set()
    for row in raw_rows:
        fa, ia, ra, rt = _extract_raw_ref_quad(row)
        exp = expected_pool.get((fa, ia))
        if exp is not None and ra == exp and rt == "read":
            seen_pool_reads.add((fa, ia))
            continue
        kept.add((f"{fa:08x}", f"{ia:08x}", f"{ra:08x}", rt))

    for (fa, ia), pool in expected_pool.items():
        if (fa, ia) not in seen_pool_reads:
            kept.add((f"{fa:08x}", f"{ia:08x}", f"{pool:08x}", TOMBSTONE_READ))

    return sorted(kept)


def _reconstruct_ref(
    fa: int,
    ia: int,
    ra: int,
    rt: str,
    image_data: bytes,
    all_ins: set[int],
    ordinal: int | None,
) -> Reference:
    word = (image_data[ia] << 8) | image_data[ia + 1]
    base_mn = sh2.mnemonic(word)
    is_delay = (
        ia >= 2
        and (ia - 2) in all_ins
        and _is_delayed((image_data[ia - 2] << 8) | image_data[ia - 1])
    )
    mn = f"_{base_mn}" if is_delay else base_mn
    width = sh2.reference_width(mn) if ra < ROM_HI else 0
    if width > 0 and ra + width <= len(image_data):
        value_hex = image_data[ra : ra + width].hex()
    else:
        width = 0
        value_hex = ""
    return Reference(
        func_addr=f"{fa:08x}",
        ins_addr=f"{ia:08x}",
        ordinal=ordinal,
        mnemonic=mn,
        ref_addr=f"{ra:08x}",
        width=width,
        value_hex=value_hex,
        ref_type=rt,
    )


def _reference_sort_key(ref: Reference):
    return (
        int(ref.func_addr, 16),
        int(ref.ins_addr, 16),
        -1 if ref.ordinal is None else ref.ordinal,
        ref.mnemonic,
        int(ref.ref_addr, 16),
        ref.width,
        ref.value_hex,
        ref.ref_type,
    )


def expand_references_4col(
    compacted_rows: Iterable,
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes,
    *,
    need_ordinal: bool = True,
    include_pool_reads: bool = True,
) -> tuple[Reference, ...]:
    """Expand 4-column compacted references back into full 8-column `Reference` rows."""
    data_len = len(image_data)
    all_ins: set[int] = set()
    func_ord: dict[int, dict[int, int]] = {}
    pool_candidates: list[tuple[int, int, int, int | None]] = []

    for fa, spans in ranges.items():
        ord_map = {} if need_ordinal else None
        ordinal = 0
        for start, length in spans:
            for pc in _iter_range_insns(start, length, image_data):
                all_ins.add(pc)
                if ord_map is not None:
                    ord_map[pc] = ordinal
                if include_pool_reads and pc + 2 <= data_len:
                    word = (image_data[pc] << 8) | image_data[pc + 1]
                    pool = _pool_read_target(word, pc, data_len)
                    if pool is not None:
                        pool_candidates.append((fa, pc, pool, ordinal if need_ordinal else None))
                ordinal += 1
        if ord_map is not None:
            func_ord[fa] = ord_map

    suppressed: set[tuple[int, int, int]] = set()
    explicit: list[tuple[int, int, int, str]] = []
    for row in compacted_rows:
        fa, ia, ra, rt = _extract_raw_ref_quad(row)
        if rt == TOMBSTONE_READ:
            suppressed.add((fa, ia, ra))
        else:
            explicit.append((fa, ia, ra, rt))

    rebuilt: set[Reference] = set()
    for fa, ia, ra, rt in explicit:
        ordinal: int | None = None
        if need_ordinal:
            ord_map = func_ord.get(fa)
            if ord_map is None or ia not in ord_map:
                raise L0StoreError(
                    f"reference ins_addr {ia:08x} is outside body of function {fa:08x}"
                )
            ordinal = ord_map[ia]
        rebuilt.add(_reconstruct_ref(fa, ia, ra, rt, image_data, all_ins, ordinal))

    if include_pool_reads:
        for fa, ia, pool, ordinal in pool_candidates:
            if (fa, ia, pool) in suppressed:
                continue
            rebuilt.add(_reconstruct_ref(fa, ia, pool, "read", image_data, all_ins, ordinal))

    return tuple(sorted(rebuilt, key=_reference_sort_key))


def _iter_references_from_dir(
    export_dir: Path,
    *,
    data: bytes | None = None,
    ranges: dict[int, tuple[tuple[int, int], ...]] | None = None,
    need_ordinal: bool = False,
    include_pool_reads: bool = True,
    root: str | Path = repo.ROOT,
    sorted_output: bool = False,
) -> Iterator[Reference]:
    ref_path = export_dir / "function_references.csv"
    try:
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = next(reader, None)
            if header is None:
                raise L0StoreError(f"{ref_path}: empty function_references.csv")
            header_tuple = tuple(header)
            if header_tuple == REFERENCE_FIELDS_V1:
                need_data = not include_pool_reads
                img = (
                    (data if data is not None else resolve_image_bytes(export_dir, root))
                    if need_data
                    else None
                )
                img_len = len(img) if img is not None else 0
                for row_num, raw in enumerate(reader, 2):
                    if len(raw) != 8:
                        raise L0StoreError(
                            f"{ref_path}:{row_num}: expected 8 columns, got {len(raw)}"
                        )
                    fa_s, ia_s, ord_s, mn, ra_s, w_s, val_s, rt = raw
                    if not include_pool_reads and rt == "read" and img is not None:
                        ia = int(ia_s, 16)
                        if ia + 2 <= img_len:
                            word = (img[ia] << 8) | img[ia + 1]
                            pool = _pool_read_target(word, ia, img_len)
                            if pool is not None and int(ra_s, 16) == pool:
                                continue
                    yield Reference(
                        func_addr=fa_s,
                        ins_addr=ia_s,
                        ordinal=int(ord_s),
                        mnemonic=mn,
                        ref_addr=ra_s,
                        width=int(w_s),
                        value_hex=val_s,
                        ref_type=rt,
                    )
                return

            if header_tuple != REFERENCE_FIELDS_V2:
                raise L0StoreError(
                    f"{ref_path}: header {header!r}; expected v1 (8-col) or v2 (4-col)"
                )
            raw_v2: list[tuple[str, str, str, str]] = []
            for row_num, raw in enumerate(reader, 2):
                context = f"{ref_path}:{row_num}"
                if len(raw) != 4:
                    raise L0StoreError(f"{context}: expected 4 columns, got {len(raw)}")
                _parse_addr(raw[0], context)
                _parse_addr(raw[1], context)
                _parse_addr(raw[2], context)
                if not raw[3]:
                    raise L0StoreError(f"{context}: empty ref_type")
                raw_v2.append((raw[0], raw[1], raw[2], raw[3]))
    except OSError as error:
        raise L0StoreError(f"{ref_path}: cannot read function_references.csv") from error

    img = data if data is not None else resolve_image_bytes(export_dir, root)
    rng = ranges if ranges is not None else read_ranges(export_dir)
    if sorted_output or need_ordinal:
        yield from expand_references_4col(
            raw_v2,
            rng,
            img,
            need_ordinal=need_ordinal,
            include_pool_reads=include_pool_reads,
        )
        return

    # Fast streaming expansion for need_ordinal=False (still deduplicated).
    yield from expand_references_4col(
        raw_v2,
        rng,
        img,
        need_ordinal=False,
        include_pool_reads=include_pool_reads,
    )


def iter_references(
    layout_id: str,
    root: str | Path = repo.ROOT,
    *,
    data: bytes | None = None,
    ranges: dict[int, tuple[tuple[int, int], ...]] | None = None,
    need_ordinal: bool = False,
    include_pool_reads: bool = True,
) -> Iterator[Reference]:
    """Stream reconstructed `Reference` rows for a layout (both v1 and v2)."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return iter(())
    export_dir = root / repo.L0 / layout_id
    return _iter_references_from_dir(
        export_dir,
        data=data,
        ranges=ranges,
        need_ordinal=need_ordinal,
        include_pool_reads=include_pool_reads,
        root=root,
    )


def read_references(
    export_dir: str | Path,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
    *,
    need_ordinal: bool = True,
    include_pool_reads: bool = True,
) -> tuple[Reference, ...]:
    """Read all reconstructed 8-column `Reference` rows from an L0 export directory."""
    export_dir = Path(export_dir)
    return tuple(
        _iter_references_from_dir(
            export_dir,
            data=image_data,
            need_ordinal=need_ordinal,
            include_pool_reads=include_pool_reads,
            root=root,
            sorted_output=True,
        )
    )


def _is_delay_slot_in_ranges(
    ia: int,
    image_data: bytes,
    ranges: dict[int, tuple[tuple[int, int], ...]],
) -> bool:
    """Check whether `ia - 2` is a delayed transfer instruction in any function range."""
    if ia < 2 or ia > len(image_data):
        return False
    prev_word = (image_data[ia - 2] << 8) | image_data[ia - 1]
    if not _is_delayed(prev_word):
        return False
    target = ia - 2
    for spans in ranges.values():
        for start, length in spans:
            if start <= target < start + length and ((target - start) & 1) == 0:
                if target in _iter_range_insns(start, length, image_data):
                    return True
    return False


def references_to_from_dir(
    export_dir: str | Path,
    address: int,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> list[dict]:
    """Return all L0 references whose `ref_addr == address` in `kb.read` dict format."""
    export_dir = Path(export_dir)
    ref_path = export_dir / "function_references.csv"
    expected = f"{address:08x}"

    with ref_path.open(newline="", encoding="utf-8") as source:
        reader = csv.reader(source)
        header = tuple(next(reader, ()))
        if header == REFERENCE_FIELDS_V1:
            found: list[dict] = []
            for raw in reader:
                if raw[4] == expected:
                    found.append(
                        {
                            "function": int(raw[0], 16),
                            "site": int(raw[1], 16),
                            "mnemonic": raw[3],
                            "width": raw[5],
                            "value": raw[6],
                            "type": raw[7],
                        }
                    )
            return found

        if header != REFERENCE_FIELDS_V2:
            raise L0StoreError(f"{ref_path}: unexpected header {header!r}")

        explicit: list[tuple[int, int, str]] = []
        suppressed: set[tuple[int, int]] = set()
        for raw in reader:
            if raw[2] != expected:
                continue
            fa = int(raw[0], 16)
            ia = int(raw[1], 16)
            rt = raw[3]
            if rt == TOMBSTONE_READ:
                suppressed.add((fa, ia))
            else:
                explicit.append((fa, ia, rt))

    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    data_len = len(data)
    ranges = read_ranges(export_dir)
    entries: dict[tuple[int, int, str, str], dict] = {}

    def add_entry(fa: int, ia: int, rt: str) -> None:
        word = (data[ia] << 8) | data[ia + 1]
        base_mn = sh2.mnemonic(word)
        mn = f"_{base_mn}" if _is_delay_slot_in_ranges(ia, data, ranges) else base_mn
        width = sh2.reference_width(mn) if address < ROM_HI else 0
        if width > 0 and address + width <= data_len:
            value = data[address : address + width].hex()
        else:
            width = 0
            value = ""
        key = (fa, ia, mn, rt)
        entries[key] = {
            "function": fa,
            "site": ia,
            "mnemonic": mn,
            "width": str(width),
            "value": value,
            "type": rt,
        }

    for fa, ia, rt in explicit:
        add_entry(fa, ia, rt)

    # Synthesize PC-relative pool reads that can reach `address` (pc in [address - 1024, address)).
    if address < ROM_HI:
        win_lo = max(0, address - 1024)
        for fa, spans in ranges.items():
            for start, length in spans:
                end = start + length
                if end <= win_lo or start >= address:
                    continue
                for pc in _iter_range_insns(start, length, data):
                    if pc < win_lo or pc >= address or pc + 2 > data_len:
                        continue
                    word = (data[pc] << 8) | data[pc + 1]
                    if _pool_read_target(word, pc, data_len) == address:
                        if (fa, pc) not in suppressed:
                            add_entry(fa, pc, "read")

    return [entries[key] for key in sorted(entries)]


def references_to(
    layout_id: str,
    address: int,
    root: str | Path = repo.ROOT,
) -> list[dict]:
    """Instructions of L0 that reference `address` (pool reads, data/param refs, calls)."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return []
    return references_to_from_dir(root / repo.L0 / layout_id, address, root=root)


def literal_references_to_from_dir(
    export_dir: str | Path,
    value: int,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> list[dict]:
    """Exact exported 32-bit ROM `mov.l` `read` values matching `value`."""
    export_dir = Path(export_dir)
    ref_path = export_dir / "function_references.csv"
    expected = f"{value:08x}"

    with ref_path.open(newline="", encoding="utf-8") as source:
        reader = csv.reader(source)
        header = tuple(next(reader, ()))
        if header == REFERENCE_FIELDS_V1:
            found: dict[tuple[int, int, int, str, int], dict] = {}
            for raw in reader:
                if (
                    raw[5] != "4"
                    or raw[7] != "read"
                    or raw[3] != "mov.l"
                    or raw[6].lower() != expected
                ):
                    continue
                key = (
                    int(raw[0], 16),
                    int(raw[1], 16),
                    int(raw[2]),
                    raw[3],
                    int(raw[4], 16),
                )
                found[key] = {
                    "function": key[0],
                    "site": key[1],
                    "ordinal": key[2],
                    "mnemonic": key[3],
                    "pool": key[4],
                    "width": 4,
                    "value_hex": expected,
                    "ref_type": raw[7],
                }
            return [found[key] for key in sorted(found)]

        if header != REFERENCE_FIELDS_V2:
            raise L0StoreError(f"{ref_path}: unexpected header {header!r}")

        explicit_reads: list[tuple[int, int, int]] = []
        suppressed: set[tuple[int, int, int]] = set()
        for raw in reader:
            rt = raw[3]
            if rt == TOMBSTONE_READ:
                suppressed.add((int(raw[0], 16), int(raw[1], 16), int(raw[2], 16)))
            elif rt == "read":
                explicit_reads.append((int(raw[0], 16), int(raw[1], 16), int(raw[2], 16)))

    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    data_len = len(data)
    ranges = read_ranges(export_dir)
    needle = (value & sh2.MASK).to_bytes(4, "big")
    rom_limit = min(data_len, ROM_HI)

    hits: list[tuple[int, int, int]] = []
    for fa, ia, ra in explicit_reads:
        if ra < ROM_HI and ra + 4 <= data_len and data[ra : ra + 4] == needle:
            word = (data[ia] << 8) | data[ia + 1]
            if sh2.mnemonic(word) == "mov.l" and not _is_delay_slot_in_ranges(ia, data, ranges):
                hits.append((fa, ia, ra))

    # Locate every 4-byte-aligned occurrence of `needle` in ROM and check nearby 0xDxxx loads.
    matching_pools: list[int] = []
    pos = 0
    while True:
        idx = data.find(needle, pos, rom_limit)
        if idx == -1:
            break
        if (idx & 3) == 0:
            matching_pools.append(idx)
        pos = idx + 1

    if matching_pools:
        pool_set = set(matching_pools)
        lo_bound = max(0, matching_pools[0] - 1024)
        hi_bound = matching_pools[-1]
        for fa, spans in ranges.items():
            for start, length in spans:
                end = start + length
                if end <= lo_bound or start >= hi_bound:
                    continue
                for pc in _iter_range_insns(start, length, data):
                    if pc < lo_bound or pc >= hi_bound or pc + 2 > data_len:
                        continue
                    word = (data[pc] << 8) | data[pc + 1]
                    if (word >> 12) != 0xD:
                        continue
                    pool = ((pc & ~3) + 4 + (word & 0xFF) * 4) & sh2.MASK
                    if pool in pool_set and (fa, pc, pool) not in suppressed:
                        if not _is_delay_slot_in_ranges(pc, data, ranges):
                            hits.append((fa, pc, pool))

    if not hits:
        return []

    # Compute exact ordinals only for the matching functions.
    ord_cache: dict[int, dict[int, int]] = {}
    for fa, _ia, _pool in hits:
        if fa in ord_cache:
            continue
        ord_map: dict[int, int] = {}
        ordinal = 0
        for start, length in ranges[fa]:
            for pc in _iter_range_insns(start, length, data):
                ord_map[pc] = ordinal
                ordinal += 1
        ord_cache[fa] = ord_map

    found_v2: dict[tuple[int, int, int, str, int], dict] = {}
    for fa, ia, pool in hits:
        ordinal = ord_cache[fa][ia]
        key = (fa, ia, ordinal, "mov.l", pool)
        found_v2[key] = {
            "function": fa,
            "site": ia,
            "ordinal": ordinal,
            "mnemonic": "mov.l",
            "pool": pool,
            "width": 4,
            "value_hex": expected,
            "ref_type": "read",
        }
    return [found_v2[key] for key in sorted(found_v2)]


def literal_references_to(
    layout_id: str,
    value: int,
    root: str | Path = repo.ROOT,
) -> list[dict]:
    """Exact exported 32-bit ROM `mov.l` `read` values matching `value`."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return []
    return literal_references_to_from_dir(root / repo.L0 / layout_id, value, root=root)


def read_shape_tokens(
    export_dir: str | Path,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> dict[str, tuple[str, ...]]:
    """Return `{func_addr_hex: tuple of sh2.token_shape(word)}` in ordinal order."""
    export_dir = Path(export_dir)
    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    ranges = read_ranges(export_dir)
    tokens: dict[str, tuple[str, ...]] = {}
    for fa, spans in ranges.items():
        shapes = []
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                word = (data[pc] << 8) | data[pc + 1]
                shapes.append(sh2.token_shape(word))
        tokens[f"{fa:08x}"] = tuple(shapes)
    return tokens


def render_ranges_csv(ranges: dict[int, tuple[tuple[int, int], ...]]) -> str:
    """Render canonical `function_ranges.csv` text from `{func_addr: ((start, len), ...)}`."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(RANGE_FIELDS)
    for fa in sorted(ranges):
        fa_hex = f"{fa:08x}"
        for start, length in ranges[fa]:
            writer.writerow((fa_hex, f"{start:08x}", str(length)))
    return out.getvalue()


def render_references_v2_csv(compacted_rows: Iterable[tuple[str, str, str, str]]) -> str:
    """Render canonical 4-column `function_references.csv` text."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(REFERENCE_FIELDS_V2)
    writer.writerows(compacted_rows)
    return out.getvalue()
