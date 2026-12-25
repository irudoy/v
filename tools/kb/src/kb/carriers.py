"""Deterministic RAM carrier classification for graph traversal and clustering.

Separates point-to-point RAM carriers from packed bitfield flag bytes,
struct/array base-pointer literals, and global broadcast buses so that
architecture views, MAGE community detection, and `kb impact` / `kb path`
do not collapse through byte-wide W x R Cartesian products.
"""

from __future__ import annotations

import re
from typing import Protocol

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
_BASE_TOKENS = (
    "field_base",
    "block_base",
    "workspace_base",
    "buf_base",
    "group_base",
    "source_base",
    "odo_base",
)


class _GraphRunner(Protocol):
    def run(self, query: str, **params: object) -> list[dict[str, object]]: ...


def _is_struct_base(
    name: str,
    summary: str,
    total_funcs: int,
    rw_funcs: int,
    literal_only: int,
) -> bool:
    literal_heavy = (
        total_funcs >= 10
        and literal_only >= 10
        and literal_only > rw_funcs
        and (rw_funcs <= 2 or (literal_only / total_funcs) >= 0.75)
    )
    lowered = name.lower()
    named_base = bool(BASE_SUFFIX_RE.search(name)) and (
        literal_only >= 2
        or rw_funcs <= 2
        or bool(BASE_SUMMARY_RE.search(summary))
        or ("_base" in lowered and any(tok in lowered for tok in _BASE_TOKENS))
    )
    return literal_heavy or named_base or bool(BASE_SUMMARY_RE.search(summary))


def _is_flag_byte(name: str, unit: str, summary: str, width: int | None) -> bool:
    is_scalar_unit = bool(SCALAR_UNIT_RE.search(unit)) and not bool(FLAG_UNIT_RE.search(unit))
    bit_indices = {match.group(1) or match.group(2) for match in BIT_INDEX_RE.finditer(summary)}
    return not is_scalar_unit and (
        bool(FLAG_UNIT_RE.search(unit))
        or bool(FLAG_NAME_RE.search(name))
        or (width in (None, 1) and len(bit_indices) >= 2)
    )


def classify_carrier(  # noqa: PLR0913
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
    if _is_struct_base(name, summary, total_funcs, rw_funcs, literal_only):
        return "struct_base"
    if _is_flag_byte(name, unit, summary, width):
        return "flag_byte"
    if rw_blocks >= BUS_BLOCKS or rw_funcs >= BUS_FUNCS:
        return "bus"
    if rw_blocks >= SHARED_BLOCKS or rw_funcs >= SHARED_FUNCS:
        return "shared"
    return "private"


LAYOUT_CARRIERS_QUERY = """
MATCH (loc:Kb:Location {layout: $layout, space: 'ram'})
OPTIONAL MATCH (loc)<-[:AT]-(s:Kb:Symbol)
  WHERE s.layout = loc.layout AND s.kind = 'ram'
OPTIONAL MATCH (s)<-[:HAS]-(m:Kb:Meaning)
  WHERE m.kind = 'ram'
OPTIONAL MATCH (loc)<-[a:ACCESS]-(f:Kb:Function)
OPTIONAL MATCH (f)<-[:AT]-(fs:Kb:Symbol)<-[:HAS]-(fm:Kb:Meaning)
  WHERE fs.layout = loc.layout
WITH loc, s, m,
     count(DISTINCT f) AS total_funcs,
     count(DISTINCT CASE
       WHEN any(mode IN coalesce(a.modes, []) WHERE mode IN $rw) THEN f
     END) AS rw_funcs,
     count(DISTINCT CASE WHEN a.modes = ['literal'] THEN f END) AS literal_only,
     count(DISTINCT CASE
       WHEN any(mode IN coalesce(a.modes, []) WHERE mode IN $rw) THEN fm.block
     END) AS rw_blocks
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


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _as_opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def classify_layout(graph: _GraphRunner, layout: str) -> dict[int, dict[str, object]]:
    """Classify every RAM location of `layout` keyed by integer address."""
    rows = graph.run(LAYOUT_CARRIERS_QUERY, layout=layout, rw=list(RW_MODES))
    result: dict[int, dict[str, object]] = {}
    for row in rows:
        address = _as_int(row["address"])
        role = classify_carrier(
            name=_as_str(row.get("name")),
            unit=_as_str(row.get("unit")),
            summary=_as_str(row.get("summary")),
            width=_as_opt_int(row.get("width")),
            total_funcs=_as_int(row.get("total_funcs")),
            rw_funcs=_as_int(row.get("rw_funcs")),
            literal_only=_as_int(row.get("literal_only")),
            rw_blocks=_as_int(row.get("rw_blocks")),
        )
        entry: dict[str, object] = {
            "address": address,
            "role": role,
            "symbol_key": row.get("symbol_key"),
            "meaning_key": row.get("meaning_key"),
            "name": _as_str(row.get("name")),
            "rw_funcs": _as_int(row.get("rw_funcs")),
            "rw_blocks": _as_int(row.get("rw_blocks")),
            "literal_only": _as_int(row.get("literal_only")),
        }
        # If multiple symbols map to the same address, keep the first with a meaning.
        existing = result.get(address)
        if existing is None or (not existing["meaning_key"] and entry["meaning_key"]):
            result[address] = entry
    return result


def symbol_roles(graph: _GraphRunner, layout: str) -> dict[str, str]:
    """Map `{symbol_key: role}` for RAM symbols on `layout`."""
    by_addr = classify_layout(graph, layout)
    return {
        str(entry["symbol_key"]): str(entry["role"])
        for entry in by_addr.values()
        if entry["symbol_key"]
    }


def meaning_roles(graph: _GraphRunner) -> dict[str, str]:
    """Map `{meaning_key: role}` for RAM meanings across all layouts."""
    rows = graph.run(MEANING_CARRIERS_QUERY)
    return {
        str(row["key"]): classify_carrier(
            name=_as_str(row.get("name")),
            unit=_as_str(row.get("unit")),
            summary=_as_str(row.get("summary")),
            width=_as_opt_int(row.get("width")),
            rw_funcs=_as_int(row.get("rw_funcs")),
            rw_blocks=_as_int(row.get("rw_blocks")),
        )
        for row in rows
    }
