"""Verification context, caching, and core L0/ROM verifiers for `kb.match`."""

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import tomllib
from dataclasses import dataclass

from kb import derive, evidence_ref, l0, repo, sh2, sites, store, vocab
from kb.model import SymbolKey


def l0_digest(layout_id, root=repo.ROOT):
    """Identity of exported layout data, independent of preparation inputs.

    Hash the actual normalized files, not their manifest's claimed hashes.
    The L0 check separately validates the manifest and preparation contract.
    """
    from kb import match

    directory = repo.L0 / layout_id
    path = directory / l0.MANIFEST
    match.record_input(root, path.as_posix())
    manifest = tomllib.loads((root / path).read_text(encoding="utf-8"))
    files = {}
    for name in sorted(manifest["files"]):
        if Path(name).name != name or name in (".", ".."):
            raise repo.KbError(f"L0 {layout_id}: invalid export filename {name!r}")
        path = directory / name
        match.record_input(root, path.as_posix())
        files[name] = repo.sha256_file(root / path)
    identity = {key: manifest[key] for key in ("layout", "image", "image_sha256")}
    identity["files"] = files
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(b"kb-l0-data-v1\n" + encoded).hexdigest()[:16]


def search_digest(layout_id, root=repo.ROOT):
    """Manifest identity shared by recorded searches and graph layout nodes."""
    from kb import match

    path = repo.L0 / layout_id / l0.MANIFEST
    if not (root / path).is_file() and (root / repo.HOMOLOGY).is_file():
        layout = repo.layout(layout_id, root)
        if not repo.has_l0(layout):
            return repo.images(root)[layout.image].sha256[:16]
    match.record_input(root, path.as_posix())
    return repo.sha256_file(root / path)[:16]


def location(text):
    """(layout, address) of a location `<layout>:<address>`, or None."""
    if not isinstance(text, str) or ":" not in text:
        return None
    layout, _, address = text.partition(":")
    try:
        return layout, int(address, 16)
    except ValueError:
        return None


def _int(value):
    try:
        return int(str(value), 0) if str(value).startswith("0x") else int(str(value))
    except ValueError:
        return None


def storage_size(symbol):
    """Bytes of the storage of a data symbol from its geometry, or None."""
    from kb import match

    meaning = symbol.meaning
    props = {**(meaning.props if meaning else {}), **symbol.props}
    width = match.STORAGE_BYTES.get(props.get("storage"))
    if width is None and props.get("width"):
        width = max(1, int(props["width"]) // 8)
    if width is None:
        return None
    if symbol.kind == "axis":
        return width * int(props["points"]) if props.get("points") else None
    if symbol.kind == "tbl":
        return width * int(props.get("cols") or 1) * int(props.get("rows") or 1)
    if symbol.kind == "const":
        return width * int(props.get("count") or 1)
    return width


@lru_cache(maxsize=64)
def _image(path):
    return path.read_bytes()


def layout_image_bytes(model, layout):
    """Bytes of the canonical ROM image of `layout` without loading `Code`."""
    info = model.layouts.get(layout) or repo.layout(layout, model.root)
    return _image(repo.images(model.root)[info.image].path)


def images(model, layout, only=None):
    """[(ROM key, bytes)] of every image of a layout, or of those of `only`."""
    catalog = repo.images(model.root)
    return [
        (rom, _image(catalog[rom].path))
        for rom in model.layouts[layout].images
        if not only or rom in only
    ]


def _images_of(ctx, layout):
    """The images of a layout that the symbol applies to."""
    from kb import match

    only = ctx.symbol.props.get("images") if layout == ctx.symbol.layout else None
    return match.images(ctx.model, layout, only)


# Verification of one evidence item.


@dataclass
class Context:
    """An evidence item of `symbol`: `at` and `to` as (layout, address), and
    `other`, the symbol of the same meaning that `to` names or whose layout
    `to` locates; `named` when `to` is a reference."""

    model: object
    symbol: object
    item: dict
    at: tuple | None = None
    to: tuple | None = None
    other: object = None
    named: bool = False

    @property
    def minimum(self):
        from kb import match

        return match.words_setting(self.model.config)

    def code(self, which):
        from kb import match

        return match.code((self.at if which == "at" else self.to)[0], self.model.root)


def context(model, symbol, item):
    found = Context(model, symbol, item, location(item.get("at")))
    target = item.get("to")
    if isinstance(target, SymbolKey):
        found.named = True
        found.to = (target.layout, target.address)
        found.other = model.symbols.get(target)
    else:
        found.to = location(target)
        if found.to is not None and symbol.meaning is not None:
            found.other = symbol.meaning.symbols.get(found.to[0])
    return found


def archived(item):
    """Whether an evidence locator explicitly names a historical Git tag."""
    found = False
    for key in ("path", "key"):
        found |= evidence_ref.parse(item.get(key)) is not None
    return found


def passive(item):
    """Whether an item supplies no executable or structural dependency proof."""
    try:
        historical = archived(item)
    except ValueError:
        return True
    return (
        historical
        or item.get("kind") == "indirect"
        and item.get("mode") != "base"
        or item.get("kind") == "test"
        and item.get("supports") not in vocab.SUPPORTS
    )


def _freeze_value(value):
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze_value(v)) for k, v in value.items()))
    if isinstance(value, list):
        return tuple(_freeze_value(v) for v in value)
    return value


