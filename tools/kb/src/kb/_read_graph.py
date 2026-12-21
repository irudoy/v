"""LinkGraph and `kb impact` implementation for `kb.read`."""

from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

from kb import carriers, refs, repo, targets
from kb._read_format import (
    BACKWARD,
    FORWARD,
    HUB_PERCENTILE,
    SYMMETRIC_ROLES,
    TO_DEPENDS,
    TO_DEPENDS_ROLES,
    access_line,
    accessors,
    callers,
    depends_phrase,
    function_ref,
    hexes,
)
from kb._read_path import (
    PATH_CATEGORIES,
    SEARCHES,
    _edges,
    _feature_points,
    _hub_cost,
    _hub_lines,
    _hubs_on,
    _shortest,
    _through_data,
    _through_hubs,
    path,
)
from kb.answer import DETAIL, EVIDENCE, FACTS, IDENTITY, LINKS, Answer
from kb.refs import Ref, symbol_ref
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping, Sequence
    from pathlib import Path

__all__ = [
    "PATH_CATEGORIES",
    "SEARCHES",
    "LinkGraph",
    "_absence",
    "_allocation_points",
    "_counted",
    "_edges",
    "_entity_impact",
    "_expanded",
    "_feature_points",
    "_field_points",
    "_hub_cost",
    "_hub_lines",
    "_hubs_on",
    "_insertion_points",
    "_meaning_keys",
    "_members",
    "_percentile",
    "_requirement_data",
    "_requirement_lines",
    "_shortest",
    "_start",
    "_statuses",
    "_through_data",
    "_through_hubs",
    "dependents",
    "impact",
    "path",
]


