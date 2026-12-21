"""Data types, constants, resolver, and compiled Model for `kb.model`."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kb import repo, vocab

if TYPE_CHECKING:
    from pathlib import Path

    from kb.model import Builder

NodeKey = Any

# Name tiers in precedence order: the name of a meaning file wins over every
# registry name, and a former name that a file records only reserves the name.
TIERS = ("file", "native", "hook", "symbol_key", "curated", "field", "former")
TIER_RANK = {tier: rank for rank, tier in enumerate(TIERS)}
# Join strengths, strongest first: meaning files, correspondence rows with
# homology evidence, native table ids, field sources, registry keys, and
# correspondence rows that bind a target-specific role.
STRENGTHS = ("file", "homology", "native", "field", "key", "role")
STRENGTH_RANK = {strength: rank for rank, strength in enumerate(STRENGTHS)}
# Prose keys accumulate across registries; every other key states one fact.
PROSE = ("title", "summary", "note")
# Keys of a feature target that name the symbols the feature needs on its
# layout: tables of symbols, and tables of entries with a symbol.
NEEDED_TABLES = ("families", "symbols")
NEEDED_ENTRIES = {"roles": "symbol", "hooks": "hook"}
# Reference forms of files: a symbol `<name>/<kind>/<layout>` and a meaning or
# designed entity `<name>/<kind>`.
SYMBOL_REF = re.compile(r"(?P<name>[a-z][a-z0-9_-]*)/(?P<kind>[a-z]+)/(?P<layout>[0-9a-z]+)")
MEANING_REF = re.compile(r"(?P<name>[a-z][a-z0-9_-]*)/(?P<kind>[a-z]+)")


@dataclass(frozen=True, order=True)
class SymbolKey:
    layout: str
    kind: str
    address: int

    @property
    def key(self) -> str:
        return f"{self.layout}-{self.address:08x}/{self.kind}"

    @property
    def location(self) -> str:
        return f"{self.layout}:{self.address:08x}"


@dataclass
class Symbol:
    key: SymbolKey
    props: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)
    implicit: bool = True
    name: str | None = None
    generated: str | None = None
    former: tuple[str, ...] = ()
    meaning: Meaning | None = None

    @property
    def layout(self) -> str:
        return self.key.layout

    @property
    def kind(self) -> str:
        return self.key.kind

    @property
    def address(self) -> int:
        return self.key.address

    def value(self, name: str) -> Any:  # noqa: ANN401
        """A key on the symbol's layout: its override, or else the key of its
        meaning."""
        if name in self.props:
            return self.props[name]
        return self.meaning.props.get(name) if self.meaning is not None else None


@dataclass(frozen=True)
class Ref:
    """A reference that a file states, which `Builder.finish` resolves;
    `layout` is the layout of its context, whose symbol a meaning reference
    names there. `meaning_only` resolves an analog to a meaning key without
    selecting or joining any symbol."""

    text: str
    src: str
    layout: str | None = None
    strict: bool = False
    meaning_only: bool = False


@dataclass
class LinkFact:
    """A link that a registry states. `owner` is a symbol key or a group key,
    `to` a symbol key or a `Ref`, and `layouts` the layouts that state it when
    the owner is no symbol of one layout."""

    owner: SymbolKey | tuple[Any, ...]
    type: str
    to: SymbolKey | Ref
    props: dict[str, Any]
    evidence: list[dict[str, Any]]
    src: str
    stated: str
    layouts: frozenset[str] | None = None


@dataclass(eq=False)
class Link:
    owner: Meaning
    type: str
    to: Meaning
    slot: str | None
    offset: int | None
    props: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    stated: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)


@dataclass
class Status:
    layout: str
    state: str
    props: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)


@dataclass(eq=False)
class Meaning:
    kind: str
    name: str | None = None
    semantic: bool = False
    tier: str | None = None
    props: dict[str, Any] = field(default_factory=dict)
    symbols: dict[str, Symbol] = field(default_factory=dict)
    statuses: dict[str, Status] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    groups: set[tuple[Any, ...]] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    other_names: list[tuple[str, str, str]] = field(default_factory=list)
    # The files and registries that state the semantic name.
    name_sources: tuple[str, ...] = ()
    tables: dict[str, list[Any]] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.name}/{self.kind}"

    @property
    def home(self) -> str | None:
        if "home" in self.props:
            return str(self.props["home"])
        if "7mfk" in self.symbols:
            return "7mfk"
        return min(self.symbols) if self.symbols else None

    @property
    def home_symbol(self) -> Symbol | None:
        home = self.home
        return self.symbols.get(home) if home is not None and home else None


@dataclass
class Entity:
    kind: str
    slug: str
    props: dict[str, Any] = field(default_factory=dict)
    refs: dict[str, list[Any]] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)

    @property
    def key(self) -> str:
        return f"{self.slug}/{self.kind}"


@dataclass
class Target:
    feature: str
    layout: str
    status: str | None = None
    props: dict[str, Any] = field(default_factory=dict)
    sources: set[str] = field(default_factory=set)

    def needs(self) -> list[Any]:
        """The symbols that the feature needs on the layout of the target, in
        order: its key tables, the symbols of its roles and hooks, and
        `requires` (section 7.9)."""
        found: list[Any] = []
        for key in NEEDED_TABLES:
            found += self.props.get(key, {}).values()
        for key, name in NEEDED_ENTRIES.items():
            found += [
                entry[name]
                for entry in self.props.get(key, {}).values()
                if isinstance(entry, dict) and name in entry
            ]
        return found + list(self.props.get("requires", ()))


@dataclass(frozen=True, order=True)
class Issue:
    """A check failure, or with check `audit` a disagreement between registries."""

    check: str
    path: str
    subject: str
    message: str


class Union:
    def __init__(self) -> None:
        self.parent: dict[NodeKey, NodeKey] = {}

    def add(self, item: NodeKey) -> None:
        self.parent.setdefault(item, item)

    def find(self, item: NodeKey) -> NodeKey:
        self.parent.setdefault(item, item)
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != root:
            self.parent[item], item = root, self.parent[item]
        return root

    def join(self, left: NodeKey, right: NodeKey) -> None:
        left, right = self.find(left), self.find(right)
        if left != right:
            if _order(right) < _order(left):
                left, right = right, left
            self.parent[right] = left


def _order(node: NodeKey) -> tuple[bool, str]:
    return (isinstance(node, SymbolKey), repr(node))


def _listed(value: Any) -> list[Any]:  # noqa: ANN401
    return value if isinstance(value, list) else [value]


def _meant(item: Any, by_node: dict[NodeKey, Meaning]) -> Any:  # noqa: ANN401
    """A value with each symbol key replaced by its meaning, so that references
    to the symbols of one meaning on different layouts compare equal."""
    if isinstance(item, SymbolKey):
        return by_node.get(item, item)
    if isinstance(item, dict):
        return {key: _meant(entry, by_node) for key, entry in item.items()}
    if isinstance(item, (list, tuple)):
        return [_meant(entry, by_node) for entry in item]
    return item


def _node(node: NodeKey) -> str:
    """A symbol key or a group key as the audit prints it."""
    if isinstance(node, SymbolKey):
        return node.key
    return f"{' '.join(str(part) for part in node[1:])}/{node[0]}"


def _subject(meaning: Meaning) -> str:
    if meaning.name is not None and meaning.name:
        return meaning.key
    first = min(meaning.symbols.values(), key=lambda symbol: symbol.key, default=None)
    return first.key.key if first is not None else f"?/{meaning.kind}"


class Resolver:
    """Resolves the references of files against the named meanings: a semantic
    name, the generated name of a symbol, or a former name, which the
    `references` check refuses. A reference that names nothing stays text and
    fails the `references` check."""

    def __init__(self, builder: Builder, by_node: dict[NodeKey, Meaning], model: Model) -> None:
        self.builder = builder
        self.by_node = by_node
        self.names: dict[tuple[str, str], Meaning] = {}
        self.formers: dict[tuple[str, str], Meaning] = {}
        for meaning in model.meanings:
            if meaning.semantic and meaning.name is not None:
                self.names.setdefault((meaning.kind, meaning.name), meaning)
            for name, _, _ in meaning.other_names:
                self.formers.setdefault((meaning.kind, name), meaning)
        self.generated: dict[tuple[str, str], SymbolKey] = {
            (key.kind, name): key for key, name in builder.generated.items()
        }
        # `home` is a key of the meaning, which merges after the references
        # resolve.
        self.homes: dict[int, str] = {}
        for anchor, props, _ in builder.meaning_props:
            if "home" in props and anchor in by_node:
                self.homes.setdefault(id(by_node[anchor]), str(props["home"]))

    def _meaning(self, ref: Ref, kind: str, name: str) -> Meaning | None:
        found = self.names.get((kind, name))
        if found is None and (kind, name) in self.generated:
            found = self.by_node.get(self.generated[(kind, name)])
        if found is None and (kind, name) in self.formers:
            found = self.formers[(kind, name)]
            self.builder.issue(
                "references", ref.src, ref.text, f"{name} is a former name of {found.key}"
            )
        return found

    def meaning(self, ref: Ref) -> Meaning | None:
        """The meaning that a reference names, or None."""
        match = SYMBOL_REF.fullmatch(ref.text) or MEANING_REF.fullmatch(ref.text)
        found = None
        if match and match.group("kind") in vocab.MEANING_KINDS:
            found = self._meaning(ref, str(match.group("kind")), str(match.group("name")))
        if found is None:
            self.builder.issue("references", ref.src, ref.text, "names no meaning")
        return found

    def _symbol_with_layout(self, ref: Ref, match: re.Match[str]) -> SymbolKey | str:
        layout = str(match.group("layout"))
        if ref.strict and layout != ref.layout:
            self.builder.issue(
                "references",
                ref.src,
                ref.text,
                f"architecture reference lies on {layout}, not on {ref.layout}",
            )
            return ref.text
        found = self._meaning(ref, str(match.group("kind")), str(match.group("name")))
        symbol = found.symbols.get(layout) if found is not None else None
        if symbol is None:
            self.builder.issue("references", ref.src, ref.text, "names no symbol")
            return ref.text
        return symbol.key

    def _symbol(self, ref: Ref) -> SymbolKey | str:
        match = SYMBOL_REF.fullmatch(ref.text)
        if match is not None:
            return self._symbol_with_layout(ref, match)
        match = MEANING_REF.fullmatch(ref.text)
        if match is not None and match.group("kind") in vocab.DESIGNED_KINDS:
            if (str(match.group("kind")), str(match.group("name"))) not in self.builder.entities:
                self.builder.issue("references", ref.src, ref.text, "names no designed entity")
            return ref.text
        found = None
        if match is not None and match.group("kind") in vocab.MEANING_KINDS:
            found = self._meaning(ref, str(match.group("kind")), str(match.group("name")))
        symbol = None
        if found is not None:
            home = self.homes.get(id(found))
            symbol = (
                found.symbols.get(ref.layout) if ref.layout is not None and ref.layout else None
            )
            if symbol is None and not ref.strict:
                symbol = found.symbols.get(home) if home is not None and home else found.home_symbol
        if symbol is None:
            message = (
                f"has no symbol on {ref.layout}"
                if found is not None and ref.strict
                else "names no meaning"
            )
            self.builder.issue("references", ref.src, ref.text, message)
            return ref.text
        return symbol.key

    def entity(self, ref: Ref) -> tuple[str, str] | SymbolKey | str:
        """The key that a reference of an entity names: (kind, slug) of a
        designed entity, or else the symbol key of a meaning, on the layout
        of the reference where it has one; the text for none."""
        match = MEANING_REF.fullmatch(ref.text)
        if match is not None and match.group("kind") in vocab.DESIGNED_KINDS:
            key = (str(match.group("kind")), str(match.group("name")))
            if key in self.builder.entities:
                return key
            self.builder.issue("references", ref.src, ref.text, "names no designed entity")
            return ref.text
        return self._symbol(ref)

    def value(self, item: Any) -> Any:  # noqa: ANN401
        """A value with each reference replaced by the symbol key it names."""
        if isinstance(item, Ref):
            if item.meaning_only:
                found = self.meaning(item)
                return found.key if found is not None else item.text
            return self._symbol(item)
        if isinstance(item, dict):
            found_dict = {key: self.value(entry) for key, entry in item.items()}
            return item if all(found_dict[key] is item[key] for key in item) else found_dict
        if isinstance(item, list):
            found_list = [self.value(entry) for entry in item]
            return (
                item
                if all(new is old for new, old in zip(found_list, item, strict=True))
                else found_list
            )
        return item


class Model:
    def __init__(
        self,
        layouts: dict[str, repo.Layout],
        symbols: dict[SymbolKey, Symbol],
        entities: dict[tuple[str, str], Entity],
        targets: dict[tuple[str, str], Target],
        issues: list[Issue],
    ) -> None:
        self.root: Path = repo.ROOT
        self.config: dict[str, Any] = {}
        self.layouts = layouts
        self.symbols = symbols
        self.entities = entities
        self.targets = targets
        self.issues = issues
        self.functions: dict[str, frozenset[int]] = {}
        self.spaces: dict[str, dict[str, tuple[int, int]]] = {}
        self.names: list[Any] = []
        self.meanings: list[Meaning] = []
        self.links: list[Link] = []
        self.self_links: list[LinkFact] = []
        # The links whose entries both carry and lack `layouts` (`_links`).
        self.mixed_links: list[Link] = []
        self.by_node: dict[NodeKey, Meaning] = {}
        # {(kind, name): (meaning, file)} of the meaning files, the names that
        # files give symbols (`Builder.file_names`), and the symbols whose file
        # entries state evidence.
        self.files: dict[tuple[str, str], tuple[Meaning | None, str]] = {}
        self.file_names: dict[SymbolKey, tuple[str | None, tuple[str, ...], str]] = {}
        self.file_evidence: set[SymbolKey] = set()
        # The texts that replace files of the working tree (`compile.build`).
        self.overlay: dict[Path, str | None] = {}
        self.checked: str | None = None
        # The facts that adapters pass to the checks (`Builder.stash`).
        self.stash: dict[str, Any] = {}

    def meaning_of(self, key: Any) -> Meaning | None:  # noqa: ANN401
        if not isinstance(key, SymbolKey):
            return None
        symbol = self.symbols.get(key)
        return symbol.meaning if symbol is not None else None

    def _required_features(
        self,
        found: dict[tuple[str, str], set[str]],
        targeted: dict[str, list[str]],
        l0_layouts: set[str],
    ) -> None:
        for (kind, slug), entity in sorted(self.entities.items()):
            if kind != "feature":
                continue
            layouts = (
                sorted(set(targeted[slug]) | l0_layouts)
                if entity.props.get("catalog")
                else targeted[slug]
            )
            for ref in entity.refs.get("requires", ()):
                if isinstance(ref, tuple):
                    field_entity = self.entities.get(ref)
                    sources = (
                        field_entity.refs.get("source", ()) if field_entity is not None else ()
                    )
                    requirement = f"{slug} via {ref[1]}/{ref[0]}"
                else:
                    sources, requirement = (ref,), slug
                for source in sources:
                    meaning = self.meaning_of(source)
                    if meaning is None or meaning.name is None or not meaning.name:
                        continue
                    for layout in layouts:
                        if layout not in meaning.symbols:
                            found[(meaning.key, layout)].add(requirement)

    def required(self) -> dict[tuple[str, str], set[str]]:
        """{(meaning key, layout): requirements} of the named meanings that are
        required on a layout where they have no symbol (section 7.4). A
        requirement is `family` when the meaning has a symbol on another layout
        of the family, `<feature>` when a feature that targets the layout
        requires it or its target on the layout needs it (`Target.needs`), and
        `<feature> via <field>/field` when the feature requires a field whose
        `source` it is."""
        family = {layout.id: layout.family for layout in self.layouts.values()}
        found: dict[tuple[str, str], set[str]] = defaultdict(set)
        for meaning in self.meanings:
            if meaning.name is None or not meaning.name:
                continue
            families = {family[layout] for layout in meaning.symbols}
            for layout in self.layouts:
                if layout not in meaning.symbols and family[layout] in families:
                    found[(meaning.key, layout)].add("family")
        targeted: dict[str, list[str]] = defaultdict(list)
        for feature, layout in self.targets:
            targeted[feature].append(layout)
        l0_layouts = {name for name, info in self.layouts.items() if repo.has_l0(info)}
        self._required_features(found, targeted, l0_layouts)
        for (feature, layout), target in sorted(self.targets.items()):
            for ref in target.needs():
                meaning = self.meaning_of(ref)
                if (
                    meaning is not None
                    and meaning.name is not None
                    and meaning.name
                    and layout not in meaning.symbols
                ):
                    found[(meaning.key, layout)].add(feature)
        return dict(found)
