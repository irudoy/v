"""Grounding, homology search, typing, and writer-gate helpers for `kb.match`."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from kb import repo, sites, vocab
from kb._match_verifiers import mcu_manual
from kb._match_verify import (
    _int,
    _rom_range,
    _span,
    archived,
    context,
    location,
    storage_size,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from kb.match import Code
    from kb.model import Meaning, Model, Symbol, SymbolKey

# The kinds that type the homology of a symbol toward its counterpart, in the
# order in which `typed` picks the item.
TYPED = (
    "call-ordinal",
    "literal-pool",
    "bin-reader",
    "masked-match",
    "function-match",
    "byte-identical",
)


# Grounding.


def rank(  # noqa: C901
    item: Mapping[str, Any],
    symbol: Symbol | None = None,
    model: Model | None = None,
    claim: object = None,
    *,
    origin: object = None,  # noqa: ARG001
) -> int:
    """The level rank that an evidence item of `symbol` grounds: its kind's
    level, `code` for `manual` identity evidence of a `reg` symbol from the
    hardware manual of the MCU, and at most `candidate` for a counted match
    whose count is not 1."""
    from kb import match  # noqa: PLC0415

    try:
        if archived(item):
            return -1
    except ValueError:
        return -1
    kind = item.get("kind")
    _, level = vocab.EVIDENCE_KINDS.get(kind, ((), None)) if isinstance(kind, str) else ((), None)
    if level is None:
        return -1
    found = vocab.LEVEL_RANK[level]
    if kind == "test":
        support = item.get("supports")
        name = getattr(claim, "name", claim)
        if (
            support not in vocab.SUPPORTS
            or symbol is None
            or model is None
            or (name in vocab.SUPPORTS and support != name)
            or match.verify(model, symbol, item) is not None
        ):
            return -1
    if kind == "indirect":
        if item.get("mode") != "base":
            found = min(found, match.CANDIDATE)
        elif (
            symbol is not None
            and model is not None
            and match.verify(model, symbol, item) is not None
        ):
            return -1
    if (
        kind == "manual"
        and symbol is not None
        and model is not None
        and symbol.kind == "reg"
        and item.get("supports", "identity") == "identity"
        and mcu_manual(model, item.get("key"))
    ):
        found = vocab.LEVEL_RANK["code"]
    if kind in match.COUNTED and _int(item.get("count")) != 1:
        found = min(found, match.CANDIDATE)
    return found


def _complete(item: Mapping[str, Any]) -> bool:
    kind = item.get("kind")
    required, _ = (
        vocab.EVIDENCE_KINDS.get(kind, ((), None)) if isinstance(kind, str) else ((), None)
    )
    return all(item.get(key) not in (None, "") for key in required)


def _anchor(  # noqa: C901
    model: Model,
    symbol: Symbol,
    failures: list[tuple[dict[str, Any], str]],
) -> int:
    """The rank that identity evidence of the symbol's own layout grounds,
    or a `relies` link of its meaning with evidence of that layout."""
    from kb import match  # noqa: PLC0415

    best = -1
    for item in symbol.evidence:
        if item.get("supports", "identity") != "identity":
            continue
        if rank(item, symbol, model, "identity") <= best:
            continue
        at = location(item.get("at"))
        if at is not None and at[0] != symbol.layout:
            continue
        if not _complete(item):
            continue
        failure = match.verify(model, symbol, item)
        if failure is not None:
            failures.append((item, failure))
            continue
        best = rank(item, symbol, model, "identity")
    meaning = symbol.meaning
    for link in meaning.links if meaning is not None else ():
        if (
            link.owner is not meaning
            or not link.props.get("relies")
            or link.props.get("supports", "identity") != "identity"
        ):
            continue
        for item in link.evidence:
            at = location(item.get("at"))
            if at is not None and at[0] == symbol.layout and _complete(item):
                failure = match.verify(model, symbol, item)
                if failure is not None:
                    failures.append((item, failure))
                else:
                    best = max(best, rank(item, symbol, model, "identity"))
    return best


def _grounding_node(  # noqa: C901
    model: Model,
    key: SymbolKey,
) -> tuple[int, tuple[tuple[SymbolKey, int], ...], tuple[tuple[dict[str, Any], str], ...]]:
    from kb import match  # noqa: PLC0415

    stash = getattr(model, "stash", None)
    cache = stash.get("_grounding_cache") if isinstance(stash, dict) else None
    if cache is not None and key in cache:
        anchor_rank, node_edges, node_failures, read_paths = cache[key]
        match.READ.update(read_paths)
        return anchor_rank, node_edges, node_failures
    symbol = model.symbols[key]
    previous = set(match.READ) if cache is not None else None
    if cache is not None:
        match.READ.clear()
    added: frozenset[str] = frozenset()
    try:
        node_failures: list[tuple[dict[str, Any], str]] = []
        anchor_rank = match._anchor(model, symbol, node_failures)  # noqa: SLF001
        node_edges: list[tuple[SymbolKey, int]] = []
        for item in symbol.evidence:
            if item.get("supports") != "homology":
                continue
            if item.get("kind") not in match.HOMOLOGY_KINDS:
                node_failures.append((item, f"{item.get('kind')} evidence supports no homology"))
                continue
            failure = match.verify(model, symbol, item)
            if failure is not None:
                node_failures.append((item, failure))
                continue
            other = context(model, symbol, item).other
            if other is not None and other.key != key:
                node_edges.append((other.key, rank(item, symbol, model)))
        if cache is not None:
            added = frozenset(match.READ)
    finally:
        if previous is not None:
            match.READ.update(previous)
    entry = (anchor_rank, tuple(node_edges), tuple(node_failures))
    if cache is not None:
        cache[key] = (*entry, added)
    return entry


def grounded(
    model: Model,
    keys: Iterable[SymbolKey],
) -> dict[SymbolKey, tuple[int, list[tuple[dict[str, Any], str]]]]:
    """{symbol key: (rank, failures)} for the symbols of `keys` and every
    symbol their homology evidence reaches: the highest level rank that
    identity evidence of the symbol's own layout grounds, or homology evidence
    toward a grounded symbol, bounded by the rank of that evidence; -1 when
    nothing grounds the symbol. `failures` pairs each evidence item that does
    not verify with the reason."""
    anchors: dict[SymbolKey, int] = {}
    edges: dict[SymbolKey, list[tuple[SymbolKey, int]]] = defaultdict(list)
    failures: dict[SymbolKey, list[tuple[dict[str, Any], str]]] = defaultdict(list)
    pending: list[SymbolKey] = list(keys)
    seen: set[SymbolKey] = set()
    while pending:
        key = pending.pop()
        if key in seen or key not in model.symbols:
            continue
        seen.add(key)
        anchor_rank, node_edges, node_failures = _grounding_node(model, key)
        anchors[key] = anchor_rank
        if node_failures:
            failures[key].extend(node_failures)
        for target_key, bound in node_edges:
            edges[key].append((target_key, bound))
            pending.append(target_key)
    level = dict(anchors)
    changed = True
    while changed:
        changed = False
        for key, targets in edges.items():
            for target, bound in targets:
                value = min(bound, level.get(target, -1))
                if value > level[key]:
                    level[key] = value
                    changed = True
    return {key: (level[key], failures[key]) for key in seen}


# Search.


@dataclass
class Candidate:
    """A candidate address with its strongest evidence item, the number of
    items that voted for it, and those items."""

    address: int
    evidence: dict[str, Any]
    votes: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Search:
    """The candidates for the counterpart of `symbol` on `layout`, by the
    evidence kind of `method`."""

    symbol: Symbol
    layout: str
    method: str
    candidates: dict[int, Candidate] = field(default_factory=dict)

    @property
    def target(self) -> str:
        return self.symbol.key.location

    @property
    def count(self) -> int:
        return len(self.candidates)


def _function_pairs(home: Code, other: Code, entry: int) -> dict[int, str]:
    """{entry on `other`: hash class} of the functions whose hash equals that
    of `entry` on `home` and is unique on both layouts."""
    from kb import match  # noqa: PLC0415

    function = home.functions.get(entry)
    found: dict[int, str] = {}
    for index, name in enumerate(match.HASHES):
        if function is None or home.hashed[name][function.hashes[index]] != 1:
            continue
        for candidate, item in other.functions.items():
            if (
                item.hashes[index] == function.hashes[index]
                and other.hashed[name][item.hashes[index]] == 1
            ):
                found.setdefault(candidate, name)
    return found


def _search_aligned_seeds(  # noqa: PLR0913, PLR0917
    home: Code,
    other: Code,
    symbol: Symbol,
    layout: str,
    seeds: list[tuple[int, str]],
    vote: Callable[[int, dict[str, Any], int], None],
) -> None:
    for site, relation in sorted(seeds):
        region = home.aligned(site, other)
        if region is None:
            continue
        if relation == "body":
            owner = other.owner.get(region.site)
            found = {owner} if owner is not None else set()
        else:
            found = {address for address, kind in other.touches(region.site) if kind == relation}
        if symbol.kind == "fn":
            found &= set(other.functions)
        for address in found:
            vote(
                address,
                {
                    "kind": "masked-match",
                    "supports": "homology",
                    "at": f"{layout}:{region.match:08x}",
                    "to": f"{symbol.layout}:{region.start:08x}",
                    "count": region.count * region.matches,
                    "value": region.words,
                },
                region.words,
            )


def _search_ordinal_pairs(  # noqa: PLR0913, PLR0917
    home: Code,
    other: Code,
    symbol: Symbol,
    layout: str,
    seeds: list[tuple[int, str]],
    vote: Callable[[int, dict[str, Any], int], None],
) -> None:
    for site, relation in sorted(seeds):
        place = home.ordinal(site)
        if place is None:
            continue
        pairs = _function_pairs(home, other, place[0])
        for entry, name in pairs.items():
            if home.functions[place[0]].instructions != other.functions[entry].instructions:
                continue
            mapped = other.bodies[entry][place[1]]
            for address, kind in other.touches(mapped):
                if kind == relation:
                    vote(
                        address,
                        {
                            "kind": "function-match",
                            "supports": "homology",
                            "at": f"{layout}:{entry:08x}",
                            "to": f"{symbol.layout}:{place[0]:08x}",
                            "count": 1,
                            "value": name,
                        },
                        0,
                    )


def search(model: Model, symbol: Symbol, layout: str) -> Search:
    """The counterparts of `symbol` on `layout`: for a function, the unique
    hash pairs and the functions that its aligned calls and body reach; for a
    datum, the addresses that aligned sites touch in the same way, and those
    at the same ordinal of a function whose hash pairs uniquely with one that
    touches the symbol."""
    from kb import match  # noqa: PLC0415

    home, other = match.code(symbol.layout, model.root), match.code(layout, model.root)
    result = Search(symbol, layout, "masked-match")
    votes: dict[int, int] = defaultdict(int)
    best: dict[int, tuple[int, dict[str, Any]]] = {}
    every: dict[int, list[dict[str, Any]]] = defaultdict(list)

    def vote(address: int, item: dict[str, Any], strength: int) -> None:
        votes[address] += 1
        every[address].append(item)
        if address not in best or strength > best[address][0]:
            best[address] = (strength, item)

    if symbol.kind == "fn":
        for address, name in _function_pairs(home, other, symbol.address).items():
            vote(
                address,
                {
                    "kind": "function-match",
                    "supports": "homology",
                    "at": f"{layout}:{address:08x}",
                    "to": symbol.key.location,
                    "count": 1,
                    "value": name,
                },
                1 << 20,
            )
        seeds = [
            (site, "call") for site, relation in home.sites_of(symbol.address) if relation == "call"
        ]
        seeds += [(site, "body") for site in home.bodies.get(symbol.address, ())[:: home.gram]]
    else:
        seeds = sorted(home.sites_of(symbol.address))
    _search_aligned_seeds(home, other, symbol, layout, seeds, vote)
    if symbol.kind != "fn":
        _search_ordinal_pairs(home, other, symbol, layout, seeds, vote)
    if best and all(item["kind"] == "function-match" for _, item in best.values()):
        result.method = "function-match"
    for address, (_, item) in best.items():
        result.candidates[address] = Candidate(address, item, votes[address], every[address])
    return result


# Typing.


def touching(model: Model, symbol: Symbol) -> list[int]:
    """Sorted instructions of the symbol's layout that touch an address of its
    storage, or its entry for a function, in a relation of the matchers."""
    from kb import match  # noqa: PLC0415

    if not repo.has_l0(model.layouts.get(symbol.layout)):
        found: set[int] = set()
        for item in symbol.evidence:
            if item.get("kind") == "bin-reader":
                place = location(item.get("at"))
                if place is not None and place[0] == symbol.layout:
                    found.add(place[1])
        return sorted(found)
    here = match.code(symbol.layout, model.root)
    return sorted(
        {
            site
            for address in range(symbol.address, symbol.address + _span(symbol))
            for site, _ in here.sites_of(address)
        }
    )


@lru_cache(maxsize=6)
def _named(layout_id: str, root: Path) -> dict[int, set[int]]:
    """{address: places of L0 whose references name it}."""
    found: dict[int, set[int]] = defaultdict(set)
    for site, addresses in sites.references(layout_id, root).items():
        for address in addresses:
            found[address].add(site)
    return found


def referencing(model: Model, symbol: Symbol) -> list[int]:
    """Places of the symbol's layout whose L0 references name an address of
    its storage, or its entry for a function: the instructions in address
    order, then the pool words."""
    from kb import match  # noqa: PLC0415

    here = match.code(symbol.layout, model.root)
    named = _named(symbol.layout, model.root)
    found = {
        site
        for address in range(symbol.address, symbol.address + _span(symbol))
        for site in named.get(address, ())
    }
    return sorted(found, key=lambda site: (site not in here.owner, site))


def loads(model: Model, symbol: Symbol) -> list[int]:
    """Sorted instructions of the symbol's layout that load a word of its
    storage from a literal pool."""
    from kb import match  # noqa: PLC0415

    here = match.code(symbol.layout, model.root)
    return sorted(
        {
            site
            for address in range(symbol.address, symbol.address + _span(symbol))
            for site in here.pooled.get(address, ())
        }
    )


def vector_bases(found: Code) -> dict[int, int]:
    """{site: base} of the PC-relative loads of `found`, a `Code`, whose
    register the next instruction moves into VBR."""
    from kb import match  # noqa: PLC0415

    bases: dict[int, int] = {}
    for site, (_, value) in found.literals.items():
        word = found.raw(site)
        if (
            word & 0xF000 == 0xD000
            and site + 2 in found.owner
            and found.raw(site + 2) == match.LDC_VBR | word & 0x0F00
        ):
            bases[site] = value
    return bases


def vector_item(model: Model, symbol: Symbol) -> dict[str, Any] | None:
    """The `indirect` base item of a symbol in the vector table that VBR
    bases, at the first load of VBR; None outside the table."""
    from kb import match  # noqa: PLC0415

    found = match.code(symbol.layout, model.root)
    for site, base in sorted(vector_bases(found).items()):
        if 0 <= symbol.address - base < match.VECTOR_TABLE:
            return _base_item(symbol.layout, site, symbol.address - base)
    return None


def base_item(model: Model, symbol: Symbol) -> dict[str, Any] | None:
    """The `indirect` base item of a symbol that no instruction of L0 touches:
    `vector_item` when the symbol lies in the vector table that VBR bases,
    else at the first instruction that touches the nearest address below the
    symbol, within `[match] base` bytes, as a literal, an access, or a census
    operand and references it in L0. None when neither holds."""
    from kb import match  # noqa: PLC0415

    vector = vector_item(model, symbol)
    if vector is not None:
        return vector
    layout = symbol.layout
    found = match.code(layout, model.root)
    references = sites.references(layout, model.root)
    limit = int(model.config.get("match", {}).get("base", match.DEFAULT_BASE))
    for base in range(symbol.address - 1, max(symbol.address - limit, 0) - 1, -1):
        held = sorted(
            site
            for site, relation in found.sites_of(base)
            if relation != "call" and base in references.get(site, set())
        )
        if held:
            return _base_item(layout, held[0], symbol.address - base)
    return None


def _base_item(layout: str, site: int, offset: int) -> dict[str, Any]:
    return {
        "kind": "indirect",
        "supports": "identity",
        "at": f"{layout}:{site:08x}",
        "mode": "base",
        "value": offset,
    }


def _call_ordinals(model: Model, symbol: Symbol, other: Symbol) -> Iterator[dict[str, Any]]:
    from kb import match  # noqa: PLC0415

    here, there = match.code(symbol.layout, model.root), match.code(other.layout, model.root)
    for site in sorted({site for site, _ in here.sites_of(symbol.address)}):
        place = here.call_ordinal(site)
        if place is None:
            continue
        mine = {relation for address, relation in here.touches(site) if address == symbol.address}
        for other_site in sorted(
            {site for site, relation in there.sites_of(other.address) if relation in mine}
        ):
            other_place = there.call_ordinal(other_site)
            if other_place is None or other_place[1] != place[1]:
                continue
            count = len(
                {address for address, relation in there.touches(other_site) if relation in mine}
            )
            yield {
                "kind": "call-ordinal",
                "supports": "homology",
                "at": f"{symbol.layout}:{site:08x}",
                "to": f"{other.layout}:{other_site:08x}",
                "count": count,
                "value": place[1],
            }


def _literal_pools(model: Model, symbol: Symbol, other: Symbol) -> Iterator[dict[str, Any]]:
    from kb import match  # noqa: PLC0415

    here, there = match.code(symbol.layout, model.root), match.code(other.layout, model.root)
    mine = sorted({pool for pool, value in here.literals.values() if value == symbol.address})
    theirs = sorted({pool for pool, value in there.literals.values() if value == other.address})
    for pool in mine:
        for other_pool in theirs:
            yield {
                "kind": "literal-pool",
                "supports": "homology",
                "at": f"{symbol.layout}:{pool:08x}",
                "to": f"{other.layout}:{other_pool:08x}",
                "value": f"{symbol.address:08x}",
            }


def _byte_identical(model: Model, symbol: Symbol, other: Symbol) -> Iterator[dict[str, Any]]:
    from kb import match  # noqa: PLC0415

    if symbol.kind == "fn":
        here = match.code(symbol.layout, model.root).functions.get(symbol.address)
        there = match.code(other.layout, model.root).functions.get(other.address)
        if here is None or there is None or here.hashes[0] != there.hashes[0]:
            return
        sizes: tuple[int, int] = (here.size, there.size)
        digest: str | None = here.hashes[0]
    else:
        size = storage_size(symbol)
        if size is None or storage_size(other) != size:
            return
        sizes, digest = (size, size), None
    digests: set[str] = set()
    for owner, size in zip((symbol, other), sizes, strict=True):
        only = symbol.props.get("images") if owner is symbol else None
        selected = match.images(model, owner.layout, only)
        if size < 1 or not selected:
            return
        for _, data in selected:
            if not _rom_range(data, owner.address, size):
                return
            if digest is None:
                digests.add(hashlib.sha256(data[owner.address : owner.address + size]).hexdigest())
    if digest is not None or len(digests) == 1:
        yield {
            "kind": "byte-identical",
            "supports": "homology",
            "at": f"{symbol.layout}:{symbol.address:08x}",
            "to": f"{other.layout}:{other.address:08x}",
            "sha256": digest if digest is not None else digests.pop(),
        }


def homology_items(model: Model, symbol: Symbol, other: Symbol) -> Iterator[dict[str, Any]]:
    """The evidence items of the kinds of `TYPED` that the matchers find for
    `symbol` toward `other`, a symbol of its meaning on another layout; they
    still need `verify`."""
    yield from _call_ordinals(model, symbol, other)
    yield from _literal_pools(model, symbol, other)
    hit = search(model, other, symbol.layout).candidates.get(symbol.address)
    if hit is not None:
        yield from hit.items
    yield from _byte_identical(model, symbol, other)


def _typed_order(item: Mapping[str, Any]) -> tuple[int, str, str]:
    return TYPED.index(str(item["kind"])), str(item.get("at")), str(item.get("to"))


def typed(model: Model, symbol: Symbol, other: Symbol) -> dict[str, Any] | None:
    """The evidence item that types the homology of `symbol` toward `other`:
    the first item of `homology_items`, by the order of `TYPED` and then by
    `at` and `to`, that verifies and grounds `code`; None when none does."""
    from kb import match  # noqa: PLC0415

    for item in sorted(homology_items(model, symbol, other), key=_typed_order):
        if rank(item) >= vocab.LEVEL_RANK["code"] and match.verify(model, symbol, item) is None:
            return item
    return None


# The writer gate.


@dataclass(frozen=True)
class Contradiction:
    """A store at `site` of one symbol of a meaning that aligns with a store
    of another address on the layout of the other symbol; `symbol` is the
    symbol other than the home symbol."""

    meaning: Meaning
    symbol: Symbol
    site: str
    message: str


def _pair_contradictions(
    model: Model,
    meaning: Meaning,
    symbol: Symbol,
    source: Symbol,
    target: Symbol,
) -> list[Contradiction]:
    from kb import match  # noqa: PLC0415

    left = match.code(source.layout, model.root)
    right = match.code(target.layout, model.root)
    found: list[Contradiction] = []
    for site in left.stores(source.address):
        region = left.aligned(site, right)
        if region is None:
            continue
        stored = {
            address for address, relation in right.touches(region.site) if relation in match.STORES
        }
        if stored and target.address not in stored:
            found.append(
                Contradiction(
                    meaning,
                    symbol,
                    f"{source.layout}:{site:08x}",
                    (
                        f"the store at {source.layout}:{site:08x} of {source.address:08x} "
                        f"aligns over {region.words} words with {target.layout}:"
                        f"{region.site:08x}, which stores "
                        f"{', '.join(f'{address:08x}' for address in sorted(stored))}, "
                        f"not {target.address:08x}"
                    ),
                )
            )
    return found


def writers(model: Model) -> list[Contradiction]:
    """[Contradiction] of the `ram` and `reg` meanings, in both directions
    between the home symbol and each other symbol.

    Group comparisons by `(home.layout, layout)` so `match.code()` keeps a
    2-layout working set, then restore the deterministic meaning-then-layout
    output order.
    """
    by_pair: dict[tuple[str, str], list[tuple[int, str, Meaning, Symbol, Symbol]]] = defaultdict(
        list
    )
    for meaning_idx, meaning in enumerate(model.meanings):
        home = meaning.home_symbol
        if meaning.kind not in ("ram", "reg") or home is None:
            continue
        if not repo.has_l0(model.layouts.get(home.layout)):
            continue
        for layout, symbol in sorted(meaning.symbols.items()):
            if layout == home.layout or not repo.has_l0(model.layouts.get(layout)):
                continue
            by_pair[(home.layout, layout)].append((meaning_idx, layout, meaning, home, symbol))

    ordered: list[tuple[int, str, int, Contradiction]] = []
    for pair in sorted(by_pair):
        for meaning_idx, layout, meaning, home, symbol in by_pair[pair]:
            pair_found: list[Contradiction] = []
            for source, target in ((home, symbol), (symbol, home)):
                pair_found.extend(_pair_contradictions(model, meaning, symbol, source, target))
            ordered.extend(
                (meaning_idx, layout, seq, contradiction)
                for seq, contradiction in enumerate(pair_found)
            )
    ordered.sort(key=lambda item: (item[0], item[1], item[2]))
    return [contradiction for _, _, _, contradiction in ordered]
