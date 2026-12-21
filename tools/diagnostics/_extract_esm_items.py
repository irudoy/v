"""First-column item extraction, unit splitting, grouping, and standalone items for ESM tables."""

from __future__ import annotations

import re
import sys
from itertools import pairwise
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.diagnostics._extract_esm_schema import (  # noqa: E402
    HEADER_NAMES,
    NAME_CONTINUATIONS,
    RESERVED_PREFIXES,
    UNIT_ATOMS,
    join_table_text,
    row_int,
)


def valid_item_name(name: str) -> bool:
    normalized = name.strip("[]<> ").upper()
    if (
        len(normalized) < 3
        or normalized in HEADER_NAMES
        or name.startswith(("<", "[", "("))
        or name.endswith(">")
    ):
        return False
    if name.endswith(")") and not re.search(r"\(B[12]\)$", normalized):
        return False
    if name.endswith("]") and not re.fullmatch(
        r"(?:HSV|USV)\s+\[(?:FL-RR|FR-RL)\]",
        name.strip().upper(),
    ):
        return False
    if any(normalized.startswith(prefix) for prefix in RESERVED_PREFIXES):
        return False
    return not (
        re.fullmatch(r"[A-Z]\d*", normalized)
        or re.fullmatch(r"[A-Z]\d{1,3}(?:\s+\d+){0,2}", normalized)
    )


def unit_value(candidate: str) -> str:
    value = candidate.strip('[] "\u201c\u201d').strip()
    if not value or value in {"-", "\u2013", "\u2014"}:
        return ""
    atoms = [
        atom.strip().lower()
        for atom in re.split(r"\s*(?:,|\bor\b)\s*", value, flags=re.IGNORECASE)
        if atom.strip()
    ]
    if atoms and all(atom in UNIT_ATOMS for atom in atoms):
        return value
    if (
        "/" in value
        and len(value) <= 40
        and all(
            0 < len(part.strip()) <= 12 and re.fullmatch(r"[A-Za-z0-9 -]+", part.strip())
            for part in value.split("/")
        )
    ):
        return value
    if re.fullmatch(
        r"(?:[A-Z]|\d+)\s*[-\u2212\u2013]\s*\d+",
        value,
        re.IGNORECASE,
    ):
        return value
    if (
        "," in value
        and len(value) <= 120
        and all(
            len(atom.strip()) <= 12 and re.fullmatch(r"[A-Za-z0-9&/ -]+", atom)
            for atom in re.split(r"\s*,\s*", value)
        )
    ):
        return value
    return ""


def split_name_unit(value: str) -> tuple[str, str]:
    match = re.fullmatch(
        r"(.+?)\s*(?:"
        r"\[([^\]]{1,30})\](?:\s+or\s+\[([^\]]{1,30})\])?"
        r"|\(([^()]{1,30})\)"
        r")",
        value,
        re.IGNORECASE,
    )
    if not match:
        return value, ""
    candidates = [candidate for candidate in match.groups()[1:] if candidate]
    unit = unit_value(" or ".join(candidates))
    if not unit:
        return value, ""
    name = re.sub(
        r"\s+\((?:high|low)\)$",
        "",
        match.group(1).strip(),
        flags=re.IGNORECASE,
    )
    return name, unit


def repeated_section_heading(lines: list[str], index: int, heading: str) -> bool:
    if not heading or len(lines[index]) - len(lines[index].lstrip()) > 1:
        return False
    for following in lines[index + 1 : index + 4]:
        candidate = following.strip()
        if not candidate:
            continue
        if re.fullmatch(r"[A-P]", candidate):
            continue
        return candidate.startswith(f"{heading} :")
    return False


def _is_first_column_break(
    rows: list[dict[str, object]],
    first: str,
    indentation: int,
    lines: list[str],
    index: int,
) -> bool:
    if rows and first.upper() in {"AV COMM MONITOR", "CAN DIAGNOSTIC SUPPORT MONITOR"}:
        return True
    if rows and re.fullmatch(r"DTC\s*&\s*SRT CONFIRMATION MODE", first, re.IGNORECASE):
        return True
    if rows and indentation <= 1 and len(first) > 42:
        return True
    return repeated_section_heading(lines, index, first)


def _consume_multiline_bracket_unit(
    rows: list[dict[str, object]],
    lines: list[str],
    index: int,
    first: str,
) -> int | None:
    parts = [first]
    following_index = index
    for following_index in range(index + 1, min(index + 4, len(lines))):
        following_line = lines[following_index].lstrip()
        following_cell = re.split(r"\s{2,}", following_line, maxsplit=1)[0]
        parts.append(re.sub(r"\s+", " ", following_cell.strip()))
        if following_cell.rstrip().endswith("]"):
            break
    combined = " ".join(parts)
    if combined.endswith("]"):
        unit = unit_value(combined[1:-1])
        if unit:
            rows[-1]["unit"] = rows[-1]["unit"] or unit
            rows[-1]["end_line"] = following_index
            return following_index
    return None


