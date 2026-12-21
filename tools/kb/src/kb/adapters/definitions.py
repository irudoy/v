"""Definition projections and their address correspondences
(tools/kb/SPEC.md, sections 7.9 and 14).

`tools/kb/projections.toml` registers the generated definition registries.

The registries state:

- Each `[projection.<ROM>]` of `defs/definition-projections.toml` gives the
  entry of its image in `images` of the `definitions` target of the image's
  layout: the source image, both digests, the checksum and feature switches,
  the switch addresses of `[projection.<ROM>.switch]`, its `comment` as a
  `note` of one paragraph, and its `evidence` as `basis`. The digests must
  equal the image catalog, and `addresses` must name the address file of the
  layout.
- Each row of the address file that a projection names gives the symbol of
  its entity on the image's layout: `Map` a `tbl` and `Axis` an `axis`
  symbol, so an address that is both a table and an axis operand gives one of
  each. The meaning of the `7mfk` symbol at `source` enters `requires` of the
  target. A `homologous` row joins the symbol to that meaning with homology
  evidence of the kind that `function_kinds` names; a `reviewed-target` row
  joins an anchor with `l0` evidence; an `unsupported` row gives the status
  that `function_kinds` names, except that `stock-inert-path` joins the
  homologous surface that its evidence names, which `omitted` of the target
  lists. A `variant` enters `variants` of the target.

From their conversion the registries are projections of the files:

- The address file `defs/registries/<source>-<LAYOUT>.definition-addresses.csv` of the
  `definitions` target of a layout has a row for each meaning that the
  target requires. The row item of a symbol is its first evidence item that
  is homology evidence toward the `7mfk` symbol of its meaning or `l0`
  identity evidence on its own layout. A symbol that `omitted` lists gives an
  `unsupported` row with the reason as `function_kinds`; another symbol a
  `homologous` or `reviewed-target` row with the kind of its row item as
  `function_kinds`, the instructions that touch its storage
  (`kb.match.touching`) as `sites`, and its variant; a status an
  `unsupported` row with its state. `evidence` is the note of the row item
  or of the status. Rows follow the order of entity, source, variant, and
  target.
- `defs/definition-projections.toml` has `[projection.<ROM>]` for each image
  of a `definitions` target in the order of the ROM keys, with the address
  file of its layout, its note wrapped greedily within 79 columns as
  `comment`, and its switch addresses by the `order` of the switches of the
  feature.
"""

from __future__ import annotations

import csv
import io
import re
import textwrap
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import match, repo
from kb.model import SymbolKey
from kb.repo import KbError
from kb.values import hexed

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kb.model import Builder, Model, Symbol, Target

PROJECTIONS = Path("defs/definition-projections.toml")
DEFS = Path("defs")
ADDRESSES = "registries/JK08A-*.definition-addresses.csv"
SCHEMA_VERSION = 3
CANONICAL = "7mfk"
FEATURE = "definitions"
KINDS = {"Map": "tbl", "Axis": "axis"}
ENTITIES = {kind: entity for entity, kind in KINDS.items()}
HOMOLOGOUS = "homologous"
REVIEWED = "reviewed-target"
UNSUPPORTED = "unsupported"
# The evidence kinds of a homologous row (kb.match.typed), and the states of
# the status of an unsupported row.
HOMOLOGY_KINDS = (*match.TYPED, "l0")
STATES = ("absent", "unresolved")
INERT = "stock-inert-path"
SURFACE = re.compile(r"\bhomologous surface ([0-9a-f]{8})\b")
IMAGE_KEYS = (
    "source",
    "source_sha256",
    "target_sha256",
    "checksum",
    "map_switching",
    "rolling_launch",
)
PROJECTION_KEYS = frozenset({*IMAGE_KEYS, "addresses", "comment", "evidence", "switch"})
FIELDS = ("entity", "source", "target", "variant", "status", "sites", "function_kinds", "evidence")
# The columns within which a projection comment wraps its note.
COMMENT_WIDTH = 79


@dataclass(frozen=True)
class _RowCtx:
    b: Builder
    path: str
    where: str
    subject: str
    layout: str
    kind: str
    origin: SymbolKey


def inputs(root: Path) -> list[str]:
    return [PROJECTIONS.as_posix()] + [
        path.relative_to(root).as_posix() for path in sorted((root / DEFS).glob(ADDRESSES))
    ]


def address_file(source: str, layout: str) -> str:
    """The name of the address file of a layout whose definitions relocate
    the image `source`."""
    return f"registries/{source}-{layout.upper()}.definition-addresses.csv"


