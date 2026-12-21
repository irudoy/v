# Load a call graph (funcs.csv + calls.csv of the L0 of the ROM's layout) into Memgraph and
# cluster subsystems with Louvain on this ROM's call-graph projection. Nodes are
# :Func {rom,addr,name,size,is_thunk,is_external}; relationships are
# (:Func)-[:CALLS]->(:Func). A function takes its curated name from
# tools/ghidra/symbols/<layout>.csv and FUN_<addr> otherwise. Repeated runs for the same ROM
# are idempotent because its nodes are recreated.
#
# Invocation: uv run python tools/memgraph/load_graph.py \
#           <l0_dir> <rom_label>
# Defaults: l0_dir = the L0 of the ROM's layout, rom = 1ND0A.
from __future__ import annotations

import contextlib
import csv
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from neo4j.exceptions import Neo4jError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rom_sources

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager


class _Session(Protocol):
    def run(self, query: str, /, **params: object) -> Any: ...  # noqa: ANN401


class _Driver(Protocol):
    def session(self) -> AbstractContextManager[_Session]: ...


def read_csv(path: Path | str) -> list[dict[str, str]]:
    with Path(path).open(newline="") as f:
        return list(csv.DictReader(f))


def _chunks(rows: Sequence[dict[str, str]], size: int = 5000) -> Iterator[Sequence[dict[str, str]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def load(driver: _Driver, rom: str, outdir: Path | str, names: Mapping[str, str]) -> None:
    """Load one ROM from compiler-selected L0 and curated names."""
    out_path = Path(outdir)
    seen_funcs: set[str] = set()
    funcs: list[dict[str, str]] = []
    for row in read_csv(out_path / "funcs.csv"):
        if row["addr"] in seen_funcs:
            continue
        seen_funcs.add(row["addr"])
        funcs.append({**row, "name": rom_sources.function_name(names, row["addr"])})
    seen_calls: set[tuple[str, str]] = set()
    calls: list[dict[str, str]] = []
    for row in read_csv(out_path / "calls.csv"):
        pair = (row["src"], row["dst"])
        if pair in seen_calls:
            continue
        seen_calls.add(pair)
        calls.append({"src": row["src"], "dst": row["dst"]})
    print(f"CSV: {len(funcs)} funcs, {len(calls)} calls; rom={rom}")

    with driver.session() as s:
        s.run("MATCH (n:Func {rom:$rom}) DETACH DELETE n", rom=rom)
        for idx in (
            "CREATE INDEX ON :Func(rom, addr)",
            "CREATE INDEX ON :Func(addr)",
            "CREATE INDEX ON :Func(rom)",
        ):
            with contextlib.suppress(Neo4jError):
                s.run(idx)

        for batch in _chunks(funcs):
            s.run(
                """
                UNWIND $rows AS r
                CREATE (f:Func {
                    rom:$rom,
                    addr:r.addr,
                    name:r.name,
                    size:toInteger(r.size),
                    is_thunk:(r.is_thunk = 'true'),
                    is_external:(r.is_external = 'true')
                })
                """,
                rows=batch,
                rom=rom,
            )
        for batch in _chunks(calls):
            s.run(
                """
                UNWIND $rows AS r
                MATCH (a:Func {rom:$rom, addr:r.src})
                MATCH (b:Func {rom:$rom, addr:r.dst})
                CREATE (a)-[:CALLS]->(b)
                """,
                rows=batch,
                rom=rom,
            )

        nn = s.run("MATCH (f:Func {rom:$rom}) RETURN count(f) AS n", rom=rom).single()["n"]
        ne = s.run(
            "MATCH (:Func {rom:$rom})-[c:CALLS]->(:Func {rom:$rom}) RETURN count(c) AS n",
            rom=rom,
        ).single()["n"]
        print(f"Memgraph: {nn} nodes, {ne} CALLS edges")

        # Louvain on this ROM's call-graph projection sees only :Func and CALLS.
        # Clustering the whole storage is invalid because :Reg connects any functions that
        # access the same address and collapses the graph into one megacluster. Functions
        # without calls are absent from the projection and remain without a community.
        s.run("MATCH (f:Func {rom:$rom}) REMOVE f.community", rom=rom)
        s.run(
            """
            MATCH p=(:Func {rom:$rom})-[:CALLS]->(:Func {rom:$rom})
            WITH project(p) AS g
            CALL community_detection.get(g) YIELD node, community_id
            SET node.community = community_id
            """,
            rom=rom,
        )
        nc = s.run(
            "MATCH (f:Func {rom:$rom}) WHERE f.community IS NOT NULL "
            "RETURN count(DISTINCT f.community) AS c",
            rom=rom,
        ).single()["c"]
        iso = s.run(
            "MATCH (f:Func {rom:$rom}) WHERE f.community IS NULL RETURN count(f) AS n",
            rom=rom,
        ).single()["n"]
        print(f"Louvain: {nc} communities, {iso} functions without calls (outside projection)")
        print("Top communities (size, sample funcs):")
        rows = s.run(
            """
            MATCH (f:Func {rom:$rom}) WHERE f.community IS NOT NULL
            WITH f.community AS c, count(*) AS n, collect(f.name)[0..6] AS sample
            RETURN c, n, sample ORDER BY n DESC LIMIT 15
            """,
            rom=rom,
        )
        for r in rows:
            print(f"  c={r['c']:>5}  n={r['n']:>4}  {', '.join(r['sample'])}")


def main() -> None:
    raise SystemExit("This layer belongs to the kb compiler; use `uv run kb sync`.")


if __name__ == "__main__":
    main()
