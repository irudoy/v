"""Formatting, graph lookup, and L0 helper functions for `kb.read`."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import l0_store, l0graph, repo
from kb.refs import location_ref, symbol_ref

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

BENCH = "tools/kb/bench.toml"
LINK_TYPES = (
    "WRITER",
    "READER",
    "INPUT",
    "COPY",
    "INDEX",
    "AXIS",
    "LOOKUP",
    "SELECTOR",
    "THRESHOLD",
    "BASE",
    "TARGET",
    "SOURCE",
    "MONITOR",
    "DEPENDS",
)
# "<owner> FORWARD[type] <to>" and "<to> BACKWARD[type] <owner>" for a link
# stored at its owner.
FORWARD = {
    "WRITER": "written by",
    "READER": "read by",
    "INPUT": "computed from",
    "COPY": "copy of",
    "INDEX": "indexed by",
    "AXIS": "has axis",
    "LOOKUP": "lookup of",
    "SELECTOR": "selected by",
    "THRESHOLD": "compares with",
    "BASE": "based at",
    "TARGET": "points at",
    "SOURCE": "returns",
    "MONITOR": "set by",
    "DEPENDS": "depends on",
    "CITES": "cites",
    "OBSERVES": "observes",
    "CARRIES": "carries",
    "SERVES": "serves",
    "TARGETS": "targets",
    "BLOCK": "in block",
    "STAGE": "in stage",
    "REGISTER": "registers",
    "FUNCTION": "functions",
    "OUTPUT": "computes",
    "REQUIRES": "requires",
}
BACKWARD = {
    "WRITER": "writes",
    "READER": "reads",
    "INPUT": "input of",
    "COPY": "copied to",
    "INDEX": "indexes",
    "AXIS": "axis of",
    "LOOKUP": "looked up into",
    "SELECTOR": "selects",
    "THRESHOLD": "threshold of",
    "BASE": "base of",
    "TARGET": "target of",
    "SOURCE": "source of",
    "MONITOR": "sets",
    "DEPENDS": "needed by",
    "CITES": "cited by",
    "OBSERVES": "observed by",
    "CARRIES": "carried by",
    "SERVES": "served by",
    "TARGETS": "targeted by",
    "BLOCK": "holds",
    "STAGE": "holds",
    "REGISTER": "register of",
    "FUNCTION": "function of",
    "OUTPUT": "output of",
    "REQUIRES": "required by",
}
# The `to` end of a reader link depends on its owner; for every other type the
# owner depends on `to`. A `depends` link takes its direction from its legacy
# role, and a symmetric role states no dependency.
TO_DEPENDS = {"READER"}
TO_DEPENDS_ROLES = {"consumer", "writes"}
SYMMETRIC_ROLES = {"homolog", "match"}
# The derived names of the access modes of L0: a site that both producers
# attest shows one mode.
MODE_NAMES = {"read": "load", "write": "store", "read_write": "update"}
STORE_MODES = {"store", "update"}
LOAD_MODES = {"load", "update", "data", "param", "copy"}
SHAPE_KEYS = {
    "ram": ("width", "signed", "unit"),
    "reg": ("width", "signed", "unit"),
    "tbl": ("cols", "rows", "storage"),
    "axis": ("points", "storage", "quantity"),
    "fn": ("role",),
    "const": ("width", "count", "storage"),
    "hook": ("width",),
    "did": ("number", "width"),
    "dtc": ("code", "group"),
}
FACT_KEYS = (
    "unit",
    "scale",
    "to_raw",
    "scale_level",
    "access",
    "contract",
    "contract_level",
    "disabled",
    "index",
    "attribute",
)
# Keys that a symbol states for its own layout: the images it applies to and
# the overrides of the keys of its meaning.
SYMBOL_KEYS = (
    "images",
    "width",
    "signed",
    "storage",
    "cols",
    "rows",
    "points",
    "count",
    "quantity",
    "unit",
    "scale",
    "to_raw",
    "scale_level",
    "index",
    "attribute",
    "interp",
    "editor",
    "bit",
)
STORAGE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "float32": 4,
}
HUB_PERCENTILE = 99
# Shortest paths that `kb path` ranks before it prints the first `--limit`.
PATH_CANDIDATES = 64
SENTENCE = re.compile(r"(?<=[.;])\s")
WORD = re.compile(r"[a-z0-9]+")
EVIDENCE_KEYS = ("supports", "at", "to", "relies", "count", "value", "mode", "path", "key")


# Text ------------------------------------------------------------------------------


def field(label: str, value: object) -> str:
    """One labelled line of an answer."""
    return f"  {label:<15} {value}"


def headline(node: Mapping[str, Any] | None, limit: int = 96) -> str:
    """The title of a node, or else the first sentence of its summary."""
    if node is None or not node:
        return ""
    text = str(node.get("title") or node.get("summary") or "")
    if not node.get("title"):
        text = str(SENTENCE.split(text, maxsplit=1)[0])
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def merged(
    symbol: Mapping[str, Any] | None,
    meaning: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The keys of a symbol: its meaning's keys with the symbol's overrides."""
    return {**(meaning or {}), **(symbol or {})}


