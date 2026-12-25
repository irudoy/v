"""Atlas snapshot graph query and carrier/cluster derivation for `kb.api`."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any, cast

from kb import carriers, graph, reader, repo, vocab
from kb import cluster as kb_cluster

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

CLUSTER_MIN_FUNCTIONS = 20


def _identifier(reference: str) -> str:
    return reference.split("/", maxsplit=1)[0].replace("_", "-")


def _readable_name(slug: str) -> str:
    return " ".join(part.capitalize() for part in slug.replace("_", "-").split("-") if part)


def _query_snapshot_rows(session: reader.ReadGraph) -> dict[str, Any]:
    def nodes(label: str) -> list[dict[str, Any]]:
        return [
            dict(row["node"])
            for row in session.run(f"MATCH (n:Kb:{label}) RETURN properties(n) AS node")
        ]

    meta = graph.meta(cast("graph.Graph", session))
    if meta is None:
        raise repo.KbError("kb graph metadata is missing")

    return {
        "fingerprint": meta["fingerprint"],
        "layouts": nodes("Layout"),
        "meanings": nodes("Meaning"),
        "entities": nodes("Entity"),
        "images": session.run(
            "MATCH (i:Kb:Image)-[:IN]->(l:Kb:Layout) RETURN i.key AS image, l.key AS layout"
        ),
        "symbols": [
            {"meaning": row["meaning"], "props": dict(row["symbol"])}
            for row in session.run(
                "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol) "
                "RETURN m.key AS meaning, properties(s) AS symbol"
            )
        ],
        "statuses": [
            {"meaning": row["meaning"], "layout": row["layout"], "props": dict(row["relation"])}
            for row in session.run(
                "MATCH (m:Kb:Meaning)-[r:STATUS]->(l:Kb:Layout) "
                "RETURN m.key AS meaning, l.key AS layout, properties(r) AS relation"
            )
        ],
        "analogs": [
            {"from": row["from"], "to": row["to"], "props": dict(row["relation"])}
            for row in session.run(
                "MATCH (m:Kb:Meaning)-[r:ANALOG]->(n:Kb:Meaning) "
                "RETURN m.key AS from, n.key AS to, properties(r) AS relation"
            )
        ],
        "entity_refs": session.run(
            "MATCH (e:Kb:Entity)-[r:STAGE|BLOCK|REGISTER|FUNCTION|OUTPUT]->(t:Kb) "
            "RETURN e.key AS from, type(r) AS kind, t.key AS to"
        ),
        "steps": [
            {"chain": row["chain"], "order": row["order"], "props": dict(row["step"])}
            for row in session.run(
                'MATCH (e:Kb:Entity {kind: "chain"})-[r:STEP]->(s:Kb:Step) '
                "RETURN e.key AS chain, r.order AS order, properties(s) AS step"
            )
        ],
        "step_refs": session.run(
            "MATCH (s:Kb:Step)-[r:FROM|TO|THROUGH]->(m:Kb:Meaning) "
            "RETURN s.key AS from, type(r) AS kind, r.order AS order, m.key AS to"
        ),
        "links": [
            {
                "from": row["from"],
                "to": row["to"],
                "kind": row["kind"],
                "props": dict(row["relation"]),
            }
            for row in session.run(
                'MATCH (a:Kb:Symbol)-[r]->(b:Kb:Symbol) WHERE r.src = "links" '
                "RETURN a.key AS from, b.key AS to, type(r) AS kind, properties(r) AS relation"
            )
            if row["kind"].lower() in vocab.LINK_TYPES
        ],
        "calls": session.run(
            'MATCH (s:Kb:Symbol {kind: "fn"}) '
            "WITH collect([s.layout, s.address]) AS bound "
            "MATCH (a:Kb:Function)-[:CALL]->(b:Kb:Function) "
            "WHERE [a.layout, a.address] IN bound AND [a.layout, b.address] IN bound "
            "RETURN a.layout AS layout, a.address AS source, b.address AS target"
        ),
        "accesses": session.run(
            "MATCH (s:Kb:Symbol)-[:AT]->(:Kb:Location)<-[a:ACCESS]-(f:Kb:Function) "
            'MATCH (g:Kb:Symbol {kind: "fn"})-[:AT]->(f) '
            "RETURN g.key AS source, s.key AS target, "
            "a.modes AS modes, a.producer AS producer, "
            "a.read_mask AS read_mask, a.write_mask AS write_mask"
        ),
        "census_maps": session.run(
            "MATCH (m:Kb:CensusMap) RETURN m.rom AS image, m.addr AS address, "
            "m.width AS width, m.height AS height, m.storagetype AS storage"
        ),
        "census_axes": session.run(
            "MATCH (a:Kb:CensusAxis) RETURN a.rom AS image, a.addr AS address, "
            "a.len AS count, a.storagetype AS storage"
        ),
        "census_axis_uses": session.run(
            "MATCH (m:Kb:CensusMap)-[:CENSUS_AXIS_X|CENSUS_AXIS_Y]->(a:Kb:CensusAxis) "
            "RETURN m.rom AS image, m.addr AS map, a.addr AS address"
        ),
        "diagnostic_bindings": session.run(
            "MATCH (b:Kb:DiagnosticBinding) "
            "RETURN b.rom AS rom, b.local_id AS id, b.firmware_addr AS firmware_addr, "
            "b.diagnostic_label AS diagnostic_label, b.kind AS kind, "
            "b.confidence AS confidence, b.note AS note, b.src AS src"
        ),
    }


def _index_cluster_inputs(
    rows: Mapping[str, Any],
) -> tuple[
    dict[str, dict[str, dict[int, str]]],
    dict[str, list[tuple[int, int]]],
    dict[str, dict[int, set[int]]],
]:
    meanings_by_key = {item["key"]: item for item in rows["meanings"]}
    fn_by_layout_block: dict[str, dict[str, dict[int, str]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    sym_info: dict[str, tuple[str, str, int]] = {}
    for row in rows["symbols"]:
        props = row["props"]
        sym_info[props["key"]] = (props["layout"], props["kind"], props["address"])
        if props.get("kind") != "fn":
            continue
        meaning = meanings_by_key.get(row["meaning"], {})
        blk = meaning.get("block")
        if blk:
            fn_by_layout_block[props["layout"]][blk][props["address"]] = (
                meaning.get("name") or props.get("name") or f"fn_{props['address']:08x}"
            )
    calls_by_layout: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for row in rows["calls"]:
        calls_by_layout[row["layout"]].append((row["source"], row["target"]))
    rw_modes = set(carriers.RW_MODES)
    ram_users_by_layout: dict[str, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for row in rows["accesses"]:
        if not (set(row.get("modes") or ()) & rw_modes):
            continue
        src = sym_info.get(row["source"])
        dst = sym_info.get(row["target"])
        if src and dst and src[0] == dst[0] and src[1] == "fn" and dst[1] == "ram":
            ram_users_by_layout[src[0]][dst[2]].add(src[2])
    return fn_by_layout_block, calls_by_layout, ram_users_by_layout


def _compute_carriers_and_clusters(
    session: reader.ReadGraph, rows: Mapping[str, Any]
) -> tuple[dict[str, dict[int, dict[str, Any]]], dict[tuple[str, str], dict[str, Any]]]:
    layout_carriers: dict[str, dict[int, dict[str, Any]]] = {}
    layout_clusters: dict[tuple[str, str], dict[str, Any]] = {}
    fn_by_layout_block, calls_by_layout, ram_users_by_layout = _index_cluster_inputs(rows)
    has_louvain = bool(
        session.run(
            "CALL mg.procedures() YIELD name, is_write "
            "WHERE name = $name AND NOT is_write RETURN name",
            name=kb_cluster.LOUVAIN_PROCEDURE,
        )
    )
    for item in rows["layouts"]:
        layout_id = item["key"]
        if not item.get("l0"):
            continue
        by_addr = carriers.classify_layout(session, layout_id)
        layout_carriers[layout_id] = by_addr
        if not has_louvain:
            continue
        layout_calls = calls_by_layout.get(layout_id, ())
        layout_ram_users = ram_users_by_layout.get(layout_id, {})
        for blk_key, fn_map in sorted(fn_by_layout_block.get(layout_id, {}).items()):
            if len(fn_map) < CLUSTER_MIN_FUNCTIONS:
                continue
            fn_set = set(fn_map)
            blk_calls = [(s, t) for s, t in layout_calls if s in fn_set and t in fn_set and s != t]
            blk_ram_users = {
                r_addr: users & fn_set
                for r_addr, users in layout_ram_users.items()
                if users & fn_set
            }
            part = kb_cluster.partition_block(
                session,
                layout_id,
                blk_key.split("/")[0],
                fn_map,
                blk_calls,
                blk_ram_users,
                by_addr,
            )
            layout_clusters[(layout_id, _identifier(blk_key))] = {
                "clusters": [
                    {
                        "id": entry["id"],
                        "slug": entry["slug"],
                        "label": _readable_name(entry["slug"]) or entry["slug"],
                        "curated": False,
                        "isolated": False,
                        "members": entry["members"],
                        "coordinators": entry["coordinators"],
                    }
                    for entry in part["clusters"]
                ],
                "isolated": part["isolated"],
                "bus_signals": part["bus_signals"],
            }
    return layout_carriers, layout_clusters


def atlas_snapshot(root: Path = repo.ROOT) -> dict[str, Any]:
    """Read one consistent atlas snapshot under an isolated read transaction."""
    with reader.graph_session(root) as session:
        rows = _query_snapshot_rows(session)
        rows["carriers"], rows["clusters"] = _compute_carriers_and_clusters(session, rows)
    return rows


def raw_bound_calls(root: Path = repo.ROOT) -> tuple[str, list[dict[str, Any]]]:
    """Return `(fingerprint, all_calls)` for snapshot verification tests."""
    with reader.graph_session(root) as session:
        meta = graph.meta(cast("graph.Graph", session))
        if meta is None:
            raise repo.KbError("kb graph metadata is missing")
        calls = session.run(
            "MATCH (a:Kb:Function)-[:CALL]->(b:Kb:Function) "
            "RETURN a.layout AS layout, a.address AS source, b.address AS target"
        )
    return str(meta["fingerprint"]), calls
