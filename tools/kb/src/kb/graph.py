"""The graph of the model (tools/kb/SPEC.md, sections 9 and 10).

`sync` compiles the inputs and loads the instance of the working tree. Every
node the compiler writes carries the label `Kb`, and the loader deletes and
replaces only `Kb` elements, so the graph of the legacy loaders stays intact.

- The L0 part of a layout, its functions, calls, locations, and accesses,
  reloads when its L0 files, its images, the address spaces of its MCU, or the
  modules that build its rows change.
- The claim part, the meanings and symbols with their links, statuses, and
  citations, reloads as a whole when the fingerprint changes.
- `AT` joins symbols to the L0 nodes at their addresses, and the loader
  verifies the writer and reader links of symbols against the accesses.
- `:Meta` is deleted first and written last, so a graph without it is stale.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self, cast

from neo4j import Driver, GraphDatabase
from neo4j.exceptions import DriverError

import kb
from kb import (
    compatibility,
    compatibility_state,
    compile,  # noqa: A004
    fingerprint,
    instance,
    l0graph,
    lock,
    names,
    repo,
    retirement,
)
from kb._graph_cypher import (  # noqa: F401
    CYPHER_TOKEN,
    EXPRESSION_START,
    WRITES,
    _identifier_positions,
    _query_tokens,
    read_query,
    refusal,
)
from kb._graph_rows import (  # noqa: F401
    ENTITY_LINKS,
    L0_VERIFIED,
    LOAD_MODES,
    STEP_LINKS,
    STORE_MODES,
    _families,
    _family_of,
    _named_keys,
    _referenced,
    _src,
    at_rows,
    claim_rows,
    entity_node,
    meaning_node,
    structure_rows,
    symbol_node,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path
    from types import TracebackType
    from typing import LiteralString, Protocol

    from kb.fingerprint import Fingerprint
    from kb.model import Model

    SummaryEntry = tuple[dict[str, int], float, dict[str, int]]
    Summary = dict[str, SummaryEntry]

    class _MetaGraph(Protocol):
        def run(self, query: str, /) -> Sequence[object]: ...

    class _CompatGraphLike(Protocol):
        driver: object

        def run(self, query: str, **params: object) -> list[dict[str, object]]: ...
        def drain(self, match: str) -> int: ...


BATCH = 5000
LABELS = (
    "Meta",
    "Family",
    "Layout",
    "Image",
    "Meaning",
    "Symbol",
    "Entity",
    "Step",
    "Retired",
    "Function",
    "Location",
    "Candidate",
    compatibility_state.LABEL,
)
INDEXES = (
    ("Symbol", ("layout", "address")),
    ("Symbol", ("name",)),
    ("Meaning", ("name",)),
    ("Location", ("layout", "address")),
    ("Function", ("layout", "address")),
    ("Function", ("layout",)),
    ("Location", ("layout",)),
)
CLAIM_LABELS = ("Meaning", "Symbol", "Entity", "Step", "Retired")
# Modules whose change reloads the L0 part of every layout.
L0_CODE = (
    "bitmasks.py",
    "derive.py",
    "l0.py",
    "l0_store.py",
    "l0graph.py",
    "sh2.py",
    "sites.py",
    "values.py",
)


class Graph:
    """A session factory over the working tree's instance."""

    def __init__(self, root: Path = repo.ROOT) -> None:
        self.uri = instance.uri(root)
        driver: Driver | None = None
        try:
            driver = GraphDatabase.driver(self.uri, auth=("", ""))
            driver.verify_connectivity()
        except (DriverError, OSError) as error:
            if driver is not None:
                driver.close()
            raise repo.KbError(
                f"no graph answers at {self.uri} ({error}); start it with `uv run kb instance up`",
                code=6,
            ) from None
        self.driver: Driver = driver

    def run(self, query: str, **params: object) -> list[dict[str, object]]:
        with self.driver.session() as session:
            return [record.data() for record in session.run(cast("LiteralString", query), params)]

    def rows(self, query: str, rows: Sequence[object], **params: object) -> int:
        """Run a query over `$rows` in batches; return the summed `count`."""
        total = 0
        for start in range(0, len(rows), BATCH):
            found = self.run(query, rows=rows[start : start + BATCH], **params)
            total += sum(
                count for record in found if isinstance((count := record.get("count", 0)), int)
            )
        return total

    def drain(self, match: str) -> int:
        """DETACH DELETE the nodes of a MATCH clause in batches."""
        total = 0
        while True:
            [record] = self.run(
                f"{match} WITH n LIMIT {BATCH} DETACH DELETE n RETURN count(*) AS count"
            )
            count = record["count"]
            if not isinstance(count, int):
                return total
            total += count
            if count < BATCH:
                return total

    def close(self) -> None:
        self.driver.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


