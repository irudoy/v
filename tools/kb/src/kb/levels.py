"""The levels of claims (tools/kb/SPEC.md, sections 7.1 and 13).

A claim is the identity, the scale, or the contract of a meaning; the
identity or the scale of a symbol that states its own level; the identity of
a symbol that the files own on another layout than the home of its meaning;
a named bit or value; or a diagnostic binding. The effective level of a
claim is its declared level bounded by its `relies` dependencies, resolved to
the greatest fixed point, so a cycle takes the minimum of its members. Its
grounding is the highest level that its evidence grounds, and a dependency
grounds it up to `code`, resolved to the least fixed point. `check` reports
the claims above their effective level or their grounding, every `hardware`
key without a passing record, and every `arithmetic` equation that does not
hold.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kb import match, sites, store, vocab
from kb._levels_eval import (
    HARDWARE,
    NUMBER,
    OPERATORS,
    equation,
    evaluate,
    hardware,
    item_failure,
    record,
)
from kb.model import Issue, SymbolKey

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from kb.model import Link, Meaning, Model, Symbol

    EvidenceItem = dict[str, Any]

__all__ = [
    "CANDIDATE",
    "CODE",
    "HARDWARE",
    "KEYS",
    "NUMBER",
    "OPERATORS",
    "PATTERN",
    "RELIED",
    "SILICON",
    "Claim",
    "Dependency",
    "Levels",
    "analyze",
    "check",
    "entries",
    "equation",
    "evaluate",
    "hardware",
    "held",
    "item_failure",
    "record",
]

PATTERN, CANDIDATE, CODE, SILICON = (vocab.LEVEL_RANK[level] for level in vocab.LEVELS)
# The level key of each claim of a meaning or a symbol.
KEYS = {"identity": "level", "scale": "scale_level", "contract": "contract_level"}
# The claim of the `to` end that a `relies` value names; `structure` names
# the code object itself.
RELIED = {"level": "identity", "scale": "scale", "contract": "contract"}


@dataclass(eq=False)
class Claim:
    """A claim at its declared level: its evidence items, each with the
    symbol whose evidence decides its rank, its dependencies, and for the
    identity of a symbol the symbol that `match.grounded` grounds."""

    path: str
    subject: str
    name: str
    declared: str
    items: list[tuple[Symbol | None, EvidenceItem]] = field(default_factory=list)
    deps: list[Dependency] = field(default_factory=list)
    symbol: Symbol | None = None


@dataclass(eq=False)
class Dependency:
    """A `relies` dependency on the claim `claim` of the `to` end, or on the
    structure of the `to` symbol, which the program holds or not; `lacks`
    states why the `to` end has no claim to rest on."""

    relies: str
    via: str
    to: str
    claim: Claim | None = None
    held: bool = False
    lacks: str | None = None
    grounding: bool = True
    symbol: Symbol | None = None


@dataclass
class Levels:
    """The claims with their effective level and grounding as ranks, the
    dependency that set the effective level of each claim below its declared
    level, and the issues of `hardware` and `arithmetic` evidence items."""

    claims: list[Claim]
    effective: dict[int, int]
    grounded: dict[int, int]
    causes: dict[int, Dependency]
    failures: list[Issue]

    def level(self, claim: Claim) -> str:
        """The confidence supported by dependencies and current evidence.

        A retained assertion without grounding remains a candidate, bounded
        by any lower declared level or unresolved structural dependency.
        """
        return vocab.LEVELS[
            min(self.effective[id(claim)], max(CANDIDATE, self.grounded[id(claim)]))
        ]


def _sources(meaning: Meaning) -> str:
    return ";".join(sorted(meaning.sources)) or "model"


def _subject(meaning: Meaning) -> str:
    if meaning.name is not None and meaning.name:
        return meaning.key
    symbol = min(meaning.symbols.values(), key=lambda item: item.key, default=None)
    return symbol.key.key if symbol else f"?/{meaning.kind}"


def _claimed_layouts(link: Link) -> list[str]:
    allowed = link.props.get("layouts")
    return [
        layout
        for layout in sorted(set(link.owner.symbols) & set(link.to.symbols))
        if not allowed or layout in allowed
    ]


def _did_entry_has_source(symbol: Symbol, to: Symbol, offset: int | None) -> bool:
    tables = [item for item in symbol.evidence if item.get("kind") == "did-table"]
    if not tables:
        return False
    words = str(tables[0].get("value", "")).split()
    expected = f"{to.address:08x}"
    if offset is None:
        return expected in words
    return offset < len(words) and words[offset] == expected


# The program.


def entries(model: Model) -> set[SymbolKey]:
    """The keys of the symbols that a DID table entry of the images names:
    the `source` ends of the `did` symbols whose typed `did-table` evidence
    holds their address, which the image-bytes check verifies."""
    found: set[SymbolKey] = set()
    for meaning in model.meanings:
        if meaning.kind != "did":
            continue
        for link in meaning.links:
            if link.owner is not meaning or link.type != "source":
                continue
            for layout in _claimed_layouts(link):
                symbol, to = meaning.symbols[layout], link.to.symbols[layout]
                typed = [
                    item
                    for item in symbol.evidence
                    if item.get("kind") == "did-table" and "legacy" not in item
                ]
                if typed and _did_entry_has_source(symbol, to, link.offset):
                    found.add(to.key)
    return found


def held(
    model: Model,
    symbol: Symbol | None,
    pointed: frozenset[SymbolKey] | set[SymbolKey] = frozenset(),
) -> bool:
    """Whether the program holds a symbol as a code object: a function entry
    of L0 for a `fn` symbol; for another symbol, an L0 reference to an
    address of its storage, a verified `base` reference, or a DID
    table entry of the images, which `pointed` (`entries`) names."""
    if symbol is None:
        return False
    if symbol.kind == "fn":
        return symbol.address in model.functions.get(symbol.layout, ())
    if symbol.key in pointed:
        return True
    if any(
        item.get("kind") == "indirect"
        and "legacy" not in item
        and item.get("mode") == "base"
        and not match.passive(item)
        and match.verify(model, symbol, item) is None
        for item in symbol.evidence
    ):
        return True
    referenced = sites.referenced(symbol.layout, model.root)
    span = match.storage_size(symbol) or 1
    return any(address in referenced for address in range(symbol.address, symbol.address + span))


# Claims.


def _supports(value: object) -> list[str]:
    if value is None:
        return ["identity"]
    if isinstance(value, list | tuple):
        return [str(entry) for entry in value]
    return [str(value)]


class _Collector:
    def __init__(self, model: Model) -> None:
        self.model = model
        self.owned = {key for key, symbol in model.symbols.items() if store.owns(model, symbol)}
        self.pointed = entries(model)
        self.claims: list[Claim] = []
        self.meanings: dict[tuple[int, str], Claim] = {}
        self.symbols: dict[tuple[SymbolKey, str], Claim] = {}

    def add(self, claim: Claim) -> Claim:
        self.claims.append(claim)
        return claim

    def target(
        self, relies: str, meaning: Meaning | None, symbol: Symbol | None
    ) -> tuple[Claim | None, str | None]:
        """(claim, lacks) of the claim that a `relies` value names on a `to`
        end: its symbol's own claim, or else its meaning's."""
        if relies == "structure" or meaning is None:
            return None, None
        name = RELIED[relies]
        claim = self.symbols.get((symbol.key, name)) if symbol is not None else None
        claim = claim or self.meanings.get((id(meaning), name))
        return claim, None if claim else f"which declares no {KEYS[name]}"

    def depend(
        self,
        claim: Claim,
        relies: str,
        via: str,
        target: tuple[Meaning | None, Symbol | None, str],
        *,
        grounding: bool = True,
    ) -> None:
        meaning, symbol, to = target
        found, lacks = self.target(relies, meaning, symbol)
        claim.deps.append(
            Dependency(
                relies,
                via,
                to,
                found,
                held=False,
                lacks=lacks,
                grounding=grounding,
                symbol=symbol if relies == "structure" else None,
            )
        )

    def trace(self, claim: Claim, item: EvidenceItem) -> None:
        """The dependency of a `trace` item, whose `to` names a symbol."""
        to = item.get("to")
        symbol = self.model.symbols.get(to) if isinstance(to, SymbolKey) else None
        shown = to.key if isinstance(to, SymbolKey) else str(to)
        relies = str(item.get("relies"))
        if symbol is None:
            claim.deps.append(
                Dependency(relies, "trace evidence", shown, lacks="which no registry holds")
            )
            return
        self.depend(claim, relies, "trace evidence", (symbol.meaning, symbol, shown))

    def evidence(
        self, claim: Claim, symbol: Symbol | None, items: Sequence[EvidenceItem] | None
    ) -> None:
        for item in items or ():
            if (
                item.get("kind") == "trace"
                and item.get("relies") in vocab.RELIES
                and not match.passive(item)
            ):
                self.trace(claim, item)
            else:
                claim.items.append((symbol, item))

    def collect(self) -> list[Claim]:
        model = self.model
        for meaning in model.meanings:
            path, subject = _sources(meaning), _subject(meaning)
            for name, key in KEYS.items():
                level = meaning.props.get(key)
                if level in vocab.LEVEL_RANK:
                    claim = Claim(path, subject, name, level)
                    self.claims.append(claim)
                    self.meanings[id(meaning), name] = claim
            for layout, symbol in sorted(meaning.symbols.items()):
                self._symbol_claims(meaning, layout, symbol)
        for meaning in model.meanings:
            self._meaning_evidence(meaning)
        for link in model.links:
            self._link(link)
        return self.claims

    def _symbol_claims(self, meaning: Meaning, layout: str, symbol: Symbol) -> None:
        path = ";".join(sorted(symbol.sources)) or "model"
        for name in ("identity", "scale"):
            level = symbol.props.get(KEYS[name])
            if level not in vocab.LEVEL_RANK:
                if name != "identity" or symbol.key not in self.owned or layout == meaning.home:
                    continue
                level = meaning.props.get("level")
                if level not in vocab.LEVEL_RANK:
                    continue
            claim = Claim(
                path, symbol.key.key, name, level, symbol=symbol if name == "identity" else None
            )
            self.claims.append(claim)
            self.symbols[symbol.key, name] = claim

    def _symbol_evidence(self, meaning: Meaning) -> None:
        for _, symbol in sorted(meaning.symbols.items()):
            for item in symbol.evidence:
                supports = item.get("supports", "identity")
                name = "identity" if supports == "homology" else supports
                if name not in KEYS:
                    continue
                own = self.symbols.get((symbol.key, name))
                found: list[Claim | None] = [own] if own else []
                if supports != "homology" and not (name == "scale" and own):
                    found.append(self.meanings.get((id(meaning), name)))
                for claim in found:
                    if claim is not None:
                        self.evidence(claim, symbol, [item])

    def _bit_value_evidence(self, meaning: Meaning, path: str, subject: str) -> None:
        owners: list[tuple[str, Mapping[str, object], Symbol | None]] = [
            (subject, meaning.props, meaning.home_symbol),
            *(
                (symbol.key.key, symbol.props, symbol)
                for _, symbol in sorted(meaning.symbols.items())
            ),
        ]
        for owner, props, symbol in owners:
            for table in ("bit", "value"):
                listed = props.get(table)
                for entry in listed if isinstance(listed, list) else ():
                    if not isinstance(entry, dict) or entry.get("level") not in vocab.LEVEL_RANK:
                        continue
                    claim = Claim(
                        path, f"{owner} {table} {entry.get('name')}", table, entry["level"]
                    )
                    self.claims.append(claim)
                    self.evidence(claim, symbol, entry.get("evidence"))

    def _meaning_evidence(self, meaning: Meaning) -> None:
        path, subject = _sources(meaning), _subject(meaning)
        self._symbol_evidence(meaning)
        self._bit_value_evidence(meaning, path, subject)
        for binding in meaning.tables.get("diagnostic", ()):
            if binding.get("level") in vocab.LEVEL_RANK:
                claim = Claim(
                    path,
                    f"{subject} diagnostic {binding.get('id')}",
                    "diagnostic",
                    binding["level"],
                )
                self.claims.append(claim)
                self.evidence(claim, meaning.home_symbol, binding.get("evidence"))

    def _link(self, link: Link) -> None:
        passive = any(match.passive(item) or item.get("kind") == "test" for item in link.evidence)
        ends = (
            ("relies", "supports", link.owner, link.to, link.type),
            (
                "reverse_relies",
                "reverse_supports",
                link.to,
                link.owner,
                f"{link.type} link of {_subject(link.owner)}",
            ),
        )
        for relies_key, supports_key, owner, to, via in ends:
            relies = link.props.get(relies_key)
            if relies not in vocab.RELIES:
                continue
            symbol = to.symbols.get(owner.home) or to.home_symbol
            shown = symbol.key.key if symbol is not None else _subject(to)
            for name in _supports(link.props.get(supports_key)):
                claim = self.meanings.get((id(owner), name))
                if claim is not None:
                    self.depend(
                        claim,
                        relies,
                        via if relies_key == "reverse_relies" else f"{via} link",
                        (to, symbol, shown),
                        grounding=not passive,
                    )
                    if passive and relies_key == "relies":
                        # Retained optional evidence cannot borrow the function's
                        # existence as proof of an access. Independent items on
                        # the same link still support their declared claim.
                        for item in link.evidence:
                            if item.get("supports", "identity") != name:
                                continue
                            at = match.location(item.get("at"))
                            own = owner.symbols.get(at[0]) if at else owner.home_symbol
                            self.evidence(claim, own, [item])


def _bound(dep: Dependency, effective: Mapping[int, int]) -> int:
    if dep.claim is not None:
        return effective[id(dep.claim)]
    return SILICON if dep.held else PATTERN


def _claim_scope(claims: Sequence[Claim], subjects: frozenset[str]) -> list[Claim]:
    """Selected claims and every donor, in the collector's original order."""
    known = {id(claim) for claim in claims}
    pending = [claim for claim in claims if claim.subject in subjects]
    selected = {id(claim) for claim in pending}
    while pending:
        for dependency in pending.pop().deps:
            donor = dependency.claim
            if donor is not None and id(donor) in known and id(donor) not in selected:
                selected.add(id(donor))
                pending.append(donor)
    return [claim for claim in claims if id(claim) in selected]


