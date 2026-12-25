"""Stable public read API over the native `kb` graph and compiled model.

Downstream consumers (`tools/mapkit/`, `tools/romviz/`, `tools/diagnostics/`,
`tools/diagnostic_context.py`, and domain tests) read through this module
rather than importing internal `kb` modules or querying legacy Memgraph labels.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, Protocol

from romcore import rom as romkit

from kb import _graph_external, instance, reader, tokens, vocab
from kb import cluster as kb_cluster
from kb import compile as kb_compile
from kb._api_atlas import atlas_snapshot, raw_bound_calls
from kb._graph_rows import LOAD_MODES, STORE_MODES
from kb.model import SymbolKey
from kb.repo import CATALOG, ROOT, KbError
from kb.tokens import TokenError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from kb.model import Model

__all__ = [
    "LOAD_MODES",
    "MAP_BINDING_FIELDS",
    "MAP_BINDING_QUERIES",
    "ROOT",
    "STORE_MODES",
    "KbError",
    "ReadSession",
    "TokenError",
    "atlas_snapshot",
    "calibration_facts",
    "compiled_model",
    "diagnostic_bindings",
    "instance_uri",
    "is_generated_name",
    "layout_symbols",
    "map_diagnostic_bindings",
    "parse_tokens",
    "rank_coordinators",
    "raw_bound_calls",
    "read_graph",
    "read_session",
    "show_calibration",
    "silicon_claims",
    "target_calibrations",
]


class _GraphSession(Protocol):
    def run(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        **kwargs: object,
    ) -> Iterable[Mapping[str, Any]]: ...


ReadSession = reader.ReadTransaction
read_session = reader.session
read_graph = reader.graph_session
instance_uri = instance.uri
parse_tokens = tokens.parse
rank_coordinators = kb_cluster.rank_coordinators


def is_generated_name(name: str) -> bool:
    """Return True when `name` is an automatically generated KB symbol name."""
    return bool(vocab.GENERATED_NAME.fullmatch(name))


def compiled_model(root: Path = ROOT) -> Model:
    """Return the fingerprint-cached compiled KB model."""
    return kb_compile.cached(root)


def _join_note(symbol_note: object, meaning_note: object) -> str:
    chosen = symbol_note if symbol_note not in (None, "", []) else meaning_note
    if isinstance(chosen, list):
        return " ".join(str(part) for part in chosen if part)
    return str(chosen or "")


def _image_layout(session: _GraphSession, rom: str) -> tuple[str, str]:
    """Return `(layout_id, census_rom)` for `rom`."""
    rows = list(
        session.run(
            "MATCH (i:Kb:Image {key: $rom})-[:IN]->(l:Kb:Layout) "
            "OPTIONAL MATCH (cm:Kb:CensusMap {rom: $rom}) "
            "WITH l, count(cm) AS own_maps "
            "OPTIONAL MATCH (other:Kb:CensusMap {layout: l.key}) "
            "RETURN l.key AS layout, own_maps, min(other.rom) AS fallback_rom",
            rom=rom,
        )
    )
    if not rows:
        raise KbError(f"image {rom!r} is not present in the kb graph", code=5)
    row = rows[0]
    layout = str(row["layout"])
    census_rom = rom if int(row["own_maps"] or 0) > 0 else str(row["fallback_rom"] or rom)
    return layout, census_rom


def _symbol_semantics(
    session: _GraphSession,
    layout: str,
    rom: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    tbls: dict[str, dict[str, Any]] = {}
    axes: dict[str, dict[str, Any]] = {}
    query = (
        "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout: $layout}) "
        "WHERE s.kind IN ['tbl', 'axis'] "
        "AND (s.images IS NULL OR size(s.images) = 0 OR $rom IN s.images) "
        "RETURN s.kind AS kind, s.address AS address, "
        "coalesce(s.level, m.level) AS level, "
        "coalesce(s.role, m.role) AS role, "
        "coalesce(s.summary, m.summary) AS summary, "
        "s.note AS sym_note, m.note AS mean_note, "
        "coalesce(s.quantity, m.quantity) AS quantity, "
        "coalesce(s.unit, m.unit) AS unit, "
        "coalesce(s.scale, m.scale) AS scale, "
        "coalesce(s.to_raw, m.to_raw) AS to_raw, "
        "coalesce(s.scale_level, m.scale_level) AS scale_level"
    )
    for row in session.run(query, layout=layout, rom=rom):
        addr = f"{int(row['address']):08x}"
        entry = {
            "level": row.get("level"),
            "role": row.get("role"),
            "summary": row.get("summary") or "",
            "note": _join_note(row.get("sym_note"), row.get("mean_note")),
            "quantity": row.get("quantity") or "",
            "unit": row.get("unit") or "",
            "scale": row.get("scale") or "",
            "to_raw": row.get("to_raw") or "",
            "scale_level": row.get("scale_level") or "",
        }
        if row["kind"] == "tbl":
            tbls[addr] = entry
        else:
            axes[addr] = entry
    return tbls, axes


def _lookup_operands(
    session: _GraphSession,
    layout: str,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    tbl_ops: dict[str, list[str]] = {}
    axis_ops: dict[str, list[str]] = {}
    query = (
        "MATCH (a:Kb:Symbol {layout: $layout})-[r]->(b:Kb:Symbol {layout: $layout}) "
        "WHERE a.kind IN ['tbl', 'axis'] AND r.src = 'links' "
        "AND (type(r) = 'INDEX' "
        "     OR (type(r) = 'DEPENDS' AND 'indexed_by' IN coalesce(r.role, []))) "
        "AND r.offset IS NULL "
        "RETURN a.kind AS kind, a.address AS addr, collect(DISTINCT b.address) AS targets"
    )
    for row in session.run(query, layout=layout):
        addr = f"{int(row['addr']):08x}"
        targets = sorted(f"{int(t):08x}" for t in (row.get("targets") or ()))
        if row["kind"] == "tbl":
            tbl_ops[addr] = targets
        else:
            axis_ops[addr] = targets
    return tbl_ops, axis_ops


MAP_BINDING_FIELDS = (
    "diagnostic_label",
    "diagnostic_key",
    "diagnostic_name",
    "confidence",
    "applicability",
    "priority",
)

MAP_BINDING_QUERIES = (
    (
        "direct",
        """
        MATCH (b:Kb:DiagnosticBinding {rom: $rom})-[:BINDS_SYMBOL]->
              (s:Kb:Symbol {kind: 'tbl'})
        RETURN b.firmware_addr AS map_addr, b.diagnostic_label AS diagnostic_label,
               b.diagnostic_key AS diagnostic_key, b.diagnostic_name AS diagnostic_name,
               b.confidence AS confidence, b.applicability AS applicability,
               b.priority AS priority
        """,
    ),
    (
        "map_evidence",
        """
        MATCH (cm:Kb:CensusMap {rom: $census_rom})
        MATCH (m:Kb:Symbol {layout: cm.layout, kind: 'tbl', address: cm.address})
              -[r]-(fw:Kb:Symbol {layout: cm.layout})
        WHERE r.src = 'links'
          AND (startNode(r) = m OR type(r) IN ['LOOKUP', 'INPUT'])
        MATCH (b:Kb:DiagnosticBinding {rom: $rom})-[:BINDS_SYMBOL]->(fw)
        WITH cm, b,
             CASE
               WHEN size(coalesce(r.role, [])) > 0 THEN r.role
               WHEN type(r) = 'INDEX' THEN ['indexed_by']
               WHEN type(r) = 'LOOKUP' THEN ['writes']
               WHEN type(r) = 'READER' THEN ['consumer']
               ELSE [toLower(type(r))]
             END AS edge_roles
        UNWIND edge_roles AS role
        RETURN cm.addr AS map_addr, b.diagnostic_label AS diagnostic_label,
               b.diagnostic_key AS diagnostic_key, b.diagnostic_name AS diagnostic_name,
               b.confidence AS confidence, b.applicability AS applicability,
               b.priority AS priority,
               collect(DISTINCT role) AS relation_roles
        """,
    ),
    (
        "axis",
        """
        MATCH (cm:Kb:CensusMap {rom: $census_rom})-[:CENSUS_AXIS_X|CENSUS_AXIS_Y]->
              (ca:Kb:CensusAxis {rom: $census_rom})
        MATCH (b:Kb:DiagnosticBinding {rom: $rom})-[:BINDS_SYMBOL]->
              (ax:Kb:Symbol {layout: cm.layout, kind: 'axis', address: ca.address})
        RETURN cm.addr AS map_addr, b.diagnostic_label AS diagnostic_label,
               b.diagnostic_key AS diagnostic_key, b.diagnostic_name AS diagnostic_name,
               b.confidence AS confidence, b.applicability AS applicability,
               b.priority AS priority
        """,
    ),
    (
        "axis_evidence",
        """
        MATCH (cm:Kb:CensusMap {rom: $census_rom})-[:CENSUS_AXIS_X|CENSUS_AXIS_Y]->
              (ca:Kb:CensusAxis {rom: $census_rom})
        MATCH (ax:Kb:Symbol {layout: cm.layout, kind: 'axis', address: ca.address})
              -[r]-(fw:Kb:Symbol {layout: cm.layout})
        WHERE r.src = 'links'
          AND (startNode(r) = ax OR type(r) IN ['LOOKUP', 'INPUT'])
        MATCH (b:Kb:DiagnosticBinding {rom: $rom})-[:BINDS_SYMBOL]->(fw)
        WITH cm, b,
             CASE
               WHEN size(coalesce(r.role, [])) > 0 THEN r.role
               WHEN type(r) = 'INDEX' THEN ['indexed_by']
               WHEN type(r) = 'LOOKUP' THEN ['writes']
               WHEN type(r) = 'READER' THEN ['consumer']
               ELSE [toLower(type(r))]
             END AS edge_roles
        UNWIND edge_roles AS role
        RETURN cm.addr AS map_addr, b.diagnostic_label AS diagnostic_label,
               b.diagnostic_key AS diagnostic_key, b.diagnostic_name AS diagnostic_name,
               b.confidence AS confidence, b.applicability AS applicability,
               b.priority AS priority,
               collect(DISTINCT role) AS relation_roles
        """,
    ),
)


def map_diagnostic_bindings(
    session: _GraphSession,
    rom: str,
    *,
    census_rom: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Return direct and provenance-reachable diagnostic bindings per map address.

    Non-`7mfk` exact-code sibling ROMs do not materialize separate `:Kb:CensusMap`
    nodes in Memgraph; callers querying such a ROM must pass its layout's canonical
    `census_rom` (as `calibration_facts()` resolves automatically).
    """
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    effective_census = census_rom or rom
    for relation, query in MAP_BINDING_QUERIES:
        for row in session.run(query, rom=rom, census_rom=effective_census):
            binding: dict[str, Any] = {
                **{field: row[field] for field in MAP_BINDING_FIELDS},
                "relation": relation,
            }
            roles = row.get("relation_roles")
            if roles:
                binding["relation_roles"] = sorted({str(role) for role in roles if role})
            result[str(row["map_addr"])].append(binding)
    return dict(result)


