"""Reference compaction, expansion, streaming, and validation for `kb.l0_store`."""

from __future__ import annotations

import csv
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo, sh2
from kb._l0_store_ranges import (
    _ADDR_RE,
    REFERENCE_FIELDS_V2,
    ROM_HI,
    L0StoreError,
    Reference,
    _opcode_tables,
    _parse_addr,
    _RangeIndex,
    _step_at,
    _synthesized_ref,
    _validate_ranges_bounds,
    read_ranges,
    resolve_image_bytes,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

RangesMap = dict[int, tuple[tuple[int, int], ...]]
RefSortKey = tuple[str, str, int, str, str, int, str, str]


@dataclass(frozen=True)
class _OpcodeContext:
    mn_table: tuple[str, ...]
    mn_delay_table: tuple[str, ...]
    width_table: bytes
    delayed_table: bytes
    synth_kind: bytes
    synth_disp: tuple[int, ...]


@dataclass(frozen=True)
class _SynthOptions:
    include_pool_reads: bool
    include_flow_refs: bool
    need_ordinal: bool


def _load_opcodes() -> _OpcodeContext:
    return _OpcodeContext(*_opcode_tables())


def _parse_addr_value(value: object, context: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _parse_addr(value, context)
    raise L0StoreError(f"{context}: invalid address value {value!r}")


def _extract_raw_ref_quad(row: object) -> tuple[int, int, int, str]:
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
        if not isinstance(fa_s, str) or not isinstance(ia_s, str) or not isinstance(ra_s, str):
            raise L0StoreError("reference dict addresses must be strings")
        return (
            _parse_addr(fa_s, "reference.func_addr"),
            _parse_addr(ia_s, "reference.ins_addr"),
            _parse_addr(ra_s, "reference.ref_addr"),
            rt,
        )
    if isinstance(row, tuple | list):
        if len(row) == 8:
            fa, ia, _ord, _mn, ra, _w, _val, rt = row
        elif len(row) == 4:
            fa, ia, ra, rt = row
        else:
            raise L0StoreError(f"unsupported reference row shape of length {len(row)}")
        if not isinstance(rt, str):
            raise L0StoreError(f"invalid ref_type {rt!r}")
        return (
            _parse_addr_value(fa, "reference.func_addr"),
            _parse_addr_value(ia, "reference.ins_addr"),
            _parse_addr_value(ra, "reference.ref_addr"),
            rt,
        )
    raise L0StoreError(f"unsupported reference row type {type(row).__name__}")


def compact_references(
    raw_rows: Iterable[object],
    ranges: RangesMap,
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
                pc += _step_at(image_data, pc, end)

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


def _reference_sort_key(ref: Reference) -> RefSortKey:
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
    quad: tuple[int, int, int, str],
    image_data: bytes,
    opcodes: _OpcodeContext,
    *,
    is_delay: bool,
    ordinal: int | None,
) -> Reference:
    fa, ia, ra, rt = quad
    data_len = len(image_data)
    if ia < 0 or ia + 2 > data_len:
        raise L0StoreError(f"reference ins_addr {ia:08x} exceeds image size 0x{data_len:x}")
    word = (image_data[ia] << 8) | image_data[ia + 1]
    mn = opcodes.mn_delay_table[word] if is_delay else opcodes.mn_table[word]
    width = opcodes.width_table[word] if ra < ROM_HI else 0
    if width and ra + width <= data_len:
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


@dataclass(frozen=True)
class _SpanSynthCtx:
    fa: int
    fa_s: str
    image_data: bytes
    suppressed: set[tuple[int, int, int, str]]
    opcodes: _OpcodeContext


def _synth_pool_ref(
    ctx: _SpanSynthCtx,
    insn: tuple[int, int, int],
    *,
    ordinal: int | None,
    prev_delayed: bool,
) -> Reference | None:
    kind, pc, word = insn
    data_len = len(ctx.image_data)
    size = 2 if kind == 1 else 4
    base_pc = pc if kind == 1 else (pc & ~3)
    target = (base_pc + ctx.opcodes.synth_disp[word]) & sh2.MASK
    if (
        target >= ROM_HI
        or target + size > data_len
        or (ctx.fa, pc, target, "read") in ctx.suppressed
    ):
        return None
    mn = ctx.opcodes.mn_delay_table[word] if prev_delayed else ctx.opcodes.mn_table[word]
    return Reference(
        ctx.fa_s,
        f"{pc:08x}",
        ordinal,
        mn,
        f"{target:08x}",
        size,
        ctx.image_data[target : target + size].hex(),
        "read",
    )


def _synth_flow_ref(
    ctx: _SpanSynthCtx,
    insn: tuple[int, int, int],
    *,
    ordinal: int | None,
    prev_delayed: bool,
) -> Reference | None:
    kind, pc, word = insn
    target = (pc + ctx.opcodes.synth_disp[word]) & sh2.MASK
    if target >= ROM_HI or target >= len(ctx.image_data):
        return None
    rt = (
        "conditional_jump"
        if kind == 3
        else ("unconditional_jump" if kind == 4 else "unconditional_call")
    )
    if (ctx.fa, pc, target, rt) in ctx.suppressed:
        return None
    mn = ctx.opcodes.mn_delay_table[word] if prev_delayed else ctx.opcodes.mn_table[word]
    return Reference(ctx.fa_s, f"{pc:08x}", ordinal, mn, f"{target:08x}", 0, "", rt)


def _is_four_byte_kind(kind: int, idx: int, words: tuple[int, ...]) -> bool:
    if kind == 6:
        return True
    if idx + 1 >= len(words):
        return False
    nxt_top = words[idx + 1] >> 12
    return (kind == 7 and nxt_top <= 0x9) or (kind == 8 and nxt_top in sh2.SH2A_BIT_SUBOPS)


def _iter_span_synthesized_refs(
    fa: int,
    span: tuple[int, int],
    ordinal: int,
    image_data: bytes,
    ctx: tuple[_RangeIndex, set[tuple[int, int, int, str]], _OpcodeContext, _SynthOptions],
) -> tuple[list[Reference], int]:
    range_index, suppressed, opcodes, options = ctx
    start, length = span
    span_ctx = _SpanSynthCtx(fa, f"{fa:08x}", image_data, suppressed, opcodes)
    words = struct.unpack_from(f">{length >> 1}H", image_data, start)
    prev_delayed = range_index.is_delay_slot(start, image_data, opcodes.delayed_table, fa)
    skip_next = False
    pc = start
    emitted: list[Reference] = []
    for idx, word in enumerate(words):
        if skip_next:
            skip_next = False
            pc += 2
            continue
        kind = opcodes.synth_kind[word]
        if kind >= 6:
            skip_next = _is_four_byte_kind(kind, idx, words)
            prev_delayed = False
            pc += 2
            ordinal += 1
            continue
        ref_ord = ordinal if options.need_ordinal else None
        if kind in (1, 2) and options.include_pool_reads:
            ref = _synth_pool_ref(
                span_ctx, (kind, pc, word), ordinal=ref_ord, prev_delayed=prev_delayed
            )
            if ref is not None:
                emitted.append(ref)
        elif kind >= 3 and options.include_flow_refs:
            ref = _synth_flow_ref(
                span_ctx, (kind, pc, word), ordinal=ref_ord, prev_delayed=prev_delayed
            )
            if ref is not None:
                emitted.append(ref)
        prev_delayed = bool(opcodes.delayed_table[word])
        pc += 2
        ordinal += 1
    return emitted, ordinal


def _iter_synthesized_refs(
    ranges: RangesMap,
    image_data: bytes,
    range_index: _RangeIndex,
    suppressed: set[tuple[int, int, int, str]],
    options: _SynthOptions,
) -> Iterator[Reference]:
    opcodes = _load_opcodes()
    ctx = (range_index, suppressed, opcodes, options)
    for fa, spans in ranges.items():
        ordinal = 0
        for span in spans:
            emitted, ordinal = _iter_span_synthesized_refs(fa, span, ordinal, image_data, ctx)
            yield from emitted


def _build_func_ordinals(ranges: RangesMap, image_data: bytes) -> dict[int, dict[int, int]]:
    func_ord: dict[int, dict[int, int]] = {}
    for fa, spans in ranges.items():
        ord_map: dict[int, int] = {}
        ordinal = 0
        for start, length in spans:
            end = start + length
            pc = start
            while pc < end:
                ord_map[pc] = ordinal
                pc += _step_at(image_data, pc, end)
                ordinal += 1
        func_ord[fa] = ord_map
    return func_ord


def expand_references_4col(  # noqa: PLR0913
    compacted_rows: Iterable[object],
    ranges: RangesMap,
    image_data: bytes,
    *,
    need_ordinal: bool = True,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
) -> tuple[Reference, ...]:
    """Expand 4-column compacted references back into sorted 8-column `Reference` rows."""
    _validate_ranges_bounds(ranges, len(image_data))
    opcodes = _load_opcodes()
    range_index = _RangeIndex(ranges)
    func_ord = _build_func_ordinals(ranges, image_data) if need_ordinal else {}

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
        is_delay = range_index.is_delay_slot(ia, image_data, opcodes.delayed_table, fa)
        rebuilt.add(
            _build_ref_fast(
                (fa, ia, ra, rt), image_data, opcodes, is_delay=is_delay, ordinal=ordinal
            )
        )

    if include_pool_reads or include_flow_refs:
        options = _SynthOptions(
            include_pool_reads=include_pool_reads,
            include_flow_refs=include_flow_refs,
            need_ordinal=need_ordinal,
        )
        rebuilt.update(_iter_synthesized_refs(ranges, image_data, range_index, suppressed, options))

    return tuple(sorted(rebuilt, key=_reference_sort_key))


def _read_raw_v2_rows(
    reader: Iterator[list[str]], ref_path: Path
) -> list[tuple[int, int, int, str]]:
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
    return raw_v2


def _parse_stream_row(raw: list[str], ref_path: Path, row_num: int) -> tuple[int, int, int, str]:
    if len(raw) != 4:
        raise L0StoreError(f"{ref_path}:{row_num}: expected 4 columns, got {len(raw)}")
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
        raise L0StoreError(f"{ref_path}:{row_num}: non-canonical hex address in v2 reference row")
    return fa, ia, ra, rt


def _stream_explicit_v2_rows(
    reader: Iterator[list[str]],
    ref_path: Path,
    img: bytes,
    range_index: _RangeIndex,
    suppressed: set[tuple[int, int, int, str]],
) -> Iterator[Reference]:
    opcodes = _load_opcodes()
    data_len = len(img)
    try:
        for row_num, raw in enumerate(reader, 2):
            fa, ia, ra, rt = _parse_stream_row(raw, ref_path, row_num)
            if rt[0] == "-":
                if len(rt) == 1:
                    raise L0StoreError(f"{ref_path}:{row_num}: invalid tombstone {rt!r}")
                suppressed.add((fa, ia, ra, rt[1:]))
                continue
            if ia + 2 > data_len:
                raise L0StoreError(
                    f"{ref_path}:{row_num}: ins_addr {ia:08x} exceeds image size 0x{data_len:x}"
                )
            is_delay = (
                ia >= 2
                and bool(opcodes.delayed_table[(img[ia - 2] << 8) | img[ia - 1]])
                and range_index.contains_insn(ia - 2, img, fa)
            )
            yield _build_ref_fast((fa, ia, ra, rt), img, opcodes, is_delay=is_delay, ordinal=None)
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise L0StoreError(f"{ref_path}: error reading v2 references") from error


def iter_references_from_dir(  # noqa: PLR0913
    export_dir: str | Path,
    *,
    data: bytes | None = None,
    ranges: RangesMap | None = None,
    need_ordinal: bool = False,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
    root: str | Path = repo.ROOT,
    sorted_output: bool = False,
) -> Iterator[Reference]:
    export_dir = Path(export_dir)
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
        if tuple(header) != REFERENCE_FIELDS_V2:
            raise L0StoreError(
                f"{ref_path}: header {header!r}; expected {list(REFERENCE_FIELDS_V2)}"
            )

        img = data if data is not None else resolve_image_bytes(export_dir, root)
        rng = ranges if ranges is not None else read_ranges(export_dir)
        _validate_ranges_bounds(rng, len(img), str(export_dir))

        if sorted_output or need_ordinal:
            raw_v2 = _read_raw_v2_rows(reader, ref_path)
            yield from expand_references_4col(
                raw_v2,
                rng,
                img,
                need_ordinal=need_ordinal,
                include_pool_reads=include_pool_reads,
                include_flow_refs=include_flow_refs,
            )
            return

        range_index = _RangeIndex(rng)
        suppressed: set[tuple[int, int, int, str]] = set()
        yield from _stream_explicit_v2_rows(reader, ref_path, img, range_index, suppressed)
        if include_pool_reads or include_flow_refs:
            options = _SynthOptions(
                include_pool_reads=include_pool_reads,
                include_flow_refs=include_flow_refs,
                need_ordinal=False,
            )
            yield from _iter_synthesized_refs(rng, img, range_index, suppressed, options)


_iter_references_from_dir = iter_references_from_dir


def iter_references(  # noqa: PLR0913
    layout_id: str,
    root: str | Path = repo.ROOT,
    *,
    data: bytes | None = None,
    ranges: RangesMap | None = None,
    need_ordinal: bool = False,
    include_pool_reads: bool = True,
    include_flow_refs: bool = True,
) -> Iterator[Reference]:
    """Stream reconstructed `Reference` rows for a layout."""
    root = Path(root)
    layout = repo.layout(layout_id, root)
    if not repo.has_l0(layout):
        return iter(())
    export_dir = root / repo.L0 / layout_id
    return iter_references_from_dir(
        export_dir,
        data=data,
        ranges=ranges,
        need_ordinal=need_ordinal,
        include_pool_reads=include_pool_reads,
        include_flow_refs=include_flow_refs,
        root=root,
    )


def read_references(  # noqa: PLR0913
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
        iter_references_from_dir(
            export_dir,
            data=image_data,
            need_ordinal=need_ordinal,
            include_pool_reads=include_pool_reads,
            include_flow_refs=include_flow_refs,
            root=root,
            sorted_output=True,
        )
    )


def _check_compact_synth(
    raw: tuple[str, str, str, str],
    ia: int,
    ra: int,
    image_data: bytes,
    context: str,
) -> str | None:
    fa_s, ia_s, ra_s, rt = raw
    word = (image_data[ia] << 8) | image_data[ia + 1]
    synth = _synthesized_ref(word, ia, len(image_data))
    if rt[0] == "-":
        base_rt = rt[1:]
        if not base_rt or synth is None or synth[0] != ra or synth[1] != base_rt:
            return f"{context}: invalid tombstone {rt!r} at {fa_s}:{ia_s} -> {ra_s}"
    elif synth is not None and synth[0] == ra and synth[1] == rt:
        return f"{context}: unelided trivial {rt} reference at {fa_s}:{ia_s} -> {ra_s}"
    return None


def _check_compact_row(
    raw: list[str],
    context: str,
    seen: set[tuple[int, int, int, str]],
    range_index: _RangeIndex,
    image_data: bytes,
) -> str | None:
    if len(raw) != 4:
        return f"{context}: expected 4 columns, got {len(raw)}"
    fa_s, ia_s, ra_s, rt = raw
    if (
        not _ADDR_RE.fullmatch(fa_s)
        or not _ADDR_RE.fullmatch(ia_s)
        or not _ADDR_RE.fullmatch(ra_s)
        or not rt
    ):
        return f"{context}: malformed v2 reference row"
    fa, ia, ra = int(fa_s, 16), int(ia_s, 16), int(ra_s, 16)
    key = (fa, ia, ra, rt)
    if key in seen:
        return f"{context}: duplicate reference row {fa_s}:{ia_s} -> {ra_s} ({rt})"
    seen.add(key)
    data_len = len(image_data)
    if ia + 2 > data_len:
        return f"{context}: ins_addr {ia_s} exceeds image size 0x{data_len:x}"
    if not range_index.contains_func_insn(fa, ia, image_data):
        return f"{context}: ins_addr {ia_s} is outside body of function {fa_s}"
    return _check_compact_synth((fa_s, ia_s, ra_s, rt), ia, ra, image_data, context)


def check_compact_references(
    export_dir: str | Path,
    ranges: RangesMap,
    image_data: bytes,
    *,
    limit: int = 10,
) -> list[str]:
    """Validate that 4-column `function_references.csv` is compact v2.

    Checks that:
    - the header is `func_addr,ins_addr,ref_addr,ref_type`,
    - every row has 4 well-formed columns with `ins_addr + 2 <= len(image_data)`,
    - zero unelided trivial PC-relative pool reads (`0x9xxx`/`0xDxxx`) or
      PC-relative flow refs (`bt`/`bf`/`bt/s`/`bf/s`/`bra`/`bsr`) are present,
    - every `-<ref_type>` tombstone corresponds to a real synthesized reference
      at an instruction inside `ranges[func_addr]`.
    """
    export_dir = Path(export_dir)
    ref_path = export_dir / "function_references.csv"
    _validate_ranges_bounds(ranges, len(image_data), str(export_dir))
    range_index = _RangeIndex(ranges)
    errors: list[str] = []
    extra_errors = 0

    try:
        seen: set[tuple[int, int, int, str]] = set()
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = next(reader, None)
            if header is None or tuple(header) != REFERENCE_FIELDS_V2:
                return [f"{ref_path}: header {header!r}; expected {list(REFERENCE_FIELDS_V2)}"]
            for row_num, raw in enumerate(reader, 2):
                err = _check_compact_row(
                    raw, f"{ref_path}:{row_num}", seen, range_index, image_data
                )
                if err is not None:
                    if len(errors) < limit:
                        errors.append(err)
                    else:
                        extra_errors += 1
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        return [f"{ref_path}: cannot read function_references.csv: {error}"]

    if extra_errors:
        errors.append(f"... and {extra_errors} more compact-reference violation(s)")
    return errors
