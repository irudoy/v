"""Validate and project the reproducible diagnostic catalogs into Memgraph."""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.diagnostics.catalog import extract_dtc_codes  # noqa: E402
from tools.memgraph._ingest_diagnostics_catalog import (  # noqa: E402
    BOLT,
    BOOL_FIELDS,
    COLLECTION_FILES,
    DIAGNOSTICS,
    DTC_RE,
    EXPECTED_KEYS,
    FLOAT_FIELDS,
    GRAPH_SCOPE,
    INDEXES,
    INT_FIELDS,
    LEGACY_DATASET_IDS,
    LIST_FIELDS,
    ROOT,
    SECTION_KINDS,
    Catalog,
    CatalogError,
    Dataset,
    canonical_frame_id,
    canonical_parameter_id,
    canonical_service_id,
    canonical_signal_id,
    load_catalog,
    normalize_hex,
    properties,
    read_csv,
    read_jsonl,
    require_unique_ids,
    slug,
    split_list,
    typed_value,
    validate_catalog,
    validate_expected,
)
from tools.memgraph._ingest_diagnostics_projection import collect_projection  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable
    from contextlib import AbstractContextManager


class _Result(Protocol):
    def consume(self) -> object: ...
    def single(self) -> Any: ...  # noqa: ANN401


class _Runner(Protocol):
    def run(self, query: str, /, **parameters: object) -> _Result: ...


class _Transaction(_Runner, Protocol):
    def commit(self) -> None: ...


class _Session(_Runner, Protocol):
    def begin_transaction(self) -> AbstractContextManager[_Transaction]: ...


class _Driver(Protocol):
    def session(self) -> AbstractContextManager[_Session]: ...


__all__ = [
    "BOLT",
    "BOOL_FIELDS",
    "COLLECTION_FILES",
    "DIAGNOSTICS",
    "DTC_RE",
    "EXPECTED_KEYS",
    "FLOAT_FIELDS",
    "GRAPH_SCOPE",
    "INDEXES",
    "INT_FIELDS",
    "LEGACY_DATASET_IDS",
    "LIST_FIELDS",
    "ROOT",
    "SECTION_KINDS",
    "Catalog",
    "CatalogError",
    "Dataset",
    "audit",
    "canonical_frame_id",
    "canonical_parameter_id",
    "canonical_service_id",
    "canonical_signal_id",
    "chunks",
    "cleanup_orphans",
    "collect_projection",
    "create_indexes",
    "delete_graph_scope_claims",
    "extract_dtc_codes",
    "format_counts",
    "load",
    "load_catalog",
    "main",
    "merge_claim_nodes",
    "merge_edges",
    "merge_nodes",
    "normalize_hex",
    "parser",
    "projection_counts",
    "properties",
    "read_csv",
    "read_jsonl",
    "replace_projection",
    "require_unique_ids",
    "slug",
    "split_list",
    "typed_value",
    "validate_catalog",
    "validate_expected",
    "write_projection",
]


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


