"""The read commands of `kb` (tools/kb/SPEC.md, section 12.2).

Each command resolves its references against the graph of the working tree and
returns an `Answer`. The command line prints the answer within its budget, and
`--json` prints `Answer.data`. Elements that are not claims carry their
producer: `[l0]`, `[derived]`, or `[candidate]`.
"""

from collections import defaultdict

from kb import carriers, l0_store, l0graph, names, project, refs, repo, spec, store, targets  # noqa: F401
from kb._read_format import (  # noqa: F401
    BACKWARD,
    BENCH,
    EVIDENCE_KEYS,
    FACT_KEYS,
    FORWARD,
    HUB_PERCENTILE,
    LINK_TYPES,
    LOAD_MODES,
    MODE_NAMES,
    PATH_CANDIDATES,
    SENTENCE,
    SHAPE_KEYS,
    STORAGE_BYTES,
    STORE_MODES,
    SYMBOL_KEYS,
    SYMMETRIC_ROLES,
    TO_DEPENDS,
    TO_DEPENDS_ROLES,
    WORD,
    access_line,
    access_summary,
    accessors,
    allocations_at,
    bits_text,
    callers,
    containing_datum,
    depends_phrase,
    evidence_line,
    evidence_lines,
    field,
    function_facts,
    function_ref,
    headline,
    hexes,
    identity_line,
    instructions_at,
    link_lines,
    literal_references_to,
    location_node,
    meaning_line,
    meaning_links,
    merged,
    neighbours,
    node_ref,
    phrase,
    references_to,
    shape,
    symbol_keys_text,
    symbol_links,
    symbol_names,
    symbols_at,
)
from kb._read_graph import (  # noqa: F401
    PATH_CATEGORIES,
    SEARCHES,
    LinkGraph,
    _absence,
    _allocation_points,
    _counted,
    _edges,
    _entity_impact,
    _expanded,
    _feature_points,
    _field_points,
    _hub_cost,
    _hub_lines,
    _hubs_on,
    _insertion_points,
    _meaning_keys,
    _members,
    _percentile,
    _requirement_data,
    _requirement_lines,
    _shortest,
    _start,
    _statuses,
    _through_data,
    _through_hubs,
    dependents,
    impact,
    path,
)
from kb._read_reports import (  # noqa: F401
    CENSUS_MAPS,
    CENSUS_SLOTS,
    CENSUS_TABLES,
    FAMILY,
    GAP_STATES,
    HELD_LOCATIONS,
    NOTE_CITATION,
    _records,
    _stored,
    _target_gap,
    _trigrams,
    bench,
    brief,
    census_axes,
    census_axis_reason,
    find,
    gap_detail,
    gap_priorities,
    gap_rows,
    gap_summary,
    gaps,
    log,
    note_texts,
    raw,
)
from kb.answer import DETAIL, EVIDENCE, FACTS, IDENTITY, LINKS, Answer
from kb.refs import location_ref, symbol_ref
from kb.repo import KbError


# kb at -----------------------------------------------------------------------------------


def _location_of(graph, ref, root):
    if ref.kind == "meaning":
        home = ref.node.get("home")
        found = refs.resolve(graph, f"{ref.node['key']}/{home}", root=root) if home else None
        if found is None or found.kind != "symbol":
            raise KbError(f"{ref.text} has no symbol to locate", code=5)
        return found.layout, found.address
    if ref.kind == "entity":
        raise KbError(f"{ref.text} is a designed entity without an address", code=2)
    return ref.layout, ref.address