class LinkGraph:
    """The typed links of one layout's symbols, or of the meanings, as edges
    from what a change starts at to what it reaches (section 7.5).

    Edge categories: `value` joins two data, `read` a datum and a function
    that depends on it, `write` a function and a datum or DTC it produces,
    `call` two functions, and `cite` an entity and a claim whose evidence
    names it. A node whose degree exceeds the 99th percentile of its kind is
    a hub (section 12.4).
    """

    def __init__(
        self,
        graph: Any,  # noqa: ANN401
        layout: str | None = None,
        *,
        include_flags: bool = False,
    ) -> None:
        if layout is None:
            nodes = graph.run(
                "MATCH (m:Kb:Meaning) RETURN m.key AS key, m.kind AS kind, m.name AS name"
            )
            rows = graph.run(
                "MATCH (a:Kb:Meaning)-[r]->(b:Kb:Meaning) "
                "RETURN a.key AS a, type(r) AS type, b.key AS b, r.role AS role, "
                "null AS verified"
            )
            self.refs: dict[str, str] = {row["key"]: row["key"] for row in nodes}
            self.carrier_roles: dict[str, str] = carriers.meaning_roles(graph)
        else:
            nodes = graph.run(
                "MATCH (s:Kb:Symbol {layout: $layout}) RETURN s.key AS key, "
                "s.kind AS kind, s.name AS name, s.layout AS layout, "
                "s.address AS address",
                layout=layout,
            )
            rows = graph.run(
                "MATCH (a:Kb:Symbol {layout: $layout})-[r]->(b:Kb:Symbol) "
                "RETURN a.key AS a, type(r) AS type, b.key AS b, r.role AS role, "
                "r.verified AS verified",
                layout=layout,
            )
            self.refs = {row["key"]: symbol_ref(row) for row in nodes}
            self.carrier_roles = carriers.symbol_roles(graph, layout)
        self.include_flags = include_flags
        self.kinds: dict[str, str] = {row["key"]: row["kind"] for row in nodes}
        self.edges: dict[str, dict[str, list[tuple[str, str, str, bool | None]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self.degree: dict[str, int] = defaultdict(int)
        for row in rows:
            edge = self._edge(row)
            if edge is None:
                continue
            parent, child, category, fact = edge
            self.degree[parent] += 1
            self.degree[child] += 1
            self.edges[category][parent].append((child, row["type"], fact, row["verified"]))
        for category_edges in self.edges.values():
            for items in category_edges.values():
                items.sort(key=lambda item: (item[0], item[1]))
        by_kind: dict[str, list[int]] = defaultdict(list)
        for key, kind in self.kinds.items():
            by_kind[kind].append(self.degree.get(key, 0))
        self.threshold: dict[str, float] = {
            kind: _percentile(values, HUB_PERCENTILE) for kind, values in by_kind.items()
        }

    def _edge(self, row: Mapping[str, Any]) -> tuple[str, str, str, str] | None:
        """(parent, child, category, fact) of a link, or None."""
        owner, kind, to = row["a"], row["type"], row["b"]
        roles = set(row["role"] or ())
        if kind not in FORWARD or (kind == "DEPENDS" and roles & SYMMETRIC_ROLES):
            return None
        if kind == "DEPENDS":
            if roles & TO_DEPENDS_ROLES:
                parent, child = owner, to
            else:
                parent, child = to, owner
            fact = (
                f"{self.ref(child)} {depends_phrase(depends=True, roles=roles)} {self.ref(parent)}"
            )
        elif kind in TO_DEPENDS:
            parent, child = owner, to
            fact = f"{self.ref(to)} {BACKWARD[kind]} {self.ref(owner)}"
        else:
            parent, child = to, owner
            fact = f"{self.ref(owner)} {FORWARD[kind]} {self.ref(to)}"
        if kind == "CITES":
            return str(parent), str(child), "cite", fact
        functions = (self.kinds.get(parent) == "fn", self.kinds.get(child) == "fn")
        category = {
            (False, False): "value",
            (False, True): "read",
            (True, False): "write",
            (True, True): "call",
        }[functions]
        return str(parent), str(child), category, fact

    def hub(self, key: str) -> bool:
        if not self.include_flags and self.carrier_roles.get(key) in carriers.NOISE_ROLES:
            return True
        kind = self.kinds.get(key)
        threshold = self.threshold.get(kind, math.inf) if kind is not None else math.inf
        return self.degree.get(key, 0) > threshold

    def hub_reason(self, key: str) -> str | None:
        role = self.carrier_roles.get(key)
        if not self.include_flags and role in carriers.NOISE_ROLES:
            return role
        return None

    def ref(self, key: str) -> str:
        return self.refs.get(key, key)

    def step(
        self,
        key: str,
        categories: Iterable[str],
    ) -> Generator[tuple[str, str, str, bool | None], None, None]:
        for category in categories:
            yield from self.edges[category].get(key, ())


def _percentile(values: Iterable[int], percent: int) -> float:
    ordered = sorted(values)
    if not ordered:
        return math.inf
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return float(ordered[index])


def _start(graph: Any, ref: Ref, root: Path) -> tuple[str | None, str]:  # noqa: ANN401
    """(layout or None, start key) of a reference in a LinkGraph."""
    _ = graph, root
    if ref.kind == "symbol":
        assert ref.node is not None  # noqa: S101
        return ref.layout, str(ref.node["key"])
    if ref.kind == "meaning":
        assert ref.node is not None  # noqa: S101
        if ref.layout is not None and ref.layout:
            raise KbError(f"{ref.node['key']} has no symbol on {ref.layout}", code=5)
        return None, str(ref.node["key"])
    if ref.kind == "entity":
        raise KbError(f"{ref.text} holds no symbol; kb show {ref.text} lists its links", code=5)
    raise KbError(f"{ref.text} holds no symbol; kb at {ref.text} shows its L0 facts", code=5)


def _expanded(
    graph: Any,  # noqa: ANN401
    texts: Iterable[str] | None,
    layout: str | None,
    root: Path,
) -> set[str]:
    keys: set[str] = set()
    for text in texts or ():
        ref = refs.resolve(graph, text, layout, root)
        keys.add(
            str(ref.node["key"]) if ref.kind in ("symbol", "meaning") and ref.node else ref.text
        )
    return keys


# kb impact -------------------------------------------------------------------------------------


def _impact_closure(
    links: LinkGraph,
    start: str,
    opened: set[str],
) -> tuple[list[tuple[int, str, str, bool | None]], dict[str, int]]:
    depth: dict[str, int] = {start: 0}
    values: list[tuple[int, str, str, bool | None]] = []
    hubs: dict[str, int] = {}
    queue: deque[str] = deque([start])
    while queue:
        key = queue.popleft()
        if key != start and links.hub(key) and key not in opened:
            hubs[key] = links.degree[key]
            continue
        categories = ("value", "write") if key == start else ("value",)
        for child, _kind, fact, verified in links.step(key, categories):
            if child in depth:
                continue
            depth[child] = depth[key] + 1
            values.append((depth[child], child, fact, verified))
            queue.append(child)
    return values, hubs


def impact(  # noqa: PLR0913
    graph: Any,  # noqa: ANN401
    text: str,
    layout: str | None = None,
    expand: Iterable[str] = (),
    root: Path = repo.ROOT,
    *,
    include_flags: bool = False,
) -> Answer:
    """What a change to a reference reaches: the data computed from it through
    value links, transitively; the functions that read the reference or any of
    those data; the functions that consume a function reference; the claims
    whose evidence cites it; and the fields that carry the reference or one of
    those data and the features that require any of them. A field or a
    feature reaches the features that require it (`_entity_impact`)."""
    ref = refs.resolve(graph, text, layout, root)
    if (
        ref.kind == "entity"
        and ref.node is not None
        and ref.node.get("kind") in ("field", "feature")
    ):
        return _entity_impact(graph, ref, layout, root)
    scope, start = _start(graph, ref, root)
    links = LinkGraph(graph, scope, include_flags=include_flags)
    opened = _expanded(graph, expand, scope, root)
    values, hubs = _impact_closure(links, start, opened)
    readers: dict[str, tuple[str, str, bool | None]] = {}
    for key in [start, *(child for _, child, _, _ in values)]:
        for child, _kind, fact, verified in links.step(key, ("read",)):
            readers.setdefault(child, (key, fact, verified))
    consumers = list(links.step(start, ("call",)))
    cites = list(links.step(start, ("cite",)))
    carried, required = dependents(
        graph, _meaning_keys(graph, scope, [start, *(child for _, child, _, _ in values)]), scope
    )
    answer = Answer(f"kb impact {ref.text} --budget <tokens>")
    head = [
        f"impact of {ref.text}: {len(values)} data, {len(readers)} reading functions"
        + (f", {len(consumers)} consuming functions" if consumers else "")
        + (f", {len(cites)} citing claims" if cites else "")
        + (f", {_counted(len(carried), 'field')}" if carried else "")
        + (f", {_counted(len({row[0] for row in required}), 'feature')}" if required else "")
        + (f"; {len(hubs)} hubs not expanded" if hubs else "")
    ]
    if ref.note is not None and ref.note:
        head.insert(0, f"note: {ref.note}")
    answer.section(None, IDENTITY, head)
    # The fields and features precede the insertion points, which a budget
    # cuts first among sections of one priority.
    answer.section("fields", FACTS, [f"  {field} carries {meaning}" for field, meaning in carried])
    answer.section("features", FACTS, _requirement_lines(required, scope))
    points = _insertion_points(graph, ref, root)
    answer.section("insertion points", FACTS, points)
    levels: dict[int, list[str]] = defaultdict(list)
    for level, _child, fact, verified in values:
        levels[level].append(f"  {fact}" + (" (unverified)" if verified is False else ""))
    for level in sorted(levels):
        answer.section(f"data at depth {level}", max(DETAIL + 1, LINKS + 5 - level), levels[level])
    answer.section(
        "reading functions",
        DETAIL + 2,
        [
            f"  {fact}" + (" (unverified)" if verified is False else "")
            for _, (_, fact, verified) in sorted(readers.items(), key=lambda item: item[1][1])
        ],
    )
    answer.section("consuming functions", DETAIL + 1, [f"  {fact}" for _, _, fact, _ in consumers])
    answer.section("hubs not expanded", DETAIL, _hub_lines(links, hubs))
    answer.section("citing claims", EVIDENCE, [f"  {fact}" for _, _, fact, _ in cites])
    answer.data = {
        "ref": ref.text,
        "insertion_points": points,
        "fields": [{"field": field, "meaning": meaning} for field, meaning in carried],
        "features": _requirement_data(required),
        "data": [
            {"depth": level, "ref": links.ref(child), "fact": fact}
            for level, child, fact, _ in values
        ],
        "readers": {links.ref(child): fact for child, (_, fact, _) in readers.items()},
        "consumers": [fact for _, _, fact, _ in consumers],
        "cites": [fact for _, _, fact, _ in cites],
        "hubs": {links.ref(key): degree for key, degree in hubs.items()},
    }
    return answer


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _meaning_keys(graph: Any, scope: str | None, keys: Iterable[str]) -> set[str]:  # noqa: ANN401
    """The meaning keys of the start and the closure: the keys themselves over
    meanings, the meanings of the symbols over one layout."""
    if scope is None:
        return set(keys)
    return {
        str(row["key"])
        for row in graph.run(
            "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol) WHERE s.key IN $keys "
            "RETURN DISTINCT m.key AS key",
            keys=sorted(keys),
        )
    }


def dependents(
    graph: Any,  # noqa: ANN401
    keys: Iterable[str],
    layout: str | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str, list[str] | None]]]:
    """The fields and features that depend on the meanings or entities of
    `keys` (section 12.4): [(field, meaning)] of the fields that carry a
    meaning of `keys`, and [(feature, required, layouts)] of the features
    that require a key, one of those fields, or a feature that they reach,
    transitively. `layouts` is None where the feature requires it on every
    target, and otherwise lists the targets that require it; over one layout
    the requirements of the other targets drop."""
    key_list = sorted(keys)
    carried = [
        (str(row["field"]), str(row["meaning"]))
        for row in graph.run(
            "MATCH (f:Kb:Entity {kind: 'field'})-[:CARRIES]->(m:Kb:Meaning) WHERE m.key IN $keys "
            "RETURN f.key AS field, m.key AS meaning ORDER BY field, meaning",
            keys=key_list,
        )
    ]
    reached = set(key_list) | {field for field, _ in carried}
    frontier = set(reached)
    required: dict[tuple[str, str], list[str] | None] = {}
    while frontier:
        rows = graph.run(
            "MATCH (e:Kb:Entity {kind: 'feature'})-[r:REQUIRES]->(x) WHERE x.key IN $keys "
            "RETURN e.key AS feature, x.key AS required, r.layouts AS layouts",
            keys=sorted(frontier),
        )
        frontier = set()
        for row in rows:
            if layout is not None and row["layouts"] and layout not in row["layouts"]:
                continue
            pair = (str(row["feature"]), str(row["required"]))
            existing = required.get(pair, [])
            # A requirement of the feature itself holds on every target.
            if row["layouts"] is None or existing is None:
                required[pair] = None
            else:
                required[pair] = sorted({*existing, *row["layouts"]})
            if row["feature"] not in reached:
                reached.add(row["feature"])
                frontier.add(row["feature"])
    return carried, [
        (feature, key, layouts) for (feature, key), layouts in sorted(required.items())
    ]


def _requirement_lines(
    required: Sequence[tuple[str, str, list[str] | None]],
    scope: str | None = None,
) -> list[str]:
    return [
        f"  {feature} requires {key}"
        + (f" on {', '.join(layouts)}" if layouts is not None and layouts and scope is None else "")
        for feature, key, layouts in required
    ]


def _requirement_data(
    required: Sequence[tuple[str, str, list[str] | None]],
) -> list[dict[str, Any]]:
    return [
        {"feature": feature, "requires": key, "layouts": layouts}
        for feature, key, layouts in required
    ]


def _insertion_points(graph: Any, ref: Ref, root: Path = repo.ROOT) -> list[str]:  # noqa: ANN401
    """Per layout, the instructions that access the reference's symbol: the
    accesses of its location, or the calls of its function. A meaning states
    every layout: its status, or the absence of one, where it has no
    symbol."""
    assert ref.node is not None  # noqa: S101
    if ref.kind == "symbol":
        members: dict[str, dict[str, Any]] = {str(ref.node["layout"]): ref.node}
        statuses: dict[str, dict[str, Any]] = {}
        layouts = [str(ref.node["layout"])]
    else:
        members = _members(graph, str(ref.node["key"]))
        statuses = _statuses(graph, str(ref.node["key"]))
        layouts = list(repo.layouts(root))
    lines: list[str] = []
    for layout in layouts:
        symbol = members.get(layout)
        if symbol is None:
            lines.append(f"  {layout:<6} {_absence(statuses.get(layout))}")
            continue
        address = int(symbol["address"])
        if symbol["kind"] == "fn":
            rows = callers(graph, layout, address)
            lines.extend(
                f"  {layout:<6} [l0] call {hexes(row['sites'] or [])} in {function_ref(row)}"
                for row in rows
            )
            if not rows:
                lines.append(f"  {layout:<6} entry {address:08x}, no L0 caller")
            continue
        entries = accessors(graph, layout, address, root=root)
        lines.extend(f"  {layout:<6}{access_line(entry)[1:]}" for entry in entries)
        if not entries:
            lines.append(f"  {layout:<6} no L0 access of {address:08x}")
    return lines


def _members(graph: Any, key: str) -> dict[str, dict[str, Any]]:  # noqa: ANN401
    """{layout: symbol} of a meaning."""
    return {
        str(row["s"]["layout"]): row["s"]
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s", key=key
        )
    }


