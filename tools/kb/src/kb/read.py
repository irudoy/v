"""The read commands of `kb` (tools/kb/SPEC.md, section 12.2).

Each command resolves its references against the graph of the working tree and
returns an `Answer`. The command line prints the answer within its budget, and
`--json` prints `Answer.data`. Elements that are not claims carry their
producer: `[l0]`, `[derived]`, or `[candidate]`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kb import (
    carriers,
    l0_store,
    l0graph,
    names,
    project,
    refs,
    repo,
    spec,
    store,
    targets,
)
from kb import compile as kb_compile
from kb._read_format import (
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
from kb._read_graph import (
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
from kb._read_reports import (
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
from kb._read_show import (
    ENTITY_OWN,
    STEP_ROWS,
    _access_data,
    _l0_sections,
    _show_entity,
    _show_location,
    _status_text,
    _table_text,
    analogs_of,
    chain_steps,
    compact,
    role_text,
    roles_of,
    show,
    step_text,
    steps_through,
    where,
)
from kb.answer import DETAIL, FACTS, IDENTITY, LINKS, Answer
from kb.refs import Ref, location_ref, symbol_ref
from kb.repo import KbError

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "BACKWARD",
    "BENCH",
    "CENSUS_MAPS",
    "CENSUS_SLOTS",
    "CENSUS_TABLES",
    "ENTITY_OWN",
    "EVIDENCE_KEYS",
    "FACT_KEYS",
    "FAMILY",
    "FORWARD",
    "GAP_STATES",
    "HELD_LOCATIONS",
    "HUB_PERCENTILE",
    "LINK_TYPES",
    "LOAD_MODES",
    "MODE_NAMES",
    "NOTE_CITATION",
    "PATH_CANDIDATES",
    "PATH_CATEGORIES",
    "SEARCHES",
    "SENTENCE",
    "SHAPE_KEYS",
    "STEP_ROWS",
    "STORAGE_BYTES",
    "STORE_MODES",
    "SYMBOL_KEYS",
    "SYMMETRIC_ROLES",
    "TO_DEPENDS",
    "TO_DEPENDS_ROLES",
    "WORD",
    "LinkGraph",
    "_absence",
    "_access_data",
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
    "_l0_sections",
    "_meaning_keys",
    "_members",
    "_percentile",
    "_records",
    "_requirement_data",
    "_requirement_lines",
    "_shortest",
    "_show_entity",
    "_show_location",
    "_start",
    "_status_text",
    "_statuses",
    "_stored",
    "_table_text",
    "_target_gap",
    "_through_data",
    "_through_hubs",
    "_trigrams",
    "access_line",
    "access_summary",
    "accessors",
    "allocations_at",
    "analogs_of",
    "at",
    "bench",
    "bits_text",
    "brief",
    "callers",
    "carriers",
    "census_axes",
    "census_axis_reason",
    "chain_steps",
    "compact",
    "containing_datum",
    "dependents",
    "depends_phrase",
    "evidence_line",
    "evidence_lines",
    "field",
    "find",
    "function_facts",
    "function_ref",
    "gap_detail",
    "gap_priorities",
    "gap_rows",
    "gap_summary",
    "gaps",
    "headline",
    "hexes",
    "identity_line",
    "impact",
    "instructions_at",
    "l0_store",
    "l0graph",
    "link_lines",
    "literal_references_to",
    "location_node",
    "log",
    "meaning_line",
    "meaning_links",
    "merged",
    "names",
    "neighbours",
    "node_ref",
    "note_texts",
    "path",
    "phrase",
    "project",
    "raw",
    "references_to",
    "refs",
    "repo",
    "role_text",
    "roles_of",
    "shape",
    "show",
    "spec",
    "step_text",
    "steps_through",
    "store",
    "symbol_keys_text",
    "symbol_links",
    "symbol_names",
    "symbols_at",
    "targets",
    "where",
]

# kb at -----------------------------------------------------------------------------------


def _location_of(graph: Any, ref: Ref, root: Path) -> tuple[str, int]:  # noqa: ANN401
    if ref.kind == "meaning":
        assert ref.node is not None  # noqa: S101
        home = ref.node.get("home")
        found = refs.resolve(graph, f"{ref.node['key']}/{home}", root=root) if home else None
        if found is None or found.kind != "symbol":
            raise KbError(f"{ref.text} has no symbol to locate", code=5)
        assert found.layout is not None  # noqa: S101
        assert found.address is not None  # noqa: S101
        return str(found.layout), int(found.address)
    if ref.kind == "entity":
        raise KbError(f"{ref.text} is a designed entity without an address", code=2)
    assert ref.layout is not None  # noqa: S101
    assert ref.address is not None  # noqa: S101
    return str(ref.layout), int(ref.address)


def _at_l0_sections(  # noqa: PLR0913, PLR0917
    graph: Any,  # noqa: ANN401
    answer: Answer,
    layout: str,
    address: int,
    space: str | None,
    root: Path,
    data: dict[str, Any],
    *,
    literal: bool,
) -> None:
    loc = location_ref(layout, address)
    if space in ("ram", "io") or location_node(graph, layout, address) is not None:
        entries = accessors(graph, layout, address, root=root)
        data["l0"]["accessors"] = [_access_data(entry) for entry in entries]
        answer.section(
            None,
            LINKS,
            [
                f"  [l0] {access_summary(entries)}"
                + (f" (kb show {loc} lists them)" if entries else "")
            ],
        )
        answer.section(None, DETAIL, [access_line(entry) for entry in entries[:6]])
    facts = function_facts(graph, layout, address)
    if facts is not None:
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
                (
                    f"  [l0] function entry: {node.get('size')} bytes, "
                    f"{node.get('instructions')} instructions, {facts['callers']} callers, "
                    f"{facts['callees']} callees, {facts['locations']} locations"
                )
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
                (
                    f"  [l0] literal value {address:#010x}: "
                    f"{len(matches)} exported 32-bit read matches"
                ),
                (
                    "  value use is unclassified; "
                    "zero matches do not establish absence of runtime access"
                ),
            ],
        )
        answer.section(
            None,
            DETAIL,
            [
                (
                    f"  function {location_ref(layout, item['function'])} "
                    f"site {item['site']:08x} pool {item['pool']:08x} ordinal {item['ordinal']} "
                    f"{item['mnemonic']} width {item['width']} raw {item['value_hex']} "
                    f"ref_type {item['ref_type']}"
                )
                for item in matches
            ],
        )


def at(
    graph: Any,  # noqa: ANN401
    text: str,
    layout: str | None = None,
    root: Path = repo.ROOT,
    *,
    literal: bool = False,
) -> Answer:
    found = refs.resolve(graph, text, layout, root, many=True)
    first = found[0] if isinstance(found, list) else found
    loc_layout, address = _location_of(graph, first, root)
    loc = location_ref(loc_layout, address)
    answer = Answer(f"kb show {loc}")
    at_symbols = symbols_at(graph, loc_layout, address)
    space = _space(loc_layout, address, root)
    data: dict[str, Any] = {"location": loc, "space": space, "symbols": [], "l0": {}}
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
        allocated = allocations_at(graph, loc_layout, address)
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
        answer.section(None, FACTS, _containing(graph, loc_layout, address, space, root, data))
    _at_l0_sections(graph, answer, loc_layout, address, space, root, data, literal=literal)
    answer.data = data
    return answer


def _space(layout: str, address: int, root: Path) -> str | None:
    spaces = _spaces(root)[repo.layout(layout, root).mcu]
    for name in ("rom", "ram", "io"):
        start, end = spaces[name]
        if start <= address < end:
            return name
    return None


def _spaces(root: Path) -> dict[str, dict[str, tuple[int, int]]]:
    return dict(kb_compile.spaces(repo.config(root)))


def _containing(  # noqa: PLR0913, PLR0917
    graph: Any,  # noqa: ANN401
    layout: str,
    address: int,
    space: str | None,
    root: Path,
    data: dict[str, Any],
) -> list[str]:
    lines: list[str] = []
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
        if datum is not None:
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
