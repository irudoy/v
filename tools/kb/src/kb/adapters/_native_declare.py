"""Declaration and relation passes for `kb.adapters.native`."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb import repo, vocab
from kb.adapters._native_core import (
    EDITOR,
    ENTRY_KEYS,
    FUEL_CUT,
    FUNCTION,
    GEOMETRY,
    INHERITED_TABLE_KEYS,
    KEYS,
    KINDS,
    STASH_KEY,
    TABLES,
    TARGET_KEYS,
    AxisPending,
    BindingPending,
    PendingEntry,
    ReaderPending,
    census_call,
    entry_digest,
    format_location,
    int_field,
    iter_targets,
    load_document,
    stash_pending,
)
from kb.adapters._native_declare_fuel_cut import (
    _declare_data,
    _expand_fuel_cut_targets,
    declare_fuel_cut,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from kb.model import Builder, SymbolKey

__all__ = [
    "_binding",
    "_declare_absent",
    "_declare_data",
    "_declare_id",
    "_expand_fuel_cut_targets",
    "_expand_table_targets",
    "_keys",
    "_notes",
    "declare",
    "declare_fuel_cut",
    "declare_tables",
    "relate",
]


@dataclass(frozen=True)
class _TableCtx:
    b: Builder
    src: str
    pending: list[PendingEntry]
    catalog: Mapping[str, repo.Image]


def declare(b: Builder, root: Path) -> None:
    catalog = repo.images(root)
    declare_tables(b, load_document(b, root, TABLES), TABLES.as_posix(), catalog)
    declare_fuel_cut(b, root, load_document(b, root, FUEL_CUT), FUEL_CUT.as_posix(), catalog)


# Native tables -------------------------------------------------------------


def _expand_table_targets(
    b: Builder,
    src: str,
    document: Mapping[str, object],
) -> dict[str, object]:
    """Resolve single-hop `inherits` table targets against their standalone base."""
    raw = document.get("target", {})
    if not isinstance(raw, dict):
        return {"schema_version": document.get("schema_version"), "target": {}}
    expanded: dict[str, object] = {}
    for rom, target in raw.items():
        if not isinstance(target, dict) or "inherits" not in target:
            expanded[rom] = target
            continue
        subject = f"target.{rom}"
        for key in sorted(set(target) - INHERITED_TABLE_KEYS):
            b.issue("schema", src, subject, f"unknown key {key}")
        base_rom = target.get("inherits")
        base = raw.get(base_rom) if isinstance(base_rom, str) else None
        if base_rom == rom or not isinstance(base, dict) or "inherits" in base:
            b.issue(
                "schema", src, f"{subject}.inherits", f"invalid single-hop base target {base_rom!r}"
            )
            continue
        raw_overrides = target.get("values_sha256")
        overrides = raw_overrides if isinstance(raw_overrides, dict) else {}
        merged: dict[str, object] = {"stock_sha256": target.get("stock_sha256")}
        for kind_key in KINDS:
            if kind_key in base and isinstance(base[kind_key], list):
                merged[kind_key] = [
                    {**entry, "values_sha256": overrides.get(entry["id"], entry["values_sha256"])}
                    if "values_sha256" in entry
                    else dict(entry)
                    for entry in base[kind_key]
                ]
        if "absent" in base and isinstance(base["absent"], dict):
            merged["absent"] = dict(base["absent"])
        expanded[rom] = merged
    return {"schema_version": document.get("schema_version"), "target": expanded}


def _collect_table_entries(
    b: Builder,
    src: str,
    target_rows: Sequence[tuple[str, str, dict[str, object]]],
) -> dict[tuple[str, str], list[tuple[str, str, dict[str, object]]]]:
    found: dict[tuple[str, str], list[tuple[str, str, dict[str, object]]]] = defaultdict(list)
    for rom, layout, target in target_rows:
        for name, kind in KINDS.items():
            raw_entries = target.get(name, ())
            if not isinstance(raw_entries, (list, tuple)):
                continue
            for entry in raw_entries:
                if not isinstance(entry, dict):
                    continue
                entry_id = str(entry.get("id"))
                subject = f"target.{rom}.{name}.{entry.get('id')}"
                for key in sorted(set(entry) - ENTRY_KEYS):
                    b.issue("schema", src, subject, f"unknown key {key}")
                found[(kind, entry_id)].append((rom, layout, entry))
    return found


def declare_tables(
    b: Builder,
    document: Mapping[str, object],
    src: str,
    catalog: Mapping[str, repo.Image],
) -> None:
    pending = stash_pending(b)
    ctx = _TableCtx(b=b, src=src, pending=pending, catalog=catalog)
    expanded = _expand_table_targets(b, src, document)
    target_rows = list(iter_targets(b, src, expanded, catalog, TARGET_KEYS))
    found = _collect_table_entries(b, src, target_rows)
    kinds: dict[str, set[str]] = defaultdict(set)
    for kind, name in found:
        kinds[name].add(kind)
    for (kind, name), entries in found.items():
        _declare_id(ctx, kind, name, entries)
    for rom, layout, target in target_rows:
        absent = target.get("absent", {})
        if not isinstance(absent, dict):
            continue
        for name, text in absent.items():
            subject = f"target.{rom}.absent.{name}"
            if len(kinds.get(name, ())) != 1:
                b.issue(
                    "schema", src, subject, "no single table or axis of a target carries the id"
                )
                continue
            only_kind = next(iter(kinds[name]))
            _declare_absent(ctx, subject, (only_kind, "native", name), layout, str(text))


def _declare_id_image(
    ctx: _TableCtx,
    key: SymbolKey,
    name: str,
    rom: str,
    entry: Mapping[str, object],
) -> None:
    b, src = ctx.b, ctx.src
    b.keys(key, _keys(key.kind, entry), src)
    if (
        "values_sha256" in entry
        and entry_digest(key.kind, entry, ctx.catalog.get(rom)) != entry["values_sha256"]
    ):
        b.issue(
            "audit",
            src,
            f"target.{rom}.{name}",
            "values_sha256 differs from the digest of the image block",
        )
    raw_bindings = entry.get("pointer_bindings", ())
    if isinstance(raw_bindings, (list, tuple)):
        for binding in raw_bindings:
            if not isinstance(binding, dict):
                continue
            item = _binding(key.layout, binding)
            b.symbol(key.layout, key.kind, key.address, src, evidence=[item])
            ctx.pending.append(ReaderPending(key, int_field(binding, "accessor"), item, src))
    for slot in ("x", "y"):
        if f"axis_{slot}" in entry:
            ctx.pending.append(AxisPending(key, slot, int_field(entry, f"axis_{slot}"), src))


def _declare_id(
    ctx: _TableCtx,
    kind: str,
    name: str,
    entries: Sequence[tuple[str, str, dict[str, object]]],
) -> None:
    b, src = ctx.b, ctx.src
    group = (kind, "native", name)
    _, home, _ = entries[0]
    b.name(group, name, "native", src)
    b.props(group, {"home": home}, src)
    carried: dict[tuple[str, int], list[tuple[str, dict[str, object]]]] = defaultdict(list)
    for rom, layout, entry in entries:
        carried[(layout, int_field(entry, "address"))].append((rom, entry))
    for (layout, address), images in carried.items():
        own = [rom for rom, _ in images]
        if len({entry.get("semantics") for _, entry in images}) > 1:
            b.issue(
                "schema",
                src,
                f"{name}@{layout}",
                "the images of one layout state different semantics",
            )
        notes = _notes(images)
        props: dict[str, object] = {"note": notes} if notes else {}
        if set(own) != set(b.layouts[layout].images):
            props["images"] = [rom for rom in b.layouts[layout].images if rom in own]
        key = b.symbol(layout, kind, address, src, group=group, props=props, strength="native")
        for rom, entry in images:
            _declare_id_image(ctx, key, name, rom, entry)


def _keys(kind: str, entry: Mapping[str, object]) -> dict[str, object]:
    keys: dict[str, object] = {name: entry.get(source) for name, source in GEOMETRY[kind] + KEYS}
    raw_storage = entry.get("storagetype")
    keys["storage"] = vocab.storage(raw_storage if isinstance(raw_storage, str) else None)
    editor = {name: entry[name] for name in EDITOR if name in entry}
    if editor:
        keys["editor"] = editor
    return {name: value for name, value in keys.items() if value not in (None, "")}


def _notes(images: Sequence[tuple[str, Mapping[str, object]]]) -> list[str]:
    """Notes of one symbol from the notes of its images: a text that every
    image states alike once, and otherwise each image's text after its name."""
    texts = [(rom, entry.get("note")) for rom, entry in images]
    if len({text for _, text in texts}) == 1:
        return [str(text) for _, text in texts[:1] if text]
    return [f"{rom}: {text}" for rom, text in texts if text]