@contextmanager
def verification_cache(model):
    """Reuse read-only evidence verifications and grounding across checks of one model."""
    stash = getattr(model, "stash", None)
    if not isinstance(stash, dict) or "_verify_cache" in stash:
        yield
        return
    stash["_verify_cache"] = {}
    stash["_grounding_cache"] = {}
    try:
        yield
    finally:
        stash.pop("_verify_cache", None)
        stash.pop("_grounding_cache", None)


def _verify_uncached(model, symbol, item):
    from kb import match

    try:
        if archived(item):
            return None
    except ValueError as error:
        return str(error)
    check = match.VERIFIERS.get(item.get("kind"))
    if check is None:
        return None
    found = context(model, symbol, item)
    required, _ = vocab.EVIDENCE_KINDS[item["kind"]]
    absent = [key for key in required if item.get(key) in (None, "")]
    if absent:
        return f"lacks {', '.join(absent)}"
    return check(found)


def verify(model, symbol, item):
    """None when the evidence item holds on L0 and the images, else what
    fails. Kinds that L0 and the images do not decide hold here."""
    from kb import match

    stash = getattr(model, "stash", None)
    cache = stash.get("_verify_cache") if isinstance(stash, dict) else None
    if cache is None:
        return _verify_uncached(model, symbol, item)
    cache_key = (symbol.key, _freeze_value(item))
    cached = cache.get(cache_key)
    if cached is not None:
        result, read_paths = cached
        match.READ.update(read_paths)
        return result
    previous = set(match.READ)
    match.READ.clear()
    try:
        result = _verify_uncached(model, symbol, item)
        added = frozenset(match.READ)
    finally:
        match.READ.update(previous)
    cache[cache_key] = (result, added)
    return result


def verify_status(model, layout, item):
    """None when an evidence item of a status on `layout` holds on L0 and the
    images, else what fails: an `l0` item places an instruction of the L0 of
    the layout at `at`, and a `rom-bytes` item finds `value` at `at` in every
    image of the layout. Other kinds hold here."""
    try:
        if archived(item):
            return None
    except ValueError as error:
        return str(error)
    kind = item.get("kind")
    if kind not in ("l0", "rom-bytes") or "legacy" in item:
        return None
    required, _ = vocab.EVIDENCE_KINDS[kind]
    absent = [key for key in required if item.get(key) in (None, "")]
    if absent:
        return f"lacks {', '.join(absent)}"
    at = location(item["at"])
    if at is None:
        return "`at` is no location"
    if at[0] != layout:
        return f"`at` lies on {at[0]}, not on {layout}"
    if kind == "l0":
        if not repo.has_l0(model.layouts.get(layout)):
            return f"layout {layout} has no L0 export"
        if at[1] in sites.owners(layout, model.root):
            return None
        return f"L0 of {layout} holds no instruction at {at[1]:08x}"
    try:
        expected = _hex_bytes(item["value"])
    except ValueError:
        return f"value {item['value']!r} is no hexadecimal byte string"
    from kb import match

    for rom, data in match.images(model, layout):
        found = data[at[1] : at[1] + len(expected)]
        if found != expected:
            return f"{rom} holds {found.hex()} at {at[1]:08x}, not {expected.hex()}"
    return None


