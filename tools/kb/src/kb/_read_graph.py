"""LinkGraph, `kb impact`, and `kb path` implementation for `kb.read`."""

import math
from collections import defaultdict, deque

from kb import carriers, refs, repo, targets
from kb._read_format import (
    BACKWARD,
    FORWARD,
    HUB_PERCENTILE,
    PATH_CANDIDATES,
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
from kb.answer import DETAIL, EVIDENCE, FACTS, IDENTITY, LINKS, Answer
from kb.refs import symbol_ref
from kb.repo import KbError

# Searches of `kb path` in order: dataflow from the first reference to the
# second, then from the second to the first, then links in any direction.
# Every search follows value links and the links of the functions that read,
# write, and call; among paths of one length it prefers value links.
SEARCHES = (
    ("dataflow", False, False),
    ("reverse dataflow", True, False),
    ("undirected", False, True),
)
PATH_CATEGORIES = ("value", "read", "write", "call")


class LinkGraph:
    """The typed links of one layout's symbols, or of the meanings, as edges
    from what a change starts at to what it reaches (section 7.5).

    Edge categories: `value` joins two data, `read` a datum and a function
    that depends on it, `write` a function and a datum or DTC it produces,
    `call` two functions, and `cite` an entity and a claim whose evidence
    names it. A node whose degree exceeds the 99th percentile of its kind is
    a hub (section 12.4).
    """

    def __init__(self, graph, layout=None, *, include_flags=False):
        if layout is None:
            nodes = graph.run(
                "MATCH (m:Kb:Meaning) RETURN m.key AS key, m.kind AS kind, m.name AS name"
            )
            rows = graph.run(
                "MATCH (a:Kb:Meaning)-[r]->(b:Kb:Meaning) "
                "RETURN a.key AS a, type(r) AS type, b.key AS b, r.role AS role, "
                "null AS verified"
            )
            self.refs = {row["key"]: row["key"] for row in nodes}
            self.carrier_roles = carriers.meaning_roles(graph)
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
        self.kinds = {row["key"]: row["kind"] for row in nodes}
        self.edges = defaultdict(lambda: defaultdict(list))
        self.degree = defaultdict(int)
        for row in rows:
            edge = self._edge(row)
            if edge is None:
                continue
            parent, child, category, fact = edge
            self.degree[parent] += 1
            self.degree[child] += 1
            self.edges[category][parent].append((child, row["type"], fact, row["verified"]))
        for category in self.edges.values():
            for items in category.values():
                items.sort(key=lambda item: (item[0], item[1]))
        by_kind = defaultdict(list)
        for key, kind in self.kinds.items():
            by_kind[kind].append(self.degree.get(key, 0))
        self.threshold = {
            kind: _percentile(values, HUB_PERCENTILE) for kind, values in by_kind.items()
        }

    def _edge(self, row):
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
            fact = f"{self.ref(child)} {depends_phrase(True, roles)} {self.ref(parent)}"
        elif kind in TO_DEPENDS:
            parent, child = owner, to
            fact = f"{self.ref(to)} {BACKWARD[kind]} {self.ref(owner)}"
        else:
            parent, child = to, owner
            fact = f"{self.ref(owner)} {FORWARD[kind]} {self.ref(to)}"
        if kind == "CITES":
            return parent, child, "cite", fact
        functions = (self.kinds.get(parent) == "fn", self.kinds.get(child) == "fn")
        category = {
            (False, False): "value",
            (False, True): "read",
            (True, False): "write",
            (True, True): "call",
        }[functions]
        return parent, child, category, fact

    def hub(self, key):
        if not self.include_flags and self.carrier_roles.get(key) in carriers.NOISE_ROLES:
            return True
        return self.degree.get(key, 0) > self.threshold.get(self.kinds.get(key), math.inf)

    def hub_reason(self, key):
        role = self.carrier_roles.get(key)
        if not self.include_flags and role in carriers.NOISE_ROLES:
            return role
        return None

    def ref(self, key):
        return self.refs.get(key, key)

    def step(self, key, categories):
        for category in categories:
            yield from self.edges[category].get(key, ())


def _percentile(values, percent):
    ordered = sorted(values)
    if not ordered:
        return math.inf
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return ordered[index]


def _start(graph, ref, root):
    """(layout or None, start key) of a reference in a LinkGraph."""
    if ref.kind == "symbol":
        return ref.layout, ref.node["key"]
    if ref.kind == "meaning":
        if ref.layout:
            raise KbError(f"{ref.node['key']} has no symbol on {ref.layout}", code=5)
        return None, ref.node["key"]
    if ref.kind == "entity":
        raise KbError(f"{ref.text} holds no symbol; kb show {ref.text} lists its links", code=5)
    raise KbError(f"{ref.text} holds no symbol; kb at {ref.text} shows its L0 facts", code=5)


def _expanded(graph, texts, layout, root):
    keys = set()
    for text in texts or ():
        ref = refs.resolve(graph, text, layout, root)
        keys.add(ref.node["key"] if ref.kind in ("symbol", "meaning") else ref.text)
    return keys


# kb impact -------------------------------------------------------------------------------------


def impact(graph, text, layout=None, expand=(), root=repo.ROOT, *, include_flags=False):
    """What a change to a reference reaches: the data computed from it through
    value links, transitively; the functions that read the reference or any of
    those data; the functions that consume a function reference; the claims
    whose evidence cites it; and the fields that carry the reference or one of
    those data and the features that require any of them. A field or a
    feature reaches the features that require it (`_entity_impact`)."""
    ref = refs.resolve(graph, text, layout, root)
    if ref.kind == "entity" and ref.node.get("kind") in ("field", "feature"):
        return _entity_impact(graph, ref, layout, root)
    scope, start = _start(graph, ref, root)
    links = LinkGraph(graph, scope, include_flags=include_flags)
    opened = _expanded(graph, expand, scope, root)
    depth = {start: 0}
    values, hubs = [], {}
    queue = deque([start])
    while queue:
        key = queue.popleft()
        if key != start and links.hub(key) and key not in opened:
            hubs[key] = links.degree[key]
            continue
        categories = ("value", "write") if key == start else ("value",)
        for child, kind, fact, verified in links.step(key, categories):
            if child in depth:
                continue
            depth[child] = depth[key] + 1
            values.append((depth[child], child, fact, verified))
            queue.append(child)
    readers = {}
    for key in [start] + [child for _, child, _, _ in values]:
        for child, kind, fact, verified in links.step(key, ("read",)):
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
    if ref.note:
        head.insert(0, f"note: {ref.note}")
    answer.section(None, IDENTITY, head)
    # The fields and features precede the insertion points, which a budget
    # cuts first among sections of one priority.
    answer.section("fields", FACTS, [f"  {field} carries {meaning}" for field, meaning in carried])
    answer.section("features", FACTS, _requirement_lines(required, scope))
    points = _insertion_points(graph, ref, root)
    answer.section("insertion points", FACTS, points)
    levels = defaultdict(list)
    for level, child, fact, verified in values:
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


def _counted(count, noun):
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _meaning_keys(graph, scope, keys):
    """The meaning keys of the start and the closure: the keys themselves over
    meanings, the meanings of the symbols over one layout."""
    if scope is None:
        return set(keys)
    return {
        row["key"]
        for row in graph.run(
            "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol) WHERE s.key IN $keys "
            "RETURN DISTINCT m.key AS key",
            keys=sorted(keys),
        )
    }


def dependents(graph, keys, layout=None):
    """The fields and features that depend on the meanings or entities of
    `keys` (section 12.4): [(field, meaning)] of the fields that carry a
    meaning of `keys`, and [(feature, required, layouts)] of the features
    that require a key, one of those fields, or a feature that they reach,
    transitively. `layouts` is None where the feature requires it on every
    target, and otherwise lists the targets that require it; over one layout
    the requirements of the other targets drop."""
    carried = [
        (row["field"], row["meaning"])
        for row in graph.run(
            "MATCH (f:Kb:Entity {kind: 'field'})-[:CARRIES]->(m:Kb:Meaning) WHERE m.key IN $keys "
            "RETURN f.key AS field, m.key AS meaning ORDER BY field, meaning",
            keys=sorted(keys),
        )
    ]
    reached = set(keys) | {field for field, _ in carried}
    frontier, required = set(reached), {}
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
            pair = (row["feature"], row["required"])
            # A requirement of the feature itself holds on every target.
            if row["layouts"] is None or required.get(pair, ()) is None:
                required[pair] = None
            else:
                required[pair] = sorted({*required.get(pair, ()), *row["layouts"]})
            if row["feature"] not in reached:
                reached.add(row["feature"])
                frontier.add(row["feature"])
    return carried, [
        (feature, key, layouts) for (feature, key), layouts in sorted(required.items())
    ]


def _requirement_lines(required, scope=None):
    return [
        f"  {feature} requires {key}"
        + (f" on {', '.join(layouts)}" if layouts and scope is None else "")
        for feature, key, layouts in required
    ]


def _requirement_data(required):
    return [
        {"feature": feature, "requires": key, "layouts": layouts}
        for feature, key, layouts in required
    ]


def _insertion_points(graph, ref, root=repo.ROOT):
    """Per layout, the instructions that access the reference's symbol: the
    accesses of its location, or the calls of its function. A meaning states
    every layout: its status, or the absence of one, where it has no
    symbol."""
    if ref.kind == "symbol":
        members, statuses = {ref.node["layout"]: ref.node}, {}
        layouts = [ref.node["layout"]]
    else:
        members = _members(graph, ref.node["key"])
        statuses = _statuses(graph, ref.node["key"])
        layouts = list(repo.layouts(root))
    lines = []
    for layout in layouts:
        symbol = members.get(layout)
        if symbol is None:
            lines.append(f"  {layout:<6} {_absence(statuses.get(layout))}")
            continue
        address = symbol["address"]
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


def _members(graph, key):
    """{layout: symbol} of a meaning."""
    return {
        row["s"]["layout"]: row["s"]
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s", key=key
        )
    }


