"""Ranking, labeling, types, and Answer formatting helpers for `kb.cluster`."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypedDict

from kb.answer import DETAIL, FACTS, IDENTITY, LINKS, Answer

if TYPE_CHECKING:
    from collections.abc import Mapping

BLOCK_LOOKUP_QUERY = """
MATCH (b:Kb:Entity {kind: 'block'})
WHERE b.key = $key OR b.name = $name
RETURN b.key AS key, b.name AS name, b.title AS title, b.home AS home,
       b.summary AS summary, b.subblock AS subblocks
"""

BLOCK_FUNCTIONS_QUERY = """
MATCH (m:Kb:Meaning {block: $block, kind: 'fn'})
      -[:HAS]->(s:Kb:Symbol {layout: $layout})-[:AT]->(f:Kb:Function)
OPTIONAL MATCH (m)<-[:READER]-(tm:Kb:Meaning {kind: 'tbl'})-[:HAS]->(ts:Kb:Symbol {layout: $layout})
RETURN f.address AS address,
       m.key AS meaning,
       m.name AS name,
       s.name AS symbol_name,
       collect(DISTINCT {address: ts.address, meaning: tm.key, name: tm.name}) AS maps
ORDER BY address
"""

INTERNAL_CALLS_QUERY = """
MATCH (a:Kb:Function {layout: $layout})-[:CALL]->(b:Kb:Function {layout: $layout})
WHERE a.address IN $addrs AND b.address IN $addrs AND a.address <> b.address
RETURN a.address AS caller, b.address AS callee
ORDER BY caller, callee
"""

BLOCK_RAM_ACCESSES_QUERY = """
MATCH (f:Kb:Function {layout: $layout})
      -[a:ACCESS]->(loc:Kb:Location {layout: $layout, space: 'ram'})
WHERE f.address IN $addrs AND any(mode IN coalesce(a.modes, []) WHERE mode IN $rw)
RETURN f.address AS func_addr, loc.address AS ram_addr, a.modes AS modes
ORDER BY func_addr, ram_addr
"""

EXTERNAL_RAM_PARTNERS_QUERY = """
MATCH (f:Kb:Function {layout: $layout})
      -[a:ACCESS]->(loc:Kb:Location {layout: $layout, space: 'ram'})
WHERE loc.address IN $ram_addrs
  AND NOT f.address IN $block_addrs
  AND any(mode IN coalesce(a.modes, []) WHERE mode IN $rw)
OPTIONAL MATCH (m:Kb:Meaning)-[:HAS]->(:Kb:Symbol {layout: $layout})-[:AT]->(f)
RETURN loc.address AS ram_addr,
       coalesce(m.block, 'unassigned') AS other_block,
       a.modes AS modes
"""

EXTERNAL_CALL_PARTNERS_QUERY = """
MATCH (a:Kb:Function {layout: $layout})-[:CALL]->(b:Kb:Function {layout: $layout})
WHERE (a.address IN $addrs AND NOT b.address IN $addrs)
   OR (b.address IN $addrs AND NOT a.address IN $addrs)
OPTIONAL MATCH (ma:Kb:Meaning)-[:HAS]->(:Kb:Symbol {layout: $layout})-[:AT]->(a)
OPTIONAL MATCH (mb:Kb:Meaning)-[:HAS]->(:Kb:Symbol {layout: $layout})-[:AT]->(b)
RETURN a.address AS caller, b.address AS callee,
       coalesce(ma.block, 'unassigned') AS caller_block,
       coalesce(mb.block, 'unassigned') AS callee_block
"""

LOUVAIN_SUBGRAPH_QUERY = """
MATCH (f:Kb:Function {layout: $layout})
WHERE f.address IN $fn_addrs
WITH collect(f) AS fns
OPTIONAL MATCH (loc:Kb:Location {layout: $layout, space: 'ram'})
WHERE loc.address IN $ram_addrs
WITH fns, collect(loc) AS locs
UNWIND fns AS x
MATCH (x)-[r:CALL|ACCESS]->(y)
WHERE (type(r) = 'CALL' AND y IN fns)
   OR (type(r) = 'ACCESS' AND y IN locs
       AND any(mode IN coalesce(r.modes, []) WHERE mode IN $rw))
WITH fns + locs AS nodes, collect(DISTINCT r) AS rels
CALL community_detection.get_subgraph(nodes, rels) YIELD node, community_id
WHERE node:Kb:Function AND node.address IN $fn_addrs
RETURN node.address AS address, community_id AS community
ORDER BY address
"""

LEIDEN_SUBGRAPH_QUERY = """
MATCH (f:Kb:Function {layout: $layout})
WHERE f.address IN $fn_addrs
WITH collect(f) AS fns
OPTIONAL MATCH (loc:Kb:Location {layout: $layout, space: 'ram'})
WHERE loc.address IN $ram_addrs
WITH fns, collect(loc) AS locs
UNWIND fns AS x
MATCH (x)-[r:CALL|ACCESS]->(y)
WHERE (type(r) = 'CALL' AND y IN fns)
   OR (type(r) = 'ACCESS' AND y IN locs
       AND any(mode IN coalesce(r.modes, []) WHERE mode IN $rw))
