"""Read-only queries and verified DBC export for the diagnostic Memgraph layer."""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from kb import instance, reader, repo

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.diagnostics._query_cypher import (  # noqa: E402
    CAN_QUERY,
    CONFLICT_QUERY,
    COVERAGE_QUERY,
    DBC_QUERY,
    DTC_DEFINITION_QUERY,
    DTC_DESCRIPTOR_QUERY,
    DTC_DETAIL_QUERY,
    DTC_EXISTS_QUERY,
    DTC_SEARCH_QUERY,
    MONITOR_QUERY,
    OPERATION_QUERY,
    SOURCE_COVERAGE_QUERY,
    STATIC_BINDING_QUERY,
)
from tools.diagnostics._query_semantics import (  # noqa: E402
    APPLICABILITY_ORDER,
    DTC_SEARCH_ALIASES,
    SEARCH_STOP_WORDS,
    SEMANTIC_SEARCH_ALIASES,
    UNIT_ALIASES,
    affine_expression,
    canonical_binding_identifier,
    canonical_can_identifier,
    canonical_can_term,
    canonical_dtc_code,
    canonical_monitor_identifier,
    canonical_operation_kind,
    canonical_unit,
    clean_optional_evidence,
    conflicting_interpretations,
    decimal_key,
    decimal_value,
    dtc_search_aliases,
    evidence_sort_key,
    filter_can_evidence,
    formula_interpretation,
    interpretation_key,
    nonnegative_int,
    normalized_search_phrase,
    prepare_dtc_rows,
    record_dicts,
    semantic_search_aliases,
    semantic_search_phrases,
    semantic_search_tokens,
    sort_can_evidence,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


class _QuerySession(Protocol):
    def run(self, query: str, /, **parameters: Any) -> Iterable[Mapping[str, Any]]: ...  # noqa: ANN401


__all__ = [
    "APPLICABILITY_ORDER",
    "CAN_QUERY",
    "CONFLICT_QUERY",
    "COVERAGE_QUERY",
    "DBC_QUERY",
    "DTC_DEFINITION_QUERY",
    "DTC_DESCRIPTOR_QUERY",
    "DTC_DETAIL_QUERY",
    "DTC_EXISTS_QUERY",
    "DTC_SEARCH_ALIASES",
    "DTC_SEARCH_QUERY",
    "MONITOR_QUERY",
    "OPERATION_QUERY",
    "SEARCH_STOP_WORDS",
    "SEMANTIC_SEARCH_ALIASES",
    "SOURCE_COVERAGE_QUERY",
    "STATIC_BINDING_QUERY",
    "UNIT_ALIASES",
    "affine_expression",
    "canonical_binding_identifier",
    "canonical_can_identifier",
    "canonical_can_term",
    "canonical_dtc_code",
    "canonical_monitor_identifier",
    "canonical_operation_kind",
    "canonical_unit",
    "clean_optional_evidence",
    "conflicting_interpretations",
    "dbc_start_bit",
    "decimal_key",
    "decimal_value",
    "dtc_search_aliases",
    "evidence_sort_key",
    "filter_can_evidence",
    "formula_interpretation",
    "instance",
    "interpretation_key",
    "main",
    "nonnegative_int",
    "normalized_search_phrase",
    "parser",
    "prepare_dtc_rows",
    "print_flat_table",
    "print_records",
    "print_scalar",
    "print_table",
    "query_dtc",
    "reader",
    "record_dicts",
    "render_dbc",
    "render_value",
    "repo",
    "row_headers",
    "safe_name",
    "semantic_search_aliases",
    "semantic_search_phrases",
    "semantic_search_tokens",
    "sort_can_evidence",
]


def query_dtc(
    session: _QuerySession,
    code: str,
    *,
    include_mentions: bool,
    include_detail_text: bool,
) -> list[dict[str, Any]]:
    matches = record_dicts(session.run(DTC_EXISTS_QUERY, code=code))
    if not matches:
        return []
    row = {
        "code": matches[0]["code"],
        "descriptors": record_dicts(session.run(DTC_DESCRIPTOR_QUERY, code=code)),
        "definitions": record_dicts(session.run(DTC_DEFINITION_QUERY, code=code)),
        "details": record_dicts(
            session.run(
                DTC_DETAIL_QUERY,
                code=code,
                include_mentions=include_mentions,
                include_detail_text=include_detail_text,
            )
        ),
    }
    return prepare_dtc_rows([row], include_detail_text=include_detail_text)


def render_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def row_headers(rows: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(key for row in rows for key in row))


def print_scalar(label: str, value: object, indent: str = "") -> None:
    rendered = render_value(value)
    if not rendered:
        print(f"{indent}{label}:")
        return
    prefix = f"{indent}{label}: "
    continuation = " " * len(prefix)
    logical_lines = rendered.splitlines() or [""]
    first = True
    for logical_line in logical_lines:
        wrapped = textwrap.wrap(
            logical_line,
            width=max(20, 110 - len(prefix)),
            replace_whitespace=False,
            drop_whitespace=False,
        ) or [""]
        for line in wrapped:
            print(f"{prefix if first else continuation}{line.rstrip()}")
            first = False


def _print_record_field(field: str, value: object) -> None:
    if isinstance(value, list):
        print(f"{field}:")
        if not value:
            print("  []")
            return
        for item in value:
            if isinstance(item, dict):
                print("  -")
                for nested_field, nested_value in item.items():
                    print_scalar(str(nested_field), nested_value, "    ")
            else:
                print_scalar("-", item, "  ")
    elif isinstance(value, dict):
        print(f"{field}:")
        for nested_field, nested_value in value.items():
            print_scalar(str(nested_field), nested_value, "  ")
    else:
        print_scalar(field, value)


def print_records(rows: list[dict[str, Any]]) -> None:
    for index, row in enumerate(rows, 1):
        if len(rows) > 1:
            print(f"[{index}]")
        for field, value in row.items():
            _print_record_field(field, value)
        if index != len(rows):
            print()


def print_flat_table(rows: list[dict[str, Any]]) -> None:
    headers = row_headers(rows)
    widths = {
        header: min(
            80,
            max(
                len(header),
                *(len(render_value(row.get(header))) for row in rows),
            ),
        )
        for header in headers
    }
    print("  ".join(header.ljust(widths[header]) for header in headers))
    print("  ".join("-" * widths[header] for header in headers))
    for row in rows:
        values = []
        for header in headers:
            value = render_value(row.get(header))
            if len(value) > widths[header]:
                value = value[: widths[header] - 3] + "..."
            values.append(value.ljust(widths[header]))
        print("  ".join(values))


def print_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("No rows.")
        return
    sections = list(dict.fromkeys(str(row.get("section")) for row in rows if row.get("section")))
    if sections:
        for index, section in enumerate(sections):
            if index:
                print()
            print(section)
            section_rows = [
                {key: value for key, value in row.items() if key != "section"}
                for row in rows
                if row.get("section") == section
            ]
            print_table(section_rows)
        return
    needs_records = any(
        isinstance(value, (dict, list))
        or "\n" in render_value(value)
        or len(render_value(value)) > 80
        for row in rows
        for value in row.values()
    )
    if needs_records:
        print_records(rows)
    else:
        print_flat_table(rows)


def safe_name(value: str, prefix: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_")
    if not result:
        result = prefix
    if result[0].isdigit():
        result = f"{prefix}_{result}"
    return result


def dbc_start_bit(row: dict[str, Any]) -> int:
    byte_offset = int(row["byte_offset"])
    bit_offset = int(row.get("bit_offset") or 0)
    byte_order = str(row.get("byte_order") or "little").lower()
    if byte_order == "little":
        return byte_offset * 8 + bit_offset
    if byte_order == "big":
        return byte_offset * 8 + 7 - bit_offset
    raise ValueError(f"unsupported byte order {byte_order!r}")


def render_dbc(rows: list[dict[str, Any]]) -> str:
    lines = [
        'VERSION "VQ diagnostic catalog hardware-verified export"',
        "",
        "NS_ :",
        "",
        "BS_:",
        "",
        "BU_: ECU",
        "",
    ]
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        can_id = int(str(row["can_id"]), 16)
        grouped.setdefault(can_id, []).append(row)
    for can_id, signals in sorted(grouped.items()):
        dlc = max(
            *(int(row.get("dlc") or 0) for row in signals),
            *(int(row["byte_offset"]) + (int(row["bit_length"]) + 7) // 8 for row in signals),
        )
        lines.append(f"BO_ {can_id} FRAME_{can_id:03X}: {dlc} ECU")
        for row in signals:
            name = safe_name(str(row["signal_name"]), "Signal")
            start = dbc_start_bit(row)
            length = int(row["bit_length"])
            endian = "1" if str(row.get("byte_order", "")).lower() == "little" else "0"
            sign = "-" if bool(row.get("signed")) else "+"
            raw_factor = row.get("factor")
            raw_addend = row.get("addend")
            factor = 1.0 if raw_factor is None else float(raw_factor)
            addend = 0.0 if raw_addend is None else float(raw_addend)
            unit = str(row.get("unit") or "").replace('"', "'")
            lines.append(
                f" SG_ {name} : {start}|{length}@{endian}{sign} "
                f'({factor:g},{addend:g}) [0|0] "{unit}" ECU'
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument(
        "--bolt", help="The configured working-tree URI; other endpoints are refused"
    )
    result.add_argument("--json", action="store_true")
    subparsers = result.add_subparsers(dest="command", required=True)

    dtc = subparsers.add_parser("dtc", help="show ROM and source claims for a DTC")
    dtc.add_argument("code")
    dtc.add_argument(
        "--details",
        action="store_true",
        help="include complete factory DTC detail fragment text",
    )
    dtc.add_argument(
        "--all-mentions",
        action="store_true",
        help="include secondary DTC mentions in addition to primary procedures",
    )

    dtc_search = subparsers.add_parser(
        "dtc-search",
        help="find factory DTC definitions by code or semantic title",
    )
    dtc_search.add_argument("term")
    dtc_search.add_argument("--limit", type=nonnegative_int, default=100)

    monitor = subparsers.add_parser("monitor", help="find diagnostic parameters and requests")
    monitor.add_argument("term")
    monitor.add_argument("--limit", type=nonnegative_int, default=100)

    can = subparsers.add_parser("can", help="find CAN signals and bindings")
    can.add_argument("term")
    can.add_argument("--limit", type=nonnegative_int, default=100)

    operation = subparsers.add_parser(
        "operation", help="list operation definitions without executing them"
    )
    operation.add_argument("term", nargs="?", default="")
    operation.add_argument("--limit", type=nonnegative_int, default=100)

    binding = subparsers.add_parser(
        "binding",
        help="list static firmware-to-diagnostic claims",
    )
    binding.add_argument("term", nargs="?", default="")
    binding.add_argument("--rom", default="")
    binding.add_argument("--limit", type=nonnegative_int, default=100)

    subparsers.add_parser("coverage", help="show source and ROM semantic coverage")

    conflicts = subparsers.add_parser(
        "conflicts", help="show conflicting parameter interpretations"
    )
    conflicts.add_argument("--limit", type=nonnegative_int, default=100)

    dbc = subparsers.add_parser("export-dbc", help="export hardware-verified CAN bindings only")
    dbc.add_argument("output", type=Path)
    return result


def _run_query_command(
    session: _QuerySession, args: argparse.Namespace
) -> list[dict[str, Any]] | None:
    if args.command == "dtc":
        code = canonical_dtc_code(args.code)
        if code is None:
            raise ValueError(f"invalid DTC code: {args.code!r}")
        return query_dtc(
            session,
            code,
            include_mentions=args.all_mentions,
            include_detail_text=args.details,
        )
    if args.command == "dtc-search":
        term = args.term.strip()
        return record_dicts(
            session.run(
                DTC_SEARCH_QUERY,
                term=term,
                phrases=semantic_search_phrases(term),
                aliases=dtc_search_aliases(term),
                limit=args.limit,
            )
        )
    if args.command == "monitor":
        term = args.term.strip()
        identifier = canonical_monitor_identifier(args.term)
        return clean_optional_evidence(
            record_dicts(
                session.run(
                    MONITOR_QUERY,
                    term=term,
                    identifier=identifier or "",
                    is_identifier=identifier is not None,
                    phrases=semantic_search_phrases(term),
                    aliases=semantic_search_aliases(term),
                    limit=args.limit,
                )
            )
        )
    if args.command == "can":
        term = args.term.strip()
        can_id = canonical_can_identifier(args.term)
        return filter_can_evidence(
            record_dicts(
                session.run(
                    CAN_QUERY,
                    term=term,
                    can_id=can_id or term,
                    phrases=semantic_search_phrases(term),
                    aliases=semantic_search_aliases(term),
                    limit=args.limit,
                )
            ),
            can_id,
        )
    return _run_misc_command(session, args)


def _run_misc_command(
    session: _QuerySession, args: argparse.Namespace
) -> list[dict[str, Any]] | None:
    if args.command == "operation":
        term = args.term.strip()
        return record_dicts(
            session.run(
                OPERATION_QUERY,
                term=term,
                kind_term=canonical_operation_kind(term),
                phrases=semantic_search_phrases(term),
                aliases=semantic_search_aliases(term),
                limit=args.limit,
            )
        )
    if args.command == "binding":
        identifier = canonical_binding_identifier(args.term)
        return record_dicts(
            session.run(
                STATIC_BINDING_QUERY,
                term=args.term.strip(),
                identifier=identifier or "",
                is_identifier=identifier is not None,
                rom=args.rom.strip(),
                limit=args.limit,
            )
        )
    if args.command == "coverage":
        rows = [
            {"section": "ROM coverage", **row} for row in record_dicts(session.run(COVERAGE_QUERY))
        ]
        rows.extend(
            {"section": "Source coverage", **row}
            for row in record_dicts(session.run(SOURCE_COVERAGE_QUERY))
        )
        return rows
    if args.command == "conflicts":
        return conflicting_interpretations(
            record_dicts(session.run(CONFLICT_QUERY)),
            args.limit,
        )
    if args.command == "export-dbc":
        rows = record_dicts(session.run(DBC_QUERY))
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(render_dbc(rows), encoding="utf-8")
        print(f"Wrote {output} with {len(rows)} hardware-verified signal bindings")
        return None
    raise ValueError(f"unsupported command: {args.command!r}")


def _validate_bolt(bolt: str | None) -> None:
    if bolt is not None and bolt != instance.uri():
        raise ValueError("--bolt must match the configured working-tree kb instance")


def main() -> int:
    args = parser().parse_args()
    try:
        from neo4j.exceptions import DriverError, Neo4jError  # noqa: PLC0415
    except ImportError:
        print(
            "neo4j package is required; run with `uv run python tools/diagnostics/query.py`",
            file=sys.stderr,
        )
        return 1

    try:
        _validate_bolt(args.bolt)
        with reader.session() as session:
            rows = _run_query_command(session, args)
    except (DriverError, Neo4jError, OSError, ValueError, repo.KbError) as error:
        print(error, file=sys.stderr)
        return 1

    if rows is None:
        return 0
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print_table(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
