"""Paragraph segmentation and row-group alignment for ESM semantic tables."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.diagnostics._extract_esm_layout import (  # noqa: E402
    clean_semantic_value,
    semantic_cell_text,
    semantic_keywords,
    semantic_prefix,
    semantic_text_continues,
    semantic_text_is_terminal,
)
from tools.diagnostics._extract_esm_schema import (  # noqa: E402
    HEADER_NAMES,
    join_table_text,
    row_int,
    strip_page_sidebar,
)


@dataclass(frozen=True)
class ColumnScan:
    lines: list[str]
    field: str
    start: int
    end: int | None
    first_line: int
    last_line: int
    rows: list[dict[str, object]]
    groups: list[list[int]]
    boundaries: list[int]
    anchor_lines: set[int]
    split_short_conditions: bool = False


def semantic_column_paragraphs(scan: ColumnScan) -> list[tuple[int, int, str, int | None]]:
    lines = scan.lines
    field = scan.field
    start = scan.start
    end = scan.end
    groups = scan.groups
    boundaries = scan.boundaries
    anchor_lines = scan.anchor_lines
    paragraphs: list[tuple[int, int, str, int | None]] = []
    current_start: int | None = None
    current_end = 0
    current_parts: list[str] = []
    current_group: int | None = None
    current_hint: int | None = None
    previous_value = ""
    previous_index: int | None = None
    for index in range(scan.first_line, scan.last_line):
        line = strip_page_sidebar(lines[index])
        value = clean_semantic_value(semantic_cell_text(line, field, start, end))
        if not value or value.upper() in HEADER_NAMES or not re.search(r"[A-Za-z0-9]", value):
            continue
        line_group = next(
            (
                group_index
                for group_index in range(len(groups))
                if boundaries[group_index] <= index < boundaries[group_index + 1]
            ),
            len(groups) - 1,
        )
        blank_gap = bool(
            previous_index is not None
            and any(
                not re.search(
                    r"[A-Za-z0-9]",
                    clean_semantic_value(
                        semantic_cell_text(strip_page_sidebar(lines[gap]), field, start, end)
                    ),
                )
                for gap in range(previous_index + 1, index)
            )
        )
        continuation = semantic_text_continues(previous_value, value) and (
            not blank_gap or (previous_index is not None and index - previous_index <= 4)
        )
        starts_paragraph = (
            current_start is None
            or value.startswith("•")
            or (
                scan.split_short_conditions
                and field == "conditions"
                and not continuation
                and len(value) <= 24
                and len(previous_value) <= 24
            )
            or (field == "conditions" and index in anchor_lines and index != current_start)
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
                    (current_start, current_end, join_table_text(current_parts), current_hint)
                )
            target_hint = _next_group_hint(scan, line_group, index, value)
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
            (current_start, current_end, join_table_text(current_parts), current_hint)
        )
    return [paragraph for paragraph in paragraphs if paragraph[2]]


def _next_group_hint(scan: ColumnScan, line_group: int, index: int, value: str) -> int | None:
    if (
        line_group + 1 >= len(scan.groups)
        or index != scan.boundaries[line_group + 1] - 1
        or index in scan.anchor_lines
    ):
        return None
    current_keywords = semantic_keywords(value)
    next_group_keywords = {
        keyword
        for row_index in scan.groups[line_group + 1]
        for keyword in semantic_keywords(str(scan.rows[row_index]["name"]))
    }
    if current_keywords.intersection(next_group_keywords):
        return line_group + 1
    next_anchor = row_int(scan.rows[scan.groups[line_group + 1][0]], "start_line")
    for probe_index in range(index + 1, min(scan.last_line, next_anchor + 3)):
        probe_value = clean_semantic_value(
            semantic_cell_text(
                strip_page_sidebar(scan.lines[probe_index]),
                scan.field,
                scan.start,
                scan.end,
            )
        )
        if not probe_value:
            continue
        current_prefix = semantic_prefix(value)
        if len(current_prefix) == 3 and semantic_prefix(probe_value) == current_prefix:
            return line_group + 1
        break
    return None


def _collect_status_values(
    lines: list[str],
    start: int,
    end: int | None,
    first_line: int,
    last_line: int,
) -> list[tuple[int, str]] | None:
    values: list[tuple[int, str]] = []
    for index in range(first_line, last_line):
        value = semantic_cell_text(strip_page_sidebar(lines[index]), "remarks", start, end)
        value = re.sub(r"\s+", " ", value.strip()).upper()
        if not value or not re.search(r"[A-Z0-9]", value):
            continue
        if value not in {"AUTO", "OFF", "ON"}:
            return None
        values.append((index, value))
    return values or None


def status_reference_paragraphs(
    lines: list[str],
    start: int,
    end: int | None,
    first_line: int,
    last_line: int,
) -> list[tuple[int, int, str, int | None]] | None:
    values = _collect_status_values(lines, start, end, first_line, last_line)
    if values is None:
        return None

    paragraphs: list[tuple[int, int, str, int | None]] = []
    current: list[tuple[int, str]] = []

    def flush() -> None:
        if not current:
            return
        paragraphs.append(
            (current[0][0], current[-1][0], " ".join(value for _index, value in current), None)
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
        first = row_int(rows[group[0]], "start_line")
        last = row_int(rows[group[-1]], "start_line")
        if paragraph_end < first:
            distance = first - paragraph_end
        elif paragraph_start > last:
            distance = paragraph_start - last
        else:
            distance = 0
        center = (first + last) / 2
        candidates.append((distance, abs(paragraph_center - center), index))
    return min(candidates)[2]