def _own(ctx):
    if ctx.at is None:
        return "`at` is no location"
    if ctx.at[0] != ctx.symbol.layout:
        return f"`at` lies on {ctx.at[0]}, not on the layout of the symbol"
    return None


def _counterpart(ctx):
    if ctx.to is None:
        return "`to` is neither a reference nor a location"
    if ctx.other is None:
        return "`to` names no symbol of the meaning"
    if ctx.other.meaning is not ctx.symbol.meaning:
        return f"`to` names {ctx.other.key.key}, a symbol of another meaning"
    if ctx.other.layout == ctx.symbol.layout:
        return "`to` names a symbol of the same layout"
    return None


def _compared(ctx):
    """Failures of an item that compares the location `at` of the symbol's
    layout with a location `to` of the counterpart's layout."""
    failure = _own(ctx) or _counterpart(ctx)
    if failure is None and ctx.named:
        failure = "`to` names a symbol; this kind compares locations"
    return failure


def _span(symbol):
    return 1 if symbol.kind == "fn" else storage_size(symbol) or 1


def _owned_data(model, symbol):
    """Data whose evidence the files own."""
    return symbol.kind in {"tbl", "axis", "const"} and store.owns(model, symbol)


def _image_reference(ctx, address, own_pool=False):
    """An exact aligned pointer word, or a constant's own PC-relative pool slot."""
    layout, site = ctx.at
    image = repo.images(ctx.model.root)[repo.layout(layout, ctx.model.root).image]
    data = _image(image.path)
    if 0 <= site and site % 4 == 0 and site + 4 <= len(data):
        if int.from_bytes(data[site : site + 4], "big") == address:
            return True
    if (
        own_pool
        and site in sites.owners(layout, ctx.model.root)
        and 0 <= site
        and site + 2 <= len(data)
    ):
        insn = sh2.decode(derive._word(data, site), site)
        if insn.value and insn.value[0] == "pool":
            _, pool, size = insn.value
            return pool == address and pool + size <= len(data)
    return False


def _requires_l0(ctx, *layouts):
    for layout in layouts:
        if not repo.has_l0(ctx.model.layouts.get(layout)):
            return f"layout {layout} has no L0 export"
    return None


def _verify_l0(ctx):
    failure = _own(ctx)
    if failure:
        return failure
    layout, site = ctx.at
    failure = _requires_l0(ctx, layout)
    if failure:
        return failure
    symbol, root = ctx.symbol, ctx.model.root
    exact = _owned_data(ctx.model, symbol)
    found = sites.references(layout, root, effective=exact).get(site, ())
    span = 1 if exact else _span(symbol)
    if any(symbol.address <= address < symbol.address + span for address in found):
        return None
    if exact and _image_reference(ctx, symbol.address, symbol.kind == "const"):
        return None
    if symbol.kind == "fn" and symbol.address in sites.owners(layout, root).get(site, ()):
        return None
    return f"L0 of {layout} holds no reference to {symbol.address:08x} at {site:08x}"