def merge_edges(  # noqa: PLR0913
    tx: _Runner,
    from_label: str,
    to_label: str,
    relationship: str,
    rows: list[dict[str, Any]],
    *,
    from_key: str = "id",
    to_key: str = "id",
    properties_expr: str = "",
) -> None:
    if not rows:
        return
    setting = f" SET e += {properties_expr}" if properties_expr else ""
    for batch in chunks(rows):
        tx.run(
            f"UNWIND $rows AS r "
            f"MATCH (a:{from_label} {{{from_key}:r.from}}) "
            f"MATCH (b:{to_label} {{{to_key}:r.to}}) "
            f"MERGE (a)-[e:{relationship}]->(b){setting}",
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
    # Static firmware bindings rest on source-specific diagnostic claims. A
    # corpus replacement invalidates those edges, so remove the dependent
    # projection instead of leaving apparently valid orphan claims. Per-ROM
    # ingest recreates it after this global loader completes.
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

    merge_edges(tx, "SourceDocument", "SourcePack", "IN_PACK", projection["document_pack"])
    merge_edges(
        tx,
        "SourceFragment",
        "SourceDocument",
        "IN_DOCUMENT",
        projection["fragment_document"],
    )
    merge_edges(
        tx,
        "SourceFragment",
        "DtcCode",
        "DESCRIBES_DTC",
        projection["fragment_dtc"],
        to_key="code",
    )
    merge_edges(
        tx,
        "DiagnosticSection",
        "DtcCode",
        "DESCRIBES_DTC",
        projection["section_dtc"],
        to_key="code",
    )
    merge_edges(
        tx,
        "DtcDefinition",
        "DtcCode",
        "DEFINES",
        projection["dtc_definition_code"],
        to_key="code",
    )
    merge_edges(
        tx,
        "RomDtcDescriptor",
        "DtcCode",
        "ENCODES",
        projection["rom_descriptor_code"],
        to_key="code",
    )
    for batch in chunks(projection["rom_descriptor_rom"]):
        tx.run(
            "UNWIND $rows AS r "
            "MATCH (d:RomDtcDescriptor {id:r.from}) "
            "MERGE (rom:Rom {id:r.to}) "
            "MERGE (d)-[:IN_ROM]->(rom) "
            "MERGE (rom)-[:CONTAINS]->(d)",
            rows=batch,
        ).consume()
    merge_edges(
        tx,
        "ParameterDefinition",
        "DiagnosticParameter",
        "DEFINES",
        projection["parameter_definition"],
    )
    merge_edges(
        tx,
        "DiagnosticRequest",
        "DiagnosticService",
        "USES_SERVICE",
        projection["request_service"],
    )
    merge_edges(
        tx,
        "DiagnosticRequest",
        "DiagnosticParameter",
        "RETURNS",
        projection["request_output_parameter"],
        properties_expr=(
            "{first_byte:r.first_byte, bit_offset:r.bit_offset, byte_order:r.byte_order}"
        ),
    )
    merge_edges(
        tx,
        "DiagnosticRequest",
        "DiagnosticParameter",
        "SENDS",
        projection["request_input_parameter"],
        properties_expr=(
            "{first_byte:r.first_byte, bit_offset:r.bit_offset, byte_order:r.byte_order}"
        ),
    )
    merge_edges(
        tx,
        "CanFrameDefinition",
        "CanFrame",
        "DEFINES",
        projection["frame_definition"],
    )
    merge_edges(
        tx,
        "CanSignalDefinition",
        "CanSignal",
        "DEFINES",
        projection["signal_definition"],
    )
    merge_edges(
        tx,
        "CanSignalDefinition",
        "Ecu",
        "TRANSMITTER",
        projection["signal_transmitter"],
    )
    merge_edges(
        tx,
        "CanSignalDefinition",
        "Ecu",
        "RECEIVER",
        projection["signal_receiver"],
    )
    merge_edges(
        tx,
        "CanSignalBinding",
        "CanSignal",
        "BINDS_SIGNAL",
        projection["binding_signal"],
    )
    merge_edges(
        tx,
        "CanSignalBinding",
        "CanFrame",
        "BINDS_FRAME",
        projection["binding_frame"],
    )
    merge_edges(tx, "Ecu", "VehicleVariant", "ON_VEHICLE", projection["ecu_vehicle"])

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
            label,
            "SourceFragment",
            "RESTS_ON",
            rows,
            properties_expr="{role:'source', source_prop:r.source_prop}",
        )
    for label in (
        "DtcDefinition",
        "ParameterDefinition",
        "DiagnosticRequest",
        "DiagnosticOperation",
    ):
        rows = [row for row in projection["claim_ecu"] if row["label"] == label]
        merge_edges(tx, label, "Ecu", "FOR_ECU", rows)
    for label in ("DtcDefinition", "DiagnosticRequest", "CanFrameDefinition"):
        rows = [row for row in projection["claim_vehicle"] if row["label"] == label]
        merge_edges(tx, label, "VehicleVariant", "APPLIES_TO", rows)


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


def projection_counts(projection: dict[str, Any]) -> dict[str, int]:
    labels = (
        "SourcePack",
        "SourceDocument",
        "SourceFragment",
        "DtcCode",
        "DtcDefinition",
        "RomDtcDescriptor",
        "DiagnosticParameter",
        "ParameterDefinition",
        "DiagnosticRequest",
        "DiagnosticOperation",
        "CanSignal",
        "CanSignalDefinition",
        "CanFrame",
        "CanFrameDefinition",
        "CanSignalBinding",
    )
    return {label: len(projection[label]) for label in labels}


def audit(runner: _Runner, expected: dict[str, int]) -> None:
    mismatches = []
    for label, count in expected.items():
        key = "code" if label == "DtcCode" else "id"
        actual = runner.run(
            f"MATCH (n:{label}) "
            "WHERE n.graph_scope = $scope "
            f"RETURN count(DISTINCT n.{key}) AS count",
            scope=GRAPH_SCOPE,
        ).single()["count"]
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


def load(driver: _Driver, root: Path = DIAGNOSTICS) -> dict[str, int]:
    """Replace and audit the corpus through the primary compiler's connection."""
    catalog = load_catalog(root)
    projection = collect_projection(catalog)
    counts = projection_counts(projection)
    print("Projection: " + format_counts(counts))
    with driver.session() as session:
        create_indexes(session)
        with session.begin_transaction() as tx:
            replace_projection(tx, projection, counts)
            tx.commit()
    return counts


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--root", type=Path, default=DIAGNOSTICS)
    result.add_argument("--bolt", default=BOLT)
    result.add_argument("--dry-run", action="store_true")
    return result


def main() -> int:
    args = parser().parse_args()
    if not args.dry_run:
        print("This layer belongs to the kb compiler; use `uv run kb sync`.", file=sys.stderr)
        return 2
    try:
        catalog = load_catalog(args.root)
        projection = collect_projection(catalog)
    except (OSError, ValueError, CatalogError, tomllib.TOMLDecodeError) as error:
        print(error, file=sys.stderr)
        return 1
    counts = projection_counts(projection)
    print(f"Preflight: datasets={len(catalog.datasets)} ({', '.join(catalog.dataset_ids)})")
    print("Projection: " + format_counts(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
