"""Native meanings and symbols (tools/kb/SPEC.md, sections 7.2 and 7.3).

`tools/kb/projections.toml` registers their generated native registries.

The table registry also covers SH7058 (8MFK/9MFK) and SH705828N images for
target-native tables that their relocated JK08A definition cannot state, such
as word curves on an explicit axis; the fuel-cut registry covers the VQ37VHR
images only.

- Each table and axis entry of `defs/registries/vq37-native-tables.toml` gives a `tbl`
  or `axis` symbol on the layout of its target image, and its id joins the
  symbols of every target into one meaning with the strength of a native
  table id and names it. The meaning takes `home` from the first target that
  carries the id. Geometry, scale, level, `semantics` as `summary`, and
  `[editor]` are keys of the symbol, which the meaning lifts from its home
  symbol, so a target whose text differs keeps its summary as an override;
  the images of one layout state one `semantics` text. `note` becomes the
  note of the symbol, prefixed with its image where the images of one layout
  state different text. An entry that only some images of a layout carry
  gives the symbol `images`.
- `values_sha256` must equal the digest of the block of the image that the
  geometry and the storage of the entry give.
- A pointer binding gives the symbol `l0` evidence at its site, or `indirect`
  evidence with mode `base` and the offset as `value` where the accessor
  displaces the literal, and a `reader` link to the accessor with the same
  evidence. The accessor takes `l0` identity evidence at the first census
  call of its layout that it makes with an entry bound to it as an operand.
  `axis_x` and `axis_y` give `axis` links with `l0` evidence at the first
  census call of the layout that passes the entry and the axis.
- `[target.<ROM>.absent]` gives the meaning of each id the status `absent`
  with `l0` evidence at each function entry of the layout that its text
  names, or else `registry` evidence.
- Each target of `defs/registries/vq37-native-fuel-cut.toml` gives the `fn`, `ram`,
  `tbl`, and `axis` symbols of its fuel-cut mechanism, joined across targets
  by registry key, and the state byte names its armed and active bits. The
  call site gives the predicate function `l0` evidence with the ordinal of
  the predicate in the coordinator as `value` and the target's `evidence` as
  `note`; the site lies the instruction ordinal of the call from the
  coordinator entry. The scheduler word gives the coordinator `rom-bytes`
  evidence with the coordinator address as `value`. Each datum takes `l0`
  evidence at the first instruction of the function body whose L0
  references hold its address. The curves take the axis as their `x` axis,
  with `l0` evidence at the first census call of the layout that passes
  both. The values of the axis, the caps, the curves, and the delay
  calibration must equal the image bytes, and their number gives the
  geometry of their symbols. Each pointer binding gives the symbol at its
  target `l0` evidence at its site and a `reader` link to the predicate
  function. The function size and digest must equal L0, and the targets of
  the images of one layout state one evidence text.
- The stock digest of every target must equal the image catalog.
- `render_tables` and `render_fuel_cut` write a registry document in the
  form of its file: targets, entries, and absent ids in document order, the
  keys of an entry in a fixed order, and addresses as eight uppercase
  hexadecimal digits. The files list the entries of a target by address,
  the pointer bindings of an entry by site and offset, and the absent ids by
  name.

The compiler leaves out this adapter (`adapters.CONVERTED`), so this module
is no compiler input, and `kb.convert` runs `declare` and `relate` to compile
the model before the conversion. `tables` and `fuel_cut` render the files as
projections of the model. The tables list for each target an entry of every
`tbl` and `axis` meaning with `[editor]` whose home is the layout of a
target, where the image carries its symbol: the keys of the symbol, the
pointer bindings from the evidence of its `reader` links with the role
`accessor`, the axes from its `axis` links that the layout states, the note
from the file entry of the symbol, and `values_sha256` from the image; and
the meanings absent on the layout. The fuel cut lists for each target the
symbols of the fuel-cut meanings on its layout, the call and the scheduler
word from their evidence, the masks from the bits of the state, the values
from the image by the geometry of their symbols, the size and the digest of
the function from L0, and the pointer bindings from the evidence of the
`reader` links to the function that carry no role.
"""