def _recharacterize_sibling(
    rom: str,
    maps: dict[str, dict[str, Any]],
    axes: dict[str, dict[str, Any]],
    root: Path,
) -> None:
    """Measure exact bytes of `rom` when census geometry was inherited from a sibling."""
    try:
        img = romkit.load(rom, root / CATALOG)
    except (OSError, ValueError) as error:
        raise KbError(
            f"{rom}: failed to load ROM image for calibration facts: {error}", 6
        ) from None
    for addr, m in maps.items():
        storage = m.get("storagetype")
        width = m.get("width")
        height = m.get("height")
        if not isinstance(storage, str) or not isinstance(width, int):
            continue
        height_arg = height if isinstance(height, int) else None
        try:
            cells = img.table(addr, width, height_arg, storage)
        except ValueError as error:
            raise KbError(f"{rom}: map {addr} ({width}x{height} {storage}): {error}", 6) from None
        measured = romkit.measure([val for row in cells for val in row])
        m["rom"] = rom
        m["key"] = f"{rom}:{addr}"
        m["vmin"] = measured["vmin"]
        m["vmax"] = measured["vmax"]
        m["values_hash"] = measured["values_hash"]
    for addr, x in axes.items():
        storage = x.get("storagetype")
        length = x.get("len")
        if not isinstance(storage, str) or not isinstance(length, int):
            continue
        try:
            values = img.values(addr, length, storage)
        except ValueError as error:
            raise KbError(f"{rom}: axis {addr} ({length} x {storage}): {error}", 6) from None
        x["rom"] = rom
        x["key"] = f"{rom}:{addr}"
        x["values"] = values
        x["monotonic"] = romkit.monotone(values)


