"""Schemas, source readers, and parameter/request builders for 370Z-CAN-Logger."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import re
import sys

_DIAG_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIAG_DIR not in sys.path:
    sys.path.insert(0, _DIAG_DIR)

from catalog import (  # noqa: E402
    CatalogError,
    REFS,
    ROOT,
    keyed_slug,
    normalize_hex,
    sha256_file,
    sha256_text,
    slug,
)


DATASET_ID = "370z-can-logger-2025-07-05"
REVISION = "2decbc957523ee46dd39b3e3a7594e23ad7eee97"
SOURCE_URL = "https://github.com/TihanPelser/370Z-CAN-Logger"
SOURCE_LICENSE = "MIT"
VEHICLE_ID = "nissan-370z-z34-community"
ECU_ID = f"{VEHICLE_ID}:ecm"
DEFAULT_OUTPUT = REFS / "public" / "370z-can-logger"
DEFAULT_SOURCE_ROOT = ROOT / "refs" / "diagnostic-sources" / "370z-can-logger"

SOURCE_FILES = (
    "candata/consult.csv",
    "candata/extended_pids.csv",
    "candata/standard_pids.csv",
    "candata/370z_can.csv",
    "candata/ids.csv",
    "candata/signals.csv",
    "candata/more_signals.csv",
    "can_decoder_cli.py",
    "LICENSE",
)

DOCUMENT_FIELDS = (
    "id",
    "dataset_id",
    "filename",
    "title",
    "kind",
    "sha256",
    "source_url",
    "revision",
    "license",
    "applicability_status",
)
PARAMETER_FIELDS = (
    "id",
    "dataset_id",
    "name",
    "ecu_id",
    "unit",
    "description",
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
REQUEST_FIELDS = (
    "id",
    "dataset_id",
    "protocol",
    "service_id",
    "identifier",
    "request_hex",
    "response_length",
    "read_only",
    "operation_kind",
    "ecu_id",
    "vehicle_id",
    "applicability_status",
    "verification_status",
    "source_fragment_id",
)
CAN_FRAME_FIELDS = (
    "id",
    "dataset_id",
    "vehicle_id",
    "bus",
    "can_id",
    "dlc",
    "period_ms",
    "source",
    "function",
    "interpretation",
    "verification_status",
    "applicability_status",
    "source_fragment_id",
)
CAN_SIGNAL_FIELDS = (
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
CAN_BINDING_FIELDS = (
    "id",
    "dataset_id",
    "vehicle_id",
    "bus",
    "can_id",
    "signal_name",
    "byte_offset",
    "byte_length",
    "bit_offset",
    "bit_length",
    "byte_order",
    "signed",
    "factor",
    "addend",
    "unit",
    "formula",
    "value_map",
    "verification_status",
    "applicability_status",
    "source_fragment_id",
)


def document_id(relative_path: str) -> str:
    return f"{DATASET_ID}:{slug(relative_path)}"


def source_fragment(
    relative_path: str,
    line_start: int,
    line_end: int,
    kind: str,
    text: str,
    heading: str = "",
) -> dict[str, object]:
    fragment = {
        "id": (
            f"{document_id(relative_path)}:"
            f"l{line_start:04d}-l{line_end:04d}:{slug(kind)}"
        ),
        "dataset_id": DATASET_ID,
        "document_id": document_id(relative_path),
        "line_start": line_start,
        "line_end": line_end,
        "kind": kind,
        "heading": heading,
        "ecu_id": ECU_ID,
        "vehicle_id": VEHICLE_ID,
        "text_sha256": sha256_text(text),
        "text": text,
    }
    return fragment


def read_csv_rows(
    source_root: Path, relative_path: str, *, delimiter: str = ","
) -> tuple[list[dict[str, str]], list[dict[str, object]]]:
    path = source_root / relative_path
    rows: list[dict[str, str]] = []
    fragments: list[dict[str, object]] = []
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source, delimiter=delimiter)
        previous_line = 1
        for row in reader:
            start = previous_line + 1
            end = reader.line_num
            previous_line = end
            normalized = {
                str(key): (value or "").strip()
                for key, value in row.items()
                if key is not None
            }
            text = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
            fragment = source_fragment(
                relative_path,
                start,
                end,
                f"source_row_{Path(relative_path).stem}",
                text,
                next(iter(normalized.values()), ""),
            )
            normalized["_fragment_id"] = str(fragment["id"])
            normalized["_line_start"] = str(start)
            normalized["_line_end"] = str(end)
            rows.append(normalized)
            fragments.append(fragment)
    return rows, fragments


def parse_float(value: str) -> str:
    text = value.strip().lower()
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return match.group(0) if match else ""


def parse_period_ms(value: str) -> str:
    match = re.search(r"(\d+(?:\.\d+)?)\s*ms", value, re.IGNORECASE)
    return match.group(1) if match else ""


def clean_can_id(value: str) -> str:
    compact = value.strip().upper()
    if compact.startswith("0X"):
        compact = compact[2:]
    if not re.fullmatch(r"[0-9A-F]{1,8}", compact):
        raise CatalogError(f"invalid CAN identifier: {value!r}")
    return f"0x{int(compact, 16):03X}"


def build_documents(source_root: Path) -> list[dict[str, object]]:
    documents = []
    for relative_path in SOURCE_FILES:
        path = source_root / relative_path
        if not path.is_file():
            raise CatalogError(f"{path}: required source file is missing")
        documents.append(
            {
                "id": document_id(relative_path),
                "dataset_id": DATASET_ID,
                "filename": relative_path,
                "title": Path(relative_path).name,
                "kind": "source_file",
                "sha256": sha256_file(path),
                "source_url": f"{SOURCE_URL}/blob/{REVISION}/{relative_path}",
                "revision": REVISION,
                "license": SOURCE_LICENSE,
                "applicability_status": "homologous_community",
            }
        )
    return documents


def parameter_row(
    *,
    fragment_id: str,
    name: str,
    unit: str = "",
    description: str = "",
    remarks: str = "",
    protocol: str,
    external_id: str = "",
    request_hex: str = "",
    response_length: str = "",
    formula: str = "",
    verification_status: str = "community_defined",
) -> dict[str, object]:
    identity = external_id or name
    return {
        "id": f"{fragment_id}:parameter:{keyed_slug(identity)}",
        "dataset_id": DATASET_ID,
        "name": name,
        "ecu_id": ECU_ID,
        "unit": unit,
        "description": description,
        "remarks": remarks,
        "protocol": protocol,
        "external_id": external_id,
        "request_hex": request_hex,
        "response_offset": "",
        "response_length": response_length,
        "byte_order": "",
        "signed": "",
        "factor": "",
        "addend": "",
        "formula": formula,
        "applicability_status": "homologous_community",
        "verification_status": verification_status,
        "source_fragment_id": fragment_id,
    }


def request_row(
    *,
    fragment_id: str,
    protocol: str,
    service_id: str,
    identifier: str,
    request_hex: str,
    response_length: str,
) -> dict[str, object]:
    return {
        "id": f"{fragment_id}:request:{normalize_hex(request_hex)}",
        "dataset_id": DATASET_ID,
        "protocol": protocol,
        "service_id": service_id,
        "identifier": identifier,
        "request_hex": normalize_hex(request_hex),
        "response_length": response_length,
        "read_only": True,
        "operation_kind": "data_read",
        "ecu_id": ECU_ID,
        "vehicle_id": VEHICLE_ID,
        "applicability_status": "homologous_community",
        "verification_status": "community_reported",
        "source_fragment_id": fragment_id,
    }


def build_parameters_and_requests(
    source_root: Path,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    parameters: list[dict[str, object]] = []
    requests: list[dict[str, object]] = []
    fragments: list[dict[str, object]] = []

    consult_rows, source_fragments = read_csv_rows(
        source_root, "candata/consult.csv"
    )
    fragments.extend(source_fragments)
    for row in consult_rows:
        name = row["Monitor Item"]
        if not name:
            continue
        remarks = "; ".join(
            value
            for value in (
                row.get("Condition", ""),
                row.get("Values/Status", ""),
                row.get("Notes", ""),
            )
            if value
        )
        parameters.append(
            parameter_row(
                fragment_id=row["_fragment_id"],
                name=name,
                unit=row.get("Units", ""),
                description=row.get("Description", ""),
                remarks=remarks,
                protocol="consult",
                external_id=row.get("#", ""),
                verification_status="community_transcribed",
            )
        )

    extended_rows, source_fragments = read_csv_rows(
        source_root, "candata/extended_pids.csv"
    )
    fragments.extend(source_fragments)
    for row in extended_rows:
        pid = row["PID"].upper()
        if not re.fullmatch(r"[0-9A-F]{4}", pid):
            continue
        request = f"22{pid}"
        name = row.get("Name", "") or f"Unknown CID 0x{pid}"
        notes = "; ".join(
            value
            for value in (
                row.get("Notes:", ""),
                row.get("Unnamed: 11", ""),
            )
            if value
        )
        parameters.append(
            parameter_row(
                fragment_id=row["_fragment_id"],
                name=name,
                description=row.get("Description", ""),
                remarks=notes,
                protocol="iso-14229-service-22",
                external_id=f"0x{pid}",
                request_hex=request,
                response_length=parse_float(row.get("Bytes", "")),
                formula=row.get("Description", ""),
                verification_status="community_measured",
            )
        )
        requests.append(
            request_row(
                fragment_id=row["_fragment_id"],
                protocol="iso-14229-service-22",
                service_id="0x22",
                identifier=f"0x{pid}",
                request_hex=request,
                response_length=parse_float(row.get("Bytes", "")),
            )
        )

    standard_rows, source_fragments = read_csv_rows(
        source_root, "candata/standard_pids.csv"
    )
    fragments.extend(source_fragments)
    for row in standard_rows:
        pid = row["PID"].upper()
        if not re.fullmatch(r"[0-9A-F]{2}", pid):
            continue
        request = f"01{pid}"
        description = row.get("Description", "")
        notes = "; ".join(
            value
            for value in (
                row.get("Min value", ""),
                row.get("Max value", ""),
                row.get("Notes:", ""),
                row.get("Unnamed: 9", ""),
            )
            if value
        )
        parameters.append(
            parameter_row(
                fragment_id=row["_fragment_id"],
                name=description or f"SAE PID 0x{pid}",
                unit=row.get("Units", ""),
                description=description,
                remarks=notes,
                protocol="sae-j1979-service-01",
                external_id=f"0x{pid}",
                request_hex=request,
                response_length=parse_float(row.get("Bytes", "")),
                formula=row.get("Formula", ""),
                verification_status="standard_definition",
            )
        )
        requests.append(
            request_row(
                fragment_id=row["_fragment_id"],
                protocol="sae-j1979-service-01",
                service_id="0x01",
                identifier=f"0x{pid}",
                request_hex=request,
                response_length=parse_float(row.get("Bytes", "")),
            )
        )

    return parameters, requests, fragments
