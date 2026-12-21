"""Column geometry, table layout inference, and cell text extraction for ESM tables."""

from __future__ import annotations

import os
import re
import sys

_DIAG_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIAG_DIR not in sys.path:
    sys.path.insert(0, _DIAG_DIR)

from _extract_esm_items import repeated_section_heading  # noqa: E402
from _extract_esm_schema import (  # noqa: E402
    HEADER_NAMES,
    MODE_HEADING_RE,
    TABLE_COLUMN_PATTERNS,
    strip_page_sidebar,
)


def semantic_table_end(lines: list[str], rows: list[dict[str, object]]) -> int:
    last_anchor = int(rows[-1]["end_line"])
    previous_blank = False
    for index in range(last_anchor + 1, len(lines)):
        clean_line = strip_page_sidebar(lines[index])
        stripped = clean_line.strip()
        if not stripped:
            previous_blank = True
            continue
        indentation = len(clean_line) - len(clean_line.lstrip())
        if (
            "INFOID:" in stripped
            or stripped.startswith("Revision:")
            or stripped in {"NOTE:", "CAUTION:"}
            or re.match(r"^\*+(?:\d+)?\s*:", stripped)
            or MODE_HEADING_RE.match(clean_line)
            or repeated_section_heading(lines, index, stripped)
            or (
                previous_blank
                and indentation <= 1
                and stripped == stripped.upper()
                and stripped not in {"NOTE:", "CAUTION:"}
            )
        ):
            return index
        previous_blank = False
    return len(lines)


def first_following_cell_positions(
    lines: list[str], rows: list[dict[str, object]]
) -> list[int]:
    positions = []
    for row in rows:
        line = strip_page_sidebar(lines[int(row["start_line"])])
        indentation = len(line) - len(line.lstrip())
        content = line[indentation:]
        separator = re.search(r"\s{2,}(?=\S)", content)
        if separator:
            cell_start = indentation + separator.end()
            tail = line[cell_start:]
            markers = re.match(
                r"(?:(?:X|\u00d7|\u274f|\u2013|\u2014|-)"
                r"(?:\s{2,}|$))+",
                tail,
            )
            if markers:
                following = re.search(r"[A-Za-z0-9•]", tail[markers.end() :])
                if following:
                    positions.append(
                        cell_start + markers.end() + following.start()
                    )
                continue
            positions.append(cell_start)
    return positions


