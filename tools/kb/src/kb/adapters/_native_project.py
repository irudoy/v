"""Rendering and model projection helpers for `kb.adapters.native`."""

import importlib.util
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from kb import match, repo, store, vocab

# Keys of the entries and targets in the order of their files.
TABLE_ORDER = (
    "id",
    "address",
    "width",
    "height",
    "storagetype",
    "values_sha256",
    "pointer_bindings",
    "axis_x",
    "axis_y",
    "mask",
    "constant_content",
    "name",
    "category",
    "order",
    "format",
    "fine",
    "coarse",
    "units",
    "confidence",
    "scale_conf",
    "scale_expr",
    "to_byte",
    "static_axis_name",
    "static_axis",
    "static_axis_x_name",
    "static_axis_x",
    "static_axis_y_name",
    "static_axis_y",
    "semantics",
    "note",
)
AXIS_ORDER = (
    "id",
    "address",
    "length",
    "storagetype",
    "values_sha256",
    "pointer_bindings",
    "name",
    "kind",
    "format",
    "fine",
    "coarse",
    "units",
    "confidence",
    "scale_conf",
    "scale_expr",
    "to_byte",
    "note",
)
FUEL_CUT_ORDER = (
    "inherits",
    "stock_sha256",
    "function_address",
    "function_size",
    "function_sha256",
    "coordinator_address",
    "coordinator_pointer_site",
    "coordinator_predicate_ordinal",
    "predicate_call_site",
    "predicate_instruction_ordinal",
    "selector_address",
    "rpm_address",
    "state_address",
    "state_armed_address",
    "state_active_mask",
    "state_armed_mask",
    "delay_address",
    "delay_calibration_address",
    "delay_calibration_value",
    "axis_address",
    "axis_values",
    "caps_address",
    "caps_values",
    "curves_address",
    "curve_values",
    "pointer_bindings",
    "ram_pointer_bindings",
    "evidence",
)
ENTRY_ADDRESSES = frozenset({"address", "axis_x", "axis_y"})
# Elements per line of the curve values.
CURVE_ROW = 8

# The meaning of the symbol at each fuel-cut key; the axis is the x axis of
# the curves.
FUEL_CUT_MEANINGS = (
    ("function_address", "rev_fuel_cut_state_machine/fn"),
    ("coordinator_address", "fuel_cut_coordinator/fn"),
    ("selector_address", "rev_fuel_cut_selector/ram"),
    ("rpm_address", "rpm/ram"),
    ("state_address", "rev_fuel_cut_state/ram"),
    ("delay_address", "rev_fuel_cut_delay/ram"),
    ("delay_calibration_address", "rev_limit_fuel_cut_delay_calibration/tbl"),
    ("caps_address", "rev_limit_fuel_cut_caps/tbl"),
    ("curves_address", "rev_limit_fuel_cut_curves/tbl"),
)
# The registry spelling of a kb storage.
STORAGE_TYPES = {storage: registry for registry, storage in vocab.STORAGE_ALIASES.items()}


def render_tables(document):
    """The text of `defs/registries/vq37-native-tables.toml` from its document: the
    targets in document order, each with its tables, axes, and absent ids in
    document order, and the keys of an entry in the order of the file."""
    lines = [f"schema_version = {document['schema_version']}"]
    for rom, target in document["target"].items():
        if "inherits" in target:
            _known(target, ("inherits", "stock_sha256", "values_sha256"), f"target.{rom}")
            lines += [
                "",
                f"[target.{rom}]",
                f"inherits = {_string(target['inherits'])}",
                f"stock_sha256 = {_string(target['stock_sha256'])}",
            ]
            if target.get("values_sha256"):
                lines += ["", f"[target.{rom}.values_sha256]"]
                lines += [
                    f"{key} = {_string(digest)}" for key, digest in target["values_sha256"].items()
                ]
            continue
        lines += ["", f"[target.{rom}]", f"stock_sha256 = {_string(target['stock_sha256'])}"]
        for name, order in (("table", TABLE_ORDER), ("axis", AXIS_ORDER)):
            for entry in target.get(name, ()):
                _known(entry, order, f"target.{rom}.{name}")
                lines += ["", f"[[target.{rom}.{name}]]"]
                lines += [
                    f"{key} = {_entry_value(key, entry[key])}" for key in order if key in entry
                ]
        if target.get("absent"):
            lines += ["", f"[target.{rom}.absent]"]
            lines += [f"{key} = {_string(text)}" for key, text in target["absent"].items()]
    return "\n".join(lines) + "\n"