def _statuses(graph: Any, key: str) -> dict[str, dict[str, Any]]:  # noqa: ANN401
    """{layout: {status, current}} of a meaning, as `gap_detail` reads them."""
    return {
        str(row["layout"]): row
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[r:STATUS]->(l:Kb:Layout) "
            "RETURN l.key AS layout, properties(r) AS status, substring(l.l0, 0, 16) AS current",
            key=key,
        )
    }


def _absence(row: Mapping[str, Any] | None) -> str:
    """The status of a meaning on a layout where it has no symbol."""
    from kb import read  # noqa: PLC0415

    if row is None:
        return "no symbol and no status"
    status = row["status"]
    return "  ".join(
        filter(
            None,
            (
                status.get("state", "unknown"),
                read.gap_detail(row),
                "[derived]" if status.get("producer") == "derived" else None,
            ),
        )
    )


def _entity_impact(graph: Any, ref: Ref, layout: str | None, root: Path) -> Answer:  # noqa: ANN401
    """What a change to a field or a feature reaches: the features that
    require it, transitively, and the signal that a field serves. The
    insertion points of a field are its source on every layout that such a
    feature targets (`_field_points`), and those of a feature its target on
    every layout with the hook sites (`_feature_points`)."""
    assert ref.node is not None  # noqa: S101
    node, kind = ref.node, ref.node["kind"]
    _, required = dependents(graph, {str(node["key"])}, layout)
    features = sorted({feature for feature, _, _ in required})
    layouts = [item for item in repo.layouts(root) if layout in (None, item)]
    signals: list[str] = []
    if kind == "field":
        signals = [
            str(row["signal"])
            for row in graph.run(
                "MATCH (:Kb:Entity {key: $key})-[:SERVES]->(s:Kb:Entity) RETURN s.key AS signal "
                "ORDER BY signal",
                key=node["key"],
            )
        ]
        points = _field_points(graph, node, features, layouts)
    else:
        points = _feature_points(graph, node, layouts)
    answer = Answer(f"kb impact {ref.text} --budget <tokens>")
    answer.section(
        None,
        IDENTITY,
        [
            f"impact of {ref.text}: {_counted(len(features), 'feature')}"
            + (f", {_counted(len(signals), 'signal')}" if signals else "")
        ],
    )
    answer.section("features", FACTS, _requirement_lines(required, layout))
    answer.section("signals", FACTS, [f"  {ref.text} serves {signal}" for signal in signals])
    answer.section("insertion points", FACTS, points)
    answer.data = {
        "ref": ref.text,
        "insertion_points": points,
        "fields": [],
        "features": _requirement_data(required),
        "signals": signals,
        "data": [],
        "readers": {},
        "consumers": [],
        "cites": [],
        "hubs": {},
    }
    return answer


