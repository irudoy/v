"""Homology, interp-contract, manual, test, and bin-reader verifiers for `kb.match`."""

from __future__ import annotations

import ast
import hashlib
import weakref
from collections import defaultdict
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from kb import derive, repo, sh2, sites
from kb._match_bin_reader import (  # noqa: F401
    _BIN_READER_CALL_BACKTRACK,
    _BIN_READER_MAX_OFFSET,
    _BIN_READER_MAX_SPAN,
    _BIN_READER_OPTIONAL,
    _BIN_READER_REQUIRED,
    _bin_hex_addr,
    _count_donor_pattern_matches,
    _decode_pool4,
    _masked_bin_span,
    _resolve_bin_call,
    _verify_bin_reader,
)
from kb._match_verify import (
    Context,
    _compared,
    _counterpart,
    _image_reference,
    _images_of,
    _int,
    _own,
    _owned_data,
    _relation,
    _requires_l0,
    _rom_range,
    _stated_count,
    _verify_byte_identical,
    _verify_did_table,
    _verify_function_match,
    _verify_l0,
    _verify_l0_context,
    _verify_rom_bytes,
)
from kb.model import SymbolKey

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kb.model import Meaning, Model, Symbol


def _parse_masked_match_value(
    ctx: Context,
) -> tuple[int, bool, int | None, int, str | None]:
    raw_value = ctx.item["value"]
    use_shape = False
    target_size_override: int | None = None
    match_offset = 0
    if isinstance(raw_value, dict):
        extra = sorted(set(raw_value) - {"words", "shape", "size", "offset"})
        if extra:
            return 0, False, None, 0, f"masked-match value has unknown keys {', '.join(extra)}"
        words = _int(raw_value.get("words"))
        shape_flag = raw_value.get("shape", False)
        if not isinstance(shape_flag, bool):
            return 0, False, None, 0, f"masked-match shape {shape_flag!r} is not boolean"
        use_shape = shape_flag
        if "size" in raw_value:
            target_size_override = _int(raw_value["size"])
            if (
                target_size_override is None
                or target_size_override <= 0
                or target_size_override % 2
                or target_size_override > 4096
            ):
                return 0, False, None, 0, f"masked-match size {raw_value['size']!r} is invalid"
        if "offset" in raw_value:
            parsed_offset = _int(raw_value["offset"])
            if parsed_offset is None or parsed_offset < 0 or parsed_offset % 2:
                return 0, False, None, 0, f"masked-match offset {raw_value['offset']!r} is invalid"
            match_offset = parsed_offset
    else:
        words = _int(raw_value)
    if words is None or words < ctx.minimum:
        return 0, False, None, 0, f"{ctx.item['value']} words; a match needs {ctx.minimum}"
    return words, use_shape, target_size_override, match_offset, None


def _verify_masked_match_l0(ctx: Context, words: int) -> str | None:
    assert ctx.at is not None  # noqa: S101
    assert ctx.to is not None  # noqa: S101
    if isinstance(ctx.item["value"], dict):
        return "L0 masked-match requires an integer word count"
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure is not None:
        return failure
    at_code, to_code = ctx.code("at"), ctx.code("to")
    pattern = at_code.pattern(ctx.at[1], words)
    if pattern is None or pattern != to_code.pattern(ctx.to[1], words):
        return f"the {words} masked words at {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
    failure = _stated_count(ctx, len(at_code.find(pattern)) * len(to_code.find(pattern)))
    if failure is not None:
        return failure
    if not any(
        _relation(ctx, ctx.at[1] + 2 * offset, ctx.to[1] + 2 * offset) for offset in range(words)
    ):
        return "no aligned instruction relates the symbol and its counterpart"
    return None


