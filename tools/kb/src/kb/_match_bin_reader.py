"""Binary reader and donor pattern matching verifiers for `kb.match`."""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kb import derive, repo, sh2, sites, vocab
from kb._match_verify import Context, _compared, _images_of, _rom_range

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_BIN_READER_REQUIRED = frozenset({"reader", "pool", "words"})
_BIN_READER_OPTIONAL = frozenset({"offset", "call", "wrapper", "anchor", "donor_anchor", "shape"})
_BIN_READER_MAX_SPAN = 0x2000
_BIN_READER_MAX_OFFSET = 0x1000
_BIN_READER_CALL_BACKTRACK = 48


def _bin_hex_addr(value: object, name: str, align: int = 2) -> tuple[int | None, str | None]:
    if not isinstance(value, str) or not vocab.ADDRESS.fullmatch(value):
        return None, f"{name} {value!r} is not an eight-digit lowercase hexadecimal address"
    addr = int(value, 16)
    if addr % align:
        return None, f"{name} {value} is not {align}-byte aligned"
    return addr, None


def _decode_pool4(data: bytes, site: int) -> tuple[int, int, int | None] | None:
    """Decode a 32-bit PC-relative pool load at `site` -> (pool, literal, dest) or None."""
    if site < 0 or site + 2 > len(data) or site % 2:
        return None
    insn = sh2.decode(derive._word(data, site), site)  # noqa: SLF001
    if not (insn.value is not None and insn.value[0] == "pool" and insn.value[2] == 4):
        return None
    pool = insn.value[1]
    if pool < 0 or pool + 4 > len(data):
        return None
    return int(pool), derive._long(data, pool), insn.dest  # noqa: SLF001


def _resolve_bin_call(data: bytes, reader: int, call_site: int) -> int | None:
    """Resolve `bsr disp` or `jsr @Rn` via pool load in `[reader, call_site)` from `.bin`."""
    if call_site < 0 or call_site + 2 > len(data) or call_site % 2:
        return None
    word = derive._word(data, call_site)  # noqa: SLF001
    insn = sh2.decode(word, call_site)
    if insn.flow == "call" and insn.target is not None:
        return insn.target
    if (word & 0xF0FF) == 0x400B:
        reg = (word >> 8) & 0xF
        floor = max(reader, call_site - 2 * _BIN_READER_CALL_BACKTRACK)
        for pc in range(call_site - 2, floor - 2, -2):
            prev = sh2.decode(derive._word(data, pc), pc)  # noqa: SLF001
            if reg in prev.writes:
                if prev.value is not None and prev.value[0] == "pool" and prev.value[2] == 4:
                    pool = prev.value[1]
                    if pool >= 0 and pool + 4 <= len(data):
                        return derive._long(data, pool)  # noqa: SLF001
                return None
            if prev.flow == "return":
                return None
    return None


def _count_donor_pattern_matches(  # noqa: C901, PLR0912, PLR0913, PLR0917
    layout_id: str,
    root: Path,
    donor_rom: str,
    donor_data: bytes,
    pattern: tuple[int, ...],
    words: int,
    use_shape: bool,  # noqa: FBT001
    canonical_rom: str,
) -> int:
    from kb import match  # noqa: PLC0415

    if (
        not use_shape
        and donor_rom == canonical_rom
        and (root / repo.CONFIG).is_file()
        and layout_id in repo.config(root).get("l0", {}).get("census", {})
    ):
        donor_code = match.code(layout_id, root)
        if words >= donor_code.gram and donor_data == donor_code.data:
            donor_owners = sites.owners(layout_id, root)
            donor_bodies = sites.bodies(layout_id, root)
            matches = 0
            span_bytes = 2 * (words - 1)
            for start_addr in donor_code.find(pattern):
                end_addr = start_addr + span_bytes
                for fn in donor_owners.get(start_addr, set()):
                    body = donor_bodies[fn]
                    idx = bisect.bisect_left(body, start_addr)
                    if (
                        idx + words - 1 < len(body)
                        and body[idx] == start_addr
                        and body[idx + words - 1] == end_addr
                    ):
                        matches += 1
            return matches
    mask_fn = match.shape if use_shape else match.masked
    donor_matches = 0
    for body in sites.bodies(layout_id, root).values():
        if len(body) < words:
            continue
        start_addr = body[0]
        if body[-1] - start_addr == 2 * (len(body) - 1) and _rom_range(
            donor_data, start_addr, 2 * len(body)
        ):
            run = tuple(
                mask_fn((donor_data[start_addr + 2 * i] << 8) | donor_data[start_addr + 2 * i + 1])
                for i in range(len(body))
            )
            for i in range(len(run) - words + 1):
                if run[i : i + words] == pattern:
                    donor_matches += 1
        else:
            body_words = [mask_fn((donor_data[a] << 8) | donor_data[a + 1]) for a in body]
            for i in range(len(body) - words + 1):
                if (
                    body[i + words - 1] - body[i] == 2 * (words - 1)
                    and tuple(body_words[i : i + words]) == pattern
                ):
                    donor_matches += 1
    return donor_matches


