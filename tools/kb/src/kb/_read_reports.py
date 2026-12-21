"""Search, gaps, brief, log, and raw commands for `kb.read`."""

import csv
import math
import re
import tomllib
from collections import Counter, defaultdict

from kb import names, refs, repo, spec, store
from kb._read_format import BENCH, STORAGE_BYTES, WORD, headline
from kb.answer import DETAIL, FACTS, IDENTITY, LINKS, Answer
from kb.refs import symbol_ref
from kb.repo import KbError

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
    "MATCH (m:Map {rom: i.key}) OPTIONAL MATCH (m)-[r:AXIS_X|AXIS_Y]->(x:Axis {rom: i.key}) "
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
CENSUS_SLOTS = {"AXIS_X": "x", "AXIS_Y": "y"}
NOTE_CITATION = re.compile(r"\[\[(?P<ref>[^\[\]]+)\]\]")


# kb find ---------------------------------------------------------------------------------------


def _trigrams(text):
    return {text[index : index + 3] for index in range(len(text) - 2)}


def find(graph, words, limit=15, root=repo.ROOT):
    query = [word for word in WORD.findall(" ".join(words).lower())]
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
    docs = []
    for row in rows:
        fields = [
            row["name"] or "",
            " ".join(row["former"] or ()),
            row["title"] or "",
            row["summary"] or "",
        ]
        home = next((symbol for symbol in row["symbols"] if symbol["layout"] == row["home"]), None)
        text = [field.lower() for field in fields]
        docs.append(
            {
                "key": row["key"],
                "fields": text,
                "row": row,
                "home": home,
                "tokens": [
                    WORD.findall(field.replace("_", " ").replace("-", " ")) for field in text
                ],
            }
        )
    grams = [_trigrams(word) for word in query]
    phrase = " ".join(query)
    ident = "_".join(query)

    def has(doc, word):
        return any(token.startswith(word) for tokens in doc["tokens"] for token in tokens)

    frequency = {word: sum(1 for doc in docs if has(doc, word)) for word in query}
    idf = {word: math.log((len(docs) + 1) / (frequency[word] + 1)) + 1 for word in query}
    total = sum(idf.values())
    ranked = []
    for doc in docs:
        blob = " ".join(doc["fields"])
        if not any(gram <= _trigrams(blob) or len(word) < 3 for word, gram in zip(query, grams)):
            continue
        matched = [word for word in query if has(doc, word)]
        if not matched:
            continue
        name, former, title, summary = doc["fields"]
        names = [name] + former.split()
        if ident in names or phrase == title:
            tier = 0
        elif any(item.startswith(ident) for item in names) or title.startswith(phrase):
            tier = 1
        elif any(ident in item for item in names) or phrase in title or phrase in summary:
            tier = 2
        else:
            tier = 3
        score = (sum(idf[word] for word in matched) / total) ** 2
        field_counts = [
            sum(any(token.startswith(word) for token in tokens) for word in matched)
            for tokens in doc["tokens"]
        ]
        field = max(range(len(field_counts)), key=field_counts.__getitem__)
        ranked.append((tier, -score, (-field_counts[field], field), doc["key"], score, doc))
    ranked.sort(key=lambda item: item[:4])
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
    lines, data = [], []
    for tier, _, (_, field), key, score, doc in ranked[:limit]:
        row = doc["row"]
        ref = symbol_ref(doc["home"]) if doc["home"] else key
        lines.append(f"  {ref}  {headline(row, 72)}")
        data.append(
            {
                "ref": ref,
                "entity" if row["designed"] else "meaning": key,
                "tier": ("exact", "prefix", "substring", "words")[tier],
                "score": round(score, 4),
                "field": ("name", "former", "title", "summary")[field],
            }
        )
    answer.section(None, FACTS, lines)
    answer.data = {"query": query, "results": data, "total": len(ranked)}
    return answer


# kb gaps ----------------------------------------------------------------------------------------


