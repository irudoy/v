"""Semantic multi-column table row assembly for ESM Data Monitor / Active Test / Work Support."""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.diagnostics._extract_esm_items import (  # noqa: E402
    data_monitor_row_groups,
    first_column_rows,
    grouped_table_boundaries,
    remove_semantic_column_overlap,
    standalone_active_test_items,
    unit_value,
)
from tools.diagnostics._extract_esm_layout import (  # noqa: E402
    clean_semantic_value,
    semantic_cell_text,
    semantic_keywords,
    semantic_table_data_start,
    semantic_table_end,
    table_layout,
)
from tools.diagnostics._extract_esm_paragraphs import (  # noqa: E402
    ColumnScan,
    closest_row_group,
    semantic_column_paragraphs,
    status_reference_paragraphs,
)
from tools.diagnostics._extract_esm_schema import (  # noqa: E402
    join_table_text,
    page_sidebar_start,
    row_int,
    strip_page_sidebar,
)


@dataclass(frozen=True)
class _TableContext:
    lines: list[str]
    kind: str
    width: int
    rows: list[dict[str, object]]
    anchors: list[int]
    groups: list[list[int]]
    boundaries: list[int]
    layout: list[tuple[str, int, int | None]]
    data_start: int
    table_end: int
    reference_value_table: bool
    operation_value_table: bool
    operation_condition_column: tuple[int, int | None] | None


@dataclass(frozen=True)
class _ParagraphSpan:
    field: str
    start: int
    end: int
    value: str
    group_hint: int | None


def _filter_active_test_rows(
    lines: list[str], rows: list[dict[str, object]]
) -> tuple[list[dict[str, object]], int]:
    standalone_lines = set(standalone_active_test_items(lines))
    terminators = [
        index
        for index, line in enumerate(lines)
        if re.sub(r"\s+", " ", line.strip()).upper() in {"ECU IDENTIFICATION", "STANDARD VALUE"}
    ]
    table_cutoff = min(terminators) if terminators else len(lines)
    filtered = [
        row
        for row in rows
        if row_int(row, "start_line") not in standalone_lines
        and row_int(row, "start_line") < table_cutoff
    ]
    return filtered, table_cutoff


def _refine_active_test_boundaries(
    lines: list[str],
    header_index: int,
    anchors: list[int],
    boundaries: list[int],
    description_start: int,
) -> list[int]:
    row_starts = []
    for index, anchor in enumerate(anchors):
        lower = header_index + 1 if index == 0 else anchors[index - 1] + 1
        candidates = [
            line_index
            for line_index in range(lower, anchor + 1)
            if re.match(
                r"(?i)^(?:this (?:test|item)|the active test)\b",
                join_table_text([strip_page_sidebar(lines[line_index])[description_start:]]),
            )
        ]
        row_starts.append(candidates[-1] if candidates else boundaries[index])
    if all(left < right for left, right in pairwise(row_starts)):
        return [*row_starts, boundaries[-1]]
    return boundaries


def _build_table_context(text: str, kind: str, width: int) -> _TableContext | None:
    lines = text.splitlines()
    sidebar_start = page_sidebar_start(lines)
    lines = [strip_page_sidebar(line, sidebar_start) for line in lines]
    rows = first_column_rows("\n".join(lines), width)
    if not rows:
        return None
    table_cutoff = len(lines)
    if kind == "active_test":
        rows, table_cutoff = _filter_active_test_rows(lines, rows)
        if not rows:
            return None
    header_index, layout = table_layout(lines, kind, rows, width)
    first_start = row_int(rows[0], "start_line")
    data_start = semantic_table_data_start(lines, header_index, first_start)
    if layout and layout[0] == ("name", 0, 0):
        data_start = max(data_start, first_start + 1)
    anchors = [row_int(row, "start_line") for row in rows]
    table_end = min(semantic_table_end(lines, rows), table_cutoff)
    groups = (
        data_monitor_row_groups(rows)
        if kind == "data_monitor"
        else [[index] for index in range(len(rows))]
    )
    boundaries = grouped_table_boundaries(rows, groups, header_index, table_end)
    boundaries[0] = data_start
    if kind == "active_test" and len(layout) == 2 and layout[1][0] == "description":
        boundaries = _refine_active_test_boundaries(
            lines, header_index, anchors, boundaries, layout[1][1]
        )
    reference_value_table = any(
        re.search(r"\bREFERENCE VALUE(?:\s+IN)?\b", line, re.IGNORECASE)
        for line in lines[header_index:first_start]
    )
    operation_value_table = (
        kind == "active_test"
        and len(layout) >= 3
        and re.search(r"\bOPERATION(?:\s+ITEM)?\b", lines[header_index], re.IGNORECASE) is not None
    )
    operation_condition_column = next(
        ((start, end) for field, start, end in layout if field == "conditions"),
        None,
    )
    return _TableContext(
        lines=lines,
        kind=kind,
        width=width,
        rows=rows,
        anchors=anchors,
        groups=groups,
        boundaries=boundaries,
        layout=layout,
        data_start=data_start,
        table_end=table_end,
        reference_value_table=reference_value_table,
        operation_value_table=operation_value_table,
        operation_condition_column=operation_condition_column,
    )