def render_fuel_cut(document):
    """The text of `defs/registries/vq37-native-fuel-cut.toml` from its document."""
    from kb.adapters import native

    lines = [f"schema_version = {document['schema_version']}"]
    for rom, target in document["target"].items():
        _known(target, FUEL_CUT_ORDER, f"target.{rom}")
        lines += ["", f"[target.{rom}]"]
        for key in FUEL_CUT_ORDER:
            if key not in target:
                continue
            value = target[key]
            if key in native.BINDINGS:
                lines.append(f"{key} = [")
                lines += [
                    f"  {{ site = {_address(item['site'])}, target = {_address(item['target'])} }},"
                    for item in value
                ]
                lines.append("]")
            elif key == "curve_values":
                lines.append(f"{key} = [")
                lines += [
                    "  " + ", ".join(str(item) for item in value[start : start + CURVE_ROW]) + ","
                    for start in range(0, len(value), CURVE_ROW)
                ]
                lines.append("]")
            elif key.endswith("_mask"):
                lines.append(f"{key} = 0x{value:02X}")
            elif key.endswith(("_address", "_site")):
                lines.append(f"{key} = {_address(value)}")
            else:
                lines.append(f"{key} = {_plain(value)}")
    return "\n".join(lines) + "\n"


def _known(entry, order, subject):
    unknown = sorted(set(entry) - set(order))
    if unknown:
        raise repo.KbError(f"{subject}: no rendering of {', '.join(unknown)}", code=3)


def _address(value):
    return f"0x{value:08X}"


def _string(text):
    return f'"{store.escape(text)}"'


def _plain(value):
    """A string, a boolean, a number, or an array of them."""
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_plain(item) for item in value) + "]"
    if not isinstance(value, (int, float)):
        raise repo.KbError(f"no rendering of {value!r}", code=3)
    return repr(value)


def _entry_value(key, value):
    if key in ENTRY_ADDRESSES:
        return _address(value)
    if key == "pointer_bindings":
        return "[" + ", ".join(_pointer(item) for item in value) + "]"
    return _plain(value)


def _pointer(item):
    parts = [f"site = {_address(item['site'])}", f"accessor = {_address(item['accessor'])}"]
    if item.get("offset"):
        parts.append(f"offset = 0x{item['offset']:X}")
    return "{ " + ", ".join(parts) + " }"


@lru_cache(maxsize=8)
def _load_native_targets_cached(path: Path, mtime_ns: int, size: int):
    name = f"kb_native_targets_{hash((path, mtime_ns, size)) & 0xFFFFFFFF:08x}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def _native_targets(root=repo.ROOT):
    from kb.adapters import native

    candidate = Path(root) / native.NATIVE_TARGETS
    if not candidate.is_file():
        candidate = repo.ROOT / native.NATIVE_TARGETS
    path = candidate.resolve()
    st = path.stat()
    return _load_native_targets_cached(path, st.st_mtime_ns, st.st_size)


def tables(root=repo.ROOT):
    """The text of `defs/registries/vq37-native-tables.toml` from the model."""
    from kb import compile
    from kb.adapters import native

    return native.render_tables(native.tables_document(compile.cached(root)))


def fuel_cut(root=repo.ROOT):
    """The text of `defs/registries/vq37-native-fuel-cut.toml` from the model."""
    from kb import compile
    from kb.adapters import native

    return native.render_fuel_cut(native.fuel_cut_document(compile.cached(root)))