def gap_rows(graph, feature=None, layout=None):
    """[{feature, layout, field, meaning, status, current}] of the required
    meanings unavailable on a layout: those a feature requires directly or
    through the `requires` of its target on the layout without a symbol
    there, the source meanings of its fields by the rule of
    `matrix.unavailable`, and without `feature`, those a symbol on another
    layout of the family requires. A field source that the target lists as
    `unsupported` has the status `unsupported` with the note of the entry; a
    field whose role a symbol of the target fills is available. `current` is
    the L0 digest of the layout, which a stale search does not match."""
    rows = graph.run(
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
    rows = [row for row in map(_target_gap, rows) if row is not None]
    if feature is None:
        listed = {(row["meaning"], row["layout"]) for row in rows}
        rows += [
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
        ]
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


def _target_gap(row):
    """A required row of a target as `matrix.unavailable` judges its field:
    an `unsupported` entry of the target first, then a role that a symbol of
    the target fills; None for an available field."""
    row = dict(row)
    notes, filled = row.pop("unsupported", None) or [], row.pop("filled", False)
    if notes:
        return {**row, "status": {"state": "unsupported", "note": notes[0]}}
    return None if filled else row


def gap_detail(row):
    """The note of an `unsupported` field, the search of an `unresolved`
    status, or the first evidence of an `absent` one; a status without either
    names its evidence kinds."""
    status = row["status"] or {}
    if status.get("state") == "unsupported":
        return status.get("note") or ""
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
    return " ".join(sorted({item.get("kind", "?") for item in evidence}))


def gap_summary(rows):
    """Totals of the same required binding rows that `kb gaps` lists."""

    def counts(key):
        return dict(sorted(Counter(row[key] for row in rows).items()))

    states = Counter((row["status"] or {}).get("state", "unknown") for row in rows)
    return {
        "total": len(rows),
        "features": counts("feature"),
        "layouts": counts("layout"),
        "states": {
            state: states[state]
            for state in GAP_STATES + tuple(sorted(set(states) - set(GAP_STATES)))
        },
    }


def gap_priorities(graph, rows, limit=5):
    """Missing bindings ranked by affected features, fields, then link degree.
    Family-only requirements follow requirements of project features."""
    bindings = {}
    for row in rows:
        key = row["meaning"], row["layout"]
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


def gaps(graph, feature=None, layout=None, root=repo.ROOT):
    if feature is not None and not graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature', slug: $feature}) RETURN f.key AS key", feature=feature
    ):
        raise KbError(f"no feature {feature}; kb find {feature} lists near names", code=5)
    if layout is not None and layout not in repo.layouts(root):
        raise KbError(f"no layout {layout}", code=2)
    rows = gap_rows(graph, feature, layout)
    subject = " ".join(filter(None, (feature, f"on {layout}" if layout else None)))
    features = sorted({row["feature"] for row in rows})
    layouts = sorted({row["layout"] for row in rows})
    head = f"{len(rows)} required meanings unavailable"
    if not layout and rows:
        head += f" on {len(layouts)} layouts"
    if not feature and len(features) > 1:
        counts = defaultdict(int)
        for row in rows:
            counts[row["feature"]] += 1
        head += " (" + ", ".join(f"{name} {counts[name]}" for name in features) + ")"
    answer = Answer("kb gaps --feature <feature> --layout <layout>")
    answer.section(None, IDENTITY, [f"{subject}: {head}" if subject else head])
    groups = defaultdict(list)
    for row in rows:
        state = (row["status"] or {}).get("state", "unknown")
        columns = [
            f"{row['layout']:<6}" if not layout else None,
            row["feature"] if not feature and len(features) > 1 else None,
            row["field"],
            row["meaning"],
            gap_detail(row),
        ]
        groups[state].append("  " + "  ".join(part for part in columns if part))
    for state in GAP_STATES + tuple(sorted(set(groups) - set(GAP_STATES))):
        if groups.get(state):
            answer.section(f"{state}: {len(groups[state])}", FACTS, groups[state])
    answer.data = {
        "gaps": [{**row, "state": (row["status"] or {}).get("state", "unknown")} for row in rows],
        "gap_summary": gap_summary(rows),
    }
    return answer


def note_texts(*values):
    """The note strings of note values, each a string, a list, or None."""
    found = []
    for value in values:
        if isinstance(value, str):
            found.append(value)
        elif value:
            found.extend(note for note in value if isinstance(note, str))
    return found


def census_axis_reason(notes, within):
    """The first note that cites a meaning of `within`, or None."""
    for note in notes:
        for citation in NOTE_CITATION.finditer(note):
            ref = citation.group("ref").strip()
            if any(ref == table or ref.startswith(table + "/") for table in within):
                return note
    return None