def _verify_masked_match_non_l0(  # noqa: C901, PLR0911, PLR0912
    ctx: Context,
    words: int,
    *,
    use_shape: bool,
    target_size_override: int | None,
    match_offset: int,
) -> str | None:
    from kb import match  # noqa: PLC0415

    assert ctx.at is not None  # noqa: S101
    assert ctx.to is not None  # noqa: S101
    assert ctx.other is not None  # noqa: S101
    if ctx.symbol.kind != "fn":
        return _requires_l0(ctx, ctx.at[0], ctx.to[0])
    failure = _requires_l0(ctx, ctx.to[0])
    if failure is not None:
        return failure
    if (ctx.at[1], ctx.to[1]) != (ctx.symbol.address, ctx.other.address):
        return "the functions are not the symbol and its counterpart"
    if ctx.at[1] % 2:
        return "at must be a 2-byte aligned instruction address"
    donor_sig = repo.signatures(ctx.to[0], ctx.model.root).get(ctx.to[1])
    if donor_sig is None:
        return f"{ctx.to[0]}:{ctx.to[1]:08x} is no function of L0"
    donor_size = donor_sig[0]
    target_size = target_size_override if target_size_override is not None else donor_size
    if match_offset + 2 * words > min(donor_size, target_size):
        return (
            f"{words} words at offset {match_offset} exceed function size "
            f"({donor_size}/{target_size})"
        )
    donor_images = _images_of(ctx, ctx.to[0])
    if not donor_images:
        return f"{ctx.to[0]} has no applicable ROM image for masked-match verification"
    selected = _images_of(ctx, ctx.at[0])
    if not selected:
        return f"{ctx.at[0]} has no applicable ROM image for masked-match verification"
    mask_fn = match.shape if use_shape else match.masked
    donor_rom, donor_data = donor_images[0]
    if not _rom_range(donor_data, ctx.to[1], donor_size):
        return f"the {donor_size}-byte range {ctx.to[0]}:{ctx.to[1]:08x} is outside {donor_rom}"
    pattern = tuple(
        mask_fn(derive._word(donor_data, ctx.to[1] + match_offset + 2 * offset))  # noqa: SLF001
        for offset in range(words)
    )
    for other_rom, other_data in donor_images[1:]:
        if not _rom_range(other_data, ctx.to[1], donor_size):
            return f"the {donor_size}-byte range {ctx.to[0]}:{ctx.to[1]:08x} is outside {other_rom}"
        other_pat = tuple(
            mask_fn(derive._word(other_data, ctx.to[1] + match_offset + 2 * offset))  # noqa: SLF001
            for offset in range(words)
        )
        if other_pat != pattern:
            return (
                f"{other_rom}: the {words} masked words at {ctx.to[1]:08x} "
                f"disagree with {donor_rom}"
            )
    donor_matches = _count_donor_pattern_matches(
        ctx.to[0],
        ctx.model.root,
        donor_rom,
        donor_data,
        pattern,
        words,
        use_shape,
        ctx.model.layouts[ctx.to[0]].image,
    )
    failure = _stated_count(ctx, donor_matches)
    if failure is not None:
        return failure
    digest = ctx.item.get("sha256")
    if target_size_override is not None and digest is None:
        return "masked-match with size override requires sha256"
    for rom, data in selected:
        if not _rom_range(data, ctx.at[1], target_size):
            return f"the {target_size}-byte range {ctx.at[0]}:{ctx.at[1]:08x} is outside {rom}"
        found = tuple(
            mask_fn(derive._word(data, ctx.at[1] + match_offset + 2 * offset))  # noqa: SLF001
            for offset in range(words)
        )
        if found != pattern:
            return f"{rom}: the {words} masked words at {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
        if digest is not None:
            actual = hashlib.sha256(data[ctx.at[1] : ctx.at[1] + target_size]).hexdigest()
            if actual != digest:
                return f"the {target_size} bytes of {rom} at {ctx.at[1]:08x} differ from sha256"
    return None


def _verify_masked_match(ctx: Context) -> str | None:
    failure = _compared(ctx)
    if failure is not None:
        return failure
    assert ctx.at is not None  # noqa: S101
    words, use_shape, target_size_override, match_offset, err = _parse_masked_match_value(ctx)
    if err is not None:
        return err
    if repo.has_l0(ctx.model.layouts.get(ctx.at[0])):
        return _verify_masked_match_l0(ctx, words)
    return _verify_masked_match_non_l0(
        ctx,
        words,
        use_shape=use_shape,
        target_size_override=target_size_override,
        match_offset=match_offset,
    )