def targets(model, roms=None):
    """(ROM, layout, image) of each target image of the table registry, or of
    the images that `roms` names."""
    from kb.adapters import native

    if roms is None:
        roms = native._native_targets(model.root).table_targets(model.root)
    catalog = repo.images(model.root)
    layout_of = {rom: layout.id for layout in model.layouts.values() for rom in layout.images}
    return [(rom, layout_of[rom], catalog[rom]) for rom in roms]


def meanings(model):
    """The meanings of the native tables: the `tbl` and `axis` meanings with
    `[editor]` whose home is the layout of a target."""
    from kb.adapters import native

    layouts = {layout for _, layout, _ in native.targets(model)}
    return [
        meaning
        for meaning in model.meanings
        if meaning.kind in native.KINDS.values()
        and meaning.home in layouts
        and (
            "editor" in meaning.props
            or any("editor" in symbol.props for symbol in meaning.symbols.values())
        )
    ]


def file_notes(model, chosen):
    """{symbol key: notes} that the files of the chosen meanings state for their
    symbols."""
    paths = {id(meaning): Path(src) for meaning, src in model.files.values() if meaning is not None}
    found = {}
    for meaning in chosen:
        if id(meaning) not in paths:
            continue
        for entry in store.load(model.root, paths[id(meaning)], model.overlay).get("symbol", ()):
            note = entry.get("note")
            if note:
                key = (entry["layout"], meaning.kind, int(entry["address"], 16))
                found[key] = note if isinstance(note, list) else [note]
    return found


def _site(item, layout):
    """The address of an evidence item on a layout, or None elsewhere."""
    at = item.get("at")
    if not isinstance(at, str) or not at.startswith(f"{layout}:"):
        return None
    return int(at.split(":", 1)[1], 16)


def _note(notes, carriers, rom, subject, canonical=None):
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


def _bin_reader_donors(symbol):
    """Donor layout ids referenced by `bin-reader` homology evidence on `symbol`."""
    donors = []
    for item in symbol.evidence:
        if item.get("kind") != "bin-reader":
            continue
        loc = match.location(item.get("to"))
        if loc is not None and loc[0] not in donors:
            donors.append(loc[0])
    return donors


def _axis(meaning, layout, slot, subject, model=None):
    """The axis symbol of a slot on a layout, or None."""
    found = [
        link.to.symbols[layout]
        for link in meaning.links
        if link.type == "axis"
        and link.slot == slot
        and layout in link.stated
        and layout in link.to.symbols
    ]
    if not found:
        symbol = meaning.symbols.get(layout)
        if symbol is not None:
            for donor in _bin_reader_donors(symbol):
                found = [
                    link.to.symbols[layout]
                    for link in meaning.links
                    if link.type == "axis"
                    and link.slot == slot
                    and donor in link.stated
                    and layout in link.to.symbols
                ]
                if found:
                    break
    if len(found) > 1:
        raise repo.KbError(f"{subject}: {len(found)} axes of slot {slot} on {layout}", code=3)
    return found[0] if found else None


def _accessor_bindings(meaning, layout, subject, model=None):
    """The pointer bindings of a table on a layout: the evidence of its reader
    links with the role `accessor`, by site and offset, falling back to direct
    `bin-reader` pool/reader pairs when explicit reader links are absent."""
    found = []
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
            binding = {"site": site, "accessor": accessor.address}
            if item.get("kind") == "indirect":
                binding["offset"] = item["value"]
            found.append(binding)
    if not found:
        symbol = meaning.symbols.get(layout)
        if symbol is not None:
            seen = set()
            for item in symbol.evidence:
                if item.get("kind") != "bin-reader" or not isinstance(item.get("value"), dict):
                    continue
                spec = item["value"]
                site = int(spec["pool"], 16)
                offset = spec.get("offset", 0)
                if (site, offset) in seen:
                    continue
                seen.add((site, offset))
                binding = {"site": site, "accessor": int(spec["reader"], 16)}
                if offset:
                    binding["offset"] = offset
                found.append(binding)
    return sorted(found, key=lambda item: (item["site"], item.get("offset", 0)))