# Loading ---------------------------------------------------------------------------


def ensure_schema(graph: Graph) -> None:
    constraints = {
        (row["label"], tuple(_listed(row["properties"])))
        for row in graph.run("SHOW CONSTRAINT INFO")
    }
    indexes = {
        (row["label"], tuple(_listed(row["property"])))
        for row in graph.run("SHOW INDEX INFO")
        if row.get("label")
    }
    if "Kb" not in {
        row["label"] for row in graph.run("SHOW INDEX INFO") if row.get("property") in (None, [])
    }:
        graph.run("CREATE INDEX ON :Kb")
    for label in LABELS:
        if (label, ("key",)) not in constraints:
            graph.run(f"CREATE CONSTRAINT ON (n:{label}) ASSERT n.key IS UNIQUE")
        if (label, ("key",)) not in indexes:
            graph.run(f"CREATE INDEX ON :{label}(key)")
    for label, props in INDEXES:
        if (label, props) not in indexes:
            graph.run(f"CREATE INDEX ON :{label}({', '.join(props)})")


def _listed(item: object) -> list[object]:
    if item is None:
        return []
    if isinstance(item, list):
        out: list[object] = []
        out.extend(item)
        return out
    return [item]


def meta(graph: _MetaGraph | None) -> dict[str, object] | None:
    if graph is None:
        return None
    found = graph.run("MATCH (m:Kb:Meta {key: 'meta'}) RETURN m")
    if not found:
        return None
    row = found[0]
    node = row["m"] if isinstance(row, Mapping) and "m" in row else None
    return dict(node) if isinstance(node, Mapping) else None


def stale(current: Mapping[str, object] | None, fp: Fingerprint) -> bool:
    return (
        current is None
        or current.get("fingerprint") != fp.value
        or current.get("schema") != compile.SCHEMA
    )


def _create_nodes(graph: Graph, label: str, rows: Sequence[object]) -> int:
    return graph.rows(
        f"UNWIND $rows AS row CREATE (n:Kb:{label}) SET n = row RETURN count(n) AS count",
        rows,
    )


def _create_links(
    graph: Graph,
    kind: str,
    left: str,
    right: str,
    rows: Sequence[object],
) -> int:
    if not re.fullmatch(r"[A-Z_]+", kind):
        raise repo.KbError(f"relationship type {kind!r}")
    return graph.rows(
        f"UNWIND $rows AS row MATCH (a:{left} {{key: row.from}}) "
        f"MATCH (b:{right} {{key: row.to}}) CREATE (a)-[r:{kind}]->(b) "
        "SET r = coalesce(row.props, {}) RETURN count(r) AS count",
        rows,
    )


def l0_part(
    fp: Fingerprint,
    layout: str,
    images: set[str],
    spaces: Mapping[str, tuple[int, int]],
) -> str:
    """The digest of one layout's L0 part: its L0 files, its images, the address
    spaces of its MCU, and the modules that build its rows."""
    prefix = f"{repo.L0.as_posix()}/{layout}/"
    code = {f"{compile.PACKAGE}/{name}" for name in L0_CODE}
    files = fp.part(lambda path: path.startswith(prefix) or path in images or path in code)
    bounds = ",".join(f"{name}={start:x}:{end:x}" for name, (start, end) in sorted(spaces.items()))
    return fingerprint.digest([("files", files), ("spaces", bounds)])


