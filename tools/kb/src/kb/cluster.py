"""MAGE-backed subsystem clustering and block outline over clean signal graphs.

Runs Memgraph MAGE community detection (`community_detection.get_subgraph` or
`leiden_community_detection.get_subgraph`) on a noise-filtered bipartite
subgraph of one architecture block (`Function` + clean RAM `Location`, joined
by internal `CALL` and actual R/W `ACCESS` edges), then ranks cluster
coordinators, interface signals, attached calibration maps, and clean external
partner blocks in deterministic order.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import re

from kb import carriers, repo
from kb.answer import Answer, DETAIL, FACTS, IDENTITY, LINKS
from kb.repo import KbError

LOUVAIN_PROCEDURE = "community_detection.get_subgraph"
LEIDEN_PROCEDURE = "leiden_community_detection.get_subgraph"
ALGORITHMS = ("louvain", "leiden")

# Unannotated RAM locations (no KB meaning) are capped at this total ROM
# read/write function fanout so unnamed hubs do not collapse communities.
UNANNOTATED_MAX_RW_FUNCS = 12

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

BLOCK_LOOKUP_QUERY = """
MATCH (b:Kb:Entity {kind: 'block'})
WHERE b.key = $key OR b.name = $name
RETURN b.key AS key, b.name AS name, b.title AS title, b.home AS home,
       b.summary AS summary, b.subblock AS subblocks
"""

BLOCK_FUNCTIONS_QUERY = """
MATCH (m:Kb:Meaning {block: $block, kind: 'fn'})-[:HAS]->(s:Kb:Symbol {layout: $layout})-[:AT]->(f:Kb:Function)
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
MATCH (f:Kb:Function {layout: $layout})-[a:ACCESS]->(loc:Kb:Location {layout: $layout, space: 'ram'})
WHERE f.address IN $addrs AND any(mode IN coalesce(a.modes, []) WHERE mode IN $rw)
RETURN f.address AS func_addr, loc.address AS ram_addr, a.modes AS modes
ORDER BY func_addr, ram_addr
"""

EXTERNAL_RAM_PARTNERS_QUERY = """
MATCH (f:Kb:Function {layout: $layout})-[a:ACCESS]->(loc:Kb:Location {layout: $layout, space: 'ram'})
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

WRITE_MODES = frozenset({"write", "read_write", "store", "update"})
READ_MODES = frozenset({"read", "read_write", "load"})


def normalize_block_ref(text: str) -> tuple[str, str]:
    """Return `(key, name)` candidate pair for `ignition-timing` or `ignition_timing/block`."""
    cleaned = text.strip()
    if cleaned.endswith("/block"):
        name = cleaned[:-6].replace("-", "_")
    else:
        name = cleaned.replace("-", "_")
    return f"{name}/block", name


def _check_procedure(graph, procedure: str) -> None:
    available = graph.run(
        "CALL mg.procedures() YIELD name, is_write WHERE name = $name RETURN name, is_write",
        name=procedure,
    )
    if not available or available[0]["is_write"]:
        raise KbError(
            f"no read-only {procedure} is installed; block clustering requires "
            "the configured MAGE procedure",
            code=6,
        )


def _pagerank(
    nodes: list[int], edges: list[tuple[int, int]], damping: float = 0.85, iterations: int = 30
) -> dict[int, float]:
    """Deterministic local PageRank over a small cluster subgraph."""
    n = len(nodes)
    if n == 0:
        return {}
    outgoing: dict[int, list[int]] = {node: [] for node in nodes}
    for src, dst in edges:
        if src in outgoing and dst in outgoing and src != dst:
            outgoing[src].append(dst)
    rank = {node: 1.0 / n for node in nodes}
    base = (1.0 - damping) / n
    for _ in range(iterations):
        nxt = {node: base for node in nodes}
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
    ram_degree: dict[int, int],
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

    def sort_key(addr: int):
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


