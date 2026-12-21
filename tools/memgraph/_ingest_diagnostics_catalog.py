"""Diagnostic catalog schema, loader, validation, and canonical ID builders."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
DIAGNOSTICS = ROOT / "refs" / "diagnostics"
_DIAGNOSTICS_TOOLS = str(ROOT / "tools" / "diagnostics")
if _DIAGNOSTICS_TOOLS not in sys.path:
    sys.path.insert(0, _DIAGNOSTICS_TOOLS)

from catalog import (  # noqa: E402
    CatalogError,
    normalize_hex,
    read_csv,
    read_jsonl,
    slug,
)

BOLT = "bolt://localhost:7687"
GRAPH_SCOPE = "vq-diagnostics-v1"
LEGACY_DATASET_IDS = ("obd2ools-d27c9a2",)
DTC_RE = re.compile(r"^[PBCU][0-9A-F]{4}$")

COLLECTION_FILES = {
    "documents": ("documents.csv", read_csv),
    "fragments": ("fragments.jsonl", read_jsonl),
    "dtc_definitions": ("dtc_definitions.csv", read_csv),
    "rom_dtc_descriptors": ("rom_dtc_descriptors.csv", read_csv),
    "diagnostic_parameters": ("diagnostic_parameters.csv", read_csv),
    "diagnostic_requests": ("diagnostic_requests.csv", read_csv),
    "request_parameters": ("request_parameters.csv", read_csv),
    "diagnostic_operations": ("diagnostic_operations.csv", read_csv),
    "can_frames": ("can_frames.csv", read_csv),
    "can_signals": ("can_signals.csv", read_csv),
    "can_bindings": ("can_bindings.csv", read_csv),
}

EXPECTED_KEYS = {
    "expected_documents": "documents",
    "expected_descriptors": "rom_dtc_descriptors",
    "expected_parameters": "diagnostic_parameters",
    "expected_requests": "diagnostic_requests",
    "expected_operations": "diagnostic_operations",
    "expected_can_frames": "can_frames",
    "expected_can_signals": "can_signals",
    "expected_can_bindings": "can_bindings",
    "expected_request_parameter_links": "request_parameters",
}

SECTION_KINDS = {
    "dtc_index",
    "dtc_detail",
    "data_monitor",
    "active_test",
    "work_support",
    "fail_safe",
    "can_signal_matrix",
    "terminal_reference",
    "freeze_frame",
    "srt",
    "service_06",
    "register_table",
}

BOOL_FIELDS = {
    "executable",
    "read_only",
    "signed",
    "manual_send",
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
}
INT_FIELDS = {
    "page_count",
    "pdf_page",
    "line_start",
    "line_end",
    "index",
    "dlc",
    "byte_offset",
    "byte_length",
    "bit_offset",
    "bit_length",
    "response_offset",
    "response_length",
    "first_byte",
    "model_year",
    "expected_documents",
    "expected_pages",
    "expected_ecm_dtc",
    "expected_can_signals",
    "expected_descriptors",
    "expected_parameters",
    "expected_requests",
    "expected_operations",
    "expected_can_frames",
    "expected_can_bindings",
    "expected_service_22",
    "expected_request_parameter_links",
}
FLOAT_FIELDS = {"factor", "addend", "period_ms"}
LIST_FIELDS = {"transmitters", "receivers", "dtc_codes"}

INDEXES = (
    ("SourcePack", "id"),
    ("SourceDocument", "id"),
    ("SourceDocument", "dataset_id"),
    ("SourceFragment", "id"),
    ("SourceFragment", "dataset_id"),
    ("VehicleVariant", "id"),
    ("Ecu", "id"),
    ("DtcCode", "code"),
    ("DtcDefinition", "id"),
    ("DtcDefinition", "dataset_id"),
    ("DiagnosticSection", "id"),
    ("RomDtcDescriptor", "id"),
    ("RomDtcDescriptor", "dataset_id"),
    ("DiagnosticParameter", "id"),
    ("ParameterDefinition", "id"),
    ("ParameterDefinition", "dataset_id"),
    ("DiagnosticRequest", "id"),
    ("DiagnosticRequest", "dataset_id"),
    ("DiagnosticService", "id"),
    ("DiagnosticOperation", "id"),
    ("DiagnosticOperation", "dataset_id"),
    ("CanSignal", "id"),
    ("CanSignalDefinition", "id"),
    ("CanFrame", "id"),
    ("CanFrameDefinition", "id"),
    ("CanSignalBinding", "id"),
)


@dataclass
class Dataset:
    directory: Path
    pack: dict[str, Any]
    collections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return str(self.pack["id"])


@dataclass
class Catalog:
    datasets: list[Dataset]

    def all(self, collection: str) -> list[dict[str, Any]]:
        return [
            row
            for dataset in self.datasets
            for row in dataset.collections.get(collection, [])
        ]

    @property
    def dataset_ids(self) -> list[str]:
        return [dataset.id for dataset in self.datasets]


def load_catalog(root: Path = DIAGNOSTICS) -> Catalog:
    datasets = []
    for pack_path in sorted(root.rglob("source_pack.toml")):
        with pack_path.open("rb") as source:
            pack = tomllib.load(source)
        if not str(pack.get("id", "")).strip():
            raise CatalogError(f"{pack_path}: id is required")
        collections = {}
        for name, (filename, reader) in COLLECTION_FILES.items():
            path = pack_path.parent / filename
            collections[name] = reader(path) if path.is_file() else []
        datasets.append(Dataset(pack_path.parent, pack, collections))
    if not datasets:
        raise CatalogError(f"{root}: no source_pack.toml files found")
    catalog = Catalog(datasets)
    validate_catalog(catalog)
    return catalog


def require_unique_ids(rows: Iterable[dict[str, Any]], label: str) -> None:
    seen = {}
    for row in rows:
        identity = str(row.get("id", "")).strip()
        if not identity:
            raise CatalogError(f"{label}: row without id")
        if identity in seen:
            raise CatalogError(f"{label}: duplicate id {identity!r}")
        seen[identity] = True


def split_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [item for item in str(value or "").split(";") if item]


def validate_expected(dataset: Dataset) -> None:
    for pack_key, collection in EXPECTED_KEYS.items():
        if pack_key not in dataset.pack:
            continue
        actual = len(dataset.collections[collection])
        expected = int(dataset.pack[pack_key])
        if actual != expected:
            raise CatalogError(
                f"{dataset.id}: {collection}={actual}, expected {expected}"
            )
    if "expected_service_22" in dataset.pack:
        actual = sum(
            str(row.get("service_id", "")).lower() == "0x22"
            for row in dataset.collections["diagnostic_requests"]
        )
        expected = int(dataset.pack["expected_service_22"])
        if actual != expected:
            raise CatalogError(
                f"{dataset.id}: service 0x22 requests={actual}, expected {expected}"
            )
    if "expected_ecm_dtc" in dataset.pack:
        rows = dataset.collections["dtc_definitions"]
        actual = len(
            {
                str(row["code"])
                for row in rows
                if str(row.get("ecu_id", "")).endswith(":ecm")
            }
        )
        expected = int(dataset.pack["expected_ecm_dtc"])
        if actual != expected:
            raise CatalogError(
                f"{dataset.id}: ECM DTC={actual}, expected {expected}"
            )
    expected_unique = dataset.pack.get("expected_unique_dtc")
    if isinstance(expected_unique, dict):
        rows = dataset.collections["rom_dtc_descriptors"]
        for rom, expected in expected_unique.items():
            actual = len(
                {str(row["code"]) for row in rows if row.get("rom") == rom}
            )
            if actual != int(expected):
                raise CatalogError(
                    f"{dataset.id}: {rom} unique DTC={actual}, expected {expected}"
                )


def validate_catalog(catalog: Catalog) -> None:
    require_unique_ids(
        [{"id": dataset.id} for dataset in catalog.datasets], "SourcePack"
    )
    for dataset in catalog.datasets:
        validate_expected(dataset)
        for collection, rows in dataset.collections.items():
            require_unique_ids(rows, f"{dataset.id}:{collection}")
            for row in rows:
                if str(row.get("dataset_id", "")) != dataset.id:
                    raise CatalogError(
                        f"{dataset.id}:{collection}:{row.get('id')}: "
                        f"dataset_id={row.get('dataset_id')!r}"
                    )

        documents = {
            str(row["id"]): row for row in dataset.collections["documents"]
        }
        fragments = {
            str(row["id"]): row for row in dataset.collections["fragments"]
        }
        for fragment in fragments.values():
            if str(fragment.get("document_id", "")) not in documents:
                raise CatalogError(
                    f"{fragment['id']}: unknown document {fragment.get('document_id')!r}"
                )
        for collection in (
            "dtc_definitions",
            "rom_dtc_descriptors",
            "diagnostic_parameters",
            "diagnostic_requests",
            "diagnostic_operations",
            "can_frames",
            "can_signals",
            "can_bindings",
        ):
            for row in dataset.collections[collection]:
                fragment_id = str(row.get("source_fragment_id", ""))
                if fragment_id not in fragments:
                    raise CatalogError(
                        f"{row['id']}: unknown source fragment {fragment_id!r}"
                    )

        requests = {
            str(row["id"]): row
            for row in dataset.collections["diagnostic_requests"]
        }
        parameters = {
            str(row["id"]): row
            for row in dataset.collections["diagnostic_parameters"]
        }
        for link in dataset.collections["request_parameters"]:
            if str(link.get("request_id", "")) not in requests:
                raise CatalogError(
                    f"{link['id']}: unknown request {link.get('request_id')!r}"
                )
            if str(link.get("parameter_id", "")) not in parameters:
                raise CatalogError(
                    f"{link['id']}: unknown parameter {link.get('parameter_id')!r}"
                )
            direction = str(link.get("direction", "receive")).strip().lower()
            if direction not in {"receive", "send"}:
                raise CatalogError(
                    f"{link['id']}: invalid parameter direction {direction!r}"
                )

        for row in dataset.collections["dtc_definitions"]:
            code = str(row.get("code", "")).upper()
            if not DTC_RE.fullmatch(code):
                raise CatalogError(f"{row['id']}: invalid DTC {code!r}")
        for row in dataset.collections["rom_dtc_descriptors"]:
            code = str(row.get("code", "")).upper()
            if not DTC_RE.fullmatch(code):
                raise CatalogError(f"{row['id']}: invalid DTC {code!r}")
        for fragment in fragments.values():
            for code in split_list(fragment.get("dtc_codes", [])):
                if not DTC_RE.fullmatch(code.upper()):
                    raise CatalogError(
                        f"{fragment['id']}: invalid referenced DTC {code!r}"
                    )
        for row in dataset.collections["diagnostic_requests"]:
            request = str(row.get("request_hex", "")).strip()
            if request:
                normalize_hex(request)
        for row in dataset.collections["diagnostic_operations"]:
            if str(row.get("executable", "")).lower() != "false":
                raise CatalogError(
                    f"{row['id']}: diagnostic operations must remain non-executable"
                )


def typed_value(field: str, value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (bool, int, float, list)):
        return value
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = str(value)
    if field in LIST_FIELDS:
        return split_list(text)
    if field in BOOL_FIELDS:
        if text.lower() not in {"true", "false"}:
            raise CatalogError(f"{field}: invalid boolean {value!r}")
        return text.lower() == "true"
    if field in INT_FIELDS:
        try:
            return int(float(text))
        except ValueError:
            return text
    if field in FLOAT_FIELDS:
        try:
            return float(text)
        except ValueError:
            return text
    return text


def properties(row: dict[str, Any], **extra: Any) -> dict[str, Any]:
    result = {
        key: typed_value(key, value)
        for key, value in row.items()
        if not key.startswith("_") and typed_value(key, value) is not None
    }
    result.update(
        {
            key: typed_value(key, value)
            for key, value in extra.items()
            if typed_value(key, value) is not None
        }
    )
    return result


def canonical_parameter_id(row: dict[str, Any]) -> str:
    request = str(row.get("request_hex", "")).strip()
    if request:
        return f"diagnostic-parameter:request:{normalize_hex(request)}"
    protocol = str(row.get("protocol", "")).strip()
    external = str(row.get("external_id", "")).strip()
    if protocol and external:
        return f"diagnostic-parameter:{slug(protocol)}:{slug(external)}"
    name = str(row.get("name", "")).strip()
    if not name:
        raise CatalogError(f"{row.get('id')}: parameter name is empty")
    return f"diagnostic-parameter:semantic:{slug(name)}"


def canonical_signal_id(name: str) -> str:
    return f"can-signal:{slug(name)}"


def canonical_frame_id(row: dict[str, Any]) -> str:
    return ":".join(
        (
            "can-frame",
            slug(str(row.get("vehicle_id", "unknown"))),
            slug(str(row.get("bus", "unknown"))),
            slug(str(row["can_id"])),
        )
    )


def canonical_service_id(row: dict[str, Any]) -> str:
    protocol = str(row.get("protocol", "unknown"))
    service = str(row.get("service_id", "")).strip()
    if not service:
        request = str(row.get("request_hex", "")).strip()
        service = f"0x{normalize_hex(request)[:2].upper()}" if request else "unknown"
    return f"diagnostic-service:{slug(protocol)}:{slug(service)}"