def _load_structure(graph: Graph, model: Model, root: Path) -> dict[str, object]:
    nodes, structure_links = structure_rows(model, root)
    loaded = {
        str(row["key"]): row["loaded"]
        for row in graph.run("MATCH (l:Kb:Layout) RETURN l.key AS key, l.loaded AS loaded")
    }
    for layout in sorted(set(loaded) - set(model.layouts)):
        graph.drain(f"MATCH (n:Kb) WHERE (n:Function OR n:Location) AND n.layout = '{layout}'")
    for label in ("Family", "Image", "Layout"):
        graph.run(
            f"MATCH (n:Kb:{label}) WHERE NOT n.key IN $keys DETACH DELETE n",
            keys=[row["key"] for row in nodes[label]],
        )
        graph.rows(
            f"UNWIND $rows AS row MERGE (n:Kb:{label} {{key: row.key}}) "
            "SET n += row RETURN count(n) AS count",
            nodes[label],
        )
    graph.run("MATCH (:Kb)-[r:IN]->(:Kb) DELETE r")
    for left, right in (("Layout", "Family"), ("Image", "Layout")):
        rows = [
            {"from": a, "to": b, "props": {"producer": "claim", "src": repo.HOMOLOGY.as_posix()}}
            for kind_a, a, kind_b, b in structure_links
            if (kind_a, kind_b) == (left, right)
        ]
        _create_links(graph, "IN", left, right, rows)
    return loaded


def _mapping_rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [{str(k): v for k, v in row.items()} for row in value if isinstance(row, Mapping)]


def _outside_counts(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool)}


def _load_l0_layouts(  # noqa: PLR0913
    graph: Graph,
    model: Model,
    fp: Fingerprint,
    root: Path,
    loaded: Mapping[str, object],
    *,
    full: bool,
    advance: Callable[[str], None],
    summary: Summary,
) -> bool:
    catalog = repo.images(root)
    changed = False
    for layout in model.layouts.values():
        if not repo.has_l0(layout):
            if loaded.get(layout.id) is not None:
                graph.run("MATCH (l:Kb:Layout {key: $key}) SET l.loaded = null", key=layout.id)
                graph.drain(
                    f"MATCH (n:Kb) WHERE (n:Function OR n:Location) AND n.layout = '{layout.id}'"
                )
                changed = True
            continue
        images = {
            catalog[image].path.relative_to(root).as_posix()
            for image in layout.images
            if image in catalog
        }
        digest = l0_part(fp, layout.id, images, model.spaces[layout.mcu])
        if not full and loaded.get(layout.id) == digest:
            continue
        advance(f"L0 {layout.id}")
        started = time.monotonic()
        graph.run("MATCH (l:Kb:Layout {key: $key}) SET l.loaded = null", key=layout.id)
        graph.drain(f"MATCH (n:Kb) WHERE (n:Function OR n:Location) AND n.layout = '{layout.id}'")
        rows = l0graph.l0_rows(layout, model.spaces[layout.mcu], root)
        function_rows = _mapping_rows(rows["functions"])
        location_rows = _mapping_rows(rows["locations"])
        call_rows = _mapping_rows(rows["calls"])
        access_rows = _mapping_rows(rows["accesses"])
        counts = {
            "functions": _create_nodes(graph, "Function", l0graph.graph_functions(function_rows)),
            "locations": _create_nodes(graph, "Location", location_rows),
            "calls": _create_links(graph, "CALL", "Function", "Function", call_rows),
            "accesses": _create_links(
                graph, "ACCESS", "Function", "Location", l0graph.graph_accesses(access_rows)
            ),
        }
        l0graph.write_access_sites(layout, model.spaces[layout.mcu], access_rows, root)
        graph.run(
            "MATCH (l:Kb:Layout {key: $key}) SET l.loaded = $digest", key=layout.id, digest=digest
        )
        summary[f"l0 {layout.id}"] = (
            counts,
            time.monotonic() - started,
            _outside_counts(rows["outside"]),
        )
        advance(f"L0 {layout.id} complete")
        changed = True
    return changed


