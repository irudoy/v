"""The in-memory model that the compiler builds from its inputs.

Adapters state facts about symbols, groups, links, statuses, designed entities,
and feature targets through a `Builder`, in two passes: every adapter declares
its symbols first, and then relates them, so that the target of a link
resolves against the symbols of every registry. `Builder.finish` joins symbols
into meanings over their group keys, names the meanings, lifts links to
meanings, and returns the `Model`.

A group key is a tuple whose first element is the kind of its meaning. Every
symbol that an adapter places in a group joins the group's meaning: a meaning
file, a key of a symbol table, a native table id, a field source, or a hook
key. Joins apply in the order of their strength, and a join that would give
one meaning two symbols of one layout is refused and goes to the audit.

A file states references as text (tools/kb/SPEC.md, section 5.2). A `Ref`
holds one until `finish` has named the meanings: the `to` of a link resolves
to the meaning, and a value to the symbol of the meaning on the layout of its
context, or else to the home symbol, as the adapters state references.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from kb import repo, vocab
from kb._model_types import (  # noqa: F401
    MEANING_REF,
    NEEDED_ENTRIES,
    NEEDED_TABLES,
    PROSE,
    STRENGTH_RANK,
    STRENGTHS,
    SYMBOL_REF,
    TIER_RANK,
    TIERS,
    Entity,
    Issue,
    Link,
    LinkFact,
    Meaning,
    Model,
    NodeKey,
    Ref,
    Resolver,
    Status,
    Symbol,
    SymbolKey,
    Target,
    Union,
    _listed,
    _meant,
    _node,
    _order,
    _subject,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path


class Builder:
    def __init__(
        self,
        layouts: dict[str, repo.Layout],
        spaces: dict[str, dict[str, tuple[int, int]]],
        functions: dict[str, frozenset[int]],
        calibration: dict[str, tuple[int, int]],
        config: dict[str, Any] | None = None,
    ) -> None:
        self.layouts = layouts
        self.spaces = spaces
        self.functions = functions
        self.calibration = calibration
        self.config: dict[str, Any] = config or {}
        self.stash: dict[str, Any] = {}
        self.symbols: dict[SymbolKey, Symbol] = {}
        self.nodes: dict[NodeKey, None] = {}
        self.edges: list[tuple[int, int, NodeKey, NodeKey, str]] = []
        self.group_kind: dict[tuple[Any, ...], str] = {}
        self.names: list[tuple[NodeKey, str, str, str, int]] = []
        self.meaning_props: list[tuple[NodeKey, dict[str, Any], str]] = []
        self.symbol_keys: list[tuple[SymbolKey, dict[str, Any], str]] = []
        self.meaning_tables: list[tuple[NodeKey, str, Any, str]] = []
        self.link_facts: list[LinkFact] = []
        self.status_facts: list[
            tuple[NodeKey, str, str, dict[str, Any], list[dict[str, Any]], str, bool]
        ] = []
        self.entities: dict[tuple[str, str], Entity] = {}
        self.targets: dict[tuple[str, str], Target] = {}
        self.issues: list[Issue] = []
        self.row_tokens: dict[Any, set[Any]] = defaultdict(set)
        self._at: dict[tuple[str, int], set[SymbolKey]] = defaultdict(set)
        # Generated names by symbol key, of `kb/names.csv` and of the files,
        # which references resolve through.
        self.generated: dict[SymbolKey, str] = {}
        # The names that files give symbols: {symbol key: (generated name or
        # None, former names, file)}, and the meaning files by kind and name.
        self.file_names: dict[SymbolKey, tuple[str | None, tuple[str, ...], str]] = {}
        self.files: dict[tuple[str, str], tuple[NodeKey, str]] = {}
        # The symbols whose file entries state evidence.
        self.file_evidence: set[SymbolKey] = set()
        # {repository path: text, or None} of the entity files that a change
        # replaces or removes before it writes them (`kb.write`).
        self.overlay: dict[Path, str | None] = {}

    # Addresses -------------------------------------------------------------

    def issue(self, check: str, path: object, subject: object, message: str) -> None:
        self.issues.append(Issue(check, str(path), str(subject), message))

    def space(self, layout: str, address: int) -> str | None:
        """The address space of a location on the MCU of its layout: rom, ram,
        io, or None."""
        mcu = self.spaces[self.layouts[layout].mcu]
        for name in ("rom", "ram", "io"):
            start, end = mcu[name]
            if start <= address < end:
                return name
        return None

    def data_kind(self, layout: str, address: int) -> str | None:
        """ram or reg for a RAM or peripheral address, None elsewhere."""
        space = self.space(layout, address)
        return {"ram": "ram", "io": "reg"}.get(space) if space is not None else None

    def is_function(self, layout: str, address: int) -> bool:
        return address in self.functions.get(layout, ())

    def rom_data_kind(self, layout: str, address: int) -> str:
        """tbl for an unregistered ROM datum inside the calibration region of the
        layout's family, const outside it."""
        start, end = self.calibration.get(layout, (0, 0))
        return "tbl" if start <= address < end else "const"

    # Facts -----------------------------------------------------------------

    def symbol(  # noqa: PLR0913, PLR0917
        self,
        layout: str,
        kind: str,
        address: int,
        src: object,
        group: tuple[Any, ...] | None = None,
        props: Mapping[str, Any] | None = None,
        evidence: Iterable[dict[str, Any]] | None = None,
        implicit: bool = False,  # noqa: FBT001, FBT002
        strength: str = "key",
    ) -> SymbolKey:
        key = SymbolKey(layout, kind, address)
        symbol = self.symbols.get(key)
        if symbol is None:
            symbol = self.symbols[key] = Symbol(key)
            self.nodes.setdefault(key, None)
            self._at[(layout, address)].add(key)
        if not implicit:
            symbol.implicit = False
        symbol.sources.add(str(src))
        for name, value in (props or {}).items():
            self._merge(symbol.props, name, value, src, key.key)
        for item in evidence or ():
            if item not in symbol.evidence:
                symbol.evidence.append(item)
            self._untyped(key, item, src)
        if group is not None:
            self.group(group, key, src, strength)
        return key

    def _untyped(self, key: SymbolKey, item: Mapping[str, Any], src: object) -> None:
        """An evidence item mapped from a legacy token without the keys of its
        kind goes to the `untyped` section of the audit under its registry."""
        if "legacy" not in item:
            return
        required, _ = vocab.EVIDENCE_KINDS.get(str(item.get("kind", "")), ((), None))
        absent = [name for name in required if name not in item]
        if absent:
            self.issue(
                "untyped",
                src,
                key.key,
                f"token {item['legacy']} gives {item['kind']} evidence without {', '.join(absent)}",
            )

    def at(self, layout: str, address: int) -> set[SymbolKey]:
        return self._at.get((layout, address), set())

    def index(self, keys: Iterable[SymbolKey]) -> None:
        """Let `at` and `resolve` answer symbols that another model declares,
        as a conversion relates a registry to the model before it."""
        for key in keys:
            self._at[(key.layout, key.address)].add(key)

    def group(
        self,
        group: tuple[Any, ...],
        key: SymbolKey,
        src: object | None = None,
        strength: str = "key",
    ) -> None:
        source = str(src) if src is not None else ";".join(sorted(self.symbols[key].sources))
        if group[0] != key.kind:
            self.issue(
                "schema",
                source,
                key.key,
                f"a {key.kind} symbol cannot join the {group[0]} group {group[1:]}",
            )
            return
        self._anchor(group)
        self._edge(group, key, source, strength)

    def join(
        self,
        left: SymbolKey,
        right: SymbolKey,
        src: object,
        strength: str = "homology",
    ) -> None:
        """Join two symbols of one meaning, as a correspondence row does."""
        if left.kind != right.kind:
            self.issue(
                "schema",
                src,
                right.key,
                f"joins a {right.kind} symbol to the {left.kind} symbol {left.key}",
            )
            return
        self._edge(left, right, str(src), strength)

    def _edge(self, left: NodeKey, right: NodeKey, src: str, strength: str) -> None:
        self.edges.append((STRENGTH_RANK[strength], len(self.edges), left, right, src))

    def name(
        self,
        anchor: NodeKey,
        name: str,
        tier: str,
        src: object,
        rank: int = 0,
    ) -> None:
        """A semantic name of the meaning of an anchor. Names of a better tier
        win, within a tier a lower `rank`, and then the name that sorts first."""
        self._anchor(anchor)
        self.names.append((anchor, name, tier, str(src), rank))

    def props(self, anchor: NodeKey, props: Mapping[str, Any], src: object) -> None:
        """Keys of the meaning of an anchor, a symbol key or a group key."""
        self._anchor(anchor)
        self.meaning_props.append((anchor, dict(props), str(src)))

    def keys(self, key: SymbolKey, props: Mapping[str, Any], src: object) -> None:
        """Keys that a registry states for one symbol. The meaning takes each
        key from its home symbol, or else from the first symbol that states it,
        and a symbol whose value differs keeps it as an override."""
        self.symbol_keys.append((key, dict(props), str(src)))

    def table(self, anchor: NodeKey, name: str, value: object, src: object) -> None:
        """A feature table of a meaning: editor, channel, or diagnostic."""
        self._anchor(anchor)
        self.meaning_tables.append((anchor, name, value, str(src)))

    def link(  # noqa: PLR0913, PLR0917
        self,
        owner: SymbolKey | tuple[Any, ...],
        type_: str,
        to: SymbolKey | Ref,
        src: object,
        props: Mapping[str, Any] | None = None,
        evidence: Iterable[dict[str, Any]] | None = None,
        stated: str = "owner",
        layouts: Iterable[str] | None = None,
    ) -> None:
        """A link from the meaning of `owner`, a symbol key or a group key, to
        the meaning of `to`. `layouts` are the layouts that state it, by
        default the layout of an owning symbol or else the home layout."""
        if not isinstance(owner, SymbolKey):
            self._anchor(owner)
        self.link_facts.append(
            LinkFact(
                owner,
                type_,
                to,
                dict(props or {}),
                list(evidence or ()),
                str(src),
                stated,
                None if layouts is None else frozenset(layouts),
            )
        )

    def status(  # noqa: PLR0913, PLR0917
        self,
        anchor: NodeKey,
        layout: str,
        state: str,
        src: object,
        props: Mapping[str, Any] | None = None,
        evidence: Iterable[dict[str, Any]] | None = None,
        yields: bool = False,  # noqa: FBT001, FBT002
    ) -> None:
        """A status of the meaning of an anchor on a layout. A status that
        `yields` gives way to a symbol of the meaning on that layout."""
        self._anchor(anchor)
        self.status_facts.append(
            (anchor, layout, state, dict(props or {}), list(evidence or ()), str(src), yields)
        )

    def entity(
        self,
        kind: str,
        slug: str,
        src: object,
        props: Mapping[str, Any] | None = None,
        refs: Mapping[str, list[Any]] | None = None,
    ) -> Entity:
        key = (kind, slug)
        entity = self.entities.get(key)
        if entity is None:
            entity = self.entities[key] = Entity(kind, slug)
        entity.sources.add(str(src))
        for name, value in (props or {}).items():
            self._merge(entity.props, name, value, src, f"{slug}/{kind}")
        entity.refs.update(refs or {})
        return entity

    def target(
        self,
        feature: str,
        layout: str,
        src: object,
        status: str | None = None,
        props: Mapping[str, Any] | None = None,
    ) -> Target:
        key = (feature, layout)
        target = self.targets.get(key)
        if target is None:
            target = self.targets[key] = Target(feature, layout)
        target.sources.add(str(src))
        if status is not None:
            if target.status not in (None, status):
                self.issue(
                    "audit",
                    src,
                    f"{feature}@{layout}",
                    f"status {status} disagrees with {target.status}",
                )
            target.status = target.status or status
        for name, value in (props or {}).items():
            current = target.props.get(name)
            if isinstance(value, dict) and (current is None or isinstance(current, dict)):
                # A table of named entries, as `allocations`, takes the entries
                # of every source; an entry that two sources state must agree.
                held = target.props.setdefault(name, {})
                for entry_key, item in value.items():
                    self._merge(held, entry_key, item, src, f"{feature}@{layout} {name}")
                continue
            self._merge(target.props, name, value, src, f"{feature}@{layout}")
        return target

    def _anchor(self, anchor: NodeKey) -> None:
        self.nodes.setdefault(anchor, None)
        if not isinstance(anchor, SymbolKey):
            self.group_kind.setdefault(anchor, str(anchor[0]))

    @staticmethod
    def _merge_prose(props: dict[str, Any], name: str, value: Any) -> None:  # noqa: ANN401
        if name == "note":
            items = props.setdefault("note", [])
            for item in value if isinstance(value, list) else [value]:
                if item not in items:
                    items.append(item)
            return
        current = props.get(name)
        if current is None:
            props[name] = value
        elif current != value:
            items = props.setdefault("note", [])
            if value not in items:
                items.append(value)

    def _merge(  # noqa: PLR0913, PLR0917
        self,
        props: dict[str, Any],
        name: str,
        value: Any,  # noqa: ANN401
        src: object,
        subject: str,
        same: Callable[[Any, Any], bool] | None = None,
    ) -> None:
        """Merge one key; `same` compares a value that differs from the
        current one, as references to the symbols of one meaning compare."""
        if value is None or value in ("", [], ()):
            return
        if name in PROSE:
            self._merge_prose(props, name, value)
            return
        current = props.get(name)
        if current is None:
            props[name] = value
        elif current != value and not (same is not None and same(current, value)):
            self.issue("audit", src, subject, f"{name} = {value!r} disagrees with {current!r}")

    # Resolution ------------------------------------------------------------

    def resolve(
        self,
        layout: str,
        address: int,
        kinds: Iterable[str],
        src: object,
    ) -> SymbolKey | None:
        """The symbol that a dependency on a location names: the registered
        symbol of the first kind in `kinds`, or else an implicit symbol of the
        first kind that the address admits."""
        present = {key.kind for key in self.at(layout, address)}
        for kind in kinds:
            if kind in present:
                return SymbolKey(layout, kind, address)
        if self.is_function(layout, address):
            actual: str | None = "fn"
        elif self.space(layout, address) == "rom":
            actual = self.rom_data_kind(layout, address)
            if actual not in kinds:
                actual = next((kind for kind in kinds if kind in ("tbl", "axis", "const")), actual)
        else:
            actual = self.data_kind(layout, address)
        if actual is None or actual not in kinds:
            return None
        return self.symbol(layout, actual, address, src, implicit=True)

    # Meanings --------------------------------------------------------------

    def _components(self) -> dict[NodeKey, set[NodeKey]]:
        """Apply the joins by strength; refuse a join that would give one
        meaning two symbols of one layout."""
        union = Union()
        held: dict[NodeKey, dict[str, SymbolKey]] = {}
        for node in self.nodes:
            union.add(node)
            held[node] = {node.layout: node} if isinstance(node, SymbolKey) else {}
        seen: set[tuple[NodeKey, NodeKey]] = set()
        for _, _, left, right, src in sorted(self.edges, key=lambda edge: edge[:2]):
            if (left, right) in seen:
                continue
            seen.add((left, right))
            a, b = union.find(left), union.find(right)
            if a == b:
                continue
            clash = sorted(
                layout
                for layout in held[a].keys() & held[b].keys()
                if held[a][layout] != held[b][layout]
            )
            if clash:
                layout = clash[0]
                self.issue(
                    "audit",
                    src,
                    _node(right),
                    f"refused join with {_node(left)}: one meaning would hold "
                    f"{held[a][layout].key} and {held[b][layout].key}",
                )
                continue
            merged = held.pop(a) | held.pop(b)
            union.join(a, b)
            held[union.find(a)] = merged
        components: dict[NodeKey, set[NodeKey]] = defaultdict(set)
        for node in self.nodes:
            components[union.find(node)].add(node)
        return components

    def _build_meanings(
        self,
        components: dict[NodeKey, set[NodeKey]],
    ) -> tuple[dict[NodeKey, Meaning], dict[NodeKey, Meaning]]:
        meanings: dict[NodeKey, Meaning] = {}
        for root, nodes in components.items():
            symbols = sorted(node for node in nodes if isinstance(node, SymbolKey))
            groups = sorted((node for node in nodes if not isinstance(node, SymbolKey)), key=repr)
            kinds = {key.kind for key in symbols} | {self.group_kind[g] for g in groups}
            if len(kinds) != 1:
                self.issue(
                    "schema", "model", repr(root), f"one meaning joins kinds {sorted(kinds)}"
                )
                continue
            meaning = Meaning(kinds.pop(), groups=set(groups))
            meanings[root] = meaning
            for key in symbols:
                symbol = self.symbols[key]
                if key.layout in meaning.symbols:
                    other = meaning.symbols[key.layout]
                    self.issue(
                        "symbols",
                        ";".join(sorted(symbol.sources | other.sources)),
                        key.key,
                        f"one meaning holds {other.key.key} and {key.key}",
                    )
                    continue
                symbol.meaning = meaning
                meaning.symbols[key.layout] = symbol
                meaning.sources |= symbol.sources
        by_node: dict[NodeKey, Meaning] = {}
        for root, meaning in meanings.items():
            for node in components[root]:
                by_node[node] = meaning
        return meanings, by_node

    def _apply_statuses(self, by_node: dict[NodeKey, Meaning]) -> None:
        for anchor, layout, state, props, evidence, src, yields in self.status_facts:
            meaning = by_node.get(anchor)
            if meaning is None:
                continue
            if layout in meaning.symbols:
                if yields:
                    continue
                self.issue(
                    "symbols",
                    src,
                    _subject(meaning),
                    f"status {state} on {layout}, where the meaning has "
                    f"{meaning.symbols[layout].key.key}",
                )
                continue
            status = meaning.statuses.get(layout)
            if status is None:
                meaning.statuses[layout] = Status(layout, state, props, evidence, {src})
            elif status.state != state:
                self.issue(
                    "audit",
                    src,
                    _subject(meaning),
                    f"status {state} on {layout} disagrees with {status.state}",
                )
            else:
                status.sources.add(src)
                status.evidence.extend(item for item in evidence if item not in status.evidence)

    def finish(self) -> Model:
        components = self._components()
        meanings, by_node = self._build_meanings(components)
        model = Model(self.layouts, self.symbols, self.entities, self.targets, self.issues)
        model.config = self.config
        model.stash = self.stash
        model.meanings = list(meanings.values())
        model.files = {name: (by_node.get(group), src) for name, (group, src) in self.files.items()}
        model.file_names = self.file_names
        model.file_evidence = self.file_evidence
        self._semantic_names(by_node, model)
        resolver = Resolver(self, by_node, model)
        self._resolve(resolver)

        def same(left: object, right: object) -> bool:
            return bool(_meant(left, by_node) == _meant(right, by_node))

        for anchor, props, src in self.meaning_props:
            meaning = by_node.get(anchor)
            if meaning is None:
                continue
            meaning.sources.add(src)
            for name, value in props.items():
                self._merge(meaning.props, name, value, src, _subject(meaning), same)
        self._lift(model, same)
        for anchor, name, value, src in self.meaning_tables:
            meaning = by_node.get(anchor)
            if meaning is not None:
                meaning.tables.setdefault(name, []).append(value)
                meaning.sources.add(src)
        self._apply_statuses(by_node)
        self._links(by_node, model, resolver)
        model.by_node = by_node
        return model

    def _resolve(self, resolver: Resolver) -> None:
        """Replace the references that files state in every fact by the symbol
        keys they name."""
        value = resolver.value
        self.meaning_props = [
            (anchor, value(props), src) for anchor, props, src in self.meaning_props
        ]
        self.symbol_keys = [(key, value(props), src) for key, props, src in self.symbol_keys]
        self.meaning_tables = [
            (anchor, name, value(item), src) for anchor, name, item, src in self.meaning_tables
        ]
        self.status_facts = [
            (anchor, layout, state, value(props), value(evidence), src, yields)
            for anchor, layout, state, props, evidence, src, yields in self.status_facts
        ]
        for symbol in self.symbols.values():
            symbol.props = value(symbol.props)
            symbol.evidence = value(symbol.evidence)
        for fact in self.link_facts:
            fact.props = value(fact.props)
            fact.evidence = value(fact.evidence)
        for target in self.targets.values():
            target.props = value(target.props)
        for entity in self.entities.values():
            entity.props = value(entity.props)
            entity.refs = {
                name: [resolver.entity(item) if isinstance(item, Ref) else item for item in items]
                for name, items in entity.refs.items()
            }
            entity.steps = value(entity.steps)

    def _lift(self, model: Model, same: Callable[[Any, Any], bool]) -> None:
        stated: dict[SymbolKey, dict[str, Any]] = defaultdict(dict)
        for key, props, src in self.symbol_keys:
            symbol = self.symbols[key]
            if symbol.meaning is None:
                continue
            symbol.meaning.sources.add(src)
            for name, value in props.items():
                self._merge(stated[key], name, value, src, key.key, same)
        for meaning in model.meanings:
            found = [
                (layout, stated[symbol.key])
                for layout, symbol in sorted(
                    meaning.symbols.items(), key=lambda item: item[0] != meaning.home
                )
                if symbol.key in stated
            ]
            for name in sorted({name for _, keys in found for name in keys}):
                values = [(layout, keys[name]) for layout, keys in found if name in keys]
                current = meaning.props.setdefault(name, values[0][1])
                for layout, value in values:
                    if not same(current, value):
                        meaning.symbols[layout].props[name] = value

    def _semantic_names(self, by_node: dict[NodeKey, Meaning], model: Model) -> None:
        candidates: dict[int, set[tuple[int, int, str, str, str]]] = defaultdict(set)
        for anchor, name, tier, src, rank in self.names:
            meaning = by_node.get(anchor)
            if meaning is not None:
                candidates[id(meaning)].add((TIER_RANK[tier], rank, name, tier, src))
        for meaning in model.meanings:
            found = sorted(candidates.get(id(meaning), ()))
            if not found:
                continue
            _, _, name, tier, _ = found[0]
            meaning.name = name
            meaning.semantic = True
            meaning.tier = tier
            meaning.name_sources = tuple(
                sorted({src for _, _, other, _, src in found if other == name})
            )
            meaning.other_names = sorted(
                {
                    (other, other_tier, src)
                    for _, _, other, other_tier, src in found
                    if other != name
                }
            )

    @staticmethod
    def _merge_link_props(link: Link, fact: LinkFact) -> None:
        for raw_name, value in fact.props.items():
            if raw_name in ("slot", "offset"):
                continue
            if raw_name == "role":
                link.roles.add(str(value))
                continue
            name = (
                f"reverse_{raw_name}"
                if fact.stated == "to" and raw_name in ("relies", "supports")
                else raw_name
            )
            if name == "via":
                merged = link.props.setdefault("via", [])
                merged.extend(item for item in value if item not in merged)
                continue
            current = link.props.get(name)
            if current is None:
                link.props[name] = value
            elif current == value:
                continue
            elif name in ("relies", "reverse_relies"):
                # A level dependency includes the structural one, and a
                # contract or scale dependency names its own property.
                link.props[name] = max(current, value, key=vocab.RELIES.index)
            elif name in ("supports", "reverse_supports"):
                link.props[name] = sorted({*_listed(current), *_listed(value)})
            elif name == "layouts":
                # Each entry of the link states its own layouts.
                link.props[name] = [*current, *(item for item in value if item not in current)]

    def _links(self, by_node: dict[NodeKey, Meaning], model: Model, resolver: Resolver) -> None:
        lifted: dict[tuple[int, str, int, str | None, int | None], Link] = {}
        forms: dict[tuple[int, str, int, str | None, int | None], set[bool]] = {}
        for fact in self.link_facts:
            owner = by_node.get(fact.owner)
            to = resolver.meaning(fact.to) if isinstance(fact.to, Ref) else by_node.get(fact.to)
            if owner is None or to is None:
                continue
            if owner is to:
                model.self_links.append(fact)
                # A base relation can use the owning word as the base of
                # another byte at a nonzero offset. It remains a real link.
                if fact.type != "base":
                    continue
            slot = fact.props.get("slot")
            offset = fact.props.get("offset")
            key = (id(owner), fact.type, id(to), slot, offset)
            link = lifted.get(key)
            if link is None:
                link = lifted[key] = Link(owner, fact.type, to, slot, offset)
                owner.links.append(link)
            link.sources.add(fact.src)
            forms.setdefault(key, set()).add("layouts" in fact.props)
            link.evidence.extend(item for item in fact.evidence if item not in link.evidence)
            if fact.layouts is not None:
                link.stated |= fact.layouts
            elif isinstance(fact.owner, SymbolKey):
                link.stated.add(fact.owner.layout)
            elif owner.home is not None and owner.home:
                link.stated.add(owner.home)
            self._merge_link_props(link, fact)
        model.links = [link for meaning in model.meanings for link in meaning.links]
        # An entry without `layouts` joins a restricted entry of its link into
        # the restricted union; the `links` check notes such a link.
        model.mixed_links = [lifted[key] for key, found in forms.items() if len(found) == 2]