def at(graph, text, layout=None, root=repo.ROOT, *, literal=False):
    found = refs.resolve(graph, text, layout, root, many=True)
    first = found[0] if isinstance(found, list) else found
    layout, address = _location_of(graph, first, root)
    loc = location_ref(layout, address)
    answer = Answer(f"kb show {loc}")
    at_symbols = symbols_at(graph, layout, address)
    space = _space(layout, address, root)
    data = {"location": loc, "space": space, "symbols": [], "l0": {}}
    if first.note:
        answer.section(None, IDENTITY, [f"note: {first.note}"])
    for symbol, meaning in at_symbols:
        keys = merged(symbol, meaning)
        lines = [identity_line(symbol, meaning)]
        if headline(keys):
            lines.append(field("title" if keys.get("title") else "summary", headline(keys)))
        answer.section(None, IDENTITY, lines)
        facts = [
            field(key, keys[key])
            for key in ("unit", "scale", "scale_level")
            if keys.get(key) not in (None, "")
        ]
        answer.section(None, FACTS, facts)
        rows = symbol_links(graph, symbol["key"])
        answer.section(None, LINKS, link_lines(rows, lambda row: node_ref(row["other"]), 3))
        data["symbols"].append(
            {
                "ref": symbol_ref(symbol),
                "keys": keys,
                "links": [
                    {
                        "dir": row["dir"],
                        "type": row["type"].lower(),
                        "verified": row["verified"],
                        "other": node_ref(row["other"]),
                    }
                    for row in rows
                ],
            }
        )
    if not at_symbols:
        answer.section(None, IDENTITY, [f"{loc}  {space or 'outside the MCU'}  no symbol"])
        allocated = allocations_at(graph, layout, address)
        data["allocations"] = [
            {"ref": ref, "address": f"{start:08x}", "width": width}
            for ref, start, width in allocated
        ]
        answer.section(
            None,
            FACTS,
            [
                f"  allocation {ref}  {width} byte{'s' * (width != 1)} at {start:08x}"
                + (f" (offset {address - start})" if address != start else "")
                for ref, start, width in allocated
            ],
        )
        answer.section(None, FACTS, _containing(graph, layout, address, space, root, data))
    l0 = []
    if space in ("ram", "io") or location_node(graph, layout, address):
        entries = accessors(graph, layout, address, root=root)
        data["l0"]["accessors"] = [_access_data(entry) for entry in entries]
        l0.append(
            f"  [l0] {access_summary(entries)}"
            + (f" (kb show {loc} lists them)" if entries else "")
        )
        answer.section(None, LINKS, l0)
        answer.section(None, DETAIL, [access_line(entry) for entry in entries[:6]])
    facts = function_facts(graph, layout, address)
    if facts:
        node = facts["f"]
        data["l0"]["function"] = {
            **node,
            "callers": facts["callers"],
            "callees": facts["callees"],
            "locations": facts["locations"],
        }
        answer.section(
            None,
            LINKS,
            [
                f"  [l0] function entry: {node.get('size')} bytes, {node.get('instructions')} "
                f"instructions, {facts['callers']} callers, {facts['callees']} callees, "
                f"{facts['locations']} locations"
            ],
        )
    if literal:
        matches = literal_references_to(layout, address, root)
        data["l0"]["literal"] = {
            "value_hex": f"{address:08x}",
            "width": 4,
            "classification": "unclassified",
            "matches": matches,
        }
        answer.section(
            None,
            FACTS,
            [
                f"  [l0] literal value {address:#010x}: {len(matches)} exported 32-bit read matches",
                "  value use is unclassified; zero matches do not establish absence of runtime access",
            ],
        )
        answer.section(
            None,
            DETAIL,
            [
                f"  function {location_ref(layout, item['function'])} "
                f"site {item['site']:08x} pool {item['pool']:08x} ordinal {item['ordinal']} "
                f"{item['mnemonic']} width {item['width']} raw {item['value_hex']} "
                f"ref_type {item['ref_type']}"
                for item in matches
            ],
        )
    answer.data = data
    return answer


def _space(layout, address, root):
    spaces = _spaces(root)[repo.layout(layout, root).mcu]
    for name in ("rom", "ram", "io"):
        start, end = spaces[name]
        if start <= address < end:
            return name
    return None


def _spaces(root):
    from kb import compile

    return compile.spaces(repo.config(root))