def _table_entry(meaning, symbol, rom, image, notes, carriers, canonical=None, model=None):
    """The entry of a symbol for one image of the images that carry it."""
    from kb.adapters import native

    subject = f"target.{rom}.{meaning.name}"
    entry = {"id": meaning.name, "address": symbol.address}
    for name, source in native.GEOMETRY[symbol.kind] + native.SYMBOL_KEYS[symbol.kind]:
        value = symbol.value(name)
        if value is not None:
            entry[source] = value
    storage = symbol.value("storage")
    entry["storagetype"] = STORAGE_TYPES.get(storage, storage)
    entry["values_sha256"] = native._digest(symbol.kind, entry, image)
    bindings = _accessor_bindings(meaning, symbol.layout, subject, model=model)
    if bindings:
        entry["pointer_bindings"] = bindings
    for slot in ("x", "y"):
        axis = _axis(meaning, symbol.layout, slot, subject, model=model)
        if axis is not None:
            entry[f"axis_{slot}"] = axis.address
    editor = symbol.value("editor") or {}
    entry.update({name: editor[name] for name in native.EDITOR if name in editor})
    note = _note(
        notes.get((symbol.layout, symbol.kind, symbol.address), ()),
        carriers,
        rom,
        subject,
        canonical=canonical,
    )
    if note is not None:
        entry["note"] = note
    return entry


def _strip_entry_hashes(target):
    """Return structural signature of a table target ignoring stock/value digests."""
    return (
        tuple(
            {k: v for k, v in entry.items() if k != "values_sha256"}
            for entry in target.get("table", ())
        ),
        tuple(
            {k: v for k, v in entry.items() if k != "values_sha256"}
            for entry in target.get("axis", ())
        ),
        target.get("absent") or {},
    )


def _entry_hashes(target):
    return {
        entry["id"]: entry["values_sha256"]
        for name in ("table", "axis")
        for entry in target.get(name, ())
        if "values_sha256" in entry
    }


def tables_document(model, notes=None):
    """The document of `defs/registries/vq37-native-tables.toml`: for each target, an
    entry of every native meaning with a symbol on its layout that the image
    carries and whose effective editor policy permits publication, by address,
    and the native meanings absent there whose role is carried by another
    target in the same family, by name. Exact-code siblings whose structure
    matches their layout canonical emit compact single-hop `inherits` entries.
    `notes` gives the notes of the symbols, by default those of the files."""
    from kb.adapters import native

    chosen = native.meanings(model)
    notes = native.file_notes(model, chosen) if notes is None else notes
    layout_images = {layout.id: layout.images for layout in model.layouts.values()}
    layout_canonical = {
        layout.id: getattr(layout, "image", layout.images[0]) for layout in model.layouts.values()
    }
    document = {"schema_version": native.SCHEMA_VERSIONS[native.TABLES], "target": {}}
    resolved_targets = native.targets(model)
    root = getattr(model, "root", repo.ROOT)
    families = native._native_targets(root).table_target_families(root)
    family_of = {rom: idx for idx, family in enumerate(families) for rom in family}
    family_roles = defaultdict(set)
    for rom, layout, image in resolved_targets:
        target = {"stock_sha256": image.sha256}
        canonical = layout_canonical[layout]
        fam = family_of.get(rom)
        for name, kind in native.KINDS.items():
            entries = []
            for meaning in chosen:
                symbol = meaning.symbols.get(layout)
                if meaning.kind != kind or symbol is None:
                    continue
                if (symbol.value("editor") or {}).get("emit", True) is False:
                    continue
                carriers = symbol.props.get("images") or list(layout_images[layout])
                if rom not in carriers:
                    continue
                entries.append(
                    _table_entry(
                        meaning,
                        symbol,
                        rom,
                        image,
                        notes,
                        carriers,
                        canonical=canonical,
                        model=model,
                    )
                )
            if entries:
                target[name] = sorted(entries, key=lambda entry: entry["address"])
                family_roles[fam].update(entry["id"] for entry in entries)
        document["target"][rom] = target
    for rom, layout, _image in resolved_targets:
        roles = family_roles[family_of.get(rom)]
        absent = {}
        for meaning in chosen:
            if meaning.name not in roles:
                continue
            status = meaning.statuses.get(layout)
            if status is not None and status.state == "absent":
                absent[meaning.name] = status.props["note"]
        if absent:
            document["target"][rom]["absent"] = dict(sorted(absent.items()))

    # Compact exact-code siblings against their layout canonical via single-hop inherits.
    full_targets = document["target"]
    base_sigs = {}
    base_hashes = {}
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
        compact = {"inherits": canonical, "stock_sha256": sibling["stock_sha256"]}
        if diff_hashes:
            compact["values_sha256"] = diff_hashes
        full_targets[rom] = compact
    return document


