"""Deterministic RAM carrier classification for graph traversal and clustering.

Separates point-to-point RAM carriers from packed bitfield flag bytes,
struct/array base-pointer literals, and global broadcast buses so that
architecture views, MAGE community detection, and `kb impact` / `kb path`
do not collapse through byte-wide W x R Cartesian products.
"""

from __future__ import annotations

import re

from kb import l0graph

CARRIER_ROLES = ("struct_base", "flag_byte", "bus", "shared", "private")
NOISE_ROLES = frozenset({"struct_base", "flag_byte"})
BUS_ROLES = frozenset({"bus"})

# Thresholds over actual read/write function and block fanout (excluding
# pointer-only `literal` references).
BUS_BLOCKS = 6
BUS_FUNCS = 20
SHARED_BLOCKS = 2
SHARED_FUNCS = 6

RW_MODES = tuple(sorted(l0graph.RAM_ACCESS_MODES))

FLAG_UNIT_RE = re.compile(r"\b(bitmask|bitfield|flags?|bits)\b", re.IGNORECASE)
FLAG_NAME_RE = re.compile(r"(?:^|_)(flags?|bitmask|bitfield|bits|flag_byte)(?:_|$)", re.IGNORECASE)
SCALAR_UNIT_RE = re.compile(
    r"\b(deg|degc|degca|degbtdc|rpm|volt|v|mv|ms|us|sec|s|nm|kpa|bar|g/s|"
    r"percent|%|ratio|ticks|adc|coolant|temp|speed|load|afr|lambda|cm2|mm|hz|km/h)\b",
    re.IGNORECASE,
)
# Only suffixes that denote a RAM struct/array base pointer, never physics
# quantities like `ignition_base_angle` or `idle_floor_adj_base_curve_byte`.
BASE_SUFFIX_RE = re.compile(
    r"(?:^|_)(?:field|block|workspace|buf|buffer|group|array|table|struct|ram|src|source|odo)_base"
    r"(?:_(?:byte|word|long))?$"
    r"|_base_(?:byte|word|long)$"
    r"|_base$",
    re.IGNORECASE,
)
BASE_SUMMARY_RE = re.compile(
    r"\b(base address|struct base|base pointer|block base|working array base)\b",
    re.IGNORECASE,
)
BIT_INDEX_RE = re.compile(r"\bbit\s*([0-7])\b|\bbit([0-7])\b", re.IGNORECASE)


def classify_carrier(
    *,
    name: str = "",
    unit: str = "",
    summary: str = "",
    width: int | None = None,
    total_funcs: int = 0,
    rw_funcs: int = 0,
    literal_only: int = 0,
    rw_blocks: int = 0,
) -> str:
    """Return one of `CARRIER_ROLES` for a RAM meaning, symbol, or location."""
    name = name or ""
    unit = unit or ""
    summary = summary or ""

    # 1. Pointer-only struct/array base addresses: either predominantly loaded
    #    as 32-bit pool literals without direct R/W, or explicitly named/described
    #    as a struct/block base pointer.
    literal_heavy = (
        total_funcs >= 10
        and literal_only >= 10
        and literal_only > rw_funcs
        and (rw_funcs <= 2 or (literal_only / total_funcs) >= 0.75)
    )
    named_base = bool(BASE_SUFFIX_RE.search(name)) and (
        literal_only >= 2
        or rw_funcs <= 2
        or bool(BASE_SUMMARY_RE.search(summary))
        or (
            "_base" in name.lower()
            and any(
                tok in name.lower()
                for tok in (
                    "field_base",
                    "block_base",
                    "workspace_base",
                    "buf_base",
                    "group_base",
                    "source_base",
                    "odo_base",
                )
            )
        )
    )
    if literal_heavy or named_base or bool(BASE_SUMMARY_RE.search(summary)):
        return "struct_base"

    # 2. Packed bitfield flag bytes: byte-granular accesses pack up to 8
    #    independent booleans and create false W x R coupling across subsystems.
    is_scalar_unit = bool(SCALAR_UNIT_RE.search(unit)) and not bool(FLAG_UNIT_RE.search(unit))
    bit_indices = {match.group(1) or match.group(2) for match in BIT_INDEX_RE.finditer(summary)}
    if not is_scalar_unit and (
        bool(FLAG_UNIT_RE.search(unit))
        or bool(FLAG_NAME_RE.search(name))
        or (width in (None, 1) and len(bit_indices) >= 2)
    ):
        return "flag_byte"

    # 3. Global broadcast / ambient signals (RPM, coolant, vehicle speed, BFS).
    if rw_blocks >= BUS_BLOCKS or rw_funcs >= BUS_FUNCS:
        return "bus"

    # 4. Multi-block or moderately shared point-to-point signals.
    if rw_blocks >= SHARED_BLOCKS or rw_funcs >= SHARED_FUNCS:
        return "shared"

    return "private"