def _masked_bin_span(  # noqa: PLR0913, PLR0917
    data_a: bytes,
    site_a: int,
    min_a: int,
    data_b: bytes,
    site_b: int,
    min_b: int,
    max_b: int | None = None,
    mask_fn: Callable[[int], int] | None = None,
    stop: int | None = None,
) -> int:
    """Contiguous masked SH-2E instruction run containing `(site_a, site_b)`."""
    if mask_fn is None:
        from kb import match  # noqa: PLC0415

        mask_fn = match.masked
    len_a = len(data_a)
    limit_b = len(data_b) if max_b is None else min(len(data_b), max_b)
    if site_a < min_a or site_a + 2 > len_a or site_b < min_b or site_b + 2 > limit_b:
        return 0
    if mask_fn((data_a[site_a] << 8) | data_a[site_a + 1]) != mask_fn(
        (data_b[site_b] << 8) | data_b[site_b + 1]
    ):
        return 0
    left = 0
    pa, pb = site_a - 2, site_b - 2
    while (
        pa >= min_a
        and pb >= min_b
        and (stop is None or left + 1 < stop)
        and mask_fn((data_a[pa] << 8) | data_a[pa + 1])
        == mask_fn((data_b[pb] << 8) | data_b[pb + 1])
    ):
        left += 1
        pa -= 2
        pb -= 2
    right = 0
    pa, pb = site_a + 2, site_b + 2
    while (
        pa + 2 <= len_a
        and pb + 2 <= limit_b
        and (stop is None or left + right + 1 < stop)
        and mask_fn((data_a[pa] << 8) | data_a[pa + 1])
        == mask_fn((data_b[pb] << 8) | data_b[pb + 1])
    ):
        right += 1
        pa += 2
        pb += 2
    return left + right + 1


@dataclass(frozen=True)
class _BinReaderSpec:
    reader: int
    pool: int
    words: int
    offset: int
    call_site: int | None
    wrapper: int | None
    anchor: int
    donor_anchor: int
    explicit_anchor: bool
    use_shape: bool


