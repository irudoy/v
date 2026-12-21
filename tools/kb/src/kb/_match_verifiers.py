"""Homology, interp-contract, manual, test, and bin-reader verifiers for `kb.match`."""

import ast
import bisect
from collections import defaultdict
from functools import lru_cache
import hashlib
import weakref

from kb import derive, repo, sh2, sites, vocab
from kb._match_verify import (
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


def _verify_masked_match(ctx):
    from kb import match

    failure = _compared(ctx)
    if failure:
        return failure
    raw_value = ctx.item["value"]
    use_shape = False
    target_size_override = None
    match_offset = 0
    if isinstance(raw_value, dict):
        extra = sorted(set(raw_value) - {"words", "shape", "size", "offset"})
        if extra:
            return f"masked-match value has unknown keys {', '.join(extra)}"
        words = _int(raw_value.get("words"))
        use_shape = raw_value.get("shape", False)
        if not isinstance(use_shape, bool):
            return f"masked-match shape {use_shape!r} is not boolean"
        if "size" in raw_value:
            target_size_override = _int(raw_value["size"])
            if (
                target_size_override is None
                or target_size_override <= 0
                or target_size_override % 2
                or target_size_override > 4096
            ):
                return f"masked-match size {raw_value['size']!r} is invalid"
        if "offset" in raw_value:
            match_offset = _int(raw_value["offset"])
            if match_offset is None or match_offset < 0 or match_offset % 2:
                return f"masked-match offset {raw_value['offset']!r} is invalid"
    else:
        words = _int(raw_value)
    if words is None or words < ctx.minimum:
        return f"{ctx.item['value']} words; a match needs {ctx.minimum}"
    at_l0 = repo.has_l0(ctx.model.layouts.get(ctx.at[0]))
    if at_l0:
        if isinstance(raw_value, dict):
            return "L0 masked-match requires an integer word count"
        failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
        if failure:
            return failure
        at_code, to_code = ctx.code("at"), ctx.code("to")
        pattern = at_code.pattern(ctx.at[1], words)
        if pattern is None or pattern != to_code.pattern(ctx.to[1], words):
            return f"the {words} masked words at {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
        failure = _stated_count(ctx, len(at_code.find(pattern)) * len(to_code.find(pattern)))
        if failure:
            return failure
        if not any(
            _relation(ctx, ctx.at[1] + 2 * offset, ctx.to[1] + 2 * offset)
            for offset in range(words)
        ):
            return "no aligned instruction relates the symbol and its counterpart"
        return None
    if ctx.symbol.kind != "fn":
        return _requires_l0(ctx, ctx.at[0], ctx.to[0])
    failure = _requires_l0(ctx, ctx.to[0])
    if failure:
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
        return f"{words} words at offset {match_offset} exceed function size ({donor_size}/{target_size})"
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
        mask_fn(derive._word(donor_data, ctx.to[1] + match_offset + 2 * offset))
        for offset in range(words)
    )
    for other_rom, other_data in donor_images[1:]:
        if not _rom_range(other_data, ctx.to[1], donor_size):
            return f"the {donor_size}-byte range {ctx.to[0]}:{ctx.to[1]:08x} is outside {other_rom}"
        other_pat = tuple(
            mask_fn(derive._word(other_data, ctx.to[1] + match_offset + 2 * offset))
            for offset in range(words)
        )
        if other_pat != pattern:
            return f"{other_rom}: the {words} masked words at {ctx.to[1]:08x} disagree with {donor_rom}"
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
    if failure:
        return failure
    digest = ctx.item.get("sha256")
    if target_size_override is not None and digest is None:
        return "masked-match with size override requires sha256"
    for rom, data in selected:
        if not _rom_range(data, ctx.at[1], target_size):
            return f"the {target_size}-byte range {ctx.at[0]}:{ctx.at[1]:08x} is outside {rom}"
        found = tuple(
            mask_fn(derive._word(data, ctx.at[1] + match_offset + 2 * offset))
            for offset in range(words)
        )
        if found != pattern:
            return f"{rom}: the {words} masked words at {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
        if digest is not None:
            actual = hashlib.sha256(data[ctx.at[1] : ctx.at[1] + target_size]).hexdigest()
            if actual != digest:
                return f"the {target_size} bytes of {rom} at {ctx.at[1]:08x} differ from sha256"
    return None


