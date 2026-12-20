"""Unified reader for tracked L0 exports (both v1 and compact v2 layouts).

Supports both the legacy v1 format (`function_tokens.csv`, `function_sites.csv`,
8-column `function_references.csv`) and the compact v2 format
(`function_ranges.csv`, derived call sites, 4-column `function_references.csv`
with lossless `-<ref_type>` tombstones for elided deterministic PC-relative
ROM pool reads and branch/call flow references).
"""

from __future__ import annotations

import bisect
from collections import defaultdict
import csv
from functools import lru_cache
import hashlib
import io
from pathlib import Path
import re
import struct
import tomllib
from typing import Iterable, Iterator, NamedTuple

from kb import repo, sh2

# Bounds copied from tools/ghidra/ExportFunctionSignatures.java.
ROM_HI = 0x180000
RAM_LO = 0xFFFE8000
_ADDR_LIMIT = 0x100000000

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
FLOW_REF_TYPES = frozenset({"conditional_jump", "unconditional_jump", "unconditional_call"})

_ADDR_RE = re.compile(r"^[0-9a-f]{8}$")
_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
_NONNEG_INT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")


class L0StoreError(repo.KbError, ValueError):
    """Raised when an L0 export or image input is malformed or inconsistent."""


class Reference(NamedTuple):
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


@lru_cache(maxsize=1)
def _opcode_tables() -> tuple[
    tuple[str, ...], tuple[str, ...], bytes, bytes, bytes, tuple[int, ...]
]:
    """Precomputed 65,536-entry tables for O(1) SuperH word lookups.

    `synth_kind`:
      0 = ordinary 2-byte word (no synthesized PC-relative ref)
      1 = `0x9xxx` (`mov.w @(disp, pc), Rn` -> `read`)
      2 = `0xDxxx` (`mov.l @(disp, pc), Rn` -> `read`)
      3 = `bt`/`bf`/`bt/s`/`bf/s` -> `conditional_jump`
      4 = `bra` -> `unconditional_jump`
      5 = `bsr` -> `unconditional_call`
      6 = 4-byte `movi20`/`movi20s` (skip next halfword)
    `synth_disp`: signed byte offset to add to `pc` (or `pc & ~3` for kind 2).
    """
    mn = tuple(sh2.mnemonic(w) for w in range(0x10000))
    mn_delay = tuple("_" + m for m in mn)
    width = bytes(sh2.reference_width(m) for m in mn)
    delayed = bytes(1 if _is_delayed(w) else 0 for w in range(0x10000))
    synth_kind = bytearray(0x10000)
    synth_disp = [0] * 0x10000
    for w in range(0x10000):
        top = w >> 12
        if (w & 0xF00E) == 0x0000:
            synth_kind[w] = 6
        elif top == 0x9:
            synth_kind[w] = 1
            synth_disp[w] = 4 + (w & 0xFF) * 2
        elif top == 0xD:
            synth_kind[w] = 2
            synth_disp[w] = 4 + (w & 0xFF) * 4
        elif top == 0x8 and ((w >> 8) & 0xF) in (0x9, 0xB, 0xD, 0xF):
            synth_kind[w] = 3
            disp = w & 0xFF
            if disp >= 0x80:
                disp -= 0x100
            synth_disp[w] = 4 + disp * 2
        elif top == 0xA:
            synth_kind[w] = 4
            disp = w & 0xFFF
            if disp >= 0x800:
                disp -= 0x1000
            synth_disp[w] = 4 + disp * 2
        elif top == 0xB:
            synth_kind[w] = 5
            disp = w & 0xFFF
            if disp >= 0x800:
                disp -= 0x1000
            synth_disp[w] = 4 + disp * 2
    return mn, mn_delay, width, delayed, bytes(synth_kind), tuple(synth_disp)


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


def _flow_ref_target(word: int, pc: int, data_len: int) -> tuple[int, str] | None:
    """Deterministic `(target, ref_type)` of PC-relative `bt`/`bf`/`bra`/`bsr`, or None."""
    top = word >> 12
    if top == 0xA:
        disp = word & 0xFFF
        if disp >= 0x800:
            disp -= 0x1000
        target = (pc + 4 + disp * 2) & sh2.MASK
        if target < ROM_HI and target < data_len:
            return target, "unconditional_jump"
    elif top == 0xB:
        disp = word & 0xFFF
        if disp >= 0x800:
            disp -= 0x1000
        target = (pc + 4 + disp * 2) & sh2.MASK
        if target < ROM_HI and target < data_len:
            return target, "unconditional_call"
    elif top == 0x8:
        n = (word >> 8) & 0xF
        if n in (0x9, 0xB, 0xD, 0xF):
            disp = word & 0xFF
            if disp >= 0x80:
                disp -= 0x100
            target = (pc + 4 + disp * 2) & sh2.MASK
            if target < ROM_HI and target < data_len:
                return target, "conditional_jump"
    return None


def _synthesized_ref(word: int, pc: int, data_len: int) -> tuple[int, str] | None:
    """Return `(target, ref_type)` if `word` at `pc` has a deterministic PC-relative ref."""
    pool = _pool_read_target(word, pc, data_len)
    if pool is not None:
        return pool, "read"
    return _flow_ref_target(word, pc, data_len)