def _resolve_held_deps(model: Model, claims: Sequence[Claim], pointed: set[SymbolKey]) -> None:
    held_cache: dict[SymbolKey, bool] = {}
    for claim in claims:
        for dep in claim.deps:
            if dep.relies == "structure" and dep.symbol is not None:
                key = dep.symbol.key
                if key not in held_cache:
                    held_cache[key] = held(model, dep.symbol, pointed)
                dep.held = held_cache[key]


def _solve_effective(claims: Sequence[Claim]) -> tuple[dict[int, int], dict[int, Dependency]]:
    effective = {id(claim): vocab.LEVEL_RANK[claim.declared] for claim in claims}
    # The dependency of the last decrease of each claim. A claim decreases
    # only to the level that the claim of its cause holds already, so the
    # causes lead from a claim to a dependency without a claim or to a claim
    # that keeps its declared level.
    causes: dict[int, Dependency] = {}
    changed = True
    while changed:
        changed = False
        for claim in claims:
            for dep in claim.deps:
                value = _bound(dep, effective)
                if value < effective[id(claim)]:
                    effective[id(claim)] = value
                    causes[id(claim)] = dep
                    changed = True
    return effective, causes


def _solve_grounded(model: Model, claims: Sequence[Claim], failed: set[int]) -> dict[int, int]:
    ranks = match.grounded(
        model, sorted({claim.symbol.key for claim in claims if claim.symbol is not None})
    )
    grounded: dict[int, int] = {}
    for claim in claims:
        best = ranks[claim.symbol.key][0] if claim.symbol is not None else -1
        for symbol, item in claim.items:
            if id(item) in failed or item.get("supports") == "homology":
                continue
            best = max(best, match.rank(item, symbol, model, claim))
        grounded[id(claim)] = best
    changed = True
    while changed:
        changed = False
        for claim in claims:
            for dep in claim.deps:
                if not dep.grounding:
                    continue
                if dep.claim is not None:
                    value = min(CODE, grounded[id(dep.claim)])
                else:
                    value = CODE if dep.held else -1
                if value > grounded[id(claim)]:
                    grounded[id(claim)] = value
                    changed = True
    return grounded


