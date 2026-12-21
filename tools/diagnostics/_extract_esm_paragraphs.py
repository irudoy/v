"""Paragraph segmentation and row-group alignment for ESM semantic tables."""

from __future__ import annotations

import os
import re
import sys

_DIAG_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIAG_DIR not in sys.path:
    sys.path.insert(0, _DIAG_DIR)

from _extract_esm_layout import (  # noqa: E402
    clean_semantic_value,
    semantic_cell_text,
    semantic_keywords,
    semantic_prefix,
    semantic_text_continues,
    semantic_text_is_terminal,
)
from _extract_esm_schema import (  # noqa: E402
    HEADER_NAMES,
    join_table_text,
    strip_page_sidebar,
)


def semantic_column_paragraphs(
    lines: list[str],
    field: str,
    start: int,
    end: int | None,
    first_line: int,
    last_line: int,
    rows: list[dict[str, object]],
    groups: list[list[int]],
    boundaries: list[int],
    anchor_lines: set[int],
    split_short_conditions: bool = False,
) -> list[tuple[int, int, str, int | None]]:
    paragraphs = []
    current_start: int | None = None
    current_end = 0
    current_parts: list[str] = []
    current_group: int | None = None
    current_hint: int | None = None
    previous_value = ""
    previous_index: int | None = None
    for index in range(first_line, last_line):
        line = strip_page_sidebar(lines[index])
        value = semantic_cell_text(line, field, start, end)
        value = clean_semantic_value(value)
        if (
            not value
            or value.upper() in HEADER_NAMES
            or not re.search(r"[A-Za-z0-9]", value)
        ):
            continue
        line_group = next(
            (
                group_index
                for group_index in range(len(groups))
                if boundaries[group_index]
                <= index
                < boundaries[group_index + 1]
            ),
            len(groups) - 1,
        )
        blank_gap = bool(
            previous_index is not None
            and any(
                not re.search(
                    r"[A-Za-z0-9]",
                    clean_semantic_value(
                        semantic_cell_text(
                            strip_page_sidebar(lines[gap]),
                            field,
                            start,
                            end,
                        )
                    ),
                )
                for gap in range(previous_index + 1, index)
            )
        )
        continuation = semantic_text_continues(previous_value, value) and (
            not blank_gap
            or (
                previous_index is not None
                and index - previous_index <= 4
            )
        )
        starts_paragraph = (
            current_start is None
            or value.startswith("•")
            or (
                split_short_conditions
                and field == "conditions"
                and not continuation
                and len(value) <= 24
                and len(previous_value) <= 24
            )
            or (
                field == "conditions"
                and index in anchor_lines
                and index != current_start
            )
            or (
                not continuation
                and (
                    blank_gap
                    or semantic_text_is_terminal(previous_value)
                    or line_group != current_group
                    or (
                        previous_value.startswith("•")
                        and not value.startswith("•")
                        and re.match(r"^[A-Z]", value)
                    )
                    or (
                        current_group is not None
                        and current_group + 1 < len(groups)
                        and index == boundaries[current_group + 1] - 1
                    )
                )
            )
        )
        if starts_paragraph:
            if current_start is not None:
                paragraphs.append(
                    (
                        current_start,
                        current_end,
                        join_table_text(current_parts),
                        current_hint,
                    )
                )
            target_hint = None
            current_keywords = semantic_keywords(value)
            next_group_keywords = (
                {
                    keyword
                    for row_index in groups[line_group + 1]
                    for keyword in semantic_keywords(
                        str(rows[row_index]["name"])
                    )
                }
                if line_group + 1 < len(groups)
                else set()
            )
            next_group_semantic_prefix = False
            if (
                line_group + 1 < len(groups)
                and index == boundaries[line_group + 1] - 1
            ):
                next_anchor = int(
                    rows[groups[line_group + 1][0]]["start_line"]
                )
                for probe_index in range(
                    index + 1,
                    min(last_line, next_anchor + 3),
                ):
                    probe_value = clean_semantic_value(
                        semantic_cell_text(
                            strip_page_sidebar(lines[probe_index]),
                            field,
                            start,
                            end,
                        )
                    )
                    if not probe_value:
                        continue
                    current_prefix = semantic_prefix(value)
                    next_group_semantic_prefix = (
                        len(current_prefix) == 3
                        and semantic_prefix(probe_value) == current_prefix
                    )
                    break
            if (
                line_group + 1 < len(groups)
                and index == boundaries[line_group + 1] - 1
                and index not in anchor_lines
                and (
                    current_keywords.intersection(next_group_keywords)
                    or next_group_semantic_prefix
                )
            ):
                target_hint = line_group + 1
            current_start = index
            current_parts = [value]
            current_group = line_group
            current_hint = target_hint
        else:
            current_parts.append(value)
            current_group = line_group
        current_end = index
        previous_value = value
        previous_index = index
    if current_start is not None:
        paragraphs.append(
            (
                current_start,
                current_end,
                join_table_text(current_parts),
                current_hint,
            )
        )
    return [paragraph for paragraph in paragraphs if paragraph[2]]


def status_reference_paragraphs(
    lines: list[str],
    start: int,
    end: int | None,
    first_line: int,
    last_line: int,
) -> list[tuple[int, int, str, int | None]] | None:
    values = []
    for index in range(first_line, last_line):
        value = semantic_cell_text(
            strip_page_sidebar(lines[index]),
            "remarks",
            start,
            end,
        )
        value = re.sub(r"\s+", " ", value.strip()).upper()
        if not value or not re.search(r"[A-Z0-9]", value):
            continue
        if value not in {"AUTO", "OFF", "ON"}:
            return None
        values.append((index, value))
    if not values:
        return None

    paragraphs: list[tuple[int, int, str, int | None]] = []
    current: list[tuple[int, str]] = []

    def flush() -> None:
        if not current:
            return
        paragraphs.append(
            (
                current[0][0],
                current[-1][0],
                " ".join(value for _index, value in current),
                None,
            )
        )
        current.clear()

    for index, value in values:
        if value == "AUTO":
            flush()
            current.append((index, value))
            flush()
        elif value == "ON":
            flush()
            current.append((index, value))
        elif current and current[0][1] == "ON":
            current.append((index, value))
            flush()
        else:
            flush()
            current.append((index, value))
    flush()
    return paragraphs


def closest_row_group(
    rows: list[dict[str, object]],
    groups: list[list[int]],
    paragraph_start: int,
    paragraph_end: int,
) -> int:
    paragraph_center = (paragraph_start + paragraph_end) / 2
    candidates = []
    for index, group in enumerate(groups):
        first = int(rows[group[0]]["start_line"])
        last = int(rows[group[-1]]["start_line"])
        if paragraph_end < first:
            distance = first - paragraph_end
        elif paragraph_start > last:
            distance = paragraph_start - last
        else:
            distance = 0
        center = (first + last) / 2
        candidates.append((distance, abs(paragraph_center - center), index))
    return min(candidates)[2]