def _containing(graph, layout, address, space, root, data):
    lines = []
    if space == "rom":
        for entry, ordinal, instruction in instructions_at(layout, address, root):
            owner = symbols_at(graph, layout, entry)
            name = symbol_ref(owner[0][0]) if owner else f"{location_ref(layout, entry)} [l0]"
            lines.append(f"  in {name}  instruction {ordinal}: {instruction}")
            data.setdefault("in", []).append(
                {
                    "function": location_ref(layout, entry),
                    "ordinal": ordinal,
                    "instruction": instruction,
                }
            )
        datum = containing_datum(graph, layout, address)
        if datum:
            symbol, _, offset = datum
            lines.append(f"  inside {symbol_ref(symbol)} at offset {offset}")
            data["inside"] = {"ref": symbol_ref(symbol), "offset": offset}
        for item in references_to(layout, address, root):
            if item["type"] in ("unconditional_call", "computed_call"):
                continue
            owner = symbols_at(graph, layout, item["function"])
            name = (
                symbol_ref(owner[0][0])
                if owner
                else f"{location_ref(layout, item['function'])} [l0]"
            )
            value = f" value {item['value']}" if item["value"] else ""
            lines.append(
                f"  [l0] {item['type']} by {name} at {item['site']:08x} ({item['mnemonic']}{value})"
            )
            data.setdefault("references", []).append(item)
    for symbol in neighbours(graph, layout, address):
        delta = symbol["address"] - address
        lines.append(f"  nearest {symbol_ref(symbol)} ({delta:+d})")
    return lines


def _access_data(entry):
    return {
        "function": entry["function"],
        "symbol": symbol_ref(entry["symbol"]) if entry.get("symbol") else None,
        "producers": sorted(entry["producers"]),
        "modes": sorted(entry["modes"]),
        "sites": {f"{site:08x}": sorted(modes) for site, modes in sorted(entry["sites"].items())},
    }


# kb show ----------------------------------------------------------------------------------


def analogs_of(graph, meaning):
    """Hints in either direction; they are not dataflow or homology edges."""
    rows = graph.run(
        "MATCH (:Kb:Meaning {key: $key})-[r:ANALOG]-(m:Kb:Meaning) "
        "RETURN m.key AS to, m.name AS name, r.note AS note ORDER BY to, note",
        key=meaning["key"],
    )
    return [dict(item) for item in {tuple(sorted(row.items())): row for row in rows}.values()]


def show(graph, text, layout=None, root=repo.ROOT):
    ref = refs.resolve(graph, text, layout, root)
    if ref.kind == "location":
        return _show_location(graph, ref, root)
    if ref.kind == "entity":
        return _show_entity(graph, ref)
    meaning = ref.meaning if ref.kind == "symbol" else ref.node
    answer = Answer(
        f"kb show {ref.text} --layout <layout>" if ref.kind == "meaning" else f"kb raw {ref.text}"
    )
    data = {"ref": ref.text, "meaning": meaning, "symbols": [], "statuses": [], "links": []}
    head = []
    if ref.note:
        head.append(f"note: {ref.note}")
    if ref.kind == "symbol":
        head.append(identity_line(ref.node, meaning))
        head.append(field("meaning", meaning_line(meaning)))
    else:
        head.append(meaning_line(meaning))
        if shape(meaning):
            head.append(field("shape", shape(meaning)))
    keys = merged(ref.node if ref.kind == "symbol" else None, meaning)
    if keys.get("title"):
        head.append(field("title", keys["title"]))
    answer.section(None, IDENTITY, head)
    facts = [field(key, keys[key]) for key in FACT_KEYS if keys.get(key) not in (None, "")]
    if keys.get("bit"):
        facts.append(field("bits", bits_text(keys["bit"])))
    if keys.get("former"):
        facts.append(field("former", ", ".join(keys["former"])))
    if keys.get("block"):
        stage = graph.run(
            "MATCH (:Kb:Entity {key: $key})-[:STAGE]->(s:Kb:Entity) RETURN s.key AS stage",
            key=keys["block"],
        )
        data["block"] = {"block": keys["block"], "stage": stage[0]["stage"] if stage else None}
        facts.append(field("block", "  stage ".join(filter(None, data["block"].values()))))
    data["steps"] = steps_through(graph, meaning["key"])
    facts.extend(field("step", step_text(row, chain=True)) for row in data["steps"])
    data["roles"] = roles_of(graph, meaning)
    facts.extend(field("role", role_text(row)) for row in data["roles"])
    if keys.get("summary"):
        facts.append(field("summary", keys["summary"]))
    answer.section(None, FACTS, facts)
    members = graph.run(
        "MATCH (m:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s ORDER BY s.layout",
        key=meaning["key"],
    )
    statuses = graph.run(
        "MATCH (m:Kb:Meaning {key: $key})-[r:STATUS]->(l:Kb:Layout) "
        "RETURN l.key AS layout, properties(r) AS props ORDER BY l.key",
        key=meaning["key"],
    )
    layouts = []
    for row in members:
        symbol = row["s"]
        parts = [
            symbol_ref(symbol),
            symbol.get("level") or keys.get("level") or "",
            symbol_keys_text(symbol),
        ]
        layouts.append(f"  {symbol['layout']:<6} " + "  ".join(filter(None, parts)))
        own = symbol.get("note") or []
        layouts.extend(f"{'':9}note: {note}" for note in (own if isinstance(own, list) else [own]))
        data["symbols"].append(symbol)
    for row in statuses:
        layouts.append(f"  {row['layout']:<6} {_status_text(row['props'])}")
        data["statuses"].append({"layout": row["layout"], **row["props"]})
    answer.section("layouts", FACTS, layouts)
    rows = (
        symbol_links(graph, ref.node["key"])
        if ref.kind == "symbol"
        else meaning_links(graph, meaning["key"])
    )
    answer.section("links", LINKS, link_lines(rows, lambda row: node_ref(row["other"])))
    data["analogs"] = analogs_of(graph, meaning)
    answer.section(
        "analogs", DETAIL, [f"  {item['to']}: {item['note']}" for item in data["analogs"]]
    )
    data["links"] = [
        {
            "dir": row["dir"],
            "type": row["type"].lower(),
            "other": node_ref(row["other"]),
            "verified": row.get("verified"),
        }
        for row in rows
    ]
    tables = [
        field(name, _table_text(name, keys[name]))
        for name in ("interp", "editor", "channel", "diagnostic")
        if keys.get(name)
    ]
    answer.section("tables", DETAIL, tables)
    if ref.kind == "symbol":
        _l0_sections(graph, answer, ref.layout, ref.address, data, root)
    notes = meaning.get("note") or []
    answer.section("notes", DETAIL, [f"  {note}" for note in notes])
    evidence = []
    shown = [
        row["s"] for row in members if ref.kind != "symbol" or row["s"]["key"] == ref.node["key"]
    ]
    names = symbol_names(
        graph,
        {
            item.get("to")
            for symbol in shown
            for item in symbol.get("evidence") or ()
            if item.get("to")
        },
    )
    for symbol in shown:
        evidence.extend(
            f"  {symbol['layout']:<6} {line}"
            for line in evidence_lines(symbol.get("evidence") or (), names)
        )
    answer.section("evidence", EVIDENCE, evidence)
    answer.data = data
    return answer


