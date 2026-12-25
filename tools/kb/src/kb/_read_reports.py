"""Search and gaps commands for `kb.read`."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from kb import repo
from kb._read_brief import _records, _stored, bench, brief, log, raw
from kb._read_format import STORAGE_BYTES, WORD, headline
from kb.answer import DETAIL, FACTS, IDENTITY, Answer
from kb.refs import symbol_ref
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

__all__ = [
    "CENSUS_MAPS",
    "CENSUS_SLOTS",
    "CENSUS_TABLES",
    "FAMILY",
    "GAP_STATES",
    "HELD_LOCATIONS",
    "NOTE_CITATION",
    "_records",
    "_stored",
    "_target_gap",
    "_trigrams",
    "bench",
    "brief",
    "census_axes",
    "census_axis_reason",
    "find",
    "gap_detail",
    "gap_priorities",
    "gap_rows",
    "gap_summary",
    "gaps",
    "log",
    "note_texts",
    "raw",
]

# The order of the status groups: no search yet, a search without a unique
# result, a mechanism that the layout lacks, and a field source that the
# target of the layout does not support.
GAP_STATES = ("unknown", "unresolved", "absent", "unsupported")
FAMILY = "family"

# The census axes of the census maps that a table symbol holds, where no symbol
# holds the axis. The images of a layout share its addresses. Each read uses an
# index of the census or of the claims, and the join of the three runs here.
CENSUS_MAPS = (
    "MATCH (i:Kb:Image)-[:IN]->(l:Kb:Layout) WHERE $layout IS NULL OR l.key = $layout "
    "MATCH (m:Kb:CensusMap {rom: i.key}) "
    "OPTIONAL MATCH (m)-[r:CENSUS_AXIS_X|CENSUS_AXIS_Y]->(x:Kb:CensusAxis {rom: i.key}) "
    "RETURN DISTINCT l.key AS layout, m.addr AS map, m.width AS width, m.height AS height, "
    "m.storagetype AS storage, type(r) AS relation, x.addr AS axis, x.len AS points, "
    "x.storagetype AS axis_storage"
)
CENSUS_TABLES = (
    "MATCH (t:Kb:Meaning)-[:HAS]->(s:Kb:Symbol {kind: 'tbl'})-[:AT]->(c:Kb:Location) "
    "WHERE $layout IS NULL OR c.layout = $layout "
    "RETURN c.key AS location, t.key AS table, t.note AS notes, s.note AS note"
)
HELD_LOCATIONS = (
    "MATCH (:Kb:Symbol)-[:AT]->(c:Kb:Location) WHERE $layout IS NULL OR c.layout = $layout "
    "RETURN DISTINCT c.key AS location"
)
CENSUS_SLOTS = {"CENSUS_AXIS_X": "x", "CENSUS_AXIS_Y": "y"}
NOTE_CITATION = re.compile(r"\[\[(?P<ref>[^\[\]]+)\]\]")


# kb find ---------------------------------------------------------------------------------------


def _trigrams(text: str) -> set[str]:
    return {text[index : index + 3] for index in range(len(text) - 2)}


def _rank_find_docs(
    docs: list[dict[str, Any]],
    query: list[str],
) -> list[tuple[int, float, tuple[int, int], str, float, dict[str, Any]]]:
    grams = [_trigrams(word) for word in query]
    phrase = " ".join(query)
    ident = "_".join(query)

    def has(doc: Mapping[str, Any], word: str) -> bool:
        return any(token.startswith(word) for tokens in doc["tokens"] for token in tokens)

    frequency = {word: sum(1 for doc in docs if has(doc, word)) for word in query}
    idf = {word: math.log((len(docs) + 1) / (frequency[word] + 1)) + 1 for word in query}
    total = sum(idf.values())
    ranked: list[tuple[int, float, tuple[int, int], str, float, dict[str, Any]]] = []
    for doc in docs:
        blob = " ".join(doc["fields"])
        if not any(
            gram <= _trigrams(blob) or len(word) < 3
            for word, gram in zip(query, grams, strict=True)
        ):
            continue
        matched = [word for word in query if has(doc, word)]
        if not matched:
            continue
        name, former, title, summary = doc["fields"]
        names_list = [name, *former.split()]
        if ident in names_list or phrase == title:
            tier = 0
        elif any(item.startswith(ident) for item in names_list) or title.startswith(phrase):
            tier = 1
        elif any(ident in item for item in names_list) or phrase in title or phrase in summary:
            tier = 2
        else:
            tier = 3
        score = (sum(idf[word] for word in matched) / total) ** 2
        field_counts = [
            sum(any(token.startswith(word) for token in tokens) for word in matched)
            for tokens in doc["tokens"]
        ]
        best_field = max(range(len(field_counts)), key=field_counts.__getitem__)
        ranked.append(
            (tier, -score, (-field_counts[best_field], best_field), doc["key"], score, doc)
        )
    ranked.sort(key=lambda item: item[:4])
    return ranked


def find(
    graph: Any,  # noqa: ANN401
    words: Sequence[str],
    limit: int = 15,
    root: Path = repo.ROOT,
) -> Answer:
    _ = root
    query = list(WORD.findall(" ".join(words).lower()))
    if not query:
        raise KbError("kb find needs at least one word", code=2)
    rows = graph.run(
        "MATCH (m:Kb:Meaning) OPTIONAL MATCH (m)-[:HAS]->(s:Kb:Symbol) "
        "WITH m, collect(s) AS symbols "
        "RETURN m.key AS key, m.name AS name, m.kind AS kind, m.home AS home, m.title AS title, "
        "m.summary AS summary, m.former AS former, symbols, false AS designed "
        "UNION ALL MATCH (e:Kb:Entity) "
        "RETURN e.key AS key, e.slug AS name, e.kind AS kind, null AS home, e.title AS title, "
        "e.summary AS summary, [] AS former, [] AS symbols, true AS designed"
    )
    docs: list[dict[str, Any]] = []
    for row in rows:
        fields = [
            row["name"] or "",
            " ".join(row["former"] or ()),
            row["title"] or "",
            row["summary"] or "",
        ]
        home = next((symbol for symbol in row["symbols"] if symbol["layout"] == row["home"]), None)
        text = [part.lower() for part in fields]
        docs.append(
            {
                "key": row["key"],
                "fields": text,
                "row": row,
                "home": home,
                "tokens": [WORD.findall(part.replace("_", " ").replace("-", " ")) for part in text],
            }
        )
    ranked = _rank_find_docs(docs, query)
    answer = Answer(f"kb find {' '.join(words)} --budget <tokens>")
    head = [
        f"find {' '.join(query)}: {len(ranked)} matches"
        + (f", first {limit}" if len(ranked) > limit else "")
    ]
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0] and ranked[1][4] >= 0.9 * ranked[0][4]:
        close = sum(
            1 for item in ranked if item[0] == ranked[0][0] and item[4] >= 0.9 * ranked[0][4]
        )
        head.append(f"ambiguous: {close} matches score within 10 percent of the first")
    answer.section(None, IDENTITY, head)
    lines: list[str] = []
    data: list[dict[str, Any]] = []
    for tier, _, (_, best_field), key, score, doc in ranked[:limit]:
        row = doc["row"]
        ref = symbol_ref(doc["home"]) if doc["home"] else key
        lines.append(f"  {ref}  {headline(row, 72)}")
        data.append(
            {
                "ref": ref,
                "entity" if row["designed"] else "meaning": key,
                "tier": ("exact", "prefix", "substring", "words")[tier],
                "score": round(score, 4),
                "field": ("name", "former", "title", "summary")[best_field],
            }
        )
    answer.section(None, FACTS, lines)
    answer.data = {"query": query, "results": data, "total": len(ranked)}
    return answer


# kb gaps ----------------------------------------------------------------------------------------


def gap_rows(
    graph: Any,  # noqa: ANN401
    feature: str | None = None,
    layout: str | None = None,
) -> list[dict[str, Any]]:
    """[{feature, layout, field, meaning, status, current}] of the required
    meanings unavailable on a layout: those a feature requires directly or
    through the `requires` of its target on the layout without a symbol
    there, the source meanings of its fields by the rule of
    `matrix.unavailable`, and without `feature`, those a symbol on another
    layout of the family requires. A field source that the target lists as
    `unsupported` has the status `unsupported` with the note of the entry; a
    field whose role a symbol of the target fills is available. `current` is
    the L0 digest of the layout, which a stale search does not match."""
    raw_rows = graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature'})-[q:REQUIRES]->(x) "
        "WHERE ($feature IS NULL OR f.slug = $feature) "
        "MATCH (l:Kb:Layout) "
        "WHERE ($layout IS NULL OR l.key = $layout) "
        "AND (q.layouts IS NULL OR l.key IN q.layouts) "
        "OPTIONAL MATCH (f)-[t:TARGETS]->(l) "
        "WITH f, l, t, x "
        "WHERE t IS NOT NULL OR (f.catalog IS NOT NULL AND l.has_l0 = true) "
        "OPTIONAL MATCH (x)-[:CARRIES]->(c:Kb:Meaning) "
        "WITH f, l, t, x, CASE WHEN x:Meaning THEN x ELSE c END AS m WHERE m IS NOT NULL "
        "OPTIONAL MATCH (m)-[:HAS]->(s:Kb:Symbol) WHERE s.layout = l.key "
        "WITH f, l, t, x, m, s, CASE WHEN x:Meaning OR t IS NULL THEN [] ELSE "
        "[entry IN coalesce(t.unsupported, []) WHERE entry.symbol = m.key | entry.note] "
        "END AS unsupported WHERE s IS NULL OR size(unsupported) > 0 "
        "OPTIONAL MATCH (m)-[r:STATUS]->(l) "
        "RETURN f.slug AS feature, l.key AS layout, "
        "CASE WHEN x:Meaning THEN null ELSE x.key END AS field, m.key AS meaning, "
        "properties(r) AS status, substring(l.l0, 0, 16) AS current, "
        "NOT x:Meaning AND t IS NOT NULL "
        "AND x.slug IN keys(coalesce(t.roles, {})) AS filled, unsupported",
        feature=feature,
        layout=layout,
    )
    rows: list[dict[str, Any]] = [row for row in map(_target_gap, raw_rows) if row is not None]
    if feature is None:
        listed = {(row["meaning"], row["layout"]) for row in rows}
        rows.extend(
            row
            for row in graph.run(
                "MATCH (m:Kb:Meaning)-[r:STATUS {state: 'unknown'}]->(l:Kb:Layout) "
                "WHERE ($layout IS NULL OR l.key = $layout) AND $family IN r.required "
                "RETURN $family AS feature, l.key AS layout, null AS field, m.key AS meaning, "
                "properties(r) AS status, substring(l.l0, 0, 16) AS current",
                layout=layout,
                family=FAMILY,
            )
            if (row["meaning"], row["layout"]) not in listed
        )
    return sorted(
        rows,
        key=lambda row: (
            row["feature"] == FAMILY,
            row["feature"],
            row["layout"],
            row["field"] or "",
            row["meaning"],
        ),
    )


def _target_gap(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """A required row of a target as `matrix.unavailable` judges its field:
    an `unsupported` entry of the target first, then a role that a symbol of
    the target fills; None for an available field."""
    entry = dict(row)
    notes, filled = entry.pop("unsupported", None) or [], entry.pop("filled", False)
    if notes:
        return {**entry, "status": {"state": "unsupported", "note": notes[0]}}
    return None if filled else entry


def gap_detail(row: Mapping[str, Any]) -> str:
    """The note of an `unsupported` field, the search of an `unresolved`
    status, or the first evidence of an `absent` one; a status without either
    names its evidence kinds."""
    status = row["status"] or {}
    if status.get("state") == "unsupported":
        return str(status.get("note") or "")
    if status.get("method"):
        parts = [status["method"], status.get("target")]
        if status.get("count") is not None:
            parts.append(f"count {status['count']}")
        if status.get("candidate"):
            parts.append(f"candidate {status['candidate']}")
        if status.get("l0") and row.get("current") and status["l0"] != row["current"]:
            parts.append("stale")
        return "  ".join(str(part) for part in parts if part not in (None, ""))
    evidence = status.get("evidence") or ()
    typed = [item for item in evidence if item.get("kind") != "registry"]
    if typed:
        item = typed[0]
        return "  ".join(
            str(part) for part in (item["kind"], item.get("at") or item.get("to")) if part
        )
    return " ".join(sorted({str(item.get("kind", "?")) for item in evidence}))


def gap_summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Totals of the same required binding rows that `kb gaps` lists."""

    def counts(key: str) -> dict[str, int]:
        return dict(sorted(Counter(row[key] for row in rows).items()))

    states = Counter((row["status"] or {}).get("state", "unknown") for row in rows)
    return {
        "total": len(rows),
        "features": counts("feature"),
        "layouts": counts("layout"),
        "states": {
            state: states[state] for state in (*GAP_STATES, *sorted(set(states) - set(GAP_STATES)))
        },
    }


