"""Model-to-graph row builders for `kb.graph`."""

from __future__ import annotations

import tomllib
from collections import defaultdict
from typing import TYPE_CHECKING, TypedDict, cast

from kb import repo
from kb.model import SymbolKey
from kb.values import properties

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from kb.model import Entity, Meaning, Model, Symbol


class ClaimRows(TypedDict):
    meanings: list[dict[str, object]]
    symbols: list[dict[str, object]]
    has: list[dict[str, str]]
    links: dict[str, list[dict[str, object]]]
    symbol_links: dict[str, list[dict[str, object]]]
    statuses: list[dict[str, object]]
    cites: dict[tuple[str, str], list[dict[str, object]]]
    entities: list[dict[str, object]]
    steps: list[dict[str, object]]
    entity_links: dict[tuple[str, str, str], list[dict[str, object]]]
    targets: list[dict[str, object]]
    analogs: list[dict[str, object]]


STORE_MODES = ("store", "update", "write", "read_write")
LOAD_MODES = ("load", "update", "read", "read_write", "literal", "data", "param", "copy")
L0_VERIFIED = {"WRITER": STORE_MODES, "READER": LOAD_MODES}

# Relationships of designed entities: the reference key that states each, and
# the label of the node it reaches.
# A reference key whose relationships reach both labels lists them.
ENTITY_LINKS: dict[str, tuple[str, str | tuple[str, ...]]] = {
    "observes": ("OBSERVES", "Meaning"),
    "source": ("CARRIES", "Meaning"),
    "signal": ("SERVES", "Entity"),
    "stage": ("STAGE", "Entity"),
    "block": ("BLOCK", "Entity"),
    "registers": ("REGISTER", "Meaning"),
    "functions": ("FUNCTION", "Meaning"),
    "output": ("OUTPUT", "Meaning"),
    "requires": ("REQUIRES", ("Meaning", "Entity")),
}
# The relationships of a chain step to the meanings of its keys.
STEP_LINKS = (("from", "FROM"), ("to", "TO"), ("via", "THROUGH"))


def _props(mapping: Mapping[str, object]) -> dict[str, object]:
    return {str(key): cast("object", value) for key, value in properties(mapping).items()}


def _families(root: Path) -> dict[str, dict[str, object]]:
    document = tomllib.loads((root / repo.HOMOLOGY).read_text(encoding="utf-8"))
    raw = document["family"]
    if not isinstance(raw, dict):
        return {}
    return {
        str(family): {str(k): v for k, v in row.items()}
        for family, row in raw.items()
        if isinstance(row, dict)
    }


def structure_rows(
    model: Model,
    root: Path = repo.ROOT,
) -> tuple[dict[str, list[dict[str, object]]], list[tuple[str, str, str, str]]]:
    """Family, Layout, and Image nodes with their IN relationships."""
    families = _families(root)
    catalog = repo.images(root)
    homology = repo.HOMOLOGY.as_posix()
    nodes: dict[str, list[dict[str, object]]] = {"Family": [], "Layout": [], "Image": []}
    links: list[tuple[str, str, str, str]] = []
    for family in sorted({layout.family for layout in model.layouts.values()}):
        row = families[family]
        nodes["Family"].append(
            {
                "key": family,
                "kind": row["kind"],
                "mcu": row["mcu"],
                "producer": "claim",
                "src": homology,
            }
        )
    for layout in model.layouts.values():
        has_l0 = repo.has_l0(layout)
        if has_l0:
            manifest = root / repo.L0 / layout.id / "manifest.toml"
            l0_hash = repo.sha256_file(manifest)
        else:
            l0_hash = ""
        nodes["Layout"].append(
            {
                "key": layout.id,
                "family": layout.family,
                "l0": l0_hash,
                "has_l0": has_l0,
                "producer": "claim",
                "src": homology,
            }
        )
        links.append(("Layout", layout.id, "Family", layout.family))
        links.extend(("Image", image, "Layout", layout.id) for image in layout.images)
    for image in sorted(catalog.values(), key=lambda item: item.rom):
        nodes["Image"].append(
            {
                "key": image.rom,
                "sha256": image.sha256,
                "producer": "claim",
                "src": repo.CATALOG.as_posix(),
            }
        )
    return nodes, links


def _src(sources: Iterable[str]) -> list[str]:
    return sorted(sources) or ["model"]


