"""Read-only symbol channels and architecture candidates."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from kb import compile as kb_compile
from kb import l0graph, match, repo, write
from kb.answer import DETAIL, FACTS, IDENTITY, Answer
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

PROCEDURE = "leiden_community_detection.get_subgraph"
RW_MODES = tuple(sorted(l0graph.RAM_ACCESS_MODES))
RESOLUTION = 0.05
QUERY = """
MATCH (f:Kb:Function {layout: $layout})
OPTIONAL MATCH (f)-[c:CALL]->(b:Kb:Function {layout: $layout})
WITH collect(DISTINCT f) AS fns, collect(DISTINCT c) AS calls
UNWIND fns AS x
OPTIONAL MATCH (x)-[a:ACCESS]->(l:Kb:Location {layout: $layout, space: 'ram'})
WHERE any(m IN coalesce(a.modes, []) WHERE m IN $rw)
WITH fns + collect(DISTINCT l) AS nodes, calls + collect(DISTINCT a) AS rels
WHERE size(rels) > 0
CALL leiden_community_detection.get_subgraph(nodes, rels, 'weight', 1.0, 0.01, $resolution)
YIELD node, community_id
WHERE node:Kb:Function
OPTIONAL MATCH (node)<-[:AT]-(s:Kb:Symbol)<-[:HAS]-(m:Kb:Meaning)
OPTIONAL MATCH (m)-[:BLOCK]->(b:Kb:Entity {kind: 'block'})
RETURN node.address AS address, community_id AS community,
       s.name AS name, m.key AS meaning, b.key AS block