import hashlib
import importlib.util
import re
import sys
import tomllib
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from kb import derive, l0, match, repo, sites, store, vocab

NATIVE_TARGETS = Path("tools/mapkit/native_targets.py")
TABLES = Path("defs/registries/vq37-native-tables.toml")
FUEL_CUT = Path("defs/registries/vq37-native-fuel-cut.toml")
SCHEMA_VERSIONS = {TABLES: 4, FUEL_CUT: 1}
KINDS = {"table": "tbl", "axis": "axis"}
EDITOR = (
    "name",
    "category",
    "order",
    "format",
    "fine",
    "coarse",
    "mask",
    "constant_content",
    "static_axis",
    "static_axis_name",
    "static_axis_x",
    "static_axis_x_name",
    "static_axis_y",
    "static_axis_y_name",
)
# Symbol keys and the entry keys that state them.
GEOMETRY = {
    "tbl": (("cols", "width"), ("rows", "height")),
    "axis": (("points", "length"), ("quantity", "kind")),
}
KEYS = (
    ("unit", "units"),
    ("scale", "scale_expr"),
    ("to_raw", "to_byte"),
    ("scale_level", "scale_conf"),
    ("level", "confidence"),
    ("summary", "semantics"),
)
# The axis entries of the registry state no semantics; the meaning keeps its
# summary.
SYMBOL_KEYS = {"tbl": KEYS, "axis": tuple(pair for pair in KEYS if pair[0] != "summary")}
ENTRY_KEYS = frozenset(
    {
        "id",
        "address",
        "width",
        "height",
        "length",
        "kind",
        "storagetype",
        "values_sha256",
        "pointer_bindings",
        "axis_x",
        "axis_y",
        "note",
        *EDITOR,
        *(source for _, source in KEYS),
    }
)
TARGET_KEYS = frozenset({"stock_sha256", *KINDS, "absent"})
INHERITED_TABLE_KEYS = frozenset({"inherits", "stock_sha256", "values_sha256"})
FUEL_CUT_VALUE_KEYS = frozenset(
    {
        "delay_calibration_value",
        "axis_values",
        "caps_values",
        "curve_values",
    }
)
FUNCTION = re.compile(r"\bFUN_([0-9A-Fa-f]{8})\b")
# Fuel-cut keys that give symbols, with their kind; None takes the kind of the
# address space.
FUEL_CUT_SYMBOLS = (
    ("function_address", "fn"),
    ("coordinator_address", "fn"),
    ("selector_address", None),
    ("rpm_address", None),
    ("state_address", None),
    ("delay_address", None),
    ("delay_calibration_address", "tbl"),
    ("caps_address", "tbl"),
    ("curves_address", "tbl"),
    ("axis_address", "axis"),
)
BITS = (("state_armed_mask", "armed"), ("state_active_mask", "active"))
# Fuel-cut data with the key of its values and their storage.
FUEL_CUT_DATA = (
    ("axis_address", "axis_values", "uint16"),
    ("caps_address", "caps_values", "uint16"),
    ("curves_address", "curve_values", "uint16"),
    ("delay_calibration_address", "delay_calibration_value", "uint8"),
)
BINDINGS = {"pointer_bindings": ("tbl", "axis", "const"), "ram_pointer_bindings": ("ram", "reg")}
FUEL_CUT_KEYS = frozenset(
    {
        "inherits",
        "stock_sha256",
        "function_size",
        "function_sha256",
        "coordinator_pointer_site",
        "coordinator_predicate_ordinal",
        "predicate_call_site",
        "predicate_instruction_ordinal",
        "delay_calibration_value",
        "axis_values",
        "caps_values",
        "curve_values",
        "evidence",
        "state_armed_address",
        *(name for name, _ in FUEL_CUT_SYMBOLS),
        *(name for name, _ in BITS),
        *BINDINGS,
    }
)