def homologous(
    model: Model,
    layout: str,
    entry: int,
    other_layout: str,
    other_entry: int,
) -> bool:
    """Functions of one `fn` meaning, or a pair whose hash of some class is
    unique on both layouts."""
    from kb import match  # noqa: PLC0415

    here = model.symbols.get(SymbolKey(layout, "fn", entry))
    there = model.symbols.get(SymbolKey(other_layout, "fn", other_entry))
    if here is not None and there is not None and here.meaning is there.meaning:
        return True
    left, right = match.code(layout, model.root), match.code(other_layout, model.root)
    first, second = left.functions.get(entry), right.functions.get(other_entry)
    if first is None or second is None:
        return False
    return any(
        first.hashes[index] == second.hashes[index]
        and left.hashed[name][first.hashes[index]] == 1
        and right.hashed[name][second.hashes[index]] == 1
        for index, name in enumerate(match.HASHES)
    )


def _verify_literal_pool(ctx: Context) -> str | None:  # noqa: PLR0911
    failure = _compared(ctx)
    if failure is not None:
        return failure
    assert ctx.at is not None  # noqa: S101
    assert ctx.to is not None  # noqa: S101
    assert ctx.other is not None  # noqa: S101
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure is not None:
        return failure
    at_code, to_code = ctx.code("at"), ctx.code("to")
    value = _int("0x" + str(ctx.item["value"]).lower().removeprefix("0x"))
    here = derive._long(at_code.data, ctx.at[1])  # noqa: SLF001
    there = derive._long(to_code.data, ctx.to[1])  # noqa: SLF001
    if here != value:
        return f"the literal at {ctx.at[1]:08x} is {here:08x}, not {ctx.item['value']}"
    if (here, there) != (ctx.symbol.address, ctx.other.address):
        return "the literals are not the addresses of the symbol and its counterpart"
    for site in sorted(at_code.pooled.get(ctx.at[1], ())):
        region = at_code.aligned(site, to_code)
        if region is not None and to_code.literals.get(region.site, (None,))[0] == ctx.to[1]:
            return None
        place = at_code.ordinal(site)
        for other_site in sorted(to_code.pooled.get(ctx.to[1], ())):
            other_place = to_code.ordinal(other_site)
            if (
                place is not None
                and other_place is not None
                and place[1] == other_place[1]
                and homologous(ctx.model, ctx.at[0], place[0], ctx.to[0], other_place[0])
            ):
                return None
    return "no load of the pool at `at` aligns with a load of the pool at `to`"


def _verify_call_ordinal(ctx: Context) -> str | None:  # noqa: PLR0911
    failure = _compared(ctx)
    if failure is not None:
        return failure
    assert ctx.at is not None  # noqa: S101
    assert ctx.to is not None  # noqa: S101
    assert ctx.other is not None  # noqa: S101
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure is not None:
        return failure
    at_code, to_code = ctx.code("at"), ctx.code("to")
    here, there = at_code.call_ordinal(ctx.at[1]), to_code.call_ordinal(ctx.to[1])
    if here is None or there is None:
        return "`at` and `to` are not both calls of L0 functions"
    ordinal = _int(ctx.item["value"])
    if (here[1], there[1]) != (ordinal, ordinal):
        return (
            f"the calls are the calls {here[1]} and {there[1]} of their functions, "
            f"not {ctx.item['value']}"
        )
    if not homologous(ctx.model, ctx.at[0], here[0], ctx.to[0], there[0]):
        return "the calling functions are neither one meaning nor a unique hash pair"
    mine = {
        relation
        for address, relation in at_code.touches(ctx.at[1])
        if address == ctx.symbol.address
    }
    if not mine:
        return f"the call at `at` does not relate {ctx.symbol.address:08x}"
    candidates = {address for address, relation in to_code.touches(ctx.to[1]) if relation in mine}
    if ctx.other.address not in candidates:
        return f"the call at `to` does not relate {ctx.other.address:08x} in the same way"
    return _stated_count(ctx, len(candidates))


def interp_entry(model: Model, symbol: Symbol) -> tuple[Symbol, int] | None:
    """(kernel, entry) of the `[interp]` of a function on its layout: the
    symbol of the kernel meaning there and the address of the kernel entry, or
    None."""
    table = symbol.value("interp")
    held = model.symbols.get(table.get("kernel")) if isinstance(table, dict) else None
    kernel = (
        held.meaning.symbols.get(symbol.layout)
        if held is not None and held.meaning is not None
        else None
    )
    if kernel is None or not isinstance(table, dict):
        return None
    return kernel, kernel.address + int(table.get("offset") or 0)


def kernel_calls(model: Model, symbol: Symbol, entry: int) -> list[int]:
    """The instructions of the L0 body of a function that reference `entry`."""
    references = sites.references(symbol.layout, model.root)
    return [
        site
        for site in sites.bodies(symbol.layout, model.root).get(symbol.address, ())
        if entry in references.get(site, set())
    ]