ORDER BY address
"""


def symbol_channels(result: Any) -> dict[str, list[dict[str, Any]]]:  # noqa: ANN401
    """Retain each independent search channel without promoting its candidates."""
    channels: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for address, candidate in sorted(
        result.candidates.items(), key=lambda item: (-item[1].votes, item[0])
    ):
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in candidate.items or [candidate.evidence]:
            if item not in grouped[item["kind"]]:
                grouped[item["kind"]].append(item)
        for kind, items in grouped.items():
            channels[kind].append(
                {
                    "address": address,
                    "votes": candidate.votes,
                    "evidence": items,
                    "producer": "candidate",
                }
            )
    return dict(sorted(channels.items()))


def symbols(
    graph: Any,  # noqa: ANN401
    reference: str,
    layout_id: str,
    root: Path = repo.ROOT,
) -> Answer:
    """Candidates from the primary L0 matchers, with explicit evidence channels."""
    layout = repo.layout(layout_id, root).id
    model = kb_compile.cached(root)
    meaning, origin = write.graph_resolver(graph, model, root, log=lambda _message: None)(reference)
    origin = origin or meaning.home_symbol
    if origin is None:
        raise KbError(f"{reference}: no source symbol for suggestions", code=5)
    answer = Answer(f"kb suggest {reference} --layout {layout}")
    answer.section(None, IDENTITY, [f"{origin.key.location} {meaning.key}: candidates on {layout}"])
    held = meaning.symbols.get(layout)
    if held is not None:
        answer.section(
            None, FACTS, [f"Existing binding: {held.key.location}; no candidate is recorded."]
        )
        answer.data = {
            "source": origin.key.location,
            "layout": layout,
            "existing": held.key.location,
            "channels": {},
        }
        return answer
    result = match.search(model, origin, layout)
    channels = symbol_channels(result)
    if not channels:
        answer.section(
            None, FACTS, [f"No candidates from {result.method}; correspondence is unresolved."]
        )
    for kind, rows in channels.items():
        answer.section(
            None, FACTS, [f"[candidate] {kind}: {len(rows)} candidates; evidence kind {kind}"]
        )
        answer.section(
            None,
            DETAIL,
            [
                f"  {layout}:{row['address']:08x} votes {row['votes']}; "
                f"{len(row['evidence'])} source placements"
                for row in rows
            ],
        )
    answer.section(None, FACTS, ["Suggestions do not bind symbols or change knowledge levels."])
    answer.data = {
        "source": origin.key.location,
        "layout": layout,
        "method": result.method,
        "channels": channels,
        "producer": "candidate",
    }
    return answer


def communities(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Dominant placed blocks guide candidates; ties remain alternatives."""
    groups: dict[object, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[row["community"]].append(row)
    found: list[dict[str, Any]] = []
    for members in groups.values():
        unplaced = [row for row in members if not row.get("block")]
        if not unplaced:
            continue
        votes = Counter(row["block"] for row in members if row.get("block"))
        most = max(votes.values(), default=0)
        blocks = sorted(block for block, count in votes.items() if count == most)
        found.append(
            {
                "community": members[0]["community"],
                "members": len(members),
                "placed": sum(votes.values()),
                "votes": dict(sorted(votes.items())),
                "blocks": blocks,
                "new_block": not blocks,
                "functions": sorted(unplaced, key=lambda row: row["address"]),
            }
        )
    return sorted(found, key=lambda item: item["functions"][0]["address"])


def blocks(graph: Any, layout_id: str, root: Path = repo.ROOT) -> Answer:  # noqa: ANN401
    layout = repo.layout(layout_id, root).id
    available = graph.run(
        "CALL mg.procedures() YIELD name, is_write WHERE name = $name RETURN name, is_write",
        name=PROCEDURE,
    )
    if not available or available[0]["is_write"]:
        raise KbError(
            f"no read-only {PROCEDURE} is installed; block candidates require "
            "the configured MAGE procedure",
            code=6,
        )
    rows = graph.run(QUERY, layout=layout, rw=RW_MODES, resolution=RESOLUTION)
    groups = communities(rows)
    unplaced = sum(len(item["functions"]) for item in groups)
    stats = graph.run(
        "MATCH (a:Kb:Function {layout: $layout})-[r:CALL]->"
        "(b:Kb:Function {layout: $layout}) "
        "RETURN 'CALL' AS kind, count(r) AS count "
        "UNION ALL "
        "MATCH (a:Kb:Function {layout: $layout})-[r:ACCESS]->"
        "(l:Kb:Location {layout: $layout, space: 'ram'}) "
        "WHERE any(m IN coalesce(r.modes, []) WHERE m IN $rw) "
        "RETURN 'ACCESS' AS kind, count(r) AS count",
        layout=layout,
        rw=RW_MODES,
    )
    counts = {row["kind"]: row["count"] for row in stats}
    answer = Answer(f"kb suggest --blocks --layout {layout}")
    answer.section(
        None,
        IDENTITY,
        [f"[candidate] leiden_community_detection on {layout}: calls and RAM accesses"],
    )
    answer.section(
        None,
        FACTS,
        [
            (
                f"{len(rows)} functions; {counts.get('CALL', 0)} calls; "
                f"{counts.get('ACCESS', 0)} RAM accesses; "
                f"{unplaced} unplaced functions in {len(groups)} candidate communities"
            ),
            "Candidates require review; they do not change blocks or knowledge levels.",
        ],
    )
    for item in groups:
        targets = ", ".join(item["blocks"]) if item["blocks"] else "new block"
        votes = ", ".join(f"{block} {count}" for block, count in item["votes"].items())
        answer.section(
            None,
            DETAIL,
            [
                f"[candidate] {targets}: {item['placed']}/{item['members']} placed"
                + (f"; votes {votes}" if votes else ""),
                *(
                    f"  {layout}:{row['address']:08x} "
                    f"{row.get('meaning') or row.get('name') or 'unreviewed function'}"
                    for row in item["functions"]
                ),
            ],
        )
    answer.data = {
        "producer": "candidate",
        "layout": layout,
        "procedure": PROCEDURE,
        "params": {
            "weight_property": "weight",
            "gamma": 1.0,
            "theta": 0.01,
            "resolution_parameter": RESOLUTION,
        },
        "functions": len(rows),
        "edges": counts,
        "unplaced": unplaced,
        "communities": groups,
    }
    return answer