def analyze(model: Model, *, subjects: Iterable[str] | None = None) -> Levels:
    """The `Levels` of all claims, or selected subjects and their donors.

    Collection, DID structure and hardware/arithmetic failures use the full
    model. Selection limits claim evaluation, keeping original dependency
    order, causes and external homology grounding. Failures remain complete.
    """
    collector = _Collector(model)
    claims = collector.collect()
    records = hardware(model.root)
    failed: set[int] = set()
    failures: list[Issue] = []
    for path, subject, item in _all_items(model):
        failure = item_failure(item, records)
        if failure is not None:
            failed.add(id(item))
            failures.append(Issue("levels", path, subject, failure))
    if subjects is not None:
        claims = _claim_scope(claims, frozenset(subjects))
    _resolve_held_deps(model, claims, collector.pointed)
    effective, causes = _solve_effective(claims)
    grounded = _solve_grounded(model, claims, failed)
    return Levels(claims, effective, grounded, causes, failures)


def _meaning_table_items(
    meaning: Meaning, path: str, subject: str
) -> Iterator[tuple[str, str, EvidenceItem]]:
    owners = [
        (subject, meaning.props),
        *((symbol.key.key, symbol.props) for _, symbol in sorted(meaning.symbols.items())),
    ]
    for owner, props in owners:
        for table in ("bit", "value"):
            listed = props.get(table)
            for entry in listed if isinstance(listed, list) else ():
                for item in entry.get("evidence", ()) if isinstance(entry, dict) else ():
                    yield path, f"{owner} {table} {entry.get('name')}", item
    for binding in meaning.tables.get("diagnostic", ()):
        for item in binding.get("evidence", ()):
            yield path, f"{subject} diagnostic {binding.get('id')}", item


