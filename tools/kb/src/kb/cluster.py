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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb import carriers, repo
from kb._cluster_format import (  # noqa: F401
    BLOCK_FUNCTIONS_QUERY,
    BLOCK_LOOKUP_QUERY,
    BLOCK_RAM_ACCESSES_QUERY,
    EXTERNAL_CALL_PARTNERS_QUERY,
    EXTERNAL_RAM_PARTNERS_QUERY,
    INTERNAL_CALLS_QUERY,
    LEIDEN_SUBGRAPH_QUERY,
    LOUVAIN_SUBGRAPH_QUERY,
    STOPWORDS,
    BlockAnswerInput,
    BusSignalInfo,
    ClusterSummary,
    CuratedMeta,
    FunctionInfo,
    FunctionRef,
    GraphRunner,
    MapInfo,
    PartitionCluster,
    PartitionResult,
    SignalRef,
    _block_slug,
    _pagerank,
    as_int,
    as_opt_str,
    as_str,
    build_answer,
    cluster_label,
    normalize_block_ref,
    rank_coordinators,
)
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from kb.answer import Answer

LOUVAIN_PROCEDURE = "community_detection.get_subgraph"
LEIDEN_PROCEDURE = "leiden_community_detection.get_subgraph"
ALGORITHMS = ("louvain", "leiden")

# Unannotated RAM locations (no KB meaning) are capped at this total ROM
# read/write function fanout so unnamed hubs do not collapse communities.
UNANNOTATED_MAX_RW_FUNCS = 12

WRITE_MODES = frozenset({"write", "read_write", "store", "update"})
READ_MODES = frozenset({"read", "read_write", "load"})


@dataclass(frozen=True)
class _RamAccesses:
    users: dict[int, set[int]]
    writers: dict[int, set[int]]
    readers: dict[int, set[int]]


@dataclass(frozen=True)
class _FilteredCarriers:
    clean_internal_ram: list[int]
    clean_all_ram: list[int]
    excluded_counts: Counter[str]
    bus_signals: list[BusSignalInfo]


@dataclass(frozen=True)
class _ExternalPartners:
    ext_writers_by_ram: dict[int, set[str]]
    ext_readers_by_ram: dict[int, set[str]]
    clean_upstream_blocks: Counter[str]
    clean_downstream_blocks: Counter[str]


def _check_procedure(graph: GraphRunner, procedure: str) -> None:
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


def _excluded_roles(*, include_flags: bool, include_bus: bool) -> frozenset[str]:
    excluded = {"struct_base"}
    if not include_flags:
        excluded.add("flag_byte")
    if not include_bus:
        excluded.add("bus")
    return frozenset(excluded)


def _is_unannotated_hub(info: Mapping[str, object] | None) -> bool:
    if info is None:
        return False
    return not info.get("meaning_key") and as_int(info.get("rw_funcs")) > UNANNOTATED_MAX_RW_FUNCS


def _group_communities(
    fn_addrs: list[int],
    raw_comm: Mapping[int, int],
) -> tuple[list[list[int]], list[int]]:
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
    return raw_clusters, isolated


def partition_block(  # noqa: PLR0913, PLR0917
    graph: GraphRunner,
    layout: str,
    block_name: str,
    fn_by_addr: Mapping[int, str],
    internal_calls: list[tuple[int, int]],
    ram_users: Mapping[int, set[int]],
    carrier_map: Mapping[int, Mapping[str, object]],
    *,
    include_flags: bool = False,
    include_bus: bool = False,
) -> PartitionResult:
    """Fast MAGE Louvain partition over pre-fetched block calls and RAM users.

    Executes only one MAGE subgraph query per block; intended for bulk callers
    such as ROM Atlas snapshots that already hold the layout's calls/accesses.
    """
    fn_addrs = sorted(fn_by_addr)
    excluded_roles = _excluded_roles(include_flags=include_flags, include_bus=include_bus)
    clean_internal_ram: list[int] = []
    clean_ram_degree: Counter[int] = Counter()
    bus_signals: list[tuple[int, int, int]] = []
    for r_addr, users in sorted(ram_users.items()):
        info = carrier_map.get(r_addr)
        role = as_str(info.get("role"), "private") if info is not None else "private"
        if role in excluded_roles or _is_unannotated_hub(info):
            if role == "bus" and info is not None:
                bus_signals.append((-len(users), -as_int(info.get("rw_funcs")), r_addr))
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
        raw_comm = {as_int(row["address"]): as_int(row["community"], -1) for row in comm_rows}
    else:
        raw_comm = {}

    raw_clusters, isolated = _group_communities(fn_addrs, raw_comm)
    clusters_out: list[PartitionCluster] = []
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