def census_axes(graph, layout=None, root=repo.ROOT):
    """The census axes of tables with a symbol that hold no symbol, by layout.
    An axis inside the census data of another table symbol names that table and
    the note of the table that cites it."""
    if layout is not None and layout not in repo.layouts(root):
        raise KbError(f"no layout {layout}", code=2)
    tables = defaultdict(list)
    for row in graph.run(CENSUS_TABLES, layout=layout):
        tables[row["location"]].append((row["table"], note_texts(row["notes"], row["note"])))
    held = {row["location"] for row in graph.run(HELD_LOCATIONS, layout=layout)}
    extents, edges = defaultdict(set), set()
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
    rows = []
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
    inside = [row for row in rows if row["within"]]
    head = f"{len(rows)} census axes of tables with a symbol hold no symbol"
    if layout:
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
        lines = []
        for row in chosen:
            columns = [
                f"{row['layout']:<6}" if not layout else None,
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
            lines.append("  " + "  ".join(str(part) for part in columns if part))
        answer.section(f"{title}: {len(chosen)}", level, lines)
    answer.data = {"census_axes": rows}
    return answer


# kb brief ---------------------------------------------------------------------------------------


def bench(root=repo.ROOT):
    return tomllib.loads((root / BENCH).read_text(encoding="utf-8"))


def brief(graph, root=repo.ROOT):
    from kb import graph as kbgraph

    answer = Answer("kb brief --budget <tokens>")
    meta = kbgraph.meta(graph) or {}
    data = {"meta": meta}
    answer.section(
        None,
        IDENTITY,
        [
            f"graph {graph.uri}: fingerprint {str(meta.get('fingerprint', '?'))[:16]}, commit "
            f"{str(meta.get('commit', '?'))[:10]}{' dirty' if meta.get('dirty') else ''}, loaded "
            f"{meta.get('loaded_at', '?')}, compiler {meta.get('compiler', '?')}, schema "
            f"{meta.get('schema', '?')}"
        ],
    )
    functions = {
        row["layout"]: row["n"]
        for row in graph.run("MATCH (f:Kb:Function) RETURN f.layout AS layout, count(f) AS n")
    }
    symbols = defaultdict(dict)
    for row in graph.run(
        "MATCH (s:Kb:Symbol) RETURN s.layout AS layout, s.kind AS kind, count(s) AS n"
    ):
        symbols[row["layout"]][row["kind"]] = row["n"]
    statuses = defaultdict(dict)
    for row in graph.run(
        "MATCH (:Kb:Meaning)-[r:STATUS]->(l:Kb:Layout) "
        "RETURN l.key AS layout, r.state AS state, count(r) AS n"
    ):
        statuses[row["layout"]][row["state"]] = row["n"]
    lines = []
    for layout, info in repo.layouts(root).items():
        kinds = symbols.get(layout, {})
        text = ", ".join(f"{kinds[kind]} {kind}" for kind in sorted(kinds, key=lambda k: -kinds[k]))
        states = ", ".join(f"{count} {state}" for state, count in sorted(statuses[layout].items()))
        fn_col = (
            f"{functions.get(layout, 0):>5} functions" if repo.has_l0(info) else "      non-l0   "
        )
        lines.append(
            f"  {layout:<6} {info.family:<18} {fn_col}  "
            f"{sum(kinds.values()):>5} symbols ({text or 'none'})"
            + (f"  statuses: {states}" if states else "")
        )
    answer.section("layouts", FACTS, lines)
    data["layouts"] = {
        layout: {
            "has_l0": repo.has_l0(info),
            "functions": functions.get(layout, 0),
            "symbols": symbols[layout],
            "statuses": statuses[layout],
        }
        for layout, info in repo.layouts(root).items()
    }
    config = bench(root)
    owners = [
        {"registry": spec.plain(row[0]), "owner": spec.plain(row[2])}
        for row in spec.table(spec.OWNERSHIP, root)
    ]
    answer.section("fact owners", FACTS, [f"  {row['registry']}: {row['owner']}" for row in owners])
    data["owners"] = owners
    research_rows = graph.run(
        "MATCH (c:Kb:Entity {kind: 'chain'})-[:STEP]->(s:Kb:Step) "
        "WHERE s.research IS NOT NULL RETURN c.key AS chain, count(s) AS n ORDER BY chain"
    )
    research_total = sum(row["n"] for row in research_rows)
    answer.section(
        f"unresolved semantic review: {research_total} source-bound steps",
        FACTS,
        [f"  {row['chain']}: {row['n']}" for row in research_rows] or ["  none"],
    )
    data["research"] = {"total": research_total, "chains": research_rows}
    required = gap_rows(graph)
    summary = gap_summary(required)
    priorities = gap_priorities(graph, required)
    unresolved = graph.run(
        "MATCH (m:Kb:Meaning)-[r:STATUS {state: 'unresolved'}]->(l:Kb:Layout) "
        "RETURN m.key AS key, l.key AS layout, r.l0 AS l0, substring(l.l0, 0, 16) AS current"
    )
    stale = [row for row in unresolved if row["l0"] and row["l0"] != row["current"]]
    candidates = graph.run("MATCH (c:Kb:Candidate) RETURN count(c) AS n")[0]["n"]

    def totals(counts):
        return ", ".join(f"{key} {value}" for key, value in counts.items()) or "none"

    head = f"open gaps: {summary['total']} required meanings unavailable"
    if required:
        head += f" on {len(summary['layouts'])} layouts"
    answer.section(
        head,
        FACTS,
        [f"  by {key[:-1]}: {totals(summary[key])}" for key in ("features", "layouts", "states")],
    )
    answer.section(
        "priority gaps: affected features, fields, then link degree",
        LINKS,
        [
            f"  {row['meaning']} on {row['layout']}  {row['state']}  "
            f"features {', '.join(row['features'])}; fields {', '.join(row['fields']) or 'none'}; "
            f"degree {row['degree']}"
            for row in priorities
        ]
        or ["  none"],
    )
    # A new L0 of a layout leaves every search of its statuses stale, so the
    # text counts them per layout and the data lists each one.
    stale_layouts = dict(sorted(Counter(row["layout"] for row in stale).items()))
    answer.section(
        f"stale searches: {len(stale)}; pending candidates: {candidates}",
        LINKS,
        [f"  by layout: {totals(stale_layouts)}", "  kb brief --json lists each search under stale"]
        if stale
        else ["  none"],
    )
    data.update(
        {
            "gaps": [
                {**row, "state": (row["status"] or {}).get("state", "unknown")} for row in required
            ],
            "gap_summary": summary,
            "gap_priorities": priorities,
            "stale": stale,
            "candidates": candidates,
        }
    )
    questions = []
    for item in config["question"]:
        questions.append(
            f"  {item['id']:>2}  {item['command']:<46} {item['budget']:>5}  {item['question']}"
        )
    answer.section("questions: command, budget in tokens", DETAIL, questions)
    data["questions"] = config["question"]
    answer.data = data
    return answer


# kb log and kb raw --------------------------------------------------------------------------------


def log(graph, text, root=repo.ROOT):
    from kb import history

    ref = refs.resolve(graph, text, root=root)
    if ref.kind == "location":
        raise KbError(f"{ref.text} holds no symbol", code=5)
    answer = Answer(f"kb show {ref.text}")
    lines = [ref.text]
    if ref.note:
        lines.append(f"  resolved: {ref.note}")
    meaning = (ref.meaning if ref.kind == "symbol" else ref.node) or {}
    for name in meaning.get("former") or ():
        lines.append(f"  {'former':<15} meaning name {name}")
    members = (
        (
            [ref.node]
            if ref.kind == "symbol"
            else [
                row["s"]
                for row in graph.run(
                    "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s ORDER BY s.layout",
                    key=meaning.get("key"),
                )
            ]
        )
        if ref.kind != "entity"
        else []
    )
    symbols = []
    for node in members:
        former = history.former_references(node, meaning.get("src") or (), root)
        generated = node.get("generated")
        if generated == node.get("name"):
            generated = None
        if former or generated:
            current = symbol_ref(node)
            lines.append(f"  symbol          {current}")
            for previous in former:
                full = refs.FULL.fullmatch(previous)
                lines.append(
                    f"  former          symbol {'reference' if full else 'name'} "
                    f"{previous}" + (f" -> {current}" if full else "")
                )
            if generated:
                lines.append(f"  generated name {generated}")
            symbols.append({"ref": current, "former": former, "generated": generated})
    changes = (
        history.profile_changes(
            graph, meaning["key"], ref.layout if ref.kind == "symbol" else None, root
        )
        if meaning.get("key") and members
        else []
    )
    sources = sorted(
        set(meaning.get("src") or ())
        | set((ref.node.get("src") or ()) if ref.kind == "symbol" else ())
    )
    lines.append(f"  sources: {', '.join(sources)}")
    if len(lines) == 2 + bool(ref.note) and not changes:
        lines.insert(1 + bool(ref.note), "  no rename or redirect recorded")
    answer.section(None, IDENTITY, lines)
    answer.section(
        "recorded profile address corrections",
        FACTS,
        [
            f"  {item['commit'][:7]}  {item['layout']}  {item['table']}.{item['key']}: "
            f"{item['old']} -> {item['new']}  {item['source']}"
            for item in changes
        ],
    )
    answer.data = {
        "ref": ref.text,
        "former": list(meaning.get("former") or ()),
        "symbols": symbols,
        "history": changes,
        "sources": sources,
    }
    return answer


def _stored(path):
    """Whether a source path is an entity file of `kb/`."""
    return path.startswith(f"{store.TREE.as_posix()}/") and path.endswith(".toml")


def raw(graph, text, root=repo.ROOT):
    """The records of an entity: its canonical file under `kb/`, and the rows
    of the registries that state it before their conversion, `kb/names.csv`
    included. A symbol reads with its meaning, whose file holds it."""
    ref = refs.resolve(graph, text, root=root)
    if ref.kind == "location":
        raise KbError(f"{ref.text} holds no symbol", code=5)
    symbol = ref.node if ref.kind == "symbol" else None
    owner = (ref.meaning if ref.kind == "symbol" else ref.node) or {}
    sources = set(owner.get("src") or ())
    rows = {}
    if ref.kind == "entity":
        slug = owner["key"].split("/")[0]
        for path in sorted(sources):
            if not _stored(path):
                rows.update(
                    ((path, number), line)
                    for number, line in _records(root, path, slug, whole=True)
                )
    else:
        members = (
            [symbol]
            if symbol
            else [
                row["s"]
                for row in graph.run(
                    "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s",
                    key=owner["key"],
                )
            ]
        )
        for member in members:
            address = f"{member['address']:08x}"
            member_sources = set(member.get("src") or ())
            sources |= member_sources
            for path in sorted(
                member_sources | set(owner.get("src") or ()) | {names.PATH.as_posix()}
            ):
                if not _stored(path):
                    rows.update(
                        ((path, number), line)
                        for number, line in _records(
                            root, path, address, (member["layout"], member["kind"])
                        )
                    )
    records = [f"  {path}:{number}: {line}" for (path, number), line in sorted(rows.items())]
    files = {
        path: (root / path).read_text(encoding="utf-8")
        for path in sorted(sources)
        if _stored(path) and (root / path).is_file()
    }
    answer = Answer(f"kb raw {ref.text} --budget <tokens>")
    answer.section(None, IDENTITY, [ref.text])
    for path, content in files.items():
        answer.section(f"--- {path}", FACTS, content.rstrip("\n").split("\n"))
    answer.section(
        "--- registry rows" if files else None,
        DETAIL,
        records or ([] if files else ["  no file or registry row states it"]),
    )
    answer.data = {"ref": ref.text, "files": files, "records": records}
    return answer


def _records(root, path, address, key=None, whole=False):
    """(line number, line) of the rows of a registry that state an address, or
    with `whole` a slug as a whole word, after the header of a CSV file; a row
    of `kb/names.csv` states the layout and the kind of `key` too."""
    file = root / path
    if not file.is_file():
        return []
    lines = file.read_text(encoding="utf-8").splitlines()
    out = []
    if path.endswith(".csv"):
        numbered = [
            (number, line) for number, line in enumerate(lines, 1) if not line.startswith("#")
        ]
        for number, line in numbered[1:]:
            row = next(csv.reader([line]), [])
            cells = {cell.lower().removeprefix("0x") for cell in row}
            if address in cells and (path != names.PATH.as_posix() or tuple(row[:2]) == key):
                out.append((number, line))
        return [numbered[0], *out] if out else []
    word = re.compile(rf"(?<![\w-]){re.escape(address)}(?![\w-])")
    return [
        (number, line.strip())
        for number, line in enumerate(lines, 1)
        if (word.search(line.lower()) if whole else address in line.lower())
    ]