def _binding(layout: str, binding: Mapping[str, object]) -> dict[str, object]:
    """The evidence of a pointer binding: the literal at its site names the
    entry, or a base that the accessor displaces by `offset`."""
    at = format_location(layout, int_field(binding, "site"))
    if binding.get("offset"):
        return {
            "kind": "indirect",
            "supports": "identity",
            "at": at,
            "mode": "base",
            "value": binding["offset"],
        }
    return {"kind": "l0", "supports": "identity", "at": at}


def _declare_absent(
    ctx: _TableCtx,
    subject: str,
    group: tuple[str, str, str],
    layout: str,
    text: str,
) -> None:
    b, src = ctx.b, ctx.src
    evidence: list[dict[str, str]] = []
    for fn_hex in dict.fromkeys(FUNCTION.findall(text)):
        address = int(fn_hex, 16)
        if b.is_function(layout, address):
            evidence.append(
                {"kind": "l0", "supports": "identity", "at": format_location(layout, address)}
            )
        else:
            b.issue(
                "references",
                src,
                subject,
                f"FUN_{fn_hex} is no function entry of l0/{layout}/funcs.csv",
            )
    if not evidence:
        evidence = [{"kind": "registry", "supports": "identity", "path": src, "key": subject}]
    b.status(group, layout, "absent", src, props={"note": text}, evidence=evidence)