def shape(node: Mapping[str, Any]) -> str:
    parts: list[str] = []
    kind = str(node.get("kind") or "")
    if kind in ("ram", "reg") and node.get("width"):
        parts.append(f"{node['width']}-bit")
        if "signed" in node:
            parts.append("signed" if node["signed"] else "unsigned")
    elif kind == "tbl" and node.get("cols"):
        parts.append(f"{node['cols']}x{node.get('rows') or 1}")
    elif kind == "axis" and node.get("points"):
        parts.append(f"{node['points']} points")
    elif kind == "did" and node.get("number") is not None:
        parts.append(f"DID {node['number']:04x}")
        if node.get("width"):
            parts.append(f"{node['width']}-byte response")
    for key in SHAPE_KEYS.get(kind, ()):
        if key in ("width", "signed", "cols", "rows", "points", "number") or key not in node:
            continue
        if key == "unit" and kind in ("ram", "reg"):
            continue
        parts.append(str(node[key]))
    return " ".join(parts)


def bits_text(bits: Iterable[Mapping[str, Any]]) -> str:
    return ", ".join(f"{item.get('bit')} {item.get('name')}" for item in bits)


def symbol_keys_text(symbol: Mapping[str, Any]) -> str:
    """The keys that a symbol states for its layout; a table prints its name."""
    parts: list[str] = []
    for key in SYMBOL_KEYS:
        value = symbol.get(key)
        if value in (None, "", [], {}):
            continue
        if key == "bit":
            parts.append(f"bits {bits_text(value)}")
        elif key == "images":
            parts.append(f"images {', '.join(value)}")
        elif isinstance(value, (dict, list)):
            parts.append(key)
        else:
            parts.append(f"{key} {value}")
    return ", ".join(parts)


def identity_line(symbol: Mapping[str, Any], meaning: Mapping[str, Any] | None) -> str:
    keys = merged(symbol, meaning)
    parts = [symbol_ref(symbol), " ".join(filter(None, (symbol["kind"], shape(keys))))]
    if keys.get("level"):
        parts.append(str(keys["level"]))
    if symbol.get("implicit"):
        parts.append("implicit")
    return "  ".join(parts)


def meaning_line(meaning: Mapping[str, Any]) -> str:
    parts = [str(meaning["key"])]
    if meaning.get("level"):
        parts.append(str(meaning["level"]))
    if meaning.get("home"):
        parts.append(f"home {meaning['home']}")
    parts.append(
        "semantic " + str(meaning["tier"]) if meaning.get("semantic") else "generated name"
    )
    return "  ".join(parts)


def node_ref(node: Mapping[str, Any] | None) -> str:
    """The full reference of a Symbol, Meaning, or Entity node, or the L0 key."""
    if node is None:
        return "?"
    if "layout" in node and "kind" in node and "name" in node and "address" in node:
        return symbol_ref(node)
    return str(node.get("key", "?"))


def evidence_line(item: Mapping[str, Any]) -> str:
    parts = [
        str(item.get("kind", "?")),
        *(f"{key} {item[key]}" for key in EVIDENCE_KEYS if item.get(key) not in (None, "")),
    ]
    return "  ".join(parts)


def evidence_lines(
    items: Iterable[Mapping[str, Any]],
    names: Mapping[str, str] | None = None,
    limit: int = 8,
) -> list[str]:
    """Evidence items that differ only in `at`, one line per group with the
    addresses of `at`. `names` maps symbol keys of `to` to full references."""
    groups: dict[tuple[tuple[str, str], ...], list[str | None]] = {}
    for raw_item in items:
        item: Mapping[str, Any] = (
            {**raw_item, "to": names[raw_item["to"]]}
            if names is not None and raw_item.get("to") in names
            else raw_item
        )
        rest = tuple(
            (key, str(item.get(key)))
            for key in ("kind", *EVIDENCE_KEYS)
            if key != "at" and item.get(key) not in (None, "")
        )
        groups.setdefault(rest, []).append(item.get("at"))
    lines: list[str] = []
    for rest, raw_places in groups.items():
        text = evidence_line(dict(rest))
        places = [place for place in raw_places if place is not None and place]
        if places:
            layout = places[0].split(":")[0]
            addresses = [place.split(":")[-1] for place in places]
            shown = " ".join(addresses[:limit])
            extra = f" +{len(addresses) - limit}" if len(addresses) > limit else ""
            text += f"  at {layout}:{shown}{extra}"
        lines.append(text)
    return lines