def inputs(root):
    return [TABLES.as_posix(), FUEL_CUT.as_posix()]


def declare(b, root):
    catalog = repo.images(root)
    declare_tables(b, _document(b, root, TABLES), TABLES.as_posix(), catalog)
    declare_fuel_cut(b, root, _document(b, root, FUEL_CUT), FUEL_CUT.as_posix(), catalog)


def _document(b, root, path):
    document = tomllib.loads((root / path).read_text(encoding="utf-8"))
    version = document.get("schema_version")
    if version != SCHEMA_VERSIONS[path]:
        b.issue(
            "schema",
            path.as_posix(),
            "schema_version",
            f"schema_version {version!r}; the adapter reads {SCHEMA_VERSIONS[path]}",
        )
    return document


def _location(layout, address):
    return f"{layout}:{address:08x}"


@lru_cache(maxsize=32)
def _image(path):
    return path.read_bytes()


def _values(data, address, storage, count):
    """`count` unsigned big-endian elements of `storage` at an address."""
    width = match.STORAGE_BYTES[storage]
    return [
        int.from_bytes(data[address + width * index : address + width * (index + 1)], "big")
        for index in range(count)
    ]


# Operand columns of the accessor census.
OPERANDS = ("bt_r4", "bt_r5", "bt_r6", "df_r4", "df_r5", "df_r6", "df_r7")


@lru_cache(maxsize=16)
def census(layout, root=repo.ROOT):
    """(callsite, accessor, operands) of every census call of a layout, by
    callsite."""
    base = root / repo.L0 / layout
    calls = []
    for kernel in l0.census(layout, root).kernels:
        for row in derive.read_rows(base / l0.Census.file(kernel)):
            calls.append(
                (
                    int(row["callsite"], 16),
                    int(row["accessor"], 16),
                    frozenset(int(row[column], 16) for column in OPERANDS if row[column]),
                )
            )
    return tuple(sorted(calls))


def census_call(layout, root, operands, accessor=None):
    """The `l0` identity item at the first census call of a layout that passes
    every address of `operands`, or, with `accessor`, that the accessor makes
    with one of them; None when no call does."""
    for site, caller, passed in census(layout, root):
        if (accessor is None and operands <= passed) or (caller == accessor and operands & passed):
            return {"kind": "l0", "supports": "identity", "at": _location(layout, site)}
    return None


def _targets(b, src, document, catalog, known):
    """(ROM, layout, target) of each target in file order."""
    layout_of = {rom: layout.id for layout in b.layouts.values() for rom in layout.images}
    for rom, target in document.get("target", {}).items():
        subject = f"target.{rom}"
        layout = layout_of.get(rom)
        if layout is None:
            b.issue("schema", src, subject, "no layout holds the image")
            continue
        for key in sorted(set(target) - known):
            b.issue("schema", src, subject, f"unknown key {key}")
        image = catalog.get(rom)
        if image is None or target.get("stock_sha256") != image.sha256:
            b.issue("audit", src, subject, "stock_sha256 disagrees with the image catalog")
        yield rom, layout, target


# Native tables -------------------------------------------------------------


def _expand_table_targets(b, src, document):
    """Resolve single-hop `inherits` table targets against their standalone base."""
    raw = document.get("target", {})
    expanded = {}
    for rom, target in raw.items():
        if not isinstance(target, dict) or "inherits" not in target:
            expanded[rom] = target
            continue
        subject = f"target.{rom}"
        for key in sorted(set(target) - INHERITED_TABLE_KEYS):
            b.issue("schema", src, subject, f"unknown key {key}")
        base_rom = target.get("inherits")
        base = raw.get(base_rom)
        if base_rom == rom or not isinstance(base, dict) or "inherits" in base:
            b.issue(
                "schema", src, f"{subject}.inherits", f"invalid single-hop base target {base_rom!r}"
            )
            continue
        overrides = target.get("values_sha256") or {}
        merged = {"stock_sha256": target.get("stock_sha256")}
        for kind_key in KINDS:
            if kind_key in base:
                merged[kind_key] = [
                    {**entry, "values_sha256": overrides.get(entry["id"], entry["values_sha256"])}
                    if "values_sha256" in entry
                    else dict(entry)
                    for entry in base[kind_key]
                ]
        if "absent" in base:
            merged["absent"] = dict(base["absent"])
        expanded[rom] = merged
    return {"schema_version": document.get("schema_version"), "target": expanded}