def _referenced(model: Model, item: object) -> object:
    """A value with each symbol key replaced by the key of its meaning."""
    if isinstance(item, SymbolKey):
        meaning = model.meaning_of(item)
        return meaning.key if meaning is not None and meaning.name not in (None, "") else item.key
    if isinstance(item, dict):
        return {key: _referenced(model, entry) for key, entry in item.items()}
    if isinstance(item, (list, tuple)):
        return [_referenced(model, entry) for entry in item]
    return item


def meaning_node(model: Model, meaning: Meaning) -> dict[str, object]:
    """The Meaning node; `former` holds the names that other registries give the
    meaning, which its conversion records as former names, and a reference in a
    key names the meaning of its symbol."""
    ref_props = _referenced(model, meaning.props)
    props: dict[str, object] = {
        **({str(k): v for k, v in ref_props.items()} if isinstance(ref_props, dict) else {}),
        **meaning.tables,
    }
    for reserved in ("key", "kind", "name", "former", "producer", "src"):
        props.pop(reserved, None)
    return _props(
        {
            **props,
            "key": meaning.key,
            "kind": meaning.kind,
            "name": meaning.name,
            "semantic": meaning.semantic,
            "tier": meaning.tier,
            "home": meaning.home,
            "former": sorted({name for name, _, _ in meaning.other_names}),
            "producer": "claim",
            "src": _src(meaning.sources),
        }
    )


def symbol_node(model: Model, symbol: Symbol) -> dict[str, object]:
    """The Symbol node; `name` is the name of its full reference, the semantic
    name of its meaning or its generated name, and a generated name that a
    semantic name supersedes joins `former`."""
    ref_props = _referenced(model, symbol.props)
    props: dict[str, object] = (
        {str(k): v for k, v in ref_props.items()} if isinstance(ref_props, dict) else {}
    )
    for reserved in ("key", "kind", "name", "layout", "address", "producer", "src"):
        props.pop(reserved, None)
    former = list(symbol.former)
    if symbol.generated not in (None, "") and symbol.generated != symbol.name:
        former.append(symbol.generated)
    return _props(
        {
            **props,
            "key": symbol.key.key,
            "kind": symbol.kind,
            "layout": symbol.layout,
            "address": symbol.address,
            "name": symbol.name,
            "generated": symbol.generated,
            "implicit": symbol.implicit,
            "former": former,
            "evidence": symbol.evidence,
            "producer": "claim",
            "src": _src(symbol.sources),
        }
    )


def entity_node(entity: Entity) -> dict[str, object]:
    props = dict(entity.props)
    for reserved in ("key", "kind", "slug", "producer", "src"):
        props.pop(reserved, None)
    return _props(
        {
            **props,
            "key": entity.key,
            "kind": entity.kind,
            "slug": entity.slug,
            "producer": "claim",
            "src": _src(entity.sources),
        }
    )


def _family_of(model: Model) -> dict[str, str]:
    return {layout.id: layout.family for layout in model.layouts.values()}


def _named_keys(model: Model, refs: Iterable[object]) -> list[str]:
    """The keys of the named meanings of symbol keys, in their order, once each."""
    found: list[str] = []
    for ref in refs:
        meaning = model.meaning_of(ref)
        if meaning is not None and meaning.name not in (None, "") and meaning.key not in found:
            found.append(meaning.key)
    return found