def hexes(sites: Sequence[int], limit: int = 6) -> str:
    shown = " ".join(f"{site:08x}" for site in sites[:limit])
    return shown + (f" +{len(sites) - limit}" if len(sites) > limit else "")


# Graph reads -------------------------------------------------------------------------


def symbol_names(graph: Any, keys: Iterable[str]) -> dict[str, str]:  # noqa: ANN401
    """{symbol key: full reference} of the keys that name symbols."""
    key_list = sorted(keys)
    if not key_list:
        return {}
    return {
        str(row["s"]["key"]): symbol_ref(row["s"])
        for row in graph.run("MATCH (s:Kb:Symbol) WHERE s.key IN $keys RETURN s", keys=key_list)
    }


def symbols_at(
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    return [
        (row["s"], row["m"])
        for row in graph.run(
            "MATCH (s:Kb:Symbol {layout: $layout, address: $address}) "
            "OPTIONAL MATCH (m:Kb:Meaning)-[:HAS]->(s) RETURN s, m ORDER BY s.kind",
            layout=layout,
            address=address,
        )
    ]


def symbol_links(graph: Any, key: str) -> list[dict[str, Any]]:  # noqa: ANN401
    """Links of a symbol in both directions: (direction, type, verified, other)."""
    rows: list[dict[str, Any]] = graph.run(
        "MATCH (s:Kb:Symbol {key: $key})-[r]->(o:Kb:Symbol) "
        "RETURN 'out' AS dir, type(r) AS type, r.verified AS verified, r.role AS role, o AS other "
        "UNION ALL MATCH (s:Kb:Symbol {key: $key})<-[r]-(o:Kb:Symbol) "
        "RETURN 'in' AS dir, type(r) AS type, r.verified AS verified, r.role AS role, o AS other "
        "UNION ALL MATCH (s:Kb:Symbol {key: $key})<-[:HAS]-(:Kb:Meaning)<-[r:CITES]-(o) "
        "RETURN 'in' AS dir, type(r) AS type, null AS verified, null AS role, o AS other "
        "UNION ALL MATCH (s:Kb:Symbol {key: $key})<-[:HAS]-(:Kb:Meaning)<-[r]-(o:Kb:Entity) "
        "RETURN 'in' AS dir, type(r) AS type, null AS verified, null AS role, o AS other",
        key=key,
    )
    return rows


def meaning_links(graph: Any, key: str) -> list[dict[str, Any]]:  # noqa: ANN401
    rows: list[dict[str, Any]] = graph.run(
        "MATCH (m:Kb:Meaning {key: $key})-[r]->(o:Kb:Meaning) "
        "RETURN 'out' AS dir, type(r) AS type, properties(r) AS props, o AS other "
        "UNION ALL MATCH (m:Kb:Meaning {key: $key})<-[r]-(o:Kb:Meaning) "
        "RETURN 'in' AS dir, type(r) AS type, properties(r) AS props, o AS other "
        "UNION ALL MATCH (m:Kb:Meaning {key: $key})<-[r]-(o:Kb:Entity) "
        "RETURN 'in' AS dir, type(r) AS type, properties(r) AS props, o AS other",
        key=key,
    )
    return rows


def phrase(direction: str, kind: str, roles: Iterable[str] | None = ()) -> str:
    """The phrase of a link seen from one end: `out` from its owner, `in`
    from its `to` end. A `depends` link reads by its legacy role."""
    if kind != "DEPENDS":
        return (FORWARD if direction == "out" else BACKWARD)[kind]
    role_set = set(roles or ())
    if role_set & SYMMETRIC_ROLES:
        return f"{', '.join(sorted(role_set))} of"
    owner_depends = not role_set & TO_DEPENDS_ROLES
    return depends_phrase(depends=owner_depends == (direction == "out"), roles=role_set)


def depends_phrase(
    depends: bool,  # noqa: FBT001
    roles: Iterable[str],
) -> str:
    """`depends on (<roles>)` from the dependent end, else `needed by (<roles>)`."""
    role = ", ".join(sorted(roles)) or "unspecified"
    return f"depends on ({role})" if depends else f"needed by ({role})"


def link_lines(
    rows: Iterable[Mapping[str, Any]],
    other_ref: Callable[[Mapping[str, Any]], str],
    limit: int | None = None,
) -> list[str]:
    """Lines of links grouped by type and direction: `  <phrase>  <refs>`."""
    groups: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        role = row.get("role") or (row.get("props") or {}).get("role")
        phrase_text = phrase(row["dir"], row["type"], role)
        text = other_ref(row)
        if row.get("verified") is False:
            text += " (unverified)"
        groups[phrase_text].append(text)
    lines: list[str] = []
    for text in sorted(groups, key=lambda item: (-len(groups[item]), item)):
        items = sorted(set(groups[text]))
        shown = items if limit is None else items[:limit]
        extra = f" +{len(items) - len(shown)}" if len(items) > len(shown) else ""
        lines.append(field(text, ", ".join(shown) + extra))
    return lines


def accessors(
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
    root: Path = repo.ROOT,
) -> list[dict[str, Any]]:
    """The functions that access a location, one entry per function with the
    union of its producers, modes, and sites."""
    rows = graph.run(
        "MATCH (:Kb:Location {key: $key})<-[a:ACCESS]-(f:Kb:Function) "
        "OPTIONAL MATCH (s:Kb:Symbol {kind: 'fn'})-[:AT]->(f) "
        "RETURN f.key AS function, f.address AS address, a.producer AS producer, "
        "a.modes AS modes, s AS symbol",
        key=location_ref(layout, address),
    )
    if not rows:
        return []
    has_inline_sites = any("sites" in row for row in rows)
    by_func = None if has_inline_sites else l0graph.access_sites(layout, root).get(address, {})
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = found.setdefault(
            row["function"],
            {
                "function": row["function"],
                "address": row["address"],
                "symbol": row["symbol"],
                "producers": set(),
                "modes": set(),
                "sites": {},
            },
        )
        entry["producers"].add(row["producer"])
        entry["modes"].update(MODE_NAMES.get(mode, mode) for mode in row["modes"] or ())
        if has_inline_sites:
            for site in row.get("sites") or ():
                entry["sites"].setdefault(site["site"], set()).add(
                    MODE_NAMES.get(site["mode"], site["mode"])
                )
    if by_func is not None:
        for entry in found.values():
            for site, mode in by_func.get(entry["address"], ()):
                entry["sites"].setdefault(site, set()).add(MODE_NAMES.get(mode, mode))
    return sorted(found.values(), key=lambda entry: (-len(entry["sites"]), entry["address"]))


def function_ref(entry: Mapping[str, Any]) -> str:
    return symbol_ref(entry["symbol"]) if entry.get("symbol") else f"{entry['function']} [l0]"


def access_summary(entries: Sequence[Mapping[str, Any]]) -> str:
    readers = [entry for entry in entries if entry["modes"] & LOAD_MODES]
    writers = [entry for entry in entries if entry["modes"] & STORE_MODES]
    taken = [entry for entry in entries if entry["modes"] == {"literal"}]

    def sites(group: Sequence[Mapping[str, Any]], modes: set[str]) -> int:
        return sum(1 for entry in group for found in entry["sites"].values() if found & modes)

    parts: list[str] = []
    if readers:
        parts.append(f"readers: {sites(readers, LOAD_MODES)} sites in {len(readers)} functions")
    if writers:
        parts.append(f"writers: {sites(writers, STORE_MODES)} sites in {len(writers)} functions")
    if taken:
        parts.append(f"address in the literal pool only: {len(taken)} functions")
    return "; ".join(parts) or "no accesses"


def access_line(entry: Mapping[str, Any]) -> str:
    by_mode: dict[str, list[int]] = defaultdict(list)
    for site, modes in sorted(entry["sites"].items()):
        for mode in modes:
            by_mode[mode].append(site)
    producers = "+".join(sorted(entry["producers"]))
    parts = [f"{mode} {hexes(sites, 4)}" for mode, sites in sorted(by_mode.items())]
    return f"  [{producers}] {function_ref(entry)}  {'; '.join(parts)}"


def function_facts(
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
) -> dict[str, Any] | None:
    rows: list[dict[str, Any]] = graph.run(
        "MATCH (f:Kb:Function {key: $key}) "
        "OPTIONAL MATCH (f)<-[c:CALL]-(g:Kb:Function) WITH f, count(g) AS callers "
        "OPTIONAL MATCH (f)-[d:CALL]->(h:Kb:Function) WITH f, callers, count(h) AS callees "
        "OPTIONAL MATCH (f)-[a:ACCESS]->(l:Kb:Location) "
        "RETURN f, callers, callees, count(DISTINCT l) AS locations",
        key=location_ref(layout, address),
    )
    return rows[0] if rows else None


def callers(graph: Any, layout: str, address: int) -> list[dict[str, Any]]:  # noqa: ANN401
    rows: list[dict[str, Any]] = graph.run(
        "MATCH (:Kb:Function {key: $key})<-[c:CALL]-(g:Kb:Function) "
        "OPTIONAL MATCH (s:Kb:Symbol {kind: 'fn'})-[:AT]->(g) "
        "RETURN g.key AS function, g.address AS address, c.sites AS sites, s AS symbol "
        "ORDER BY g.address",
        key=location_ref(layout, address),
    )
    return rows


def location_node(
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
) -> dict[str, Any] | None:
    rows = graph.run(
        "MATCH (l:Kb:Location {key: $key}) RETURN l", key=location_ref(layout, address)
    )
    return dict(rows[0]["l"]) if rows else None


# L0 files ------------------------------------------------------------------------------


def instructions_at(
    layout: str,
    address: int,
    root: Path = repo.ROOT,
) -> list[tuple[int, int, str]]:
    """(function entry, ordinal, instruction) of every L0 function whose body
    holds an instruction at the address."""
    export_dir = Path(root) / repo.L0 / layout
    if not export_dir.is_dir():
        return []
    return list(l0_store.instructions_at_from_dir(export_dir, address, root=root))


def references_to(
    layout: str,
    address: int,
    root: Path = repo.ROOT,
) -> list[dict[str, Any]]:
    """Instructions of L0 that reference an address: pool reads, data and
    parameter references, and calls."""
    export_dir = Path(root) / repo.L0 / layout
    if not export_dir.is_dir():
        return []
    return list(l0_store.references_to_from_dir(export_dir, address, root=root))


def literal_references_to(
    layout: str,
    value: int,
    root: Path = repo.ROOT,
) -> list[dict[str, Any]]:
    """Exact exported 32-bit ROM load values, without interpreting their use."""
    export_dir = Path(root) / repo.L0 / layout
    if not export_dir.is_dir():
        return []
    return list(l0_store.literal_references_to_from_dir(export_dir, value, root=root))


def containing_datum(
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
) -> tuple[dict[str, Any], dict[str, Any] | None, int] | None:
    """A table, axis, or constant symbol whose extent covers the address."""
    rows = graph.run(
        "MATCH (s:Kb:Symbol {layout: $layout}) WHERE s.kind IN ['tbl', 'axis', 'const'] "
        "AND s.address < $address AND s.address >= $low "
        "OPTIONAL MATCH (m:Kb:Meaning)-[:HAS]->(s) RETURN s, m ORDER BY s.address DESC LIMIT 16",
        layout=layout,
        address=address,
        low=address - 0x1000,
    )
    for row in rows:
        keys = merged(row["s"], row["m"])
        size = STORAGE_BYTES.get(str(keys.get("storage") or ""), 1)
        count = (keys.get("cols") or 1) * (keys.get("rows") or 1)
        if keys.get("kind") == "axis":
            count = keys.get("points") or 1
        if keys.get("kind") == "const":
            count = keys.get("count") or 1
        if row["s"]["address"] <= address < row["s"]["address"] + size * count:
            return row["s"], row["m"], address - row["s"]["address"]
    return None


def allocations_at(
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
) -> list[tuple[str, int, int]]:
    """[(reference, start, width)] of the feature allocations on a layout that
    hold an address."""
    found: list[tuple[str, int, int]] = []
    for row in graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature'})-[t:TARGETS]->(:Kb:Layout {key: $layout}) "
        "WHERE t.allocations IS NOT NULL RETURN f.slug AS feature, "
        "t.allocations AS allocations ORDER BY feature",
        layout=layout,
    ):
        for name, entry in sorted(row["allocations"].items()):
            start = int(entry["address"], 16)
            if start <= address < start + entry["width"]:
                found.append((f"{row['feature']}.{name}", start, entry["width"]))
    return found


def neighbours(graph: Any, layout: str, address: int) -> list[dict[str, Any]]:  # noqa: ANN401
    rows = graph.run(
        "MATCH (s:Kb:Symbol {layout: $layout}) WHERE s.address < $address "
        "RETURN s ORDER BY s.address DESC LIMIT 1 "
        "UNION ALL MATCH (s:Kb:Symbol {layout: $layout}) WHERE s.address > $address "
        "RETURN s ORDER BY s.address LIMIT 1",
        layout=layout,
        address=address,
    )
    return [row["s"] for row in rows]