def _statuses(graph, key):
    """{layout: {status, current}} of a meaning, as `gap_detail` reads them."""
    return {
        row["layout"]: row
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[r:STATUS]->(l:Kb:Layout) "
            "RETURN l.key AS layout, properties(r) AS status, substring(l.l0, 0, 16) AS current",
            key=key,
        )
    }


def _absence(row):
    """The status of a meaning on a layout where it has no symbol."""
    from kb import read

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


def _entity_impact(graph, ref, layout, root):
    """What a change to a field or a feature reaches: the features that
    require it, transitively, and the signal that a field serves. The
    insertion points of a field are its source on every layout that such a
    feature targets (`_field_points`), and those of a feature its target on
    every layout with the hook sites (`_feature_points`)."""
    node, kind = ref.node, ref.node["kind"]
    _, required = dependents(graph, {node["key"]}, layout)
    features = sorted({feature for feature, _, _ in required})
    layouts = [item for item in repo.layouts(root) if layout in (None, item)]
    signals = []
    if kind == "field":
        signals = [
            row["signal"]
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


def _field_points(graph, node, features, layouts):
    """Per layout that a feature of `features` targets, the source that the
    field reads there. An `ecu_ram` field reads the symbol that fills its role
    in a target, or else the symbol of its source meaning; where the meaning
    has only a status, the field is unavailable. A field of another origin
    reads its allocation (`_allocation_points`)."""
    targeted = defaultdict(list)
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
        row["key"]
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
        (layout, row["feature"]): row["roles"][node["slug"]]
        for layout, rows in targeted.items()
        for row in rows
        if (row["roles"] or {}).get(node["slug"])
    }
    filled = {role["symbol"] for role in roles.values()}
    members = {key: _members(graph, key) for key in {source, *filled}}
    statuses = _statuses(graph, source)
    lines = []
    for layout in layouts:
        found = [(feature, role) for (at, feature), role in sorted(roles.items()) if at == layout]
        for feature, role in found:
            symbol = members[role["symbol"]].get(layout)
            lines.append(
                f"  {layout:<6} "
                + (symbol_ref(symbol) if symbol else f"{role['symbol']}, which has no symbol,")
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


def _allocation_points(graph, node, layouts):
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
    address, width = int(base["address"], 16), base["width"]
    canonical = runtime.get(targets.CANONICAL) or {}
    delta = None
    for space in ("ram", "rom"):
        start = canonical.get(f"injected_{space}_start")
        end = canonical.get(f"injected_{space}_end")
        if start and end and int(start, 16) <= address < int(end, 16):
            delta = f"{space}_delta"
    lines = []
    for layout in layouts:
        entry = stated.get(layout)
        if entry is not None:
            lines.append(
                f"  {layout:<6} {node['source']} at {entry['address']}, "
                f"{_counted(entry['width'], 'byte')}"
            )
        elif delta and isinstance((runtime.get(layout) or {}).get(delta), int):
            moved = runtime[layout][delta]
            lines.append(
                f"  {layout:<6} {node['source']} at {address + moved:08x}, "
                f"{_counted(width, 'byte')}  [derived] {delta} {moved:+#x}"
            )
        else:
            lines.append(f"  {layout:<6} {node['source']} has no address on the layout")
    return lines


def _feature_points(graph, node, layouts):
    """Per layout, the target of a feature: its status, the spans of an
    injected runtime, and the hook sites with their replacements."""
    found = {
        row["layout"]: row["target"]
        for row in graph.run(
            "MATCH (:Kb:Entity {key: $key})-[t:TARGETS]->(l:Kb:Layout) "
            "RETURN l.key AS layout, properties(t) AS target",
            key=node["key"],
        )
    }
    l0_layouts = (
        {
            row["layout"]
            for row in graph.run("MATCH (l:Kb:Layout) WHERE l.has_l0 = true RETURN l.key AS layout")
        }
        if node.get("catalog")
        else set()
    )
    hooks = sorted(
        {
            entry["hook"]
            for target in found.values()
            for entry in (target.get("hooks") or {}).values()
        }
    )
    sites = {
        (row["meaning"], row["s"]["layout"]): row["s"]
        for row in graph.run(
            "MATCH (m:Kb:Meaning)-[:HAS]->(s:Kb:Symbol) WHERE m.key IN $keys "
            "RETURN m.key AS meaning, s",
            keys=hooks,
        )
    }
    lines = []
    for layout in layouts:
        target = found.get(layout)
        if target is None:
            status = "planned (default)" if layout in l0_layouts else "no target"
            lines.append(f"  {layout:<6} {status}")
            continue
        spans = [
            f"{label} {target[f'injected_{space}_start']}..{target[f'injected_{space}_end']}"
            for space, label in (("rom", "ROM"), ("ram", "RAM"))
            if target.get(f"injected_{space}_start") and target.get(f"injected_{space}_end")
        ]
        entries = sorted((target.get("hooks") or {}).items())
        lines.append(
            f"  {layout:<6} "
            + "; ".join([str(target.get("status")), *spans] + ([] if entries else ["no hook"]))
        )
        for key, entry in entries:
            symbol = sites.get((entry["hook"], layout))
            lines.append(
                f"  {layout:<6} {key} at "
                + (symbol_ref(symbol) if symbol else f"{entry['hook']}, which has no symbol")
                + (f"  replacement {entry['replacement']}" if entry.get("replacement") else "")
            )
    return lines


# kb path ------------------------------------------------------------------------------------------


def path(
    graph, first, second, layout=None, expand=(), limit=3, root=repo.ROOT, *, include_flags=False
):
    a = refs.resolve(graph, first, layout, root)
    b = refs.resolve(graph, second, layout, root)
    scope_a, start = _start(graph, a, root)
    scope_b, goal = _start(graph, b, root)
    if scope_a != scope_b:
        raise KbError(
            f"{a.text} and {b.text} lie on different layouts; name meanings or pass --layout",
            code=2,
        )
    links = LinkGraph(graph, scope_a, include_flags=include_flags)
    opened = _expanded(graph, expand, scope_a, root)
    answer = Answer(f"kb path {first} {second} --budget <tokens>")
    found, hubs, through = None, set(), None
    for label, reverse, undirected in SEARCHES:
        edges = _edges(links, PATH_CATEGORIES, undirected)
        ends = (goal, start) if reverse else (start, goal)
        paths, cut = _shortest(links, edges, *ends, opened, limit)
        hubs |= cut
        shortcuts, _ = _shortest(links, edges, *ends, None, PATH_CANDIDATES)
        if shortcuts and (not paths or len(shortcuts[0]) < len(paths[0])):
            shortcut = min(shortcuts, key=lambda steps: _hub_cost(links, steps, opened))
            if through is None or len(shortcut) < len(through[1]):
                through = (label, shortcut)
        if paths:
            found = (label, ends, paths)
            break
    head = [f"note: {ref.note}" for ref in (a, b) if ref.note]
    hint = _through_hubs(links, through, opened)
    if found is None:
        head.append(f"no path between {a.text} and {b.text} through typed links without hubs")
        answer.section(None, IDENTITY, head)
        answer.section("through hubs", FACTS, hint)
        answer.section("hubs not expanded", DETAIL, _hub_lines(links, dict.fromkeys(hubs)))
        answer.data = {
            "from": a.text,
            "to": b.text,
            "paths": [],
            "through_hubs": _through_data(links, through, opened),
        }
        return answer
    label, (source, target), paths = found
    source_ref, target_ref = links.ref(source), links.ref(target)
    count = f"{len(paths)} shortest path" + ("s" if len(paths) > 1 else "")
    head.append(
        f"path {source_ref} -> {target_ref}: {count} of {len(paths[0])} links, {label}"
        + (f" (the first {limit})" if len(paths) == limit else "")
    )
    answer.section(None, IDENTITY, head)
    answer.section("shorter through hubs", LINKS, hint)
    for number, steps in enumerate(paths, 1):
        answer.section(
            f"path {number}",
            LINKS - number,
            [
                f"  {fact}" + (" (unverified)" if verified is False else "")
                for _, _, fact, verified in steps
            ],
        )
    answer.section("hubs not expanded", DETAIL, _hub_lines(links, dict.fromkeys(hubs)))
    answer.data = {
        "from": source_ref,
        "to": target_ref,
        "search": label,
        "paths": [[fact for _, _, fact, _ in steps] for steps in paths],
        "through_hubs": _through_data(links, through, opened),
        "hubs": {links.ref(key): links.degree[key] for key in hubs},
    }
    return answer


def _hub_cost(links, steps, opened):
    """Order of the paths through hubs: fewer hubs, then lower degrees."""
    hubs = _hubs_on(links, steps, opened)
    return len(hubs), sum(links.degree[key] for key in hubs)


def _hubs_on(links, steps, opened):
    """The hubs that a path passes through, in path order."""
    inner = [parent for parent, _, _, _ in steps[1:]]
    return [key for key in inner if links.hub(key) and key not in opened]


def _through_hubs(links, through, opened):
    if through is None:
        return []
    label, steps = through
    hubs = _hubs_on(links, steps, opened)
    options = " ".join(f"--expand {links.ref(key)}" for key in hubs)
    lines = [
        f"  {len(steps)} links, {label}, through "
        + ", ".join(f"{links.ref(key)} (degree {links.degree[key]})" for key in hubs),
        f"  {options} shows it",
    ]
    return lines


def _through_data(links, through, opened):
    if through is None:
        return None
    label, steps = through
    return {
        "search": label,
        "links": len(steps),
        "hubs": [links.ref(key) for key in _hubs_on(links, steps, opened)],
    }


def _hub_lines(links, hubs, limit=5):
    ordered = sorted(hubs, key=lambda key: (-links.degree[key], key))
    lines = []
    for key in ordered[:limit]:
        reason = links.hub_reason(key)
        tag = f"  [{reason}]" if reason else ""
        lines.append(
            f"  {links.ref(key)}  degree {links.degree[key]}{tag}  (--expand {links.ref(key)})"
        )
    if len(ordered) > limit:
        lines.append(f"  +{len(ordered) - limit} more hubs")
    return lines


def _edges(links, categories, undirected):
    """Adjacency of the categories: key -> [(other, category, fact, verified)]."""
    edges = defaultdict(list)
    for category in categories:
        for parent, children in links.edges[category].items():
            for child, _, fact, verified in children:
                edges[parent].append((child, category, fact, verified))
                if undirected:
                    edges[child].append((parent, category, fact, verified))
    return edges


def _shortest(links, edges, source, target, opened, limit):
    """Up to `limit` shortest paths from source to target as lists of
    (parent, category, fact, verified) edges, those with more value links
    first. Hubs other than the source and the keys of `opened` are not
    expanded; `opened=None` expands every hub. Returns the paths and the hubs
    met closer to the source than the target."""
    distance = {source: 0}
    parents = defaultdict(list)
    hubs = set()
    queue = deque([source])
    while queue:
        key = queue.popleft()
        if key == target:
            continue
        if target in distance and distance[key] >= distance[target]:
            continue
        if opened is not None and key != source and links.hub(key) and key not in opened:
            hubs.add(key)
            continue
        for child, category, fact, verified in sorted(
            edges.get(key, ()), key=lambda item: (item[0], item[2])
        ):
            if child not in distance:
                distance[child] = distance[key] + 1
                queue.append(child)
            if distance[child] == distance[key] + 1:
                parents[child].append((key, category, fact, verified))
    if target not in distance:
        return [], hubs
    found = []

    def walk(key, tail):
        if len(found) >= PATH_CANDIDATES:
            return
        if key == source:
            found.append(list(reversed(tail)))
            return
        for parent, category, fact, verified in parents[key]:
            walk(parent, tail + [(parent, category, fact, verified)])

    walk(target, [])
    found.sort(
        key=lambda steps: (
            sum(category != "value" for _, category, _, _ in steps),
            [fact for _, _, fact, _ in steps],
        )
    )
    return found[:limit], {hub for hub in hubs if distance.get(hub, math.inf) < distance[target]}