def _field_points(
    graph: Any,  # noqa: ANN401
    node: Mapping[str, Any],
    features: list[str],
    layouts: list[str],
) -> list[str]:
    """Per layout that a feature of `features` targets, the source that the
    field reads there. An `ecu_ram` field reads the symbol that fills its role
    in a target, or else the symbol of its source meaning; where the meaning
    has only a status, the field is unavailable. A field of another origin
    reads its allocation (`_allocation_points`)."""
    targeted: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature'})-[t:TARGETS]->(l:Kb:Layout) "
        "WHERE f.key IN $features RETURN f.slug AS feature, l.key AS layout, "
        "t.roles AS roles ORDER BY feature",
        features=features,
    ):
        targeted[row["layout"]].append(row)
    layouts = [layout for layout in layouts if layout in targeted]
    if node.get("origin") != "ecu_ram":
        return _allocation_points(graph, node, layouts)
    sources = [
        str(row["key"])
        for row in graph.run(
            "MATCH (:Kb:Entity {key: $key})-[:CARRIES]->(m:Kb:Meaning) RETURN m.key AS key "
            "ORDER BY key",
            key=node["key"],
        )
    ]
    if not sources:
        return [f"  {layout:<6} the field carries no meaning" for layout in layouts]
    source = sources[0]
    roles = {
        (layout, str(row["feature"])): row["roles"][node["slug"]]
        for layout, rows in targeted.items()
        for row in rows
        if (row["roles"] or {}).get(node["slug"])
    }
    filled = {str(role["symbol"]) for role in roles.values()}
    members = {key: _members(graph, key) for key in {source, *filled}}
    statuses = _statuses(graph, source)
    lines: list[str] = []
    for layout in layouts:
        found = [(feature, role) for (at, feature), role in sorted(roles.items()) if at == layout]
        for feature, role in found:
            symbol = members[role["symbol"]].get(layout)
            lines.append(
                f"  {layout:<6} "
                + (
                    symbol_ref(symbol)
                    if symbol is not None
                    else f"{role['symbol']}, which has no symbol,"
                )
                + f" fills {feature}.{node['slug']}"
            )
        if found:
            continue
        symbol = members[source].get(layout)
        if symbol is not None:
            lines.append(f"  {layout:<6} {symbol_ref(symbol)}")
        elif layout in statuses:
            lines.append(f"  {layout:<6} unavailable: {source} {_absence(statuses[layout])}")
        else:
            lines.append(f"  {layout:<6} {source} has no symbol and no status")
    return lines


