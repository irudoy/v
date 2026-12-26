"""Memgraph loader for the global diagnostic source corpus."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from kb.diagnostics_corpus import (
    DIAGNOSTICS,
    GRAPH_SCOPE,
    INDEXES,
    LEGACY_DATASET_IDS,
    CatalogError,
    load_catalog,
)
from kb.diagnostics_projection import collect_projection, projection_counts

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path


class _Result(Protocol):
    def consume(self) -> object: ...
    def single(self) -> Mapping[str, object]: ...


class _Runner(Protocol):
    def run(self, query: str, /, **parameters: object) -> _Result: ...


class _Transaction(_Runner, Protocol):
    def commit(self) -> None: ...


class _Session(_Runner, Protocol):
    def begin_transaction(self) -> AbstractContextManager[_Transaction]: ...


class DriverLike(Protocol):
    def session(self) -> AbstractContextManager[_Session]: ...


@dataclass(frozen=True)
class EdgeSpec:
    from_label: str
    to_label: str
    relationship: str
    from_key: str = "id"
    to_key: str = "id"
    properties_expr: str = ""


def chunks(rows: list[dict[str, Any]], size: int = 500) -> Iterable[list[dict[str, Any]]]:
    for offset in range(0, len(rows), size):
        yield rows[offset : offset + size]


def merge_nodes(tx: _Runner, label: str, key: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    for batch in chunks(rows):
        tx.run(
            f"UNWIND $rows AS r MERGE (n:{label} {{{key}:r.{key}}}) SET n += r",
            rows=batch,
        ).consume()


def merge_claim_nodes(tx: _Runner, label: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    for batch in chunks(rows):
        tx.run(
            f"UNWIND $rows AS r MERGE (n:{label}:Claim {{id:r.id}}) SET n += r",
            rows=batch,
        ).consume()


def merge_edges(tx: _Runner, spec: EdgeSpec, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    setting = f" SET e += {spec.properties_expr}" if spec.properties_expr else ""
    for batch in chunks(rows):
        tx.run(
            f"UNWIND $rows AS r "
            f"MATCH (a:{spec.from_label} {{{spec.from_key}:r.from}}) "
            f"MATCH (b:{spec.to_label} {{{spec.to_key}:r.to}}) "
            f"MERGE (a)-[e:{spec.relationship}]->(b){setting}",
            rows=batch,
        ).consume()


def create_indexes(session: _Runner) -> None:
    for label, prop in INDEXES:
        try:
            session.run(f"CREATE INDEX ON :{label}({prop})").consume()
        except Exception as error:
            message = str(error).lower()
            if "already exists" not in message and "exists" not in message:
                raise


def delete_graph_scope_claims(tx: _Runner) -> None:
    tx.run("MATCH (b:DiagnosticBinding) DETACH DELETE b").consume()
    tx.run(
        "MATCH (n) WHERE n.graph_scope = $scope AND n.dataset_id IS NOT NULL DETACH DELETE n",
        scope=GRAPH_SCOPE,
    ).consume()
    tx.run(
        "MATCH (n) WHERE n.dataset_id IN $dataset_ids DETACH DELETE n",
        dataset_ids=list(LEGACY_DATASET_IDS),
    ).consume()


def write_projection(tx: _Runner, projection: dict[str, Any]) -> None:
    merge_nodes(tx, "SourcePack", "id", projection["SourcePack"])
    merge_nodes(tx, "SourceDocument", "id", projection["SourceDocument"])
    merge_nodes(tx, "SourceFragment", "id", projection["SourceFragment"])
    merge_nodes(tx, "VehicleVariant", "id", projection["VehicleVariant"])
    merge_nodes(tx, "Ecu", "id", projection["Ecu"])
    merge_nodes(tx, "DtcCode", "code", projection["DtcCode"])
    merge_nodes(tx, "DiagnosticParameter", "id", projection["DiagnosticParameter"])
    merge_nodes(tx, "DiagnosticService", "id", projection["DiagnosticService"])
    merge_nodes(tx, "CanSignal", "id", projection["CanSignal"])
    merge_nodes(tx, "CanFrame", "id", projection["CanFrame"])
    for label in (
        "DtcDefinition",
        "DiagnosticSection",
        "RomDtcDescriptor",
        "ParameterDefinition",
        "DiagnosticRequest",
        "DiagnosticOperation",
        "CanSignalDefinition",
        "CanFrameDefinition",
        "CanSignalBinding",
    ):
        merge_claim_nodes(tx, label, projection[label])

    merge_edges(
        tx,
        EdgeSpec("SourceDocument", "SourcePack", "IN_PACK"),
        projection["document_pack"],
    )
    merge_edges(
        tx,
        EdgeSpec("SourceFragment", "SourceDocument", "IN_DOCUMENT"),
        projection["fragment_document"],
    )
    merge_edges(
        tx,
        EdgeSpec("SourceFragment", "DtcCode", "DESCRIBES_DTC", to_key="code"),
        projection["fragment_dtc"],
    )
    merge_edges(
        tx,
        EdgeSpec("DiagnosticSection", "DtcCode", "DESCRIBES_DTC", to_key="code"),
        projection["section_dtc"],
    )
    merge_edges(
        tx,
        EdgeSpec("DtcDefinition", "DtcCode", "DEFINES", to_key="code"),
        projection["dtc_definition_code"],
    )
    merge_edges(
        tx,
        EdgeSpec("RomDtcDescriptor", "DtcCode", "ENCODES", to_key="code"),
        projection["rom_descriptor_code"],
    )
    rom_ids = sorted({str(row["to"]) for row in projection["rom_descriptor_rom"]})
    if rom_ids:
        tx.run("UNWIND $roms AS id MERGE (:Rom {id:id})", roms=rom_ids).consume()
    for batch in chunks(projection["rom_descriptor_rom"]):
        tx.run(
            "UNWIND $rows AS r "
            "MATCH (d:RomDtcDescriptor {id:r.from}) "
            "MATCH (rom:Rom {id:r.to}) "
            "MERGE (d)-[:IN_ROM]->(rom) "
            "MERGE (d)<-[:CONTAINS]-(rom)",
            rows=batch,
        ).consume()
    merge_edges(
        tx,
        EdgeSpec("ParameterDefinition", "DiagnosticParameter", "DEFINES"),
        projection["parameter_definition"],
    )
    merge_edges(
        tx,
        EdgeSpec("DiagnosticRequest", "DiagnosticService", "USES_SERVICE"),
        projection["request_service"],
    )
    byte_order_props = "{first_byte:r.first_byte, bit_offset:r.bit_offset, byte_order:r.byte_order}"
    merge_edges(
        tx,
        EdgeSpec(
            "DiagnosticRequest",
            "DiagnosticParameter",
            "RETURNS",
            properties_expr=byte_order_props,
        ),
        projection["request_output_parameter"],
    )
    merge_edges(
        tx,
        EdgeSpec(
            "DiagnosticRequest",
            "DiagnosticParameter",
            "SENDS",
            properties_expr=byte_order_props,
        ),
        projection["request_input_parameter"],
    )
    merge_edges(
        tx,
        EdgeSpec("CanFrameDefinition", "CanFrame", "DEFINES"),
        projection["frame_definition"],
    )
    merge_edges(
        tx,
        EdgeSpec("CanSignalDefinition", "CanSignal", "DEFINES"),
        projection["signal_definition"],
    )
    merge_edges(
        tx,
        EdgeSpec("CanSignalDefinition", "Ecu", "TRANSMITTER"),
        projection["signal_transmitter"],
    )
    merge_edges(
        tx,
        EdgeSpec("CanSignalDefinition", "Ecu", "RECEIVER"),
        projection["signal_receiver"],
    )
    merge_edges(
        tx,
        EdgeSpec("CanSignalBinding", "CanSignal", "BINDS_SIGNAL"),
        projection["binding_signal"],
    )
    merge_edges(
        tx,
        EdgeSpec("CanSignalBinding", "CanFrame", "BINDS_FRAME"),
        projection["binding_frame"],
    )
    merge_edges(tx, EdgeSpec("Ecu", "VehicleVariant", "ON_VEHICLE"), projection["ecu_vehicle"])

    for label in (
        "DtcDefinition",
        "DiagnosticSection",
        "RomDtcDescriptor",
        "ParameterDefinition",
        "DiagnosticRequest",
        "DiagnosticOperation",
        "CanSignalDefinition",
        "CanFrameDefinition",
        "CanSignalBinding",
    ):
        rows = [row for row in projection["claim_source"] if row["label"] == label]
        merge_edges(
            tx,
            EdgeSpec(
                label,
                "SourceFragment",
                "RESTS_ON",
                properties_expr="{role:'source', source_prop:r.source_prop}",
            ),
            rows,
        )
    for label in (
        "DtcDefinition",
        "ParameterDefinition",
        "DiagnosticRequest",
        "DiagnosticOperation",
    ):
        rows = [row for row in projection["claim_ecu"] if row["label"] == label]
        merge_edges(tx, EdgeSpec(label, "Ecu", "FOR_ECU"), rows)
    for label in ("DtcDefinition", "DiagnosticRequest", "CanFrameDefinition"):
        rows = [row for row in projection["claim_vehicle"] if row["label"] == label]
        merge_edges(tx, EdgeSpec(label, "VehicleVariant", "APPLIES_TO"), rows)


def cleanup_orphans(tx: _Runner) -> None:
    statements = (
        (
            "MATCH (n:DiagnosticParameter {graph_scope:$scope}) "
            "WHERE NOT ()-[:DEFINES]->(n) "
            "AND NOT ()-[:RETURNS|SENDS]->(n) DETACH DELETE n"
        ),
        (
            "MATCH (n:DtcCode {graph_scope:$scope}) "
            "WHERE NOT ()-[:DEFINES|ENCODES|DESCRIBES_DTC]->(n) DETACH DELETE n"
        ),
        (
            "MATCH (n:DiagnosticService {graph_scope:$scope}) "
            "WHERE NOT ()-[:USES_SERVICE]->(n) DETACH DELETE n"
        ),
        (
            "MATCH (n:CanSignal {graph_scope:$scope}) "
            "WHERE NOT ()-[:DEFINES|BINDS_SIGNAL]->(n) DETACH DELETE n"
        ),
        (
            "MATCH (n:CanFrame {graph_scope:$scope}) "
            "WHERE NOT ()-[:DEFINES|BINDS_FRAME]->(n) DETACH DELETE n"
        ),
        "MATCH (n:Ecu {graph_scope:$scope}) WHERE NOT (n)--() DETACH DELETE n",
        "MATCH (n:VehicleVariant {graph_scope:$scope}) WHERE NOT (n)--() DETACH DELETE n",
    )
    for statement in statements:
        tx.run(statement, scope=GRAPH_SCOPE).consume()


def audit(runner: _Runner, expected: dict[str, int]) -> None:
    mismatches = []
    for label, count in expected.items():
        key = "code" if label == "DtcCode" else "id"
        actual = int(
            str(
                runner.run(
                    f"MATCH (n:{label}) "
                    "WHERE n.graph_scope = $scope "
                    f"RETURN count(DISTINCT n.{key}) AS count",
                    scope=GRAPH_SCOPE,
                ).single()["count"]
            )
        )
        if actual != count:
            mismatches.append(f"{label}: graph={actual}, input={count}")
    if mismatches:
        raise CatalogError("Memgraph audit failed: " + "; ".join(mismatches))


def replace_projection(tx: _Runner, projection: dict[str, Any], counts: dict[str, int]) -> None:
    delete_graph_scope_claims(tx)
    write_projection(tx, projection)
    cleanup_orphans(tx)
    audit(tx, counts)


def format_counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{label}={count}" for label, count in counts.items())


def load(driver: DriverLike, root: Path = DIAGNOSTICS) -> dict[str, int]:
    """Replace and audit the corpus through the primary compiler's connection."""
    catalog = load_catalog(root)
    projection = collect_projection(catalog)
    counts = projection_counts(projection)
    with driver.session() as session:
        create_indexes(session)
        with session.begin_transaction() as tx:
            replace_projection(tx, projection, counts)
            tx.commit()
    return counts
