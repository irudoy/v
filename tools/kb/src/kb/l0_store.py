"""Unified reader for tracked compact v2 L0 exports.

Reads `function_ranges.csv` (`func_addr,start,len`) and 4-column compacted
`function_references.csv` (`func_addr,ins_addr,ref_addr,ref_type`) with
lossless `-<ref_type>` tombstones for elided deterministic PC-relative ROM
pool reads and branch/call flow references, deriving instruction streams,
call sites, mnemonics, widths, loaded values, and instruction shapes directly
from the registered stock ROM bytes via `kb.sh2`.
"""

from __future__ import annotations

import bisect
import csv
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo, sh2

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
from kb._l0_store_ranges import (  # noqa: F401
    _ADDR_LIMIT,
    _ADDR_RE,
    _POS_INT_RE,
    FLOW_REF_TYPES,
    RAM_LO,
    RANGE_FIELDS,
    REFERENCE_FIELDS,
    REFERENCE_FIELDS_V2,
    ROM_HI,
    SITE_FIELDS,
    TOMBSTONE_READ,
    L0StoreError,
    Reference,
    _addr_in_span,
    _flow_ref_target,
    _is_delayed,
    _iter_range_insns,
    _load_verified_image,
    _load_verified_image_cached,
    _lookup_image,
    _opcode_tables,
    _parse_addr,
    _pool_read_target,
    _RangeIndex,
    _step_at,
    _synthesized_ref,
    _validate_ranges_bounds,
    expand_ranges,
    read_ranges,
    render_ranges_csv,
    render_references_v2_csv,
    resolve_image_bytes,
    validate_ranges_bounds,
)
from kb._l0_store_refs import (  # noqa: F401
    _build_ref_fast,
    _extract_raw_ref_quad,
    _iter_references_from_dir,
    _iter_synthesized_refs,
    _reference_sort_key,
    check_compact_references,
    compact_references,
    expand_references_4col,
    iter_references,
    iter_references_from_dir,
    read_references,
)


