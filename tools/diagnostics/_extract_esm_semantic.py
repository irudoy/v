"""Semantic multi-column table row assembly for ESM Data Monitor / Active Test / Work Support."""

from __future__ import annotations

from collections import defaultdict
import os
import re
import sys

_DIAG_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIAG_DIR not in sys.path:
    sys.path.insert(0, _DIAG_DIR)

from _extract_esm_items import (  # noqa: E402
    data_monitor_row_groups,
    first_column_rows,
    grouped_table_boundaries,
    remove_semantic_column_overlap,
    standalone_active_test_items,
    unit_value,
)
from _extract_esm_layout import (  # noqa: E402
    clean_semantic_value,
    semantic_cell_text,
    semantic_keywords,
    semantic_table_data_start,
    semantic_table_end,
    table_layout,
)
from _extract_esm_paragraphs import (  # noqa: E402
    closest_row_group,
    semantic_column_paragraphs,
    status_reference_paragraphs,
)
from _extract_esm_schema import (  # noqa: E402
    join_table_text,
    page_sidebar_start,
    strip_page_sidebar,
)


def semantic_table_rows(
    text: str, kind: str, width: int
) -> list[dict[str, str]]:
    lines = text.splitlines()
    sidebar_start = page_sidebar_start(lines)
    lines = [
        strip_page_sidebar(line, sidebar_start)
        for line in lines
    ]
    rows = first_column_rows("\n".join(lines), width)
    if not rows:
        return []
    table_cutoff = len(lines)
    if kind == "active_test":
        standalone_lines = set(standalone_active_test_items(lines))
        terminators = [
            index
            for index, line in enumerate(lines)
            if re.sub(r"\s+", " ", line.strip()).upper()
            in {"ECU IDENTIFICATION", "STANDARD VALUE"}
        ]
        if terminators:
            table_cutoff = min(terminators)
        rows = [
            row
            for row in rows
            if (
                int(row["start_line"]) not in standalone_lines
                and int(row["start_line"]) < table_cutoff
            )
        ]
        if not rows:
            return []
    header_index, layout = table_layout(lines, kind, rows, width)
    data_start = semantic_table_data_start(
        lines,
        header_index,
        int(rows[0]["start_line"]),
    )
    if layout and layout[0] == ("name", 0, 0):
        data_start = max(data_start, int(rows[0]["start_line"]) + 1)
    anchors = [int(row["start_line"]) for row in rows]
    table_end = min(semantic_table_end(lines, rows), table_cutoff)
    groups = (
        data_monitor_row_groups(rows)
        if kind == "data_monitor"
        else [[index] for index in range(len(rows))]
    )
    boundaries = grouped_table_boundaries(
        rows,
        groups,
        header_index,
        table_end,
    )
    boundaries[0] = data_start
    if (
        kind == "active_test"
        and len(layout) == 2
        and layout[1][0] == "description"
    ):
        description_start = layout[1][1]
        row_starts = []
        for index, anchor in enumerate(anchors):
            lower = header_index + 1 if index == 0 else anchors[index - 1] + 1
            candidates = []
            for line_index in range(lower, anchor + 1):
                candidate = join_table_text(
                    [strip_page_sidebar(lines[line_index])[description_start:]]
                )
                if re.match(
                    r"(?i)^(?:this (?:test|item)|the active test)\b",
                    candidate,
                ):
                    candidates.append(line_index)
            row_starts.append(candidates[-1] if candidates else boundaries[index])
        if all(
            left < right for left, right in zip(row_starts, row_starts[1:])
        ):
            boundaries = row_starts + [boundaries[-1]]

    paragraph_values: dict[str, dict[int, str]] = {}
    semantic_line_groups: dict[int, int] = {}
    reference_value_table = any(
        re.search(r"\bREFERENCE VALUE(?:\s+IN)?\b", line, re.IGNORECASE)
        for line in lines[header_index : int(rows[0]["start_line"])]
    )
    operation_value_table = (
        kind == "active_test"
        and len(layout) >= 3
        and re.search(
            r"\bOPERATION(?:\s+ITEM)?\b",
            lines[header_index],
            re.IGNORECASE,
        )
        is not None
    )
    operation_condition_column = next(
        (
            (start, end)
            for field, start, end in layout
            if field == "conditions"
        ),
        None,
    )
    if kind in {"data_monitor", "active_test", "work_support"}:
        semantic_layout = (
            sorted(
                layout,
                key=lambda column: {
                    "description": 0,
                    "conditions": 1,
                    "usage": 2,
                }.get(column[0], 3),
            )
            if operation_value_table
            else layout
        )
        for field, start, end in semantic_layout:
            if field in {"name", "unit"}:
                continue
            paragraphs = (
                status_reference_paragraphs(
                    lines,
                    start,
                    end,
                    data_start,
                    table_end,
                )
                if (
                    kind == "data_monitor"
                    and field == "remarks"
                    and reference_value_table
                )
                else None
            )
            if paragraphs is None:
                paragraphs = semantic_column_paragraphs(
                    lines,
                    field,
                    start,
                    end,
                    data_start,
                    table_end,
                    rows,
                    groups,
                    boundaries,
                    set(anchors),
                    operation_value_table,
                )
            if not paragraphs:
                continue
            assigned: defaultdict[int, list[str]] = defaultdict(list)
            prior_field_line_groups = dict(semantic_line_groups)
            previous_assigned_group: int | None = None
            previous_paragraph_value = ""
            for paragraph_start, paragraph_end, value, group_hint in paragraphs:
                exact_aligned_groups = [
                    prior_field_line_groups[line_index]
                    for line_index in range(
                        paragraph_start,
                        paragraph_end + 1,
                    )
                    if line_index in prior_field_line_groups
                ]
                neighbor_aligned_groups = []
                if not exact_aligned_groups:
                    neighbor_aligned_groups = [
                        prior_field_line_groups[line_index]
                        for line_index in (
                            paragraph_start - 1,
                            paragraph_end + 1,
                        )
                        if line_index in prior_field_line_groups
                    ]
                boundary_groups = [
                    group_index
                    for group_index in range(len(groups))
                    if (
                        boundaries[group_index]
                        <= paragraph_start
                        < boundaries[group_index + 1]
                        and boundaries[group_index]
                        <= paragraph_end
                        < boundaries[group_index + 1]
                    )
                ]
                start_boundary_group = next(
                    (
                        group_index
                        for group_index in range(len(groups))
                        if (
                            boundaries[group_index]
                            <= paragraph_start
                            < boundaries[group_index + 1]
                        )
                    ),
                    None,
                )
                operation_signals = (
                    [
                        clean_semantic_value(
                            semantic_cell_text(
                                lines[line_index],
                                "conditions",
                                operation_condition_column[0],
                                operation_condition_column[1],
                            )
                        )
                        for line_index in range(
                            paragraph_start,
                            paragraph_end + 1,
                        )
                        if clean_semantic_value(
                            semantic_cell_text(
                                lines[line_index],
                                "conditions",
                                operation_condition_column[0],
                                operation_condition_column[1],
                            )
                        )
                    ]
                    if operation_value_table
                    and operation_condition_column is not None
                    else []
                )
                prefix_next_group = None
                if (
                    start_boundary_group is not None
                    and start_boundary_group + 1 < len(groups)
                    and paragraph_start
                    == boundaries[start_boundary_group + 1] - 1
                    and paragraph_start not in set(anchors)
                    and start_boundary_group in assigned
                    and (
                        kind == "data_monitor"
                        or not value.startswith("•")
                    )
                    and not (
                        operation_value_table
                        and field == "description"
                        and value.upper() == "OFF"
                        and (
                            int(
                                rows[
                                    groups[start_boundary_group + 1][0]
                                ]["start_line"]
                            )
                            - paragraph_start
                            > 1
                        )
                    )
                ):
                    previous_keywords = semantic_keywords(
                        join_table_text(assigned[start_boundary_group])
                    )
                    current_keywords = semantic_keywords(value)
                    if (
                        previous_keywords
                        and current_keywords
                        and (
                            (
                                kind == "work_support"
                                and field == "description"
                                and not value.startswith("•")
                            )
                            or previous_keywords.isdisjoint(
                                current_keywords
                            )
                        )
                    ):
                        prefix_next_group = start_boundary_group + 1
                operation_name_group = None
                if (
                    (kind == "work_support" and field == "conditions")
                    or (
                        operation_value_table
                        and field == "description"
                    )
                ):
                    value_keywords = semantic_keywords(value)
                    name_scores = []
                    for candidate, group in enumerate(groups):
                        name_keywords = {
                            keyword
                            for row_index in group
                            for keyword in semantic_keywords(
                                str(rows[row_index]["name"])
                            )
                        }
                        score = sum(
                            any(
                                keyword == name_keyword
                                or (
                                    len(keyword) >= 3
                                    and len(name_keyword) >= 3
                                    and keyword[:3] == name_keyword[:3]
                                )
                                for name_keyword in name_keywords
                            )
                            for keyword in value_keywords
                        )
                        minimum_score = 2
                        if score >= minimum_score:
                            name_scores.append((score, candidate))
                    if name_scores:
                        best_score = max(score for score, _ in name_scores)
                        operation_name_group = min(
                            (
                                candidate
                                for score, candidate in name_scores
                                if score == best_score
                            ),
                            key=lambda candidate: abs(
                                int(
                                    rows[groups[candidate][0]][
                                        "start_line"
                                    ]
                                )
                                - (paragraph_start + paragraph_end) / 2
                            ),
                        )
                        if (
                            boundary_groups
                            and operation_name_group
                            < boundary_groups[0]
                            and any(
                                signal.upper() in {"ON", "OFF"}
                                for signal in operation_signals
                            )
                        ):
                            operation_name_group = None
                continue_bullet_group = (
                    previous_assigned_group is not None
                    and kind in {"active_test", "work_support"}
                    and (
                        (
                            kind == "work_support"
                            and field in {"description", "usage"}
                        )
                        or (
                            kind == "active_test"
                            and field == "description"
                        )
                        or (
                            kind == "work_support"
                            and field == "conditions"
                        )
                    )
                    and start_boundary_group
                    == previous_assigned_group + 1
                    and paragraph_start
                    < int(
                        rows[groups[start_boundary_group][0]][
                            "start_line"
                        ]
                    )
                    and value.startswith("•")
                    and previous_paragraph_value.startswith("•")
                )
                active_transition = (
                    previous_assigned_group is not None
                    and kind == "active_test"
                    and start_boundary_group
                    == previous_assigned_group + 1
                    and paragraph_start
                    < int(
                        rows[groups[start_boundary_group][0]][
                            "start_line"
                        ]
                    )
                )
                continue_active_condition_group = (
                    active_transition
                    and field == "conditions"
                    and value.startswith("•")
                    and not re.match(
                        r"^•\s*(?:Engine|Ignition switch)\s*:",
                        value,
                        re.IGNORECASE,
                    )
                )
                continue_active_usage_group = (
                    active_transition
                    and field == "usage"
                    and value.startswith("•")
                    and not re.match(
                        r"^•\s*(?:Harness and connectors|Perform)\b",
                        value,
                        re.IGNORECASE,
                    )
                )
                continue_active_description_group = (
                    active_transition
                    and operation_value_table
                    and field == "description"
                    and operation_signals
                    and operation_signals[0].upper() == "OFF"
                    and re.match(
                        r"^Stops?\b",
                        value,
                        re.IGNORECASE,
                    )
                    is not None
                )
                continue_short_value_group = (
                    previous_assigned_group is not None
                    and kind == "active_test"
                    and field == "conditions"
                    and start_boundary_group
                    == previous_assigned_group + 1
                    and paragraph_start
                    < int(
                        rows[groups[start_boundary_group][0]][
                            "start_line"
                        ]
                    )
                    and len(value) <= 24
                    and len(previous_paragraph_value) <= 24
                    and not value.startswith("•")
                    and not previous_paragraph_value.startswith("•")
                    and not value.upper().startswith("ORIGIN")
                    and (
                        not operation_value_table
                        or paragraph_end
                        == int(
                            rows[groups[start_boundary_group][0]][
                                "start_line"
                            ]
                        )
                        - 1
                    )
                )
                if exact_aligned_groups:
                    group_index = max(
                        set(exact_aligned_groups),
                        key=lambda candidate: (
                            exact_aligned_groups.count(candidate),
                            -abs(
                                (
                                    int(rows[groups[candidate][0]][
                                        "start_line"
                                    ])
                                    + int(rows[groups[candidate][-1]][
                                        "start_line"
                                    ])
                                )
                                / 2
                                - (paragraph_start + paragraph_end) / 2
                            ),
                            -candidate,
                        ),
                    )
                elif operation_name_group is not None:
                    group_index = operation_name_group
                elif (
                    kind == "data_monitor"
                    and group_hint is not None
                ):
                    group_index = group_hint
                elif (
                    continue_bullet_group
                    or continue_active_condition_group
                    or continue_active_usage_group
                    or continue_active_description_group
                    or continue_short_value_group
                ):
                    group_index = previous_assigned_group
                elif prefix_next_group is not None:
                    group_index = prefix_next_group
                elif boundary_groups:
                    group_index = boundary_groups[0]
                elif neighbor_aligned_groups:
                    group_index = max(
                        set(neighbor_aligned_groups),
                        key=lambda candidate: (
                            neighbor_aligned_groups.count(candidate),
                            -abs(
                                (
                                    int(rows[groups[candidate][0]][
                                        "start_line"
                                    ])
                                    + int(rows[groups[candidate][-1]][
                                        "start_line"
                                    ])
                                )
                                / 2
                                - (paragraph_start + paragraph_end) / 2
                            ),
                            -candidate,
                        ),
                    )
                else:
                    group_index = closest_row_group(
                        rows,
                        groups,
                        paragraph_start,
                        paragraph_end,
                    )
                assigned[group_index].append(value)
                previous_assigned_group = group_index
                previous_paragraph_value = value
                for line_index in range(
                    paragraph_start,
                    paragraph_end + 1,
                ):
                    semantic_line_groups.setdefault(
                        line_index,
                        group_index,
                    )
            paragraph_values[field] = {
                group_index: join_table_text(values)
                for group_index, values in assigned.items()
            }

    result = []
    for group_index, group in enumerate(groups):
        block = [
            strip_page_sidebar(line)
            for line in lines[
                boundaries[group_index] : boundaries[group_index + 1]
            ]
            if not line.lstrip().startswith("Revision:")
        ]
        shared_values = {
            "description": "",
            "remarks": "",
            "conditions": "",
            "usage": "",
        }
        shared_unit = ""
        for field, start, end in layout:
            if field == "name":
                continue
            if field == "unit":
                unit_text = " ".join(
                    re.sub(
                        r"\s+",
                        " ",
                        (
                            line[start:end]
                            if end is not None
                            else line[start:]
                        ).strip(),
                    )
                    for line in block
                    if (
                        line[start:end]
                        if end is not None
                        else line[start:]
                    ).strip()
                )
                shared_unit = unit_value(unit_text)
                continue
            if field in paragraph_values:
                shared_values[field] = paragraph_values[field].get(
                    group_index,
                    "",
                )
                continue
            parts = [
                semantic_cell_text(line, field, start, end)
                for line in block
            ]
            shared_values[field] = join_table_text(parts)
            if (
                shared_values[field]
                and len(shared_values[field]) < 3
                and shared_values[field].upper()
                not in {"ON", "OK", "NG", "HI", "LO"}
            ):
                shared_values[field] = ""
        if not paragraph_values and not any(
            shared_values[field]
            for field in ("description", "remarks", "conditions", "usage")
        ):
            semantic_start = next(
                (
                    start
                    for field, start, _end in layout
                    if field not in {"name", "unit"}
                ),
                width,
            )
            shared_values["description"] = join_table_text(
                clean_semantic_value(line[semantic_start:])
                for line in block
            )
        shared_values["description"] = remove_semantic_column_overlap(
            shared_values["description"],
            shared_values["remarks"],
        )
        for row_index in group:
            row = rows[row_index]
            result.append(
                {
                    "name": str(row["name"]),
                    "unit": str(row["unit"]) or shared_unit,
                    **shared_values,
                }
            )
    for left, right in zip(result, result[1:]):
        left_key = re.sub(
            r"\b(?:L|LH|R|RH)\b$",
            "SIDE",
            left["name"].upper(),
        )
        right_key = re.sub(
            r"\b(?:L|LH|R|RH)\b$",
            "SIDE",
            right["name"].upper(),
        )
        if left_key == right_key and left_key != left["name"].upper():
            for field in ("description", "remarks", "conditions", "usage"):
                if left[field] and not right[field]:
                    right[field] = left[field]
                elif right[field] and not left[field]:
                    left[field] = right[field]
    return result