def _load_block_functions(
    graph: GraphRunner,
    block_key: str,
    layout: str,
) -> tuple[dict[int, FunctionInfo], dict[int, list[MapInfo]]]:
    fn_rows = graph.run(BLOCK_FUNCTIONS_QUERY, block=block_key, layout=layout)
    if not fn_rows:
        raise KbError(f"{block_key} has no bound functions on {layout}", code=5)
    fn_by_addr: dict[int, FunctionInfo] = {}
    maps_by_fn: dict[int, list[MapInfo]] = {}
    for row in fn_rows:
        addr = as_int(row["address"])
        name = as_opt_str(row["name"]) or as_opt_str(row["symbol_name"]) or f"fn_{addr:08x}"
        fn_by_addr[addr] = {
            "address": addr,
            "meaning": as_str(row["meaning"]),
            "name": name,
        }
        raw_maps = row["maps"]
        parsed_maps: list[MapInfo] = (
            [
                {
                    "address": entry["address"],
                    "meaning": as_opt_str(entry.get("meaning")),
                    "name": as_opt_str(entry.get("name")),
                }
                for entry in raw_maps
                if isinstance(entry, dict) and isinstance(entry.get("address"), int)
            ]
            if isinstance(raw_maps, list)
            else []
        )
        maps_by_fn[addr] = sorted(parsed_maps, key=lambda m: (m["address"], m["meaning"] or ""))
    return fn_by_addr, maps_by_fn


def _load_ram_accesses(
    graph: GraphRunner,
    layout: str,
    fn_addrs: list[int],
) -> _RamAccesses:
    acc_rows = graph.run(
        BLOCK_RAM_ACCESSES_QUERY,
        layout=layout,
        addrs=fn_addrs,
        rw=list(carriers.RW_MODES),
    )
    users: dict[int, set[int]] = defaultdict(set)
    writers: dict[int, set[int]] = defaultdict(set)
    readers: dict[int, set[int]] = defaultdict(set)
    for row in acc_rows:
        f_addr, r_addr = as_int(row["func_addr"]), as_int(row["ram_addr"])
        raw_modes = row["modes"]
        modes = (
            {m for m in raw_modes if isinstance(m, str)} if isinstance(raw_modes, list) else set()
        )
        users[r_addr].add(f_addr)
        if modes & WRITE_MODES:
            writers[r_addr].add(f_addr)
        if modes & READ_MODES:
            readers[r_addr].add(f_addr)
    return _RamAccesses(users=users, writers=writers, readers=readers)


def _filter_ram_carriers(
    layout: str,
    ram_users: Mapping[int, set[int]],
    carrier_map: Mapping[int, Mapping[str, object]],
    excluded_roles: frozenset[str],
) -> _FilteredCarriers:
    clean_internal_ram: list[int] = []
    clean_all_ram: list[int] = []
    excluded_counts: Counter[str] = Counter()
    bus_signals: list[BusSignalInfo] = []
    for r_addr in sorted(ram_users):
        info = carrier_map.get(r_addr)
        role = as_str(info.get("role"), "private") if info is not None else "private"
        if role in excluded_roles or _is_unannotated_hub(info):
            bucket = role if role in excluded_roles else "unannotated_hub"
            excluded_counts[bucket] += 1
            if role == "bus" and info is not None:
                bus_signals.append(
                    {
                        "address": r_addr,
                        "meaning": as_opt_str(info.get("meaning_key")),
                        "name": as_opt_str(info.get("name")) or f"{layout}:{r_addr:08x}",
                        "block_funcs": len(ram_users[r_addr]),
                        "rw_funcs": as_int(info.get("rw_funcs")),
                        "rw_blocks": as_int(info.get("rw_blocks")),
                    }
                )
            continue
        clean_all_ram.append(r_addr)
        if len(ram_users[r_addr]) >= 2:
            clean_internal_ram.append(r_addr)
    bus_signals.sort(key=lambda item: (-item["block_funcs"], -item["rw_funcs"], item["address"]))
    return _FilteredCarriers(
        clean_internal_ram=clean_internal_ram,
        clean_all_ram=clean_all_ram,
        excluded_counts=excluded_counts,
        bus_signals=bus_signals,
    )