def _best_aligned_group(
    ctx: _TableContext,
    aligned_groups: list[int],
    span: _ParagraphSpan,
) -> int:
    center = (span.start + span.end) / 2
    return max(
        set(aligned_groups),
        key=lambda candidate: (
            aligned_groups.count(candidate),
            -abs(
                (
                    row_int(ctx.rows[ctx.groups[candidate][0]], "start_line")
                    + row_int(ctx.rows[ctx.groups[candidate][-1]], "start_line")
                )
                / 2
                - center
            ),
            -candidate,
        ),
    )


def _find_prefix_next_group(
    ctx: _TableContext,
    span: _ParagraphSpan,
    start_boundary_group: int | None,
    assigned: defaultdict[int, list[str]],
) -> int | None:
    if (
        start_boundary_group is None
        or start_boundary_group + 1 >= len(ctx.groups)
        or span.start != ctx.boundaries[start_boundary_group + 1] - 1
        or span.start in set(ctx.anchors)
        or start_boundary_group not in assigned
        or (ctx.kind != "data_monitor" and span.value.startswith("•"))
    ):
        return None
    if (
        ctx.operation_value_table
        and span.field == "description"
        and span.value.upper() == "OFF"
        and row_int(ctx.rows[ctx.groups[start_boundary_group + 1][0]], "start_line") - span.start
        > 1
    ):
        return None
    previous_keywords = semantic_keywords(join_table_text(assigned[start_boundary_group]))
    current_keywords = semantic_keywords(span.value)
    if (
        previous_keywords
        and current_keywords
        and (
            (
                ctx.kind == "work_support"
                and span.field == "description"
                and not span.value.startswith("•")
            )
            or previous_keywords.isdisjoint(current_keywords)
        )
    ):
        return start_boundary_group + 1
    return None


def _find_operation_name_group(
    ctx: _TableContext,
    span: _ParagraphSpan,
    boundary_groups: list[int],
    operation_signals: list[str],
) -> int | None:
    if not (
        (ctx.kind == "work_support" and span.field == "conditions")
        or (ctx.operation_value_table and span.field == "description")
    ):
        return None
    value_keywords = semantic_keywords(span.value)
    name_scores: list[tuple[int, int]] = []
    for candidate, group in enumerate(ctx.groups):
        name_keywords = {
            keyword
            for row_index in group
            for keyword in semantic_keywords(str(ctx.rows[row_index]["name"]))
        }
        score = sum(
            any(
                keyword == name_keyword
                or (
                    len(keyword) >= 3 and len(name_keyword) >= 3 and keyword[:3] == name_keyword[:3]
                )
                for name_keyword in name_keywords
            )
            for keyword in value_keywords
        )
        if score >= 2:
            name_scores.append((score, candidate))
    if not name_scores:
        return None
    best_score = max(score for score, _ in name_scores)
    chosen = min(
        (candidate for score, candidate in name_scores if score == best_score),
        key=lambda candidate: abs(
            row_int(ctx.rows[ctx.groups[candidate][0]], "start_line") - (span.start + span.end) / 2
        ),
    )
    if (
        boundary_groups
        and chosen < boundary_groups[0]
        and any(signal.upper() in {"ON", "OFF"} for signal in operation_signals)
    ):
        return None
    return chosen