# Relations -----------------------------------------------------------------


def _relate_reader(
    b: Builder,
    root: Path,
    entry: ReaderPending,
    bound: Mapping[tuple[str, int], set[int]],
) -> None:
    if not repo.has_l0(b.layouts.get(entry.key.layout)):
        return
    to = b.resolve(entry.key.layout, entry.accessor, ("fn",), entry.src)
    if to is None:
        b.issue(
            "references",
            entry.src,
            entry.key.key,
            f"accessor {entry.accessor:08x} is no function entry",
        )
        return
    call = census_call(
        entry.key.layout, root, bound[(entry.key.layout, entry.accessor)], entry.accessor
    )
    if call is None:
        b.issue(
            "references",
            entry.src,
            to.key,
            "no census call of the accessor passes an entry bound to it",
        )
    b.symbol(
        entry.key.layout,
        "fn",
        entry.accessor,
        entry.src,
        evidence=[call] if call is not None else None,
    )
    b.link(entry.key, "reader", to, entry.src, props={"role": "accessor"}, evidence=[entry.item])


def _relate_axis(b: Builder, root: Path, entry: AxisPending) -> None:
    to = b.resolve(entry.key.layout, entry.address, ("axis",), entry.src)
    if to is None:
        b.issue(
            "references",
            entry.src,
            entry.key.key,
            f"axis_{entry.slot} {entry.address:08x} is no axis",
        )
        return
    has_l0 = repo.has_l0(b.layouts.get(entry.key.layout))
    call = (
        census_call(entry.key.layout, root, {entry.key.address, entry.address}) if has_l0 else None
    )
    if has_l0 and call is None:
        b.issue(
            "references",
            entry.src,
            entry.key.key,
            f"no census call of {entry.key.layout} passes it with axis_{entry.slot} "
            f"{entry.address:08x}",
        )
    b.link(
        entry.key,
        "axis",
        to,
        entry.src,
        props={"slot": entry.slot},
        evidence=[call] if call is not None else None,
    )


def _relate_binding(b: Builder, entry: BindingPending) -> None:
    datum = b.resolve(entry.layout, entry.address, entry.kinds, entry.src)
    if datum is None:
        b.issue(
            "references",
            entry.src,
            format_location(entry.layout, entry.address),
            f"a pointer binding of {entry.function.key} names no {'/'.join(entry.kinds)}",
        )
        return
    b.symbol(entry.layout, datum.kind, datum.address, entry.src, evidence=[entry.item])
    b.link(datum, "reader", entry.function, entry.src, evidence=[entry.item])


def relate(b: Builder, root: Path) -> None:
    raw_pending = b.stash.get(STASH_KEY, ())
    if not isinstance(raw_pending, (list, tuple)):
        return
    bound: dict[tuple[str, int], set[int]] = defaultdict(set)
    for entry in raw_pending:
        if isinstance(entry, ReaderPending):
            bound[(entry.key.layout, entry.accessor)].add(entry.key.address)
    for entry in raw_pending:
        if isinstance(entry, ReaderPending):
            _relate_reader(b, root, entry, bound)
        elif isinstance(entry, AxisPending):
            _relate_axis(b, root, entry)
        elif isinstance(entry, BindingPending):
            _relate_binding(b, entry)