def _calls_kernel(model: Model, symbol: Symbol) -> str | None:
    """None when a wrapper is its own kernel or its L0 body references the
    kernel entry of its `[interp]`, else what fails."""
    found = interp_entry(model, symbol)
    if found is None:
        return f"the [interp] of {symbol.key.key} names no kernel on {symbol.layout}"
    kernel, entry = found
    if kernel is symbol or kernel_calls(model, symbol, entry):
        return None
    return f"L0 of {symbol.layout} holds no call of {entry:08x} in {symbol.address:08x}"


_WRAPPERS: weakref.WeakKeyDictionary[Model, dict[int, list[Meaning]]] = weakref.WeakKeyDictionary()


def _wrappers(model: Model) -> dict[int, list[Meaning]]:
    """{id of a kernel meaning: the meanings whose `[interp]` names it}."""
    found = _WRAPPERS.get(model)
    if found is None:
        built: dict[int, list[Meaning]] = defaultdict(list)
        for meaning in model.meanings:
            tables = [meaning.props.get("interp")]
            tables += [symbol.props.get("interp") for symbol in meaning.symbols.values()]
            kernels = {
                id(held.meaning)
                for held in (
                    model.symbols.get(table.get("kernel"))
                    for table in tables
                    if isinstance(table, dict)
                )
                if held is not None and held.meaning is not None
            }
            for kernel in kernels:
                built[kernel].append(meaning)
        _WRAPPERS[model] = built
        return built
    return found


def _verify_interp_contract(ctx: Context) -> str | None:  # noqa: C901, PLR0911
    from kb import match  # noqa: PLC0415

    failure = _counterpart(ctx)
    if failure is not None:
        return failure
    assert ctx.other is not None  # noqa: S101
    failure = _requires_l0(ctx, ctx.symbol.layout, ctx.other.layout)
    if failure is not None:
        return failure
    if ctx.symbol.kind != "fn":
        return "interp-contract evidence relates two functions"
    model, symbol, other = ctx.model, ctx.symbol, ctx.other
    if not ctx.named and ctx.to is not None and ctx.to[1] != other.address:
        return f"`to` locates {ctx.to[1]:08x}, not {other.key.key}"
    key = _int("0x" + str(ctx.item["key"]).lower().removeprefix("0x"))
    mine: dict[str, Any] = symbol.value("interp") or {}
    theirs: dict[str, Any] = other.value("interp") or {}
    if mine or theirs:
        if key != other.address:
            return f"key {ctx.item['key']} is not the address of {other.key.key}"
        differ = [name for name in match.CONTRACT_KEYS if mine.get(name) != theirs.get(name)]
        if differ:
            return f"the interpolation contracts differ in {', '.join(differ)}"
        return _calls_kernel(model, symbol) or _calls_kernel(model, other)
    for wrapper in _wrappers(model).get(id(symbol.meaning), ()):
        here, there = wrapper.symbols.get(symbol.layout), wrapper.symbols.get(other.layout)
        if here is None or there is None:
            continue
        mine_entry, theirs_entry = interp_entry(model, here), interp_entry(model, there)
        if (
            mine_entry is not None
            and theirs_entry is not None
            and mine_entry[0] is symbol
            and theirs_entry[0] is other
            and theirs_entry[1] == key
            and _calls_kernel(model, here) is None
            and _calls_kernel(model, there) is None
        ):
            return None
    return (
        f"no wrapper of one meaning on {symbol.layout} and {other.layout} calls the kernel "
        f"entry {ctx.item['key']} of {other.key.key}"
    )


def mcu_manual(model: Model, key: object) -> bool:
    """Whether a `manual` key cites the hardware manual of the MCU: it starts
    with a prefix of `[manual] mcu` of tools/kb/config.toml."""
    prefixes = tuple(model.config.get("manual", {}).get("mcu", ()))
    return bool(prefixes) and str(key or "").startswith(prefixes)