def _consume_attached_modifier(
    rows: list[dict[str, object]],
    lines: list[str],
    index: int,
    last_row_line: int,
    first: str,
) -> tuple[bool, int, int]:
    """Return (consumed, new_last_row_line, new_consumed_until)."""
    if not rows or index - last_row_line > 3:
        return False, last_row_line, -1
    if re.fullmatch(r"\(?NOTE\s+\d+\)?", first, re.IGNORECASE) or (
        str(rows[-1]["name"]).endswith("-") and re.fullmatch(r"B[12]", first)
    ):
        if not re.fullmatch(r"\(?NOTE\s+\d+\)?", first, re.IGNORECASE):
            rows[-1]["name"] = f"{rows[-1]['name']}{first}"
        rows[-1]["end_line"] = index
        return True, index, -1
    parenthesized_unit = re.fullmatch(r"\(([^)]{1,30})\)", first)
    if parenthesized_unit:
        unit = unit_value(parenthesized_unit.group(1))
        if unit:
            rows[-1]["unit"] = rows[-1]["unit"] or unit
            rows[-1]["end_line"] = index
            return True, index, -1
    bracket_unit = re.fullmatch(r"\[([^\]]{1,30})\]", first)
    if bracket_unit:
        unit = unit_value(bracket_unit.group(1))
        if unit and not rows[-1]["unit"]:
            rows[-1]["unit"] = unit
        rows[-1]["end_line"] = index
        return True, last_row_line, -1
    if first.startswith("[") and not first.endswith("]"):
        end_idx = _consume_multiline_bracket_unit(rows, lines, index, first)
        if end_idx is not None:
            return True, end_idx, end_idx
    return False, last_row_line, -1


def _try_merge_continuation(
    rows: list[dict[str, object]],
    index: int,
    last_row_line: int,
    first: str,
    unit: str,
) -> bool:
    if not rows or index - last_row_line > 3:
        return False
    previous = str(rows[-1]["name"])
    if not (
        previous.endswith("-")
        or first in NAME_CONTINUATIONS
        or (first == "DUTY" and previous == "ALTERNATOR")
    ):
        return False
    separator = "" if previous.endswith("-") else " "
    rows[-1]["name"] = f"{previous.rstrip('-')}{separator}{first}"
    rows[-1]["unit"] = rows[-1]["unit"] or unit
    rows[-1]["end_line"] = index
    return True


def _is_valid_first_column_item(first: str, embedded_unit: str) -> bool:
    return bool(
        first
        and valid_item_name(first)
        and (embedded_unit or not any(character.islower() for character in first))
        and re.search(r"[A-Z]", first)
        and len(first) <= 42
    )