def _expand_fuel_cut_targets(b, src, document):
    """Resolve single-hop `inherits` fuel-cut targets against their standalone base."""
    raw = document.get("target", {})
    expanded = {}
    for rom, target in raw.items():
        if not isinstance(target, dict) or "inherits" not in target:
            expanded[rom] = target
            continue
        subject = f"target.{rom}"
        base_rom = target.get("inherits")
        base = raw.get(base_rom)
        if base_rom == rom or not isinstance(base, dict) or "inherits" in base:
            b.issue(
                "schema", src, f"{subject}.inherits", f"invalid single-hop base target {base_rom!r}"
            )
            continue
        expanded[rom] = {
            **base,
            **{k: v for k, v in target.items() if k != "inherits"},
        }
    return {"schema_version": document.get("schema_version"), "target": expanded}


def declare_tables(b, document, src, catalog):
    pending = b.stash.setdefault(__name__, [])
    document = _expand_table_targets(b, src, document)
    targets = list(_targets(b, src, document, catalog, TARGET_KEYS))
    found = defaultdict(list)
    for rom, layout, target in targets:
        for name, kind in KINDS.items():
            for entry in target.get(name, ()):
                subject = f"target.{rom}.{name}.{entry.get('id')}"
                for key in sorted(set(entry) - ENTRY_KEYS):
                    b.issue("schema", src, subject, f"unknown key {key}")
                found[(kind, entry["id"])].append((rom, layout, entry))
    kinds = defaultdict(set)
    for kind, name in found:
        kinds[name].add(kind)
    for (kind, name), entries in found.items():
        _declare_id(b, src, kind, name, entries, pending, catalog)
    for rom, layout, target in targets:
        for name, text in target.get("absent", {}).items():
            subject = f"target.{rom}.absent.{name}"
            if len(kinds.get(name, ())) != 1:
                b.issue(
                    "schema", src, subject, "no single table or axis of a target carries the id"
                )
                continue
            _declare_absent(b, src, subject, (*kinds[name], "native", name), layout, text)


def _declare_id(b, src, kind, name, entries, pending, catalog):
    group = (kind, "native", name)
    _, home, _ = entries[0]
    b.name(group, name, "native", src)
    b.props(group, {"home": home}, src)
    carried = defaultdict(list)
    for rom, layout, entry in entries:
        carried[(layout, entry["address"])].append((rom, entry))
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
        props = {"note": notes} if notes else {}
        if set(own) != set(b.layouts[layout].images):
            props["images"] = [rom for rom in b.layouts[layout].images if rom in own]
        key = b.symbol(layout, kind, address, src, group=group, props=props, strength="native")
        for rom, entry in images:
            b.keys(key, _keys(kind, entry), src)
            if (
                "values_sha256" in entry
                and _digest(kind, entry, catalog.get(rom)) != entry["values_sha256"]
            ):
                b.issue(
                    "audit",
                    src,
                    f"target.{rom}.{name}",
                    "values_sha256 differs from the digest of the image block",
                )
            for binding in entry.get("pointer_bindings", ()):
                item = _binding(layout, binding)
                b.symbol(layout, kind, address, src, evidence=[item])
                pending.append(("reader", key, binding["accessor"], item, src))
            for slot in ("x", "y"):
                if f"axis_{slot}" in entry:
                    pending.append(("axis", key, slot, entry[f"axis_{slot}"], src))


def _keys(kind, entry):
    keys = {name: entry.get(source) for name, source in GEOMETRY[kind] + KEYS}
    keys["storage"] = vocab.storage(entry.get("storagetype"))
    editor = {name: entry[name] for name in EDITOR if name in entry}
    if editor:
        keys["editor"] = editor
    return {name: value for name, value in keys.items() if value not in (None, "")}