def _all_items(model: Model) -> Iterator[tuple[str, str, EvidenceItem]]:
    """(path, subject, item) of every evidence item of the model."""
    for meaning in model.meanings:
        path, subject = _sources(meaning), _subject(meaning)
        for _, symbol in sorted(meaning.symbols.items()):
            for item in symbol.evidence:
                yield path, symbol.key.key, item
        yield from _meaning_table_items(meaning, path, subject)
        for link in meaning.links:
            if link.owner is meaning:
                for item in link.evidence:
                    yield path, f"{subject} {link.type} link", item
        for layout, status in sorted(meaning.statuses.items()):
            for item in status.evidence:
                yield path, f"{subject} on {layout}", item


# The report.


def _end(dep: Dependency) -> str:
    if dep.lacks is not None and dep.lacks:
        return f"the {dep.relies} of {dep.to}, {dep.lacks} ({dep.via})"
    return f"the structure of {dep.to}, which neither L0 nor a DID table references ({dep.via})"


def _explain(claim: Claim, found: Levels) -> str:
    """Why a claim stays below its declared level: the dependency that
    bounds it and the end of the chain of causes from it, a claim that keeps
    its declared level or a dependency without a claim."""
    first = dep = found.causes[id(claim)]
    head = f"it rests on the {first.relies} of {first.to} ({first.via})"
    while dep.claim is not None:
        target = dep.claim
        if id(target) not in found.causes:
            if dep is first:
                return f"{head}, declared {target.declared}"
            return f"{head}; the chain ends at {target.subject}, declared {target.declared}"
        dep = found.causes[id(target)]
    if dep is first:
        return f"it rests on {_end(dep)}"
    return f"{head}; the chain ends at {_end(dep)}"