def _load_claims(graph: Graph, model: Model) -> SummaryEntry:
    started = time.monotonic()
    for label in CLAIM_LABELS:
        graph.drain(f"MATCH (n:Kb:{label})")
    rows = claim_rows(model)
    counts = {
        "meanings": _create_nodes(graph, "Meaning", rows["meanings"]),
        "symbols": _create_nodes(graph, "Symbol", rows["symbols"]),
        "has": _create_links(graph, "HAS", "Meaning", "Symbol", rows["has"]),
        "links": sum(
            _create_links(graph, kind, "Meaning", "Meaning", items)
            for kind, items in rows["links"].items()
        ),
        "symbol links": sum(
            _create_links(graph, kind, "Symbol", "Symbol", items)
            for kind, items in rows["symbol_links"].items()
        ),
        "statuses": _create_links(graph, "STATUS", "Meaning", "Layout", rows["statuses"]),
        "analogs": _create_links(graph, "ANALOG", "Meaning", "Meaning", rows["analogs"]),
        "citations": sum(
            _create_links(graph, "CITES", left, right, items)
            for (left, right), items in rows["cites"].items()
        ),
        "entities": _create_nodes(graph, "Entity", rows["entities"]),
        "steps": _create_nodes(graph, "Step", rows["steps"]),
        "retired": _create_nodes(graph, "Retired", retirement.nodes(model)),
        "entity links": sum(
            _create_links(graph, kind, left, right, items)
            for (kind, left, right), items in rows["entity_links"].items()
        ),
        "targets": _create_links(graph, "TARGETS", "Entity", "Layout", rows["targets"]),
    }
    return (counts, time.monotonic() - started, {})


def _load_symbol_bindings(graph: Graph, model: Model) -> SummaryEntry:
    graph.run("MATCH (:Kb:Symbol)-[r:AT]->() DELETE r")
    found = at_rows(model)
    at = sum(_create_links(graph, "AT", "Symbol", label, rows) for label, rows in found.items())
    for kind, modes in L0_VERIFIED.items():
        graph.run(
            f"MATCH (d:Kb:Symbol)-[r:{kind}]->(g:Kb:Symbol) "
            "OPTIONAL MATCH (d)-[:AT]->(:Location)<-[a:ACCESS]-(:Function)<-[:AT]-(g) "
            "WITH r, collect(a) AS accesses "
            "SET r.verified = any(a IN accesses WHERE any(m IN a.modes WHERE m IN $modes))",
            modes=list(modes),
        )
    return ({"at": at}, 0.0, {})


def _noop_progress(_stage: str) -> None:
    return None


def load(  # noqa: PLR0913, PLR0917
    graph: Graph,
    model: Model,
    fp: Fingerprint,
    root: Path = repo.ROOT,
    full: bool = False,  # noqa: FBT001, FBT002
    log: Callable[[str], object] = print,
    progress: Callable[[str], None] | None = None,
) -> Summary:
    """Load the model into the graph; return a summary per part."""
    advance = progress or _noop_progress
    advance("graph structure")
    ensure_schema(graph)
    previous = meta(graph)
    graph.run("MATCH (m:Kb:Meta) DELETE m")
    if full:
        graph.drain("MATCH (n:Kb)")
    loaded = _load_structure(graph, model, root)
    summary: Summary = {}
    changed = _load_l0_layouts(
        graph, model, fp, root, loaded, full=full, advance=advance, summary=summary
    )
    claims_changed = full or previous is None or previous.get("fingerprint") != fp.value
    if claims_changed:
        advance("claims")
        summary["claims"] = _load_claims(graph, model)
        changed = True
    if changed:
        advance("symbol bindings")
        summary["at"] = _load_symbol_bindings(graph, model)
    return publish(graph, model, fp, root, summary, claims_changed, log, progress=progress)


def _merge_compat_summary(
    summary: Summary,
    compat: Mapping[str, tuple[object, float, Mapping[str, object]]],
) -> None:
    for part, (raw_counts, seconds, raw_outside) in compat.items():
        counts = (
            {
                str(k): v
                for k, v in raw_counts.items()
                if isinstance(v, int) and not isinstance(v, bool)
            }
            if isinstance(raw_counts, Mapping)
            else {}
        )
        summary[part] = (counts, seconds, _outside_counts(raw_outside))