def _digest(kind, entry, image):
    """The digest of the image block of an entry, or None without the image or
    the geometry."""
    storage = vocab.storage(entry.get("storagetype"))
    count = (
        entry.get("length")
        if kind == "axis"
        else (entry.get("width") or 0) * (entry.get("height") or 0)
    )
    if image is None or storage not in match.STORAGE_BYTES or not count:
        return None
    start = entry["address"]
    return hashlib.sha256(
        _image(image.path)[start : start + count * match.STORAGE_BYTES[storage]]
    ).hexdigest()


def _notes(images):
    """Notes of one symbol from the notes of its images: a text that every
    image states alike once, and otherwise each image's text after its name."""
    texts = [(rom, entry.get("note")) for rom, entry in images]
    if len({text for _, text in texts}) == 1:
        return [text for _, text in texts[:1] if text]
    return [f"{rom}: {text}" for rom, text in texts if text]


def _binding(layout, binding):
    """The evidence of a pointer binding: the literal at its site names the
    entry, or a base that the accessor displaces by `offset`."""
    at = _location(layout, binding["site"])
    if binding.get("offset"):
        return {
            "kind": "indirect",
            "supports": "identity",
            "at": at,
            "mode": "base",
            "value": binding["offset"],
        }
    return {"kind": "l0", "supports": "identity", "at": at}


def _declare_absent(b, src, subject, group, layout, text):
    evidence = []
    for match in dict.fromkeys(FUNCTION.findall(text)):
        address = int(match, 16)
        if b.is_function(layout, address):
            evidence.append(
                {"kind": "l0", "supports": "identity", "at": _location(layout, address)}
            )
        else:
            b.issue(
                "references",
                src,
                subject,
                f"FUN_{match} is no function entry of l0/{layout}/funcs.csv",
            )
    if not evidence:
        evidence = [{"kind": "registry", "supports": "identity", "path": src, "key": subject}]
    b.status(group, layout, "absent", src, props={"note": text}, evidence=evidence)


# Fuel cut ------------------------------------------------------------------


