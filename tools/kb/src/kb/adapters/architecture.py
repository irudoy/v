"""The JK08A architecture (tools/kb/SPEC.md, section 7.9).

`tools/kb/projections.toml` registers its generated architecture view.

- Each `[[stage]]` gives the `stage` entity of its `id` with `name` as
  `title`, `lane`, `summary`, and its position from 1 as `order`.
- Each `[[block]]` gives the `block` entity of its `id` with underscores for
  hyphens, `name` as `title`, `summary`, `specs`, `generic` where set, `home`
  as the layout of `rom`, and a `stage` reference. `functions` becomes the
  `block` key of each `fn` meaning, `signals` of each `ram` or `reg` meaning,
  and `maps` of each `tbl` or `axis` meaning.
- Each `[[endpoint]]` gives the `endpoint` entity of its `id` with `name` as
  `title`, `direction`, `peripheral`, `summary`, `specs`, and `block`,
  `registers`, and `functions` references.
- Each `[[chain]]` gives the `chain` entity of its `id` with `name` as
  `title`, `summary`, `quantity`, `specs`, `home`, an `output` reference,
  and its steps in order: `from`, `to`, and `via` references with `effect`,
  `sign`, `note`, and `specs`.
- A reference is an address with an optional prefix: `function`, `map`,
  `axis`, `signal`, and `register` name the `fn`, `tbl`, `axis`, `ram`, and
  `reg` symbol of the address, which must exist. Without a prefix, a block or
  endpoint list names a symbol of its kinds, which must exist, and a chain
  names the symbol of the first kind in `fn`, `tbl`, `axis`, `ram`, `reg`,
  `const` at the address, or else an implicit symbol of the kind its address
  admits. `via` names functions.
- The top-level `summary` describes the architecture view and stays with its
  generator; `[sources]` is dropped, since the compiler knows its inputs.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import vocab
from kb.model import SymbolKey

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Builder

ARCHITECTURE = Path("defs/registries/JK08A.architecture.toml")
SCHEMA_VERSION = 1
CANONICAL = "7mfk"
DOCUMENT_KEYS = frozenset(
    {"schema_version", "rom", "summary", "sources", "stage", "block", "endpoint", "chain"}
)
STAGE_KEYS = frozenset({"id", "name", "lane", "summary"})
BLOCK_KEYS = frozenset(
    {"id", "name", "stage", "summary", "specs", "functions", "maps", "signals", "generic"}
)
ENDPOINT_KEYS = frozenset(
    {"id", "name", "direction", "block", "peripheral", "summary", "registers", "functions", "specs"}
)
CHAIN_KEYS = frozenset({"id", "name", "summary", "quantity", "output", "specs", "step"})
STEP_KEYS = frozenset({"from", "to", "effect", "sign", "via", "note", "specs", "research"})
SECTION_KEYS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "stage": (STAGE_KEYS, STAGE_KEYS),
    "block": (BLOCK_KEYS, frozenset({"id", "name", "stage", "summary", "functions"})),
    "endpoint": (
        ENDPOINT_KEYS,
        frozenset({"id", "name", "direction", "block", "peripheral", "summary"}),
    ),
    "chain": (CHAIN_KEYS, CHAIN_KEYS - {"specs"}),
}
REFERENCE = re.compile(r"(?:(function|map|axis|signal|register):)?([0-9a-f]{8})")
PREFIXES = {"function": "fn", "map": "tbl", "axis": "axis", "signal": "ram", "register": "reg"}
CHAIN_KINDS = ("fn", "tbl", "axis", "ram", "reg", "const")
# The kinds of the meanings that each list of a block pins to it.
BLOCK_LISTS = {"functions": ("fn",), "signals": ("ram", "reg"), "maps": ("tbl", "axis")}


@dataclass(frozen=True)
class _RefCtx:
    b: Builder
    src: str
    subject: str


def _as_entries(value: object) -> Sequence[dict[str, object]]:
    if not isinstance(value, list):
        return ()
    return [{str(k): v for k, v in item.items()} for item in value if isinstance(item, dict)]


def _as_strings(value: object) -> Sequence[object]:
    if isinstance(value, list):
        return value
    return ()


def inputs(root: Path) -> list[str]:
    _ = root
    return [ARCHITECTURE.as_posix()]


def slug(identifier: str) -> str:
    return identifier.replace("-", "_")


def declare(b: Builder, root: Path) -> None:
    """The architecture resolves in `relate`, when every symbol is declared."""
    b.stash[__name__] = tomllib.loads((root / ARCHITECTURE).read_text(encoding="utf-8"))


def relate(b: Builder, root: Path) -> None:
    _ = root
    relate_architecture(b, b.stash.get(__name__, {}), ARCHITECTURE.as_posix())


def _relate_stages(b: Builder, document: Mapping[str, object], src: str) -> set[str]:
    stages: set[str] = set()
    for order, item in enumerate(_as_entries(document.get("stage")), start=1):
        if _keys(b, src, "stage", item):
            item_id = str(item["id"])
            stages.add(slug(item_id))
            b.entity(
                "stage",
                slug(item_id),
                src,
                props={
                    "title": item["name"],
                    "lane": item["lane"],
                    "summary": item["summary"],
                    "order": order,
                },
            )
    return stages


def _relate_blocks(
    b: Builder,
    document: Mapping[str, object],
    src: str,
    stages: set[str],
) -> set[str]:
    blocks: set[str] = set()
    for order, item in enumerate(_as_entries(document.get("block")), start=1):
        if not _keys(b, src, "block", item):
            continue
        item_id = str(item["id"])
        name = slug(item_id)
        subject = f"block.{item_id}"
        blocks.add(name)
        refs: dict[str, list[tuple[str, str]]] = {}
        stage_slug = slug(str(item["stage"]))
        if stage_slug in stages:
            refs["stage"] = [("stage", stage_slug)]
        else:
            b.issue("references", src, subject, f"stage {item['stage']!r} is no stage")
        b.entity(
            "block",
            name,
            src,
            props={
                "title": item["name"],
                "summary": item["summary"],
                "specs": item.get("specs"),
                "generic": item.get("generic") or None,
                "home": CANONICAL,
                "order": order,
            },
            refs=refs,
        )
        for field, kinds in BLOCK_LISTS.items():
            for text in _as_strings(item.get(field)):
                key = _listed(_RefCtx(b, src, f"{subject}.{field}"), text, kinds)
                if key is not None:
                    b.props(key, {"block": f"{name}/block"}, src)
    return blocks


def _relate_endpoints(
    b: Builder,
    document: Mapping[str, object],
    src: str,
    blocks: set[str],
) -> None:
    for order, item in enumerate(_as_entries(document.get("endpoint")), start=1):
        if not _keys(b, src, "endpoint", item):
            continue
        item_id = str(item["id"])
        subject = f"endpoint.{item_id}"
        refs: dict[str, list[object]] = {
            field: [
                key
                for text in _as_strings(item.get(field))
                if (key := _listed(_RefCtx(b, src, f"{subject}.{field}"), text, kinds))
            ]
            for field, kinds in (("registers", ("reg", "ram")), ("functions", ("fn",)))
        }
        block_slug = slug(str(item["block"]))
        if block_slug in blocks:
            refs["block"] = [("block", block_slug)]
        else:
            b.issue("references", src, subject, f"block {item['block']!r} is no block")
        b.entity(
            "endpoint",
            slug(item_id),
            src,
            props={
                "title": item["name"],
                "direction": item["direction"],
                "peripheral": item["peripheral"],
                "summary": item["summary"],
                "specs": item.get("specs"),
                "order": order,
            },
            refs={name: keys for name, keys in refs.items() if keys},
        )


def relate_architecture(b: Builder, document: Mapping[str, object], src: str) -> None:
    if document.get("schema_version") != SCHEMA_VERSION:
        b.issue(
            "schema",
            src,
            "schema_version",
            f"schema_version {document.get('schema_version')!r}; the adapter reads "
            f"{SCHEMA_VERSION}",
        )
        return
    for name in sorted(set(document) - DOCUMENT_KEYS):
        b.issue("schema", src, name, "unknown key")
    if document.get("rom") not in b.layouts[CANONICAL].images:
        b.issue("schema", src, "rom", f"{document.get('rom')!r} is no image of {CANONICAL}")
        return
    stages = _relate_stages(b, document, src)
    blocks = _relate_blocks(b, document, src, stages)
    _relate_endpoints(b, document, src, blocks)
    for order, item in enumerate(_as_entries(document.get("chain")), start=1):
        if _keys(b, src, "chain", item):
            _chain(b, src, item, order)


def _keys(b: Builder, src: str, kind: str, item: Mapping[str, object]) -> bool:
    known, required = SECTION_KEYS[kind]
    subject = f"{kind}.{item.get('id', '?')}"
    unknown, missing = sorted(set(item) - known), sorted(required - set(item))
    if unknown or missing:
        b.issue("schema", src, subject, f"missing {missing}; unknown {unknown}")
        return False
    if (kind, slug(str(item["id"]))) in b.entities:
        b.issue("schema", src, subject, f"a second {kind} of the id")
        return False
    return True


def _chain(b: Builder, src: str, item: Mapping[str, object], order: int = 1) -> None:
    item_id = str(item["id"])
    name = slug(item_id)
    subject = f"chain.{item_id}"
    output = _reference(_RefCtx(b, src, f"{subject}.output"), item["output"], CHAIN_KINDS)
    entity = b.entity(
        "chain",
        name,
        src,
        props={
            "title": item["name"],
            "summary": item["summary"],
            "quantity": item["quantity"],
            "specs": item.get("specs"),
            "home": CANONICAL,
            "order": order,
        },
        refs={"output": [output]} if output else None,
    )
    for step_order, step in enumerate(_as_entries(item.get("step")), start=1):
        where = f"{subject}.step.{step_order}"
        unknown = sorted(set(step) - STEP_KEYS)
        missing = sorted({"from", "to", "effect", "sign"} - set(step))
        if unknown or missing:
            b.issue("schema", src, where, f"missing {missing}; unknown {unknown}")
            continue
        for field, allowed in (("effect", vocab.STEP_EFFECTS), ("sign", vocab.STEP_SIGNS)):
            if step[field] not in allowed:
                b.issue("schema", src, where, f"{field} {step[field]!r}")
        ends = [
            _reference(_RefCtx(b, src, f"{where}.{field}"), step[field], CHAIN_KINDS)
            for field in ("from", "to")
        ]
        via = [
            _reference(_RefCtx(b, src, f"{where}.via"), text, ("fn",))
            for text in _as_strings(step.get("via"))
        ]
        if None in ends or None in via:
            continue
        entity.steps.append(
            {
                "from": ends[0],
                "to": ends[1],
                "effect": step["effect"],
                "sign": step["sign"],
                "via": via,
                "note": step.get("note"),
                "specs": step.get("specs"),
            }
        )
        if "research" in step:
            entity.steps[-1]["research"] = step["research"]


def _parse(ctx: _RefCtx, text: object) -> tuple[str | None, int | None]:
    match = REFERENCE.fullmatch(text if isinstance(text, str) else "")
    if match is None:
        ctx.b.issue("schema", ctx.src, ctx.subject, f"reference {text!r}")
        return None, None
    prefix = match.group(1)
    return prefix if isinstance(prefix, str) else None, int(match.group(2), 16)


def _prefixed(
    ctx: _RefCtx,
    text: object,
    prefix: str,
    address: int,
    kinds: Sequence[str],
) -> SymbolKey | None:
    kind = PREFIXES[prefix]
    if kind not in kinds:
        ctx.b.issue(
            "references",
            ctx.src,
            ctx.subject,
            f"{text} names a {kind}; the list holds {'/'.join(kinds)}",
        )
        return None
    if SymbolKey(CANONICAL, kind, address) not in ctx.b.at(CANONICAL, address):
        ctx.b.issue(
            "references",
            ctx.src,
            ctx.subject,
            f"no {kind} symbol of {CANONICAL} at {address:08x}",
        )
        return None
    return ctx.b.symbol(CANONICAL, kind, address, ctx.src)


def _listed(ctx: _RefCtx, text: object, kinds: Sequence[str]) -> SymbolKey | None:
    """The declared symbol that an entry of a block or endpoint list names."""
    prefix, address = _parse(ctx, text)
    if address is None:
        return None
    if prefix is not None:
        return _prefixed(ctx, text, prefix, address, kinds)
    present = {key.kind for key in ctx.b.at(CANONICAL, address)}
    kind = next((kind for kind in kinds if kind in present), None)
    if kind is None:
        ctx.b.issue(
            "references",
            ctx.src,
            ctx.subject,
            f"no {' or '.join(kinds)} symbol of {CANONICAL} at {address:08x}",
        )
        return None
    return ctx.b.symbol(CANONICAL, kind, address, ctx.src)


def _reference(ctx: _RefCtx, text: object, kinds: Sequence[str]) -> SymbolKey | None:
    """The symbol that a chain names, implicit where no registry declares it."""
    prefix, address = _parse(ctx, text)
    if address is None:
        return None
    if prefix is not None:
        return _prefixed(ctx, text, prefix, address, kinds)
    key = ctx.b.resolve(CANONICAL, address, kinds, ctx.src)
    if key is None:
        ctx.b.issue(
            "references",
            ctx.src,
            ctx.subject,
            f"{address:08x} admits no {'/'.join(kinds)} symbol of {CANONICAL}",
        )
        return None
    return key