def declare(b: Builder, root: Path) -> None:
    src = PROJECTIONS.as_posix()
    document = tomllib.loads((root / PROJECTIONS).read_text(encoding="utf-8"))
    layout_of = {rom: layout.id for layout in b.layouts.values() for rom in layout.images}
    catalog = repo.images(root)
    images: dict[str, dict[str, dict[str, object]]] = {}
    files: dict[str, str] = {}
    for rom, projection in sorted(document.get("projection", {}).items()):
        subject = f"projection.{rom}"
        layout = layout_of.get(rom)
        if layout is None:
            b.issue("schema", src, subject, "no layout holds the image")
            continue
        for key in sorted(set(projection) - PROJECTION_KEYS):
            b.issue("schema", src, subject, f"unknown key {key}")
        source_rom = projection.get("source")
        if layout_of.get(source_rom) != CANONICAL:
            b.issue(
                "schema",
                src,
                subject,
                f"source {source_rom!r} is no image of {CANONICAL}",
            )
        for key, image in (("source_sha256", source_rom), ("target_sha256", rom)):
            known = catalog.get(image)
            if known is None or projection.get(key) != known.sha256:
                b.issue("audit", src, subject, f"{key} disagrees with the image catalog")
        derived = address_file(str(source_rom), layout)
        if projection.get("addresses") != derived:
            b.issue(
                "schema",
                src,
                subject,
                f"addresses {projection.get('addresses')!r} is "
                f"not the address file {derived} of {layout}",
            )
            continue
        path = (DEFS / derived).as_posix()
        files[path] = layout
        entry: dict[str, object] = {key: projection[key] for key in IMAGE_KEYS if key in projection}
        entry["switch"] = hexed(dict(projection.get("switch", {})))
        entry["note"] = " ".join(projection.get("comment", "").split())
        entry["basis"] = projection.get("evidence")
        images.setdefault(layout, {})[rom] = entry
    for layout in sorted(images):
        paths = sorted(path for path, owner in files.items() if owner == layout)
        found: dict[str, list[object]] = {"requires": [], "variants": [], "omitted": []}
        for path in paths:
            _declare_rows(b, root, path, layout, found)
        b.entity("feature", FEATURE, src)
        target = b.target(
            FEATURE, layout, src, status="supported", props={"images": images[layout], **found}
        )
        target.sources.update(paths)


def _declare_unsupported_row(
    ctx: _RowCtx,
    row: Mapping[str, str],
    found: dict[str, list[object]],
) -> None:
    text, stated = row["evidence"], row["function_kinds"]
    if stated == INERT:
        surface = SURFACE.search(text)
        if surface is None:
            ctx.b.issue(
                "schema", ctx.where, ctx.subject, "the evidence names no homologous surface"
            )
            return
        symbol = ctx.b.symbol(
            ctx.layout,
            ctx.kind,
            int(surface.group(1), 16),
            ctx.path,
            evidence=[
                {
                    "kind": "l0",
                    "supports": "homology",
                    "to": ctx.origin,
                    "note": text,
                    "legacy": INERT,
                }
            ],
        )
        ctx.b.join(ctx.origin, symbol, ctx.where)
        found["omitted"].append({"symbol": symbol, "reason": INERT})
    elif stated in STATES:
        ctx.b.status(
            ctx.origin,
            ctx.layout,
            stated,
            ctx.path,
            props={"note": text},
            evidence=[
                {
                    "kind": "registry",
                    "supports": "identity",
                    "path": ctx.path,
                    "key": ctx.subject,
                    "note": text,
                }
            ],
        )
    else:
        ctx.b.issue("schema", ctx.where, ctx.subject, f"unknown state {stated}")


def _declare_supported_row(
    ctx: _RowCtx,
    row: Mapping[str, str],
    found: dict[str, list[object]],
) -> None:
    status, text, stated = row["status"], row["evidence"], row["function_kinds"]
    if not row["target"]:
        ctx.b.issue("schema", ctx.where, ctx.subject, f"a {status} row without target")
        return
    if status == HOMOLOGOUS:
        if stated not in HOMOLOGY_KINDS:
            ctx.b.issue("schema", ctx.where, ctx.subject, f"a homologous row of the kind {stated}")
            return
        evidence: list[dict[str, object]] = [
            {
                "kind": stated,
                "supports": "homology",
                "to": ctx.origin,
                "note": text,
                "legacy": f"{status}:{stated}",
            }
        ]
    elif status == REVIEWED:
        if stated != "l0":
            ctx.b.issue(
                "schema", ctx.where, ctx.subject, f"a reviewed-target row of the kind {stated}"
            )
            return
        evidence = [{"kind": "l0", "supports": "identity", "note": text, "legacy": REVIEWED}]
    else:
        ctx.b.issue("schema", ctx.where, ctx.subject, f"unknown status {status}")
        return
    symbol = ctx.b.symbol(ctx.layout, ctx.kind, int(row["target"], 16), ctx.path, evidence=evidence)
    ctx.b.join(ctx.origin, symbol, ctx.where)
    if row["variant"]:
        found["variants"].append({"symbol": symbol, "variant": row["variant"]})