def declare_fuel_cut(b, root, document, src, catalog):
    pending = b.stash.setdefault(__name__, [])
    document = _expand_fuel_cut_targets(b, src, document)
    signatures = {}
    evidence = {}
    for rom, layout, target in _targets(b, src, document, catalog, FUEL_CUT_KEYS):
        subject = f"target.{rom}"
        if evidence.setdefault(layout, target["evidence"]) != target["evidence"]:
            b.issue(
                "schema",
                src,
                f"{subject}.evidence",
                "the targets of one layout state different evidence texts",
            )
        keys = {}
        for name, kind in FUEL_CUT_SYMBOLS:
            address = target[name]
            kind = kind or b.data_kind(layout, address)
            if kind is None:
                b.issue(
                    "symbols",
                    src,
                    f"{subject}.{name}",
                    "an address outside RAM and the peripherals",
                )
                continue
            keys[name] = b.symbol(layout, kind, address, src, group=(kind, "fuel-cut", name))
        has_l0 = repo.has_l0(b.layouts.get(layout))
        if has_l0:
            if layout not in signatures:
                signatures[layout] = repo.signatures(layout, root)
            stated = (target["function_size"], target["function_sha256"])
            if signatures[layout].get(target["function_address"]) != stated:
                b.issue(
                    "audit",
                    src,
                    subject,
                    "function_size and function_sha256 disagree with "
                    f"l0/{layout}/function_signatures.csv",
                )
        else:
            image = catalog.get(rom)
            if image is not None:
                data = _image(image.path)
                fn_start = target["function_address"]
                fn_end = fn_start + target["function_size"]
                if (
                    fn_end > len(data)
                    or hashlib.sha256(data[fn_start:fn_end]).hexdigest()
                    != target["function_sha256"]
                ):
                    b.issue(
                        "audit",
                        src,
                        subject,
                        "function_size and function_sha256 disagree with "
                        f"the stock binary of {rom}",
                    )
        bits = []
        for name, bit in BITS:
            mask = target[name]
            if mask <= 0 or mask & (mask - 1):
                b.issue("schema", src, f"{subject}.{name}", f"mask {mask:#x} holds no single bit")
                continue
            entry = {"bit": mask.bit_length() - 1, "name": bit}
            if bit == "armed" and "state_armed_address" in target:
                entry["offset"] = target["state_armed_address"] - target["state_address"]
            bits.append(entry)
        if "state_address" in keys and bits:
            b.keys(keys["state_address"], {"bit": sorted(bits, key=lambda item: item["bit"])}, src)
        function = keys["function_address"]
        site = target["predicate_call_site"]
        if site != target["coordinator_address"] + 2 * target["predicate_instruction_ordinal"]:
            b.issue(
                "schema",
                src,
                f"{subject}.predicate_call_site",
                "the call site is not "
                "predicate_instruction_ordinal instructions from the coordinator entry",
            )
        b.symbol(
            layout,
            "fn",
            function.address,
            src,
            evidence=[
                {
                    "kind": "l0",
                    "supports": "identity",
                    "at": _location(layout, site),
                    "value": target["coordinator_predicate_ordinal"],
                    "note": target["evidence"],
                }
            ],
        )
        b.symbol(
            layout,
            "fn",
            target["coordinator_address"],
            src,
            evidence=[
                {
                    "kind": "rom-bytes",
                    "supports": "identity",
                    "at": _location(layout, target["coordinator_pointer_site"]),
                    "value": f"{target['coordinator_address']:08x}",
                }
            ],
        )
        _declare_data(b, src, subject, rom, target, keys, catalog)
        if has_l0:
            body = sites.bodies(layout, root).get(function.address, ())
            found = sites.references(layout, root)
            for name, key in keys.items():
                if key.kind == "fn":
                    continue
                reference = next(
                    (site for site in body if key.address in found.get(site, ())), None
                )
                if reference is None:
                    b.issue(
                        "references",
                        src,
                        f"{subject}.{name}",
                        f"the function body holds no reference to {key.address:08x}",
                    )
                    continue
                b.symbol(
                    layout,
                    key.kind,
                    key.address,
                    src,
                    evidence=[
                        {"kind": "l0", "supports": "identity", "at": _location(layout, reference)}
                    ],
                )
        if "curves_address" in keys and "axis_address" in keys:
            curves, axis = keys["curves_address"], keys["axis_address"]
            item = census_call(layout, root, {curves.address, axis.address}) if has_l0 else None
            if has_l0 and item is None:
                b.issue(
                    "references",
                    src,
                    f"{subject}.axis_address",
                    f"no census call of {layout} passes the curves and the axis",
                )
            b.link(
                curves, "axis", axis, src, props={"slot": "x"}, evidence=[item] if item else None
            )
        for name, kinds in BINDINGS.items():
            for binding in target.get(name, ()):
                item = {
                    "kind": "l0",
                    "supports": "identity",
                    "at": _location(layout, binding["site"]),
                }
                pending.append(("binding", layout, binding["target"], kinds, function, item, src))