def semantic_only_cell_positions(
    lines: list[str],
    header_index: int,
    rows: list[dict[str, object]],
    width: int,
) -> list[int]:
    anchors = {int(row["start_line"]) for row in rows}
    positions = []
    first_anchor = min(anchors)
    for index, line in enumerate(lines[first_anchor:], first_anchor):
        if index in anchors or not line.strip():
            continue
        normalized = re.sub(
            r"\s+",
            " ",
            strip_page_sidebar(line).strip(),
        ).upper()
        if (
            normalized.strip("[] ") in HEADER_NAMES
            or re.fullmatch(
                r"(?:X|\u00d7|\u274f|\u2013|\u2014|-)+",
                normalized,
            )
            or (
                normalized
                and set(normalized.split())
                <= {
                    "FROM",
                    "MAIN",
                    "MENU",
                    "SELECTION",
                    "SIGNALS",
                }
            )
        ):
            continue
        indentation = len(line) - len(line.lstrip())
        if max(15, width // 2) <= indentation <= 80:
            content = line[indentation:]
            markers = re.match(
                r"(?:(?:X|\u00d7|\u274f|\u2013|\u2014|-)"
                r"(?:\s{2,}|$))+",
                content,
            )
            if markers:
                following = re.search(
                    r"[A-Za-z0-9•]",
                    content[markers.end() :],
                )
                if following:
                    positions.append(
                        indentation + markers.end() + following.start()
                    )
                continue
            positions.append(indentation)
    return positions


def bullet_column_positions(
    lines: list[str],
    first_line: int,
    minimum: int,
) -> list[int]:
    positions = sorted(
        match.start()
        for line in lines[first_line:]
        for match in re.finditer(r"•", strip_page_sidebar(line))
        if match.start() >= minimum
    )
    clusters: list[list[int]] = []
    for position in positions:
        if clusters and position - clusters[-1][-1] <= 8:
            clusters[-1].append(position)
        else:
            clusters.append([position])
    return [
        sorted(cluster)[len(cluster) // 2]
        for cluster in clusters
    ]


def semantic_content_column_positions(
    lines: list[str],
    rows: list[dict[str, object]],
    width: int,
    first_line: int | None = None,
) -> list[int]:
    first_anchor = int(rows[0]["start_line"])
    last_line = semantic_table_end(lines, rows)
    positions = []
    content_start = (
        first_line
        if first_line is not None
        else max(0, first_anchor - 8)
    )
    for line in lines[content_start:last_line]:
        first = re.search(r"\S", line)
        candidates = [first.start()] if first else []
        candidates.extend(
            match.end()
            for match in re.finditer(
                r"(?<=\S)\s{2,}(?=\S)",
                line,
            )
        )
        positions.extend(
            position
            for position in candidates
            if position >= max(15, width // 2)
        )
    clusters: list[list[int]] = []
    for position in sorted(positions):
        if clusters and position - clusters[-1][-1] <= 4:
            clusters[-1].append(position)
        else:
            clusters.append([position])
    return [
        min(cluster)
        for cluster in clusters
        if len(cluster) >= 2
    ]


def table_layout(
    lines: list[str],
    kind: str,
    rows: list[dict[str, object]],
    width: int,
) -> tuple[int, list[tuple[str, int, int | None]]]:
    def columns_for_line(line: str) -> list[tuple[str, int, int]]:
        columns = []
        for field, pattern in TABLE_COLUMN_PATTERNS[kind]:
            match = pattern.search(line)
            if match:
                columns.append((field, match.start(), match.end()))
        if kind == "data_monitor" and re.search(
            r"\b(?:MONITORED ITEM|MONITOR ITEM|DISPLAY ITEM)"
            r"\s*[\[(]\s*UNIT\s*[\])]",
            line,
            re.IGNORECASE,
        ):
            columns = [
                column for column in columns if column[0] != "unit"
            ]
        return sorted(columns, key=lambda column: column[1])

    best_index = 0
    best_columns: list[tuple[str, int, int]] = []
    first_anchor = int(rows[0]["start_line"]) if rows else len(lines)
    for index, line in enumerate(lines[: first_anchor + 1]):
        columns = columns_for_line(line)
        if len(columns) > len(best_columns):
            best_index = index
            best_columns = columns

    merged_columns = {field: (field, start, end) for field, start, end in best_columns}
    for line in lines[max(0, best_index - 2) : first_anchor]:
        header_text = re.sub(
            r"\s+",
            " ",
            strip_page_sidebar(line).strip(),
        ).upper()
        header_labels = {
            "CONDITION",
            "CONTENTS",
            "DESCRIPTION",
            "DISPLAY CONTENT",
            "MONITOR",
            "REFERENCE VALUE",
            "REFERENCE VALUE IN",
            "REMARKS",
            "SPECIFICATION",
            "UNIT",
            "VEHICLE STATUS",
        }
        if (
            header_text.strip("[] ") not in header_labels
            and not set(header_text.split()) <= header_labels
            and not re.search(
                r"\b(?:MONITORED ITEM|MONITOR ITEM|DISPLAY ITEM)"
                r"(?: LIST)?\b",
                header_text,
            )
        ):
            continue
        for field, start, end in columns_for_line(line):
            merged_columns.setdefault(field, (field, start, end))
    if len(merged_columns) > len(best_columns):
        best_columns = sorted(
            merged_columns.values(),
            key=lambda column: column[1],
        )
    if kind == "data_monitor" and any(
        re.fullmatch(r"\s*\[\s*UNIT\s*\]\s*", line, re.IGNORECASE)
        for line in lines[best_index:first_anchor]
    ):
        best_columns = [
            column for column in best_columns if column[0] != "unit"
        ]

    if len(best_columns) < 2:
        positions = first_following_cell_positions(lines, rows)
        bullet_starts = [
            len(line) - len(line.lstrip())
            for line in lines[first_anchor + 1 :]
            if line.lstrip().startswith("•")
        ]
        boundary = (
            min(positions)
            if positions
            else (
                min(bullet_starts)
                if bullet_starts
                else max(1, width - 2)
            )
        )
        fallback_field = "description"
        return best_index, [
            ("name", 0, boundary),
            (fallback_field, boundary, None),
        ]

    starts = [0]
    following_positions = first_following_cell_positions(lines, rows)
    if len(best_columns) == 2:
        following_positions.extend(
            semantic_only_cell_positions(
                lines,
                best_index,
                rows,
                width,
            )
        )
    boundary_candidates = list(following_positions)
    if len(best_columns) > 2:
        boundary_candidates.append(best_columns[1][1])
    first_boundary = (
        min(boundary_candidates)
        if boundary_candidates
        else (
            max(1, width - 2)
            if len(best_columns) == 2
            else (best_columns[0][1] + best_columns[1][1]) // 2
        )
    )
    starts.append(first_boundary)
    for previous, current in zip(best_columns[1:], best_columns[2:]):
        previous_center = (previous[1] + previous[2]) // 2
        current_center = (current[1] + current[2]) // 2
        starts.append((previous_center + current_center) // 2)
    fields = [column[0] for column in best_columns]
    if kind in {"active_test", "work_support"}:
        content_positions = semantic_content_column_positions(
            lines,
            rows,
            width,
            best_index + 1,
        )
        used_positions: set[int] = set()
        for field_index, field in enumerate(fields):
            if field in {"name", "unit"}:
                continue
            candidates = [
                position
                for position in content_positions
                if position not in used_positions
                and (
                    field_index == 0
                    or position > starts[field_index - 1]
                )
            ]
            if not candidates:
                continue
            selected = min(
                candidates,
                key=lambda position: abs(position - starts[field_index]),
            )
            starts[field_index] = selected
            used_positions.add(selected)
    semantic_indexes = [
        index
        for index, field in enumerate(fields)
        if field in {"description", "remarks"}
    ]
    if kind == "data_monitor" and semantic_indexes:
        bullet_positions = bullet_column_positions(
            lines,
            best_index + 1,
            first_boundary + 4,
        )
        if len(bullet_positions) >= len(semantic_indexes):
            for field_index, position in zip(
                semantic_indexes,
                bullet_positions,
            ):
                starts[field_index] = position
        elif bullet_positions:
            for field_index, position in zip(
                semantic_indexes,
                bullet_positions,
            ):
                starts[field_index] = position
            dropped = set(semantic_indexes[len(bullet_positions) :])
            fields = [
                field
                for index, field in enumerate(fields)
                if index not in dropped
            ]
            starts = [
                start
                for index, start in enumerate(starts)
                if index not in dropped
            ]
    if kind == "data_monitor" and "remarks" in fields:
        remarks_index = fields.index("remarks")
        reference_starts = [
            match.start()
            for line in lines[best_index:first_anchor]
            if (
                match := re.search(
                    r"\bREFERENCE VALUE(?:\s+IN)?\b",
                    line,
                    re.IGNORECASE,
                )
            )
        ]
        if reference_starts:
            starts[remarks_index] = max(
                starts[remarks_index],
                min(reference_starts) - 2,
            )
    result = []
    for index, field in enumerate(fields):
        start = starts[index]
        end = starts[index + 1] if index + 1 < len(starts) else None
        result.append((field, start, end))
    return best_index, result


def semantic_cell_text(
    line: str,
    field: str,
    start: int,
    end: int | None,
) -> str:
    if field == "description" and end is not None:
        segment = line[start:end]
        first = re.search(r"\S", segment)
        if (
            first
            and start + first.start() >= end - 8
            and line[end:].strip()
        ):
            return ""
        following_bullet = line.find("•", start + 1, end)
        if following_bullet >= end - 8 and line[end:].strip():
            return line[start:following_bullet]
    if field != "remarks" and start > 0 and line[start:].strip():
        left_end = len(line[:start].rstrip())
        right_match = re.search(r"\S", line[start:])
        right_start = start + right_match.start() if right_match else start
        if left_end > 0 and right_start - left_end < 2:
            return ""
    if (
        end is not None
        and end < len(line)
        and line[start:end].strip()
        and line[end:].strip()
    ):
        left_end = len(line[:end].rstrip())
        right_match = re.search(r"\S", line[end:])
        right_start = end + right_match.start() if right_match else end
        if right_start - left_end < 2:
            following_separator = re.search(
                r"\s{2,}(?=\S)",
                line[right_start:],
            )
            end = (
                right_start + following_separator.start()
                if following_separator
                else None
            )
    if field == "remarks":
        early_start = max(0, start - 8)
        prefix = line[early_start:start]
        bullet = prefix.find("•")
        if bullet >= 0:
            start = early_start + bullet
        elif (
            start < len(line)
            and start > 0
            and not line[start].isspace()
            and not line[start - 1].isspace()
        ):
            token = re.search(r"\S+$", prefix)
            if not token:
                return ""
            candidate = early_start + token.start()
            if candidate < 2 or line[candidate - 2 : candidate].strip():
                return ""
            start = candidate
    return line[start:end] if end is not None else line[start:]


def semantic_table_data_start(
    lines: list[str],
    header_index: int,
    first_anchor: int,
) -> int:
    header_continuations = {
        "CONDITION",
        "DATA MONITOR",
        "FROM",
        "MAIN",
        "MENU",
        "NORMAL OPERATION",
        "PLAY",
        "REFERENCE VALUE",
        "REFERENCE VALUE IN",
        "SELECTION",
        "SIGNALS",
    }
    repeatable_header_words = {
        "CONDITION",
        "FROM",
        "IN",
        "INPUT",
        "MAIN",
        "MENU",
        "MONITOR",
        "NALS",
        "PUT",
        "SELECTION",
        "SELEC",
        "SIG",
        "SIGNALS",
        "SPECIFICATION",
        "TCM",
        "TION",
    }
    start = header_index + 1
    for index in range(start, first_anchor + 1):
        value = re.sub(
            r"\s+",
            " ",
            strip_page_sidebar(lines[index]).strip(),
        ).upper()
        header_words = set(value.replace("-", " ").split())
        if (
            not value
            or value in header_continuations
            or header_words <= repeatable_header_words
        ):
            start = index + 1
            continue
        break
    return min(start, first_anchor)


def semantic_text_is_terminal(value: str) -> bool:
    return bool(re.search(r"""[.!?;)]["'\u201d]?$""", value.rstrip()))


def semantic_text_continues(previous: str, current: str) -> bool:
    if previous.rstrip().endswith("-"):
        return True
    if previous.rstrip().upper().endswith("NOTE:"):
        return True
    if current.lstrip().startswith("("):
        return True
    if re.match(
        r"^(?:CMPLT|CUT|LEAN|NON|OFF|ON|RICH|YET):\s",
        current.lstrip(),
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:and|from|of|or|the|through|to|using|with)\s*$",
        previous,
        re.IGNORECASE,
    ):
        return True
    if re.match(
        r"^(?:AND|AS|BY|FOR|FROM|IN|OF|OR|THAT|THE|TO|UNDER|VALVE|WITH)\b",
        current.lstrip(),
    ):
        return True
    if re.match(r"^[a-z]", current.lstrip()):
        return True
    if semantic_text_is_terminal(previous):
        return False
    return False


def semantic_keywords(value: str) -> set[str]:
    ignored = {
        "active",
        "condition",
        "control",
        "displayed",
        "inactive",
        "operation",
        "signal",
        "status",
        "the",
        "unit",
        "when",
    }
    return {
        word
        for word in re.findall(r"[A-Za-z]+", value.lower())
        if len(word) >= 3 and word not in ignored
    }


def semantic_prefix(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[A-Za-z0-9]+", value.lower())[:3])


def clean_semantic_value(value: str) -> str:
    result = re.sub(r"\s+", " ", value.strip())
    result = re.sub(
        r"^(?:[A-Z]{2,}\d{3,}[A-Z]{2}\s+)+",
        "",
        result,
    )
    result = re.sub(
        r"^(?:Setting item\s+Setting\s+)+",
        "",
        result,
        flags=re.IGNORECASE,
    )
    result = re.sub(
        r"^(?:(?:\u00d7|\u274f|\u2013|\u2014|-)\s*)+"
        r"(?=[A-Za-z0-9•(])",
        "",
        result,
    )
    return re.sub(r"^\[Unit\]\s*", "", result, flags=re.IGNORECASE)