def _grounds(rank: int) -> str:
    return f"grounds {vocab.LEVELS[rank]}" if rank >= 0 else "grounds no level"


def check(model: Model, *, subjects: Iterable[str] | None = None) -> list[Issue]:
    """The complete issues, or exactly those of selected Issue subjects.

    Every call prepares fresh claims and failures on the complete model.
    Dependencies retain all donors; no earlier check result is reused.
    """
    selected = None if subjects is None else frozenset(subjects)
    with match.verification_cache(model):
        found = analyze(model) if selected is None else analyze(model, subjects=selected)
    issues = list(found.failures)
    for claim in found.claims:
        declared = vocab.LEVEL_RANK[claim.declared]
        effective = found.effective[id(claim)]
        what = f"the {claim.name} level {claim.declared}"
        if effective < declared:
            issues.append(
                Issue(
                    "levels",
                    claim.path,
                    claim.subject,
                    f"{what} exceeds its effective level {vocab.LEVELS[effective]}: "
                    f"{_explain(claim, found)}",
                )
            )
        if declared == CANDIDATE and not (claim.items or claim.deps):
            issues.append(Issue("levels", claim.path, claim.subject, f"{what} lacks evidence"))
        elif declared >= CODE and found.grounded[id(claim)] < declared:
            issues.append(
                Issue(
                    "levels",
                    claim.path,
                    claim.subject,
                    f"{what} lacks grounding: its evidence {_grounds(found.grounded[id(claim)])}",
                )
            )
    return (
        sorted(set(issues))
        if selected is None
        else sorted({issue for issue in issues if issue.subject in selected})
    )