def first_column_rows(text: str, width: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    lines = text.splitlines()
    last_row_line = -100
    consumed_until = -1
    max_indent = min(16, width // 2)
    for index, line in enumerate(lines):
        if index <= consumed_until:
            continue
        stripped = line.strip()
        if stripped.startswith("Revision:"):
            break
        if (
            not stripped
            or line.lstrip().startswith(("•", "-", "*", "NOTE:"))
            or len(line) - len(line.lstrip()) > max_indent
        ):
            continue
        indentation = len(line) - len(line.lstrip())
        cells = re.split(r"\s{2,}", line.lstrip(), maxsplit=1)
        first = re.sub(r"\s+", " ", cells[0].strip())
        rest = cells[1].strip() if len(cells) > 1 else ""
        consumed, last_row_line, new_consumed = _consume_attached_modifier(
            rows, lines, index, last_row_line, first
        )
        if consumed:
            consumed_until = max(consumed_until, new_consumed)
            continue
        if _is_first_column_break(rows, first, indentation, lines, index):
            break
        first, embedded_unit = split_name_unit(first)
        if not _is_valid_first_column_item(first, embedded_unit):
            continue
        candidate = re.split(r"\s{2,}", rest, maxsplit=1)[0].strip() if rest else ""
        unit = embedded_unit or (unit_value(candidate) if candidate else "")
        if _try_merge_continuation(rows, index, last_row_line, first, unit):
            last_row_line = index
            continue
        rows.append({"name": first, "unit": unit, "start_line": index, "end_line": index})
        last_row_line = index
    for row in rows:
        row["name"] = str(row["name"]).rstrip("-").strip()
    return rows


def first_column_names(text: str, width: int) -> list[tuple[str, str]]:
    return [(str(row["name"]), str(row["unit"])) for row in first_column_rows(text, width)]


def paired_monitor_item_key(name: str) -> str:
    normalized = re.sub(r"\s+", " ", name.upper()).strip()
    if re.fullmatch(
        r"(?:AIR PRESS|ID REGST)\s+(?:FL|FR|RL|RR)",
        normalized,
    ):
        return re.sub(r"\s+(?:FL|FR|RL|RR)$", " SIDE", normalized)
    if re.fullmatch(r"(?:DUTY|PLS WIDTH)-(?:HI|LOW)", normalized):
        return "PROBE VALUE"
    sensor_pair = re.sub(
        r"\bSEN\s*[12](?=-B[12]\b|$)",
        "SEN #",
        normalized,
    )
    if sensor_pair != normalized:
        return sensor_pair
    paired = re.sub(r"\bB[12]\b", "B#", normalized)
    return paired if paired != normalized else ""


def data_monitor_row_groups(
    rows: list[dict[str, object]],
) -> list[list[int]]:
    groups = []
    index = 0
    while index < len(rows):
        members = [index]
        key = paired_monitor_item_key(str(rows[index]["name"]))
        following = index + 1
        while key and following < len(rows):
            following_key = paired_monitor_item_key(str(rows[following]["name"]))
            distance = row_int(rows[following], "start_line") - row_int(
                rows[members[-1]], "start_line"
            )
            if following_key != key or distance > 8:
                break
            members.append(following)
            following += 1
        groups.append(members)
        index = following
    return groups


def grouped_table_boundaries(
    rows: list[dict[str, object]],
    groups: list[list[int]],
    header_index: int,
    table_end: int,
) -> list[int]:
    boundaries = [header_index + 1]
    for left_group, right_group in pairwise(groups):
        left = row_int(rows[left_group[-1]], "end_line")
        right = row_int(rows[right_group[0]], "start_line")
        boundaries.append(
            max(
                left + 1,
                (left + right) // 2 + (1 if right - left <= 4 else 0),
            )
        )
    boundaries.append(table_end)
    return boundaries


def standalone_active_test_items(
    lines: list[str],
) -> dict[int, tuple[str, str]]:
    items: dict[int, tuple[str, str]] = {}
    for index, line in enumerate(lines[:-1]):
        name = line.strip()
        if (
            line != line.lstrip()
            or not name
            or name != name.upper()
            or name in {"CAUTION:", "NOTE:"}
            or not valid_item_name(name)
        ):
            continue
        next_index = index + 1
        while next_index < len(lines) and not lines[next_index].strip():
            next_index += 1
        if next_index >= len(lines) or not lines[next_index].lstrip().startswith("•"):
            continue
        parts = []
        for description_line in lines[next_index:]:
            if re.match(
                r"^\s*(?:Operation|Test item)\s{2,}",
                description_line,
                re.IGNORECASE,
            ):
                break
            if (
                description_line == description_line.lstrip()
                and description_line.strip() == description_line.strip().upper()
                and description_line.strip() not in {"CAUTION:", "NOTE:"}
            ):
                break
            parts.append(description_line)
        items[index] = (name, join_table_text(parts))
    return items


def standalone_work_support_items(
    lines: list[str],
) -> dict[int, tuple[str, str]]:
    candidate_pattern = re.compile(
        r"(?:[A-Z]{2,}|[A-Z][a-z]+)"
        r"(?:\s+(?:[A-Z]{2,}|[A-Z][a-z]+)){0,5}"
    )
    section_end = next(
        (
            index
            for index, line in enumerate(lines[1:], 1)
            if re.fullmatch(
                r"(?:SELF-DIAG(?: RESULTS)?|DATA MONITOR|ACTIVE TEST|"
                r"ECU PART NUMBER)(?: MODE)?",
                re.sub(r"\s+", " ", line.strip()),
                re.IGNORECASE,
            )
        ),
        len(lines),
    )
    candidates = []
    for index, line in enumerate(lines[:section_end]):
        name = re.sub(r"\s+", " ", line.strip())
        normalized_name = name.upper()
        if (
            not candidate_pattern.fullmatch(name)
            or normalized_name in HEADER_NAMES
            or normalized_name in {"AUTO", "OFF", "ON"}
            or normalized_name.endswith((" DESCRIPTION", " MODE"))
            or re.search(
                r"\b(?:APPLICATION|MONITOR|SERVICE|TEST|WORK) ITEM\b",
                normalized_name,
            )
            or not valid_item_name(name)
        ):
            continue
        next_index = index + 1
        while next_index < len(lines) and not lines[next_index].strip():
            next_index += 1
        if next_index >= len(lines):
            continue
        next_value = re.sub(r"\s+", " ", lines[next_index].strip())
        if not any(character.islower() for character in next_value) or not re.search(
            r"[.!?\"']$", next_value
        ):
            continue
        candidates.append((index, name))

    items: dict[int, tuple[str, str]] = {}
    for position, (index, name) in enumerate(candidates):
        next_candidate = (
            candidates[position + 1][0] if position + 1 < len(candidates) else section_end
        )
        parts = [line for line in lines[index + 1 : next_candidate] if line.strip()]
        description = join_table_text(parts)
        if description:
            items[index] = (name, description)
    return items


def remove_semantic_column_overlap(
    description: str,
    remarks: str,
) -> str:
    if not description or not remarks:
        return description
    description_words = list(re.finditer(r"\S+", description))
    remark_words = list(re.finditer(r"\S+", remarks))

    def normalized_word(match: re.Match[str]) -> str:
        return match.group(0).strip(".,;:!?()[]{}•").lower()

    left = [normalized_word(match) for match in description_words]
    right = [normalized_word(match) for match in remark_words]
    maximum = min(len(left), len(right))
    for length in range(maximum, 2, -1):
        if left[-length:] == right[:length]:
            return description[: description_words[-length].start()].rstrip()
    return description