ENTITY_OWN = ("key", "kind", "slug", "title", "summary", "note", "producer", "src")
STEP_ROWS = (
    "MATCH (s)-[:FROM]->(f:Kb:Meaning) MATCH (s)-[:TO]->(t:Kb:Meaning) "
    "OPTIONAL MATCH (s)-[call:THROUGH]->(v:Kb:Meaning) "
    "WITH c, st, s, f, t, v, call.order AS via_order ORDER BY via_order "
    "WITH c, st, s, f, t, collect(v.key) AS via "
    "RETURN c.key AS chain, st.order AS order, f.key AS from, t.key AS to, "
    "s.effect AS effect, s.sign AS sign, s.note AS note, s.research AS research, via "
    "ORDER BY chain, order"
)


def steps_through(graph, key):
    """The chain steps whose from, to, or via is a meaning, in chain order."""
    return graph.run(
        "MATCH (c:Kb:Entity)-[st:STEP]->(s:Kb:Step)-[:FROM|TO|THROUGH]->(:Kb:Meaning {key: $key}) "
        "WITH DISTINCT c, st, s " + STEP_ROWS,
        key=key,
    )


def chain_steps(graph, key):
    return graph.run("MATCH (c:Kb:Entity {key: $key})-[st:STEP]->(s:Kb:Step) " + STEP_ROWS, key=key)


def step_text(row, chain=False):
    """One step: its chain and order when read from a meaning, its ends, its
    effect and sign, the functions it runs through, and its note."""
    parts = [
        f"{row['chain']} #{row['order']}" if chain else f"#{row['order']}",
        f"{row['from']} -> {row['to']}",
        f"{row['effect']} {row['sign']}",
    ]
    if row["via"] and not chain:
        parts.append(f"via {', '.join(row['via'])}")
    if row["note"]:
        parts.append(row["note"])
    if row.get("research"):
        parts.append("unresolved semantics; the complete original statement remains source-bound")
    return "  ".join(parts)