def _partition_curated(
    curated_defs: list[Mapping[str, object]],
    fn_by_addr: Mapping[int, FunctionInfo],
    fn_addrs: list[int],
) -> tuple[bool, list[list[int]], list[int], list[CuratedMeta]]:
    addr_by_meaning = {info["meaning"]: addr for addr, info in fn_by_addr.items()}
    assigned: set[int] = set()
    raw_clusters: list[list[int]] = []
    curated_meta: list[CuratedMeta] = []
    for entry in curated_defs:
        raw_members = entry.get("members")
        members = raw_members if isinstance(raw_members, list) else []
        addrs = [
            addr_by_meaning[m_key]
            for m_key in members
            if isinstance(m_key, str)
            and m_key in addr_by_meaning
            and addr_by_meaning[m_key] not in assigned
        ]
        if not addrs:
            continue
        assigned.update(addrs)
        raw_clusters.append(addrs)
        slug = as_opt_str(entry.get("id")) or f"subblock_{len(raw_clusters)}"
        curated_meta.append(
            {
                "slug": slug,
                "title": as_opt_str(entry.get("title")) or as_opt_str(entry.get("id")) or "",
                "summary": as_opt_str(entry.get("summary")) or "",
            }
        )
    if not raw_clusters:
        return False, [], [], []
    isolated = sorted(addr for addr in fn_addrs if addr not in assigned)
    return True, raw_clusters, isolated, curated_meta


@dataclass(frozen=True)
class _MageRequest:
    layout: str
    fn_addrs: list[int]
    internal_calls: list[tuple[int, int]]
    clean_internal_ram: list[int]
    algorithm: str
    resolution: float | None


def _partition_mage(graph: GraphRunner, req: _MageRequest) -> tuple[list[list[int]], list[int]]:
    procedure = LOUVAIN_PROCEDURE if req.algorithm == "louvain" else LEIDEN_PROCEDURE
    _check_procedure(graph, procedure)
    if req.internal_calls or req.clean_internal_ram:
        if req.algorithm == "louvain":
            comm_rows = graph.run(
                LOUVAIN_SUBGRAPH_QUERY,
                layout=req.layout,
                fn_addrs=req.fn_addrs,
                ram_addrs=req.clean_internal_ram,
                rw=list(carriers.RW_MODES),
            )
        else:
            res_value = 0.05 if req.resolution is None else float(req.resolution)
            comm_rows = graph.run(
                LEIDEN_SUBGRAPH_QUERY,
                layout=req.layout,
                fn_addrs=req.fn_addrs,
                ram_addrs=req.clean_internal_ram,
                rw=list(carriers.RW_MODES),
                resolution=res_value,
            )
        raw_comm = {as_int(row["address"]): as_int(row["community"], -1) for row in comm_rows}
    else:
        raw_comm = {}
    return _group_communities(req.fn_addrs, raw_comm)


def _load_external_ram_partners(
    graph: GraphRunner,
    layout: str,
    fn_addrs: list[int],
    clean_all_ram: list[int],
) -> tuple[dict[int, set[str]], dict[int, set[str]]]:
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
        r_addr, other = as_int(row["ram_addr"]), as_str(row["other_block"], "unassigned")
        raw_modes = row["modes"]
        modes = (
            {m for m in raw_modes if isinstance(m, str)} if isinstance(raw_modes, list) else set()
        )
        if modes & WRITE_MODES:
            ext_writers_by_ram[r_addr].add(other)
        if modes & READ_MODES:
            ext_readers_by_ram[r_addr].add(other)
    return ext_writers_by_ram, ext_readers_by_ram