def _parse_bin_reader_spec(  # noqa: C901, PLR0911, PLR0912
    ctx: Context,
) -> tuple[_BinReaderSpec | None, str | None]:
    assert ctx.at is not None  # noqa: S101
    assert ctx.to is not None  # noqa: S101
    spec: Any = ctx.item.get("value")
    if not isinstance(spec, dict):
        return None, "value is not a bin-reader table"
    missing = sorted(_BIN_READER_REQUIRED - set(spec))
    if missing:
        return None, f"bin-reader value lacks {', '.join(missing)}"
    extra = sorted(set(spec) - _BIN_READER_REQUIRED - _BIN_READER_OPTIONAL)
    if extra:
        return None, f"bin-reader value has unknown keys {', '.join(extra)}"
    reader, err = _bin_hex_addr(spec["reader"], "reader", align=2)
    if err is not None:
        return None, err
    pool, err = _bin_hex_addr(spec["pool"], "pool", align=4)
    if err is not None:
        return None, err
    assert reader is not None  # noqa: S101
    assert pool is not None  # noqa: S101
    words = spec["words"]
    if isinstance(words, bool) or not isinstance(words, int) or words < ctx.minimum:
        return None, f"words {words!r}; bin-reader needs at least {ctx.minimum}"
    offset = spec.get("offset", 0)
    if (
        isinstance(offset, bool)
        or not isinstance(offset, int)
        or not 0 <= offset <= _BIN_READER_MAX_OFFSET
    ):
        return None, f"offset {offset!r} outside 0..{_BIN_READER_MAX_OFFSET}"
    if ("call" in spec) != ("wrapper" in spec):
        return None, "bin-reader call and wrapper must be stated together"
    call_site: int | None = None
    wrapper: int | None = None
    if "call" in spec:
        call_site, err = _bin_hex_addr(spec["call"], "call", align=2)
        if err is not None:
            return None, err
        wrapper, err = _bin_hex_addr(spec["wrapper"], "wrapper", align=2)
        if err is not None:
            return None, err
    if ("anchor" in spec) != ("donor_anchor" in spec):
        return None, "bin-reader anchor and donor_anchor must be stated together"
    use_shape = spec.get("shape", False)
    if not isinstance(use_shape, bool):
        return None, f"bin-reader shape {use_shape!r} is not boolean"
    _, at_site = ctx.at
    _, to_site = ctx.to
    if at_site % 2 or to_site % 2:
        return None, "at and to must be 2-byte aligned instruction addresses"
    if not reader <= at_site < reader + _BIN_READER_MAX_SPAN:
        return (
            None,
            (
                f"at {at_site:08x} lies outside reader "
                f"{reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
            ),
        )
    if call_site is not None and not reader <= call_site < reader + _BIN_READER_MAX_SPAN:
        return (
            None,
            (
                f"call {call_site:08x} lies outside reader "
                f"{reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
            ),
        )
    explicit_anchor = "anchor" in spec
    if explicit_anchor:
        anchor_val, err = _bin_hex_addr(spec["anchor"], "anchor", align=2)
        if err is not None:
            return None, err
        donor_anchor_val, err = _bin_hex_addr(spec["donor_anchor"], "donor_anchor", align=2)
        if err is not None:
            return None, err
        assert anchor_val is not None  # noqa: S101
        assert donor_anchor_val is not None  # noqa: S101
        if not reader <= anchor_val < reader + _BIN_READER_MAX_SPAN:
            return (
                None,
                (
                    f"anchor {anchor_val:08x} lies outside reader "
                    f"{reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
                ),
            )
        if abs(at_site - anchor_val) >= _BIN_READER_MAX_OFFSET:
            return None, f"anchor {anchor_val:08x} is too far from at {at_site:08x}"
        anchor, donor_anchor = anchor_val, donor_anchor_val
    else:
        anchor, donor_anchor = at_site, to_site
    return (
        _BinReaderSpec(
            reader=reader,
            pool=pool,
            words=words,
            offset=offset,
            call_site=call_site,
            wrapper=wrapper,
            anchor=anchor,
            donor_anchor=donor_anchor,
            explicit_anchor=explicit_anchor,
            use_shape=use_shape,
        ),
        None,
    )


def _check_bin_reader_targets(  # noqa: PLR0911
    ctx: Context,
    parsed: _BinReaderSpec,
    at_site: int,
    target_images: list[tuple[str, bytes]],
) -> tuple[set[int | None], str | None]:
    target_dests: set[int | None] = set()
    for rom, data in target_images:
        if parsed.reader >= len(data):
            return target_dests, f"{rom}: reader {parsed.reader:08x} lies outside image"
        decoded = _decode_pool4(data, at_site)
        if decoded is None:
            return target_dests, f"{rom}: {at_site:08x} is not a 32-bit PC-relative pool load"
        found_pool, found_lit, dest = decoded
        if found_pool != parsed.pool:
            return (
                target_dests,
                f"{rom}: load at {at_site:08x} reads pool {found_pool:08x}, not {parsed.pool:08x}",
            )
        effective = (found_lit + parsed.offset) & sh2.MASK
        if effective != ctx.symbol.address:
            return (
                target_dests,
                (
                    f"{rom}: pool {parsed.pool:08x} holds {found_lit:08x} (+{parsed.offset:#x} = "
                    f"{effective:08x}), not {ctx.symbol.address:08x}"
                ),
            )
        target_dests.add(dest)
        if parsed.call_site is not None:
            assert parsed.wrapper is not None  # noqa: S101
            if parsed.wrapper >= len(data):
                return target_dests, f"{rom}: wrapper {parsed.wrapper:08x} lies outside image"
            target_fn = _resolve_bin_call(data, parsed.reader, parsed.call_site)
            if target_fn != parsed.wrapper:
                shown = f"{target_fn:08x}" if target_fn is not None else "no call target"
                return (
                    target_dests,
                    (
                        f"{rom}: call at {parsed.call_site:08x} resolves to {shown}, "
                        f"not {parsed.wrapper:08x}"
                    ),
                )
    return target_dests, None