def _continues_previous_group(
    ctx: _TableContext,
    span: _ParagraphSpan,
    start_boundary_group: int | None,
    previous: tuple[int | None, str],
    operation_signals: list[str],
) -> bool:
    previous_assigned_group, previous_paragraph_value = previous
    if (
        previous_assigned_group is None
        or start_boundary_group is None
        or start_boundary_group != previous_assigned_group + 1
    ):
        return False
    next_group_anchor = row_int(ctx.rows[ctx.groups[start_boundary_group][0]], "start_line")
    if span.start >= next_group_anchor:
        return False
    if (
        ctx.kind in {"active_test", "work_support"}
        and (
            (ctx.kind == "work_support" and span.field in {"description", "usage", "conditions"})
            or (ctx.kind == "active_test" and span.field == "description")
        )
        and span.value.startswith("•")
        and previous_paragraph_value.startswith("•")
    ):
        return True
    if ctx.kind != "active_test":
        return False
    return bool(
        (
            span.field == "conditions"
            and span.value.startswith("•")
            and not re.match(r"^•\s*(?:Engine|Ignition switch)\s*:", span.value, re.IGNORECASE)
        )
        or (
            span.field == "usage"
            and span.value.startswith("•")
            and not re.match(
                r"^•\s*(?:Harness and connectors|Perform)\b", span.value, re.IGNORECASE
            )
        )
        or (
            ctx.operation_value_table
            and span.field == "description"
            and operation_signals
            and operation_signals[0].upper() == "OFF"
            and re.match(r"^Stops?\b", span.value, re.IGNORECASE) is not None
        )
        or (
            span.field == "conditions"
            and len(span.value) <= 24
            and len(previous_paragraph_value) <= 24
            and not span.value.startswith("•")
            and not previous_paragraph_value.startswith("•")
            and not span.value.upper().startswith("ORIGIN")
            and (not ctx.operation_value_table or span.end == next_group_anchor - 1)
        )
    )


def _extract_operation_signals(ctx: _TableContext, span: _ParagraphSpan) -> list[str]:
    if not ctx.operation_value_table or ctx.operation_condition_column is None:
        return []
    col_start, col_end = ctx.operation_condition_column
    signals: list[str] = []
    for line_index in range(span.start, span.end + 1):
        cleaned = clean_semantic_value(
            semantic_cell_text(ctx.lines[line_index], "conditions", col_start, col_end)
        )
        if cleaned:
            signals.append(cleaned)
    return signals


def _assign_field_paragraphs(
    ctx: _TableContext,
    field: str,
    paragraphs: list[tuple[int, int, str, int | None]],
    semantic_line_groups: dict[int, int],
) -> dict[int, str]:
    assigned: defaultdict[int, list[str]] = defaultdict(list)
    prior_field_line_groups = dict(semantic_line_groups)
    previous_assigned_group: int | None = None
    previous_paragraph_value = ""
    for paragraph_start, paragraph_end, value, group_hint in paragraphs:
        span = _ParagraphSpan(field, paragraph_start, paragraph_end, value, group_hint)
        exact_aligned = [
            prior_field_line_groups[idx]
            for idx in range(paragraph_start, paragraph_end + 1)
            if idx in prior_field_line_groups
        ]
        neighbor_aligned = (
            []
            if exact_aligned
            else [
                prior_field_line_groups[idx]
                for idx in (paragraph_start - 1, paragraph_end + 1)
                if idx in prior_field_line_groups
            ]
        )
        boundary_groups = [
            g
            for g in range(len(ctx.groups))
            if ctx.boundaries[g] <= paragraph_start < ctx.boundaries[g + 1]
            and ctx.boundaries[g] <= paragraph_end < ctx.boundaries[g + 1]
        ]
        start_boundary = next(
            (
                g
                for g in range(len(ctx.groups))
                if ctx.boundaries[g] <= paragraph_start < ctx.boundaries[g + 1]
            ),
            None,
        )
        operation_signals = _extract_operation_signals(ctx, span)
        prefix_next = _find_prefix_next_group(ctx, span, start_boundary, assigned)
        op_name_group = _find_operation_name_group(ctx, span, boundary_groups, operation_signals)
        continues = _continues_previous_group(
            ctx,
            span,
            start_boundary,
            (previous_assigned_group, previous_paragraph_value),
            operation_signals,
        )
        if exact_aligned:
            group_index = _best_aligned_group(ctx, exact_aligned, span)
        elif op_name_group is not None:
            group_index = op_name_group
        elif ctx.kind == "data_monitor" and group_hint is not None:
            group_index = group_hint
        elif continues and previous_assigned_group is not None:
            group_index = previous_assigned_group
        elif prefix_next is not None:
            group_index = prefix_next
        elif boundary_groups:
            group_index = boundary_groups[0]
        elif neighbor_aligned:
            group_index = _best_aligned_group(ctx, neighbor_aligned, span)
        else:
            group_index = closest_row_group(ctx.rows, ctx.groups, paragraph_start, paragraph_end)
        assigned[group_index].append(value)
        previous_assigned_group = group_index
        previous_paragraph_value = value
        for line_index in range(paragraph_start, paragraph_end + 1):
            semantic_line_groups.setdefault(line_index, group_index)
    return {group_index: join_table_text(values) for group_index, values in assigned.items()}