def _iter_range_insns(start: int, length: int, image_data: bytes) -> Iterator[int]:
    """Yield instruction start addresses inside one byte range `[start, start + length)`."""
    end = start + length
    if start < 0 or end > len(image_data):
        raise L0StoreError(
            f"function range [{start:08x}, {end:08x}) exceeds image size 0x{len(image_data):x}"
        )
    pc = start
    while pc < end:
        yield pc
        word = (image_data[pc] << 8) | image_data[pc + 1]
        step = 4 if (word & 0xF00E) == 0x0000 else 2
        if pc + step > end:
            step = end - pc
        pc += step


def _validate_ranges_bounds(
    ranges: dict[int, tuple[tuple[int, int], ...]],
    data_len: int,
    context: str = "ranges",
) -> None:
    for fa, spans in ranges.items():
        for start, length in spans:
            if start < 0 or length <= 0 or (length & 1) != 0 or start + length > data_len:
                raise L0StoreError(
                    f"{context}: function {fa:08x} range [{start:08x}, {start + length:08x}) "
                    f"out of image bounds (size 0x{data_len:x})"
                )


def _addr_in_span(addr: int, start: int, end: int, data: bytes) -> bool:
    """Return whether `addr` is an instruction start inside `[start, end)`."""
    if not (start <= addr < end) or ((addr - start) & 1) != 0:
        return False
    if addr == start:
        return True
    prev_word = (data[addr - 2] << 8) | data[addr - 1]
    if (prev_word & 0xF00E) != 0x0000:
        return True
    pc = start
    while pc < addr:
        word = (data[pc] << 8) | data[pc + 1]
        pc += 4 if (word & 0xF00E) == 0x0000 else 2
    return pc == addr


class _RangeIndex:
    """O(log R) instruction-membership index across all function ranges."""

    __slots__ = ("_starts", "_ends", "_prefix_max_end", "_ranges")

    def __init__(self, ranges: dict[int, tuple[tuple[int, int], ...]]):
        self._ranges = ranges
        unique = sorted(
            {(start, start + length) for spans in ranges.values() for start, length in spans}
        )
        starts: list[int] = []
        ends: list[int] = []
        prefix_max: list[int] = []
        running_max = -1
        for start, end in unique:
            starts.append(start)
            ends.append(end)
            if end > running_max:
                running_max = end
            prefix_max.append(running_max)
        self._starts = starts
        self._ends = ends
        self._prefix_max_end = prefix_max

    def contains_insn(self, addr: int, data: bytes, hint_func: int | None = None) -> bool:
        if hint_func is not None:
            spans = self._ranges.get(hint_func)
            if spans is not None:
                for start, length in spans:
                    end = start + length
                    if start <= addr < end:
                        if _addr_in_span(addr, start, end, data):
                            return True
                        break
        idx = bisect.bisect_right(self._starts, addr) - 1
        while idx >= 0 and self._prefix_max_end[idx] > addr:
            if _addr_in_span(addr, self._starts[idx], self._ends[idx], data):
                return True
            idx -= 1
        return False

    def is_delay_slot(
        self, ia: int, data: bytes, delayed_table: bytes, hint_func: int | None = None
    ) -> bool:
        if ia < 2 or ia > len(data):
            return False
        prev_word = (data[ia - 2] << 8) | data[ia - 1]
        if not delayed_table[prev_word]:
            return False
        return self.contains_insn(ia - 2, data, hint_func)


