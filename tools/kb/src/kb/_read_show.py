"""`kb show` and `kb where` command implementations for `kb.read`."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from kb import refs, repo
from kb._read_format import (
    FACT_KEYS,
    access_line,
    access_summary,
    accessors,
    bits_text,
    callers,
    evidence_line,
    evidence_lines,
    field,
    function_facts,
    function_ref,
    headline,
    hexes,
    identity_line,
    link_lines,
    meaning_line,
    meaning_links,
    merged,
    node_ref,
    shape,
    symbol_keys_text,
    symbol_links,
    symbol_names,
)
from kb.answer import DETAIL, EVIDENCE, FACTS, IDENTITY, LINKS, Answer
from kb.refs import Ref, symbol_ref
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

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


def _access_data(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "function": entry["function"],
        "symbol": symbol_ref(entry["symbol"]) if entry.get("symbol") else None,
        "producers": sorted(entry["producers"]),
        "modes": sorted(entry["modes"]),
        "sites": {f"{site:08x}": sorted(modes) for site, modes in sorted(entry["sites"].items())},
    }


def analogs_of(graph: Any, meaning: Mapping[str, Any]) -> list[dict[str, Any]]:  # noqa: ANN401
    """Hints in either direction; they are not dataflow or homology edges."""
    rows = graph.run(
        "MATCH (:Kb:Meaning {key: $key})-[r:ANALOG]-(m:Kb:Meaning) "
        "RETURN m.key AS to, m.name AS name, r.note AS note ORDER BY to, note",
        key=meaning["key"],
    )
    return [dict(item) for item in {tuple(sorted(row.items())): row for row in rows}.values()]


def _show_facts(
    graph: Any,  # noqa: ANN401
    meaning: Mapping[str, Any],
    keys: Mapping[str, Any],
    data: dict[str, Any],
) -> list[str]:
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
    return facts


def _show_layouts(
    graph: Any,  # noqa: ANN401
    meaning: Mapping[str, Any],
    keys: Mapping[str, Any],
    data: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    members = graph.run(
        "MATCH (m:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s ORDER BY s.layout",
        key=meaning["key"],
    )
    statuses = graph.run(
        "MATCH (m:Kb:Meaning {key: $key})-[r:STATUS]->(l:Kb:Layout) "
        "RETURN l.key AS layout, properties(r) AS props ORDER BY l.key",
        key=meaning["key"],
    )
    layouts: list[str] = []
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
    return members, layouts


def show(
    graph: Any,  # noqa: ANN401
    text: str,
    layout: str | None = None,
    root: Path = repo.ROOT,
) -> Answer:
    ref = refs.resolve(graph, text, layout, root)
    if ref.kind == "location":
        return _show_location(graph, ref, root)
    if ref.kind == "entity":
        return _show_entity(graph, ref)
    meaning = ref.meaning if ref.kind == "symbol" else ref.node
    assert meaning is not None  # noqa: S101
    answer = Answer(
        f"kb show {ref.text} --layout <layout>" if ref.kind == "meaning" else f"kb raw {ref.text}"
    )
    data: dict[str, Any] = {
        "ref": ref.text,
        "meaning": meaning,
        "symbols": [],
        "statuses": [],
        "links": [],
    }
    head: list[str] = []
    if ref.note is not None and ref.note:
        head.append(f"note: {ref.note}")
    if ref.kind == "symbol":
        assert ref.node is not None  # noqa: S101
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
    answer.section(None, FACTS, _show_facts(graph, meaning, keys, data))
    members, layouts = _show_layouts(graph, meaning, keys, data)
    answer.section("layouts", FACTS, layouts)
    rows = (
        symbol_links(graph, ref.node["key"])
        if ref.kind == "symbol" and ref.node is not None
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
        assert ref.layout is not None  # noqa: S101
        assert ref.address is not None  # noqa: S101
        _l0_sections(graph, answer, ref.layout, ref.address, data, root)
    notes = meaning.get("note") or []
    answer.section("notes", DETAIL, [f"  {note}" for note in notes])
    evidence: list[str] = []
    shown = [
        row["s"]
        for row in members
        if ref.kind != "symbol" or (ref.node is not None and row["s"]["key"] == ref.node["key"])
    ]
    resolved_names = symbol_names(
        graph,
        {
            str(item["to"])
            for symbol in shown
            for item in symbol.get("evidence") or ()
            if item.get("to")
        },
    )
    for symbol in shown:
        evidence.extend(
            f"  {symbol['layout']:<6} {line}"
            for line in evidence_lines(symbol.get("evidence") or (), resolved_names)
        )
    answer.section("evidence", EVIDENCE, evidence)
    answer.data = data
    return answer


def steps_through(graph: Any, key: str) -> list[dict[str, Any]]:  # noqa: ANN401
    """The chain steps whose from, to, or via is a meaning, in chain order."""
    rows: list[dict[str, Any]] = graph.run(
        "MATCH (c:Kb:Entity)-[st:STEP]->(s:Kb:Step)-[:FROM|TO|THROUGH]->(:Kb:Meaning {key: $key}) "
        "WITH DISTINCT c, st, s " + STEP_ROWS,
        key=key,
    )
    return rows


def chain_steps(graph: Any, key: str) -> list[dict[str, Any]]:  # noqa: ANN401
    rows: list[dict[str, Any]] = graph.run(
        "MATCH (c:Kb:Entity {key: $key})-[st:STEP]->(s:Kb:Step) " + STEP_ROWS, key=key
    )
    return rows


def step_text(
    row: Mapping[str, Any],
    chain: bool = False,  # noqa: FBT001, FBT002
) -> str:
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


def roles_of(graph: Any, meaning: Mapping[str, Any]) -> list[dict[str, Any]]:  # noqa: ANN401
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
    found: dict[tuple[str, str, str | None], list[str]] = defaultdict(list)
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


def role_text(row: Mapping[str, Any]) -> str:
    """A role that the meaning fills, or that `symbol` fills for it."""
    where_text = f"{row['feature']}.{row['key']} on {', '.join(row['layouts'])}"
    return f"fills {where_text}" if row["symbol"] is None else f"{where_text} is {row['symbol']}"


def _show_entity(graph: Any, ref: Ref) -> Answer:  # noqa: ANN401
    """A designed entity: its keys, its relationships, and for a signal the
    DIDs that return an observed meaning."""
    assert ref.node is not None  # noqa: S101
    node = ref.node
    answer = Answer(f"kb raw {ref.text}")
    answer.section(None, IDENTITY, [f"{ref.text}  {node.get('title', '')}"])
    facts = [
        field(key, compact(node[key]))
        for key in sorted(node)
        if key not in ENTITY_OWN and node[key] not in (None, "", [])
    ]
    data: dict[str, Any] = {"entity": node, "links": []}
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


def _status_text(props: Mapping[str, Any]) -> str:
    parts: list[object] = [
        props.get("state", "?"),
        *(
            f"{key} {props[key]}"
            for key in ("method", "target", "count", "candidate", "l0")
            if props.get(key) not in (None, "")
        ),
    ]
    if props.get("producer") == "derived":
        parts.append("[derived]")
    return "  ".join(str(part) for part in parts)


def _table_text(name: str, value: Any) -> str:  # noqa: ANN401
    if name == "diagnostic":
        items = value if isinstance(value, list) else [value]
        return "; ".join(f"{item.get('id')} {item.get('label', '')}".strip() for item in items)
    if isinstance(value, list):
        value = value[0] if value else {}
    return ", ".join(f"{key} {compact(entry)}" for key, entry in sorted(value.items()))


def compact(value: Any) -> Any:  # noqa: ANN401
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


def _l0_sections(  # noqa: PLR0913, PLR0917
    graph: Any,  # noqa: ANN401
    answer: Answer,
    layout: str,
    address: int,
    data: dict[str, Any],
    root: Path,
) -> None:
    entries = accessors(graph, layout, address, root=root)
    if entries:
        data["accessors"] = [_access_data(entry) for entry in entries]
        answer.section(
            f"l0 accessors: {access_summary(entries)}",
            DETAIL,
            [access_line(entry) for entry in entries],
        )
    facts = function_facts(graph, layout, address)
    if facts is not None:
        node = facts["f"]
        rows = callers(graph, layout, address)
        data["function"] = {**node, "callers": [row["function"] for row in rows]}
        lines = [
            (
                f"  [l0] {node.get('size')} bytes, {node.get('instructions')} instructions, "
                f"{facts['callees']} callees, {facts['locations']} locations"
            )
        ]
        lines.extend(
            f"  [l0] called by {function_ref(row)} at {hexes(row['sites'] or [])}" for row in rows
        )
        answer.section("l0 function", DETAIL, lines)


def _show_location(graph: Any, ref: Ref, root: Path) -> Answer:  # noqa: ANN401
    from kb import read  # noqa: PLC0415

    assert ref.layout is not None  # noqa: S101
    assert ref.address is not None  # noqa: S101
    answer = read.at(graph, ref.text, root=root)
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


def where(graph: Any, text: str, root: Path = repo.ROOT) -> Answer:  # noqa: ANN401
    ref = refs.resolve(graph, text, root=root)
    if ref.kind == "location":
        raise KbError(f"{ref.text} holds no symbol; kb at {ref.text} shows its L0 facts", code=5)
    meaning = ref.meaning if ref.kind == "symbol" else ref.node
    assert meaning is not None  # noqa: S101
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
    if ref.note is not None and ref.note:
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
    lines: list[str] = []
    data: dict[str, Any] = {"meaning": meaning["key"], "layouts": {}}
    for layout in repo.layouts(root):
        if layout in members:
            symbol = members[layout]
            evidence_items: list[dict[str, Any]] = list(symbol.get("evidence") or ())
            first = evidence_items[0] if evidence_items else None
            parts = [
                f"{layout:<6}",
                f"{symbol['address']:08x}",
                symbol.get("level") or meaning.get("level") or "",
            ]
            if symbol["name"] != meaning["name"]:
                parts.append(symbol_ref(symbol))
            if first is not None:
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