def _verify_indirect(ctx: Context) -> str | None:
    """A `base` item: the instruction or pool literal at `at` references the
    base, the address of the symbol minus `value`. Other modes hold here."""
    if ctx.item["mode"] != "base":
        return None
    failure = _own(ctx)
    if failure is not None:
        return failure
    offset = _int(ctx.item.get("value"))
    if offset is None:
        return "a base item states the offset of the symbol from its base as `value`"
    assert ctx.at is not None  # noqa: S101
    layout, site = ctx.at
    failure = _requires_l0(ctx, layout)
    if failure is not None:
        return failure
    base = (ctx.symbol.address - offset) & sh2.MASK
    exact = _owned_data(ctx.model, ctx.symbol)
    if base in sites.references(layout, ctx.model.root, effective=exact).get(site, set()) or (
        exact and _image_reference(ctx, base)
    ):
        return None
    return f"L0 of {layout} holds no reference to the base {base:08x} at {site:08x}"


def _verify_manual(ctx: Context) -> str | None:
    """A homology item: the symbol and its counterpart lie at one address, and
    the counterpart cites the same key of the hardware manual of the MCU as
    identity evidence. Identity items hold here."""
    if ctx.item.get("supports", "identity") != "homology":
        return None
    failure = _counterpart(ctx)
    if failure is not None:
        return failure
    assert ctx.other is not None  # noqa: S101
    key = ctx.item["key"]
    if not mcu_manual(ctx.model, key):
        return f"key {key} cites no hardware manual of the MCU"
    if ctx.other.address != ctx.symbol.address:
        return (
            f"{ctx.other.key.key} lies at {ctx.other.address:08x}, not at {ctx.symbol.address:08x}"
        )
    if not any(
        item.get("kind") == "manual"
        and item.get("key") == key
        and item.get("supports", "identity") == "identity"
        for item in ctx.other.evidence
    ):
        return f"{ctx.other.key.key} cites no {key} as identity evidence"
    return None


_TEST_FUNCTION_CACHE_ENTRIES = 128
_TEST_FUNCTION_SOURCE_BYTES = 256 << 10
_TEST_AST_PARSE = ast.parse
_TEST_AST_WALK = ast.walk


def _read_function_names(
    path: Path,
    source: bytes,
    parse: Callable[..., ast.AST],
    walk: Callable[[ast.AST], Any],
) -> frozenset[str]:
    tree = parse(source.decode("utf-8"), filename=str(path))
    return frozenset(
        node.name
        for node in walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


@lru_cache(maxsize=_TEST_FUNCTION_CACHE_ENTRIES)
def _functions_from_source(path: Path, source: bytes) -> frozenset[str]:
    """Immutable function names bound to exact UTF-8 bytes and filename."""
    return _read_function_names(path, source, _TEST_AST_PARSE, _TEST_AST_WALK)


def _functions_of(path: Path) -> frozenset[str]:
    """Read the current file; retain only bounded successful preparations."""
    source = path.read_bytes()
    parse = getattr(ast, "parse", None)
    walk = getattr(ast, "walk", None)
    if (
        len(source) <= _TEST_FUNCTION_SOURCE_BYTES
        and parse is _TEST_AST_PARSE
        and walk is _TEST_AST_WALK
    ):
        return _functions_from_source(path, source)
    assert callable(parse)  # noqa: S101
    assert callable(walk)  # noqa: S101
    return _read_function_names(path, source, parse, walk)


def _verify_test(ctx: Context) -> str | None:
    """`path` is a Python file of the repository that defines the test
    function `key`."""
    from kb import match  # noqa: PLC0415

    match.record_input(ctx.model.root, str(ctx.item["path"]))
    path = ctx.model.root / str(ctx.item["path"])
    if path.suffix != ".py" or not path.is_file():
        return f"{ctx.item['path']} is no Python file of the repository"
    if ctx.item["key"] not in _functions_of(path):
        return f"{ctx.item['path']} defines no function {ctx.item['key']}"
    return None


VERIFIERS: dict[str, Callable[[Context], str | None]] = {
    "l0": _verify_l0,
    "bin-reader": _verify_bin_reader,
    "l0-context": _verify_l0_context,
    "rom-bytes": _verify_rom_bytes,
    "did-table": _verify_did_table,
    "function-match": _verify_function_match,
    "byte-identical": _verify_byte_identical,
    "masked-match": _verify_masked_match,
    "literal-pool": _verify_literal_pool,
    "call-ordinal": _verify_call_ordinal,
    "interp-contract": _verify_interp_contract,
    "indirect": _verify_indirect,
    "manual": _verify_manual,
    "test": _verify_test,
}
