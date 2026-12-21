"""Data types, constants, resolver, and compiled Model for `kb.model`."""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from kb import repo, vocab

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
    def key(self):
        return f"{self.layout}-{self.address:08x}/{self.kind}"

    @property
    def location(self):
        return f"{self.layout}:{self.address:08x}"


@dataclass
class Symbol:
    key: SymbolKey
    props: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    sources: set = field(default_factory=set)
    implicit: bool = True
    name: str | None = None
    generated: str | None = None
    former: tuple = ()
    meaning: "Meaning | None" = None

    @property
    def layout(self):
        return self.key.layout

    @property
    def kind(self):
        return self.key.kind

    @property
    def address(self):
        return self.key.address

    def value(self, name):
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

    owner: "SymbolKey | tuple"
    type: str
    to: "SymbolKey | Ref"
    props: dict
    evidence: list
    src: str
    stated: str
    layouts: frozenset | None = None


@dataclass(eq=False)
class Link:
    owner: "Meaning"
    type: str
    to: "Meaning"
    slot: str | None
    offset: int | None
    props: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    stated: set = field(default_factory=set)
    sources: set = field(default_factory=set)
    roles: set = field(default_factory=set)


@dataclass
class Status:
    layout: str
    state: str
    props: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    sources: set = field(default_factory=set)


@dataclass(eq=False)
class Meaning:
    kind: str
    name: str | None = None
    semantic: bool = False
    tier: str | None = None
    props: dict = field(default_factory=dict)
    symbols: dict = field(default_factory=dict)
    statuses: dict = field(default_factory=dict)
    links: list = field(default_factory=list)
    groups: set = field(default_factory=set)
    sources: set = field(default_factory=set)
    other_names: list = field(default_factory=list)
    # The files and registries that state the semantic name.
    name_sources: tuple = ()
    tables: dict = field(default_factory=dict)

    @property
    def key(self):
        return f"{self.name}/{self.kind}"

    @property
    def home(self):
        if "home" in self.props:
            return self.props["home"]
        if "7mfk" in self.symbols:
            return "7mfk"
        return min(self.symbols) if self.symbols else None

    @property
    def home_symbol(self):
        home = self.home
        return self.symbols.get(home) if home else None


@dataclass
class Entity:
    kind: str
    slug: str
    props: dict = field(default_factory=dict)
    refs: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)
    sources: set = field(default_factory=set)

    @property
    def key(self):
        return f"{self.slug}/{self.kind}"


@dataclass
class Target:
    feature: str
    layout: str
    status: str | None = None
    props: dict = field(default_factory=dict)
    sources: set = field(default_factory=set)

    def needs(self):
        """The symbols that the feature needs on the layout of the target, in
        order: its key tables, the symbols of its roles and hooks, and
        `requires` (section 7.9)."""
        found = []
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
    def __init__(self):
        self.parent = {}

    def add(self, item):
        self.parent.setdefault(item, item)

    def find(self, item):
        self.parent.setdefault(item, item)
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != root:
            self.parent[item], item = root, self.parent[item]
        return root

    def join(self, left, right):
        left, right = self.find(left), self.find(right)
        if left != right:
            if _order(right) < _order(left):
                left, right = right, left
            self.parent[right] = left


def _order(node):
    return (isinstance(node, SymbolKey), repr(node))


def _listed(value):
    return value if isinstance(value, list) else [value]


def _meant(item, by_node):
    """A value with each symbol key replaced by its meaning, so that references
    to the symbols of one meaning on different layouts compare equal."""
    if isinstance(item, SymbolKey):
        return by_node.get(item, item)
    if isinstance(item, dict):
        return {key: _meant(entry, by_node) for key, entry in item.items()}
    if isinstance(item, (list, tuple)):
        return [_meant(entry, by_node) for entry in item]
    return item


def _node(node):
    """A symbol key or a group key as the audit prints it."""
    if isinstance(node, SymbolKey):
        return node.key
    return f"{' '.join(str(part) for part in node[1:])}/{node[0]}"


def _subject(meaning):
    if meaning.name:
        return meaning.key
    first = min(meaning.symbols.values(), key=lambda symbol: symbol.key, default=None)
    return first.key.key if first else f"?/{meaning.kind}"


