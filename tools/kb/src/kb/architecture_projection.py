"""The architecture registry view of owned entities and meaning placements.

Entity order preserves the original block voting and display order. Addresses
are projections of references on the home layout, never separate facts.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from copy import deepcopy
from typing import TYPE_CHECKING

from kb import compile as kb_compile
from kb import repo, store
from kb.adapters import architecture
from kb.model import Entity, Model, SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

SUMMARY = (
    "Hitachi SH7058 engine control of the VQ25HR: sensor capture, engine-state "
    "estimation, control calculations, protection, and ATU-II actuator output, "
    "with diagnostic, communication, and platform support lanes."
)
SOURCES = {
    "functions": "defs/registries/JK08A.funcs.csv",
    "variables": "defs/registries/JK08A.vars.csv",
    "findings": "defs/registries/JK08A.findings.csv",
    "maps": "defs/registries/JK08A.maps.csv",
    "axes": "defs/registries/JK08A.axes.csv",
    "presentation": "defs/JK08A.overrides.toml",
}
HEADER = (
    "# Functional architecture of the exact JK08A family.\n"
    "# Generated from architecture entities and meaning placements by kb project.\n"
)


def identifier(reference: str | tuple[str, str]) -> str:
    if isinstance(reference, tuple):
        return reference[1].replace("_", "-")
    return reference.split("/")[0].replace("_", "-")


def address(
    model: Model,
    reference: SymbolKey | str,
    kinds: Sequence[str] = architecture.CHAIN_KINDS,
) -> str:
    """An exact home symbol, with a kind prefix only to resolve ambiguity."""
    if not isinstance(reference, SymbolKey):
        meaning = next((item for item in model.meanings if item.key == reference), None)
        symbol = meaning.symbols.get(architecture.CANONICAL) if meaning else None
    else:
        symbol = model.symbols.get(reference)
    if symbol is None or symbol.layout != architecture.CANONICAL:
        raise KbError(
            f"architecture reference {reference!r} has no {architecture.CANONICAL} symbol", code=3
        )
    present = {
        key.kind
        for key in model.symbols
        if key.layout == symbol.layout and key.address == symbol.address
    }
    first = next((kind for kind in kinds if kind in present), None)
    if first == symbol.kind:
        return f"{symbol.address:08x}"
    prefix = next(
        (prefix for prefix, kind in architecture.PREFIXES.items() if kind == symbol.kind), None
    )
    if prefix is None:
        raise KbError(f"architecture reference {reference!r} cannot select its kind", code=3)
    return f"{prefix}:{symbol.address:08x}"


def _endpoint_members(
    model: Model,
    canonical: str,
) -> tuple[dict[str, dict[str, list[SymbolKey]]], set[str]]:
    endpoints: dict[str, dict[str, list[SymbolKey]]] = {}
    for entity in model.entities.values():
        if entity.kind == "endpoint":
            members = {
                field: [ref for ref in entity.refs.get(field, ()) if ref.layout == canonical]
                for field in ("functions", "registers")
            }
            if any(members.values()):
                endpoints[entity.key] = members
    endpoint_blocks = {
        identifier(ref)
        for entity in model.entities.values()
        if entity.key in endpoints
        for ref in entity.refs.get("block", ())
    }
    return endpoints, endpoint_blocks


def _apply_entity_refs(
    model: Model,
    entity: Entity,
    kind: str,
    row: dict[str, object],
    endpoints: Mapping[str, Mapping[str, list[SymbolKey]]],
) -> None:
    for field, refs in entity.refs.items():
        if field in ("stage", "block"):
            if len(refs) != 1:
                raise KbError(f"{entity.key}: no unique {field}", code=3)
            row[field] = identifier(refs[0])
        elif field == "output":
            if len(refs) != 1:
                raise KbError(f"{entity.key}: no unique output", code=3)
            row[field] = address(model, refs[0])
        else:
            kinds = ("fn",) if field == "functions" else ("reg", "ram")
            selected = endpoints[entity.key][field] if kind == "endpoint" else refs
            row[field] = [address(model, ref, kinds) for ref in selected]


def _chain_steps(model: Model, entity: Entity) -> list[dict[str, object]]:
    return [
        {
            **{
                key: value
                for key, value in step.items()
                if key not in ("from", "to", "via") and value is not None
            },
            "from": address(model, step["from"]),
            "to": address(model, step["to"]),
            **(
                {"via": [address(model, ref, ("fn",)) for ref in step["via"]]}
                if step.get("via")
                else {}
            ),
        }
        for step in entity.steps
    ]


def _entity_row(
    model: Model,
    entity: Entity,
    kind: str,
    endpoints: Mapping[str, Mapping[str, list[SymbolKey]]],
    endpoint_blocks: set[str],
) -> dict[str, object] | None:
    canonical = architecture.CANONICAL
    home = entity.props.get("home", canonical)
    if (kind == "chain" and home != canonical) or (
        kind == "endpoint" and entity.key not in endpoints
    ):
        return None
    row: dict[str, object] = {
        "id": identifier((kind, entity.slug)),
        "name": entity.props.get("title"),
    }
    row.update(
        {
            key: value
            for key, value in entity.props.items()
            if key not in ("title", "home", "order")
            and value is not None
            and (kind != "endpoint" or key != "layouts")
        }
    )
    _apply_entity_refs(model, entity, kind, row, endpoints)
    if kind == "block":
        for field, kinds in architecture.BLOCK_LISTS.items():
            row[field] = sorted(
                {
                    address(model, symbol.key, kinds)
                    for meaning in model.meanings
                    if meaning.props.get("block") == entity.key and meaning.kind in kinds
                    for symbol in [meaning.symbols.get(canonical)]
                    if symbol is not None
                }
            )
        if (
            home != canonical
            and row["id"] not in endpoint_blocks
            and not any(row[field] for field in architecture.BLOCK_LISTS)
        ):
            return None
    if kind == "chain":
        row["step"] = _chain_steps(model, entity)
    return row


def document(model: Model) -> dict[str, object]:
    found: dict[str, object] = {
        "schema_version": architecture.SCHEMA_VERSION,
        "rom": "JK08A",
        "summary": SUMMARY,
        "sources": dict(SOURCES),
    }
    endpoints, endpoint_blocks = _endpoint_members(model, architecture.CANONICAL)
    for kind in ("stage", "block", "endpoint", "chain"):
        entities = sorted(
            (item for item in model.entities.values() if item.kind == kind),
            key=lambda item: (item.props.get("order", 0), item.slug),
        )
        rows = [
            row
            for entity in entities
            if (row := _entity_row(model, entity, kind, endpoints, endpoint_blocks)) is not None
        ]
        found[kind] = rows
    return found


def _render_fields(lines: list[str], item: Mapping[str, object], keys: Sequence[str]) -> None:
    for key in keys:
        if key in item and item[key] is not None:
            lines.extend(store._assignment(key, item[key], store.PLAIN))  # noqa: SLF001


def _render_chain_steps(lines: list[str], steps: object) -> None:
    if not isinstance(steps, (list, tuple)):
        return
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        lines.extend(("", "[[chain.step]]"))
        _render_fields(lines, step, ("from", "to", "effect", "sign", "via", "note", "specs"))
        research = step.get("research")
        if isinstance(research, Mapping):
            lines.extend(("", "[chain.step.research]"))
            _render_fields(lines, research, tuple(key for key, _ in store.RESEARCH.keys))


def render(document: Mapping[str, object]) -> str:
    """Canonical TOML with ordered arrays and explicit empty block lists."""
    lines = [HEADER.rstrip()]
    _render_fields(lines, document, ("schema_version", "rom", "summary"))
    lines.extend(("", "[sources]"))
    sources = document["sources"]
    if isinstance(sources, Mapping):
        _render_fields(lines, sources, tuple(SOURCES))
    keys = {
        "stage": ("id", "name", "lane", "summary"),
        "block": (
            "id",
            "name",
            "stage",
            "summary",
            "specs",
            "generic",
            "functions",
            "maps",
            "signals",
        ),
        "endpoint": (
            "id",
            "name",
            "direction",
            "block",
            "peripheral",
            "summary",
            "registers",
            "functions",
            "specs",
        ),
        "chain": ("id", "name", "summary", "quantity", "output", "specs"),
    }
    for kind, ordered in keys.items():
        items = document.get(kind, ())
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            lines.extend(("", f"[[{kind}]]"))
            _render_fields(lines, item, ordered)
            if kind == "chain":
                _render_chain_steps(lines, item.get("step", ()))
    return "\n".join(lines) + "\n"


def registry(root: Path = repo.ROOT) -> str:
    return render(document(kb_compile.cached(root)))


def _resolve_comparable_ref(
    text: object,
    kinds: Sequence[str],
    at: Mapping[int, set[str]],
) -> tuple[str, str]:
    match = architecture.REFERENCE.fullmatch(text if isinstance(text, str) else "")
    if match is None:
        raise KbError(f"architecture reference {text!r} is invalid", code=3)
    addr = int(match[2], 16)
    kind = (
        architecture.PREFIXES[match[1]]
        if match[1]
        else next((item for item in kinds if item in at.get(addr, ())), None)
    )
    if kind not in kinds or kind not in at.get(addr, ()):
        raise KbError(f"architecture reference {text!r} names no permitted symbol", code=3)
    return kind, f"{addr:08x}"


def _comparable_chain(row: dict[str, object], at: Mapping[int, set[str]]) -> None:
    row["output"] = _resolve_comparable_ref(row["output"], architecture.CHAIN_KINDS, at)
    raw_steps = row.get("step", ())
    steps = raw_steps if isinstance(raw_steps, list) else []
    for step in steps:
        if not isinstance(step, dict):
            continue
        for field in ("via", "specs"):
            step.setdefault(field, [])
        for field in ("from", "to"):
            step[field] = _resolve_comparable_ref(step[field], architecture.CHAIN_KINDS, at)
        raw_via = step["via"]
        via_items = raw_via if isinstance(raw_via, list) else []
        step["via"] = [_resolve_comparable_ref(text, ("fn",), at) for text in via_items]
        if step.get("note") is None:
            step.pop("note", None)


def _comparable_row(kind: str, row: dict[str, object], at: Mapping[int, set[str]]) -> None:
    if kind == "block":
        row.setdefault("generic", False)
        for field, kinds in architecture.BLOCK_LISTS.items():
            raw = row.get(field, [])
            items = raw if isinstance(raw, list) else []
            row[field] = sorted(_resolve_comparable_ref(text, kinds, at) for text in items)
    if kind == "endpoint":
        for field in ("registers", "functions"):
            kinds = ("reg", "ram") if field == "registers" else ("fn",)
            raw = row.get(field, [])
            items = raw if isinstance(raw, list) else []
            row[field] = sorted(_resolve_comparable_ref(text, kinds, at) for text in items)
    row.setdefault("specs", [])
    if kind == "chain":
        _comparable_chain(row, at)


def comparable(document: Mapping[str, object], model: Model) -> dict[str, object]:
    """Nonsemantic ordering and omitted empty lists do not change a view."""
    found: dict[str, object] = deepcopy(dict(document))
    at: dict[int, set[str]] = {}
    for key in model.symbols:
        if key.layout == architecture.CANONICAL:
            at.setdefault(key.address, set()).add(key.kind)
    for kind in ("block", "endpoint", "chain"):
        rows = found.get(kind, ())
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict):
                _comparable_row(kind, row, at)
    return found


def validate_conversion(original: str, generated: str, model: Model) -> None:
    before, after = (comparable(tomllib.loads(text), model) for text in (original, generated))
    if before != after:
        kinds = [
            kind for kind in sorted(set(before) | set(after)) if before.get(kind) != after.get(kind)
        ]
        raise KbError(
            f"{architecture.ARCHITECTURE.as_posix()}: conversion changes "
            f"architecture facts in {kinds}; nothing is written",
            code=3,
        )
