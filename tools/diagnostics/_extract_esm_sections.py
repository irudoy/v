"""Structured section slicing and diagnostic parameter/operation extraction for ESM pages."""

from __future__ import annotations

import os
import re
import sys

_DIAG_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIAG_DIR not in sys.path:
    sys.path.insert(0, _DIAG_DIR)

from _extract_esm_items import (  # noqa: E402
    first_column_rows,
    standalone_active_test_items,
    standalone_work_support_items,
    valid_item_name,
)
from _extract_esm_layout import (  # noqa: E402
    clean_semantic_value,
    semantic_table_end,
)
from _extract_esm_schema import (  # noqa: E402
    MODE_HEADING_RE,
    QUOTED_OPERATION_RE,
    TABLE_MARKERS,
    join_table_text,
    page_sidebar_start,
    strip_page_sidebar,
)
from _extract_esm_semantic import semantic_table_rows  # noqa: E402
from catalog import keyed_slug  # noqa: E402


def structured_section(text: str, kind: str) -> str:
    marker = TABLE_MARKERS[kind]
    lines = text.splitlines()
    starts = []
    for index, line in enumerate(lines):
        match = MODE_HEADING_RE.match(lines[index])
        heading = match.group(1).strip() if match else ""
        canonical_heading = heading.replace("MIONITOR", "MONITOR")
        if (
            heading
            and heading == heading.upper()
            and kind.replace("_", " ") in canonical_heading.lower()
        ):
            starts.append(index)
    if starts:
        start = starts[0]
        marker_indexes = [
            index
            for index, line in enumerate(lines[start:], start)
            if marker.search(line)
        ]
        if marker_indexes:
            start = marker_indexes[0]
    else:
        marker_indexes = [
            index for index, line in enumerate(lines) if marker.search(line)
        ]
        if not marker_indexes:
            return ""
        start = 0
        marker_index = marker_indexes[0]
        for index in range(marker_index, -1, -1):
            if not lines[index].strip():
                start = index + 1
                break
    end = len(lines)
    for index in range(start + 1, len(lines)):
        match = MODE_HEADING_RE.match(lines[index])
        heading = match.group(1).strip() if match else ""
        if heading and heading == heading.upper():
            end = index
            break
    return "\n".join(lines[start:end])


def leading_table_kind(text: str, previous_kind: str) -> str:
    lines = text.splitlines()
    first_mode = next(
        (
            index
            for index, line in enumerate(lines)
            if MODE_HEADING_RE.match(line)
        ),
        len(lines),
    )
    prefix = "\n".join(lines[:first_mode])
    if not prefix.strip():
        return ""
    if re.search(
        r"(?im)^\s*(?:Service item|Work item)\b",
        prefix,
    ):
        return "work_support"
    if (
        previous_kind == "work_support"
        and re.search(r"(?im)^\s*Monitor item\b", prefix)
        and not re.search(r"(?i)\[Unit\]", prefix)
    ):
        return "work_support"
    if re.search(r"(?im)^\s*Test item\b", prefix):
        header = "\n".join(
            line
            for line in lines[: min(first_mode, 12)]
            if re.search(r"(?i)\bTest item\b", line)
        )
        if not re.search(r"(?i)\bDiagnosis mode\b", header):
            return "active_test"
    if (
        not re.search(r"(?i)Cause of Auto-Cancel Display Item List", prefix)
        and re.search(
            r"(?im)^\s*(?:Monitor(?:ed)?|Display) item\b",
            prefix,
        )
    ):
        return "data_monitor"
    return ""


def leading_structured_section(text: str) -> str:
    lines = text.splitlines()
    first_mode = next(
        (
            index
            for index, line in enumerate(lines)
            if MODE_HEADING_RE.match(line)
        ),
        len(lines),
    )
    return "\n".join(lines[:first_mode])


def structured_sections(
    fragment: dict[str, object],
    kind: str,
) -> list[str]:
    text = str(fragment["text"])
    sections = []
    if fragment.get("page_start_kind") == kind:
        leading = leading_structured_section(text)
        if leading.strip():
            sections.append(leading)
    section = structured_section(text, kind)
    if section.strip() and section not in sections:
        sections.append(section)
    return sections


def service_setting_rows(text: str) -> list[dict[str, str]]:
    lines = text.splitlines()
    sidebar_start = page_sidebar_start(lines)
    lines = [
        strip_page_sidebar(line, sidebar_start)
        for line in lines
    ]
    text = "\n".join(lines)
    header_index = next(
        (
            index
            for index, line in enumerate(lines)
            if re.search(r"\bService item\b", line, re.IGNORECASE)
            and re.search(r"\bSetting item\b", line, re.IGNORECASE)
        ),
        -1,
    )
    if header_index < 0:
        return []
    setting_start = lines[header_index].lower().find("setting item")
    if setting_start < 20:
        return []
    names = first_column_rows(text, setting_start)
    if not names:
        return []
    group_starts = []
    for index in range(header_index + 1, len(lines)):
        value = lines[index][setting_start:]
        if re.match(
            r"\s*(?:MODE\s+1\*?\b|ON\*(?=\s|$))",
            value,
        ):
            group_starts.append(index)
    if len(group_starts) != len(names):
        return []
    result = []
    for group_index, (start, row) in enumerate(
        zip(group_starts, names)
    ):
        end = (
            group_starts[group_index + 1]
            if group_index + 1 < len(group_starts)
            else semantic_table_end(lines, names)
        )
        description = join_table_text(
            clean_semantic_value(
                line[setting_start:]
            )
            for line in lines[start:end]
        )
        description = re.sub(
            r"\bWithout the funcMODE 2 tion\b",
            "MODE 2 Without the function",
            description,
        )
        result.append(
            {
                "name": str(row["name"]),
                "description": description,
                "conditions": "",
                "usage": "",
            }
        )
    return result