def _donor_bounds(
    ctx: Context,
    parsed: _BinReaderSpec,
    to_layout: str,
    to_site: int,
) -> tuple[int, int | None, str | None]:
    if not repo.has_l0(ctx.model.layouts.get(to_layout)):
        return 0, None, None
    owned = sites.owners(to_layout, ctx.model.root)
    to_funcs = owned.get(to_site, set())
    if not to_funcs:
        return 0, None, f"L0 of {to_layout} holds no function instruction at {to_site:08x}"
    if parsed.explicit_anchor:
        common = to_funcs & owned.get(parsed.donor_anchor, set())
        if not common:
            return (
                0,
                None,
                (
                    f"donor_anchor {to_layout}:{parsed.donor_anchor:08x} does not share an L0 "
                    f"function with {to_layout}:{to_site:08x}"
                ),
            )
        donor_funcs = common
    else:
        donor_funcs = to_funcs
    donor_bodies = sites.bodies(to_layout, ctx.model.root)
    donor_min = min(donor_bodies[fn][0] for fn in donor_funcs)
    donor_max = max(donor_bodies[fn][-1] for fn in donor_funcs) + 2
    return donor_min, donor_max, None


def _verify_bin_reader(ctx: Context) -> str | None:  # noqa: C901, PLR0911
    """Verify a compact reader/literal-pool/wrapper binding directly against stock `.bin` images."""
    from kb import match  # noqa: PLC0415

    failure = _compared(ctx)
    if failure is not None:
        return failure
    assert ctx.at is not None  # noqa: S101
    assert ctx.to is not None  # noqa: S101
    assert ctx.other is not None  # noqa: S101
    parsed, err = _parse_bin_reader_spec(ctx)
    if err is not None:
        return err
    assert parsed is not None  # noqa: S101
    at_layout, at_site = ctx.at
    to_layout, to_site = ctx.to
    target_images = _images_of(ctx, at_layout)
    donor_images = _images_of(ctx, to_layout)
    if not target_images:
        return f"{at_layout} has no applicable ROM image"
    if not donor_images:
        return f"{to_layout} has no applicable ROM image"
    target_dests, err = _check_bin_reader_targets(ctx, parsed, at_site, target_images)
    if err is not None:
        return err
    donor_min, donor_max, err = _donor_bounds(ctx, parsed, to_layout, to_site)
    if err is not None:
        return err
    mask_fn = match.shape if parsed.use_shape else match.masked
    for rom, donor_data in donor_images:
        src_decoded = _decode_pool4(donor_data, to_site)
        if src_decoded is None:
            return f"{rom}: donor {to_site:08x} is not a 32-bit PC-relative pool load"
        _, src_lit, src_dest = src_decoded
        src_effective = (src_lit + parsed.offset) & sh2.MASK
        if src_effective != ctx.other.address:
            return (
                f"{rom}: donor load at {to_site:08x} resolves {src_lit:08x} (+{parsed.offset:#x} = "
                f"{src_effective:08x}), not {ctx.other.address:08x}"
            )
        if (
            not parsed.explicit_anchor
            and not parsed.use_shape
            and any(dest != src_dest for dest in target_dests)
        ):
            return (
                f"{rom}: register mismatch between {at_layout}:{at_site:08x} "
                f"and {to_layout}:{to_site:08x}"
            )
        for target_rom, target_data in target_images:
            span = _masked_bin_span(
                target_data,
                parsed.anchor,
                parsed.reader,
                donor_data,
                parsed.donor_anchor,
                donor_min,
                donor_max,
                mask_fn=mask_fn,
                stop=parsed.words,
            )
            if span < parsed.words:
                return (
                    f"{target_rom} vs {rom}: masked homology at "
                    f"{parsed.anchor:08x}/{parsed.donor_anchor:08x} "
                    f"is {span} words, fewer than {parsed.words}"
                )
    return None