def _collect_external_partners(
    graph: GraphRunner,
    layout: str,
    fn_addrs: list[int],
    clean_all_ram: list[int],
    ram: _RamAccesses,
) -> _ExternalPartners:
    ext_writers_by_ram, ext_readers_by_ram = _load_external_ram_partners(
        graph, layout, fn_addrs, clean_all_ram
    )
    fn_set = set(fn_addrs)
    ext_call_rows = graph.run(EXTERNAL_CALL_PARTNERS_QUERY, layout=layout, addrs=fn_addrs)
    clean_upstream_blocks: Counter[str] = Counter()
    clean_downstream_blocks: Counter[str] = Counter()
    for row in ext_call_rows:
        caller, callee = as_int(row["caller"]), as_int(row["callee"])
        if callee in fn_set and caller not in fn_set:
            clean_upstream_blocks[as_str(row["caller_block"], "unassigned")] += 1
        elif caller in fn_set and callee not in fn_set:
            clean_downstream_blocks[as_str(row["callee_block"], "unassigned")] += 1
    for r_addr in clean_all_ram:
        if ram.readers[r_addr]:
            for other in ext_writers_by_ram.get(r_addr, ()):
                clean_upstream_blocks[other] += 1
        if ram.writers[r_addr]:
            for other in ext_readers_by_ram.get(r_addr, ()):
                clean_downstream_blocks[other] += 1
    return _ExternalPartners(
        ext_writers_by_ram=ext_writers_by_ram,
        ext_readers_by_ram=ext_readers_by_ram,
        clean_upstream_blocks=clean_upstream_blocks,
        clean_downstream_blocks=clean_downstream_blocks,
    )


def _inter_cluster_edges(
    cluster_of: Mapping[int, int],
    internal_calls: list[tuple[int, int]],
    clean_internal_ram: list[int],
    ram: _RamAccesses,
) -> Counter[tuple[int, int]]:
    edges: Counter[tuple[int, int]] = Counter()
    for caller, callee in internal_calls:
        c_from, c_to = cluster_of[caller], cluster_of[callee]
        if c_from and c_to and c_from != c_to:
            edges[(c_from, c_to)] += 1
    for r_addr in clean_internal_ram:
        w_clusters = {cluster_of[a] for a in ram.writers[r_addr] if cluster_of[a]}
        r_clusters = {cluster_of[a] for a in ram.readers[r_addr] if cluster_of[a]}
        for c_from in w_clusters:
            for c_to in r_clusters:
                if c_from != c_to:
                    edges[(c_from, c_to)] += 1
    return edges


@dataclass(frozen=True)
class _SignalContext:
    layout: str
    clean_all_ram: list[int]
    ram: _RamAccesses
    partners: _ExternalPartners
    carrier_map: Mapping[int, Mapping[str, object]]


def _cluster_signals(
    ctx: _SignalContext,
    addr_set: set[int],
) -> tuple[list[SignalRef], list[SignalRef]]:
    inputs: list[SignalRef] = []
    outputs: list[SignalRef] = []
    for r_addr in ctx.clean_all_ram:
        in_readers = ctx.ram.readers[r_addr] & addr_set
        in_writers = ctx.ram.writers[r_addr] & addr_set
        out_writers = bool(ctx.ram.writers[r_addr] - addr_set) or bool(
            ctx.partners.ext_writers_by_ram.get(r_addr)
        )
        out_readers = bool(ctx.ram.readers[r_addr] - addr_set) or bool(
            ctx.partners.ext_readers_by_ram.get(r_addr)
        )
        info = ctx.carrier_map.get(r_addr)
        sig_name = as_opt_str(info.get("name")) if info is not None else None
        resolved_name = sig_name or f"{ctx.layout}:{r_addr:08x}"
        meaning_key = as_opt_str(info.get("meaning_key")) if info is not None else None
        if in_readers and out_writers:
            inputs.append({"address": r_addr, "name": resolved_name, "meaning": meaning_key})
        if in_writers and out_readers:
            outputs.append({"address": r_addr, "name": resolved_name, "meaning": meaning_key})
    inputs.sort(key=lambda item: (0 if item["meaning"] not in (None, "") else 1, item["address"]))
    outputs.sort(key=lambda item: (0 if item["meaning"] not in (None, "") else 1, item["address"]))
    return inputs, outputs