def calibration_facts(
    rom: str,
    *,
    session: _GraphSession | None = None,
    root: Path = ROOT,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fetch census geometry, ROM measurements, and KB semantics for `rom`."""
    with reader.session(root) if session is None else nullcontext(session) as s:
        layout, census_rom = _image_layout(s, rom)
        maps: dict[str, dict[str, Any]] = {
            str(r["a"]): dict(r["m"])
            for r in s.run(
                "MATCH (m:Kb:CensusMap {rom: $rom}) RETURN m.addr AS a, properties(m) AS m",
                rom=census_rom,
            )
        }
        for r in s.run(
            "MATCH (m:Kb:CensusMap {rom: $rom})-[:CENSUS_VIA]->(w:Kb:CensusInterp) "
            "OPTIONAL MATCH (w)-[:CENSUS_KERNEL]->(k:Kb:CensusInterp) "
            "RETURN m.addr AS a, collect(DISTINCT w.addr) AS wrappers, "
            "collect(DISTINCT w.step) AS steps, collect(DISTINCT k.addr) AS kernels",
            rom=census_rom,
        ):
            maps[str(r["a"])].update(
                wrappers=list(r["wrappers"]),
                steps=[x for x in r["steps"] if x],
                kernels=list(r["kernels"]),
            )
        for r in s.run(
            "MATCH (f:Kb:Function)-[:CENSUS_ACCESS]->(m:Kb:CensusMap {rom: $rom}) "
            "RETURN m.addr AS a, collect(DISTINCT f.address) AS accessors",
            rom=census_rom,
        ):
            maps[str(r["a"])]["accessors"] = [f"{int(a):08x}" for a in r["accessors"]]
        axes: dict[str, dict[str, Any]] = {
            str(r["a"]): dict(r["x"])
            for r in s.run(
                "MATCH (x:Kb:CensusAxis {rom: $rom}) RETURN x.addr AS a, properties(x) AS x",
                rom=census_rom,
            )
        }
        for rel, key in (("CENSUS_AXIS_X", "axis_x"), ("CENSUS_AXIS_Y", "axis_y")):
            for r in s.run(
                f"MATCH (m:Kb:CensusMap {{rom: $rom}})-[:{rel}]->(x:Kb:CensusAxis {{rom: $rom}}) "
                "RETURN m.addr AS a, collect(DISTINCT x.addr) AS ax",
                rom=census_rom,
            ):
                maps[str(r["a"])][key] = list(r["ax"])

        tbl_sem, axis_sem = _symbol_semantics(s, layout, rom)
        tbl_ops, axis_ops = _lookup_operands(s, layout)
        diag_by_map = map_diagnostic_bindings(s, rom, census_rom=census_rom)

    if census_rom != rom:
        _recharacterize_sibling(rom, maps, axes, root)

    for addr, m in maps.items():
        sem = tbl_sem.get(addr, {})
        m["confidence"] = sem.get("level") or "candidate"
        m["role"] = sem.get("role") or "table"
        m["semantics"] = sem.get("summary") or ""
        m["note"] = sem.get("note") or ""
        m["units"] = sem.get("unit") or ""
        m["scale_expr"] = sem.get("scale") or ""
        m["to_byte"] = sem.get("to_raw") or ""
        m["scale_conf"] = sem.get("scale_level") or ""
        m["lookup_operands"] = tbl_ops.get(addr, [])
        m["diagnostic_bindings"] = diag_by_map.get(addr, [])
        for list_key in ("wrappers", "kernels", "steps", "accessors", "axis_x", "axis_y"):
            m.setdefault(list_key, [])
    for addr, x in axes.items():
        sem = axis_sem.get(addr, {})
        x["kind"] = sem.get("quantity") or ""
        x["units"] = sem.get("unit") or ""
        x["scale_expr"] = sem.get("scale") or ""
        x["to_byte"] = sem.get("to_raw") or ""
        x["scale_conf"] = sem.get("scale_level") or ""
        x["note"] = sem.get("note") or ""
        x["lookup_operands"] = axis_ops.get(addr, [])
    return maps, axes


def target_calibrations(
    session: _GraphSession,
    layout: str,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Read local scale and static column labels of relocated calibrations."""
    entity = {"axis": "Axis", "tbl": "Map"}
    return {
        (entity[str(row["kind"])], f"{int(row['address']):08x}"): {
            key: row[key]
            for key in ("units", "scale_expr", "to_byte", "scale_conf", "static_axis_x", "note")
        }
        for row in session.run(
            "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {layout: $layout}) "
            "WHERE s.kind IN ['axis', 'tbl'] "
            "AND (s.scale_level IN ['code', 'silicon', 'unknown', 'pattern'] "
            "OR s.editor.static_axis_x IS NOT NULL) "
            "RETURN s.kind AS kind, s.address AS address, s.scale_level AS scale_conf, "
            "coalesce(s.unit, m.unit) AS units, coalesce(s.scale, m.scale) AS scale_expr, "
            "coalesce(s.to_raw, m.to_raw) AS to_byte, s.editor.static_axis_x AS static_axis_x, "
            "s.note AS note",
            layout=layout,
        )
    }


def show_calibration(
    rom: str,
    addr: str,
    *,
    session: _GraphSession | None = None,
    root: Path = ROOT,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """Return `(map_dict, axis_dict, related_axes)` for `tools/mapkit/show.py`."""
    maps, axes = calibration_facts(rom, session=session, root=root)
    m = maps.get(addr)
    x = axes.get(addr)
    related_axes: dict[str, dict[str, Any]] = {}
    if m is not None:
        for ax_addr in [*m["axis_x"], *m["axis_y"]]:
            if ax_addr in axes:
                related_axes[ax_addr] = axes[ax_addr]
    return m, x, related_axes


def _index_links(model: Model, layout: str) -> dict[str, list[dict[str, Any]]]:
    by_meaning: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for link in model.links:
        allowed = link.props.get("layouts")
        if allowed is not None and layout not in allowed:
            continue
        owner_sym = link.owner.symbols.get(layout)
        to_sym = link.to.symbols.get(layout)
        if owner_sym is None or to_sym is None:
            continue
        for direction, owner_key, other, other_sym in (
            ("out", link.owner.key, link.to, to_sym),
            ("in", link.to.key, link.owner, owner_sym),
        ):
            by_meaning[owner_key].append(
                {
                    "type": link.type,
                    "direction": direction,
                    "other": other.key,
                    "other_addr": f"{other_sym.address:08x}",
                    "roles": sorted(link.roles),
                    "offset": link.offset,
                    "slot": link.slot,
                }
            )
    return by_meaning


def layout_symbols(
    layout: str,
    kinds: str | tuple[str, ...],
    *,
    root: Path = ROOT,
) -> dict[str, dict[str, Any]]:
    """Offline compiled-model view of symbols on `layout` keyed by 8-hex address."""
    model = compiled_model(root)
    links_by_meaning = _index_links(model, layout)
    wanted = (kinds,) if isinstance(kinds, str) else tuple(kinds)
    result: dict[str, dict[str, Any]] = {}
    for key, symbol in sorted(model.symbols.items(), key=lambda pair: pair[0].address):
        if key.layout != layout or key.kind not in wanted or symbol.meaning is None:
            continue
        meaning = symbol.meaning
        addr = f"{symbol.address:08x}"
        result[addr] = {
            "addr": addr,
            "address": symbol.address,
            "kind": symbol.kind,
            "name": meaning.name,
            "meaning": meaning.key,
            "level": symbol.value("level") or "",
            "contract_level": symbol.value("contract_level") or "",
            "scale_level": symbol.value("scale_level") or "",
            "role": symbol.value("role") or "",
            "summary": symbol.value("summary") or "",
            "contract": symbol.value("contract") or "",
            "unit": symbol.value("unit") or "",
            "scale": symbol.value("scale") or "",
            "to_raw": symbol.value("to_raw") or "",
            "quantity": symbol.value("quantity") or "",
            "access": symbol.value("access") or "",
            "cols": symbol.value("cols"),
            "rows": symbol.value("rows"),
            "storage": symbol.value("storage") or "",
            "note": _join_note(symbol.props.get("note"), meaning.props.get("note")),
            "evidence": list(symbol.evidence),
            "diagnostic": list(meaning.tables.get("diagnostic", ())),
            "sources": sorted(symbol.sources | meaning.sources),
            "links": links_by_meaning.get(meaning.key, []),
        }
    return result


def diagnostic_bindings(
    layout: str = "7mfk",
    *,
    root: Path = ROOT,
) -> list[dict[str, Any]]:
    """Offline compiled-model view of `[[diagnostic]]` bindings owned by `layout`."""
    model = compiled_model(root)
    rows: list[dict[str, Any]] = []
    for meaning, symbol, fw_label, bindings in _graph_external.iter_binding_meanings(
        model, layout=layout
    ):
        for binding in bindings:
            claim = binding.get("claim")
            if not isinstance(claim, Mapping):
                continue
            evidence_raw = binding.get("evidence", ())
            evidence = list(evidence_raw) if isinstance(evidence_raw, (list, tuple)) else []
            rows.append(
                {
                    "id": str(binding["id"]),
                    "kind": str(binding["kind"]),
                    "firmware_kind": symbol.kind,
                    "firmware_label": fw_label,
                    "firmware_addr": f"{symbol.address:08x}",
                    "diagnostic_label": str(binding["label"]),
                    "diagnostic_key": str(binding["key"]),
                    "source_claim_label": str(claim["label"]),
                    "source_claim_id": str(claim["id"]),
                    "confidence": str(binding["level"]),
                    "applicability": str(binding["applicability"]),
                    "rom_scope": str(binding["scope"]),
                    "priority": int(str(binding["priority"])),
                    "note": str(binding.get("note") or ""),
                    "evidence": evidence,
                    "meaning": meaning.key,
                }
            )
    rows.sort(key=lambda item: item["id"])
    return rows


def _hardware_evidence_keys(items: Iterable[object]) -> list[str]:
    keys: list[str] = []
    for item in items:
        if isinstance(item, Mapping) and item.get("kind") == "hardware":
            key = item.get("key") or item.get("value")
            if isinstance(key, str) and key:
                keys.append(key)
    return keys


def silicon_claims(*, root: Path = ROOT) -> list[dict[str, Any]]:
    """Return every symbol or link claim at `silicon` level with its hardware evidence."""
    model = compiled_model(root)
    claims: list[dict[str, Any]] = []
    ordered = sorted(model.symbols.items(), key=lambda pair: (pair[0].layout, pair[0].address))
    for key, symbol in ordered:
        if symbol.meaning is None:
            continue
        for level_key, supports in (
            ("level", "identity"),
            ("contract_level", "contract"),
            ("scale_level", "scale"),
        ):
            if symbol.value(level_key) != "silicon":
                continue
            hw_keys = _hardware_evidence_keys(
                item for item in symbol.evidence if item.get("supports", "identity") == supports
            )
            # Some silicon claims inherit hardware evidence through symbol/meaning links.
            cites = [
                item["to"].key
                for item in symbol.evidence
                if item.get("supports", "identity") == supports
                and isinstance(item.get("to"), SymbolKey)
            ]
            claims.append(
                {
                    "subject": key.key,
                    "layout": key.layout,
                    "kind": key.kind,
                    "address": f"{key.address:08x}",
                    "meaning": symbol.meaning.key,
                    "claim": level_key,
                    "supports": supports,
                    "hardware_keys": hw_keys,
                    "cites": cites,
                    "sources": sorted(symbol.sources | symbol.meaning.sources),
                }
            )
    return claims