def _excluded_roles(include_flags: bool, include_bus: bool) -> frozenset[str]:
    excluded = {"struct_base"}
    if not include_flags:
        excluded.add("flag_byte")
    if not include_bus:
        excluded.add("bus")
    return frozenset(excluded)


def _block_slug(block_key: str) -> str:
    return block_key[:-6].replace("_", "-") if block_key.endswith("/block") else block_key


def partition_block(
    graph,
    layout: str,
    block_name: str,
    fn_by_addr: dict[int, str],
    internal_calls: list[tuple[int, int]],
    ram_users: dict[int, set[int]],
    carrier_map: dict[int, dict],
    *,
    include_flags: bool = False,
    include_bus: bool = False,
) -> dict:
    """Fast MAGE Louvain partition over pre-fetched block calls and RAM users.

    Executes only one MAGE subgraph query per block; intended for bulk callers
    such as ROM Atlas snapshots that already hold the layout's calls/accesses.
    """
    fn_addrs = sorted(fn_by_addr)
    excluded_roles = _excluded_roles(include_flags, include_bus)
    clean_internal_ram: list[int] = []
    clean_ram_degree: Counter[int] = Counter()
    bus_signals: list[tuple[int, int, int]] = []
    for r_addr, users in sorted(ram_users.items()):
        info = carrier_map.get(r_addr)
        role = info["role"] if info else "private"
        unannotated_hub = (
            info is not None
            and not info["meaning_key"]
            and info["rw_funcs"] > UNANNOTATED_MAX_RW_FUNCS
        )
        if role in excluded_roles or unannotated_hub:
            if role == "bus" and info:
                bus_signals.append((-len(users), -info["rw_funcs"], r_addr))
            continue
        for f_addr in users:
            clean_ram_degree[f_addr] += 1
        if len(users) >= 2:
            clean_internal_ram.append(r_addr)
    bus_signals.sort()

    if internal_calls or clean_internal_ram:
        comm_rows = graph.run(
            LOUVAIN_SUBGRAPH_QUERY,
            layout=layout,
            fn_addrs=fn_addrs,
            ram_addrs=clean_internal_ram,
            rw=list(carriers.RW_MODES),
        )
        raw_comm = {row["address"]: row["community"] for row in comm_rows}
    else:
        raw_comm = {}

    grouped: dict[int, list[int]] = defaultdict(list)
    isolated: list[int] = []
    for addr in fn_addrs:
        cid = raw_comm.get(addr, -1)
        if cid == -1:
            isolated.append(addr)
        else:
            grouped[cid].append(addr)
    raw_clusters: list[list[int]] = []
    for addrs in grouped.values():
        if len(addrs) == 1:
            isolated.extend(addrs)
        else:
            raw_clusters.append(sorted(addrs))
    isolated.sort()
    raw_clusters.sort(key=lambda addrs: (-len(addrs), addrs[0]))

    clusters_out = []
    for idx, addrs in enumerate(raw_clusters, 1):
        ordered = rank_coordinators(addrs, internal_calls, clean_ram_degree)
        coord_addrs = ordered[:2] if len(ordered) >= 4 else ordered[:1]
        member_names = [fn_by_addr[a] for a in ordered]
        label = cluster_label(member_names, fn_by_addr[ordered[0]], block_name)
        clusters_out.append(
            {
                "id": f"c{idx}",
                "slug": label,
                "members": ordered,
                "coordinators": coord_addrs,
            }
        )
    return {
        "clusters": clusters_out,
        "isolated": isolated,
        "bus_signals": [r_addr for _, _, r_addr in bus_signals],
    }


