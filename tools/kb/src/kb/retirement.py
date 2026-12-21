"""Inactive owner documents retain names and refuse incoming consumers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import store
from kb.model import Entity, Meaning, Model, SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping


def ledger_withdrawal(
    model: Model,
    subject: Meaning | Entity,
    document: Mapping[str, Any],
    selectors: object,
) -> tuple[str, ...]:
    """Explicitly withdraw all ledger selectors of vanished function entries.

    The inactive owner keeps the selectors as historical data. This permission
    does not remove incoming consumers or retire an entry still present in L0.
    """
    if (
        subject.kind != "fn"
        or not isinstance(subject, Meaning)
        or not subject.symbols
        or not isinstance(selectors, list)
        or not selectors
    ):
        raise KbError(
            "ledger withdrawal requires a function meaning and explicit selectors", code=2
        )
    selected: list[tuple[str, int]] = []
    for item in selectors:
        match = (
            re.fullmatch(r"([a-z][a-z-]*):(0|[1-9][0-9]*)", item) if isinstance(item, str) else None
        )
        if match is None:
            raise KbError("a withdrawn ledger selector is registry:order", code=2)
        selected.append((match[1], int(match[2])))
    markers = document.get("ledger", ())
    if not isinstance(markers, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("registry"), str)
        or type(item.get("order")) is not int
        or item["order"] < 0
        for item in markers
    ):
        raise KbError("ledger withdrawal requires valid owned selectors", code=3)
    held = [(item.get("registry"), item.get("order")) for item in markers]
    if (
        not held
        or len(set(held)) != len(held)
        or len(set(selected)) != len(selected)
        or set(selected) != set(held)
    ):
        raise KbError("ledger withdrawal must name every owned selector exactly once", code=3)
    owners = [source for owner, source in model.files.values() if owner is subject]
    if len(owners) != 1 or not Path(owners[0]).as_posix().startswith("kb/"):
        raise KbError("ledger withdrawal requires one native owner", code=3)
    for symbol in subject.symbols.values():
        entries = model.functions.get(symbol.layout)
        if entries is None or symbol.address in entries:
            raise KbError(
                f"{subject.key}: ledger withdrawal requires absent L0 function entries", code=3
            )
    return tuple(f"{registry}:{order}" for registry, order in selected)


def records(model: Model) -> tuple[tuple[str, str, dict[str, Any], str], ...]:
    return getattr(model, "stash", {}).get("retired", ())


def aliases(kind: str, name: str, document: Mapping[str, Any]) -> set[str]:
    """Semantic, generated and former names retained by an inactive document."""
    _ = kind
    found: set[str] = {name}
    found.update(str(item).split("/", 1)[0] for item in document.get("former", ()))
    for entry in document.get("symbol", ()):
        if entry.get("name"):
            found.add(str(entry["name"]))
        found.update(str(item).split("/", 1)[0] for item in entry.get("former", ()))
    return found


def nodes(model: Model) -> list[dict[str, Any]]:
    """Name-only inactive index; no claim or executable symbol is emitted."""
    found: list[dict[str, Any]] = []
    for kind, name, document, source in records(model):
        references = {f"{name}/{kind}"}
        for entry in document.get("symbol", ()):
            for alias in aliases(kind, name, document):
                references.add(f"{alias}/{kind}/{entry['layout']}-{entry['address']}")
            references.update(entry.get("former", ()))
        found.append(
            {
                "key": f"{name}/{kind}",
                "kind": kind,
                "names": sorted(aliases(kind, name, document)),
                "references": sorted(references),
                "src": [source],
                "producer": "claim",
            }
        )
    return found


def touches(value: object, key: str, symbol_keys: set[SymbolKey]) -> bool:
    if isinstance(value, SymbolKey):
        return value in symbol_keys
    if isinstance(value, dict):
        return any(touches(item, key, symbol_keys) for item in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        if (
            isinstance(value, tuple)
            and len(value) == 2
            and all(isinstance(item, str) for item in value)
            and f"{value[1]}/{value[0]}" == key
        ):
            return True
        return any(touches(item, key, symbol_keys) for item in value)
    return isinstance(value, str) and (value == key or value.startswith(key + "/"))


def _owned_consumers(
    model: Model,
    subject: Meaning | Entity,
    symbols: set[SymbolKey],
) -> set[str]:
    found: set[str] = set()
    if any(not source.startswith("kb/") for source in subject.sources):
        found.add("an unconverted registry still declares this entity")
    for symbol_key in symbols:
        symbol = model.symbols[symbol_key]
        if any(not source.startswith("kb/") for source in symbol.sources):
            found.add("an unconverted registry still declares a symbol")
        if symbol.props.get("curated"):
            found.add("a curated-name projection selects the symbol")
    props = subject.props
    tables = getattr(subject, "tables", {})
    if any(props.get(name) for name in ("editor", "channel", "interp", "catalog")) or tables.get(
        "diagnostic"
    ):
        found.add("a generated consumer selects this entity")
    for owner, source in model.files.values():
        if owner is subject and store.load(model.root, source, model.overlay).get("ledger"):
            found.add("a ledger projection selects this meaning")
    return found


def _entity_consumers(
    model: Model,
    subject: Meaning | Entity,
    key: str,
    symbols: set[SymbolKey],
) -> set[str]:
    found: set[str] = set()
    for entity in model.entities.values():
        references = entity.refs
        if subject.kind == "field" and entity.kind == "feature" and entity.slug == "can_telemetry":
            # The compiler requires every active field automatically. Retirement
            # removes that derived edge; explicit requirements remain in props
            # and target tables and still prevent retirement.
            references = {name: value for name, value in references.items() if name != "requires"}
        if entity is not subject and touches(
            [references, entity.steps, entity.props], key, symbols
        ):
            found.add(f"{entity.key}: incoming designed reference")
    for (feature, layout), target in model.targets.items():
        if f"{feature}/feature" != key and touches(target.props, key, symbols):
            found.add(f"{feature}/feature on {layout}: incoming target reference")
    return found


def consumers(model: Model, subject: Meaning | Entity) -> list[str]:
    """Every structured incoming claim, required binding and generated view."""
    key = subject.key
    symbols = (
        {symbol.key for symbol in subject.symbols.values()}
        if isinstance(subject, Meaning)
        else set()
    )
    found = _owned_consumers(model, subject, symbols)
    for link in model.links:
        if link.owner is not subject and (
            link.to is subject
            or touches(link.props, key, symbols)
            or touches(link.evidence, key, symbols)
        ):
            found.add(f"{link.owner.key}: incoming {link.type} relation")
    for meaning in model.meanings:
        if meaning is subject:
            continue
        values = [
            meaning.props,
            meaning.tables,
            *(symbol.props for symbol in meaning.symbols.values()),
            *(symbol.evidence for symbol in meaning.symbols.values()),
        ]
        if touches(values, key, symbols):
            found.add(f"{meaning.key}: incoming owned reference")
    found.update(_entity_consumers(model, subject, key, symbols))
    return sorted(found)


def preserved(before: Model, after: Model) -> list[str]:
    """An inactive document cannot be removed, rewritten or reactivated."""
    held = {(kind, name): (document, source) for kind, name, document, source in records(after)}
    return [
        f"{source}: inactive owner and its reserved names must remain unchanged"
        for kind, name, document, source in records(before)
        if held.get((kind, name)) != (document, source)
    ]