def gap_priorities(
    graph: Any,  # noqa: ANN401
    rows: Sequence[Mapping[str, Any]],
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Missing bindings ranked by affected features, fields, then link degree.
    Family-only requirements follow requirements of project features."""
    bindings: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["meaning"]), str(row["layout"]))
        item = bindings.setdefault(
            key,
            {
                "meaning": row["meaning"],
                "layout": row["layout"],
                "state": (row["status"] or {}).get("state", "unknown"),
                "features": set(),
                "fields": set(),
            },
        )
        item["features"].add(row["feature"])
        if row["field"]:
            item["fields"].add(row["field"])
    if not bindings:
        return []
    degrees = {
        row["key"]: row["degree"]
        for row in graph.run(
            "MATCH (m:Kb:Meaning) WHERE m.key IN $keys OPTIONAL MATCH (m)-[r]-(:Kb:Meaning) "
            "RETURN m.key AS key, count(r) AS degree",
            keys=sorted({key[0] for key in bindings}),
        )
    }
    ranked = sorted(
        bindings.values(),
        key=lambda item: (
            -len(item["features"] - {FAMILY}),
            -len(item["fields"]),
            -degrees.get(item["meaning"], 0),
            item["layout"],
            item["meaning"],
        ),
    )
    return [
        {
            **item,
            "features": sorted(item["features"]),
            "fields": sorted(item["fields"]),
            "degree": degrees.get(item["meaning"], 0),
        }
        for item in ranked[:limit]
    ]


def gaps(
    graph: Any,  # noqa: ANN401
    feature: str | None = None,
    layout: str | None = None,
    root: Path = repo.ROOT,
) -> Answer:
    if feature is not None and not graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature', slug: $feature}) RETURN f.key AS key", feature=feature
    ):
        raise KbError(f"no feature {feature}; kb find {feature} lists near names", code=5)
    if layout is not None and layout not in repo.layouts(root):
        raise KbError(f"no layout {layout}", code=2)
    rows = gap_rows(graph, feature, layout)
    subject = " ".join(filter(None, (feature, f"on {layout}" if layout is not None else None)))
    features = sorted({row["feature"] for row in rows})
    layouts = sorted({row["layout"] for row in rows})
    head = f"{len(rows)} required meanings unavailable"
    if layout is None and rows:
        head += f" on {len(layouts)} layouts"
    if feature is None and len(features) > 1:
        counts: dict[str, int] = defaultdict(int)
        for row in rows:
            counts[row["feature"]] += 1
        head += " (" + ", ".join(f"{name} {counts[name]}" for name in features) + ")"
    answer = Answer("kb gaps --feature <feature> --layout <layout>")
    answer.section(None, IDENTITY, [f"{subject}: {head}" if subject else head])
    groups: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        state = (row["status"] or {}).get("state", "unknown")
        columns = [
            f"{row['layout']:<6}" if layout is None else None,
            row["feature"] if feature is None and len(features) > 1 else None,
            row["field"],
            row["meaning"],
            gap_detail(row),
        ]
        groups[state].append(
            "  " + "  ".join(str(part) for part in columns if part is not None and part)
        )
    for state in (*GAP_STATES, *sorted(set(groups) - set(GAP_STATES))):
        state_lines = groups.get(state)
        if state_lines is not None and state_lines:
            answer.section(f"{state}: {len(state_lines)}", FACTS, state_lines)
    answer.data = {
        "gaps": [{**row, "state": (row["status"] or {}).get("state", "unknown")} for row in rows],
        "gap_summary": gap_summary(rows),
    }
    return answer


def note_texts(*values: object) -> list[str]:
    """The note strings of note values, each a string, a list, or None."""
    found: list[str] = []
    for value in values:
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, (list, tuple)):
            found.extend(note for note in value if isinstance(note, str))
    return found


def census_axis_reason(notes: Iterable[str], within: Iterable[str]) -> str | None:
    """The first note that cites a meaning of `within`, or None."""
    within_list = list(within)
    for note in notes:
        for citation in NOTE_CITATION.finditer(note):
            ref = str(citation.group("ref")).strip()
            if any(ref == table or ref.startswith(table + "/") for table in within_list):
                return note
    return None


def _census_axis_rows(graph: Any, layout: str | None) -> list[dict[str, Any]]:  # noqa: ANN401
    tables: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for row in graph.run(CENSUS_TABLES, layout=layout):
        tables[row["location"]].append((row["table"], note_texts(row["notes"], row["note"])))
    held = {row["location"] for row in graph.run(HELD_LOCATIONS, layout=layout)}
    extents: dict[str, set[tuple[int, int, str]]] = defaultdict(set)
    edges: set[tuple[str, str, str, Any, Any, str]] = set()
    for row in graph.run(CENSUS_MAPS, layout=layout):
        location = f"{row['layout']}:{row['map']}"
        if location not in tables:
            continue
        start = int(row["map"], 16)
        size = (row["width"] or 1) * (row["height"] or 1) * STORAGE_BYTES.get(row["storage"], 1)
        extents[row["layout"]].add((start, start + size, location))
        if row["axis"] and f"{row['layout']}:{row['axis']}" not in held:
            edges.add(
                (
                    row["layout"],
                    row["axis"],
                    row["relation"],
                    row["points"],
                    row["axis_storage"],
                    row["map"],
                )
            )
    rows: list[dict[str, Any]] = []
    for place, axis, relation, points, storage, address in sorted(edges):
        location, value = f"{place}:{address}", int(axis, 16)
        containing = {
            other
            for start, end, other in extents[place]
            if start <= value < end and other != location
        }
        for table, notes in tables[location]:
            within = sorted({name for other in containing for name, _ in tables[other]} - {table})
            rows.append(
                {
                    "layout": place,
                    "axis": axis,
                    "slot": CENSUS_SLOTS[relation],
                    "points": points,
                    "storage": storage,
                    "map": address,
                    "table": table,
                    "within": within,
                    "reason": census_axis_reason(notes, within),
                }
            )
    rows.sort(
        key=lambda row: (not row["within"], row["layout"], row["axis"], row["slot"], row["table"])
    )
    return rows


def census_axes(
    graph: Any,  # noqa: ANN401
    layout: str | None = None,
    root: Path = repo.ROOT,
) -> Answer:
    """The census axes of tables with a symbol that hold no symbol, by layout.
    An axis inside the census data of another table symbol names that table and
    the note of the table that cites it."""
    if layout is not None and layout not in repo.layouts(root):
        raise KbError(f"no layout {layout}", code=2)
    rows = _census_axis_rows(graph, layout)
    inside = [row for row in rows if row["within"]]
    head = f"{len(rows)} census axes of tables with a symbol hold no symbol"
    if layout is not None and layout:
        head = f"on {layout}: {head}"
    elif rows:
        head += f" on {len({row['layout'] for row in rows})} layouts"
    if rows:
        head += f" ({len(inside)} inside another table)"
    answer = Answer("kb gaps --census-axes --layout <layout>")
    answer.section(None, IDENTITY, [head])
    for title, chosen, level in (
        ("inside another table", inside, FACTS),
        ("outside other tables", rows[len(inside) :], DETAIL),
    ):
        lines: list[str] = []
        for row in chosen:
            columns = [
                f"{row['layout']:<6}" if layout is None else None,
                row["axis"],
                row["slot"],
                f"{row['points']} {row['storage']}",
                row["table"],
            ]
            if row["within"]:
                columns += [
                    f"in {', '.join(row['within'])}",
                    row["reason"] or "no note of the table cites it",
                ]
            lines.append(
                "  " + "  ".join(str(part) for part in columns if part is not None and part)
            )
        answer.section(f"{title}: {len(chosen)}", level, lines)
    answer.data = {"census_axes": rows}
    return answer