def _collect_meaning_rows(
    model: Model,
    entity_links: defaultdict[tuple[str, str, str], list[dict[str, object]]],
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, str]],
    list[dict[str, object]],
    list[dict[str, object]],
    dict[tuple[str, str], list[dict[str, object]]],
]:
    meanings: list[dict[str, object]] = []
    symbols: list[dict[str, object]] = []
    has: list[dict[str, str]] = []
    statuses: list[dict[str, object]] = []
    analogs: list[dict[str, object]] = []
    cites: defaultdict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for meaning in model.meanings:
        if meaning.name in (None, ""):
            continue
        meanings.append(meaning_node(model, meaning))
        analogs.extend(
            {
                "from": meaning.key,
                "to": item["to"],
                "props": {
                    "note": item["note"],
                    "producer": "claim",
                    "src": _src(meaning.sources),
                },
            }
            for item in meaning.tables.get("analog", ())
        )
        block = meaning.props.get("block")
        if block:
            entity_links[("BLOCK", "Meaning", "Entity")].append(
                {
                    "from": meaning.key,
                    "to": block,
                    "props": {"producer": "claim", "src": _src(meaning.sources)},
                }
            )
        for _, symbol in sorted(meaning.symbols.items()):
            symbols.append(symbol_node(model, symbol))
            has.append({"from": meaning.key, "to": symbol.key.key})
            cites[("Symbol", "Symbol")].extend(
                {
                    "from": symbol.key.key,
                    "to": item["to"].key,
                    "props": properties(
                        {
                            "kind": item["kind"],
                            "supports": item.get("supports"),
                            "relies": item.get("relies"),
                            "producer": "claim",
                            "src": _src(symbol.sources),
                        }
                    ),
                }
                for item in symbol.evidence
                if isinstance(item.get("to"), SymbolKey)
            )
        for binding in meaning.tables.get("diagnostic", ()):
            cites[("Meaning", "Symbol")].extend(
                {
                    "from": meaning.key,
                    "to": item["to"].key,
                    "props": properties(
                        {
                            "kind": item["kind"],
                            "supports": item.get("supports"),
                            "relies": item.get("relies"),
                            "binding": binding.get("id"),
                            "producer": "claim",
                            "src": _src(meaning.sources),
                        }
                    ),
                }
                for item in binding.get("evidence", ())
                if isinstance(item.get("to"), SymbolKey)
            )
        statuses.extend(
            {
                "from": meaning.key,
                "to": layout,
                "props": properties(
                    {
                        **status.props,
                        "state": status.state,
                        "evidence": status.evidence,
                        "producer": "claim",
                        "src": _src(status.sources),
                    }
                ),
            }
            for layout, status in sorted(meaning.statuses.items())
        )
    by_key = {meaning.key: meaning for meaning in model.meanings if meaning.name not in (None, "")}
    statuses.extend(
        {
            "from": key,
            "to": layout,
            "props": {
                "state": "unknown",
                "required": sorted(requirements),
                "producer": "derived",
                "src": "required-meanings",
            },
        }
        for (key, layout), requirements in sorted(model.required().items())
        if layout not in by_key[key].statuses
    )
    return meanings, symbols, has, statuses, analogs, dict(cites)


def _collect_link_rows(
    model: Model,
) -> tuple[dict[str, list[dict[str, object]]], dict[str, list[dict[str, object]]]]:
    family = _family_of(model)
    links: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
    symbol_links: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
    for link in model.links:
        if link.owner.name in (None, "") or link.to.name in (None, ""):
            continue
        kind = link.type.upper()
        links[kind].append(
            {
                "from": link.owner.key,
                "to": link.to.key,
                "props": properties(
                    {
                        **link.props,
                        "slot": link.slot,
                        "offset": link.offset,
                        "role": link.roles,
                        "evidence": link.evidence,
                        "stated": link.stated,
                        "producer": "claim",
                        "src": _src(link.sources),
                    }
                ),
            }
        )
        allowed = link.props.get("layouts")
        for layout in sorted(set(link.owner.symbols) & set(link.to.symbols)):
            if allowed and layout not in allowed:
                continue
            siblings = {other for other in link.stated if family[other] == family[layout]}
            symbol_links[kind].append(
                {
                    "from": link.owner.symbols[layout].key.key,
                    "to": link.to.symbols[layout].key.key,
                    "props": properties(
                        {
                            "layout": layout,
                            "role": link.roles,
                            "slot": link.slot,
                            "offset": link.offset,
                            "verified": kind not in L0_VERIFIED and bool(siblings),
                            "producer": "derived",
                            "src": "links",
                        }
                    ),
                }
            )
    return dict(links), dict(symbol_links)