LAYOUT_CARRIERS_QUERY = """
MATCH (loc:Kb:Location {layout: $layout, space: 'ram'})
OPTIONAL MATCH (s:Kb:Symbol {layout: $layout, kind: 'ram'})-[:AT]->(loc)
OPTIONAL MATCH (m:Kb:Meaning {kind: 'ram'})-[:HAS]->(s)
OPTIONAL MATCH (f:Kb:Function)-[a:ACCESS]->(loc)
OPTIONAL MATCH (fm:Kb:Meaning)-[:HAS]->(:Kb:Symbol {layout: $layout})-[:AT]->(f)
WITH loc, s, m,
     count(DISTINCT f) AS total_funcs,
     count(DISTINCT CASE WHEN any(mode IN coalesce(a.modes, []) WHERE mode IN $rw) THEN f END) AS rw_funcs,
     count(DISTINCT CASE WHEN a.modes = ['literal'] THEN f END) AS literal_only,
     count(DISTINCT CASE WHEN any(mode IN coalesce(a.modes, []) WHERE mode IN $rw) THEN fm.block END) AS rw_blocks
RETURN loc.address AS address,
       s.key AS symbol_key,
       m.key AS meaning_key,
       coalesce(m.name, s.name, '') AS name,
       coalesce(s.unit, m.unit, '') AS unit,
       coalesce(s.summary, m.summary, '') AS summary,
       coalesce(s.width, m.width) AS width,
       total_funcs, rw_funcs, literal_only, rw_blocks
ORDER BY loc.address
"""

MEANING_CARRIERS_QUERY = """
MATCH (m:Kb:Meaning {kind: 'ram'})
OPTIONAL MATCH (m)<-[:WRITER|READER]-(fn:Kb:Meaning {kind: 'fn'})
WITH m, count(DISTINCT fn) AS rw_funcs, count(DISTINCT fn.block) AS rw_blocks
RETURN m.key AS key,
       coalesce(m.name, '') AS name,
       coalesce(m.unit, '') AS unit,
       coalesce(m.summary, '') AS summary,
       m.width AS width,
       rw_funcs, rw_blocks
ORDER BY m.key
"""


def classify_layout(graph, layout: str) -> dict[int, dict]:
    """Classify every RAM location of `layout` keyed by integer address."""
    rows = graph.run(LAYOUT_CARRIERS_QUERY, layout=layout, rw=list(RW_MODES))
    result: dict[int, dict] = {}
    for row in rows:
        address = row["address"]
        role = classify_carrier(
            name=row.get("name") or "",
            unit=row.get("unit") or "",
            summary=row.get("summary") or "",
            width=row.get("width"),
            total_funcs=row.get("total_funcs") or 0,
            rw_funcs=row.get("rw_funcs") or 0,
            literal_only=row.get("literal_only") or 0,
            rw_blocks=row.get("rw_blocks") or 0,
        )
        entry = {
            "address": address,
            "role": role,
            "symbol_key": row.get("symbol_key"),
            "meaning_key": row.get("meaning_key"),
            "name": row.get("name") or "",
            "rw_funcs": row.get("rw_funcs") or 0,
            "rw_blocks": row.get("rw_blocks") or 0,
            "literal_only": row.get("literal_only") or 0,
        }
        # If multiple symbols map to the same address, keep the first with a meaning.
        existing = result.get(address)
        if existing is None or (not existing["meaning_key"] and entry["meaning_key"]):
            result[address] = entry
    return result


def symbol_roles(graph, layout: str) -> dict[str, str]:
    """Map `{symbol_key: role}` for RAM symbols on `layout`."""
    by_addr = classify_layout(graph, layout)
    return {entry["symbol_key"]: entry["role"] for entry in by_addr.values() if entry["symbol_key"]}


def meaning_roles(graph) -> dict[str, str]:
    """Map `{meaning_key: role}` for RAM meanings across all layouts."""
    rows = graph.run(MEANING_CARRIERS_QUERY)
    return {
        row["key"]: classify_carrier(
            name=row.get("name") or "",
            unit=row.get("unit") or "",
            summary=row.get("summary") or "",
            width=row.get("width"),
            rw_funcs=row.get("rw_funcs") or 0,
            rw_blocks=row.get("rw_blocks") or 0,
        )
        for row in rows
    }
