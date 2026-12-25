"""Preflight CLI wrapper for the global diagnostic corpus projection."""

from __future__ import annotations

import argparse
import os
import sys
import tomllib
from pathlib import Path

from kb.diagnostics_corpus import (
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
from kb.diagnostics_graph import (
    audit,
    chunks,
    cleanup_orphans,
    create_indexes,
    delete_graph_scope_claims,
    format_counts,
    load,
    merge_claim_nodes,
    merge_edges,
    merge_nodes,
    replace_projection,
    write_projection,
)
from kb.diagnostics_io import extract_dtc_codes
from kb.diagnostics_projection import collect_projection, projection_counts

__all__ = [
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


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--root", type=Path, default=DIAGNOSTICS)
    result.add_argument("--bolt", default=os.environ.get("KB_BOLT", "bolt://localhost:7687"))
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