def bodies_from_dir(
    export_dir: str | Path,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> dict[int, tuple[int, ...]]:
    """Return `{func_addr: sorted instruction addresses}` from an L0 export directory.

    Fail-closed: requires `image_data` or a resolvable stock ROM image so
    4-byte `movi20`/`movi20s` instructions are never silently mis-stepped.
    """
    export_dir = Path(export_dir)
    ranges = read_ranges(export_dir)
    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    return expand_ranges(ranges, data)


def bodies(
    layout_id: str,
    root: str | Path = repo.ROOT,
    *,
    image_data: bytes | None = None,
) -> dict[int, tuple[int, ...]]:
    """Return `{func_addr: sorted instruction addresses}` for a layout."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return {}
    return bodies_from_dir(root / repo.L0 / layout_id, image_data=image_data, root=root)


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
    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    _validate_ranges_bounds(ranges, len(data), str(export_dir))
    found: dict[int, list[int]] = {}
    for fa, spans in ranges.items():
        for start, length in spans:
            end = start + length
            lo = bisect.bisect_left(wanted, start)
            hi = bisect.bisect_left(wanted, end)
            if lo >= hi:
                continue
            for addr in wanted[lo:hi]:
                if _addr_in_span(addr, start, end, data):
                    found.setdefault(addr, []).append(fa)
    for owners in found.values():
        owners.sort()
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
    _validate_ranges_bounds(ranges, len(data), str(export_dir))
    results: list[tuple[int, int, str]] = []
    for fa, spans in ranges.items():
        if not any(start <= address < start + length for start, length in spans):
            continue
        ordinal = 0
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                if pc == address:
                    word = (data[pc] << 8) | data[pc + 1]
                    next_word = (
                        (data[pc + 2] << 8) | data[pc + 3] if pc + 4 <= start + length else None
                    )
                    if sh2.insn_length(word, next_word) != 4:
                        next_word = None
                    results.append((fa, ordinal, sh2.disasm(word, pc, next_word=next_word)))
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

    Matches `ExportFunctionSignatures.java:98` (`jsr` `0x4n0B` and `bsr` `0xBnnn` only,
    excluding any delay-slot `_jsr`/`_bsr`).
    """
    export_dir = Path(export_dir)
    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    ranges = read_ranges(export_dir)
    _validate_ranges_bounds(ranges, len(data), str(export_dir))
    _, _, _, delayed_table, _, _ = _opcode_tables()
    range_index = _RangeIndex(ranges)
    sites: dict[tuple[str, str], tuple[int, str]] = {}
    for fa, spans in ranges.items():
        fa_hex = f"{fa:08x}"
        ordinal = 0
        for start, length in spans:
            end = start + length
            pc = start
            prev_delayed = range_index.is_delay_slot(start, data, delayed_table, fa)
            while pc < end:
                word = (data[pc] << 8) | data[pc + 1]
                if not prev_delayed:
                    if (word & 0xF0FF) == 0x400B:
                        sites[(fa_hex, f"{pc:08x}")] = (ordinal, "jsr")
                    elif (word & 0xF000) == 0xB000:
                        sites[(fa_hex, f"{pc:08x}")] = (ordinal, "bsr")
                step = _step_at(data, pc, end)
                prev_delayed = bool(delayed_table[word]) and step == 2
                pc += step
                ordinal += 1
    return sites


RefRow = dict[str, int | str]


def _read_refs_for_target(
    ref_path: Path, expected: str
) -> tuple[list[tuple[int, int, str]], set[tuple[int, int, str]]]:
    explicit: list[tuple[int, int, str]] = []
    suppressed: set[tuple[int, int, str]] = set()
    try:
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = tuple(next(reader, ()))
            if header != REFERENCE_FIELDS_V2:
                raise L0StoreError(f"{ref_path}: unexpected header {header!r}")
            for row_num, raw in enumerate(reader, 2):
                context = f"{ref_path}:{row_num}"
                if len(raw) != 4:
                    raise L0StoreError(f"{context}: expected 4 columns, got {len(raw)}")
                if raw[2] != expected:
                    continue
                fa = _parse_addr(raw[0], context)
                ia = _parse_addr(raw[1], context)
                rt = raw[3]
                if not rt:
                    raise L0StoreError(f"{context}: empty ref_type")
                if rt[0] == "-":
                    if len(rt) == 1:
                        raise L0StoreError(f"{context}: invalid tombstone {rt!r}")
                    suppressed.add((fa, ia, rt[1:]))
                else:
                    explicit.append((fa, ia, rt))
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise L0StoreError(f"{ref_path}: cannot read function_references.csv") from error
    return explicit, suppressed


def _collect_synth_refs_to(
    ranges: dict[int, tuple[tuple[int, int], ...]],
    data: bytes,
    address: int,
    suppressed: set[tuple[int, int, str]],
    add_entry: Callable[[int, int, str], None],
) -> None:
    data_len = len(data)
    if address >= ROM_HI or address >= data_len:
        return
    win_lo = max(0, address - 4098)
    win_hi = min(data_len, address + 4094)
    for fa, spans in ranges.items():
        for start, length in spans:
            if start + length <= win_lo or start >= win_hi:
                continue
            for pc in _iter_range_insns(start, length, data):
                if pc < win_lo or pc >= win_hi:
                    continue
                word = (data[pc] << 8) | data[pc + 1]
                synth = _synthesized_ref(word, pc, data_len)
                if (
                    synth is not None
                    and synth[0] == address
                    and (fa, pc, synth[1]) not in suppressed
                ):
                    add_entry(fa, pc, synth[1])


def references_to_from_dir(
    export_dir: str | Path,
    address: int,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> list[RefRow]:
    """Return all L0 references whose `ref_addr == address` in `kb.read` dict format."""
    export_dir = Path(export_dir)
    address &= sh2.MASK
    explicit, suppressed = _read_refs_for_target(
        export_dir / "function_references.csv", f"{address:08x}"
    )

    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    data_len = len(data)
    ranges = read_ranges(export_dir)
    _validate_ranges_bounds(ranges, data_len, str(export_dir))
    mn_table, mn_delay_table, width_table, delayed_table, _, _ = _opcode_tables()
    range_index = _RangeIndex(ranges)
    entries: dict[tuple[int, int, str, str], RefRow] = {}

    def add_entry(fa: int, ia: int, rt: str) -> None:
        if ia < 0 or ia + 2 > data_len:
            raise L0StoreError(f"reference ins_addr {ia:08x} exceeds image size 0x{data_len:x}")
        word = (data[ia] << 8) | data[ia + 1]
        is_delay = range_index.is_delay_slot(ia, data, delayed_table, fa)
        mn = mn_delay_table[word] if is_delay else mn_table[word]
        width = width_table[word] if address < ROM_HI else 0
        if width and address + width <= data_len:
            value = data[address : address + width].hex()
        else:
            width = 0
            value = ""
        entries[(fa, ia, mn, rt)] = {
            "function": fa,
            "site": ia,
            "mnemonic": mn,
            "width": str(width),
            "value": value,
            "type": rt,
        }

    for fa, ia, rt in explicit:
        add_entry(fa, ia, rt)
    _collect_synth_refs_to(ranges, data, address, suppressed, add_entry)
    return [entries[key] for key in sorted(entries)]


def references_to(
    layout_id: str,
    address: int,
    root: str | Path = repo.ROOT,
) -> list[RefRow]:
    """Instructions of L0 that reference `address` (pool reads, data/param refs, calls, jumps)."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return []
    return references_to_from_dir(root / repo.L0 / layout_id, address, root=root)


def _read_explicit_read_refs(
    ref_path: Path,
) -> tuple[list[tuple[int, int, int]], set[tuple[int, int, int]]]:
    explicit_reads: list[tuple[int, int, int]] = []
    suppressed: set[tuple[int, int, int]] = set()
    try:
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = tuple(next(reader, ()))
            if header != REFERENCE_FIELDS_V2:
                raise L0StoreError(f"{ref_path}: unexpected header {header!r}")
            for row_num, raw in enumerate(reader, 2):
                context = f"{ref_path}:{row_num}"
                if len(raw) != 4:
                    raise L0StoreError(f"{context}: expected 4 columns, got {len(raw)}")
                rt = raw[3]
                if rt == TOMBSTONE_READ:
                    suppressed.add(
                        (
                            _parse_addr(raw[0], context),
                            _parse_addr(raw[1], context),
                            _parse_addr(raw[2], context),
                        )
                    )
                elif rt == "read":
                    explicit_reads.append(
                        (
                            _parse_addr(raw[0], context),
                            _parse_addr(raw[1], context),
                            _parse_addr(raw[2], context),
                        )
                    )
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise L0StoreError(f"{ref_path}: cannot read function_references.csv") from error
    return explicit_reads, suppressed


def _find_matching_pools(data: bytes, needle: bytes, rom_limit: int) -> list[int]:
    matching_pools: list[int] = []
    pos = 0
    while True:
        idx = data.find(needle, pos, rom_limit)
        if idx == -1:
            break
        if (idx & 3) == 0:
            matching_pools.append(idx)
        pos = idx + 1
    return matching_pools


def _scan_pool_load_hits(
    ranges: dict[int, tuple[tuple[int, int], ...]],
    data: bytes,
    matching_pools: list[int],
    suppressed: set[tuple[int, int, int]],
    range_index: _RangeIndex,
) -> list[tuple[int, int, int]]:
    if not matching_pools:
        return []
    _, _, _, delayed_table, _, _ = _opcode_tables()
    pool_set = set(matching_pools)
    lo_bound = max(0, matching_pools[0] - 1024)
    hi_bound = matching_pools[-1]
    hits: list[tuple[int, int, int]] = []
    for fa, spans in ranges.items():
        for start, length in spans:
            if start + length <= lo_bound or start >= hi_bound:
                continue
            for pc in _iter_range_insns(start, length, data):
                if pc < lo_bound or pc >= hi_bound:
                    continue
                word = (data[pc] << 8) | data[pc + 1]
                if (word >> 12) != 0xD:
                    continue
                pool = ((pc & ~3) + 4 + (word & 0xFF) * 4) & sh2.MASK
                if (
                    pool in pool_set
                    and (fa, pc, pool) not in suppressed
                    and not range_index.is_delay_slot(pc, data, delayed_table, fa)
                ):
                    hits.append((fa, pc, pool))
    return hits


def _build_literal_ref_rows(
    hits: list[tuple[int, int, int]],
    ranges: dict[int, tuple[tuple[int, int], ...]],
    data: bytes,
    expected: str,
) -> list[RefRow]:
    ord_cache: dict[int, dict[int, int]] = {}
    for fa, _ia, _pool in hits:
        if fa in ord_cache:
            continue
        spans = ranges.get(fa)
        if spans is None:
            raise L0StoreError(f"reference function {fa:08x} is absent from ranges")
        ord_map: dict[int, int] = {}
        ordinal = 0
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                ord_map[pc] = ordinal
                ordinal += 1
        ord_cache[fa] = ord_map

    found_v2: dict[tuple[int, int, int, str, int], RefRow] = {}
    for fa, ia, pool in hits:
        ord_map = ord_cache[fa]
        if ia not in ord_map:
            raise L0StoreError(f"reference ins_addr {ia:08x} is outside body of {fa:08x}")
        ordinal = ord_map[ia]
        found_v2[(fa, ia, ordinal, "mov.l", pool)] = {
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


def literal_references_to_from_dir(
    export_dir: str | Path,
    value: int,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> list[RefRow]:
    """Exact exported 32-bit ROM `mov.l` `read` values matching `value`."""
    export_dir = Path(export_dir)
    value &= sh2.MASK
    expected = f"{value:08x}"
    explicit_reads, suppressed = _read_explicit_read_refs(export_dir / "function_references.csv")

    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    data_len = len(data)
    ranges = read_ranges(export_dir)
    _validate_ranges_bounds(ranges, data_len, str(export_dir))
    mn_table, _, _, delayed_table, _, _ = _opcode_tables()
    range_index = _RangeIndex(ranges)
    needle = value.to_bytes(4, "big")

    hits: list[tuple[int, int, int]] = []
    for fa, ia, ra in explicit_reads:
        if ra < ROM_HI and ra + 4 <= data_len and data[ra : ra + 4] == needle:
            if ia < 0 or ia + 2 > data_len:
                raise L0StoreError(f"reference ins_addr {ia:08x} exceeds image size 0x{data_len:x}")
            word = (data[ia] << 8) | data[ia + 1]
            if mn_table[word] == "mov.l" and not range_index.is_delay_slot(
                ia, data, delayed_table, fa
            ):
                hits.append((fa, ia, ra))

    matching_pools = _find_matching_pools(data, needle, min(data_len, ROM_HI))
    hits.extend(_scan_pool_load_hits(ranges, data, matching_pools, suppressed, range_index))
    if not hits:
        return []
    return _build_literal_ref_rows(hits, ranges, data, expected)


def literal_references_to(
    layout_id: str,
    value: int,
    root: str | Path = repo.ROOT,
) -> list[RefRow]:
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
    _validate_ranges_bounds(ranges, len(data), str(export_dir))
    tokens: dict[str, tuple[str, ...]] = {}
    for fa, spans in ranges.items():
        shapes = []
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                word = (data[pc] << 8) | data[pc + 1]
                shapes.append(sh2.token_shape(word))
        tokens[f"{fa:08x}"] = tuple(shapes)
    return tokens