def _verify_l0_context(ctx):
    """Reproduce a reviewed ledger site's explicit structured footprint.

    The footprint describes a code relationship and supplies no physical
    unit or conversion. Its recorded classification must hold on current L0.
    """
    failure = _own(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0])
    if failure:
        return failure
    footprint = ctx.item.get("value")
    if (
        not isinstance(footprint, dict)
        or "span" not in footprint
        or set(footprint) - {"span", "named"}
    ):
        return "value is not a site footprint with span and named addresses"
    span, named = footprint["span"], footprint.get("named", [])
    if isinstance(span, bool) or not isinstance(span, int) or span < 1:
        return "the site footprint has no positive storage span"
    maximum = (storage_size(ctx.symbol) or 1) if ctx.symbol.kind == "tbl" else 1
    if span > maximum:
        return "the site footprint exceeds the symbol's storage span"
    if not isinstance(named, list) or any(
        not isinstance(address, str) or not vocab.ADDRESS.fullmatch(address) for address in named
    ):
        return "the site footprint names no list of addresses"
    layout, site = ctx.at
    from kb import match

    found = sites.classify(
        site,
        ctx.symbol.address,
        span,
        {int(address, 16) for address in named},
        sites.references(layout, ctx.model.root),
        sites.owners(layout, ctx.model.root),
        match.layout_image_bytes(ctx.model, layout),
        sites.linkers(layout, ctx.model.root),
    )
    if found != ctx.item.get("key") or found is None:
        return f"L0 reproduces {found or 'no relation'}, not {ctx.item.get('key')}"
    return None


def _hex_bytes(value):
    text = str(value).strip().lower().removeprefix("0x")
    return bytes.fromhex(("0" if len(text) % 2 else "") + text)


def _verify_rom_bytes(ctx):
    if ctx.at is None:
        return "`at` is no location"
    layout, address = ctx.at
    if layout not in ctx.model.layouts:
        return f"`at` names the unknown layout {layout}"
    try:
        expected = _hex_bytes(ctx.item["value"])
    except ValueError:
        return f"value {ctx.item['value']!r} is no hexadecimal byte string"
    for rom, data in _images_of(ctx, layout):
        found = data[address : address + len(expected)]
        if found != expected:
            return f"{rom} holds {found.hex()} at {address:08x}, not {expected.hex()}"
    return None


def _verify_did_table(ctx):
    failure = _own(ctx)
    if failure:
        return failure
    layout, address = ctx.at
    words = str(ctx.item["value"]).split()
    for rom, data in _images_of(ctx, layout):
        found = [f"{derive._long(data, address + 4 * index):08x}" for index in range(len(words))]
        if found != words:
            return f"{rom} holds {' '.join(found)} at {address:08x}, not {' '.join(words)}"
    return None


def _relation(ctx, here, there):
    """Whether the instructions `here` of the `at` layout and `there` of the
    `to` layout relate the symbol and its counterpart in the same way."""
    at_code, to_code = ctx.code("at"), ctx.code("to")
    symbol, other = ctx.symbol, ctx.other
    if (
        symbol.kind == "fn"
        and at_code.owner.get(here) == symbol.address
        and to_code.owner.get(there) == other.address
    ):
        return True
    relations = {
        relation for address, relation in to_code.touches(there) if address == other.address
    }
    return any(
        address == symbol.address and relation in relations
        for address, relation in at_code.touches(here)
    )


def _functions(ctx):
    """The L0 functions at `at` and at `to`, or a failure."""
    here = ctx.code("at").functions.get(ctx.at[1])
    there = ctx.code("to").functions.get(ctx.to[1])
    if here is None:
        return None, f"{ctx.at[0]}:{ctx.at[1]:08x} is no function of L0"
    if there is None:
        return None, f"{ctx.to[0]}:{ctx.to[1]:08x} is no function of L0"
    return (here, there), None


def _stated_count(ctx, count):
    stated = _int(ctx.item.get("count"))
    if stated != count:
        return f"count {ctx.item.get('count')}; the layouts give {count}"
    return None