def publish(  # noqa: PLR0913, PLR0917
    graph: Graph,
    model: Model,
    fp: Fingerprint,
    root: Path,
    summary: Summary,
    changed: bool,  # noqa: FBT001
    log: Callable[[str], object] = print,
    progress: Callable[[str], None] | None = None,
) -> Summary:
    """Publish freshness only after every retained layer and source check passes."""
    if changed:
        compat_graph = cast("_CompatGraphLike", graph)
        if progress is not None:
            compat_summary = compatibility.load(compat_graph, model, root, log, progress=progress)
        else:
            compat_summary = compatibility.load(compat_graph, model, root, log)
        _merge_compat_summary(summary, compat_summary)
    if progress is not None:
        progress("validating source fingerprint")
    after = fingerprint.compute(root)
    if after.value != fp.value:
        raise repo.KbError(
            "compiler inputs change during graph construction; Meta is absent", code=6
        )
    commit, head = fingerprint.head(root)
    graph.run(
        "CREATE (m:Kb:Meta) SET m = $props",
        props={
            "key": "meta",
            "fingerprint": fp.value,
            "commit": commit,
            "dirty": bool(fingerprint.dirty(fp, head)),
            "compiler": kb.__version__,
            "schema": compile.SCHEMA,
            "worktree": str(root),
            "loaded_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            "producer": "derived",
            "src": "compiler",
        },
    )
    return summary


def sync(
    root: Path = repo.ROOT,
    full: bool = False,  # noqa: FBT001, FBT002
    log: Callable[[str], object] = print,
) -> tuple[Model, Fingerprint]:
    """Compile the inputs, complete kb/names.csv, and load the graph."""
    with lock.held(root):
        return sync_held(root, full, log)


def sync_held(
    root: Path = repo.ROOT,
    full: bool = False,  # noqa: FBT001, FBT002
    log: Callable[[str], object] = print,
    model: Model | None = None,
) -> tuple[Model, Fingerprint]:
    """`sync` under a lock that the caller holds, loading `model` when the
    caller has compiled the working tree."""
    lock.require_exclusive(root, "graph sync")
    with lock.syncing(root) as progress:
        compiled = model or compile.build(root)
        added = names.enroll(compiled, compiled.names, root)
        if added:
            compiled.names = compiled.names + added
            names.write(compiled.names, root)
            names.assign(compiled, compiled.names)
            log(f"{names.PATH}: {len(added)} generated names")
        progress("source fingerprint")
        fp = fingerprint.compute(root)
        with Graph(root) as graph:
            summary = load(graph, compiled, fp, root, full, log, progress=progress)
            log(f"graph: {graph.uri}")
        for part, (counts, seconds, outside) in summary.items():
            text = ", ".join(f"{count} {name}" for name, count in counts.items())
            extra = "".join(
                f"; {count} {name} addresses outside the MCU spaces"
                for name, count in outside.items()
            )
            log(f"{part}: {text} ({seconds:.1f} s){extra}")
        if not summary:
            log("graph: every part is current")
        log(f"meta: fingerprint {fp.value[:16]}")
        return compiled, fp


def fresh(
    root: Path = repo.ROOT,
    no_sync: bool = False,  # noqa: FBT001, FBT002
    log: Callable[[str], object] = print,
    held: bool = False,  # noqa: FBT001, FBT002
) -> Graph:
    """A Graph whose `:Meta` matches the fingerprint of the working tree,
    syncing a stale graph unless `no_sync`; `held` when the caller holds the
    lock."""
    fp = fingerprint.compute(root)
    graph = Graph(root)
    current = meta(graph)
    if not stale(current, fp):
        return graph
    graph.close()
    if no_sync:
        raise repo.KbError("the graph is stale for this working tree; run `uv run kb sync`", code=6)
    log("graph: stale index; starting synchronization under .kb/lock")
    if held:
        sync_held(root, log=log)
    else:
        sync(root, log=log)
    return Graph(root)