WITH fns + locs AS nodes, collect(DISTINCT r) AS rels
CALL leiden_community_detection.get_subgraph(nodes, rels, 'weight', 1.0, 0.01, $resolution)
YIELD node, community_id
WHERE node:Kb:Function AND node.address IN $fn_addrs
RETURN node.address AS address, community_id AS community
ORDER BY address
"""

STOPWORDS = frozenset(
    {
        "update",
        "builder",
        "helper",
        "handler",
        "state",
        "mode",
        "word",
        "byte",
        "flag",
        "flags",
        "gate",
        "check",
        "init",
        "reset",
        "lookup",
        "selector",
        "coordinator",
        "producer",
        "publisher",
        "monitor",
        "controller",
        "dispatch",
        "apply",
        "copy",
        "step",
        "pair",
        "signed",
        "unsigned",
        "scaled",
        "bounded",
        "raw",
        "current",
        "active",
        "common",
        "primary",
        "secondary",
        "and",
        "of",
        "for",
        "the",
        "with",
        "from",
        "to",
        "or",
    }
)


class GraphRunner(Protocol):
    def run(self, query: str, **params: object) -> list[dict[str, object]]: ...


class FunctionInfo(TypedDict):
    address: int
    meaning: str
    name: str


class MapInfo(TypedDict):
    address: int
    meaning: str | None
    name: str | None


class FunctionRef(TypedDict):
    address: int
    ref: str
    meaning: str
    name: str


class MapRef(TypedDict):
    address: int
    ref: str
    meaning: str | None
    name: str | None


class SignalRef(TypedDict):
    address: int
    name: str
    meaning: str | None


class BusSignalInfo(TypedDict):
    address: int
    meaning: str | None
    name: str
    block_funcs: int
    rw_funcs: int
    rw_blocks: int


class CuratedMeta(TypedDict):
    slug: str
    title: str
    summary: str


class ClusterSummary(TypedDict):
    id: int
    label: str
    title: str
    summary: str
    curated: bool
    size: int
    coordinators: list[FunctionRef]
    maps: list[MapRef]
    inputs: list[SignalRef]
    outputs: list[SignalRef]
    members: list[FunctionRef]


class PartitionCluster(TypedDict):
    id: str
    slug: str
    members: list[int]
    coordinators: list[int]


class PartitionResult(TypedDict):
    clusters: list[PartitionCluster]
    isolated: list[int]
    bus_signals: list[int]


@dataclass(frozen=True)
class BlockAnswerInput:
    block_key: str
    block_slug: str
    block_title: str
    layout: str
    using_curated: bool
    algorithm: str
    procedure: str
    resolution: float | None
    include_flags: bool
    include_bus: bool
    function_count: int
    internal_calls_count: int
    clean_internal_ram_count: int
    clean_all_ram_count: int
    excluded_counts: Counter[str]
    bus_signals: list[BusSignalInfo]
    clean_upstream_blocks: Counter[str]
    clean_downstream_blocks: Counter[str]
    inter_cluster_edges: Counter[tuple[int, int]]
    clusters_out: list[ClusterSummary]
    isolated_out: list[FunctionRef]


def as_int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def as_opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def normalize_block_ref(text: str) -> tuple[str, str]:
    """Return `(key, name)` candidate pair for `ignition-timing` or `ignition_timing/block`."""
    cleaned = text.strip()
    if cleaned.endswith("/block"):
        name = cleaned[:-6].replace("-", "_")
    else:
        name = cleaned.replace("-", "_")
    return f"{name}/block", name


def _block_slug(block_key: str) -> str:
    return block_key[:-6].replace("_", "-") if block_key.endswith("/block") else block_key


def _pagerank(
    nodes: list[int],
    edges: list[tuple[int, int]],
    damping: float = 0.85,
    iterations: int = 30,
) -> dict[int, float]:
    """Deterministic local PageRank over a small cluster subgraph."""
    n = len(nodes)
    if n == 0:
        return {}
    outgoing: dict[int, list[int]] = {node: [] for node in nodes}
    for src, dst in edges:
        if src in outgoing and dst in outgoing and src != dst:
            outgoing[src].append(dst)
    rank = dict.fromkeys(nodes, 1.0 / n)
    base = (1.0 - damping) / n
    for _ in range(iterations):
        nxt = dict.fromkeys(nodes, base)
        dangling = sum(rank[node] for node in nodes if not outgoing[node])
        share = damping * dangling / n
        for node in nodes:
            nxt[node] += share
        for src, targets in outgoing.items():
            if targets:
                contrib = damping * rank[src] / len(targets)
                for dst in targets:
                    nxt[dst] += contrib
        rank = nxt
    return rank


def rank_coordinators(
    member_addrs: list[int],
    internal_calls: list[tuple[int, int]],
    ram_degree: Mapping[int, int],
) -> list[int]:
    """Order cluster members so entry coordinators/dispatchers appear first.

    Prefers functions that call other cluster members (especially call roots
    with `in_deg == 0` and `out_deg > 0`), breaking ties by reversed-call
    PageRank (authority as a coordinator), clean RAM touch count, and address.
    """
    member_set = set(member_addrs)
    out_deg: Counter[int] = Counter()
    in_deg: Counter[int] = Counter()
    reverse_edges: list[tuple[int, int]] = []
    for caller, callee in internal_calls:
        if caller in member_set and callee in member_set:
            out_deg[caller] += 1
            in_deg[callee] += 1
            reverse_edges.append((callee, caller))
    pr = _pagerank(sorted(member_addrs), reverse_edges)

    def sort_key(addr: int) -> tuple[int, int, int, float, int, int]:
        is_root_coord = 1 if (out_deg[addr] > 0 and in_deg[addr] == 0) else 0
        is_caller = 1 if out_deg[addr] > 0 else 0
        return (
            -is_root_coord,
            -is_caller,
            -out_deg[addr],
            -round(pr.get(addr, 0.0), 6),
            -ram_degree.get(addr, 0),
            addr,
        )

    return sorted(member_addrs, key=sort_key)


def cluster_label(member_names: list[str], coordinator_name: str, block_name: str) -> str:
    """Derive a concise deterministic label for an auto-discovered cluster."""
    block_tokens = set(re.split(r"[_-]+", (block_name or "").lower()))
    token_counts: Counter[str] = Counter()
    for name in member_names:
        tokens = [
            tok
            for tok in name.lower().split("_")
            if len(tok) > 1 and tok not in STOPWORDS and tok not in block_tokens
        ]
        for tok in set(tokens):
            token_counts[tok] += 1
    # Prefer tokens shared across multiple functions in the cluster.
    min_shared = 2 if len(member_names) >= 3 else 1
    shared = [
        tok
        for tok, cnt in sorted(token_counts.items(), key=lambda item: (-item[1], item[0]))
        if cnt >= min_shared
    ]
    if shared:
        return "_".join(shared[:3])
    return coordinator_name


def _overview_lines(clusters_out: list[ClusterSummary]) -> list[str]:
    lines: list[str] = []
    for cl in clusters_out:
        coords = ", ".join(f"{c['name']} ({c['ref']})" for c in cl["coordinators"])
        lines.append(
            f"  [{cl['id']}] {cl['label']} ({cl['size']} fn, {len(cl['maps'])} maps)  "
            f"coord: {coords}"
        )
        if cl["inputs"]:
            in_names = ", ".join(s["name"] for s in cl["inputs"][:5])
            extra = f" (+{len(cl['inputs']) - 5})" if len(cl["inputs"]) > 5 else ""
            lines.append(f"      in:  {in_names}{extra}")
        if cl["outputs"]:
            out_names = ", ".join(s["name"] for s in cl["outputs"][:5])
            extra = f" (+{len(cl['outputs']) - 5})" if len(cl["outputs"]) > 5 else ""
            lines.append(f"      out: {out_names}{extra}")
    return lines


def _partner_lines(
    clean_upstream_blocks: Counter[str],
    clean_downstream_blocks: Counter[str],
) -> list[str]:
    lines: list[str] = []
    if clean_upstream_blocks:
        up = ", ".join(
            f"{_block_slug(b)}({c})"
            for b, c in sorted(clean_upstream_blocks.items(), key=lambda item: (-item[1], item[0]))[
                :8
            ]
        )
        lines.append(f"  upstream:   {up}")
    if clean_downstream_blocks:
        down = ", ".join(
            f"{_block_slug(b)}({c})"
            for b, c in sorted(
                clean_downstream_blocks.items(), key=lambda item: (-item[1], item[0])
            )[:8]
        )
        lines.append(f"  downstream: {down}")
    return lines


def build_answer(ctx: BlockAnswerInput) -> Answer:
    """Build the token-budgeted Answer and structured data payload for `cluster.block`."""
    if ctx.using_curated:
        algo_desc = "curated"
    elif ctx.algorithm == "louvain":
        algo_desc = ctx.algorithm
    else:
        res = 0.05 if ctx.resolution is None else float(ctx.resolution)
        algo_desc = f"leiden(res={res:g})"
    kind_noun = "subblocks" if ctx.using_curated else "auto-clusters"
    answer = Answer(f"kb cluster {ctx.block_slug} --layout {ctx.layout} --budget <tokens>")
    answer.section(
        None,
        IDENTITY,
        [
            f"{ctx.block_key} ({ctx.block_title}) on {ctx.layout}: "
            f"{ctx.function_count} functions -> {len(ctx.clusters_out)} {kind_noun}"
            + (f", {len(ctx.isolated_out)} isolated" if ctx.isolated_out else "")
            + f" [{algo_desc}]"
        ],
    )

    excluded_parts = [
        f"{ctx.excluded_counts[k]} {k}"
        for k in ("struct_base", "flag_byte", "bus", "unannotated_hub")
        if ctx.excluded_counts[k]
    ]
    subgraph_line = (
        f"clean subgraph: {ctx.internal_calls_count} internal calls, "
        f"{ctx.clean_internal_ram_count} internal clean RAM carriers "
        f"({ctx.clean_all_ram_count} total clean RAM)"
    )
    partners_line = (
        f"clean external partners: {len(ctx.clean_upstream_blocks)} upstream, "
        f"{len(ctx.clean_downstream_blocks)} downstream blocks"
    )
    answer.section(
        None,
        FACTS,
        [
            subgraph_line,
            "excluded carriers: " + (", ".join(excluded_parts) if excluded_parts else "none"),
            partners_line,
        ],
    )
    answer.section("clusters", FACTS, _overview_lines(ctx.clusters_out))

    if ctx.inter_cluster_edges:
        flow_lines = [
            f"  [{c_from}] {ctx.clusters_out[c_from - 1]['label']} -> "
            f"[{c_to}] {ctx.clusters_out[c_to - 1]['label']} ({weight} clean links)"
            for (c_from, c_to), weight in sorted(
                ctx.inter_cluster_edges.items(), key=lambda item: (-item[1], item[0])
            )[:12]
        ]
        answer.section("inter-cluster flow", LINKS, flow_lines)

    if ctx.bus_signals:
        bus_lines = [
            f"  {ctx.layout}:{s['address']:08x} {s['name']} "
            f"({s['block_funcs']} funcs here; "
            f"{s['rw_funcs']} funcs / {s['rw_blocks']} blocks ROM-wide)"
            for s in ctx.bus_signals[:8]
        ]
        if len(ctx.bus_signals) > 8:
            bus_lines.append(f"  +{len(ctx.bus_signals) - 8} more bus signals")
        answer.section("bus inputs (excluded from clustering)", LINKS, bus_lines)

    if ctx.clean_upstream_blocks or ctx.clean_downstream_blocks:
        answer.section(
            "clean external partners",
            LINKS,
            _partner_lines(ctx.clean_upstream_blocks, ctx.clean_downstream_blocks),
        )

    if ctx.isolated_out:
        answer.section(
            "isolated functions",
            DETAIL + 1,
            [f"  {item['ref']} {item['meaning']}" for item in ctx.isolated_out],
        )

    for cl in ctx.clusters_out:
        answer.section(
            f"cluster {cl['id']}: {cl['label']} ({cl['size']} functions)",
            DETAIL,
            [f"  {m['ref']} {m['meaning']}" for m in cl["members"]],
        )

    answer.data = {
        "producer": "claim" if ctx.using_curated else "derived",
        "curated": ctx.using_curated,
        "block": ctx.block_key,
        "slug": ctx.block_slug,
        "title": ctx.block_title,
        "layout": ctx.layout,
        "algorithm": "curated" if ctx.using_curated else ctx.algorithm,
        "procedure": None if ctx.using_curated else ctx.procedure,
        "resolution": ctx.resolution if ctx.algorithm == "leiden" else None,
        "include_flags": ctx.include_flags,
        "include_bus": ctx.include_bus,
        "function_count": ctx.function_count,
        "internal_calls": ctx.internal_calls_count,
        "clean_internal_ram": ctx.clean_internal_ram_count,
        "excluded_carriers": dict(sorted(ctx.excluded_counts.items())),
        "bus_signals": ctx.bus_signals,
        "clean_partners": {
            "upstream": [
                {"block": b, "slug": _block_slug(b), "links": c}
                for b, c in sorted(
                    ctx.clean_upstream_blocks.items(), key=lambda item: (-item[1], item[0])
                )
            ],
            "downstream": [
                {"block": b, "slug": _block_slug(b), "links": c}
                for b, c in sorted(
                    ctx.clean_downstream_blocks.items(), key=lambda item: (-item[1], item[0])
                )
            ],
        },
        "inter_cluster_flow": [
            {"from": c_from, "to": c_to, "links": weight}
            for (c_from, c_to), weight in sorted(
                ctx.inter_cluster_edges.items(), key=lambda item: (-item[1], item[0])
            )
        ],
        "clusters": ctx.clusters_out,
        "isolated": ctx.isolated_out,
    }
    return answer
