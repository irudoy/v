"""`kb path` shortest-path search and hub formatting helpers for `kb.read`."""

from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

from kb import refs, repo
from kb._read_format import PATH_CANDIDATES
from kb.answer import DETAIL, FACTS, IDENTITY, LINKS, Answer
from kb.refs import symbol_ref
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from kb._read_graph import LinkGraph

StepEdge = tuple[str, str, str, bool | None]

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


def _search_paths(
    links: LinkGraph,
    start: str,
    goal: str,
    opened: set[str],
    limit: int,
) -> tuple[
    tuple[str, tuple[str, str], list[list[StepEdge]]] | None,
    set[str],
    tuple[str, list[StepEdge]] | None,
]:
    found: tuple[str, tuple[str, str], list[list[StepEdge]]] | None = None
    hubs: set[str] = set()
    through: tuple[str, list[StepEdge]] | None = None
    for label, reverse, undirected in SEARCHES:
        edges = _edges(links, PATH_CATEGORIES, undirected=undirected)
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
    return found, hubs, through


def path(  # noqa: PLR0913, PLR0917
    graph: Any,  # noqa: ANN401
    first: str,
    second: str,
    layout: str | None = None,
    expand: Iterable[str] = (),
    limit: int = 3,
    root: Path = repo.ROOT,
    *,
    include_flags: bool = False,
) -> Answer:
    from kb._read_graph import LinkGraph, _expanded, _start  # noqa: PLC0415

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
    found, hubs, through = _search_paths(links, start, goal, opened, limit)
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


def _hub_cost(links: LinkGraph, steps: Sequence[StepEdge], opened: set[str]) -> tuple[int, int]:
    """Order of the paths through hubs: fewer hubs, then lower degrees."""
    hubs = _hubs_on(links, steps, opened)
    return len(hubs), sum(links.degree[key] for key in hubs)


def _hubs_on(links: LinkGraph, steps: Sequence[StepEdge], opened: set[str]) -> list[str]:
    """The hubs that a path passes through, in path order."""
    inner = [parent for parent, _, _, _ in steps[1:]]
    return [key for key in inner if links.hub(key) and key not in opened]


def _through_hubs(
    links: LinkGraph,
    through: tuple[str, list[StepEdge]] | None,
    opened: set[str],
) -> list[str]:
    if through is None:
        return []
    label, steps = through
    hubs = _hubs_on(links, steps, opened)
    options = " ".join(f"--expand {links.ref(key)}" for key in hubs)
    return [
        (
            f"  {len(steps)} links, {label}, through "
            + ", ".join(f"{links.ref(key)} (degree {links.degree[key]})" for key in hubs)
        ),
        f"  {options} shows it",
    ]


def _through_data(
    links: LinkGraph,
    through: tuple[str, list[StepEdge]] | None,
    opened: set[str],
) -> dict[str, Any] | None:
    if through is None:
        return None
    label, steps = through
    return {
        "search": label,
        "links": len(steps),
        "hubs": [links.ref(key) for key in _hubs_on(links, steps, opened)],
    }


def _hub_lines(links: LinkGraph, hubs: Mapping[str, Any], limit: int = 5) -> list[str]:
    ordered = sorted(hubs, key=lambda key: (-links.degree[key], key))
    lines: list[str] = []
    for key in ordered[:limit]:
        reason = links.hub_reason(key)
        tag = f"  [{reason}]" if reason is not None and reason else ""
        lines.append(
            f"  {links.ref(key)}  degree {links.degree[key]}{tag}  (--expand {links.ref(key)})"
        )
    if len(ordered) > limit:
        lines.append(f"  +{len(ordered) - limit} more hubs")
    return lines


def _edges(
    links: LinkGraph,
    categories: Iterable[str],
    undirected: bool,  # noqa: FBT001
) -> dict[str, list[StepEdge]]:
    """Adjacency of the categories: key -> [(other, category, fact, verified)]."""
    edges: dict[str, list[StepEdge]] = defaultdict(list)
    for category in categories:
        for parent, children in links.edges[category].items():
            for child, _, fact, verified in children:
                edges[parent].append((child, category, fact, verified))
                if undirected:
                    edges[child].append((parent, category, fact, verified))
    return edges


def _shortest(  # noqa: C901, PLR0913, PLR0917
    links: LinkGraph,
    edges: Mapping[str, list[StepEdge]],
    source: str,
    target: str,
    opened: set[str] | None,
    limit: int,
) -> tuple[list[list[StepEdge]], set[str]]:
    """Up to `limit` shortest paths from source to target as lists of
    (parent, category, fact, verified) edges, those with more value links
    first. Hubs other than the source and the keys of `opened` are not
    expanded; `opened=None` expands every hub. Returns the paths and the hubs
    met closer to the source than the target."""
    distance: dict[str, int] = {source: 0}
    parents: dict[str, list[StepEdge]] = defaultdict(list)
    hubs: set[str] = set()
    queue: deque[str] = deque([source])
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
    found: list[list[StepEdge]] = []

    def walk(key: str, tail: list[StepEdge]) -> None:
        if len(found) >= PATH_CANDIDATES:
            return
        if key == source:
            found.append(list(reversed(tail)))
            return
        for parent, category, fact, verified in parents[key]:
            walk(parent, [*tail, (parent, category, fact, verified)])

    walk(target, [])
    found.sort(
        key=lambda steps: (
            sum(category != "value" for _, category, _, _ in steps),
            [fact for _, _, fact, _ in steps],
        )
    )
    return found[:limit], {hub for hub in hubs if distance.get(hub, math.inf) < distance[target]}


def _feature_points(
    graph: Any,  # noqa: ANN401
    node: Mapping[str, Any],
    layouts: list[str],
) -> list[str]:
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
    lines: list[str] = []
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
        parts = [str(target.get("status")), *spans]
        if not entries:
            parts.append("no hook")
        lines.append(f"  {layout:<6} " + "; ".join(parts))
        for key, entry in entries:
            symbol = sites.get((entry["hook"], layout))
            lines.append(
                f"  {layout:<6} {key} at "
                + (symbol_ref(symbol) if symbol else f"{entry['hook']}, which has no symbol")
                + (f"  replacement {entry['replacement']}" if entry.get("replacement") else "")
            )
    return lines