def block(
    graph,
    block_ref: str,
    layout_id: str | None = None,
    *,
    algorithm: str = "louvain",
    resolution: float | None = None,
    include_flags: bool = False,
    include_bus: bool = False,
    auto: bool = False,
    carrier_map: dict[int, dict] | None = None,
    root=repo.ROOT,
) -> Answer:
    """Decompose one architecture block into cohesive MAGE communities."""
    if algorithm not in ALGORITHMS:
        raise KbError(
            f"unsupported clustering algorithm {algorithm!r}; choose one of {', '.join(ALGORITHMS)}",
            code=2,
        )
    key_cand, name_cand = normalize_block_ref(block_ref)
    found = graph.run(BLOCK_LOOKUP_QUERY, key=key_cand, name=name_cand)
    if not found:
        raise KbError(f"block not found: {block_ref}", code=5)
    blk = found[0]
    block_key = blk["key"]
    block_name = blk.get("name") or block_key.split("/")[0]
    block_slug = _block_slug(block_key)
    layout = repo.layout(layout_id or blk.get("home") or "7mfk", root).id

    procedure = LOUVAIN_PROCEDURE if algorithm == "louvain" else LEIDEN_PROCEDURE
    curated_defs = [] if auto else (blk.get("subblocks") or [])
    if not curated_defs:
        _check_procedure(graph, procedure)

    fn_rows = graph.run(BLOCK_FUNCTIONS_QUERY, block=block_key, layout=layout)
    if not fn_rows:
        raise KbError(f"{block_key} has no bound functions on {layout}", code=5)

    fn_by_addr = {}
    maps_by_fn: dict[int, list[dict]] = {}
    for row in fn_rows:
        addr = row["address"]
        fn_by_addr[addr] = {
            "address": addr,
            "meaning": row["meaning"],
            "name": row["name"] or row["symbol_name"] or f"fn_{addr:08x}",
        }
        maps_by_fn[addr] = sorted(
            [m for m in row["maps"] if m.get("address") is not None],
            key=lambda m: (m["address"], m["meaning"] or ""),
        )
    fn_addrs = sorted(fn_by_addr)
    fn_set = set(fn_addrs)

    call_rows = graph.run(INTERNAL_CALLS_QUERY, layout=layout, addrs=fn_addrs)
    internal_calls = [(row["caller"], row["callee"]) for row in call_rows]

    carrier_map = (
        carrier_map if carrier_map is not None else carriers.classify_layout(graph, layout)
    )
    excluded_roles = _excluded_roles(include_flags, include_bus)

    acc_rows = graph.run(
        BLOCK_RAM_ACCESSES_QUERY,
        layout=layout,
        addrs=fn_addrs,
        rw=list(carriers.RW_MODES),
    )

    ram_users: dict[int, set[int]] = defaultdict(set)
    ram_writers: dict[int, set[int]] = defaultdict(set)
    ram_readers: dict[int, set[int]] = defaultdict(set)
    for row in acc_rows:
        f_addr, r_addr = row["func_addr"], row["ram_addr"]
        modes = set(row["modes"] or ())
        ram_users[r_addr].add(f_addr)
        if modes & WRITE_MODES:
            ram_writers[r_addr].add(f_addr)
        if modes & READ_MODES:
            ram_readers[r_addr].add(f_addr)

    # Partition RAM carriers touching this block into clean vs excluded.
    clean_internal_ram: list[int] = []
    clean_all_ram: list[int] = []
    excluded_counts: Counter[str] = Counter()
    bus_signals: list[dict] = []
    for r_addr in sorted(ram_users):
        info = carrier_map.get(r_addr)
        role = info["role"] if info else "private"
        unannotated_hub = (
            info is not None
            and not info["meaning_key"]
            and info["rw_funcs"] > UNANNOTATED_MAX_RW_FUNCS
        )
        if role in excluded_roles or unannotated_hub:
            bucket = role if role in excluded_roles else "unannotated_hub"
            excluded_counts[bucket] += 1
            if role == "bus" and info:
                bus_signals.append(
                    {
                        "address": r_addr,
                        "meaning": info["meaning_key"],
                        "name": info["name"] or f"{layout}:{r_addr:08x}",
                        "block_funcs": len(ram_users[r_addr]),
                        "rw_funcs": info["rw_funcs"],
                        "rw_blocks": info["rw_blocks"],
                    }
                )
            continue
        clean_all_ram.append(r_addr)
        if len(ram_users[r_addr]) >= 2:
            clean_internal_ram.append(r_addr)

    bus_signals.sort(key=lambda item: (-item["block_funcs"], -item["rw_funcs"], item["address"]))

    # Partition functions: prefer curated subblocks unless `--auto` is requested.
    using_curated = False
    curated_meta: list[dict] = []
    raw_clusters: list[list[int]] = []
    isolated: list[int] = []
    if curated_defs:
        addr_by_meaning = {info["meaning"]: addr for addr, info in fn_by_addr.items()}
        assigned: set[int] = set()
        for entry in curated_defs:
            addrs = [
                addr_by_meaning[m_key]
                for m_key in (entry.get("members") or ())
                if m_key in addr_by_meaning and addr_by_meaning[m_key] not in assigned
            ]
            if not addrs:
                continue
            assigned.update(addrs)
            raw_clusters.append(addrs)
            curated_meta.append(
                {
                    "slug": entry.get("id") or f"subblock_{len(raw_clusters)}",
                    "title": entry.get("title") or entry.get("id") or "",
                    "summary": entry.get("summary") or "",
                }
            )
        if raw_clusters:
            using_curated = True
            isolated = sorted(addr for addr in fn_addrs if addr not in assigned)

    if not using_curated:
        _check_procedure(graph, procedure)
        if internal_calls or clean_internal_ram:
            if algorithm == "louvain":
                comm_rows = graph.run(
                    LOUVAIN_SUBGRAPH_QUERY,
                    layout=layout,
                    fn_addrs=fn_addrs,
                    ram_addrs=clean_internal_ram,
                    rw=list(carriers.RW_MODES),
                )
            else:
                res_value = 0.05 if resolution is None else float(resolution)
                comm_rows = graph.run(
                    LEIDEN_SUBGRAPH_QUERY,
                    layout=layout,
                    fn_addrs=fn_addrs,
                    ram_addrs=clean_internal_ram,
                    rw=list(carriers.RW_MODES),
                    resolution=res_value,
                )
            raw_comm = {row["address"]: row["community"] for row in comm_rows}
        else:
            raw_comm = {}

        grouped: dict[int, list[int]] = defaultdict(list)
        for addr in fn_addrs:
            cid = raw_comm.get(addr, -1)
            if cid == -1:
                isolated.append(addr)
            else:
                grouped[cid].append(addr)

        # Fold single-member Louvain/Leiden groups into isolated so clusters represent
        # actual multi-function communities (unless the entire block has <= 1 edge).
        for cid, addrs in grouped.items():
            if len(addrs) == 1:
                isolated.extend(addrs)
            else:
                raw_clusters.append(sorted(addrs))
        isolated.sort()

        # Canonical deterministic order: largest first, then lowest function address.
        raw_clusters.sort(key=lambda addrs: (-len(addrs), addrs[0]))

    # Map every function address to its cluster id (1..K, or 0 for isolated).
    cluster_of: dict[int, int] = {}
    for idx, addrs in enumerate(raw_clusters, 1):
        for addr in addrs:
            cluster_of[addr] = idx
    for addr in isolated:
        cluster_of[addr] = 0

    # External clean partners (RAM + CALL) for block-level and cluster-level summaries.
    ext_ram_rows = (
        graph.run(
            EXTERNAL_RAM_PARTNERS_QUERY,
            layout=layout,
            ram_addrs=clean_all_ram,
            block_addrs=fn_addrs,
            rw=list(carriers.RW_MODES),
        )
        if clean_all_ram
        else []
    )
    ext_writers_by_ram: dict[int, set[str]] = defaultdict(set)
    ext_readers_by_ram: dict[int, set[str]] = defaultdict(set)
    for row in ext_ram_rows:
        r_addr, other = row["ram_addr"], row["other_block"]
        modes = set(row["modes"] or ())
        if modes & WRITE_MODES:
            ext_writers_by_ram[r_addr].add(other)
        if modes & READ_MODES:
            ext_readers_by_ram[r_addr].add(other)

    ext_call_rows = graph.run(EXTERNAL_CALL_PARTNERS_QUERY, layout=layout, addrs=fn_addrs)
    clean_upstream_blocks: Counter[str] = Counter()
    clean_downstream_blocks: Counter[str] = Counter()
    for row in ext_call_rows:
        if row["callee"] in fn_set and row["caller"] not in fn_set:
            clean_upstream_blocks[row["caller_block"]] += 1
        elif row["caller"] in fn_set and row["callee"] not in fn_set:
            clean_downstream_blocks[row["callee_block"]] += 1
    for r_addr in clean_all_ram:
        if ram_readers[r_addr]:
            for other in ext_writers_by_ram.get(r_addr, ()):
                clean_upstream_blocks[other] += 1
        if ram_writers[r_addr]:
            for other in ext_readers_by_ram.get(r_addr, ()):
                clean_downstream_blocks[other] += 1

    # Clean RAM touch count per function (used as tie-breaker for coordinators).
    clean_ram_set = set(clean_all_ram)
    ram_degree: Counter[int] = Counter()
    for r_addr in clean_ram_set:
        for f_addr in ram_users[r_addr]:
            ram_degree[f_addr] += 1

    # Build structured cluster summaries.
    clusters_out = []
    inter_cluster_edges: Counter[tuple[int, int]] = Counter()
    for caller, callee in internal_calls:
        c_from, c_to = cluster_of[caller], cluster_of[callee]
        if c_from and c_to and c_from != c_to:
            inter_cluster_edges[(c_from, c_to)] += 1
    for r_addr in clean_internal_ram:
        w_clusters = {cluster_of[a] for a in ram_writers[r_addr] if cluster_of[a]}
        r_clusters = {cluster_of[a] for a in ram_readers[r_addr] if cluster_of[a]}
        for c_from in w_clusters:
            for c_to in r_clusters:
                if c_from != c_to:
                    inter_cluster_edges[(c_from, c_to)] += 1

    for idx, addrs in enumerate(raw_clusters, 1):
        ordered = rank_coordinators(addrs, internal_calls, ram_degree)
        coord_addrs = ordered[:2] if len(ordered) >= 4 else ordered[:1]
        member_names = [fn_by_addr[a]["name"] for a in ordered]
        if using_curated:
            meta = curated_meta[idx - 1]
            label = meta["slug"]
            title = meta["title"]
            summary = meta["summary"]
        else:
            label = cluster_label(member_names, fn_by_addr[ordered[0]]["name"], block_name)
            title = label
            summary = ""
        addr_set = set(addrs)

        # Attached calibration maps in this cluster.
        seen_maps = {}
        for a in addrs:
            for mp in maps_by_fn[a]:
                seen_maps[mp["address"]] = mp
        cluster_maps = sorted(seen_maps.values(), key=lambda m: (m["address"], m["meaning"] or ""))

        # Clean interface signals (inputs written outside this cluster, outputs read outside).
        inputs, outputs = [], []
        for r_addr in clean_all_ram:
            in_readers = ram_readers[r_addr] & addr_set
            in_writers = ram_writers[r_addr] & addr_set
            out_writers = (ram_writers[r_addr] - addr_set) or bool(ext_writers_by_ram.get(r_addr))
            out_readers = (ram_readers[r_addr] - addr_set) or bool(ext_readers_by_ram.get(r_addr))
            info = carrier_map.get(r_addr)
            sig_name = info["name"] if info and info["name"] else f"{layout}:{r_addr:08x}"
            if in_readers and out_writers:
                inputs.append(
                    {
                        "address": r_addr,
                        "name": sig_name,
                        "meaning": info["meaning_key"] if info else None,
                    }
                )
            if in_writers and out_readers:
                outputs.append(
                    {
                        "address": r_addr,
                        "name": sig_name,
                        "meaning": info["meaning_key"] if info else None,
                    }
                )

        inputs.sort(key=lambda item: (0 if item["meaning"] else 1, item["address"]))
        outputs.sort(key=lambda item: (0 if item["meaning"] else 1, item["address"]))

        clusters_out.append(
            {
                "id": idx,
                "label": label,
                "title": title,
                "summary": summary,
                "curated": using_curated,
                "size": len(addrs),
                "coordinators": [
                    {
                        "address": a,
                        "ref": f"{layout}:{a:08x}",
                        "meaning": fn_by_addr[a]["meaning"],
                        "name": fn_by_addr[a]["name"],
                    }
                    for a in coord_addrs
                ],
                "maps": [
                    {
                        "address": m["address"],
                        "ref": f"{layout}:{m['address']:08x}",
                        "meaning": m["meaning"],
                        "name": m["name"],
                    }
                    for m in cluster_maps
                ],
                "inputs": inputs,
                "outputs": outputs,
                "members": [
                    {
                        "address": a,
                        "ref": f"{layout}:{a:08x}",
                        "meaning": fn_by_addr[a]["meaning"],
                        "name": fn_by_addr[a]["name"],
                    }
                    for a in ordered
                ],
            }
        )

    isolated_out = [
        {
            "address": a,
            "ref": f"{layout}:{a:08x}",
            "meaning": fn_by_addr[a]["meaning"],
            "name": fn_by_addr[a]["name"],
        }
        for a in isolated
    ]

    # Build token-budgeted Answer (overview in FACTS/LINKS, full member lists in DETAIL).
    algo_desc = (
        "curated"
        if using_curated
        else algorithm
        if algorithm == "louvain"
        else f"leiden(res={0.05 if resolution is None else float(resolution):g})"
    )
    kind_noun = "subblocks" if using_curated else "auto-clusters"
    answer = Answer(f"kb cluster {block_slug} --layout {layout} --budget <tokens>")
    answer.section(
        None,
        IDENTITY,
        [
            f"{block_key} ({blk.get('title') or block_slug}) on {layout}: "
            f"{len(fn_addrs)} functions -> {len(clusters_out)} {kind_noun}"
            + (f", {len(isolated_out)} isolated" if isolated_out else "")
            + f" [{algo_desc}]"
        ],
    )

    excluded_parts = [
        f"{excluded_counts[k]} {k}"
        for k in ("struct_base", "flag_byte", "bus", "unannotated_hub")
        if excluded_counts[k]
    ]
    answer.section(
        None,
        FACTS,
        [
            f"clean subgraph: {len(internal_calls)} internal calls, "
            f"{len(clean_internal_ram)} internal clean RAM carriers "
            f"({len(clean_all_ram)} total clean RAM)",
            "excluded carriers: " + (", ".join(excluded_parts) if excluded_parts else "none"),
            f"clean external partners: {len(clean_upstream_blocks)} upstream, "
            f"{len(clean_downstream_blocks)} downstream blocks",
        ],
    )

    overview_lines = []
    for cl in clusters_out:
        coords = ", ".join(f"{c['name']} ({c['ref']})" for c in cl["coordinators"])
        overview_lines.append(
            f"  [{cl['id']}] {cl['label']} ({cl['size']} fn, {len(cl['maps'])} maps)  "
            f"coord: {coords}"
        )
        if cl["inputs"]:
            in_names = ", ".join(s["name"] for s in cl["inputs"][:5])
            extra = f" (+{len(cl['inputs']) - 5})" if len(cl["inputs"]) > 5 else ""
            overview_lines.append(f"      in:  {in_names}{extra}")
        if cl["outputs"]:
            out_names = ", ".join(s["name"] for s in cl["outputs"][:5])
            extra = f" (+{len(cl['outputs']) - 5})" if len(cl["outputs"]) > 5 else ""
            overview_lines.append(f"      out: {out_names}{extra}")
    answer.section("clusters", FACTS, overview_lines)

    if inter_cluster_edges:
        flow_lines = [
            f"  [{c_from}] {clusters_out[c_from - 1]['label']} -> "
            f"[{c_to}] {clusters_out[c_to - 1]['label']} ({weight} clean links)"
            for (c_from, c_to), weight in sorted(
                inter_cluster_edges.items(), key=lambda item: (-item[1], item[0])
            )[:12]
        ]
        answer.section("inter-cluster flow", LINKS, flow_lines)

    if bus_signals:
        bus_lines = [
            f"  {layout}:{s['address']:08x} {s['name']} "
            f"({s['block_funcs']} funcs here; {s['rw_funcs']} funcs / {s['rw_blocks']} blocks ROM-wide)"
            for s in bus_signals[:8]
        ]
        if len(bus_signals) > 8:
            bus_lines.append(f"  +{len(bus_signals) - 8} more bus signals")
        answer.section("bus inputs (excluded from clustering)", LINKS, bus_lines)

    if clean_upstream_blocks or clean_downstream_blocks:
        partner_lines = []
        if clean_upstream_blocks:
            up = ", ".join(
                f"{_block_slug(b)}({c})"
                for b, c in sorted(
                    clean_upstream_blocks.items(), key=lambda item: (-item[1], item[0])
                )[:8]
            )
            partner_lines.append(f"  upstream:   {up}")
        if clean_downstream_blocks:
            down = ", ".join(
                f"{_block_slug(b)}({c})"
                for b, c in sorted(
                    clean_downstream_blocks.items(), key=lambda item: (-item[1], item[0])
                )[:8]
            )
            partner_lines.append(f"  downstream: {down}")
        answer.section("clean external partners", LINKS, partner_lines)

    if isolated_out:
        answer.section(
            "isolated functions",
            DETAIL + 1,
            [f"  {item['ref']} {item['meaning']}" for item in isolated_out],
        )

    for cl in clusters_out:
        answer.section(
            f"cluster {cl['id']}: {cl['label']} ({cl['size']} functions)",
            DETAIL,
            [f"  {m['ref']} {m['meaning']}" for m in cl["members"]],
        )

    answer.data = {
        "producer": "claim" if using_curated else "derived",
        "curated": using_curated,
        "block": block_key,
        "slug": block_slug,
        "title": blk.get("title") or block_slug,
        "layout": layout,
        "algorithm": "curated" if using_curated else algorithm,
        "procedure": None if using_curated else procedure,
        "resolution": resolution if algorithm == "leiden" else None,
        "include_flags": include_flags,
        "include_bus": include_bus,
        "function_count": len(fn_addrs),
        "internal_calls": len(internal_calls),
        "clean_internal_ram": len(clean_internal_ram),
        "excluded_carriers": dict(sorted(excluded_counts.items())),
        "bus_signals": bus_signals,
        "clean_partners": {
            "upstream": [
                {"block": b, "slug": _block_slug(b), "links": c}
                for b, c in sorted(
                    clean_upstream_blocks.items(), key=lambda item: (-item[1], item[0])
                )
            ],
            "downstream": [
                {"block": b, "slug": _block_slug(b), "links": c}
                for b, c in sorted(
                    clean_downstream_blocks.items(), key=lambda item: (-item[1], item[0])
                )
            ],
        },
        "inter_cluster_flow": [
            {"from": c_from, "to": c_to, "links": weight}
            for (c_from, c_to), weight in sorted(
                inter_cluster_edges.items(), key=lambda item: (-item[1], item[0])
            )
        ],
        "clusters": clusters_out,
        "isolated": isolated_out,
    }
    return answer