def _declare_rows(
    b: Builder,
    root: Path,
    path: str,
    layout: str,
    found: dict[str, list[object]],
) -> None:
    with (root / path).open(newline="", encoding="utf-8") as source:
        rows = [
            {str(k): "" if v is None else str(v) for k, v in item.items() if k is not None}
            for item in csv.DictReader(source)
        ]
    for number, row in enumerate(rows, start=2):
        where = f"{path}:{number}"
        subject = f"{row['entity']}:{row['source']}"
        kind = KINDS.get(row["entity"])
        if kind is None:
            b.issue("schema", where, subject, f"unknown entity {row['entity']}")
            continue
        origin = b.symbol(CANONICAL, kind, int(row["source"], 16), path)
        if origin not in found["requires"]:
            found["requires"].append(origin)
        ctx = _RowCtx(b, path, where, subject, layout, kind, origin)
        if row["status"] == UNSUPPORTED:
            _declare_unsupported_row(ctx, row, found)
        else:
            _declare_supported_row(ctx, row, found)


def relate(b: Builder, root: Path) -> None:
    pass


# Projections ---------------------------------------------------------------


def _targets(model: Model) -> list[tuple[str, Target]]:
    """The `definitions` targets of the layouts that relocate a definition;
    the target of `7mfk` holds the source image."""
    return [
        (layout, target)
        for (feature, layout), target in sorted(model.targets.items())
        if feature == FEATURE and layout != CANONICAL
    ]


def _toward(item: Mapping[str, object]) -> str | None:
    """The layout that the `to` of an evidence item locates."""
    to = item.get("to")
    if isinstance(to, SymbolKey):
        return to.layout
    found = match.location(to)
    return str(found[0]) if found else None


def row_item(symbol: Symbol) -> tuple[str | None, dict[str, object] | None]:
    """(status, item) of the row of a target symbol: its first evidence item
    that is homology evidence toward the `7mfk` symbol of its meaning (or
    `bin-reader` homology toward another donor layout of its meaning),
    `homologous`, or `l0` identity evidence on its own layout,
    `reviewed-target`; (None, None) without one."""
    for item in symbol.evidence:
        typed_item: dict[str, object] = {str(k): v for k, v in item.items()}
        kind, supports = typed_item.get("kind"), typed_item.get("supports", "identity")
        if supports == "homology" and kind in HOMOLOGY_KINDS:
            toward = _toward(typed_item)
            if toward == CANONICAL or (
                kind == "bin-reader"
                and symbol.meaning is not None
                and toward in symbol.meaning.symbols
            ):
                return HOMOLOGOUS, typed_item
        if supports == "identity" and kind == "l0":
            at = match.location(typed_item.get("at"))
            if at is not None and at[0] == symbol.layout:
                return REVIEWED, typed_item
    return None, None