def _declare_data(b, src, subject, rom, target, keys, catalog):
    """The geometry of the fuel-cut data from the number of their values,
    which must equal the image bytes."""
    points = len(target["axis_values"])
    if not points or len(target["curve_values"]) % points:
        b.issue(
            "schema",
            src,
            f"{subject}.curve_values",
            "the curve values fill no whole number of rows over the axis",
        )
        return
    geometry = {
        "axis_address": {"points": points},
        "caps_address": {"cols": len(target["caps_values"]), "rows": 1},
        "curves_address": {"cols": points, "rows": len(target["curve_values"]) // points},
        "delay_calibration_address": {"cols": 1, "rows": 1},
    }
    image = catalog.get(rom)
    for name, values, storage in FUEL_CUT_DATA:
        stated = target[values] if isinstance(target[values], list) else [target[values]]
        if (
            image is not None
            and _values(_image(image.path), target[name], storage, len(stated)) != stated
        ):
            b.issue("audit", src, f"{subject}.{values}", "differs from the image bytes")
        if name in keys:
            b.keys(keys[name], {**geometry[name], "storage": storage}, src)


# Relations -----------------------------------------------------------------


def relate(b, root):
    pending = b.stash.get(__name__, ())
    bound = defaultdict(set)
    for entry in pending:
        if entry[0] == "reader":
            _, key, accessor, _, _ = entry
            bound[(key.layout, accessor)].add(key.address)
    for entry in pending:
        if entry[0] == "reader":
            _, key, accessor, item, src = entry
            has_l0 = repo.has_l0(b.layouts.get(key.layout))
            if not has_l0:
                continue
            to = b.resolve(key.layout, accessor, ("fn",), src)
            if to is None:
                b.issue("references", src, key.key, f"accessor {accessor:08x} is no function entry")
                continue
            call = census_call(key.layout, root, bound[(key.layout, accessor)], accessor)
            if call is None:
                b.issue(
                    "references",
                    src,
                    to.key,
                    "no census call of the accessor passes an entry bound to it",
                )
            b.symbol(key.layout, "fn", accessor, src, evidence=[call] if call else None)
            b.link(key, "reader", to, src, props={"role": "accessor"}, evidence=[item])
        elif entry[0] == "axis":
            _, key, slot, address, src = entry
            to = b.resolve(key.layout, address, ("axis",), src)
            if to is None:
                b.issue("references", src, key.key, f"axis_{slot} {address:08x} is no axis")
                continue
            has_l0 = repo.has_l0(b.layouts.get(key.layout))
            call = census_call(key.layout, root, {key.address, address}) if has_l0 else None
            if has_l0 and call is None:
                b.issue(
                    "references",
                    src,
                    key.key,
                    f"no census call of {key.layout} passes it with axis_{slot} {address:08x}",
                )
            b.link(key, "axis", to, src, props={"slot": slot}, evidence=[call] if call else None)
        else:
            _, layout, address, kinds, function, item, src = entry
            datum = b.resolve(layout, address, kinds, src)
            if datum is None:
                b.issue(
                    "references",
                    src,
                    _location(layout, address),
                    f"a pointer binding of {function.key} names no {'/'.join(kinds)}",
                )
                continue
            b.symbol(layout, datum.kind, datum.address, src, evidence=[item])
            b.link(datum, "reader", function, src, evidence=[item])


# Rendering and projections -------------------------------------------------

from kb.adapters._native_project import (  # noqa: E402, F401
    AXIS_ORDER,
    CURVE_ROW,
    ENTRY_ADDRESSES,
    FUEL_CUT_MEANINGS,
    FUEL_CUT_ORDER,
    STORAGE_TYPES,
    TABLE_ORDER,
    _accessor_bindings,
    _address,
    _axis,
    _bin_reader_donors,
    _entry_hashes,
    _entry_value,
    _function_bindings,
    _known,
    _load_native_targets_cached,
    _native_targets,
    _note,
    _plain,
    _pointer,
    _site,
    _string,
    _strip_entry_hashes,
    _table_entry,
    file_notes,
    fuel_cut,
    fuel_cut_document,
    meanings,
    render_fuel_cut,
    render_tables,
    tables,
    tables_document,
    targets,
)


def __getattr__(name):
    # Target images in canonical layout order, lazily expanded from
    # tools/mapkit/native_targets.py + rom-images/homology.toml so isolated
    # `kb` checkouts without `tools/mapkit` can import `kb.adapters.native`.
    if name == "FUEL_CUT_TARGETS":
        return _native_targets().fuel_cut_targets()
    if name == "TARGETS":
        return _native_targets().table_targets()
    if name == "TABLE_TARGET_FAMILIES":
        return _native_targets().table_target_families()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
