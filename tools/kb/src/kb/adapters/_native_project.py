"""Rendering and model projection helpers for `kb.adapters.native`."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo, store, vocab
from kb.adapters._native_core import (
    EDITOR,
    GEOMETRY,
    KINDS,
    SCHEMA_VERSIONS,
    SYMBOL_KEYS,
    TABLES,
    ImageLike,
    as_object,
    entry_digest,
    native_targets,
)
from kb.adapters._native_core import (
    load_native_targets_cached as _load_native_targets_cached,
)
from kb.adapters._native_core import (
    native_targets as _native_targets,
)
from kb.adapters._native_project_fuel_cut import (
    FUEL_CUT_MEANINGS,
    _axis,
    _bin_reader_donors,
    _function_bindings,
    _site,
    fuel_cut_document,
    resolve_targets,
    targets,
)
from kb.adapters._native_render import (
    AXIS_ORDER,
    CURVE_ROW,
    ENTRY_ADDRESSES,
    FUEL_CUT_ORDER,
    TABLE_ORDER,
    _address,
    _entry_value,
    _known,
    _plain,
    _pointer,
    _string,
    render_fuel_cut,
    render_tables,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import TypeAlias

    from kb.model import Meaning, Model, Symbol

    _NotesMap: TypeAlias = Mapping[tuple[str, str, int], Sequence[str]]

__all__ = [
    "AXIS_ORDER",
    "CURVE_ROW",
    "ENTRY_ADDRESSES",
    "FUEL_CUT_MEANINGS",
    "FUEL_CUT_ORDER",
    "STORAGE_TYPES",
    "TABLE_ORDER",
    "_accessor_bindings",
    "_address",
    "_axis",
    "_bin_reader_donors",
    "_entry_hashes",
    "_entry_value",
    "_function_bindings",
    "_known",
    "_load_native_targets_cached",
    "_native_targets",
    "_note",
    "_plain",
    "_pointer",
    "_site",
    "_string",
    "_strip_entry_hashes",
    "_table_entry",
    "file_notes",
    "fuel_cut",
    "fuel_cut_document",
    "meanings",
    "render_fuel_cut",
    "render_tables",
    "tables",
    "tables_document",
    "targets",
]

# The registry spelling of a kb storage.
STORAGE_TYPES = {storage: registry for registry, storage in vocab.STORAGE_ALIASES.items()}


@dataclass(frozen=True)
class _TableEntryCtx:
    rom: str
    image: ImageLike
    notes: _NotesMap
    carriers: Sequence[str]
    canonical: str | None = None
    model: Model | None = None


def _compiled_model(root: Path) -> Model:
    from kb import compile as kb_compile  # noqa: PLC0415

    return kb_compile.cached(root)


def tables(root: Path = repo.ROOT) -> str:
    """The text of `defs/registries/vq37-native-tables.toml` from the model."""
    return render_tables(tables_document(_compiled_model(root)))


def fuel_cut(root: Path = repo.ROOT) -> str:
    """The text of `defs/registries/vq37-native-fuel-cut.toml` from the model."""
    return render_fuel_cut(fuel_cut_document(_compiled_model(root)))


def meanings(model: Model) -> list[Meaning]:
    """The meanings of the native tables: the `tbl` and `axis` meanings with
    `[editor]` whose home is the layout of a target."""
    layouts = {layout for _, layout, _ in resolve_targets(model)}
    return [
        meaning
        for meaning in model.meanings
        if meaning.kind in KINDS.values()
        and meaning.home in layouts
        and (
            "editor" in meaning.props
            or any("editor" in symbol.props for symbol in meaning.symbols.values())
        )
    ]


def file_notes(model: Model, chosen: Sequence[Meaning]) -> dict[tuple[str, str, int], list[str]]:
    """{symbol key: notes} that the files of the chosen meanings state for their
    symbols."""
    paths = {id(meaning): Path(src) for meaning, src in model.files.values() if meaning is not None}
    found: dict[tuple[str, str, int], list[str]] = {}
    root = getattr(model, "root", repo.ROOT)
    for meaning in chosen:
        if id(meaning) not in paths:
            continue
        for entry in store.load(root, paths[id(meaning)], model.overlay).get("symbol", ()):
            note = entry.get("note")
            if note:
                key = (entry["layout"], meaning.kind, int(entry["address"], 16))
                found[key] = note if isinstance(note, list) else [note]
    return found


def _note(
    notes: Sequence[str],
    carriers: Sequence[str],
    rom: str,
    subject: str,
    canonical: str | None = None,
) -> str | None:
    """The note of one image from the notes of its symbol: the text after the
    image's name where the notes name the images, and otherwise the one note.
    A sibling image without an image-prefixed note inherits its layout's
    canonical image note."""
    named = [text for text in notes if any(text.startswith(f"{image}: ") for image in carriers)]
    if named:
        texts = [text.removeprefix(f"{rom}: ") for text in named if text.startswith(f"{rom}: ")]
        if not texts and canonical is not None:
            texts = [
                text.removeprefix(f"{canonical}: ")
                for text in named
                if text.startswith(f"{canonical}: ")
            ]
    else:
        texts = list(notes)
    if len(named) not in (0, len(notes)) or len(texts) > 1:
        raise repo.KbError(f"{subject}: the notes of the symbol give {rom} no single note", code=3)
    return texts[0] if texts else None


def _link_accessor_bindings(
    meaning: Meaning,
    layout: str,
    subject: str,
) -> list[dict[str, int]]:
    found: list[dict[str, int]] = []
    for link in meaning.links:
        if link.type != "reader" or "accessor" not in link.roles:
            continue
        for item in link.evidence:
            site = _site(item, layout)
            if site is None:
                continue
            accessor = link.to.symbols.get(layout)
            if accessor is None:
                raise repo.KbError(
                    f"{subject}: the accessor {link.to.key} has no symbol on {layout}", code=3
                )
            binding: dict[str, int] = {"site": site, "accessor": accessor.address}
            if item.get("kind") == "indirect":
                binding["offset"] = item["value"]
            found.append(binding)
    return found


def _bin_reader_bindings(symbol: Symbol) -> list[dict[str, int]]:
    found: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    for item in symbol.evidence:
        if item.get("kind") != "bin-reader" or not isinstance(item.get("value"), dict):
            continue
        spec = item["value"]
        site = int(spec["pool"], 16)
        offset = spec.get("offset", 0)
        if (site, offset) in seen:
            continue
        seen.add((site, offset))
        binding: dict[str, int] = {"site": site, "accessor": int(spec["reader"], 16)}
        if offset:
            binding["offset"] = offset
        found.append(binding)
    return found


def _accessor_bindings(
    meaning: Meaning,
    layout: str,
    subject: str,
    model: object = None,
) -> list[dict[str, int]]:
    """The pointer bindings of a table on a layout: the evidence of its reader
    links with the role `accessor`, by site and offset, falling back to direct
    `bin-reader` pool/reader pairs when explicit reader links are absent."""
    _ = model
    found = _link_accessor_bindings(meaning, layout, subject)
    if not found:
        symbol = meaning.symbols.get(layout)
        if symbol is not None:
            found = _bin_reader_bindings(symbol)
    return sorted(found, key=lambda item: (item["site"], item.get("offset", 0)))


def _table_entry(
    meaning: Meaning,
    symbol: Symbol,
    ctx: _TableEntryCtx,
) -> dict[str, object]:
    """The entry of a symbol for one image of the images that carry it."""
    subject = f"target.{ctx.rom}.{meaning.name}"
    entry: dict[str, object] = {"id": meaning.name, "address": symbol.address}
    for name, source in GEOMETRY[symbol.kind] + SYMBOL_KEYS[symbol.kind]:
        value = symbol.value(name)
        if value is not None:
            entry[source] = value
    storage = symbol.value("storage")
    entry["storagetype"] = STORAGE_TYPES.get(storage, storage)
    entry["values_sha256"] = entry_digest(symbol.kind, entry, ctx.image)
    bindings = _accessor_bindings(meaning, symbol.layout, subject, model=ctx.model)
    if bindings:
        entry["pointer_bindings"] = bindings
    for slot in ("x", "y"):
        axis = _axis(meaning, symbol.layout, slot, subject, model=ctx.model)
        if axis is not None:
            entry[f"axis_{slot}"] = axis.address
    editor = symbol.value("editor") or {}
    entry.update({name: editor[name] for name in EDITOR if name in editor})
    note = _note(
        ctx.notes.get((symbol.layout, symbol.kind, symbol.address), ()),
        ctx.carriers,
        ctx.rom,
        subject,
        canonical=ctx.canonical,
    )
    if note is not None:
        entry["note"] = note
    return entry


def _strip_entry_hashes(
    target: Mapping[str, object],
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...], object]:
    """Return structural signature of a table target ignoring stock/value digests."""
    raw_tables = target.get("table", ())
    raw_axes = target.get("axis", ())
    tables_sig: tuple[dict[str, object], ...] = tuple(
        {str(k): as_object(v) for k, v in entry.items() if k != "values_sha256"}
        for entry in (raw_tables if isinstance(raw_tables, (list, tuple)) else ())
        if isinstance(entry, dict)
    )
    axes_sig: tuple[dict[str, object], ...] = tuple(
        {str(k): as_object(v) for k, v in entry.items() if k != "values_sha256"}
        for entry in (raw_axes if isinstance(raw_axes, (list, tuple)) else ())
        if isinstance(entry, dict)
    )
    absent: object = target.get("absent") or {}
    return tables_sig, axes_sig, absent


def _entry_hashes(target: Mapping[str, object]) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in ("table", "axis"):
        raw = target.get(name, ())
        if not isinstance(raw, (list, tuple)):
            continue
        for entry in raw:
            if (
                isinstance(entry, dict)
                and "values_sha256" in entry
                and isinstance(entry["id"], str)
                and isinstance(entry["values_sha256"], str)
            ):
                found[entry["id"]] = entry["values_sha256"]
    return found


def _build_table_target(
    model: Model,
    chosen: Sequence[Meaning],
    notes: _NotesMap,
    rom_info: tuple[str, str, ImageLike],
    canonical: str,
) -> tuple[dict[str, object], set[str]]:
    rom, layout, image = rom_info
    layout_images = list(model.layouts[layout].images)
    target: dict[str, object] = {"stock_sha256": image.sha256}
    roles: set[str] = set()
    for name, kind in KINDS.items():
        entries: list[dict[str, object]] = []
        for meaning in chosen:
            symbol = meaning.symbols.get(layout)
            if meaning.kind != kind or symbol is None:
                continue
            if (symbol.value("editor") or {}).get("emit", True) is False:
                continue
            carriers = symbol.props.get("images") or layout_images
            if rom not in carriers:
                continue
            ctx = _TableEntryCtx(
                rom=rom,
                image=image,
                notes=notes,
                carriers=carriers,
                canonical=canonical,
                model=model,
            )
            entries.append(_table_entry(meaning, symbol, ctx))
        if entries:
            ordered = sorted(entries, key=lambda entry: int(str(entry["address"])))
            target[name] = ordered
            roles.update(str(entry["id"]) for entry in ordered)
    return target, roles


def _compact_table_siblings(
    full_targets: dict[str, dict[str, object]],
    resolved_targets: Sequence[tuple[str, str, ImageLike]],
    layout_canonical: Mapping[str, str],
) -> None:
    base_sigs: dict[str, object] = {}
    base_hashes: dict[str, dict[str, str]] = {}
    for rom, layout, _image in resolved_targets:
        canonical = layout_canonical[layout]
        if rom == canonical or canonical not in full_targets:
            continue
        base = full_targets[canonical]
        if "inherits" in base:
            continue
        if canonical not in base_sigs:
            base_sigs[canonical] = _strip_entry_hashes(base)
            base_hashes[canonical] = _entry_hashes(base)
        sibling = full_targets[rom]
        if _strip_entry_hashes(sibling) != base_sigs[canonical]:
            continue
        sib_hashes = _entry_hashes(sibling)
        diff_hashes = {
            entity_id: digest
            for entity_id, digest in sorted(sib_hashes.items())
            if digest != base_hashes[canonical].get(entity_id)
        }
        compact: dict[str, object] = {
            "inherits": canonical,
            "stock_sha256": sibling["stock_sha256"],
        }
        if diff_hashes:
            compact["values_sha256"] = diff_hashes
        full_targets[rom] = compact


def tables_document(
    model: Model,
    notes: _NotesMap | None = None,
) -> dict[str, object]:
    """The document of `defs/registries/vq37-native-tables.toml`: for each target, an
    entry of every native meaning with a symbol on its layout that the image
    carries and whose effective editor policy permits publication, by address,
    and the native meanings absent there whose role is carried by another
    target in the same family, by name. Exact-code siblings whose structure
    matches their layout canonical emit compact single-hop `inherits` entries.
    `notes` gives the notes of the symbols, by default those of the files."""
    chosen = meanings(model)
    resolved_notes = file_notes(model, chosen) if notes is None else notes
    layout_canonical = {
        layout.id: getattr(layout, "image", layout.images[0]) for layout in model.layouts.values()
    }
    full_targets: dict[str, dict[str, object]] = {}
    resolved_targets = resolve_targets(model)
    root = getattr(model, "root", repo.ROOT)
    families = native_targets(root).table_target_families(root)
    family_of = {rom: idx for idx, family in enumerate(families) for rom in family}
    family_roles: dict[int | None, set[str]] = defaultdict(set)
    for rom_info in resolved_targets:
        rom, layout, _image = rom_info
        target, roles = _build_table_target(
            model, chosen, resolved_notes, rom_info, layout_canonical[layout]
        )
        family_roles[family_of.get(rom)].update(roles)
        full_targets[rom] = target
    for rom, layout, _image in resolved_targets:
        roles = family_roles[family_of.get(rom)]
        absent: dict[str, object] = {}
        for meaning in chosen:
            if meaning.name is None or meaning.name not in roles:
                continue
            status = meaning.statuses.get(layout)
            if status is not None and status.state == "absent":
                absent[meaning.name] = status.props["note"]
        if absent:
            full_targets[rom]["absent"] = dict(sorted(absent.items()))
    _compact_table_siblings(full_targets, resolved_targets, layout_canonical)
    return {"schema_version": SCHEMA_VERSIONS[TABLES], "target": full_targets}
