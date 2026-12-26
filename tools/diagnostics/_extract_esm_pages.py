"""Page classification, ECU inference, DTC definitions, and CAN matrix extraction for ESMs."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

from tools.diagnostics._extract_esm_schema import (
    ECU_LABEL_ALIASES,
    HEADER_NAMES,
    KIND_PATTERNS,
    PAGE_LABEL_RE,
    VEHICLE_ID,
    join_table_text,
)
from tools.diagnostics.catalog import extract_dtc_codes, keyed_slug, slug

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


def page_label(text: str) -> str:
    tail = "\n".join(text.splitlines()[-30:])
    labels = PAGE_LABEL_RE.findall(tail)
    return str(labels[-1]) if labels else ""


def section_code(labels: Iterable[str], fallback: str) -> str:
    for label in labels:
        if label:
            return label.split("-", 1)[0]
    return slug(fallback).upper().replace("-", "_")


def page_heading(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines[:15]:
        if (
            not line.startswith("<")
            and "Revision:" not in line
            and "2007 G35 Sedan" not in line
            and len(line) <= 100
        ):
            return re.sub(r"\s+", " ", line)
    return ""


def table_of_contents_page(text: str) -> bool:
    leader_rows = sum(bool(re.search(r"\.{3,}\s*\d+(?:\s|$)", line)) for line in text.splitlines())
    return leader_rows >= 3


_OVERVIEW_TABLE_RE = re.compile(r"(?i)\b(?:Diagnostic test mode|Diagnosis mode)\b")
_DTC_INDEX_PTR_RE = re.compile(
    r'(?i)^Refer to [A-Z]{1,4}-\d{1,4},\s*["\u201c]DTC Index["\u201d]\.?$'
)
_TCM_DTC_TABLE_RE = re.compile(r"(?i)(?:CONSULT screen terms|DTC Logic)")


def _is_overview_row(lines: list[str], line_idx: int, overview_lines: list[int]) -> bool:
    line_text = lines[line_idx].strip()
    if not line_text or line_text.isupper():
        return False
    return any(0 < (line_idx - ov) <= 18 for ov in overview_lines)


def _is_dtc_index_pointer_only(lines: list[str], line_idx: int) -> bool:
    body_lines: list[str] = []
    for raw in lines[line_idx + 1 :]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("Revision:"):
            continue
        if re.fullmatch(r"[A-Z]{1,4}", stripped):
            continue
        body_lines.append(stripped)
        if len(body_lines) > 2:
            return False
    return bool(body_lines) and all(_DTC_INDEX_PTR_RE.match(ln) for ln in body_lines)


def _line_for_offset(line_offsets: list[int], pos: int) -> int:
    lo, hi = 0, len(line_offsets) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if line_offsets[mid] <= pos:
            lo = mid + 1
        else:
            hi = mid - 1
    return max(0, hi)


def _last_valid_kind_pos(
    text: str,
    kind: str,
    pattern: re.Pattern[str],
    context: tuple[list[str], list[int], list[int], list[str]],
) -> int | None:
    lines, line_offsets, overview_lines, page_dtcs = context
    last_valid: int | None = None
    for match in pattern.finditer(text):
        matched_text = match.group(0)
        content_pos = match.start() + (len(matched_text) - len(matched_text.lstrip()))
        line_idx = _line_for_offset(line_offsets, content_pos)
        if kind in {"work_support", "active_test", "data_monitor"} and _is_overview_row(
            lines, line_idx, overview_lines
        ):
            continue
        if kind == "dtc_index" and not page_dtcs and _is_dtc_index_pointer_only(lines, line_idx):
            continue
        last_valid = content_pos
    return last_valid


def explicit_kinds(text: str) -> list[str]:
    lines = text.splitlines()
    line_offsets: list[int] = []
    offset = 0
    for line in lines:
        line_offsets.append(offset)
        offset += len(line) + 1
    overview_lines = [i for i, line in enumerate(lines) if _OVERVIEW_TABLE_RE.search(line)]
    page_dtcs = extract_dtc_codes(text)
    context = (lines, line_offsets, overview_lines, page_dtcs)

    matches: list[tuple[int, str]] = []
    for kind, pattern in KIND_PATTERNS.items():
        pos = _last_valid_kind_pos(text, kind, pattern, context)
        if pos is not None:
            matches.append((pos, kind))
    result = [kind for _position, kind in sorted(matches)]
    if (
        not result
        and page_dtcs
        and not table_of_contents_page(text)
        and re.search(
            r"(?i)\b(?:DTC Logic|Diagnosis Procedure|Possible Cause|"
            r"Confirmation Procedure|Component Diagnosis)\b",
            text,
        )
    ):
        result.append("dtc_detail")
    return result


def route_character_count(text: str) -> int:
    return len(re.findall(r"(?m)(?<![A-Z])[TR](?![A-Z])", text))


def carry_kind(previous: str, text: str, distance: int) -> str:
    if not previous or distance > 8:
        return ""
    dtcs = extract_dtc_codes(text)
    if previous == "dtc_index" and len(dtcs) >= 3:
        return previous
    if previous == "data_monitor" and (
        re.search(r"(?i)\b(?:Monitored item|Monitor item|Display item)\b", text)
    ):
        return previous
    if previous in {"active_test", "work_support"} and distance <= 4:
        marker = "TEST ITEM" if previous == "active_test" else "WORK ITEM"
        if marker in text.upper():
            return previous
    if (
        previous == "can_signal_matrix"
        and distance <= 3
        and ("Signal name/Connecting unit" in text or route_character_count(text) >= 8)
    ):
        return previous
    return ""


def fragment_id(document_id: str, pdf_page: int, kind: str) -> str:
    return f"{document_id}:p{pdf_page:04d}:{kind}"


def canonical_ecu_key(name: str) -> str:
    normalized = re.sub(r"\s+", " ", name.strip()).upper()
    for label, key in ECU_LABEL_ALIASES:
        if normalized == label or normalized.startswith((f"{label} ", f"{label}-")):
            return key
    return slug(name)


def infer_ecu_id(
    document_title: str,
    text: str,
    vehicle_id: str = VEHICLE_ID,
) -> str:
    header_lines = [
        re.sub(r"\s+", " ", line.strip()) for line in text.splitlines() if line.strip()
    ][:20]
    top_line = header_lines[0] if header_lines else ""
    if top_line.upper().startswith("DIAGNOSIS SYSTEM"):
        explicit = re.search(
            r"(?i)\bDIAGNOSIS SYSTEM\s*\[([^\]]+)\]",
            top_line,
        )
        if not explicit:
            explicit = re.search(
                r"(?i)\bDIAGNOSIS SYSTEM\s*\((.+)\)",
                top_line,
            )
        if explicit:
            return f"{vehicle_id}:{canonical_ecu_key(explicit.group(1))}"

    normalized = top_line.upper()
    for label, key in ECU_LABEL_ALIASES:
        if normalized == label or normalized.startswith(f"{label} ("):
            return f"{vehicle_id}:{key}"

    known = {
        "ENGINE CONTROL SYSTEM": "ecm",
        "TRANSAXLE & TRANSMISSION": "tcm",
        "BODY CONTROL SYSTEM": "bcm",
        "BRAKE CONTROL SYSTEM": "abs",
        "LAN SYSTEM": "can-network",
        "SECURITY CONTROL SYSTEM": "security-system",
        "METER, WARNING LAMP & INDICATOR": "meter",
        "HEATER & AIR CONDITIONING CONTROL SYSTEM": "hvac",
        "AUDIO, VISUAL & NAVIGATION SYSTEM": "av",
        "POWER SUPPLY, GROUND & CIRCUIT ELEMENTS": "power-distribution",
    }
    key = known.get(document_title.upper(), slug(document_title))
    return f"{vehicle_id}:{key}"


def parse_dtc_title(line: str, code: str) -> tuple[str, str]:
    chunks = [
        re.sub(r"\s+", " ", chunk.strip()) for chunk in re.split(r"\s{2,}", line) if chunk.strip()
    ]
    normalized = [chunk.strip("[]() ").upper() for chunk in chunks]
    native = ""
    code_indexes = [
        index
        for index, chunk in enumerate(normalized)
        if re.fullmatch(r"[PBCU][0-9A-F]{4}(?:\*\d+)?", chunk)
    ]
    for index in code_indexes:
        if normalized[index].split("*", 1)[0] == code:
            if index + 1 < len(normalized) and re.fullmatch(
                r"[0-9A-F]{4}(?:\*\d+)?", normalized[index + 1]
            ):
                native = normalized[index + 1][:4]
            break
    last_code = max(code_indexes, default=-1)
    if native and last_code + 1 < len(normalized):
        last_code += 1
    for chunk in chunks[last_code + 1 :]:
        candidate = chunk.strip()
        prefixed = re.match(
            r"^(?:[PBCU][0-9A-F]{4}(?:\s*,\s*)?)+\s*:\s*(.+)$",
            candidate,
            re.IGNORECASE,
        )
        if prefixed:
            candidate = str(prefixed.group(1)).strip()
        upper = candidate.upper()
        if (
            not candidate
            or re.fullmatch(r"[PBCU]?[0-9A-F]{4}(?:\*\d+)?", upper)
            or re.fullmatch(r"[A-Z]{1,4}-\d{1,4}", upper)
            or re.fullmatch(r"[A-Z]", upper)
            or not re.search(r"[A-Za-z]", candidate)
            or any(character.islower() for character in candidate)
            or upper in {"CRNT", "PAST", "CURRENT", "REFERENCE PAGE"}
            or set(candidate) <= {"-", "\u2014", "\u00d7", " ", "/"}
        ):
            continue
        return native, str(candidate[:120].rstrip())
    return native, ""


def dtc_first_column_text(line: str) -> str:
    if len(line) - len(line.lstrip()) >= 40:
        return ""
    return str(re.split(r"\s{2,}", line.strip(), maxsplit=1)[0]).strip()


def previous_dtc_title(lines: list[str], index: int) -> str:
    continuations = []
    for previous_index in range(index - 1, max(-1, index - 21), -1):
        previous = lines[previous_index]
        candidate = dtc_first_column_text(previous)
        candidate = candidate.lstrip("•*- ").strip()
        upper = candidate.upper()
        if (
            not candidate
            or len(candidate) > 50
            or any(character.islower() for character in candidate)
            or extract_dtc_codes(candidate)
            or re.fullmatch(r"[A-Z]", upper)
            or upper.startswith(("DTC ", "NOTE", "REVISION", "CRNT", "PAST"))
            or upper in HEADER_NAMES
            or re.fullmatch(r"\[[A-Z0-9 _,/-]{2,}\]", upper)
            or not re.search(r"[A-Z]", candidate)
        ):
            continue
        if upper in {"DETECTION", "TECTION"}:
            continuations.insert(0, candidate)
            continue
        if upper == "ULE":
            prefix = ""
            for prefix_index in range(
                previous_index - 1,
                max(-1, previous_index - 6),
                -1,
            ):
                prefix = dtc_first_column_text(lines[prefix_index])
                if not prefix:
                    continue
                if prefix.endswith("-"):
                    continuations.insert(0, candidate)
                    break
                prefix = ""
                break
            if prefix:
                continue
        return join_table_text([candidate, *continuations])
    return ""


def previous_dtc_qualifier(lines: list[str], index: int) -> str:
    for previous in reversed(lines[max(0, index - 20) : index]):
        candidate = dtc_first_column_text(previous)
        upper = candidate.upper()
        if not candidate or extract_dtc_codes(candidate):
            continue
        if re.fullmatch(r"\[[A-Z0-9 _,/-]{2,}\]", upper):
            return candidate
        if not any(character.islower() for character in candidate) and re.search(
            r"[A-Z]", candidate
        ):
            return ""
    return ""


def next_dtc_qualifier(lines: list[str], index: int) -> str:
    for following in lines[index + 1 : index + 3]:
        candidate = dtc_first_column_text(following)
        if not candidate:
            continue
        if extract_dtc_codes(candidate):
            return ""
        if re.fullmatch(r"\[[A-Z0-9 _/-]{2,}\]", candidate):
            return candidate
        return ""
    return ""


def title_score(title: str) -> tuple[int, int]:
    if not title or title in {"]", "[", "-", "\u2014"}:
        return (-100, 0)
    if re.fullmatch(r"[A-Z]{1,4}-\d{1,4}", title):
        return (-50, len(title))
    if re.fullmatch(r"[A-Z]", title):
        return (-50, len(title))
    if re.fullmatch(
        r"\[?[PBCU][0-9A-F]{4}\s*(?:-|TO)\s*"
        r"(?:[PBCU])?[0-9A-F]{4}\]?",
        title,
        re.IGNORECASE,
    ):
        return (-50, len(title))
    letters = sum(character.isalpha() for character in title)
    words = len(title.split())
    return (letters + words * 2, min(len(title), 120))


def _collect_dtc_code_candidates(
    lines: list[str],
    line_index: int,
    code: str,
    *,
    flags: tuple[bool, bool, bool],
) -> list[tuple[str, str]]:
    starts_with_code, is_suffix, srs_layout = flags
    line = lines[line_index]
    native, title = parse_dtc_title(line, code)
    if is_suffix and not starts_with_code:
        title = ""
    code_position = line.upper().find(code)
    before = line[:code_position].strip() if code_position >= 0 else ""
    before_chunks = [
        re.sub(r"\s+", " ", chunk.strip()) for chunk in re.split(r"\s{2,}", before) if chunk.strip()
    ]
    found: list[tuple[str, str]] = []
    if before_chunks:
        candidate = before_chunks[-1].lstrip("•*- ").rstrip("[ ").strip()
        if not re.fullmatch(r"\d+(?:-\d+)?", candidate) and not re.fullmatch(
            r"\[?[PBCU][0-9A-F]{4}\s*(?:-|TO)\s*(?:[PBCU])?[0-9A-F]{4}\]?",
            candidate,
            re.IGNORECASE,
        ):
            found.append((native, candidate))
    if is_suffix and before:
        candidate = re.sub(r"\s+", " ", before).lstrip("•*- ").rstrip("[ ").strip()
        if candidate:
            found.append((native, candidate[:120]))
    found.append((native, title))
    qualifier = (
        previous_dtc_qualifier(lines, line_index) or next_dtc_qualifier(lines, line_index)
        if starts_with_code
        else ""
    )
    if starts_with_code and (title_score(title)[0] < 0 or (srs_layout and qualifier)):
        previous = previous_dtc_title(lines, line_index)
        if previous:
            if qualifier:
                previous = f"{previous} {qualifier}"
            found.append((native, previous))
    return found


def _tcm_midline_dtc_title(line: str) -> str:
    if not re.search(r"\b[A-Z]{1,4}-\d{1,4}\b", line):
        return ""
    cols = [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]
    if (
        len(cols) >= 3
        and not extract_dtc_codes(cols[0])
        and re.search(r"[A-Z]{2,}", cols[0])
        and not any(ch.islower() for ch in cols[0])
    ):
        return str(cols[0][:120])
    return ""


def dtc_definitions(fragment: Mapping[str, object]) -> list[dict[str, object]]:
    if fragment["kind"] != "dtc_index":
        return []
    full_text = str(fragment["text"])
    tcm_table = bool(_TCM_DTC_TABLE_RE.search(full_text))
    lines = full_text.splitlines()
    headings = [
        index
        for index, line in enumerate(lines)
        if re.match(r"^\s*DTC Index\b", line, re.IGNORECASE)
    ]
    if headings:
        lines = lines[headings[-1] + 1 :]
    srs_layout = "srs-airbag-control-system" in str(fragment["id"])
    candidates: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for line_index, line in enumerate(lines):
        line_codes = [code for code in extract_dtc_codes(line) if code != "P0000"]
        if not line_codes:
            continue
        starts_with_code = bool(
            re.match(r"^(?:\[|[-*\u2014]\s*)?[PBCU][0-9A-F]{4}\b", line.lstrip(), re.IGNORECASE)
        )
        suffix_codes = {
            match.group(1).upper()
            for match in re.finditer(r"\[([PBCU][0-9A-F]{4})\]", line, re.IGNORECASE)
        }
        if not starts_with_code and not suffix_codes:
            title = _tcm_midline_dtc_title(line) if tcm_table else ""
            if title:
                for code in line_codes:
                    candidates[code].append(("", title))
            continue
        for code in line_codes:
            candidates[code].extend(
                _collect_dtc_code_candidates(
                    lines,
                    line_index,
                    code,
                    flags=(starts_with_code, code in suffix_codes, srs_layout),
                )
            )

    rows: list[dict[str, object]] = []
    for code, choices in sorted(candidates.items()):
        native, title = max(choices, key=lambda item: title_score(item[1]))
        rows.append(
            {
                "id": f"{fragment['id']}:{code.lower()}",
                "dataset_id": fragment["dataset_id"],
                "code": code,
                "native_code": native,
                "title": title,
                "ecu_id": fragment["ecu_id"],
                "vehicle_id": fragment["vehicle_id"],
                "applicability_status": "exact_manual",
                "definition_kind": "dtc_index",
                "source_fragment_id": fragment["id"],
            }
        )
    return rows


def header_positions(lines: list[str]) -> list[tuple[str, int]]:
    order = (
        "ECM",
        "4WD",
        "AV",
        "BCM",
        "TCM",
        "AFS",
        "M&A",
        "STRG",
        "RAS",
        "ADP",
        "ABS",
        "ICC",
        "IPDM-E",
    )
    positions: dict[str, int] = {}
    for line in lines:
        if "ECM" not in line and line.strip() != "AV":
            continue
        for name in order:
            match = re.search(rf"(?<!\S){re.escape(name)}(?!\S)", line)
            if match:
                positions[name] = match.start()
    return [(name, positions[name]) for name in order if name in positions]


def _extract_can_routes(line: str, positions: list[tuple[str, int]]) -> dict[str, str]:
    routes: dict[str, str] = {}
    for name, position in positions:
        window = line[max(0, position - 1) : position + max(2, len(name))]
        match = re.search(r"(?<![A-Z])([TR])(?![A-Z])", window)
        if match:
            routes[name] = match.group(1)
    return routes


def _collect_can_matrix_rows(
    lines: list[str],
    matrix_start: int,
    positions: list[tuple[str, int]],
) -> dict[str, dict[str, set[str]]]:
    boundary = min(position for _name, position in positions)
    current = ""
    rows: dict[str, dict[str, set[str]]] = {}
    pending = ""
    for line in lines[matrix_start + 1 :]:
        if line.lstrip().startswith("Revision:"):
            break
        left = re.sub(r"\s+", " ", line[:boundary].strip())
        routes = _extract_can_routes(line, positions)
        if left and "Signal name/Connecting unit" not in left:
            if not routes and not left.lower().endswith(("signal", "signal*")):
                if len(left) <= 50 and any(character.islower() for character in left):
                    pending = f"{pending} {left}".strip()
                continue
            current = f"{pending} {left}".strip().rstrip("*").strip()
            pending = ""
        if not current or not routes:
            continue
        entry = rows.setdefault(current, {"transmitters": set(), "receivers": set()})
        for ecu, direction in routes.items():
            entry["transmitters" if direction == "T" else "receivers"].add(ecu)
    return rows


def can_signals(fragment: Mapping[str, object]) -> list[dict[str, object]]:
    if fragment["kind"] != "can_signal_matrix":
        return []
    lines = str(fragment["text"]).splitlines()
    positions = header_positions(lines[:35])
    if len(positions) < 6:
        return []
    matrix_start = next(
        (index for index, line in enumerate(lines) if "Signal name/Connecting unit" in line),
        -1,
    )
    if matrix_start < 0:
        return []
    rows = _collect_can_matrix_rows(lines, matrix_start, positions)
    return [
        {
            "id": f"{fragment['id']}:{keyed_slug(name)}",
            "dataset_id": fragment["dataset_id"],
            "name": name,
            "vehicle_id": fragment["vehicle_id"],
            "bus": "v36-primary-can",
            "transmitters": sorted(routes["transmitters"]),
            "receivers": sorted(routes["receivers"]),
            "can_id": "",
            "dlc": "",
            "period_ms": "",
            "start_bit": "",
            "bit_length": "",
            "byte_order": "",
            "signed": "",
            "factor": "",
            "addend": "",
            "unit": "",
            "binding_status": "unknown",
            "source_fragment_id": fragment["id"],
        }
        for name, routes in sorted(rows.items())
    ]