def _fn_ref(layout: str, addr: int, fn_by_addr: Mapping[int, FunctionInfo]) -> FunctionRef:
    return {
        "address": addr,
        "ref": f"{layout}:{addr:08x}",
        "meaning": fn_by_addr[addr]["meaning"],
        "name": fn_by_addr[addr]["name"],
    }


def _build_cluster_summaries(  # noqa: PLR0913
    *,
    layout: str,
    block_name: str,
    raw_clusters: list[list[int]],
    using_curated: bool,
    curated_meta: list[CuratedMeta],
    fn_by_addr: Mapping[int, FunctionInfo],
    maps_by_fn: Mapping[int, list[MapInfo]],
    internal_calls: list[tuple[int, int]],
    clean_all_ram: list[int],
    ram: _RamAccesses,
    partners: _ExternalPartners,
    carrier_map: Mapping[int, Mapping[str, object]],
) -> list[ClusterSummary]:
    ram_degree: Counter[int] = Counter()
    for r_addr in clean_all_ram:
        for f_addr in ram.users[r_addr]:
            ram_degree[f_addr] += 1

    clusters_out: list[ClusterSummary] = []
    for idx, addrs in enumerate(raw_clusters, 1):
        ordered = rank_coordinators(addrs, internal_calls, ram_degree)
        coord_addrs = ordered[:2] if len(ordered) >= 4 else ordered[:1]
        member_names = [fn_by_addr[a]["name"] for a in ordered]
        if using_curated:
            meta = curated_meta[idx - 1]
            label, title, summary = meta["slug"], meta["title"], meta["summary"]
        else:
            label = cluster_label(member_names, fn_by_addr[ordered[0]]["name"], block_name)
            title, summary = label, ""
        seen_maps: dict[int, MapInfo] = {}
        for a in addrs:
            for mp in maps_by_fn[a]:
                seen_maps[mp["address"]] = mp
        cluster_maps = sorted(seen_maps.values(), key=lambda m: (m["address"], m["meaning"] or ""))
        sig_ctx = _SignalContext(
            layout=layout,
            clean_all_ram=clean_all_ram,
            ram=ram,
            partners=partners,
            carrier_map=carrier_map,
        )
        inputs, outputs = _cluster_signals(sig_ctx, set(addrs))
        clusters_out.append(
            {
                "id": idx,
                "label": label,
                "title": title,
                "summary": summary,
                "curated": using_curated,
                "size": len(addrs),
                "coordinators": [_fn_ref(layout, a, fn_by_addr) for a in coord_addrs],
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
                "members": [_fn_ref(layout, a, fn_by_addr) for a in ordered],
            }
        )
    return clusters_out