def roles_of(graph, meaning):
    """[{feature, key, symbol, layouts}] of the feature roles that a symbol of
    the meaning fills, and of the roles of its name that another meaning fills
    on a layout."""
    own = {
        meaning["key"],
        *(
            row["key"]
            for row in graph.run(
                "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s.key AS key",
                key=meaning["key"],
            )
        ),
    }
    found = defaultdict(list)
    for row in graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature'})-[t:TARGETS]->(l:Kb:Layout) "
        "WHERE t.roles IS NOT NULL RETURN f.slug AS feature, l.key AS layout, "
        "t.roles AS roles ORDER BY feature, layout"
    ):
        for key, role in sorted(row["roles"].items()):
            fills = role["symbol"] in own
            if fills or key == meaning.get("name"):
                found[(row["feature"], key, None if fills else role["symbol"])].append(
                    row["layout"]
                )
    return [
        {"feature": feature, "key": key, "symbol": symbol, "layouts": layouts}
        for (feature, key, symbol), layouts in sorted(
            found.items(), key=lambda item: (item[0][0], item[0][1], item[0][2] or "")
        )
    ]


def role_text(row):
    """A role that the meaning fills, or that `symbol` fills for it."""
    where = f"{row['feature']}.{row['key']} on {', '.join(row['layouts'])}"
    return f"fills {where}" if row["symbol"] is None else f"{where} is {row['symbol']}"


def _show_entity(graph, ref):
    """A designed entity: its keys, its relationships, and for a signal the
    DIDs that return an observed meaning."""
    node = ref.node
    answer = Answer(f"kb raw {ref.text}")
    answer.section(None, IDENTITY, [f"{ref.text}  {node.get('title', '')}"])
    facts = [
        field(key, compact(node[key]))
        for key in sorted(node)
        if key not in ENTITY_OWN and node[key] not in (None, "", [])
    ]
    data = {"entity": node, "links": []}
    if node.get("kind") == "signal":
        numbers = [
            row["number"]
            for row in graph.run(
                "MATCH (:Kb:Entity {key: $key})-[:OBSERVES]->(:Kb:Meaning)<-[:SOURCE]-"
                "(d:Kb:Meaning {kind: 'did'}) RETURN DISTINCT d.number AS number ORDER BY number",
                key=node["key"],
            )
        ]
        facts.append(field("dids", ", ".join(f"{number:04x}" for number in numbers) or "none"))
        data["dids"] = numbers
    if node.get("summary"):
        facts.append(field("summary", node["summary"]))
    answer.section(None, FACTS, facts)
    rows = graph.run(
        "MATCH (:Kb:Entity {key: $key})-[r]->(o) WHERE o:Meaning OR o:Entity OR o:Layout "
        "RETURN 'out' AS dir, type(r) AS type, properties(r) AS props, o AS other "
        "UNION ALL MATCH (:Kb:Entity {key: $key})<-[r]-(o) WHERE o:Meaning OR o:Entity "
        "RETURN 'in' AS dir, type(r) AS type, properties(r) AS props, o AS other",
        key=node["key"],
    )
    answer.section("links", LINKS, link_lines(rows, lambda row: node_ref(row["other"])))
    data["links"] = [
        {"dir": row["dir"], "type": row["type"].lower(), "other": node_ref(row["other"])}
        for row in rows
    ]
    if node.get("kind") == "chain":
        data["steps"] = chain_steps(graph, node["key"])
        answer.section("steps", FACTS, [f"  {step_text(row)}" for row in data["steps"]])
    answer.section("notes", DETAIL, [f"  {note}" for note in node.get("note") or ()])
    answer.data = data
    return answer


def _status_text(props):
    parts = [props.get("state", "?")]
    for key in ("method", "target", "count", "candidate", "l0"):
        if props.get(key) not in (None, ""):
            parts.append(f"{key} {props[key]}")
    if props.get("producer") == "derived":
        parts.append("[derived]")
    return "  ".join(str(part) for part in parts)


def _table_text(name, value):
    if name == "diagnostic":
        items = value if isinstance(value, list) else [value]
        return "; ".join(f"{item.get('id')} {item.get('label', '')}".strip() for item in items)
    if isinstance(value, list):
        value = value[0] if value else {}
    return ", ".join(f"{key} {compact(entry)}" for key, entry in sorted(value.items()))