def _note(text: object, subject: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise KbError(f"the row of {subject} has no note", code=3)
    return text


def _row(
    model: Model,
    layout: str,
    key: object,
    omitted: Mapping[SymbolKey, str],
    variants: Mapping[SymbolKey, str],
) -> tuple[str, ...]:
    """The address row of a meaning that the target of a layout requires."""
    meaning = model.meaning_of(key)
    origin = meaning.symbols.get(CANONICAL) if meaning is not None else None
    if meaning is None or origin is None or meaning.kind not in ENTITIES:
        raise KbError(
            f"the {FEATURE} target of {layout} requires "
            f"{key.key if isinstance(key, SymbolKey) else key}, which is no tbl or "
            f"axis meaning with a {CANONICAL} symbol",
            code=3,
        )
    head = (ENTITIES[meaning.kind], f"{origin.address:08x}")
    subject = f"{meaning.key} on {layout}"
    symbol = meaning.symbols.get(layout)
    if symbol is None:
        status = meaning.statuses.get(layout)
        if status is None:
            raise KbError(
                f"the {FEATURE} target of {layout} requires {meaning.key}, which has "
                "neither a symbol nor a status there",
                code=3,
            )
        return (
            *head,
            "",
            "",
            UNSUPPORTED,
            "0",
            str(status.state),
            _note(status.props.get("note"), subject),
        )
    state, item = row_item(symbol)
    if state is None or item is None:
        raise KbError(
            f"{symbol.key.key} has neither homology evidence toward {CANONICAL} nor "
            f"l0 identity evidence on {layout}",
            code=3,
        )
    note = _note(item.get("note"), subject)
    if symbol.key in omitted:
        return (*head, "", "", UNSUPPORTED, "0", omitted[symbol.key], note)
    return (
        *head,
        f"{symbol.address:08x}",
        variants.get(symbol.key, ""),
        state,
        str(len(match.touching(model, symbol))),
        str(item["kind"]),
        note,
    )


def _source(layout: str, target: Target) -> str:
    sources = {entry.get("source") for entry in target.props.get("images", {}).values()}
    if len(sources) != 1:
        raise KbError(
            f"the images of the {FEATURE} target of {layout} name the sources "
            f"{', '.join(sorted(map(str, sources))) or 'none'}; the address file "
            "belongs to one source",
            code=3,
        )
    source = sources.pop()
    if not isinstance(source, str):
        raise KbError(f"the {FEATURE} target of {layout} has non-string source {source!r}", code=3)
    return source


def render_addresses(model: Model) -> dict[str, str]:
    """{path: text} of the address file of every `definitions` target."""
    found: dict[str, str] = {}
    for layout, target in _targets(model):
        omitted = {
            entry["symbol"]: str(entry.get("reason", INERT))
            for entry in target.props.get("omitted", ())
        }
        variants = {
            entry["symbol"]: str(entry.get("variant", ""))
            for entry in target.props.get("variants", ())
        }
        rows = sorted(
            (
                _row(model, layout, key, omitted, variants)
                for key in target.props.get("requires", ())
            ),
            key=lambda row: (row[0], row[1], row[3], row[2]),
        )
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(FIELDS)
        writer.writerows(rows)
        found[(DEFS / address_file(_source(layout, target), layout)).as_posix()] = out.getvalue()
    return found


def _scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_projections(model: Model) -> str:
    """The text of `defs/definition-projections.toml`: `[projection.<ROM>]`
    for each image of a `definitions` target, in the order of the ROM keys."""
    images = {
        rom: (layout, entry)
        for layout, target in _targets(model)
        for rom, entry in target.props.get("images", {}).items()
    }
    feature = model.entities.get(("feature", FEATURE))
    switches = (feature.props.get("switches") or {}) if feature is not None else {}
    order = sorted(switches, key=lambda slug: (switches[slug].get("order", 0), slug))
    blocks = [f"schema_version = {SCHEMA_VERSION}"]
    for rom in sorted(images):
        layout, entry = images[rom]
        values = {**entry, "addresses": address_file(str(entry.get("source")), layout)}
        lines = [f"[projection.{rom}]"]
        lines.extend(
            f"{key} = {_scalar(values[key])}"
            for key in ("source", "source_sha256", "target_sha256", "addresses", *IMAGE_KEYS[3:])
            if key in values
        )
        if entry.get("note"):
            note = textwrap.fill(
                entry["note"], COMMENT_WIDTH, break_long_words=False, break_on_hyphens=False
            )
            note = note.replace("\\", "\\\\").replace('"""', '""\\"')
            lines += ['comment = """', note, '"""']
        if entry.get("basis"):
            lines.append(f"evidence = {_scalar(entry['basis'])}")
        blocks.append("\n".join(lines))
        switch = entry.get("switch") or {}
        if switch:
            keys = [key for key in order if key in switch] + sorted(set(switch) - set(order))
            blocks.append(
                "\n".join(
                    [f"[projection.{rom}.switch]"]
                    + [f"{key} = 0x{_address(switch[key]):08X}" for key in keys]
                )
            )
    return "\n\n".join(blocks) + "\n"


def _address(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else int(str(value), 16)


def addresses(root: Path = repo.ROOT) -> dict[str, str]:
    """{path: text} of the address file of every `definitions` target."""
    from kb import compile as kb_compile  # noqa: PLC0415

    return render_addresses(kb_compile.cached(root))


def projections(root: Path = repo.ROOT) -> str:
    """The text of `defs/definition-projections.toml` from the model."""
    from kb import compile as kb_compile  # noqa: PLC0415

    return render_projections(kb_compile.cached(root))
