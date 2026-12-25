"""Serialize the JK08A ledger projections and curated aliases from native owners."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Mapping
from typing import TYPE_CHECKING

from kb import compile as kb_compile
from kb import match, repo, store, tokens, vocab
from kb.adapters import curated, ledgers
from kb.model import SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet
    from pathlib import Path

    from kb.model import Link, Meaning, Model, Symbol

    Lookup = tuple[dict[str, Meaning], dict[int, list[Link]], dict[str, Meaning]]

HEADERS = {
    "funcs": (
        "addr,role,semantics,contract,contract_conf,contract_evidence,confidence,evidence,note"
    ),
    "vars": "addr,semantics,units,confidence,evidence,note",
    "findings": (
        "addr,family,width,height,storagetype,accessor,confidence,evidence,"
        "role,semantics,units,scale_expr,to_byte,scale_conf,scale_evidence,note"
    ),
    "axes": "addr,kind,units,scale_expr,to_byte,scale_conf,scale_evidence,note",
    "dtc": (
        "index,dtc,record_addr,attribute_addr,stock_attribute,disabled_attribute,"
        "group,confidence,note,evidence"
    ),
    "diagnostic-bindings": (
        "id,kind,firmware_label,firmware_addr,diagnostic_label,diagnostic_key,"
        "source_claim_label,source_claim_id,confidence,applicability,rom_scope,"
        "priority,evidence,note"
    ),
    "curated": "addr,name,note",
}
CURATED_HEADER = """# Curated function names of layout 7mfk, whose L0 image is JK08A.
# RenameFuncs.java applies them to a Ghidra program of the layout; the Memgraph
# loaders and the ROM atlas read them with tools/rom_sources.py.
# Format: addr,name,note (addr is eight hexadecimal digits; note becomes the
# function plate comment and holds no comma).
"""
PLACEMENT = ("addr", "record_addr", "index", "attribute_addr", "stock_attribute")
COLUMNS = {
    "semantics": "summary",
    "units": "unit",
    "confidence": "level",
    "contract_conf": "contract_level",
    "family": "access",
    "width": "cols",
    "height": "rows",
    "storagetype": "storage",
    "kind": "quantity",
    "scale_expr": "scale",
    "to_byte": "to_raw",
    "scale_conf": "scale_level",
    "dtc": "code",
    "disabled_attribute": "disabled",
}
LABELS = {"fn": "Func", "ram": "Reg", "reg": "Reg", "tbl": "Map", "axis": "Axis"}
REGISTRY_KINDS = {
    "funcs": ("fn",),
    "vars": ("ram", "reg"),
    "findings": ("tbl",),
    "axes": ("axis",),
    "dtc": ("dtc",),
    "curated": ("fn",),
    "diagnostic-bindings": tuple(LABELS),
}


def subject(model: Model, registry: str, row: Mapping[str, str]) -> Symbol:
    """The reviewed symbol a source row places."""
    if registry == "diagnostic-bindings":
        address = int(row["firmware_addr"], 16)
        kinds = ledgers.LEGACY_KINDS[row["firmware_label"]]
        return next(
            model.symbols[SymbolKey(ledgers.LAYOUT, kind, address)]
            for kind in kinds
            if SymbolKey(ledgers.LAYOUT, kind, address) in model.symbols
        )
    kind = {"funcs": "fn", "findings": "tbl", "axes": "axis", "dtc": "dtc"}.get(registry)
    address = int(row["record_addr"] if registry == "dtc" else row["addr"], 16)
    if kind is not None:
        return model.symbols[SymbolKey(ledgers.LAYOUT, kind, address)]
    return next(
        model.symbols[SymbolKey(ledgers.LAYOUT, kind, address)]
        for kind in ("ram", "reg")
        if SymbolKey(ledgers.LAYOUT, kind, address) in model.symbols
    )


def _offset(symbol: Symbol, address: str, value: object, text: object) -> str:
    """The selected spelling of a numeric offset, validated against its fact."""
    resolved = str(value) if text is None else text
    if (
        not isinstance(resolved, str)
        or not tokens.INDIRECT_BASE.fullmatch(address + "+" + resolved)
        or int(resolved, 16 if resolved.startswith("0x") else 10) != value
    ):
        raise KbError(f"{symbol.key.key}: ledger offset spelling disagrees with its value", code=3)
    return resolved


def _trace_terminal(
    model: Model,
    item: Mapping[str, object],
    meaning_index: Mapping[str, Meaning] | None,
) -> str:
    to = item["to"]
    if isinstance(to, SymbolKey):
        address = to.address
    elif "/" in str(to):
        name, target_kind, layout = str(to).split("/")
        if meaning_index is None:
            meaning = next(
                entry for entry in model.meanings if entry.key == f"{name}/{target_kind}"
            )
        else:
            meaning = meaning_index.get(f"{name}/{target_kind}")
            if meaning is None:
                raise StopIteration
        address = meaning.symbols[layout].address
    else:
        address = int(str(to).split(":")[1], 16)
    prop = next(key for key, value in tokens.RELIES.items() if value == item["relies"])
    return f"{item.get('note', 'trace')}:{address:08x}@{prop}"


def _static_terminal(kind: str, item: Mapping[str, object]) -> str | None:
    result: str | None = None
    if kind == "l0":
        result = "site:" + str(item["at"]).split(":")[1]
    elif kind == "rom-bytes":
        result = f"rom_const:{str(item['at']).split(':')[1]}={item['value']}"
    elif kind == "unbound-constant":
        result = f"rom_const:{item['value']}"
    elif kind in ("spec", "arithmetic", "manual", "hardware"):
        value = item.get("key", item.get("value"))
        result = "spec:" + ("hardware-results:" if kind == "hardware" else "") + str(value)
    elif kind == "registry":
        result = f"registry:{item.get('path', item.get('value'))}"
    elif kind == "test":
        result = f"test:{item['path']}#{item['key']}"
    return result


def terminal(
    model: Model,
    symbol: Symbol,
    item: Mapping[str, object],
    offset_text: object = None,
    meaning_index: Mapping[str, Meaning] | None = None,
) -> str:
    """A selected typed item as a legacy token, without granting a new claim."""
    kind = str(item["kind"])
    if kind in ("l0-context", "unverified-site"):
        if kind == "l0-context":
            failure = match.verify(model, symbol, item)
            if failure is not None:
                raise KbError(f"{symbol.key.key}: {failure}", code=3)
        return "site:" + str(item["at"]).split(":")[1]
    static = _static_terminal(kind, item)
    if static is not None:
        return static
    if kind == "indirect":
        if item.get("mode") != "base":
            raise KbError(f"{symbol.key.key}: a ledger indirect token requires mode base", code=3)
        address = str(item["at"]).split(":")[1]
        return f"indirect_base:{address}+{_offset(symbol, address, item['value'], offset_text)}"
    if kind == "trace":
        return _trace_terminal(model, item, meaning_index)
    raise KbError(f"{symbol.key.key}: no ledger token for {kind}", code=3)


def dependency(
    model: Model,
    symbol: Symbol,
    item: Mapping[str, object],
    lookup: Lookup | None = None,
) -> str:
    """Project a selected claim only while the corresponding link holds."""
    to_key = str(item["to"])
    to = (
        lookup[0].get(to_key)
        if lookup is not None
        else next((meaning for meaning in model.meanings if meaning.key == to_key), None)
    )
    if to is None or ledgers.LAYOUT not in to.symbols:
        raise KbError(
            f"{symbol.key.key}: ledger dependency {item['to']} has no 7mfk symbol", code=3
        )
    target = to.symbols[ledgers.LAYOUT]
    role, supports_val, relies_val = item["role"], item["supports"], item["relies"]
    end_val, link_type = item["end"], item["type"]
    if (
        not isinstance(role, str)
        or role not in tokens.DEPENDENCY
        or role == "trace"
        or not isinstance(supports_val, str)
        or supports_val not in tokens.SUPPORTS.values()
        or not isinstance(relies_val, str)
        or relies_val not in vocab.RELIES
        or end_val not in ("owner", "to")
        or not isinstance(link_type, str)
        or link_type not in vocab.LINK_TYPES
    ):
        raise KbError(f"{symbol.key.key}: invalid ledger dependency end or type", code=3)
    offset = item.get("offset")
    if offset is not None and (
        isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
    ):
        raise KbError(f"{symbol.key.key}: invalid ledger dependency offset", code=3)
    row_tokens: dict[tuple[str, int], set[tuple[str, int | None]]] = {}
    if role == "from_map" and symbol.kind in ("ram", "reg") and link_type in ("index", "lookup"):
        row_tokens[target.layout, target.address] = {
            ("indexed_by" if link_type == "index" else "writes", symbol.address)
        }
    token = tokens.Token(role, "", target.address, offset, relies_val)
    _, type_, _, end, props = ledgers.dependency(
        symbol.key, target.key, token, supports_val, row_tokens
    )
    if (type_, end, props.get("role")) != (link_type, end_val, item.get("link_role")):
        raise KbError(f"{symbol.key.key}: ledger dependency disagrees with its token role", code=3)
    owner, other = (symbol.meaning, to) if end_val == "owner" else (to, symbol.meaning)
    prefix = "reverse_" if end_val == "to" else ""
    expected_offset = (offset or 0) if link_type == "base" else None

    def claims(claim_props: Mapping[str, object], roles: AbstractSet[object]) -> bool:
        relies = claim_props.get(prefix + "relies")
        supports = claim_props.get(prefix + "supports", "identity")
        supports_list = supports if isinstance(supports, list) else [supports]
        return (
            isinstance(relies, str)
            and relies in vocab.RELIES
            and vocab.RELIES.index(relies) >= vocab.RELIES.index(relies_val)
            and supports_val in supports_list
            and ("link_role" not in item or item["link_role"] in roles)
        )

    candidates = [
        link
        for link in (lookup[1].get(id(owner), ()) if lookup is not None else model.links)
        if link.owner is owner
        and link.to is other
        and link.type == link_type
        and link.offset == expected_offset
        and ledgers.LAYOUT in link.stated
        and claims(link.props, link.roles)
    ]
    self_claim = (
        owner is not None
        and owner is other
        and any(
            model.by_node.get(fact.owner) is owner
            and fact.type == link_type
            and fact.props.get("offset") == expected_offset
            and ledgers.LAYOUT in (fact.layouts or (getattr(fact.owner, "layout", owner.home),))
            and claims(
                {
                    (
                        "reverse_" + key
                        if fact.stated == "to" and key in ("relies", "supports")
                        else key
                    ): value
                    for key, value in fact.props.items()
                },
                {fact.props.get("role")},
            )
            for fact in model.self_links
        )
    )
    if not candidates and not self_claim:
        raise KbError(
            f"{symbol.key.key}: ledger dependency {item['to']} has no matching link and claim",
            code=3,
        )
    prop = next(key for key, value in tokens.RELIES.items() if value == relies_val)
    address = f"{target.address:08x}"
    if offset is not None:
        address += "+" + _offset(symbol, address, offset, item.get("offset_text"))
    return f"{role}:{address}@{prop}"


def _notes(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list | tuple):
        return [str(entry) for entry in value]
    return [str(value)]


def _indices(
    symbol: Symbol, selected: object, values: Sequence[object], label: str
) -> list[object]:
    """A view selects existing entries with nonnegative, unique integer indices."""
    if (
        not isinstance(selected, list)
        or any(
            isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or index >= len(values)
            for index in selected
        )
        or len(set(selected)) != len(selected)
    ):
        raise KbError(f"{symbol.key.key}: invalid {label} selection", code=3)
    return [values[index] for index in selected]


def _field_value(
    symbol: Symbol, registry: str, column: str, marker: Mapping[str, object]
) -> object:
    if column == "accessor":
        meaning = symbol.meaning
        if meaning is None:
            raise KbError(f"{symbol.key.key}: 0 accessor links", code=3)
        links = [
            link
            for link in meaning.links
            if link.owner is meaning and link.type == "reader" and "accessor" in link.roles
        ]
        if len(links) != 1:
            raise KbError(f"{symbol.key.key}: {len(links)} accessor links", code=3)
        return f"{links[0].to.symbols[ledgers.LAYOUT].address:08x}"
    if column == "name":
        meaning = symbol.meaning
        if meaning is None:
            raise KbError(f"{symbol.key.key}: ledger name is neither current nor former", code=3)
        value = marker.get("name", meaning.name)
        known = {meaning.name, *(name for name, _, _ in meaning.other_names)}
        if value not in known:
            raise KbError(f"{symbol.key.key}: ledger name is neither current nor former", code=3)
        return value
    if column == "note" and registry == "dtc":
        return symbol.value("title")
    if column == "units" and "storage_description" in marker:
        return marker["storage_description"]
    value = symbol.value(COLUMNS.get(column, column))
    return "float" if column == "storagetype" and value == "float32" else value


def _offset_referenced(index: int, marker: Mapping[str, object]) -> bool:
    for supports in tokens.SUPPORTS.values():
        selected = marker.get(supports)
        if isinstance(selected, list | tuple) and index in selected:
            return True
    return False


def _selected_offsets(
    symbol: Symbol, entry: Mapping[str, object], marker: Mapping[str, object]
) -> dict[int, object]:
    offsets: dict[int, object] = {}
    evidence = entry.get("evidence", ())
    evidence_list = evidence if isinstance(evidence, list | tuple) else ()
    raw_offsets = marker.get("offset", ())
    offset_entries = raw_offsets if isinstance(raw_offsets, list | tuple) else ()
    for selected in offset_entries:
        if not isinstance(selected, Mapping):
            raise KbError(f"{symbol.key.key}: invalid ledger offset selection", code=3)
        index = selected["evidence"]
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or index >= len(evidence_list)
            or not isinstance(evidence_list[index], Mapping)
            or evidence_list[index].get("kind") != "indirect"
            or index in offsets
            or not _offset_referenced(index, marker)
        ):
            raise KbError(f"{symbol.key.key}: invalid ledger offset selection", code=3)
        offsets[index] = selected["text"]
    return offsets


def _populate_evidence_columns(
    model: Model,
    symbol: Symbol,
    row: dict[str, str],
    spec: tuple[Mapping[str, object], Mapping[str, object], Mapping[int, object], Lookup | None],
) -> None:
    entry, marker, offsets, lookup = spec
    raw_evidence = entry.get("evidence", [])
    evidence_list = raw_evidence if isinstance(raw_evidence, list) else []
    raw_deps = marker.get("dependency", ())
    dep_entries = raw_deps if isinstance(raw_deps, list | tuple) else ()
    for column, supports in tokens.SUPPORTS.items():
        if column not in row:
            continue
        try:
            indices = marker.get(supports, [])
            items = _indices(symbol, indices, evidence_list, column)
            if not isinstance(indices, list) or any(
                not isinstance(item, Mapping) or item.get("supports", "identity") != supports
                for item in items
            ):
                raise KbError(f"{symbol.key.key}: {column} selects another claim", code=3)
            selected = [
                terminal(
                    model,
                    symbol,
                    item,
                    offsets.get(index),
                    lookup[2] if lookup is not None else None,
                )
                for index, item in zip(indices, items, strict=True)
                if isinstance(item, Mapping)
            ]
        except (IndexError, KeyError, TypeError) as error:
            raise KbError(f"{symbol.key.key}: invalid {column} selection", code=3) from error
        selected += [
            dependency(model, symbol, item, lookup)
            for item in dep_entries
            if isinstance(item, Mapping) and item["supports"] == supports
        ]
        row[column] = tokens.canonical("; ".join(selected))


def _row(
    model: Model,
    symbol: Symbol,
    document: Mapping[str, object],
    marker: Mapping[str, object],
    lookup: Lookup | None = None,
) -> dict[str, str]:
    registry = str(marker["registry"])
    row = dict.fromkeys(HEADERS[registry].split(","), "")
    row["record_addr" if registry == "dtc" else "addr"] = f"{symbol.address:08x}"
    fields = marker["fields"]
    field_list = fields if isinstance(fields, list | tuple) else ()
    for column in field_list:
        if not isinstance(column, str) or column not in row:
            raise KbError(f"{symbol.key.key}: unknown {registry} column {column}", code=3)
        value = _field_value(symbol, registry, column, marker)
        row[column] = "" if value is None else str(value)
    notes = _notes(document.get("note"))
    if marker.get("notes"):
        row["note"] = " ".join(
            str(v) for v in _indices(symbol, marker["notes"], notes, "ledger note")
        )
    if marker.get("title"):
        row["note"] = str(symbol.value("title"))
    raw_symbols = document["symbol"]
    symbol_entries = raw_symbols if isinstance(raw_symbols, list) else []
    entry = next(
        item
        for item in symbol_entries
        if isinstance(item, Mapping) and item.get("layout") == ledgers.LAYOUT
    )
    offsets = _selected_offsets(symbol, entry, marker)
    _populate_evidence_columns(model, symbol, row, (entry, marker, offsets, lookup))
    if registry == "dtc":
        row["index"] = str(symbol.value("index"))
        row["attribute_addr"] = str(symbol.value("attribute"))
        address = int(row["attribute_addr"], 16)
        row["stock_attribute"] = match.layout_image_bytes(model, ledgers.LAYOUT)[
            address : address + 2
        ].hex()
    return row


def _diagnostic(
    model: Model,
    symbol: Symbol,
    binding: Mapping[str, object],
    meaning_index: Mapping[str, Meaning] | None = None,
) -> dict[str, str]:
    claim = binding["claim"]
    claim_map = claim if isinstance(claim, Mapping) else {}
    row = {
        "id": str(binding["id"]),
        "kind": str(binding["kind"]),
        "firmware_label": LABELS[symbol.kind],
        "firmware_addr": f"{symbol.address:08x}",
        "diagnostic_label": str(binding["label"]),
        "diagnostic_key": str(binding["key"]),
        "source_claim_label": str(claim_map["label"]),
        "source_claim_id": str(claim_map["id"]),
        "confidence": str(binding["level"]),
        "applicability": str(binding["applicability"]),
        "rom_scope": str(binding["scope"]),
        "priority": str(binding["priority"]),
        "note": str(binding["note"]),
    }
    raw_evidence = binding["evidence"]
    evidence_items = raw_evidence if isinstance(raw_evidence, list | tuple) else ()
    row["evidence"] = tokens.canonical(
        "; ".join(
            terminal(model, symbol, item, meaning_index=meaning_index)
            for item in evidence_items
            if isinstance(item, Mapping)
        )
    )
    return row


def _validate_marker(
    symbol: Symbol,
    marker: Mapping[str, object],
    rows: Mapping[str, list[tuple[int, dict[str, str]]]],
    orders: Mapping[str, set[int]],
    unusual_orders: set[str],
) -> str:
    registry, order = marker.get("registry"), marker.get("order")
    if (
        not isinstance(registry, str)
        or registry not in HEADERS
        or isinstance(order, bool)
        or not isinstance(order, int)
        or order < 0
        or symbol.kind not in REGISTRY_KINDS[registry]
        or (
            order in orders[registry]
            if type(order) is int and registry not in unusual_orders
            else any(index == order for index, _ in rows[registry])
        )
    ):
        raise KbError(f"{symbol.key.key}: invalid or duplicate ledger row selector", code=3)
    return registry


def _render_csv_files(rows: Mapping[str, list[tuple[int, dict[str, str]]]]) -> dict[str, str]:
    output: dict[str, str] = {}
    for name, entries in rows.items():
        out = io.StringIO(newline="")
        if name == "curated":
            out.write(CURATED_HEADER)
        columns = HEADERS[name].split(",")
        writer = csv.DictWriter(out, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(row for _, row in sorted(entries, key=lambda entry: entry[0]))
        path = curated.DIRECTORY / "7mfk.csv" if name == "curated" else ledgers.PATHS[name]
        output[path.as_posix()] = out.getvalue()
    return output


def render(model: Model) -> dict[str, str]:
    """Every JK08A ledger and the 7mfk curated names, from entity files."""
    rows: dict[str, list[tuple[int, dict[str, str]]]] = {name: [] for name in HEADERS}
    orders: dict[str, set[int]] = {name: set() for name in HEADERS}
    unusual_orders: set[str] = set()
    links: defaultdict[int, list[Link]] = defaultdict(list)
    for link in model.links:
        links[id(link.owner)].append(link)
    last: dict[str, Meaning] = {}
    first: dict[str, Meaning] = {}
    for meaning in model.meanings:
        key = meaning.key
        last[key] = meaning
        first.setdefault(key, meaning)
    lookup: Lookup = (last, links, first)
    for kind, name, markers, src in model.stash.get("ledger_rows", ()):
        meaning = model.files[kind, name][0]
        if meaning is None:
            raise KbError(f"{name}/{kind}: ledger view has no meaning", code=3)
        symbol = meaning.symbols.get(ledgers.LAYOUT)
        if symbol is None:
            raise KbError(f"{meaning.key}: ledger view has no 7mfk symbol", code=3)
        document = store.load(model.root, src, model.overlay)
        for marker in markers:
            registry = _validate_marker(symbol, marker, rows, orders, unusual_orders)
            if registry == "diagnostic-bindings":
                bindings = [
                    item
                    for item in meaning.tables.get("diagnostic", ())
                    if item["id"] == marker.get("binding")
                ]
                if len(bindings) != 1:
                    raise KbError(
                        f"{symbol.key.key}: ledger selects no unique diagnostic binding", code=3
                    )
                row = _diagnostic(model, symbol, bindings[0], lookup[2])
            else:
                row = _row(model, symbol, document, marker, lookup)
            row_registry = str(marker["registry"])
            row_order = marker["order"]
            rows[row_registry].append((row_order, row))
            if type(row_order) is int:
                orders[row_registry].add(row_order)
            else:
                unusual_orders.add(row_registry)
    return _render_csv_files(rows)


def dtc(root: Path = repo.ROOT) -> str:
    """The JK08A DTC registry projection of the current compiler model."""
    return render(kb_compile.cached(root))[ledgers.PATHS["dtc"].as_posix()]


def registries(root: Path = repo.ROOT) -> dict[str, str]:
    """The six JK08A registries of the current compiler model."""
    return {
        path: text
        for path, text in render(kb_compile.cached(root)).items()
        if path.startswith("defs/")
    }


def curated_names(root: Path = repo.ROOT) -> str:
    """The 7mfk curated-name view of the current compiler model."""
    return render(kb_compile.cached(root))[(curated.DIRECTORY / "7mfk.csv").as_posix()]


def validate_conversion(path: str | Path, original: str, generated: str) -> None:
    """Only process history may leave a canonical CSV; all facts remain."""

    def read(text: str) -> list[dict[str, str]]:
        return list(csv.DictReader(line for line in io.StringIO(text) if not line.startswith("#")))

    old, new = read(original), read(generated)
    for row in old:
        for column in tokens.SUPPORTS:
            if column in row:
                row[column] = tokens.canonical(
                    "; ".join(
                        token.text
                        for token in tokens.parse(row[column])
                        if token.role not in tokens.PROCESS
                    )
                )
    if old != new:
        changed = [row for row in old if row not in new]
        added = [row for row in new if row not in old]
        raise KbError(
            f"{path}: conversion changes {len(changed)} source rows and adds "
            f"{len(added)} rows; nothing is written\n"
            + "\n".join(repr(row) for row in [*changed[:2], *added[:2]]),
            code=3,
        )


def normalize(text: str) -> str:
    """A CSV with only evidence cells changed to canonical token order."""
    source = csv.DictReader(io.StringIO(text))
    fieldnames = source.fieldnames
    if fieldnames is None:
        return ""
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in source:
        for column in tokens.SUPPORTS:
            if column in row:
                row[column] = tokens.canonical(row[column])
        writer.writerow(row)
    return output.getvalue()