def body_filename(export_dir: str | Path) -> str:
    """Return `'function_ranges.csv'` for v2 exports, else `'function_tokens.csv'`."""
    if (Path(export_dir) / "function_ranges.csv").is_file():
        return "function_ranges.csv"
    return "function_tokens.csv"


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
    try:
        catalog = repo.images(root, include_parked=True)
    except (OSError, repo.KbError, ValueError, KeyError) as error:
        raise L0StoreError(f"{root}: cannot load ROM image catalog") from error

    if manifest_path.is_file():
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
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

    if (root / repo.HOMOLOGY).is_file():
        try:
            layouts = repo.layouts(root)
        except (OSError, repo.KbError, ValueError, KeyError) as error:
            raise L0StoreError(f"{root}: cannot load layout registry") from error
        if export_dir.name in layouts:
            image_name = layouts[export_dir.name].image
            if image_name not in catalog:
                raise L0StoreError(f"{export_dir}: unknown ROM image {image_name!r}")
            image = catalog[image_name]
            return _load_verified_image(image.path.resolve(), image.sha256)

    raise L0StoreError(
        f"{export_dir}: cannot resolve ROM image (no manifest.toml and unknown layout name)"
    )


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
                if None in row or any(v is None for v in row.values()):
                    raise L0StoreError(f"{context}: column count differs from header")
                fa = _parse_addr(row["func_addr"], context)
                ia = _parse_addr(row["ins_addr"], context)
                base_mn = row["mnemonic"].lstrip("_")
                insn_len = 4 if base_mn in ("movi20", "movi20s") else 2
                if ia + insn_len > _ADDR_LIMIT:
                    raise L0StoreError(f"{context}: address overflow at {ia:08x}")
                by_func[fa].append((ia, insn_len))
    except (OSError, UnicodeDecodeError, csv.Error) as error:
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

    Validates that every range has canonical decimal `len > 0`, `len % 2 == 0`,
    no 32-bit address overflow (`start + len <= 0x100000000`), and that ranges
    within each function are strictly sorted, non-overlapping, and maximal
    (non-adjacent). Note: odd `func_addr`/`start` values occur in real Ghidra
    SH-2A exports (e.g. `1ek7a:00004f29`) and are permitted as long as `len`
    is positive and even.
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
                if not _POS_INT_RE.fullmatch(raw[2]):
                    raise L0StoreError(
                        f"{context}: len must be a canonical positive decimal integer, "
                        f"got {raw[2]!r}"
                    )
                length = int(raw[2])
                if (length & 1) != 0:
                    raise L0StoreError(
                        f"{context}: invalid range length {length} (must be even)"
                    )
                if start + length > _ADDR_LIMIT:
                    raise L0StoreError(
                        f"{context}: range [{start:08x}, {start + length:x}) overflows 32-bit space"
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
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise L0StoreError(f"{ranges_path}: cannot read function_ranges.csv") from error

    return {fa: tuple(by_func[fa]) for fa in sorted(by_func)}


def expand_ranges(
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes,
) -> dict[int, tuple[int, ...]]:
    """Expand `{func_addr: ((start, len), ...)}` into `{func_addr: (ins_addr, ...)}`."""
    _validate_ranges_bounds(ranges, len(image_data))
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
    """Return `{func_addr: sorted instruction addresses}` from an L0 export directory.

    Fail-closed on v2 (`function_ranges.csv`): requires `image_data` or a
    resolvable stock ROM image so 4-byte `movi20`/`movi20s` instructions are
    never silently mis-stepped.
    """
    export_dir = Path(export_dir)
    if (export_dir / "function_ranges.csv").is_file():
        ranges = read_ranges(export_dir)
        data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
        return expand_ranges(ranges, data)
    tokens_path = export_dir / "function_tokens.csv"
    if tokens_path.is_file():
        by_func: dict[int, list[int]] = defaultdict(list)
        try:
            with tokens_path.open(newline="", encoding="utf-8") as source:
                reader = csv.DictReader(source)
                if not {"func_addr", "ins_addr"} <= set(reader.fieldnames or ()):
                    raise L0StoreError(f"{tokens_path}: unexpected function_tokens.csv header")
                for row_num, row in enumerate(reader, 2):
                    context = f"{tokens_path}:{row_num}"
                    if None in row or any(v is None for v in row.values()):
                        raise L0StoreError(f"{context}: column count differs from header")
                    fa = _parse_addr(row["func_addr"], context)
                    ia = _parse_addr(row["ins_addr"], context)
                    by_func[fa].append(ia)
        except (OSError, UnicodeDecodeError, csv.Error) as error:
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
    if (export_dir / "function_ranges.csv").is_file():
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
        for addr in found:
            found[addr].sort()
        return found

    if (export_dir / "function_tokens.csv").is_file():
        wanted_set = set(wanted)
        found_v1: dict[int, set[int]] = {}
        tokens_path = export_dir / "function_tokens.csv"
        try:
            with tokens_path.open(newline="", encoding="utf-8") as source:
                reader = csv.DictReader(source)
                if not {"func_addr", "ins_addr"} <= set(reader.fieldnames or ()):
                    raise L0StoreError(f"{tokens_path}: unexpected function_tokens.csv header")
                for row_num, row in enumerate(reader, 2):
                    context = f"{tokens_path}:{row_num}"
                    if None in row or any(v is None for v in row.values()):
                        raise L0StoreError(f"{context}: column count differs from header")
                    ia = _parse_addr(row["ins_addr"], context)
                    if ia in wanted_set:
                        fa = _parse_addr(row["func_addr"], context)
                        found_v1.setdefault(ia, set()).add(fa)
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise L0StoreError(f"{tokens_path}: cannot read function_tokens.csv") from error
        return {addr: sorted(funcs) for addr, funcs in sorted(found_v1.items())}

    raise L0StoreError(
        f"{export_dir}: missing both function_ranges.csv and function_tokens.csv"
    )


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
    data_len = len(data)
    results: list[tuple[int, int, str]] = []
    for fa, spans in ranges.items():
        if not any(start <= address < start + length for start, length in spans):
            continue
        ordinal = 0
        for start, length in spans:
            for pc in _iter_range_insns(start, length, data):
                if pc == address:
                    word = (data[pc] << 8) | data[pc + 1]
                    next_word = None
                    if sh2.insn_length(word) == 4 and pc + 4 <= data_len:
                        next_word = (data[pc + 2] << 8) | data[pc + 3]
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
                step = 4 if (word & 0xF00E) == 0x0000 else 2
                prev_delayed = bool(delayed_table[word]) and step == 2
                if pc + step > end:
                    step = end - pc
                pc += step
                ordinal += 1
    return sites


def _extract_raw_ref_quad(row) -> tuple[int, int, int, str]:
    if isinstance(row, Reference):
        return (
            _parse_addr(row.func_addr, "reference.func_addr"),
            _parse_addr(row.ins_addr, "reference.ins_addr"),
            _parse_addr(row.ref_addr, "reference.ref_addr"),
            row.ref_type,
        )
    if isinstance(row, dict):
        try:
            fa_s = row["func_addr"]
            ia_s = row["ins_addr"]
            ra_s = row["ref_addr"]
            rt = row["ref_type"]
        except KeyError as error:
            raise L0StoreError(f"reference dict missing required key {error}") from error
        if not isinstance(rt, str):
            raise L0StoreError(f"invalid ref_type {rt!r}")
        return (
            _parse_addr(fa_s, "reference.func_addr"),
            _parse_addr(ia_s, "reference.ins_addr"),
            _parse_addr(ra_s, "reference.ref_addr"),
            rt,
        )
    if isinstance(row, (tuple, list)):
        if len(row) == 8:
            fa, ia, _ord, _mn, ra, _w, _val, rt = row
        elif len(row) == 4:
            fa, ia, ra, rt = row
        else:
            raise L0StoreError(f"unsupported reference row shape of length {len(row)}")
        if not isinstance(rt, str):
            raise L0StoreError(f"invalid ref_type {rt!r}")
        return (
            fa if isinstance(fa, int) else _parse_addr(fa, "reference.func_addr"),
            ia if isinstance(ia, int) else _parse_addr(ia, "reference.ins_addr"),
            ra if isinstance(ra, int) else _parse_addr(ra, "reference.ref_addr"),
            rt,
        )
    raise L0StoreError(f"unsupported reference row type {type(row).__name__}")


def compact_references(
    raw_rows: Iterable,
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes,
) -> list[tuple[str, str, str, str]]:
    """Compact full instruction references to 4 columns with lossless `-<type>` tombstones.

    Elides deterministic PC-relative ROM pool `read` rows (`0x9xxx`/`0xDxxx`
    with target `< ROM_HI`) and PC-relative flow rows (`bt`/`bf`/`bt/s`/`bf/s`
    -> `conditional_jump`, `bra` -> `unconditional_jump`, `bsr` ->
    `unconditional_call` with target `< ROM_HI`). If a PC-relative instruction
    lacks its expected reference in `raw_rows`, emits a `-<ref_type>` tombstone
    so expansion is 100% lossless. Rejects raw rows whose `ref_type` starts
    with `"-"`.
    """
    data_len = len(image_data)
    _validate_ranges_bounds(ranges, data_len)

    expected: dict[tuple[int, int], tuple[int, str]] = {}
    for fa, spans in ranges.items():
        for start, length in spans:
            end = start + length
            pc = start
            while pc < end:
                word = (image_data[pc] << 8) | image_data[pc + 1]
                synth = _synthesized_ref(word, pc, data_len)
                if synth is not None:
                    expected[(fa, pc)] = synth
                step = 4 if (word & 0xF00E) == 0x0000 else 2
                if pc + step > end:
                    step = end - pc
                pc += step

    seen: set[tuple[int, int]] = set()
    kept: set[tuple[str, str, str, str]] = set()
    for row in raw_rows:
        fa, ia, ra, rt = _extract_raw_ref_quad(row)
        if not rt or rt.startswith("-"):
            raise L0StoreError(
                f"invalid raw ref_type {rt!r} at {fa:08x}:{ia:08x} "
                "(empty or tombstone ref_type is not allowed as raw input)"
            )
        exp = expected.get((fa, ia))
        if exp is not None and ra == exp[0] and rt == exp[1]:
            seen.add((fa, ia))
            continue
        kept.add((f"{fa:08x}", f"{ia:08x}", f"{ra:08x}", rt))

    for (fa, ia), (target, exp_rt) in expected.items():
        if (fa, ia) not in seen:
            kept.add((f"{fa:08x}", f"{ia:08x}", f"{target:08x}", f"-{exp_rt}"))

    return sorted(kept)


def _reference_sort_key(ref: Reference):
    # 8-char lowercase hex strings sort identically to uint32 values.
    return (
        ref.func_addr,
        ref.ins_addr,
        -1 if ref.ordinal is None else ref.ordinal,
        ref.mnemonic,
        ref.ref_addr,
        ref.width,
        ref.value_hex,
        ref.ref_type,
    )


def _build_ref_fast(
    fa_s: str,
    ia_s: str,
    ia: int,
    ra_s: str,
    ra: int,
    rt: str,
    image_data: bytes,
    data_len: int,
    is_delay: bool,
    ordinal: int | None,
    mn_table: tuple[str, ...],
    mn_delay_table: tuple[str, ...],
    width_table: bytes,
) -> Reference:
    if ia < 0 or ia + 2 > data_len:
        raise L0StoreError(f"reference ins_addr {ia:08x} exceeds image size 0x{data_len:x}")
    word = (image_data[ia] << 8) | image_data[ia + 1]
    mn = mn_delay_table[word] if is_delay else mn_table[word]
    if ra < ROM_HI:
        width = width_table[word]
        if width and ra + width <= data_len:
            value_hex = image_data[ra : ra + width].hex()
        else:
            width = 0
            value_hex = ""
    else:
        width = 0
        value_hex = ""
    return Reference(
        func_addr=fa_s,
        ins_addr=ia_s,
        ordinal=ordinal,
        mnemonic=mn,
        ref_addr=ra_s,
        width=width,
        value_hex=value_hex,
        ref_type=rt,
    )


def _iter_synthesized_refs(
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes,
    range_index: _RangeIndex,
    suppressed: set[tuple[int, int, int, str]],
    *,
    include_pool_reads: bool,
    include_flow_refs: bool,
    need_ordinal: bool,
    mn_table: tuple[str, ...],
    mn_delay_table: tuple[str, ...],
    width_table: bytes,
    delayed_table: bytes,
    synth_kind: bytes,
    synth_disp: tuple[int, ...],
) -> Iterator[Reference]:
    data_len = len(image_data)
    unpack_from = struct.unpack_from
    ref_cls = Reference
    mask = sh2.MASK
    rom_hi = ROM_HI
    has_suppressed = bool(suppressed)
    for fa, spans in ranges.items():
        fa_s = f"{fa:08x}"
        ordinal = 0
        for start, length in spans:
            words = unpack_from(f">{length >> 1}H", image_data, start)
            prev_delayed = range_index.is_delay_slot(start, image_data, delayed_table, fa)
            skip_next = False
            pc = start
            for word in words:
                if skip_next:
                    skip_next = False
                    pc += 2
                    continue
                kind = synth_kind[word]
                if kind:
                    if kind == 6:
                        skip_next = True
                        prev_delayed = False
                        pc += 2
                        ordinal += 1
                        continue
                    if kind <= 2:
                        if include_pool_reads:
                            if kind == 1:
                                target = (pc + synth_disp[word]) & mask
                                if target < rom_hi and target + 2 <= data_len:
                                    if not has_suppressed or (fa, pc, target, "read") not in suppressed:
                                        mn = mn_delay_table[word] if prev_delayed else mn_table[word]
                                        yield ref_cls(
                                            fa_s,
                                            f"{pc:08x}",
                                            ordinal if need_ordinal else None,
                                            mn,
                                            f"{target:08x}",
                                            2,
                                            image_data[target : target + 2].hex(),
                                            "read",
                                        )
                            else:
                                target = ((pc & ~3) + synth_disp[word]) & mask
                                if target < rom_hi and target + 4 <= data_len:
                                    if not has_suppressed or (fa, pc, target, "read") not in suppressed:
                                        mn = mn_delay_table[word] if prev_delayed else mn_table[word]
                                        yield ref_cls(
                                            fa_s,
                                            f"{pc:08x}",
                                            ordinal if need_ordinal else None,
                                            mn,
                                            f"{target:08x}",
                                            4,
                                            image_data[target : target + 4].hex(),
                                            "read",
                                        )
                    elif include_flow_refs:
                        target = (pc + synth_disp[word]) & mask
                        if target < rom_hi and target < data_len:
                            rt = (
                                "conditional_jump"
                                if kind == 3
                                else ("unconditional_jump" if kind == 4 else "unconditional_call")
                            )
                            if not has_suppressed or (fa, pc, target, rt) not in suppressed:
                                mn = mn_delay_table[word] if prev_delayed else mn_table[word]
                                yield ref_cls(
                                    fa_s,
                                    f"{pc:08x}",
                                    ordinal if need_ordinal else None,
                                    mn,
                                    f"{target:08x}",
                                    0,
                                    "",
                                    rt,
                                )
                prev_delayed = bool(delayed_table[word])
                pc += 2
                ordinal += 1


def expand_references_4col(
    compacted_rows: Iterable,
    ranges: dict[int, tuple[tuple[int, int], ...]],
    image_data: bytes,
    *,
    need_ordinal: bool = True,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
) -> tuple[Reference, ...]:
    """Expand 4-column compacted references back into sorted 8-column `Reference` rows."""
    data_len = len(image_data)
    _validate_ranges_bounds(ranges, data_len)
    mn_table, mn_delay_table, width_table, delayed_table, synth_kind, synth_disp = _opcode_tables()
    range_index = _RangeIndex(ranges)

    func_ord: dict[int, dict[int, int]] = {}
    if need_ordinal:
        for fa, spans in ranges.items():
            ord_map: dict[int, int] = {}
            ordinal = 0
            for start, length in spans:
                end = start + length
                pc = start
                while pc < end:
                    ord_map[pc] = ordinal
                    word = (image_data[pc] << 8) | image_data[pc + 1]
                    step = 4 if (word & 0xF00E) == 0x0000 else 2
                    if pc + step > end:
                        step = end - pc
                    pc += step
                    ordinal += 1
            func_ord[fa] = ord_map

    suppressed: set[tuple[int, int, int, str]] = set()
    rebuilt: set[Reference] = set()
    for row in compacted_rows:
        fa, ia, ra, rt = _extract_raw_ref_quad(row)
        if not rt:
            raise L0StoreError(f"empty ref_type at {fa:08x}:{ia:08x}")
        if rt[0] == "-":
            if len(rt) == 1:
                raise L0StoreError(f"invalid tombstone {rt!r} at {fa:08x}:{ia:08x}")
            suppressed.add((fa, ia, ra, rt[1:]))
            continue
        ordinal: int | None = None
        if need_ordinal:
            ord_map = func_ord.get(fa)
            if ord_map is None or ia not in ord_map:
                raise L0StoreError(
                    f"reference ins_addr {ia:08x} is outside body of function {fa:08x}"
                )
            ordinal = ord_map[ia]
        is_delay = range_index.is_delay_slot(ia, image_data, delayed_table, fa)
        rebuilt.add(
            _build_ref_fast(
                f"{fa:08x}",
                f"{ia:08x}",
                ia,
                f"{ra:08x}",
                ra,
                rt,
                image_data,
                data_len,
                is_delay,
                ordinal,
                mn_table,
                mn_delay_table,
                width_table,
            )
        )

    if include_pool_reads or include_flow_refs:
        rebuilt.update(
            _iter_synthesized_refs(
                ranges,
                image_data,
                range_index,
                suppressed,
                include_pool_reads=include_pool_reads,
                include_flow_refs=include_flow_refs,
                need_ordinal=need_ordinal,
                mn_table=mn_table,
                mn_delay_table=mn_delay_table,
                width_table=width_table,
                delayed_table=delayed_table,
                synth_kind=synth_kind,
                synth_disp=synth_disp,
            )
        )

    return tuple(sorted(rebuilt, key=_reference_sort_key))


def _iter_references_from_dir(
    export_dir: Path,
    *,
    data: bytes | None = None,
    ranges: dict[int, tuple[tuple[int, int], ...]] | None = None,
    need_ordinal: bool = False,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
    root: str | Path = repo.ROOT,
    sorted_output: bool = False,
) -> Iterator[Reference]:
    ref_path = export_dir / "function_references.csv"
    try:
        source = ref_path.open(newline="", encoding="utf-8")
    except OSError as error:
        raise L0StoreError(f"{ref_path}: cannot read function_references.csv") from error

    with source:
        try:
            reader = csv.reader(source)
            header = next(reader, None)
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise L0StoreError(f"{ref_path}: cannot read header") from error

        if header is None:
            raise L0StoreError(f"{ref_path}: empty function_references.csv")
        header_tuple = tuple(header)

        if header_tuple == REFERENCE_FIELDS_V1:
            need_img = not (include_pool_reads and include_flow_refs)
            img = (
                (data if data is not None else resolve_image_bytes(export_dir, root))
                if need_img
                else None
            )
            img_len = len(img) if img is not None else 0
            try:
                for row_num, raw in enumerate(reader, 2):
                    context = f"{ref_path}:{row_num}"
                    if len(raw) != 8:
                        raise L0StoreError(f"{context}: expected 8 columns, got {len(raw)}")
                    fa_s, ia_s, ord_s, mn, ra_s, w_s, val_s, rt = raw
                    if need_img and img is not None:
                        ia = _parse_addr(ia_s, context)
                        ra = _parse_addr(ra_s, context)
                        if ia + 2 <= img_len:
                            word = (img[ia] << 8) | img[ia + 1]
                            synth = _synthesized_ref(word, ia, img_len)
                            if synth is not None and synth[0] == ra and synth[1] == rt:
                                if rt == "read" and not include_pool_reads:
                                    continue
                                if rt != "read" and not include_flow_refs:
                                    continue
                    if not _NONNEG_INT_RE.fullmatch(ord_s) or not _NONNEG_INT_RE.fullmatch(w_s):
                        raise L0StoreError(f"{context}: invalid ordinal or width")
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
            except (OSError, UnicodeDecodeError, csv.Error) as error:
                raise L0StoreError(f"{ref_path}: error reading v1 references") from error
            return

        if header_tuple != REFERENCE_FIELDS_V2:
            raise L0StoreError(
                f"{ref_path}: header {header!r}; expected v1 (8-col) or v2 (4-col)"
            )

        img = data if data is not None else resolve_image_bytes(export_dir, root)
        rng = ranges if ranges is not None else read_ranges(export_dir)
        data_len = len(img)
        _validate_ranges_bounds(rng, data_len, str(export_dir))

        if sorted_output or need_ordinal:
            raw_v2: list[tuple[int, int, int, str]] = []
            try:
                for row_num, raw in enumerate(reader, 2):
                    context = f"{ref_path}:{row_num}"
                    if len(raw) != 4:
                        raise L0StoreError(f"{context}: expected 4 columns, got {len(raw)}")
                    fa = _parse_addr(raw[0], context)
                    ia = _parse_addr(raw[1], context)
                    ra = _parse_addr(raw[2], context)
                    rt = raw[3]
                    if not rt:
                        raise L0StoreError(f"{context}: empty ref_type")
                    raw_v2.append((fa, ia, ra, rt))
            except (OSError, UnicodeDecodeError, csv.Error) as error:
                raise L0StoreError(f"{ref_path}: error reading v2 references") from error
            yield from expand_references_4col(
                raw_v2,
                rng,
                img,
                need_ordinal=need_ordinal,
                include_pool_reads=include_pool_reads,
                include_flow_refs=include_flow_refs,
            )
            return

        # True streaming path (`sorted_output=False`, `need_ordinal=False`):
        # single pass over CSV yielding explicit rows directly, holding only tombstones,
        # followed by a single pass over ranges yielding unsuppressed synthesized rows.
        mn_table, mn_delay_table, width_table, delayed_table, synth_kind, synth_disp = (
            _opcode_tables()
        )
        range_index = _RangeIndex(rng)
        contains_insn = range_index.contains_insn
        suppressed: set[tuple[int, int, int, str]] = set()
        ref_cls = Reference
        rom_hi = ROM_HI
        try:
            for row_num, raw in enumerate(reader, 2):
                if len(raw) != 4:
                    raise L0StoreError(
                        f"{ref_path}:{row_num}: expected 4 columns, got {len(raw)}"
                    )
                fa_s, ia_s, ra_s, rt = raw
                if len(fa_s) != 8 or len(ia_s) != 8 or len(ra_s) != 8 or not rt:
                    raise L0StoreError(f"{ref_path}:{row_num}: malformed v2 reference row")
                try:
                    fa = int(fa_s, 16)
                    ia = int(ia_s, 16)
                    ra = int(ra_s, 16)
                except ValueError as error:
                    raise L0StoreError(
                        f"{ref_path}:{row_num}: invalid hex address in v2 reference row"
                    ) from error
                if f"{fa:08x}" != fa_s or f"{ia:08x}" != ia_s or f"{ra:08x}" != ra_s:
                    raise L0StoreError(
                        f"{ref_path}:{row_num}: non-canonical hex address in v2 reference row"
                    )
                if rt[0] == "-":
                    if len(rt) == 1:
                        raise L0StoreError(f"{ref_path}:{row_num}: invalid tombstone {rt!r}")
                    suppressed.add((fa, ia, ra, rt[1:]))
                    continue
                if ia + 2 > data_len:
                    raise L0StoreError(
                        f"{ref_path}:{row_num}: ins_addr {ia:08x} exceeds image size 0x{data_len:x}"
                    )
                word = (img[ia] << 8) | img[ia + 1]
                if (
                    ia >= 2
                    and delayed_table[(img[ia - 2] << 8) | img[ia - 1]]
                    and contains_insn(ia - 2, img, fa)
                ):
                    mn = mn_delay_table[word]
                else:
                    mn = mn_table[word]
                if ra < rom_hi:
                    w = width_table[word]
                    if w and ra + w <= data_len:
                        val = img[ra : ra + w].hex()
                    else:
                        w = 0
                        val = ""
                else:
                    w = 0
                    val = ""
                yield ref_cls(fa_s, ia_s, None, mn, ra_s, w, val, rt)
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise L0StoreError(f"{ref_path}: error reading v2 references") from error

        if include_pool_reads or include_flow_refs:
            yield from _iter_synthesized_refs(
                rng,
                img,
                range_index,
                suppressed,
                include_pool_reads=include_pool_reads,
                include_flow_refs=include_flow_refs,
                need_ordinal=False,
                mn_table=mn_table,
                mn_delay_table=mn_delay_table,
                width_table=width_table,
                delayed_table=delayed_table,
                synth_kind=synth_kind,
                synth_disp=synth_disp,
            )


def iter_references(
    layout_id: str,
    root: str | Path = repo.ROOT,
    *,
    data: bytes | None = None,
    ranges: dict[int, tuple[tuple[int, int], ...]] | None = None,
    need_ordinal: bool = False,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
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
        include_flow_refs=include_flow_refs,
        root=root,
    )


def read_references(
    export_dir: str | Path,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
    *,
    need_ordinal: bool = True,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
) -> tuple[Reference, ...]:
    """Read all reconstructed 8-column `Reference` rows from an L0 export directory."""
    export_dir = Path(export_dir)
    return tuple(
        _iter_references_from_dir(
            export_dir,
            data=image_data,
            need_ordinal=need_ordinal,
            include_pool_reads=include_pool_reads,
            include_flow_refs=include_flow_refs,
            root=root,
            sorted_output=True,
        )
    )


def references_to_from_dir(
    export_dir: str | Path,
    address: int,
    image_data: bytes | None = None,
    root: str | Path = repo.ROOT,
) -> list[dict]:
    """Return all L0 references whose `ref_addr == address` in `kb.read` dict format."""
    export_dir = Path(export_dir)
    ref_path = export_dir / "function_references.csv"
    address &= sh2.MASK
    expected = f"{address:08x}"

    try:
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = tuple(next(reader, ()))
            if header == REFERENCE_FIELDS_V1:
                found: list[dict] = []
                for row_num, raw in enumerate(reader, 2):
                    if len(raw) != 8:
                        raise L0StoreError(
                            f"{ref_path}:{row_num}: expected 8 columns, got {len(raw)}"
                        )
                    if raw[4] == expected:
                        found.append(
                            {
                                "function": _parse_addr(raw[0], f"{ref_path}:{row_num}"),
                                "site": _parse_addr(raw[1], f"{ref_path}:{row_num}"),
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
            suppressed: set[tuple[int, int, str]] = set()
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

    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    data_len = len(data)
    ranges = read_ranges(export_dir)
    _validate_ranges_bounds(ranges, data_len, str(export_dir))
    mn_table, mn_delay_table, width_table, delayed_table, _, _ = _opcode_tables()
    range_index = _RangeIndex(ranges)
    entries: dict[tuple[int, int, str, str], dict] = {}

    def add_entry(fa: int, ia: int, rt: str) -> None:
        if ia < 0 or ia + 2 > data_len:
            raise L0StoreError(f"reference ins_addr {ia:08x} exceeds image size 0x{data_len:x}")
        word = (data[ia] << 8) | data[ia + 1]
        is_delay = range_index.is_delay_slot(ia, data, delayed_table, fa)
        mn = mn_delay_table[word] if is_delay else mn_table[word]
        if address < ROM_HI:
            width = width_table[word]
            if width and address + width <= data_len:
                value = data[address : address + width].hex()
            else:
                width = 0
                value = ""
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

    # Synthesize PC-relative pool reads and flow refs that can target `address`:
    # - `0x9xxx` / `0xDxxx`: pc in [address - 1024, address)
    # - `bt`/`bf`/`bt/s`/`bf/s`: pc in [address - 258, address + 252]
    # - `bra`/`bsr`: pc in [address - 4098, address + 4092]
    if address < ROM_HI and address < data_len:
        win_lo = max(0, address - 4098)
        win_hi = min(data_len, address + 4094)
        for fa, spans in ranges.items():
            for start, length in spans:
                end = start + length
                if end <= win_lo or start >= win_hi:
                    continue
                for pc in _iter_range_insns(start, length, data):
                    if pc < win_lo or pc >= win_hi:
                        continue
                    word = (data[pc] << 8) | data[pc + 1]
                    synth = _synthesized_ref(word, pc, data_len)
                    if synth is not None and synth[0] == address:
                        rt = synth[1]
                        if (fa, pc, rt) not in suppressed:
                            add_entry(fa, pc, rt)

    return [entries[key] for key in sorted(entries)]


def references_to(
    layout_id: str,
    address: int,
    root: str | Path = repo.ROOT,
) -> list[dict]:
    """Instructions of L0 that reference `address` (pool reads, data/param refs, calls, jumps)."""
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
    value &= sh2.MASK
    expected = f"{value:08x}"

    try:
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = tuple(next(reader, ()))
            if header == REFERENCE_FIELDS_V1:
                found: dict[tuple[int, int, int, str, int], dict] = {}
                for row_num, raw in enumerate(reader, 2):
                    if len(raw) != 8:
                        raise L0StoreError(
                            f"{ref_path}:{row_num}: expected 8 columns, got {len(raw)}"
                        )
                    if (
                        raw[5] != "4"
                        or raw[7] != "read"
                        or raw[3] != "mov.l"
                        or raw[6].lower() != expected
                    ):
                        continue
                    context = f"{ref_path}:{row_num}"
                    if not _NONNEG_INT_RE.fullmatch(raw[2]):
                        raise L0StoreError(f"{context}: invalid ordinal {raw[2]!r}")
                    key = (
                        _parse_addr(raw[0], context),
                        _parse_addr(raw[1], context),
                        int(raw[2]),
                        raw[3],
                        _parse_addr(raw[4], context),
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

    data = image_data if image_data is not None else resolve_image_bytes(export_dir, root)
    data_len = len(data)
    ranges = read_ranges(export_dir)
    _validate_ranges_bounds(ranges, data_len, str(export_dir))
    mn_table, _, _, delayed_table, _, _ = _opcode_tables()
    range_index = _RangeIndex(ranges)
    needle = value.to_bytes(4, "big")
    rom_limit = min(data_len, ROM_HI)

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
                    if pc < lo_bound or pc >= hi_bound:
                        continue
                    word = (data[pc] << 8) | data[pc + 1]
                    if (word >> 12) != 0xD:
                        continue
                    pool = ((pc & ~3) + 4 + (word & 0xFF) * 4) & sh2.MASK
                    if pool in pool_set and (fa, pc, pool) not in suppressed:
                        if not range_index.is_delay_slot(pc, data, delayed_table, fa):
                            hits.append((fa, pc, pool))

    if not hits:
        return []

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

    found_v2: dict[tuple[int, int, int, str, int], dict] = {}
    for fa, ia, pool in hits:
        ord_map = ord_cache[fa]
        if ia not in ord_map:
            raise L0StoreError(f"reference ins_addr {ia:08x} is outside body of {fa:08x}")
        ordinal = ord_map[ia]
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
