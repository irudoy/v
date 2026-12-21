"""Reference compaction, expansion, streaming, and validation for `kb.l0_store`."""

from __future__ import annotations

import csv
import struct
from collections.abc import Iterable, Iterator
from pathlib import Path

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
                step = _step_at(image_data, pc, end)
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
    sh2a_bit_subops = sh2.SH2A_BIT_SUBOPS
    for fa, spans in ranges.items():
        fa_s = f"{fa:08x}"
        ordinal = 0
        for start, length in spans:
            words = unpack_from(f">{length >> 1}H", image_data, start)
            n_words = len(words)
            prev_delayed = range_index.is_delay_slot(start, image_data, delayed_table, fa)
            skip_next = False
            pc = start
            for idx, word in enumerate(words):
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
                    if kind >= 7:
                        if idx + 1 < n_words:
                            nxt_top = words[idx + 1] >> 12
                            if (kind == 7 and nxt_top <= 0x9) or (
                                kind == 8 and nxt_top in sh2a_bit_subops
                            ):
                                skip_next = True
                                prev_delayed = False
                                pc += 2
                                ordinal += 1
                                continue
                        prev_delayed = False
                        pc += 2
                        ordinal += 1
                        continue
                    if kind <= 2:
                        if include_pool_reads:
                            if kind == 1:
                                target = (pc + synth_disp[word]) & mask
                                if target < rom_hi and target + 2 <= data_len:
                                    if (
                                        not has_suppressed
                                        or (fa, pc, target, "read") not in suppressed
                                    ):
                                        mn = (
                                            mn_delay_table[word] if prev_delayed else mn_table[word]
                                        )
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
                                    if (
                                        not has_suppressed
                                        or (fa, pc, target, "read") not in suppressed
                                    ):
                                        mn = (
                                            mn_delay_table[word] if prev_delayed else mn_table[word]
                                        )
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
                    pc += _step_at(image_data, pc, end)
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


def iter_references_from_dir(
    export_dir: str | Path,
    *,
    data: bytes | None = None,
    ranges: dict[int, tuple[tuple[int, int], ...]] | None = None,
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


_iter_references_from_dir = iter_references_from_dir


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


def check_compact_references(
    export_dir: str | Path,
    ranges: dict[int, tuple[tuple[int, int], ...]],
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
    data_len = len(image_data)
    _validate_ranges_bounds(ranges, data_len, str(export_dir))
    range_index = _RangeIndex(ranges)
    errors: list[str] = []
    extra_errors = 0

    def record(message: str) -> None:
        nonlocal extra_errors
        if len(errors) < limit:
            errors.append(message)
        else:
            extra_errors += 1

    try:
        seen: set[tuple[int, int, int, str]] = set()
        with ref_path.open(newline="", encoding="utf-8") as source:
            reader = csv.reader(source)
            header = next(reader, None)
            if header is None or tuple(header) != REFERENCE_FIELDS_V2:
                return [f"{ref_path}: header {header!r}; expected {list(REFERENCE_FIELDS_V2)}"]
            for row_num, raw in enumerate(reader, 2):
                context = f"{ref_path}:{row_num}"
                if len(raw) != 4:
                    record(f"{context}: expected 4 columns, got {len(raw)}")
                    continue
                fa_s, ia_s, ra_s, rt = raw
                if (
                    not _ADDR_RE.fullmatch(fa_s)
                    or not _ADDR_RE.fullmatch(ia_s)
                    or not _ADDR_RE.fullmatch(ra_s)
                    or not rt
                ):
                    record(f"{context}: malformed v2 reference row")
                    continue
                fa = int(fa_s, 16)
                ia = int(ia_s, 16)
                ra = int(ra_s, 16)
                key = (fa, ia, ra, rt)
                if key in seen:
                    record(f"{context}: duplicate reference row {fa_s}:{ia_s} -> {ra_s} ({rt})")
                    continue
                seen.add(key)
                if ia + 2 > data_len:
                    record(f"{context}: ins_addr {ia_s} exceeds image size 0x{data_len:x}")
                    continue
                if not range_index.contains_func_insn(fa, ia, image_data):
                    record(f"{context}: ins_addr {ia_s} is outside body of function {fa_s}")
                    continue
                word = (image_data[ia] << 8) | image_data[ia + 1]
                synth = _synthesized_ref(word, ia, data_len)
                if rt[0] == "-":
                    base_rt = rt[1:]
                    if not base_rt or synth is None or synth[0] != ra or synth[1] != base_rt:
                        record(f"{context}: invalid tombstone {rt!r} at {fa_s}:{ia_s} -> {ra_s}")
                elif synth is not None and synth[0] == ra and synth[1] == rt:
                    record(f"{context}: unelided trivial {rt} reference at {fa_s}:{ia_s} -> {ra_s}")
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        return [f"{ref_path}: cannot read function_references.csv: {error}"]

    if extra_errors:
        errors.append(f"... and {extra_errors} more compact-reference violation(s)")
    return errors