def diagnostic_parameters(fragment: dict[str, object]) -> list[dict[str, object]]:
    if fragment["kind"] != "data_monitor":
        return []
    sections = structured_sections(fragment, "data_monitor")
    if not sections:
        return []
    rows = []
    rows_by_key = {}
    for section in sections:
        for parsed in semantic_table_rows(section, "data_monitor", 34):
            name = parsed["name"]
            unit = parsed["unit"]
            key = name.upper()
            if key in rows_by_key:
                existing = rows_by_key[key]
                for field, value in (
                    ("unit", unit),
                    ("description", parsed["description"]),
                    ("conditions", parsed["conditions"]),
                    ("remarks", parsed["remarks"]),
                ):
                    if value and not existing[field]:
                        existing[field] = value
                continue
            row = {
                "id": f"{fragment['id']}:{keyed_slug(name)}",
                "dataset_id": fragment["dataset_id"],
                "name": name,
                "ecu_id": fragment["ecu_id"],
                "unit": unit,
                "description": parsed["description"],
                "conditions": parsed["conditions"],
                "remarks": parsed["remarks"],
                "protocol": "consult-iii",
                "external_id": "",
                "request_hex": "",
                "response_offset": "",
                "response_length": "",
                "byte_order": "",
                "signed": "",
                "factor": "",
                "addend": "",
                "formula": "",
                "applicability_status": "exact_manual",
                "verification_status": "factory_defined",
                "source_fragment_id": fragment["id"],
            }
            rows_by_key[key] = row
            rows.append(row)
    return rows


def diagnostic_operations(fragment: dict[str, object]) -> list[dict[str, object]]:
    kind = str(fragment["kind"])
    if kind not in {"active_test", "work_support"}:
        return []
    sections = structured_sections(fragment, kind)
    if not sections:
        return []
    parsed_by_name = {}
    names = []
    for section in sections:
        parsed_rows = (
            service_setting_rows(section)
            if kind == "work_support"
            else []
        )
        if not parsed_rows:
            parsed_rows = semantic_table_rows(section, kind, 34)
        for parsed in parsed_rows:
            parsed_by_name.setdefault(parsed["name"], parsed)
        section_lines = section.splitlines()
        sidebar_start = page_sidebar_start(section_lines)
        section_lines = [
            strip_page_sidebar(line, sidebar_start)
            for line in section_lines
        ]
        standalone_items = (
            standalone_active_test_items(section_lines)
            if kind == "active_test"
            else standalone_work_support_items(section_lines)
        )
        for _line_index, (name, description) in standalone_items.items():
            parsed = parsed_by_name.setdefault(
                name,
                {
                    "name": name,
                    "description": "",
                    "conditions": "",
                    "usage": "",
                },
            )
            if description and not parsed["description"]:
                parsed["description"] = description
        footnotes = [
            join_table_text([match.group(1)])
            for line in section.splitlines()
            if (match := re.match(r"^\*:\s*(.+)$", line.strip()))
        ]
        if footnotes:
            for name, parsed in parsed_by_name.items():
                if (
                    name.endswith("*")
                    and not any(
                        parsed.get(field, "")
                        for field in ("description", "conditions", "usage")
                    )
                ):
                    parsed["description"] = footnotes[0]
        names.extend(parsed_by_name)
        for quoted, mode in QUOTED_OPERATION_RE.findall(section):
            expected = (
                "work_support"
                if mode.upper() == "WORK SUPPORT"
                else "active_test"
            )
            if expected == kind and valid_item_name(quoted):
                names.append(re.sub(r"\s+", " ", quoted).strip())
    rows = []
    for name in sorted(set(names)):
        parsed = parsed_by_name.get(name, {})
        rows.append(
            {
                "id": f"{fragment['id']}:{keyed_slug(name)}",
                "dataset_id": fragment["dataset_id"],
                "kind": kind,
                "name": name,
                "ecu_id": fragment["ecu_id"],
                "description": parsed.get("description", ""),
                "conditions": parsed.get("conditions", ""),
                "usage": parsed.get("usage", ""),
                "protocol": "consult-iii",
                "request_hex": "",
                "read_only": False,
                "executable": False,
                "applicability_status": "exact_manual",
                "verification_status": "factory_defined",
                "source_fragment_id": fragment["id"],
            }
        )
    return rows