def _allocation_points(
    graph: Any,  # noqa: ANN401
    node: Mapping[str, Any],
    layouts: list[str],
) -> list[str]:
    """Per layout, the allocation `<feature>.<name>` that a field of another
    origin than `ecu_ram` reads: the address that the target of the feature
    states there, or else its `7mfk` address moved by the `ram_delta` or the
    `rom_delta` of the `runtime` target of the layout, whichever span of the
    `7mfk` runtime holds it."""
    owner, _, name = str(node.get("source") or "").partition(".")
    stated = {
        row["layout"]: (row["allocations"] or {}).get(name)
        for row in graph.run(
            "MATCH (:Kb:Entity {key: $key})-[t:TARGETS]->(l:Kb:Layout) "
            "RETURN l.key AS layout, t.allocations AS allocations",
            key=f"{owner}/feature",
        )
    }
    runtime = {
        row["layout"]: row["target"]
        for row in graph.run(
            "MATCH (:Kb:Entity {key: 'runtime/feature'})-[t:TARGETS]->(l:Kb:Layout) "
            "RETURN l.key AS layout, properties(t) AS target"
        )
    }
    base = stated.get(targets.CANONICAL)
    if base is None:
        return [
            f"  {layout:<6} {node.get('source')} is no allocation of a {targets.CANONICAL} target"
            for layout in layouts
        ]
    address, width = int(base["address"], 16), int(base["width"])
    canonical = runtime.get(targets.CANONICAL) or {}
    delta: str | None = None
    for space in ("ram", "rom"):
        start = canonical.get(f"injected_{space}_start")
        end = canonical.get(f"injected_{space}_end")
        if start and end and int(start, 16) <= address < int(end, 16):
            delta = f"{space}_delta"
    lines: list[str] = []
    for layout in layouts:
        entry = stated.get(layout)
        if entry is not None:
            lines.append(
                f"  {layout:<6} {node['source']} at {entry['address']}, "
                f"{_counted(entry['width'], 'byte')}"
            )
        elif delta is not None and isinstance((runtime.get(layout) or {}).get(delta), int):
            moved = int(runtime[layout][delta])
            lines.append(
                f"  {layout:<6} {node['source']} at {address + moved:08x}, "
                f"{_counted(width, 'byte')}  [derived] {delta} {moved:+#x}"
            )
        else:
            lines.append(f"  {layout:<6} {node['source']} has no address on the layout")
    return lines