def block(  # noqa: PLR0913
    graph: GraphRunner,
    block_ref: str,
    layout_id: str | None = None,
    *,
    algorithm: str = "louvain",
    resolution: float | None = None,
    include_flags: bool = False,
    include_bus: bool = False,
    auto: bool = False,
    carrier_map: Mapping[int, Mapping[str, object]] | None = None,
    root: Path = repo.ROOT,
) -> Answer:
    """Decompose one architecture block into cohesive MAGE communities."""
    if algorithm not in ALGORITHMS:
        raise KbError(
            f"unsupported clustering algorithm {algorithm!r}; "
            f"choose one of {', '.join(ALGORITHMS)}",
            code=2,
        )
    key_cand, name_cand = normalize_block_ref(block_ref)
    found = graph.run(BLOCK_LOOKUP_QUERY, key=key_cand, name=name_cand)
    if not found:
        raise KbError(f"block not found: {block_ref}", code=5)
    blk = found[0]
    block_key = as_str(blk["key"])
    block_name = as_opt_str(blk.get("name")) or block_key.split("/")[0]
    block_slug = _block_slug(block_key)
    block_title = as_opt_str(blk.get("title")) or block_slug
    layout = repo.layout(layout_id or as_opt_str(blk.get("home")) or "7mfk", root).id

    procedure = LOUVAIN_PROCEDURE if algorithm == "louvain" else LEIDEN_PROCEDURE
    raw_subblocks = blk.get("subblocks")
    curated_defs: list[Mapping[str, object]] = (
        [entry for entry in raw_subblocks if isinstance(entry, dict)]
        if not auto and isinstance(raw_subblocks, list)
        else []
    )
    if not curated_defs:
        _check_procedure(graph, procedure)

    fn_by_addr, maps_by_fn = _load_block_functions(graph, block_key, layout)
    fn_addrs = sorted(fn_by_addr)
    call_rows = graph.run(INTERNAL_CALLS_QUERY, layout=layout, addrs=fn_addrs)
    internal_calls = [(as_int(row["caller"]), as_int(row["callee"])) for row in call_rows]

    resolved_carriers: Mapping[int, Mapping[str, object]] = (
        carrier_map if carrier_map is not None else carriers.classify_layout(graph, layout)
    )
    excluded_roles = _excluded_roles(include_flags=include_flags, include_bus=include_bus)
    ram = _load_ram_accesses(graph, layout, fn_addrs)
    filtered = _filter_ram_carriers(layout, ram.users, resolved_carriers, excluded_roles)

    using_curated, raw_clusters, isolated, curated_meta = (
        _partition_curated(curated_defs, fn_by_addr, fn_addrs)
        if curated_defs
        else (False, [], [], [])
    )
    if not using_curated:
        raw_clusters, isolated = _partition_mage(
            graph,
            _MageRequest(
                layout=layout,
                fn_addrs=fn_addrs,
                internal_calls=internal_calls,
                clean_internal_ram=filtered.clean_internal_ram,
                algorithm=algorithm,
                resolution=resolution,
            ),
        )

    cluster_of = {addr: idx for idx, addrs in enumerate(raw_clusters, 1) for addr in addrs}
    for addr in isolated:
        cluster_of[addr] = 0

    partners = _collect_external_partners(graph, layout, fn_addrs, filtered.clean_all_ram, ram)
    inter_edges = _inter_cluster_edges(cluster_of, internal_calls, filtered.clean_internal_ram, ram)
    clusters_out = _build_cluster_summaries(
        layout=layout,
        block_name=block_name,
        raw_clusters=raw_clusters,
        using_curated=using_curated,
        curated_meta=curated_meta,
        fn_by_addr=fn_by_addr,
        maps_by_fn=maps_by_fn,
        internal_calls=internal_calls,
        clean_all_ram=filtered.clean_all_ram,
        ram=ram,
        partners=partners,
        carrier_map=resolved_carriers,
    )
    isolated_out = [_fn_ref(layout, a, fn_by_addr) for a in isolated]
    return build_answer(
        BlockAnswerInput(
            block_key=block_key,
            block_slug=block_slug,
            block_title=block_title,
            layout=layout,
            using_curated=using_curated,
            algorithm=algorithm,
            procedure=procedure,
            resolution=resolution,
            include_flags=include_flags,
            include_bus=include_bus,
            function_count=len(fn_addrs),
            internal_calls_count=len(internal_calls),
            clean_internal_ram_count=len(filtered.clean_internal_ram),
            clean_all_ram_count=len(filtered.clean_all_ram),
            excluded_counts=filtered.excluded_counts,
            bus_signals=filtered.bus_signals,
            clean_upstream_blocks=partners.clean_upstream_blocks,
            clean_downstream_blocks=partners.clean_downstream_blocks,
            inter_cluster_edges=inter_edges,
            clusters_out=clusters_out,
            isolated_out=isolated_out,
        )
    )
