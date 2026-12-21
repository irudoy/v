"""Core types, opcode tables, range parsing, and image verification for `kb.l0_store`."""

from __future__ import annotations

import bisect
import csv
from functools import lru_cache
import hashlib
import io
from pathlib import Path
import re
import tomllib
from typing import Iterable, Iterator, NamedTuple

from kb import repo, sh2

# Bounds copied from tools/ghidra/ExportFunctionSignatures.java.
ROM_HI = 0x180000
RAM_LO = 0xFFFE8000
_ADDR_LIMIT = 0x100000000

RANGE_FIELDS = ("func_addr", "start", "len")
REFERENCE_FIELDS_V2 = ("func_addr", "ins_addr", "ref_addr", "ref_type")
REFERENCE_FIELDS = REFERENCE_FIELDS_V2
SITE_FIELDS = ("func_addr", "ins_addr", "ordinal", "mnemonic")
TOMBSTONE_READ = "-read"
FLOW_REF_TYPES = frozenset({"conditional_jump", "unconditional_jump", "unconditional_call"})

_ADDR_RE = re.compile(r"^[0-9a-f]{8}$")
_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")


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
      7 = 4-byte `0x3xx1` `disp12` load/store candidate (skip if next top <= 9)
      8 = 4-byte `0x3x{0..7}9` `disp12` bit-op candidate (skip if next top in SH2A_BIT_SUBOPS)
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
        elif (w & 0xF00F) == 0x3001:
            synth_kind[w] = 7
        elif (w & 0xF08F) == 0x3009:
            synth_kind[w] = 8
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


def _step_at(image_data: bytes, pc: int, end: int) -> int:
    """Byte length of the SuperH instruction at `pc` inside `[start, end)`."""
    word = (image_data[pc] << 8) | image_data[pc + 1]
    next_word = (
        (image_data[pc + 2] << 8) | image_data[pc + 3]
        if pc + 4 <= end
        else None
    )
    step = sh2.insn_length(word, next_word)
    return end - pc if pc + step > end else step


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
        pc += _step_at(image_data, pc, end)


def validate_ranges_bounds(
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


_validate_ranges_bounds = validate_ranges_bounds


def _addr_in_span(addr: int, start: int, end: int, data: bytes) -> bool:
    """Return whether `addr` is an instruction start inside `[start, end)`."""
    if not (start <= addr < end) or ((addr - start) & 1) != 0:
        return False
    if addr == start:
        return True
    prev_word = (data[addr - 2] << 8) | data[addr - 1]
    if (
        (prev_word & 0xF00E) != 0x0000
        and (prev_word & 0xF00F) != 0x3001
        and (prev_word & 0xF08F) != 0x3009
    ):
        return True
    pc = start
    while pc < addr:
        pc += _step_at(data, pc, end)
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

    def contains_func_insn(self, fa: int, addr: int, data: bytes) -> bool:
        spans = self._ranges.get(fa)
        if spans is None:
            return False
        for start, length in spans:
            end = start + length
            if start <= addr < end:
                return _addr_in_span(addr, start, end, data)
            if start > addr:
                break
        return False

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


def _parse_addr(text: str, context: str) -> int:
    if not _ADDR_RE.fullmatch(text):
        raise L0StoreError(f"{context}: invalid 8-hex address {text!r}")
    return int(text, 16)


@lru_cache(maxsize=16)
def _load_verified_image_cached(
    path: Path, expected_sha256: str, stat_key: tuple[int, int, int, int]
) -> bytes:
    del stat_key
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


def _load_verified_image(path: Path, expected_sha256: str) -> bytes:
    try:
        st = path.stat()
    except OSError as error:
        raise L0StoreError(f"{path}: cannot stat ROM image") from error
    return _load_verified_image_cached(
        path, expected_sha256, (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
    )


def _lookup_image(image_name: str, root: Path):
    try:
        catalog = repo.images(root)
    except (OSError, repo.KbError, ValueError, KeyError) as error:
        raise L0StoreError(f"{root}: cannot load ROM image catalog") from error
    if image_name in catalog:
        return catalog[image_name]
    try:
        full_catalog = repo.images(root, include_parked=True)
    except TypeError:
        return None
    except (OSError, repo.KbError, ValueError, KeyError) as error:
        raise L0StoreError(f"{root}: cannot load ROM image catalog") from error
    return full_catalog.get(image_name)


def resolve_image_bytes(export_dir: str | Path, root: str | Path = repo.ROOT) -> bytes:
    """Resolve and verify the ROM image bytes corresponding to an L0 export directory."""
    export_dir = Path(export_dir)
    root = Path(root)
    manifest_path = export_dir / "manifest.toml"
    image_name: str | None = None
    recorded_sha: str | None = None

    if manifest_path.is_file():
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            raise L0StoreError(f"{manifest_path}: cannot read manifest") from error
        if "image" in manifest:
            image_name = manifest["image"]
            if not isinstance(image_name, str) or not image_name:
                raise L0StoreError(f"{manifest_path}: invalid ROM image {image_name!r}")
        recorded_sha = manifest.get("image_sha256")

    if image_name is None:
        try:
            layout = repo.layout(export_dir.name, root)
        except (OSError, repo.KbError, ValueError, KeyError):
            layout = None
        if layout is not None and getattr(layout, "image", None):
            image_name = layout.image

    if not image_name:
        raise L0StoreError(
            f"{export_dir}: cannot resolve ROM image (no image in manifest.toml and unknown layout)"
        )

    image = _lookup_image(image_name, root)
    if image is None:
        raise L0StoreError(f"{export_dir}: unknown ROM image {image_name!r}")
    if recorded_sha is not None and recorded_sha != image.sha256:
        raise L0StoreError(
            f"{manifest_path}: image_sha256 {recorded_sha} differs from catalog {image.sha256}"
        )
    return _load_verified_image(image.path.resolve(), image.sha256)


def read_ranges(export_dir: str | Path) -> dict[int, tuple[tuple[int, int], ...]]:
    """Read `{func_addr: ((start, len), ...)}` from `function_ranges.csv`.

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
        raise L0StoreError(f"{export_dir}: missing function_ranges.csv")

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