def fuel_cut_document(model):
    """The document of `defs/registries/vq37-native-fuel-cut.toml`: for each target, the
    fuel-cut symbols of its layout, the call and the scheduler word from their
    evidence, the values from the image, and the pointer bindings from the
    evidence of the reader links to the predicate function. Exact-code siblings
    matching their layout canonical emit compact single-hop `inherits` entries."""
    from kb.adapters import native

    by_key = {meaning.key: meaning for meaning in model.meanings}
    layout_canonical = {
        layout.id: getattr(layout, "image", layout.images[0]) for layout in model.layouts.values()
    }
    document = {"schema_version": native.SCHEMA_VERSIONS[native.FUEL_CUT], "target": {}}
    fc_roms = native._native_targets(model.root).fuel_cut_targets(model.root)
    for rom, layout, image in native.targets(model, fc_roms):
        subject = f"target.{rom}"
        found = {}
        for name, key in FUEL_CUT_MEANINGS:
            meaning = by_key.get(key)
            symbol = meaning.symbols.get(layout) if meaning is not None else None
            if symbol is None:
                raise repo.KbError(f"{subject}: {key} has no symbol on {layout}", code=3)
            found[name] = symbol
        function, coordinator = found["function_address"], found["coordinator_address"]
        axis = _axis(found["curves_address"].meaning, layout, "x", subject, model=model)
        if axis is None:
            raise repo.KbError(f"{subject}: the curves have no x axis on {layout}", code=3)
        found["axis_address"] = axis
        has_l0 = repo.has_l0(model.layouts.get(layout))
        calls = [
            item
            for item in function.evidence
            if item.get("kind") == "l0"
            and isinstance(item.get("value"), int)
            and _site(item, layout) is not None
        ]
        if not calls and not has_l0:
            calls = [
                item
                for item in function.evidence
                if item.get("kind") == "rom-bytes"
                and item.get("key") == "predicate_call"
                and isinstance(item.get("count"), int)
                and _site(item, layout) is not None
            ]
        words = [
            item
            for item in coordinator.evidence
            if item.get("kind") == "rom-bytes"
            and item.get("value") == f"{coordinator.address:08x}"
            and _site(item, layout) is not None
        ]
        if len(calls) != 1 or len(words) != 1:
            raise repo.KbError(
                f"{subject}: {len(calls)} predicate calls and {len(words)} "
                "scheduler words on the layout",
                code=3,
            )
        [call], [word] = calls, words
        site = _site(call, layout)
        data = native._image(image.path)
        if has_l0:
            size, digest = repo.signatures(layout, model.root)[function.address]
        else:
            matches = [
                item
                for item in function.evidence
                if (
                    item.get("kind") == "byte-identical"
                    or (item.get("kind") == "masked-match" and item.get("sha256"))
                )
                and _site(item, layout) == function.address
            ]
            if len(matches) != 1:
                raise repo.KbError(
                    f"{subject}: non-L0 fuel-cut function needs one byte-identical or "
                    "hashed masked-match donor evidence",
                    code=3,
                )
            donor_layout, donor_addr = match.location(matches[0]["to"])
            donor_size, donor_digest = repo.signatures(donor_layout, model.root)[donor_addr]
            match_val = matches[0].get("value")
            size = match_val.get("size", donor_size) if isinstance(match_val, dict) else donor_size
            digest = (
                donor_digest if matches[0].get("kind") == "byte-identical" else matches[0]["sha256"]
            )
            if (
                native.hashlib.sha256(data[function.address : function.address + size]).hexdigest()
                != digest
            ):
                raise repo.KbError(
                    f"{subject}: function bytes at {function.address:08x} differ from expected digest",
                    code=3,
                )
        bit_items = {item["name"]: item for item in found["state_address"].value("bit")}
        masks = {name: 1 << item["bit"] for name, item in bit_items.items()}
        armed_offset = bit_items.get("armed", {}).get("offset", 0)
        values = {}
        for name, key, _ in native.FUEL_CUT_DATA:
            symbol = found[name]
            count = (
                symbol.value("points")
                if symbol.kind == "axis"
                else symbol.value("cols") * symbol.value("rows")
            )
            values[key] = native._values(data, symbol.address, symbol.value("storage"), count)
        ordinal = call["count"] if call.get("kind") == "rom-bytes" else call["value"]
        target = {
            "stock_sha256": image.sha256,
            "function_size": size,
            "function_sha256": digest,
            "coordinator_pointer_site": _site(word, layout),
            "coordinator_predicate_ordinal": ordinal,
            "predicate_call_site": site,
            "predicate_instruction_ordinal": (site - coordinator.address) // 2,
            "state_active_mask": masks["active"],
            "state_armed_mask": masks["armed"],
            **{name: symbol.address for name, symbol in found.items()},
            **(
                {"state_armed_address": found["state_address"].address + armed_offset}
                if armed_offset
                else {}
            ),
            **values,
            "delay_calibration_value": values["delay_calibration_value"][0],
            **_function_bindings(model, function, layout, data),
            "evidence": call["note"],
        }
        canonical = layout_canonical[layout]
        if (
            rom != canonical
            and canonical in document["target"]
            and "inherits" not in document["target"][canonical]
        ):
            base = document["target"][canonical]
            static_keys = set(target) - {"stock_sha256"} - native.FUEL_CUT_VALUE_KEYS
            base_static_keys = set(base) - {"stock_sha256"} - native.FUEL_CUT_VALUE_KEYS
            if static_keys == base_static_keys and all(target[k] == base[k] for k in static_keys):
                compact = {"inherits": canonical, "stock_sha256": target["stock_sha256"]}
                for key in (
                    "delay_calibration_value",
                    "axis_values",
                    "caps_values",
                    "curve_values",
                ):
                    if target[key] != base[key]:
                        compact[key] = target[key]
                target = compact
        document["target"][rom] = target
    return document


def _function_bindings(model, function, layout, data):
    """The pointer bindings of the predicate function on a layout: the evidence
    of the reader links to its meaning without a role, by site. A ROM pointer
    takes its target from the stock word at the site, which may address a row
    inside the storage of the owner."""
    from kb.adapters import native

    found = {name: [] for name in native.BINDINGS}
    for link in model.links:
        if link.type != "reader" or link.to is not function.meaning or link.roles:
            continue
        group = next(name for name, kinds in native.BINDINGS.items() if link.owner.kind in kinds)
        for item in link.evidence:
            site = _site(item, layout)
            if site is None:
                continue
            symbol = link.owner.symbols[layout]
            target = symbol.address
            if group == "pointer_bindings":
                target = int.from_bytes(data[site : site + 4], "big")
                size = match.storage_size(symbol) or 1
                if not symbol.address <= target < symbol.address + size:
                    raise repo.KbError(
                        f"the word {target:08x} at {layout}:{site:08x} lies "
                        f"outside the storage of {link.owner.key}",
                        code=3,
                    )
            found[group].append({"site": site, "target": target})
    return {name: sorted(items, key=lambda item: item["site"]) for name, items in found.items()}