def compact(value):
    """A nested value in one line: a table of tables and a list of tables by
    the names of their entries; `kb raw` prints them whole."""
    if (
        isinstance(value, dict)
        and value
        and all(isinstance(entry, dict) for entry in value.values())
    ):
        return ", ".join(sorted(value))
    if isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value):
        return "; ".join(str(entry.get("name") or entry.get("id") or "?") for entry in value)
    if isinstance(value, list):
        return ", ".join(str(entry) for entry in value)
    return value


def _l0_sections(graph, answer, layout, address, data, root):
    entries = accessors(graph, layout, address, root=root)
    if entries:
        data["accessors"] = [_access_data(entry) for entry in entries]
        answer.section(
            f"l0 accessors: {access_summary(entries)}",
            DETAIL,
            [access_line(entry) for entry in entries],
        )
    facts = function_facts(graph, layout, address)
    if facts:
        node = facts["f"]
        rows = callers(graph, layout, address)
        data["function"] = {**node, "callers": [row["function"] for row in rows]}
        lines = [
            f"  [l0] {node.get('size')} bytes, {node.get('instructions')} instructions, "
            f"{facts['callees']} callees, {facts['locations']} locations"
        ]
        lines.extend(
            f"  [l0] called by {function_ref(row)} at {hexes(row['sites'] or [])}" for row in rows
        )
        answer.section("l0 function", DETAIL, lines)


def _show_location(graph, ref, root):
    answer = at(graph, ref.text, root=root)
    answer.rest = f"kb show {ref.text} --budget <tokens>"
    for section in answer.sections:
        if section.priority == DETAIL:
            section.lines = []
    entries = accessors(graph, ref.layout, ref.address, root=root)
    answer.section("l0 accessors", DETAIL, [access_line(entry) for entry in entries])
    rows = callers(graph, ref.layout, ref.address)
    answer.section(
        "l0 callers",
        DETAIL,
        [f"  [l0] {function_ref(row)} at {hexes(row['sites'] or [])}" for row in rows],
    )
    return answer


# kb where ------------------------------------------------------------------------------------


def where(graph, text, root=repo.ROOT):
    ref = refs.resolve(graph, text, root=root)
    if ref.kind == "location":
        raise KbError(f"{ref.text} holds no symbol; kb at {ref.text} shows its L0 facts", code=5)
    meaning = ref.meaning if ref.kind == "symbol" else ref.node
    answer = Answer(f"kb show {meaning['key']}")
    head = [
        "  ".join(
            filter(
                None,
                (
                    meaning["key"],
                    meaning.get("level"),
                    f"home {meaning.get('home')}",
                    headline(meaning),
                ),
            )
        )
    ]
    if ref.note:
        head.insert(0, f"note: {ref.note}")
    answer.section(None, IDENTITY, head)
    members = {
        row["s"]["layout"]: row["s"]
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s", key=meaning["key"]
        )
    }
    statuses = {
        row["layout"]: row["props"]
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[r:STATUS]->(l:Kb:Layout) "
            "RETURN l.key AS layout, properties(r) AS props",
            key=meaning["key"],
        )
    }
    lines, data = [], {"meaning": meaning["key"], "layouts": {}}
    for layout in repo.layouts(root):
        if layout in members:
            symbol = members[layout]
            first = next(iter(symbol.get("evidence") or ()), None)
            parts = [
                f"{layout:<6}",
                f"{symbol['address']:08x}",
                symbol.get("level") or meaning.get("level") or "",
            ]
            if symbol["name"] != meaning["name"]:
                parts.append(symbol_ref(symbol))
            if first:
                parts.append(evidence_line(first))
            lines.append("  ".join(filter(None, parts)))
            data["layouts"][layout] = {"symbol": symbol_ref(symbol)}
        elif layout in statuses:
            lines.append(f"{layout:<6}  {_status_text(statuses[layout])}")
            data["layouts"][layout] = statuses[layout]
        else:
            lines.append(f"{layout:<6}  -")
    answer.section(None, FACTS, lines)
    data["analogs"] = analogs_of(graph, meaning)
    answer.section(
        "analogs", DETAIL, [f"  {item['to']}: {item['note']}" for item in data["analogs"]]
    )
    answer.data = data
    return answer
