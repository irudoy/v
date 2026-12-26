"""Structured section slicing and diagnostic parameter/operation extraction for ESM pages."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from tools.diagnostics._extract_esm_items import (
    first_column_rows,
    standalone_active_test_items,
    standalone_work_support_items,
    valid_item_name,
)
from tools.diagnostics._extract_esm_layout import (
    clean_semantic_value,
    semantic_table_end,
)
from tools.diagnostics._extract_esm_schema import (
    MODE_HEADING_RE,
    QUOTED_OPERATION_RE,
    TABLE_MARKERS,
    join_table_text,
    page_sidebar_start,
    strip_page_sidebar,
)
from tools.diagnostics._extract_esm_semantic import semantic_table_rows
from tools.diagnostics.catalog import keyed_slug

if TYPE_CHECKING:
    from collections.abc import Mapping


def structured_section(text: str, kind: str) -> str:
    marker = TABLE_MARKERS[kind]
    lines = text.splitlines()
    starts = []
    for index, line in enumerate(lines):
        match = MODE_HEADING_RE.match(line)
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
            index for index, line in enumerate(lines[start:], start) if marker.search(line)
        ]
        if marker_indexes:
            start = marker_indexes[0]
    else:
        marker_indexes = [index for index, line in enumerate(lines) if marker.search(line)]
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
        (index for index, line in enumerate(lines) if MODE_HEADING_RE.match(line)),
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
            line for line in lines[: min(first_mode, 12)] if re.search(r"(?i)\bTest item\b", line)
        )
        if not re.search(r"(?i)\bDiagnosis mode\b", header):
            return "active_test"
    if not re.search(r"(?i)Cause of Auto-Cancel Display Item List", prefix) and re.search(
        r"(?im)^\s*(?:Monitor(?:ed)?|Display) item\b",
        prefix,
    ):
        return "data_monitor"
    return ""


def leading_structured_section(text: str) -> str:
    lines = text.splitlines()
    first_mode = next(
        (index for index, line in enumerate(lines) if MODE_HEADING_RE.match(line)),
        len(lines),
    )
    return "\n".join(lines[:first_mode])


def structured_sections(
    fragment: Mapping[str, object],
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
    lines = [strip_page_sidebar(line, sidebar_start) for line in lines]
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
    for group_index, (start, row) in enumerate(zip(group_starts, names, strict=True)):
        end = (
            group_starts[group_index + 1]
            if group_index + 1 < len(group_starts)
            else semantic_table_end(lines, names)
        )
        description = join_table_text(
            clean_semantic_value(line[setting_start:]) for line in lines[start:end]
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


def diagnostic_parameters(fragment: Mapping[str, object]) -> list[dict[str, object]]:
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


def _collect_section_operations(
    section: str,
    kind: str,
    parsed_by_name: dict[str, dict[str, str]],
) -> list[str]:
    parsed_rows = service_setting_rows(section) if kind == "work_support" else []
    if not parsed_rows:
        parsed_rows = semantic_table_rows(section, kind, 34)
    for parsed in parsed_rows:
        parsed_by_name.setdefault(parsed["name"], parsed)
    section_lines = section.splitlines()
    sidebar_start = page_sidebar_start(section_lines)
    section_lines = [strip_page_sidebar(line, sidebar_start) for line in section_lines]
    standalone_items = (
        standalone_active_test_items(section_lines)
        if kind == "active_test"
        else standalone_work_support_items(section_lines)
    )
    for name, description in standalone_items.values():
        parsed = parsed_by_name.setdefault(
            name,
            {"name": name, "description": "", "conditions": "", "usage": ""},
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
            if name.endswith("*") and not any(
                parsed.get(field, "") for field in ("description", "conditions", "usage")
            ):
                parsed["description"] = footnotes[0]
    found = list(parsed_by_name)
    for quoted, mode in QUOTED_OPERATION_RE.findall(section):
        expected = "work_support" if mode.upper() == "WORK SUPPORT" else "active_test"
        if expected == kind and valid_item_name(quoted):
            found.append(re.sub(r"\s+", " ", quoted).strip())
    return found


_DTC_WS_HEADING_RE = re.compile(r"(?i)^\s*DTC WORK SUPPORT\s+Mode\b")
_DTC_WS_STOP_RE = re.compile(r"(?i)^\s*(?:\*\d*:|Revision:|Diagnosis Tool Function\b|NOTE:)")


def _dtc_ws_table_slice(lines: list[str]) -> tuple[str, list[str]] | None:
    heading_idx = next(
        (idx for idx, line in enumerate(lines) if _DTC_WS_HEADING_RE.match(line)),
        -1,
    )
    if heading_idx < 0:
        return None
    header_idx = next(
        (
            idx
            for idx in range(heading_idx + 1, min(len(lines), heading_idx + 8))
            if "test mode" in lines[idx].lower()
            and "test item" in lines[idx].lower()
            and "corresponding dtc" in lines[idx].lower()
        ),
        -1,
    )
    if header_idx < 0:
        return None
    body: list[str] = []
    for line in lines[header_idx + 1 :]:
        if not line.strip():
            continue
        if _DTC_WS_STOP_RE.match(line):
            break
        m_head = MODE_HEADING_RE.match(line)
        if m_head and m_head.group(1).strip().isupper():
            break
        body.append(line)
    return lines[header_idx], body


def _parse_dtc_ws_row(
    line: str,
    cols: tuple[int, int, int],
    current_mode: str,
    rows: list[dict[str, str]],
) -> str:
    item_col, dtc_col, ref_col = cols
    left = re.sub(r"\s+", " ", line[:item_col].strip())
    if left and re.search(r"[A-Za-z]", left):
        current_mode = re.sub(r"\*\d*$", "", left).strip()
    item_raw = re.sub(r"\s+", " ", line[item_col:dtc_col].strip())
    if item_raw and not re.search(r"[A-Za-z]", item_raw):
        item_raw = ""
    dtc_raw = re.sub(r"\s+", " ", line[dtc_col:ref_col].strip())
    ref_raw = re.sub(r"\s+", " ", line[ref_col:].strip())
    has_dtc = bool(dtc_raw and dtc_raw != "\u2014")
    has_ref = bool(ref_raw and ref_raw != "\u2014")
    if item_raw:
        desc = (
            f"Corresponding DTC: {dtc_raw}" + (f" ({ref_raw})" if has_ref else "")
            if has_dtc
            else current_mode
        )
        rows.append(
            {
                "name": re.sub(r"\*\s+/", "*/", item_raw),
                "conditions": current_mode,
                "description": desc,
                "usage": dtc_raw if has_dtc else "",
            }
        )
    elif rows and has_dtc:
        prev = rows[-1]
        prev["usage"] = f"{prev['usage']}, {dtc_raw}".strip(", ")
        extra = f"{dtc_raw} ({ref_raw})" if has_ref else dtc_raw
        prev["description"] = f"{prev['description']}; {extra}" if prev["description"] else extra
    return current_mode


def dtc_work_support_rows(text: str) -> list[dict[str, str]]:
    """Parse 4-column ``DTC WORK SUPPORT Mode`` tables (``Test mode | Test item | DTC | Ref``)."""
    lines = text.splitlines()
    sidebar_start = page_sidebar_start(lines)
    lines = [strip_page_sidebar(line, sidebar_start) for line in lines]
    sliced = _dtc_ws_table_slice(lines)
    if sliced is None:
        return []
    header_line, body_lines = sliced
    hdr = header_line.lower()
    dtc_col = hdr.find("corresponding dtc")
    ref_col = hdr.find("reference page")
    if ref_col < 0:
        ref_col = len(header_line)
    indents = [
        len(line) - len(line.lstrip())
        for line in body_lines
        if 10 <= (len(line) - len(line.lstrip())) < dtc_col
        and re.search(r"[A-Za-z]", line[:dtc_col])
    ]
    item_col = min(indents) if indents else max(0, hdr.find("test item") - 4)
    cols = (item_col, dtc_col, ref_col)

    current_mode = ""
    rows: list[dict[str, str]] = []
    for line in body_lines:
        current_mode = _parse_dtc_ws_row(line, cols, current_mode, rows)
    last_mode = ""
    for row in reversed(rows):
        if row["conditions"]:
            last_mode = row["conditions"]
        elif last_mode:
            row["conditions"] = last_mode
    return rows


def diagnostic_operations(fragment: Mapping[str, object]) -> list[dict[str, object]]:
    kind = str(fragment["kind"])
    if kind not in {"active_test", "work_support"}:
        return []
    out: list[dict[str, object]] = []
    if kind == "work_support":
        dtc_ws = dtc_work_support_rows(str(fragment["text"]))
        out.extend(
            {
                "id": f"{fragment['id']}:dtc_ws:{keyed_slug(parsed['name'])}",
                "dataset_id": fragment["dataset_id"],
                "kind": "dtc_work_support",
                "name": parsed["name"],
                "ecu_id": fragment["ecu_id"],
                "description": parsed["description"],
                "conditions": parsed["conditions"],
                "usage": parsed["usage"],
                "protocol": "consult-iii",
                "request_hex": "",
                "read_only": False,
                "executable": False,
                "applicability_status": "exact_manual",
                "verification_status": "factory_defined",
                "source_fragment_id": fragment["id"],
            }
            for parsed in sorted(dtc_ws, key=lambda item: item["name"])
        )
    sections = structured_sections(fragment, kind)
    if not sections:
        return out
    parsed_by_name: dict[str, dict[str, str]] = {}
    names: list[str] = []
    for section in sections:
        names.extend(_collect_section_operations(section, kind, parsed_by_name))
    out.extend(
        {
            "id": f"{fragment['id']}:{keyed_slug(name)}",
            "dataset_id": fragment["dataset_id"],
            "kind": kind,
            "name": name,
            "ecu_id": fragment["ecu_id"],
            "description": parsed_by_name.get(name, {}).get("description", ""),
            "conditions": parsed_by_name.get(name, {}).get("conditions", ""),
            "usage": parsed_by_name.get(name, {}).get("usage", ""),
            "protocol": "consult-iii",
            "request_hex": "",
            "read_only": False,
            "executable": False,
            "applicability_status": "exact_manual",
            "verification_status": "factory_defined",
            "source_fragment_id": fragment["id"],
        }
        for name in sorted(set(names))
    )
    return out