def _collect_entity_and_step_rows(
    model: Model,
    entity_links: defaultdict[tuple[str, str, str], list[dict[str, object]]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    entities: list[dict[str, object]] = []
    steps: list[dict[str, object]] = []
    for _, entity in sorted(model.entities.items()):
        entities.append(entity_node(entity))
        claim: dict[str, object] = {"producer": "claim", "src": _src(entity.sources)}
        for name, (kind, labels) in ENTITY_LINKS.items():
            refs = entity.refs.get(name, ())
            for label in (labels,) if isinstance(labels, str) else labels:
                # An entity reference is a (kind, slug) tuple; any other
                # reference is a symbol key of a meaning.
                if label == "Meaning":
                    keys = sorted(
                        _named_keys(model, [ref for ref in refs if not isinstance(ref, tuple)])
                    )
                else:
                    keys = sorted(
                        model.entities[ref].key
                        for ref in refs
                        if isinstance(ref, tuple) and ref in model.entities
                    )
                entity_links[(kind, "Entity", label)].extend(
                    {"from": entity.key, "to": key, "props": claim} for key in keys
                )
        _append_step_rows(model, entity, claim, steps, entity_links)
    return entities, steps


def _append_step_rows(
    model: Model,
    entity: Entity,
    claim: dict[str, object],
    steps: list[dict[str, object]],
    entity_links: defaultdict[tuple[str, str, str], list[dict[str, object]]],
) -> None:
    for order, step in enumerate(entity.steps, start=1):
        key = f"{entity.slug}#{order}"
        step_node = properties(
            {
                "key": key,
                "effect": step["effect"],
                "sign": step["sign"],
                "note": step.get("note"),
                "specs": step.get("specs"),
                **claim,
            }
        )
        if "research" in step:
            step_node.update(properties({"research": step["research"]}))
        steps.append(step_node)
        entity_links[("STEP", "Entity", "Step")].append(
            {"from": entity.key, "to": key, "props": {"order": order, **claim}}
        )
        for name, kind in STEP_LINKS:
            refs = step[name] if isinstance(step[name], list) else [step[name]]
            for index, reference in enumerate(refs, start=1):
                meaning = model.meaning_of(reference)
                if meaning is not None and meaning.name not in (None, ""):
                    entity_links[(kind, "Step", "Meaning")].append(
                        {
                            "from": key,
                            "to": meaning.key,
                            "props": {**claim, **({"order": index} if name == "via" else {})},
                        }
                    )


def _collect_target_rows(
    model: Model,
    entity_links: defaultdict[tuple[str, str, str], list[dict[str, object]]],
) -> list[dict[str, object]]:
    targets: list[dict[str, object]] = []
    required: defaultdict[tuple[str, str], tuple[set[str], set[str]]] = defaultdict(
        lambda: (set(), set())
    )
    for (feature, layout), target in sorted(model.targets.items()):
        props = {key: value for key, value in target.props.items() if key != "requires"}
        ref_props = _referenced(model, props)
        targets.append(
            {
                "from": f"{feature}/feature",
                "to": layout,
                "props": properties(
                    {
                        **(ref_props if isinstance(ref_props, dict) else {}),
                        "status": target.status,
                        "producer": "claim",
                        "src": _src(target.sources),
                    }
                ),
            }
        )
        for key in _named_keys(model, target.needs()):
            layouts, sources = required[(feature, key)]
            layouts.add(layout)
            sources.update(target.sources)
    # The meanings that the targets of a feature require: REQUIRES with the
    # layouts of those targets.
    for (feature, key), (layouts, sources) in sorted(required.items()):
        entity_links[("REQUIRES", "Entity", "Meaning")].append(
            {
                "from": f"{feature}/feature",
                "to": key,
                "props": {"layouts": sorted(layouts), "producer": "claim", "src": _src(sources)},
            }
        )
    return targets


def claim_rows(model: Model) -> ClaimRows:
    """Meaning, Symbol, Entity, and Step nodes, HAS, the links between meanings
    and their materialization between symbols, statuses, citations, the
    relationships of designed entities, of chain steps, and of blocks to their
    meanings, and the targets of features."""
    entity_links: defaultdict[tuple[str, str, str], list[dict[str, object]]] = defaultdict(list)
    meanings, symbols, has, statuses, analogs, cites = _collect_meaning_rows(model, entity_links)
    links, symbol_links = _collect_link_rows(model)
    entities, steps = _collect_entity_and_step_rows(model, entity_links)
    targets = _collect_target_rows(model, entity_links)
    return {
        "meanings": meanings,
        "symbols": symbols,
        "has": has,
        "links": links,
        "symbol_links": symbol_links,
        "statuses": statuses,
        "cites": cites,
        "entities": entities,
        "steps": steps,
        "entity_links": dict(entity_links),
        "targets": targets,
        "analogs": analogs,
    }


def at_rows(model: Model) -> dict[str, list[dict[str, str]]]:
    rows: dict[str, list[dict[str, str]]] = {"Function": [], "Location": []}
    for key in model.symbols:
        if not repo.has_l0(model.layouts.get(key.layout)):
            continue
        symbol = model.symbols[key]
        if symbol.meaning is None or symbol.meaning.name in (None, ""):
            continue
        label = "Function" if key.kind == "fn" else "Location"
        rows[label].append({"from": key.key, "to": key.location})
    return rows