def _collect_paragraph_values(ctx: _TableContext) -> dict[str, dict[int, str]]:
    if ctx.kind not in {"data_monitor", "active_test", "work_support"}:
        return {}
    paragraph_values: dict[str, dict[int, str]] = {}
    semantic_line_groups: dict[int, int] = {}
    semantic_layout = (
        sorted(
            ctx.layout,
            key=lambda col: {"description": 0, "conditions": 1, "usage": 2}.get(col[0], 3),
        )
        if ctx.operation_value_table
        else ctx.layout
    )
    anchor_set = set(ctx.anchors)
    for field, start, end in semantic_layout:
        if field in {"name", "unit"}:
            continue
        paragraphs = (
            status_reference_paragraphs(ctx.lines, start, end, ctx.data_start, ctx.table_end)
            if (ctx.kind == "data_monitor" and field == "remarks" and ctx.reference_value_table)
            else None
        )
        if paragraphs is None:
            paragraphs = semantic_column_paragraphs(
                ColumnScan(
                    lines=ctx.lines,
                    field=field,
                    start=start,
                    end=end,
                    first_line=ctx.data_start,
                    last_line=ctx.table_end,
                    rows=ctx.rows,
                    groups=ctx.groups,
                    boundaries=ctx.boundaries,
                    anchor_lines=anchor_set,
                    split_short_conditions=ctx.operation_value_table,
                )
            )
        if paragraphs:
            paragraph_values[field] = _assign_field_paragraphs(
                ctx, field, paragraphs, semantic_line_groups
            )
    return paragraph_values


def _assemble_group_rows(
    ctx: _TableContext, paragraph_values: dict[str, dict[int, str]]
) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for group_index, group in enumerate(ctx.groups):
        block = [
            strip_page_sidebar(line)
            for line in ctx.lines[ctx.boundaries[group_index] : ctx.boundaries[group_index + 1]]
            if not line.lstrip().startswith("Revision:")
        ]
        shared_values = {"description": "", "remarks": "", "conditions": "", "usage": ""}
        shared_unit = ""
        for field, start, end in ctx.layout:
            if field == "name":
                continue
            if field == "unit":
                unit_text = " ".join(
                    re.sub(
                        r"\s+",
                        " ",
                        (line[start:end] if end is not None else line[start:]).strip(),
                    )
                    for line in block
                    if (line[start:end] if end is not None else line[start:]).strip()
                )
                shared_unit = unit_value(unit_text)
                continue
            if field in paragraph_values:
                shared_values[field] = paragraph_values[field].get(group_index, "")
                continue
            parts = [semantic_cell_text(line, field, start, end) for line in block]
            shared_values[field] = join_table_text(parts)
            if (
                shared_values[field]
                and len(shared_values[field]) < 3
                and shared_values[field].upper() not in {"ON", "OK", "NG", "HI", "LO"}
            ):
                shared_values[field] = ""
        if not paragraph_values and not any(
            shared_values[field] for field in ("description", "remarks", "conditions", "usage")
        ):
            semantic_start = next(
                (start for field, start, _end in ctx.layout if field not in {"name", "unit"}),
                ctx.width,
            )
            shared_values["description"] = join_table_text(
                clean_semantic_value(line[semantic_start:]) for line in block
            )
        shared_values["description"] = remove_semantic_column_overlap(
            shared_values["description"], shared_values["remarks"]
        )
        result.extend(
            {
                "name": str(ctx.rows[row_index]["name"]),
                "unit": str(ctx.rows[row_index]["unit"]) or shared_unit,
                **shared_values,
            }
            for row_index in group
        )
    return result


def _propagate_side_pairs(result: list[dict[str, str]]) -> None:
    for left, right in pairwise(result):
        left_key = re.sub(r"\b(?:L|LH|R|RH)\b$", "SIDE", left["name"].upper())
        right_key = re.sub(r"\b(?:L|LH|R|RH)\b$", "SIDE", right["name"].upper())
        if left_key == right_key and left_key != left["name"].upper():
            for field in ("description", "remarks", "conditions", "usage"):
                if left[field] and not right[field]:
                    right[field] = left[field]
                elif right[field] and not left[field]:
                    left[field] = right[field]


def semantic_table_rows(text: str, kind: str, width: int) -> list[dict[str, str]]:
    ctx = _build_table_context(text, kind, width)
    if ctx is None:
        return []
    paragraph_values = _collect_paragraph_values(ctx)
    result = _assemble_group_rows(ctx, paragraph_values)
    _propagate_side_pairs(result)
    return result
