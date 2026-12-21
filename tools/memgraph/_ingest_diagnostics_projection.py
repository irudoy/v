"""Build node and relationship projection dictionaries from a validated diagnostic Catalog."""

from __future__ import annotations

from collections import defaultdict
import json
import os
import sys
from typing import Any

_MEMGRAPH_DIR = os.path.dirname(os.path.abspath(__file__))
if _MEMGRAPH_DIR not in sys.path:
    sys.path.insert(0, _MEMGRAPH_DIR)

from _ingest_diagnostics_catalog import (  # noqa: E402
    GRAPH_SCOPE,
    SECTION_KINDS,
    Catalog,
    canonical_frame_id,
    canonical_parameter_id,
    canonical_service_id,
    canonical_signal_id,
    normalize_hex,
    properties,
    slug,
    split_list,
)


def collect_projection(catalog: Catalog) -> dict[str, Any]:
    projection: dict[str, Any] = defaultdict(list)
    vehicle_ids = set()
    ecu_ids = set()

    for dataset in catalog.datasets:
        pack = properties(
            dataset.pack,
            dataset_id=dataset.id,
            graph_scope=GRAPH_SCOPE,
        )
        projection["SourcePack"].append(pack)
        vehicle = str(dataset.pack.get("vehicle_id", "")).strip()
        if vehicle:
            vehicle_ids.add(vehicle)

    for row in catalog.all("documents"):
        projection["SourceDocument"].append(
            properties(row, graph_scope=GRAPH_SCOPE)
        )
        projection["document_pack"].append(
            {"from": row["id"], "to": row["dataset_id"]}
        )

    for row in catalog.all("fragments"):
        fragment = properties(row, graph_scope=GRAPH_SCOPE)
        projection["SourceFragment"].append(fragment)
        projection["fragment_document"].append(
            {"from": row["id"], "to": row["document_id"]}
        )
        vehicle = str(row.get("vehicle_id", "")).strip()
        ecu = str(row.get("ecu_id", "")).strip()
        if vehicle:
            vehicle_ids.add(vehicle)
        if ecu:
            ecu_ids.add(ecu)
        for code in split_list(row.get("dtc_codes", [])):
            code = code.upper()
            projection["DtcCode"].append(
                {"code": code, "graph_scope": GRAPH_SCOPE}
            )
            projection["fragment_dtc"].append(
                {"from": row["id"], "to": code}
            )
        if str(row.get("kind", "")) in SECTION_KINDS:
            section_id = f"{row['id']}:section"
            projection["DiagnosticSection"].append(
                properties(
                    {
                        key: value
                        for key, value in row.items()
                        if key
                        in {
                            "dataset_id",
                            "kind",
                            "heading",
                            "ecu_id",
                            "vehicle_id",
                            "pdf_page",
                            "page_label",
                            "info_id",
                        }
                    },
                    id=section_id,
                    graph_scope=GRAPH_SCOPE,
                )
            )
            projection["claim_source"].append(
                {
                    "label": "DiagnosticSection",
                    "from": section_id,
                    "to": row["id"],
                    "source_prop": "section",
                }
            )
            for code in split_list(row.get("dtc_codes", [])):
                projection["section_dtc"].append(
                    {"from": section_id, "to": code.upper()}
                )

    for row in catalog.all("dtc_definitions"):
        code = str(row["code"]).upper()
        claim = properties(row, code=code, graph_scope=GRAPH_SCOPE)
        projection["DtcDefinition"].append(claim)
        projection["DtcCode"].append({"code": code, "graph_scope": GRAPH_SCOPE})
        projection["dtc_definition_code"].append(
            {"from": row["id"], "to": code}
        )
        projection["claim_source"].append(
            {
                "label": "DtcDefinition",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "definition",
            }
        )
        vehicle = str(row.get("vehicle_id", "")).strip()
        ecu = str(row.get("ecu_id", "")).strip()
        if vehicle:
            vehicle_ids.add(vehicle)
            projection["claim_vehicle"].append(
                {"label": "DtcDefinition", "from": row["id"], "to": vehicle}
            )
        if ecu:
            ecu_ids.add(ecu)
            projection["claim_ecu"].append(
                {"label": "DtcDefinition", "from": row["id"], "to": ecu}
            )

    for row in catalog.all("rom_dtc_descriptors"):
        code = str(row["code"]).upper()
        claim = properties(row, code=code, graph_scope=GRAPH_SCOPE)
        projection["RomDtcDescriptor"].append(claim)
        projection["DtcCode"].append({"code": code, "graph_scope": GRAPH_SCOPE})
        projection["rom_descriptor_code"].append(
            {"from": row["id"], "to": code}
        )
        projection["rom_descriptor_rom"].append(
            {"from": row["id"], "to": row["rom"]}
        )
        projection["claim_source"].append(
            {
                "label": "RomDtcDescriptor",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "descriptor",
            }
        )

    parameter_claim_to_canonical = {}
    request_parameters_by_dataset: dict[tuple[str, str], list[str]] = defaultdict(list)
    for row in catalog.all("diagnostic_parameters"):
        canonical_id = canonical_parameter_id(row)
        parameter_claim_to_canonical[str(row["id"])] = canonical_id
        claim = properties(row, canonical_id=canonical_id, graph_scope=GRAPH_SCOPE)
        projection["ParameterDefinition"].append(claim)
        projection["DiagnosticParameter"].append(
            {
                "id": canonical_id,
                "name": str(row.get("name", "")),
                "graph_scope": GRAPH_SCOPE,
            }
        )
        projection["parameter_definition"].append(
            {"from": row["id"], "to": canonical_id}
        )
        projection["claim_source"].append(
            {
                "label": "ParameterDefinition",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "definition",
            }
        )
        request = str(row.get("request_hex", "")).strip()
        if request:
            request_parameters_by_dataset[
                (str(row["dataset_id"]), normalize_hex(request))
            ].append(canonical_id)
        ecu = str(row.get("ecu_id", "")).strip()
        if ecu:
            ecu_ids.add(ecu)
            projection["claim_ecu"].append(
                {"label": "ParameterDefinition", "from": row["id"], "to": ecu}
            )

    request_ids = set()
    for row in catalog.all("diagnostic_requests"):
        request_ids.add(str(row["id"]))
        service_id = canonical_service_id(row)
        projection["DiagnosticRequest"].append(
            properties(row, service_node_id=service_id, graph_scope=GRAPH_SCOPE)
        )
        projection["DiagnosticService"].append(
            {
                "id": service_id,
                "protocol": str(row.get("protocol", "")),
                "service_id": str(row.get("service_id", "")),
                "graph_scope": GRAPH_SCOPE,
            }
        )
        projection["request_service"].append(
            {"from": row["id"], "to": service_id}
        )
        projection["claim_source"].append(
            {
                "label": "DiagnosticRequest",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "request",
            }
        )
        request = str(row.get("request_hex", "")).strip()
        if request:
            for canonical_id in request_parameters_by_dataset.get(
                (str(row["dataset_id"]), normalize_hex(request)), []
            ):
                projection["request_output_parameter"].append(
                    {"from": row["id"], "to": canonical_id, "direction": "receive"}
                )
        ecu = str(row.get("ecu_id", "")).strip()
        vehicle = str(row.get("vehicle_id", "")).strip()
        if ecu:
            ecu_ids.add(ecu)
            projection["claim_ecu"].append(
                {"label": "DiagnosticRequest", "from": row["id"], "to": ecu}
            )
        if vehicle:
            vehicle_ids.add(vehicle)
            projection["claim_vehicle"].append(
                {"label": "DiagnosticRequest", "from": row["id"], "to": vehicle}
            )

    for row in catalog.all("request_parameters"):
        canonical_id = parameter_claim_to_canonical[str(row["parameter_id"])]
        direction = str(row.get("direction", "receive")).strip().lower()
        collection = (
            "request_input_parameter"
            if direction == "send"
            else "request_output_parameter"
        )
        projection[collection].append(
            properties(
                row,
                **{
                    "from": row["request_id"],
                    "to": canonical_id,
                },
            )
        )

    for row in catalog.all("diagnostic_operations"):
        projection["DiagnosticOperation"].append(
            properties(row, graph_scope=GRAPH_SCOPE)
        )
        projection["claim_source"].append(
            {
                "label": "DiagnosticOperation",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "operation",
            }
        )
        ecu = str(row.get("ecu_id", "")).strip()
        if ecu:
            ecu_ids.add(ecu)
            projection["claim_ecu"].append(
                {"label": "DiagnosticOperation", "from": row["id"], "to": ecu}
            )

    for row in catalog.all("can_frames"):
        canonical_id = canonical_frame_id(row)
        projection["CanFrameDefinition"].append(
            properties(row, canonical_id=canonical_id, graph_scope=GRAPH_SCOPE)
        )
        projection["CanFrame"].append(
            properties(
                {
                    "id": canonical_id,
                    "vehicle_id": row.get("vehicle_id", ""),
                    "bus": row.get("bus", ""),
                    "can_id": row.get("can_id", ""),
                },
                graph_scope=GRAPH_SCOPE,
            )
        )
        projection["frame_definition"].append(
            {"from": row["id"], "to": canonical_id}
        )
        projection["claim_source"].append(
            {
                "label": "CanFrameDefinition",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "definition",
            }
        )
        vehicle = str(row.get("vehicle_id", "")).strip()
        if vehicle:
            vehicle_ids.add(vehicle)
            projection["claim_vehicle"].append(
                {"label": "CanFrameDefinition", "from": row["id"], "to": vehicle}
            )

    for row in catalog.all("can_signals"):
        signal_id = canonical_signal_id(str(row["name"]))
        projection["CanSignalDefinition"].append(
            properties(row, canonical_id=signal_id, graph_scope=GRAPH_SCOPE)
        )
        projection["CanSignal"].append(
            {"id": signal_id, "name": row["name"], "graph_scope": GRAPH_SCOPE}
        )
        projection["signal_definition"].append(
            {"from": row["id"], "to": signal_id}
        )
        projection["claim_source"].append(
            {
                "label": "CanSignalDefinition",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "definition",
            }
        )
        vehicle = str(row.get("vehicle_id", "")).strip()
        if vehicle:
            vehicle_ids.add(vehicle)
        for transmitter in split_list(row.get("transmitters", [])):
            ecu = f"{vehicle}:{slug(transmitter)}"
            ecu_ids.add(ecu)
            projection["signal_transmitter"].append(
                {"from": row["id"], "to": ecu}
            )
        for receiver in split_list(row.get("receivers", [])):
            ecu = f"{vehicle}:{slug(receiver)}"
            ecu_ids.add(ecu)
            projection["signal_receiver"].append(
                {"from": row["id"], "to": ecu}
            )

    for row in catalog.all("can_bindings"):
        signal_id = canonical_signal_id(str(row["signal_name"]))
        frame_id = canonical_frame_id(row)
        projection["CanSignalBinding"].append(
            properties(
                row,
                signal_id=signal_id,
                frame_id=frame_id,
                graph_scope=GRAPH_SCOPE,
            )
        )
        projection["CanSignal"].append(
            {
                "id": signal_id,
                "name": row["signal_name"],
                "graph_scope": GRAPH_SCOPE,
            }
        )
        projection["CanFrame"].append(
            properties(
                {
                    "id": frame_id,
                    "vehicle_id": row.get("vehicle_id", ""),
                    "bus": row.get("bus", ""),
                    "can_id": row.get("can_id", ""),
                },
                graph_scope=GRAPH_SCOPE,
            )
        )
        projection["binding_signal"].append(
            {"from": row["id"], "to": signal_id}
        )
        projection["binding_frame"].append(
            {"from": row["id"], "to": frame_id}
        )
        projection["claim_source"].append(
            {
                "label": "CanSignalBinding",
                "from": row["id"],
                "to": row["source_fragment_id"],
                "source_prop": "binding",
            }
        )

    for vehicle in sorted(vehicle_ids):
        projection["VehicleVariant"].append(
            {"id": vehicle, "graph_scope": GRAPH_SCOPE}
        )
    for ecu in sorted(ecu_ids):
        vehicle = next(
            (
                candidate
                for candidate in sorted(vehicle_ids, key=len, reverse=True)
                if ecu == candidate or ecu.startswith(candidate + ":")
            ),
            "",
        )
        projection["Ecu"].append(
            {"id": ecu, "vehicle_id": vehicle, "graph_scope": GRAPH_SCOPE}
        )
        if vehicle:
            projection["ecu_vehicle"].append({"from": ecu, "to": vehicle})

    for label in (
        "DtcCode",
        "DiagnosticParameter",
        "DiagnosticService",
        "CanSignal",
        "CanFrame",
        "VehicleVariant",
        "Ecu",
    ):
        key = "code" if label == "DtcCode" else "id"
        merged = {}
        for row in projection[label]:
            identity = row[key]
            merged.setdefault(identity, {}).update(row)
        projection[label] = list(merged.values())

    for edge_name, rows in list(projection.items()):
        if edge_name in {
            "SourcePack",
            "SourceDocument",
            "SourceFragment",
            "VehicleVariant",
            "Ecu",
            "DtcCode",
            "DtcDefinition",
            "DiagnosticSection",
            "RomDtcDescriptor",
            "DiagnosticParameter",
            "ParameterDefinition",
            "DiagnosticRequest",
            "DiagnosticService",
            "DiagnosticOperation",
            "CanSignal",
            "CanSignalDefinition",
            "CanFrame",
            "CanFrameDefinition",
            "CanSignalBinding",
        }:
            continue
        unique = {}
        for row in rows:
            key = json.dumps(row, sort_keys=True, default=str)
            unique[key] = row
        projection[edge_name] = list(unique.values())
    return projection