def homologous(model, layout, entry, other_layout, other_entry):
    """Functions of one `fn` meaning, or a pair whose hash of some class is
    unique on both layouts."""
    from kb import match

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


def _verify_literal_pool(ctx):
    failure = _compared(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure:
        return failure
    at_code, to_code = ctx.code("at"), ctx.code("to")
    value = _int("0x" + str(ctx.item["value"]).lower().removeprefix("0x"))
    here = derive._long(at_code.data, ctx.at[1])
    there = derive._long(to_code.data, ctx.to[1])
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
                place
                and other_place
                and place[1] == other_place[1]
                and homologous(ctx.model, ctx.at[0], place[0], ctx.to[0], other_place[0])
            ):
                return None
    return "no load of the pool at `at` aligns with a load of the pool at `to`"


def _verify_call_ordinal(ctx):
    failure = _compared(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure:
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


def interp_entry(model, symbol):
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
    if kernel is None:
        return None
    return kernel, kernel.address + (table.get("offset") or 0)


def kernel_calls(model, symbol, entry):
    """The instructions of the L0 body of a function that reference `entry`."""
    references = sites.references(symbol.layout, model.root)
    return [
        site
        for site in sites.bodies(symbol.layout, model.root).get(symbol.address, ())
        if entry in references.get(site, ())
    ]


def _calls_kernel(model, symbol):
    """None when a wrapper is its own kernel or its L0 body references the
    kernel entry of its `[interp]`, else what fails."""
    found = interp_entry(model, symbol)
    if found is None:
        return f"the [interp] of {symbol.key.key} names no kernel on {symbol.layout}"
    kernel, entry = found
    if kernel is symbol or kernel_calls(model, symbol, entry):
        return None
    return f"L0 of {symbol.layout} holds no call of {entry:08x} in {symbol.address:08x}"


_WRAPPERS = weakref.WeakKeyDictionary()


def _wrappers(model):
    """{id of a kernel meaning: the meanings whose `[interp]` names it}."""
    found = _WRAPPERS.get(model)
    if found is None:
        found = defaultdict(list)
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
                found[kernel].append(meaning)
        _WRAPPERS[model] = found
    return found


def _verify_interp_contract(ctx):
    from kb import match

    failure = _counterpart(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.symbol.layout, ctx.other.layout)
    if failure:
        return failure
    if ctx.symbol.kind != "fn":
        return "interp-contract evidence relates two functions"
    model, symbol, other = ctx.model, ctx.symbol, ctx.other
    if not ctx.named and ctx.to[1] != other.address:
        return f"`to` locates {ctx.to[1]:08x}, not {other.key.key}"
    key = _int("0x" + str(ctx.item["key"]).lower().removeprefix("0x"))
    mine, theirs = symbol.value("interp") or {}, other.value("interp") or {}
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
        mine, theirs = interp_entry(model, here), interp_entry(model, there)
        if (
            mine is not None
            and theirs is not None
            and mine[0] is symbol
            and theirs[0] is other
            and theirs[1] == key
            and _calls_kernel(model, here) is None
            and _calls_kernel(model, there) is None
        ):
            return None
    return (
        f"no wrapper of one meaning on {symbol.layout} and {other.layout} calls the kernel "
        f"entry {ctx.item['key']} of {other.key.key}"
    )


def mcu_manual(model, key):
    """Whether a `manual` key cites the hardware manual of the MCU: it starts
    with a prefix of `[manual] mcu` of tools/kb/config.toml."""
    prefixes = tuple(model.config.get("manual", {}).get("mcu", ()))
    return bool(prefixes) and str(key or "").startswith(prefixes)


def _verify_indirect(ctx):
    """A `base` item: the instruction or pool literal at `at` references the
    base, the address of the symbol minus `value`. Other modes hold here."""
    if ctx.item["mode"] != "base":
        return None
    failure = _own(ctx)
    if failure:
        return failure
    offset = _int(ctx.item.get("value"))
    if offset is None:
        return "a base item states the offset of the symbol from its base as `value`"
    layout, site = ctx.at
    failure = _requires_l0(ctx, layout)
    if failure:
        return failure
    base = (ctx.symbol.address - offset) & sh2.MASK
    exact = _owned_data(ctx.model, ctx.symbol)
    if (
        base in sites.references(layout, ctx.model.root, effective=exact).get(site, ())
        or exact
        and _image_reference(ctx, base)
    ):
        return None
    return f"L0 of {layout} holds no reference to the base {base:08x} at {site:08x}"


def _verify_manual(ctx):
    """A homology item: the symbol and its counterpart lie at one address, and
    the counterpart cites the same key of the hardware manual of the MCU as
    identity evidence. Identity items hold here."""
    if ctx.item.get("supports", "identity") != "homology":
        return None
    failure = _counterpart(ctx)
    if failure:
        return failure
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


def _read_function_names(path, source, parse, walk):
    tree = parse(source.decode("utf-8"), filename=str(path))
    return frozenset(
        node.name
        for node in walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


@lru_cache(maxsize=_TEST_FUNCTION_CACHE_ENTRIES)
def _functions_from_source(path, source):
    """Immutable function names bound to exact UTF-8 bytes and filename."""
    return _read_function_names(path, source, _TEST_AST_PARSE, _TEST_AST_WALK)


def _functions_of(path):
    """Read the current file; retain only bounded successful preparations."""
    source = path.read_bytes()
    parse, walk = ast.parse, ast.walk
    if (
        len(source) <= _TEST_FUNCTION_SOURCE_BYTES
        and parse is _TEST_AST_PARSE
        and walk is _TEST_AST_WALK
    ):
        return _functions_from_source(path, source)
    return _read_function_names(path, source, parse, walk)


def _verify_test(ctx):
    """`path` is a Python file of the repository that defines the test
    function `key`."""
    from kb import match

    match.record_input(ctx.model.root, str(ctx.item["path"]))
    path = ctx.model.root / str(ctx.item["path"])
    if path.suffix != ".py" or not path.is_file():
        return f"{ctx.item['path']} is no Python file of the repository"
    if ctx.item["key"] not in _functions_of(path):
        return f"{ctx.item['path']} defines no function {ctx.item['key']}"
    return None


_BIN_READER_REQUIRED = frozenset({"reader", "pool", "words"})
_BIN_READER_OPTIONAL = frozenset({"offset", "call", "wrapper", "anchor", "donor_anchor", "shape"})
_BIN_READER_MAX_SPAN = 0x2000
_BIN_READER_MAX_OFFSET = 0x1000
_BIN_READER_CALL_BACKTRACK = 48


def _bin_hex_addr(value, name, align=2):
    if not isinstance(value, str) or not vocab.ADDRESS.fullmatch(value):
        return None, f"{name} {value!r} is not an eight-digit lowercase hexadecimal address"
    addr = int(value, 16)
    if addr % align:
        return None, f"{name} {value} is not {align}-byte aligned"
    return addr, None


def _decode_pool4(data, site):
    """Decode a 32-bit PC-relative pool load at `site` -> (pool, literal, dest) or None."""
    if site < 0 or site + 2 > len(data) or site % 2:
        return None
    insn = sh2.decode(derive._word(data, site), site)
    if not (insn.value and insn.value[0] == "pool" and insn.value[2] == 4):
        return None
    pool = insn.value[1]
    if pool < 0 or pool + 4 > len(data):
        return None
    return pool, derive._long(data, pool), insn.dest


def _resolve_bin_call(data, reader, call_site):
    """Resolve `bsr disp` or `jsr @Rn` (via pool load in [reader, call_site)) directly from `.bin`."""
    if call_site < 0 or call_site + 2 > len(data) or call_site % 2:
        return None
    word = derive._word(data, call_site)
    insn = sh2.decode(word, call_site)
    if insn.flow == "call" and insn.target is not None:
        return insn.target
    if (word & 0xF0FF) == 0x400B:
        reg = (word >> 8) & 0xF
        floor = max(reader, call_site - 2 * _BIN_READER_CALL_BACKTRACK)
        for pc in range(call_site - 2, floor - 2, -2):
            prev = sh2.decode(derive._word(data, pc), pc)
            if reg in prev.writes:
                if prev.value and prev.value[0] == "pool" and prev.value[2] == 4:
                    pool = prev.value[1]
                    if 0 <= pool and pool + 4 <= len(data):
                        return derive._long(data, pool)
                return None
            if prev.flow == "return":
                return None
    return None


def _count_donor_pattern_matches(
    layout_id, root, donor_rom, donor_data, pattern, words, use_shape, canonical_rom
):
    from kb import match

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
                for fn in donor_owners.get(start_addr, ()):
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


def _masked_bin_span(
    data_a, site_a, min_a, data_b, site_b, min_b, max_b=None, mask_fn=None, stop=None
):
    """Contiguous masked SH-2E instruction run containing `(site_a, site_b)`."""
    if mask_fn is None:
        from kb import match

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


def _verify_bin_reader(ctx):
    """Verify a compact reader/literal-pool/wrapper binding directly against stock `.bin` images."""
    from kb import match

    failure = _compared(ctx)
    if failure:
        return failure
    spec = ctx.item.get("value")
    if not isinstance(spec, dict):
        return "value is not a bin-reader table"
    missing = sorted(_BIN_READER_REQUIRED - set(spec))
    if missing:
        return f"bin-reader value lacks {', '.join(missing)}"
    extra = sorted(set(spec) - _BIN_READER_REQUIRED - _BIN_READER_OPTIONAL)
    if extra:
        return f"bin-reader value has unknown keys {', '.join(extra)}"
    reader, err = _bin_hex_addr(spec["reader"], "reader", align=2)
    if err:
        return err
    pool, err = _bin_hex_addr(spec["pool"], "pool", align=4)
    if err:
        return err
    words = spec["words"]
    if isinstance(words, bool) or not isinstance(words, int) or words < ctx.minimum:
        return f"words {words!r}; bin-reader needs at least {ctx.minimum}"
    offset = spec.get("offset", 0)
    if (
        isinstance(offset, bool)
        or not isinstance(offset, int)
        or not 0 <= offset <= _BIN_READER_MAX_OFFSET
    ):
        return f"offset {offset!r} outside 0..{_BIN_READER_MAX_OFFSET}"
    if ("call" in spec) != ("wrapper" in spec):
        return "bin-reader call and wrapper must be stated together"
    call_site = wrapper = None
    if "call" in spec:
        call_site, err = _bin_hex_addr(spec["call"], "call", align=2)
        if err:
            return err
        wrapper, err = _bin_hex_addr(spec["wrapper"], "wrapper", align=2)
        if err:
            return err
    if ("anchor" in spec) != ("donor_anchor" in spec):
        return "bin-reader anchor and donor_anchor must be stated together"
    use_shape = spec.get("shape", False)
    if not isinstance(use_shape, bool):
        return f"bin-reader shape {use_shape!r} is not boolean"
    mask_fn = match.shape if use_shape else match.masked
    at_layout, at_site = ctx.at
    to_layout, to_site = ctx.to
    if at_site % 2 or to_site % 2:
        return "at and to must be 2-byte aligned instruction addresses"
    if not reader <= at_site < reader + _BIN_READER_MAX_SPAN:
        return f"at {at_site:08x} lies outside reader {reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
    if call_site is not None and not reader <= call_site < reader + _BIN_READER_MAX_SPAN:
        return f"call {call_site:08x} lies outside reader {reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
    explicit_anchor = "anchor" in spec
    if explicit_anchor:
        anchor, err = _bin_hex_addr(spec["anchor"], "anchor", align=2)
        if err:
            return err
        donor_anchor, err = _bin_hex_addr(spec["donor_anchor"], "donor_anchor", align=2)
        if err:
            return err
        if not reader <= anchor < reader + _BIN_READER_MAX_SPAN:
            return f"anchor {anchor:08x} lies outside reader {reader:08x}..{reader + _BIN_READER_MAX_SPAN:08x}"
        if abs(at_site - anchor) >= _BIN_READER_MAX_OFFSET:
            return f"anchor {anchor:08x} is too far from at {at_site:08x}"
    else:
        anchor, donor_anchor = at_site, to_site

    target_images = _images_of(ctx, at_layout)
    donor_images = _images_of(ctx, to_layout)
    if not target_images:
        return f"{at_layout} has no applicable ROM image"
    if not donor_images:
        return f"{to_layout} has no applicable ROM image"

    target_dests = set()
    for rom, data in target_images:
        if reader >= len(data):
            return f"{rom}: reader {reader:08x} lies outside image"
        decoded = _decode_pool4(data, at_site)
        if decoded is None:
            return f"{rom}: {at_site:08x} is not a 32-bit PC-relative pool load"
        found_pool, found_lit, dest = decoded
        if found_pool != pool:
            return f"{rom}: load at {at_site:08x} reads pool {found_pool:08x}, not {pool:08x}"
        effective = (found_lit + offset) & sh2.MASK
        if effective != ctx.symbol.address:
            return (
                f"{rom}: pool {pool:08x} holds {found_lit:08x} (+{offset:#x} = "
                f"{effective:08x}), not {ctx.symbol.address:08x}"
            )
        target_dests.add(dest)
        if call_site is not None:
            if wrapper >= len(data):
                return f"{rom}: wrapper {wrapper:08x} lies outside image"
            target_fn = _resolve_bin_call(data, reader, call_site)
            if target_fn != wrapper:
                shown = f"{target_fn:08x}" if target_fn is not None else "no call target"
                return f"{rom}: call at {call_site:08x} resolves to {shown}, not {wrapper:08x}"

    donor_min, donor_max = 0, None
    if repo.has_l0(ctx.model.layouts.get(to_layout)):
        owned = sites.owners(to_layout, ctx.model.root)
        to_funcs = owned.get(to_site, set())
        if not to_funcs:
            return f"L0 of {to_layout} holds no function instruction at {to_site:08x}"
        if explicit_anchor:
            common = to_funcs & owned.get(donor_anchor, set())
            if not common:
                return (
                    f"donor_anchor {to_layout}:{donor_anchor:08x} does not share an L0 "
                    f"function with {to_layout}:{to_site:08x}"
                )
            donor_funcs = common
        else:
            donor_funcs = to_funcs
        donor_bodies = sites.bodies(to_layout, ctx.model.root)
        donor_min = min(donor_bodies[fn][0] for fn in donor_funcs)
        donor_max = max(donor_bodies[fn][-1] for fn in donor_funcs) + 2

    for rom, donor_data in donor_images:
        src_decoded = _decode_pool4(donor_data, to_site)
        if src_decoded is None:
            return f"{rom}: donor {to_site:08x} is not a 32-bit PC-relative pool load"
        _, src_lit, src_dest = src_decoded
        src_effective = (src_lit + offset) & sh2.MASK
        if src_effective != ctx.other.address:
            return (
                f"{rom}: donor load at {to_site:08x} resolves {src_lit:08x} (+{offset:#x} = "
                f"{src_effective:08x}), not {ctx.other.address:08x}"
            )
        if not explicit_anchor and not use_shape and any(dest != src_dest for dest in target_dests):
            return f"{rom}: register mismatch between {at_layout}:{at_site:08x} and {to_layout}:{to_site:08x}"
        for target_rom, target_data in target_images:
            span = _masked_bin_span(
                target_data,
                anchor,
                reader,
                donor_data,
                donor_anchor,
                donor_min,
                donor_max,
                mask_fn=mask_fn,
                stop=words,
            )
            if span < words:
                return (
                    f"{target_rom} vs {rom}: masked homology at {anchor:08x}/{donor_anchor:08x} "
                    f"is {span} words, fewer than {words}"
                )
    return None


VERIFIERS = {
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
