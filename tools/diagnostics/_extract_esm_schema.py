"""Source pack schema, regex patterns, vocabulary constants, and sidebar helpers for ESMs."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tools.diagnostics.catalog import REFS, CatalogError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path


def row_int(row: Mapping[str, object], key: str) -> int:
    value = row[key]
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return int(str(value))


DEFAULT_PACK = REFS / "nissan-esm-2007-g35-sedan" / "source_pack.toml"
DATASET_ID = "nissan-esm-2007-g35-sedan-v1"
VEHICLE_ID = "infiniti-g35-sedan-2007-usdm-vq35hr"
REFERENCE_POPPLER_VERSION = "26.09.0"
EXPECTED_COUNTS = {
    "expected_documents": "documents",
    "expected_ecm_dtc": "ecm_dtc",
    "expected_parameters": "diagnostic_parameters",
    "expected_operations": "diagnostic_operations",
    "expected_can_signals": "can_signals",
}
ENGINE_TAG_RE = re.compile(r"\[([A-Z0-9]+)\]")
HEADER_LINES = 4


@dataclass(frozen=True)
class SourcePack:
    """Dataset identity, vehicle identities, and declared inventory for
    one ESM corpus.

    ``engine_sections`` maps the engine tag that a multi-engine manual prints
    on the running header of each engine-specific page to the vehicle identity
    of that engine; pages without a declared tag belong to ``vehicle_id``.
    """

    path: Path
    dataset_id: str
    vehicle_id: str
    expected_documents: int
    engine_sections: tuple[tuple[str, str], ...] = ()
    expected_counts: tuple[tuple[str, int], ...] = ()

    @property
    def output(self) -> Path:
        return self.path.parent


def load_pack(path: Path) -> SourcePack:
    with path.open("rb") as source:
        raw = tomllib.load(source)
    missing = [key for key in ("id", "vehicle_id", "expected_documents") if key not in raw]
    if missing:
        raise CatalogError(f"{path}: source pack omits {', '.join(missing)}")
    expected = {}
    for key, value in raw.items():
        if not key.startswith("expected_"):
            continue
        if key not in EXPECTED_COUNTS:
            raise CatalogError(f"{path}: unknown inventory key {key}")
        if type(value) is not int or value < 0:
            raise CatalogError(f"{path}: {key} must be a nonnegative integer")
        expected[key] = value
    sections = raw.get("engine_sections", {})
    if not isinstance(sections, dict) or not all(
        isinstance(vehicle, str) and ENGINE_TAG_RE.fullmatch(f"[{tag}]")
        for tag, vehicle in sections.items()
    ):
        raise CatalogError(f"{path}: engine_sections must map engine tags to vehicle ids")
    if sections and str(raw["vehicle_id"]) not in sections.values():
        raise CatalogError(f"{path}: engine_sections omits the pack vehicle {raw['vehicle_id']}")
    return SourcePack(
        path=path,
        dataset_id=str(raw["id"]),
        vehicle_id=str(raw["vehicle_id"]),
        expected_documents=int(raw["expected_documents"]),
        engine_sections=tuple(sorted(sections.items())),
        expected_counts=tuple(sorted(expected.items())),
    )


def validate_inventory(pack: SourcePack, catalog: dict[str, list[dict[str, object]]]) -> None:
    """Refuse every declared inventory mismatch before publishing projections."""
    expected = dict(pack.expected_counts)
    expected["expected_documents"] = pack.expected_documents
    counts = {key: len(rows) for key, rows in catalog.items()}
    counts["diagnostic_operations"] = sum(
        1 for row in catalog["diagnostic_operations"] if row.get("kind") != "dtc_work_support"
    )
    counts["ecm_dtc"] = len(
        {row["code"] for row in catalog["dtc_definitions"] if str(row["ecu_id"]).endswith(":ecm")}
    )
    failures = [
        f"{key}: extracted {counts[EXPECTED_COUNTS[key]]}, expected {value}"
        for key, value in sorted(expected.items())
        if counts[EXPECTED_COUNTS[key]] != value
    ]
    if failures:
        raise CatalogError(f"{pack.path}: inventory mismatch: " + "; ".join(failures))


def page_vehicle_id(text: str, pack: SourcePack, where: str) -> str:
    """Return the vehicle identity of one page from its running-header tag.

    A manual that covers several engines prints the engine of every
    engine-specific page in brackets on the running-header line, as in
    ``< BASIC INSPECTION >  [VQ25HR]``.
    """
    sections = dict(pack.engine_sections)
    if not sections:
        return pack.vehicle_id
    header = [line for line in text.splitlines() if line.strip()][:HEADER_LINES]
    tags = {tag for line in header for tag in ENGINE_TAG_RE.findall(line) if tag in sections}
    if len(tags) > 1:
        raise CatalogError(f"{where}: running header names engines {', '.join(sorted(tags))}")
    return sections[tags.pop()] if tags else pack.vehicle_id


DOCUMENT_FIELDS = (
    "id",
    "dataset_id",
    "filename",
    "title",
    "section_code",
    "sha256",
    "page_count",
    "source_path",
)
DISCOVERY_FIELDS = (
    "document_id",
    "dtc_index",
    "data_monitor",
    "active_test",
    "work_support",
    "fail_safe",
    "can_signal_matrix",
    "terminal_reference",
    "freeze_frame",
    "srt",
    "service_06",
    "fragments",
    "dtc_tokens",
)
DTC_FIELDS = (
    "id",
    "dataset_id",
    "code",
    "native_code",
    "title",
    "ecu_id",
    "vehicle_id",
    "applicability_status",
    "definition_kind",
    "source_fragment_id",
)
PARAMETER_FIELDS = (
    "id",
    "dataset_id",
    "name",
    "ecu_id",
    "unit",
    "description",
    "conditions",
    "remarks",
    "protocol",
    "external_id",
    "request_hex",
    "response_offset",
    "response_length",
    "byte_order",
    "signed",
    "factor",
    "addend",
    "formula",
    "applicability_status",
    "verification_status",
    "source_fragment_id",
)
OPERATION_FIELDS = (
    "id",
    "dataset_id",
    "kind",
    "name",
    "ecu_id",
    "description",
    "conditions",
    "usage",
    "protocol",
    "request_hex",
    "read_only",
    "executable",
    "applicability_status",
    "verification_status",
    "source_fragment_id",
)
CAN_FIELDS = (
    "id",
    "dataset_id",
    "name",
    "vehicle_id",
    "bus",
    "transmitters",
    "receivers",
    "can_id",
    "dlc",
    "period_ms",
    "start_bit",
    "bit_length",
    "byte_order",
    "signed",
    "factor",
    "addend",
    "unit",
    "binding_status",
    "source_fragment_id",
)
UNPARSED_FIELDS = (
    "id",
    "dataset_id",
    "document_id",
    "pdf_page",
    "page_label",
    "kind",
    "reason",
    "source_fragment_id",
)

KIND_PATTERNS = {
    "dtc_index": re.compile(r"(?mi)^\s*DTC Index\s*(?:INFOID|$)"),
    "data_monitor": re.compile(
        r"(?mi)^\s*(?:DATA MONITOR MODE|DATA MONITOR)\s*"
        r"(?:[A-Z]{1,4}\s*)?(?:INFOID|$)"
    ),
    "active_test": re.compile(
        r"(?mi)^\s*(?:ACTIVE TEST MODE|ACTIVE TEST)\s*"
        r"(?:[A-Z]{1,4}\s*)?(?:INFOID|$)"
    ),
    "work_support": re.compile(
        r"(?mi)^\s*(?:DTC )?(?:WORK SUPPORT MODE|WORK SUPPORT)\s*"
        r"(?:[A-Z]{1,4}\s*)?(?:INFOID|$)"
    ),
    "fail_safe": re.compile(r"(?mi)^\s*Fail[- ]?Safe\s*(?:INFOID|$)"),
    "can_signal_matrix": re.compile(r"(?mi)^\s*CAN Communication Signal Chart\s*(?:INFOID|$)"),
    "terminal_reference": re.compile(
        r"(?mi)^\s*(?:ECU DIAGNOSIS|ECM Terminals and Reference Value|"
        r"Reference Value)\s*(?:INFOID|$)"
    ),
    "freeze_frame": re.compile(r"(?mi)^\s*(?:DTC AND FREEZE FRAME DATA|Freeze Frame Data)"),
    "srt": re.compile(r"(?mi)^\s*(?:How to Set SRT Code|SRT STATUS|SRT WORK SUPPORT)"),
    "service_06": re.compile(r"(?mi)^\s*(?:Test Value and Test Limit|Service \$06)"),
}
MENTION_PATTERNS = {
    kind: re.compile(pattern, re.IGNORECASE)
    for kind, pattern in {
        "dtc_index": r"\bDTC Index\b",
        "data_monitor": r"\bDATA MONITOR\b",
        "active_test": r"\bACTIVE TEST\b",
        "work_support": r"\bWORK SUPPORT\b",
        "fail_safe": r"\bFail[- ]?Safe\b",
        "can_signal_matrix": r"\bCAN Communication Signal Chart\b",
        "terminal_reference": r"\bterminal(?:s)? and reference value\b",
        "freeze_frame": r"\bfreeze frame\b",
        "srt": r"\bSRT\b",
        "service_06": r"(?:Service \$06|Test Value and Test Limit)",
    }.items()
}
INFOID_RE = re.compile(r"INFOID:\s*([0-9]+)")
PAGE_LABEL_RE = re.compile(r"\b([A-Z]{1,4}-\d{1,4})\b")
QUOTED_OPERATION_RE = re.compile(
    r"[\"\u201c]([^\"\u201d]{2,60})[\"\u201d]\s+in\s+"
    r"[\"\u201c](WORK SUPPORT|ACTIVE TEST)",
    re.IGNORECASE,
)
UNIT_ATOMS = {
    "%",
    "0.0/8",
    "0/1/2/3/4/5",
    "a",
    "auto",
    "btdc",
    "btcd",
    "count",
    "counts",
    "bar",
    "d/s",
    "deg",
    "deg/s",
    "degree",
    "g/s",
    "g·m/s",
    "hi/low",
    "hz",
    "kpa",
    "km/h",
    "km/h (mph)",
    "kg/h",
    "km",
    "l",
    "lit.",
    "ma",
    "m",
    "mm",
    "mile",
    "m/s",
    "m/s2",
    "mpa",
    "mph",
    "ms",
    "msec",
    "mv",
    "off/on",
    "off",
    "ohm",
    "ok/\u2013",
    "on/off",
    "psi",
    "rich/lean",
    "rpm",
    "run/stop",
    "sec",
    "steps",
    "shor/mid/long",
    "v",
    "tr/min (rpm)",
    "yet/cmplt",
    "yet",
    "done",
    "°c",
    "°ca",
    "°f",
    "°",
}
NAME_CONTINUATIONS = {
    "ANCE",
    "BACK",
    "CONT",
    "CONT/V",
    "ING",
    "LAY",
    "SEN",
    "SENSOR",
    "SETTING",
    "TEMP",
    "TION",
    "TROL",
    "TROL/V",
}
HEADER_NAMES = {
    "CAUTION",
    "CAUTION:",
    "CONTENTS",
    "DTC WORK SUPPORT",
    "MONITORED ITEM",
    "TEST ITEM",
    "TEST ITEM LIST",
    "WORK ITEM",
    "CONDITION",
    "DESCRIPTION",
    "REMARKS",
    "UNIT",
    "JUDGEMENT",
    "CHECK ITEM",
    "USAGE",
    "SIGNALS",
    "MENU",
    "FROM",
    "MAIN",
    "SELECTION",
    "PLAY",
    "NORMAL OPERATION",
}
RESERVED_PREFIXES = (
    "ACTIVE TEST",
    "CONSULT",
    "DATA MONITOR",
    "DIAGNOSIS",
    "ECU DIAGNOSIS",
    "FUNCTION DIAGNOSIS",
    "SELF-DIAG",
    "SELECTION FROM MENU",
    "WORK SUPPORT",
)
TABLE_MARKERS = {
    "data_monitor": re.compile(r"(?i)\b(?:Monitored item|Monitor item|Display item(?: List)?)\b"),
    "active_test": re.compile(r"(?i)\bTEST ITEM\b"),
    "work_support": re.compile(r"(?i)\bWORK ITEM\b"),
}
MODE_HEADING_RE = re.compile(
    r"^\s*(DATA (?:MONITOR|MIONITOR)(?: MODE)?|ACTIVE TEST(?: MODE)?|"
    r"(?:DTC )?WORK SUPPORT(?: MODE)?|SELF-DIAG(?:NOSTIC)? RESULT(?:S)? MODE)"
    r"\s*(?:[A-Z]{1,4})?\s*$",
    re.IGNORECASE,
)

ECU_LABEL_ALIASES = (
    ("ABS ACTUATOR AND ELECTRIC UNIT (CONTROL UNIT)", "abs"),
    ("UNIFIED METER AND A/C AMP.", "unified-meter-and-a-c-amp"),
    ("ICC SENSOR INTEGRATED UNIT", "icc-sensor-integrated-unit"),
    ("4WAS FRONT CONTROL UNIT", "4was-front-control-unit"),
    ("4WAS MAIN CONTROL UNIT", "4was-main-control-unit"),
    ("DRIVER SEAT CONTROL UNIT", "driver-seat-c-u"),
    ("DRIVER SEAT C/U", "driver-seat-c-u"),
    ("DIAGNOSIS SENSOR UNIT", "srs-diagnosis-sensor-unit"),
    ("AV CONTROL UNIT", "av-control-unit"),
    ("AWD CONTROL UNIT", "awd-control-unit"),
    ("AFS CONTROL UNIT", "afs"),
    ("COMBINATION METER", "combination-meter"),
    ("METER/M&A", "unified-meter-and-a-c-amp"),
    ("IPDM E/R", "ipdm-e-r"),
    ("AUTO AMP.", "auto-amp"),
    ("TRANSMISSION", "tcm"),
    ("BCM", "bcm"),
    ("TCM", "tcm"),
    ("ECM", "ecm"),
    ("ABS", "abs"),
    ("AFS", "afs"),
)

TABLE_COLUMN_PATTERNS = {
    "data_monitor": (
        ("name", re.compile(r"\b(?:MONITORED ITEM|MONITOR ITEM|DISPLAY ITEM)\b", re.IGNORECASE)),
        ("unit", re.compile(r"\bUNIT\b", re.IGNORECASE)),
        (
            "description",
            re.compile(
                r"\b(?:DESCRIPTION|CONTENTS|DISPLAY CONTENT|VEHICLE STATUS)\b",
                re.IGNORECASE,
            ),
        ),
        ("conditions", re.compile(r"\bCONDITION\b", re.IGNORECASE)),
        (
            "remarks",
            re.compile(
                r"\b(?:REMARKS|REFERENCE VALUE(?:\s+IN)?|SPECIFICATION)\b",
                re.IGNORECASE,
            ),
        ),
    ),
    "active_test": (
        ("name", re.compile(r"\bTEST ITEM\b", re.IGNORECASE)),
        (
            "conditions",
            re.compile(
                r"\b(?:CONDITION|OPERATION(?: ITEM)?|CONTROL SIGNAL)\b",
                re.IGNORECASE,
            ),
        ),
        (
            "description",
            re.compile(r"\b(?:JUDGEMENT|DESCRIPTION|REMARKS)\b", re.IGNORECASE),
        ),
        ("usage", re.compile(r"\bCHECK ITEM(?:\s+\(REMEDY\))?\b", re.IGNORECASE)),
    ),
    "work_support": (
        (
            "name",
            re.compile(
                r"\b(?:DTC WORK SUPPORT ITEM|WORK ITEM|MONITOR ITEM)\b",
                re.IGNORECASE,
            ),
        ),
        ("conditions", re.compile(r"\bCONDITION\b", re.IGNORECASE)),
        ("description", re.compile(r"\bDESCRIPTION\b", re.IGNORECASE)),
        ("usage", re.compile(r"\b(?:CHECK ITEM|USAGE)\b", re.IGNORECASE)),
    ),
}

PAGE_SIDEBAR_CODES = {
    "ADP",
    "AV",
    "BCS",
    "BRC",
    "CCS",
    "DEF",
    "DLK",
    "DLN",
    "EC",
    "EXL",
    "INL",
    "MIR",
    "MWI",
    "PCS",
    "PWC",
    "RF",
    "SEC",
    "STC",
    "TM",
    "WCS",
    "WT",
}


def page_sidebar_start(lines: list[str]) -> int | None:
    positions = []
    preferred = []
    for line in lines:
        match = re.search(r"\s{3,}([A-Z]{1,4})\s*$", line)
        if not match:
            continue
        code = match.group(1)
        if code in PAGE_SIDEBAR_CODES:
            preferred.append(match.start(1))
        elif len(code) == 1 and code in "ABCDEFGHIJKLMNOP":
            positions.append(match.start(1))
    candidates = preferred or positions
    if not candidates:
        return None
    clusters: list[list[int]] = []
    for position in sorted(candidates):
        if clusters and position - clusters[-1][-1] <= 3:
            clusters[-1].append(position)
        else:
            clusters.append([position])
    cluster = max(clusters, key=lambda values: (len(values), max(values)))
    return sorted(cluster)[len(cluster) // 2]


def strip_page_sidebar(
    line: str,
    sidebar_start: int | None = None,
) -> str:
    match = re.search(r"\s{3,}([A-Z]{1,4})\s*$", line)
    if match and (
        sidebar_start is not None
        and match.start(1) >= sidebar_start - 3
        and (
            (len(match.group(1)) == 1 and match.group(1) in "ABCDEFGHIJKLMNOP")
            or match.group(1) in PAGE_SIDEBAR_CODES
        )
    ):
        return line[: match.start()]
    return line


def join_table_text(parts: Iterable[str]) -> str:
    result = ""
    for part in parts:
        value = re.sub(r"\s+", " ", part.strip())
        if not value or value.upper() in HEADER_NAMES:
            continue
        if not re.search(r"[A-Za-z0-9]", value):
            continue
        if result.endswith("-") and not result.endswith(" -"):
            if value.startswith("* "):
                value = value[2:].lstrip()
            if re.search(r"\bCONSULT-$", result):
                result += value
            else:
                result = result[:-1] + value
        else:
            result = f"{result} {value}".strip()
    return result