def _verify_function_match(ctx):
    from kb import match

    failure = _own(ctx) or _counterpart(ctx)
    if failure:
        return failure
    failure = _requires_l0(ctx, ctx.at[0], ctx.to[0])
    if failure:
        return failure
    kind = ctx.item["value"]
    if kind not in match.HASHES:
        return f"hash class {kind!r}; the classes are {', '.join(match.HASHES)}"
    pair, failure = _functions(ctx)
    if failure:
        return failure
    here, there = pair
    index = match.HASHES.index(kind)
    if here.hashes[index] != there.hashes[index]:
        return f"the {kind} hashes of {ctx.at[1]:08x} and {ctx.to[1]:08x} differ"
    count = (
        ctx.code("at").hashed[kind][here.hashes[index]]
        * ctx.code("to").hashed[kind][there.hashes[index]]
    )
    failure = _stated_count(ctx, count)
    if failure:
        return failure
    if ctx.symbol.kind == "fn":
        if (here.entry, there.entry) != (ctx.symbol.address, ctx.other.address):
            return "the functions are not the symbol and its counterpart"
        return None
    if here.instructions != there.instructions:
        return "the functions differ in length"
    first, second = ctx.code("at").bodies[here.entry], ctx.code("to").bodies[there.entry]
    if not any(_relation(ctx, a, b) for a, b in zip(first, second)):
        return "no instruction pair at one ordinal relates the symbol and its counterpart"
    return None


def _rom_range(data, address, size):
    """Whether a positive range lies wholly inside a ROM image."""
    return size > 0 and address >= 0 and address + size <= len(data)


def _verify_byte_identical(ctx):
    failure = _own(ctx) or _counterpart(ctx)
    if failure:
        return failure
    digest = ctx.item["sha256"]
    if ctx.symbol.kind == "fn":
        if (ctx.at[1], ctx.to[1]) != (ctx.symbol.address, ctx.other.address):
            return "the functions are not the symbol and its counterpart"
        at_l0 = repo.has_l0(ctx.model.layouts.get(ctx.at[0]))
        to_l0 = repo.has_l0(ctx.model.layouts.get(ctx.to[0]))
        if not to_l0:
            failure = _requires_l0(ctx, ctx.to[0])
            if failure:
                return failure
        if at_l0:
            functions = []
            for layout, address in (ctx.at, ctx.to):
                signature = repo.signatures(layout, ctx.model.root).get(address)
                if signature is None:
                    return f"{layout}:{address:08x} is no function of L0"
                functions.append(signature)
            spans = [(ctx.at, functions[0][0]), (ctx.to, functions[1][0])]
        else:
            donor_sig = repo.signatures(ctx.to[0], ctx.model.root).get(ctx.to[1])
            if donor_sig is None:
                return f"{ctx.to[0]}:{ctx.to[1]:08x} is no function of L0"
            functions = [donor_sig]
            spans = [(ctx.at, donor_sig[0]), (ctx.to, donor_sig[0])]
    else:
        if (ctx.at[1], ctx.to[1]) != (ctx.symbol.address, ctx.other.address):
            return "the ranges do not start at the symbol and its counterpart"
        size = storage_size(ctx.symbol)
        if size is None:
            return "the symbol states no storage size"
        if storage_size(ctx.other) != size:
            return "the symbol and its counterpart have different storage sizes"
        spans = [(ctx.at, size), (ctx.to, size)]
    compared = []
    for (layout, address), size in spans:
        if size < 1:
            return f"the range {layout}:{address:08x} has no positive byte size"
        selected = _images_of(ctx, layout)
        if not selected:
            return f"{layout} has no applicable ROM image for the byte comparison"
        compared.extend((layout, address, size, rom, data) for rom, data in selected)
    for layout, address, size, rom, data in compared:
        if not _rom_range(data, address, size):
            hint = (
                "; RAM identity requires reviewed access/address evidence"
                if ctx.symbol.kind == "ram"
                else ""
            )
            return (
                f"the {size}-byte range {layout}:{address:08x} is outside "
                f"the {len(data)}-byte ROM image {rom}{hint}"
            )
    if ctx.symbol.kind == "fn":
        if any(signature[1] != digest for signature in functions):
            return "the exact bytes of the functions differ from sha256"
        if repo.has_l0(ctx.model.layouts.get(ctx.at[0])):
            return None
    for _, address, size, rom, data in compared:
        if hashlib.sha256(data[address : address + size]).hexdigest() != digest:
            return f"the {size} bytes of {rom} at {address:08x} differ from sha256"
    return None
