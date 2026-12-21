"""`kb brief`, `kb log`, and `kb raw` report commands for `kb.read`."""

from __future__ import annotations

import csv
import re
import tomllib
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from kb import graph as kbgraph
from kb import history, names, refs, repo, spec, store
from kb._read_format import BENCH
from kb.answer import DETAIL, FACTS, IDENTITY, LINKS, Answer
from kb.refs import symbol_ref
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def bench(root: Path = repo.ROOT) -> dict[str, Any]:
    return tomllib.loads((root / BENCH).read_text(encoding="utf-8"))


def _brief_layout_lines(
    graph: Any,  # noqa: ANN401
    root: Path,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    functions = {
        row["layout"]: row["n"]
        for row in graph.run("MATCH (f:Kb:Function) RETURN f.layout AS layout, count(f) AS n")
    }
    symbols: dict[str, dict[str, int]] = defaultdict(dict)
    for row in graph.run(
        "MATCH (s:Kb:Symbol) RETURN s.layout AS layout, s.kind AS kind, count(s) AS n"
    ):
        symbols[row["layout"]][row["kind"]] = row["n"]
    statuses: dict[str, dict[str, int]] = defaultdict(dict)
    for row in graph.run(
        "MATCH (:Kb:Meaning)-[r:STATUS]->(l:Kb:Layout) "
        "RETURN l.key AS layout, r.state AS state, count(r) AS n"
    ):
        statuses[row["layout"]][row["state"]] = row["n"]
    lines: list[str] = []
    layout_data: dict[str, dict[str, Any]] = {}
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
        layout_data[layout] = {
            "has_l0": repo.has_l0(info),
            "functions": functions.get(layout, 0),
            "symbols": symbols[layout],
            "statuses": statuses[layout],
        }
    return lines, layout_data


def _totals_text(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{key} {value}" for key, value in counts.items()) or "none"


def brief(graph: Any, root: Path = repo.ROOT) -> Answer:  # noqa: ANN401
    from kb._read_reports import gap_priorities, gap_rows, gap_summary  # noqa: PLC0415

    answer = Answer("kb brief --budget <tokens>")
    meta = kbgraph.meta(graph) or {}
    data: dict[str, Any] = {"meta": meta}
    answer.section(
        None,
        IDENTITY,
        [
            (
                f"graph {graph.uri}: fingerprint {str(meta.get('fingerprint', '?'))[:16]}, commit "
                f"{str(meta.get('commit', '?'))[:10]}{' dirty' if meta.get('dirty') else ''}, "
                f"loaded {meta.get('loaded_at', '?')}, compiler {meta.get('compiler', '?')}, "
                f"schema {meta.get('schema', '?')}"
            )
        ],
    )
    layout_lines, layout_data = _brief_layout_lines(graph, root)
    answer.section("layouts", FACTS, layout_lines)
    data["layouts"] = layout_data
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
    head = f"open gaps: {summary['total']} required meanings unavailable"
    if required:
        head += f" on {len(summary['layouts'])} layouts"
    answer.section(
        head,
        FACTS,
        [
            f"  by {key[:-1]}: {_totals_text(summary[key])}"
            for key in ("features", "layouts", "states")
        ],
    )
    answer.section(
        "priority gaps: affected features, fields, then link degree",
        LINKS,
        [
            (
                f"  {row['meaning']} on {row['layout']}  {row['state']}  "
                f"features {', '.join(row['features'])}; "
                f"fields {', '.join(row['fields']) or 'none'}; "
                f"degree {row['degree']}"
            )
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
        [
            f"  by layout: {_totals_text(stale_layouts)}",
            "  kb brief --json lists each search under stale",
        ]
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
    questions = [
        f"  {item['id']:>2}  {item['command']:<46} {item['budget']:>5}  {item['question']}"
        for item in config["question"]
    ]
    answer.section("questions: command, budget in tokens", DETAIL, questions)
    data["questions"] = config["question"]
    answer.data = data
    return answer


# kb log and kb raw --------------------------------------------------------------------------------


def _log_members(
    graph: Any,  # noqa: ANN401
    ref: refs.Ref,
    meaning: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if ref.kind == "entity":
        return []
    if ref.kind == "symbol":
        assert ref.node is not None  # noqa: S101
        return [ref.node]
    return [
        row["s"]
        for row in graph.run(
            "MATCH (:Kb:Meaning {key: $key})-[:HAS]->(s:Kb:Symbol) RETURN s ORDER BY s.layout",
            key=meaning.get("key"),
        )
    ]


def log(graph: Any, text: str, root: Path = repo.ROOT) -> Answer:  # noqa: ANN401
    ref = refs.resolve(graph, text, root=root)
    if ref.kind == "location":
        raise KbError(f"{ref.text} holds no symbol", code=5)
    answer = Answer(f"kb show {ref.text}")
    lines = [ref.text]
    if ref.note is not None and ref.note:
        lines.append(f"  resolved: {ref.note}")
    meaning = (ref.meaning if ref.kind == "symbol" else ref.node) or {}
    lines.extend(f"  {'former':<15} meaning name {name}" for name in meaning.get("former") or ())
    members = _log_members(graph, ref, meaning)
    symbols: list[dict[str, Any]] = []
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
        | set((ref.node.get("src") or ()) if ref.kind == "symbol" and ref.node is not None else ())
    )
    lines.append(f"  sources: {', '.join(sources)}")
    has_note = ref.note is not None and bool(ref.note)
    if len(lines) == 2 + has_note and not changes:
        lines.insert(1 + has_note, "  no rename or redirect recorded")
    answer.section(None, IDENTITY, lines)
    answer.section(
        "recorded profile address corrections",
        FACTS,
        [
            (
                f"  {item['commit'][:7]}  {item['layout']}  {item['table']}.{item['key']}: "
                f"{item['old']} -> {item['new']}  {item['source']}"
            )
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


def _stored(path: str) -> bool:
    """Whether a source path is an entity file of `kb/`."""
    return path.startswith(f"{store.TREE.as_posix()}/") and path.endswith(".toml")


def _raw_symbol_rows(
    graph: Any,  # noqa: ANN401
    root: Path,
    symbol: dict[str, Any] | None,
    owner: Mapping[str, Any],
    sources: set[str],
) -> dict[tuple[str, int], str]:
    rows: dict[tuple[str, int], str] = {}
    members = (
        [symbol]
        if symbol is not None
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
        for path in sorted(member_sources | set(owner.get("src") or ()) | {names.PATH.as_posix()}):
            if not _stored(path):
                rows.update(
                    ((path, number), line)
                    for number, line in _records(
                        root, path, address, (member["layout"], member["kind"])
                    )
                )
    return rows


def raw(graph: Any, text: str, root: Path = repo.ROOT) -> Answer:  # noqa: ANN401
    """The records of an entity: its canonical file under `kb/`, and the rows
    of the registries that state it before their conversion, `kb/names.csv`
    included. A symbol reads with its meaning, whose file holds it."""
    ref = refs.resolve(graph, text, root=root)
    if ref.kind == "location":
        raise KbError(f"{ref.text} holds no symbol", code=5)
    symbol = ref.node if ref.kind == "symbol" else None
    owner = (ref.meaning if ref.kind == "symbol" else ref.node) or {}
    sources: set[str] = set(owner.get("src") or ())
    if ref.kind == "entity":
        rows: dict[tuple[str, int], str] = {}
        slug = str(owner["key"]).split("/")[0]
        for path in sorted(sources):
            if not _stored(path):
                rows.update(
                    ((path, number), line)
                    for number, line in _records(root, path, slug, whole=True)
                )
    else:
        rows = _raw_symbol_rows(graph, root, symbol, owner, sources)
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


def _records(
    root: Path,
    path: str,
    address: str,
    key: tuple[str, str] | None = None,
    *,
    whole: bool = False,
) -> list[tuple[int, str]]:
    """(line number, line) of the rows of a registry that state an address, or
    with `whole` a slug as a whole word, after the header of a CSV file; a row
    of `kb/names.csv` states the layout and the kind of `key` too."""
    file = root / path
    if not file.is_file():
        return []
    lines = file.read_text(encoding="utf-8").splitlines()
    out: list[tuple[int, str]] = []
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