class Resolver:
    """Resolves the references of files against the named meanings: a semantic
    name, the generated name of a symbol, or a former name, which the
    `references` check refuses. A reference that names nothing stays text and
    fails the `references` check."""

    def __init__(self, builder, by_node, model):
        self.builder = builder
        self.by_node = by_node
        self.names, self.formers = {}, {}
        for meaning in model.meanings:
            if meaning.semantic:
                self.names.setdefault((meaning.kind, meaning.name), meaning)
            for name, _, _ in meaning.other_names:
                self.formers.setdefault((meaning.kind, name), meaning)
        self.generated = {(key.kind, name): key for key, name in builder.generated.items()}
        # `home` is a key of the meaning, which merges after the references
        # resolve.
        self.homes = {}
        for anchor, props, _ in builder.meaning_props:
            if "home" in props and anchor in by_node:
                self.homes.setdefault(id(by_node[anchor]), props["home"])

    def _meaning(self, ref, kind, name):
        found = self.names.get((kind, name))
        if found is None and (kind, name) in self.generated:
            found = self.by_node.get(self.generated[(kind, name)])
        if found is None and (kind, name) in self.formers:
            found = self.formers[(kind, name)]
            self.builder.issue(
                "references", ref.src, ref.text, f"{name} is a former name of {found.key}"
            )
        return found

    def meaning(self, ref):
        """The meaning that a reference names, or None."""
        match = SYMBOL_REF.fullmatch(ref.text) or MEANING_REF.fullmatch(ref.text)
        found = None
        if match and match.group("kind") in vocab.MEANING_KINDS:
            found = self._meaning(ref, match.group("kind"), match.group("name"))
        if found is None:
            self.builder.issue("references", ref.src, ref.text, "names no meaning")
        return found

    def _symbol(self, ref):
        match = SYMBOL_REF.fullmatch(ref.text)
        if match:
            if ref.strict and match.group("layout") != ref.layout:
                self.builder.issue(
                    "references",
                    ref.src,
                    ref.text,
                    f"architecture reference lies on {match.group('layout')}, not on {ref.layout}",
                )
                return ref.text
            found = self._meaning(ref, match.group("kind"), match.group("name"))
            symbol = found.symbols.get(match.group("layout")) if found else None
            if symbol is None:
                self.builder.issue("references", ref.src, ref.text, "names no symbol")
                return ref.text
            return symbol.key
        match = MEANING_REF.fullmatch(ref.text)
        if match and match.group("kind") in vocab.DESIGNED_KINDS:
            if (match.group("kind"), match.group("name")) not in self.builder.entities:
                self.builder.issue("references", ref.src, ref.text, "names no designed entity")
            return ref.text
        found = None
        if match and match.group("kind") in vocab.MEANING_KINDS:
            found = self._meaning(ref, match.group("kind"), match.group("name"))
        symbol = None
        if found is not None:
            home = self.homes.get(id(found))
            symbol = found.symbols.get(ref.layout) if ref.layout else None
            if symbol is None and not ref.strict:
                symbol = found.symbols.get(home) if home else found.home_symbol
        if symbol is None:
            message = (
                f"has no symbol on {ref.layout}"
                if found is not None and ref.strict
                else "names no meaning"
            )
            self.builder.issue("references", ref.src, ref.text, message)
            return ref.text
        return symbol.key

    def entity(self, ref):
        """The key that a reference of an entity names: (kind, slug) of a
        designed entity, or else the symbol key of a meaning, on the layout
        of the reference where it has one; the text for none."""
        match = MEANING_REF.fullmatch(ref.text)
        if match and match.group("kind") in vocab.DESIGNED_KINDS:
            key = (match.group("kind"), match.group("name"))
            if key in self.builder.entities:
                return key
            self.builder.issue("references", ref.src, ref.text, "names no designed entity")
            return ref.text
        return self._symbol(ref)

    def value(self, item):
        """A value with each reference replaced by the symbol key it names."""
        if isinstance(item, Ref):
            if item.meaning_only:
                found = self.meaning(item)
                return found.key if found is not None else item.text
            return self._symbol(item)
        if isinstance(item, dict):
            found = {key: self.value(entry) for key, entry in item.items()}
            return item if all(found[key] is item[key] for key in item) else found
        if isinstance(item, list):
            found = [self.value(entry) for entry in item]
            return item if all(new is old for new, old in zip(found, item)) else found
        return item


class Model:
    def __init__(self, layouts, symbols, entities, targets, issues):
        self.config = {}
        self.layouts = layouts
        self.symbols = symbols
        self.entities = entities
        self.targets = targets
        self.issues = issues
        self.meanings = []
        self.links = []
        self.self_links = []
        # The links whose entries both carry and lack `layouts` (`_links`).
        self.mixed_links = []
        self.by_node = {}
        # {(kind, name): (meaning, file)} of the meaning files, the names that
        # files give symbols (`Builder.file_names`), and the symbols whose file
        # entries state evidence.
        self.files = {}
        self.file_names = {}
        self.file_evidence = set()
        # The texts that replace files of the working tree (`compile.build`).
        self.overlay = {}
        # The facts that adapters pass to the checks (`Builder.stash`).
        self.stash = {}

    def meaning_of(self, key):
        symbol = self.symbols.get(key)
        return symbol.meaning if symbol else None

    def required(self):
        """{(meaning key, layout): requirements} of the named meanings that are
        required on a layout where they have no symbol (section 7.4). A
        requirement is `family` when the meaning has a symbol on another layout
        of the family, `<feature>` when a feature that targets the layout
        requires it or its target on the layout needs it (`Target.needs`), and
        `<feature> via <field>/field` when the feature requires a field whose
        `source` it is."""
        family = {layout.id: layout.family for layout in self.layouts.values()}
        found = defaultdict(set)
        for meaning in self.meanings:
            if not meaning.name:
                continue
            families = {family[layout] for layout in meaning.symbols}
            for layout in self.layouts:
                if layout not in meaning.symbols and family[layout] in families:
                    found[(meaning.key, layout)].add("family")
        targeted = defaultdict(list)
        for feature, layout in self.targets:
            targeted[feature].append(layout)
        l0_layouts = {name for name, info in self.layouts.items() if repo.has_l0(info)}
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
                    field = self.entities.get(ref)
                    sources = field.refs.get("source", ()) if field is not None else ()
                    requirement = f"{slug} via {ref[1]}/{ref[0]}"
                else:
                    sources, requirement = (ref,), slug
                for source in sources:
                    meaning = self.meaning_of(source)
                    if meaning is None or not meaning.name:
                        continue
                    for layout in layouts:
                        if layout not in meaning.symbols:
                            found[(meaning.key, layout)].add(requirement)
        for (feature, layout), target in sorted(self.targets.items()):
            for ref in target.needs():
                meaning = self.meaning_of(ref)
                if meaning is not None and meaning.name and layout not in meaning.symbols:
                    found[(meaning.key, layout)].add(feature)
        return dict(found)
