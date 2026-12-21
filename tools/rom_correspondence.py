#!/usr/bin/env python3
"""Build deterministic function-correspondence candidates from Ghidra exports."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools._rom_correspondence_entities import (
    _operand_sites,
    _operand_specs,
    _ordered_site_groups,
    _rom_address,
    _storage_width,
    match_entities,
    match_entities_by_call_order,
    match_exact_storage,
    match_storage_accessors,
)
from tools._rom_correspondence_models import (
    ADDRESS_RE,
    CALL_FIELDS,
    CorrespondenceError,
    ENTITY_FIELDS,
    EXACT_STORAGE_FIELDS,
    EntityMatch,
    ExactStorageMatch,
    FunctionMatch,
    INTERP_CORRESPONDENCE_FIELDS,
    INTERP_CORRESPONDENCE_STATUSES,
    INTERP_CORRESPONDENCE_STATUS_FIELDS,
    INTERP_FIELDS,
    InstructionReference,
    OUTPUT_FIELDS,
    REFERENCE_FIELDS,
    REFERENCE_OUTPUT_FIELDS,
    ReferenceMatch,
    SHA256_RE,
    SIGNATURE_FIELDS,
    SITE_FIELDS,
    STORAGE_ACCESSOR_FIELDS,
    Signature,
    StorageAccessorMatch,
    _read_calls,
    _read_census,
    _unique_index,
    _validate_interp_pair,
    explain_candidates,
    match_functions,
    pair_interp,
    read_interp,
    read_interp_correspondence,
    read_signatures,
)
from tools._rom_correspondence_structural import (
    _accessor_contract_rows,
    _add_mapping,
    _contract_call_signature,
    _fingerprint_digest,
    _source_neighbor_fingerprint,
    _target_neighbor_fingerprint,
    match_references,
    match_structural_functions,
    read_function_references,
    read_function_sites,
    structural_accessor_matches,
)

__all__ = [
    "ADDRESS_RE",
    "CALL_FIELDS",
    "CorrespondenceError",
    "ENTITY_FIELDS",
    "EXACT_STORAGE_FIELDS",
    "EntityMatch",
    "ExactStorageMatch",
    "FunctionMatch",
    "INTERP_CORRESPONDENCE_FIELDS",
    "INTERP_CORRESPONDENCE_STATUSES",
    "INTERP_CORRESPONDENCE_STATUS_FIELDS",
    "INTERP_FIELDS",
    "InstructionReference",
    "OUTPUT_FIELDS",
    "REFERENCE_FIELDS",
    "REFERENCE_OUTPUT_FIELDS",
    "ReferenceMatch",
    "SHA256_RE",
    "SIGNATURE_FIELDS",
    "SITE_FIELDS",
    "STORAGE_ACCESSOR_FIELDS",
    "Signature",
    "StorageAccessorMatch",
    "_accessor_contract_rows",
    "_add_mapping",
    "_contract_call_signature",
    "_fingerprint_digest",
    "_operand_sites",
    "_operand_specs",
    "_ordered_site_groups",
    "_read_calls",
    "_read_census",
    "_rom_address",
    "_source_neighbor_fingerprint",
    "_storage_width",
    "_target_neighbor_fingerprint",
    "_unique_index",
    "_validate_interp_pair",
    "explain_candidates",
    "main",
    "match_entities",
    "match_entities_by_call_order",
    "match_exact_storage",
    "match_functions",
    "match_references",
    "match_storage_accessors",
    "match_structural_functions",
    "pair_interp",
    "read_function_references",
    "read_function_sites",
    "read_interp",
    "read_interp_correspondence",
    "read_signatures",
    "structural_accessor_matches",
    "write_entities",
    "write_exact_storage_matches",
    "write_matches",
    "write_reference_matches",
    "write_storage_accessor_matches",
]


def write_matches(path, matches):
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=OUTPUT_FIELDS, lineterminator="\n")
        writer.writeheader()
        for match in matches:
            writer.writerow({field: getattr(match, field) for field in OUTPUT_FIELDS})


def write_entities(path, matches):
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=ENTITY_FIELDS, lineterminator="\n")
        writer.writeheader()
        for match in matches:
            writer.writerow({field: getattr(match, field) for field in ENTITY_FIELDS})


def write_reference_matches(path, matches):
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(
            output,
            fieldnames=REFERENCE_OUTPUT_FIELDS,
            lineterminator="\n",
        )
        writer.writeheader()
        for match in matches:
            writer.writerow(
                {
                    field: getattr(match, field)
                    for field in REFERENCE_OUTPUT_FIELDS
                }
            )


def write_exact_storage_matches(path, matches):
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(
            output,
            fieldnames=EXACT_STORAGE_FIELDS,
            lineterminator="\n",
        )
        writer.writeheader()
        for match in matches:
            writer.writerow({
                field: getattr(match, field)
                for field in EXACT_STORAGE_FIELDS
            })


def write_storage_accessor_matches(path, matches):
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(
            output,
            fieldnames=STORAGE_ACCESSOR_FIELDS,
            lineterminator="\n",
        )
        writer.writeheader()
        for match in matches:
            writer.writerow({
                field: getattr(match, field)
                for field in STORAGE_ACCESSOR_FIELDS
            })


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Pair unique exact and normalized-shape Ghidra functions."
    )
    parser.add_argument("source_export", type=Path)
    parser.add_argument("target_export", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-interp", type=Path)
    parser.add_argument("--target-interp", type=Path)
    parser.add_argument("--interp-correspondence", type=Path)
    parser.add_argument("--entity-output", type=Path)
    parser.add_argument("--reference-output", type=Path)
    parser.add_argument("--source-image", type=Path)
    parser.add_argument("--target-image", type=Path)
    parser.add_argument("--exact-storage-output", type=Path)
    parser.add_argument("--storage-accessor-output", type=Path)
    parser.add_argument("--ordered-entity-output", type=Path)
    parser.add_argument("--structural-function-output", type=Path)
    parser.add_argument("--structural-entity-output", type=Path)
    parser.add_argument(
        "--explain-address",
        action="append",
        default=[],
        help="show all exact, normalized-shape, and mnemonic candidates",
    )
    args = parser.parse_args(argv)

    source_path = args.source_export / "function_signatures.csv"
    target_path = args.target_export / "function_signatures.csv"
    source = read_signatures(source_path)
    target = read_signatures(target_path)
    matches = match_functions(source, target)
    exact = sum(match.kind == "exact-bytes" for match in matches)
    normalized = len(matches) - exact
    print(
        f"source={len(source)} target={len(target)} matched={len(matches)} "
        f"exact={exact} normalized_shape={normalized}"
    )
    for address in args.explain_address:
        key = address.lower().removeprefix("0x").rjust(8, "0")
        if key not in source:
            raise CorrespondenceError(f"source function {address} is absent")
        candidates = explain_candidates(source[key], target)
        rendered = ", ".join(
            f"{row.addr}:{kind}:size={row.size}"
            for kind, row in candidates
        )
        print(f"{key} -> {rendered or 'no signature candidate'}")
    if args.output is not None:
        write_matches(args.output, matches)
        print(f"output={args.output}")
    if args.reference_output is not None:
        references = match_references(
            args.source_export,
            args.target_export,
            matches,
            source_image=args.source_image,
            target_image=args.target_image,
        )
        write_reference_matches(args.reference_output, references)
        print(
            f"references={len(references)} "
            f"output={args.reference_output}"
        )
    interp_options = (args.source_interp, args.target_interp)
    if args.entity_output is not None:
        if any(item is None for item in interp_options):
            raise CorrespondenceError(
                "--source-interp, --target-interp, and --entity-output are required together"
            )
        entities = match_entities(
            args.source_export,
            args.target_export,
            args.source_interp,
            args.target_interp,
            matches,
            args.interp_correspondence,
            source_image=args.source_image,
            target_image=args.target_image,
        )
        write_entities(args.entity_output, entities)
        unique = sum(match.status == "unique" for match in entities)
        print(
            f"entities={len(entities)} unique={unique} "
            f"ambiguous={len(entities) - unique} output={args.entity_output}"
        )
    structural_outputs = (
        args.structural_function_output,
        args.structural_entity_output,
    )
    if any(item is not None for item in structural_outputs):
        if any(item is None for item in interp_options):
            raise CorrespondenceError(
                "--source-interp and --target-interp are required with "
                "structural outputs"
            )
        structural_matches = match_structural_functions(
            args.source_export,
            args.target_export,
            args.source_interp,
            args.target_interp,
            matches,
            args.interp_correspondence,
        )
        kinds = Counter(match.kind for match in structural_matches)
        rendered_kinds = ",".join(
            f"{kind}={count}" for kind, count in sorted(kinds.items())
        )
        print(
            f"structural_functions={len(structural_matches)} "
            f"added={len(structural_matches) - len(matches)} "
            f"kinds={rendered_kinds}"
        )
        if args.structural_function_output is not None:
            write_matches(args.structural_function_output, structural_matches)
            print(f"output={args.structural_function_output}")
        if args.structural_entity_output is not None:
            structural_accessors = structural_accessor_matches(
                args.source_export,
                args.target_export,
                args.source_interp,
                args.target_interp,
                structural_matches,
                args.interp_correspondence,
            )
            structural_entities = match_entities_by_call_order(
                args.source_export,
                args.target_export,
                args.source_interp,
                args.target_interp,
                structural_accessors,
                args.interp_correspondence,
            )
            write_entities(args.structural_entity_output, structural_entities)
            structural_unique = sum(
                match.status == "unique" for match in structural_entities
            )
            print(
                f"structural_accessors={len(structural_accessors)} "
                f"structural_entities={len(structural_entities)} "
                f"unique={structural_unique} "
                f"ambiguous={len(structural_entities) - structural_unique} "
                f"output={args.structural_entity_output}"
            )
    storage_outputs = (
        args.exact_storage_output,
        args.storage_accessor_output,
        args.ordered_entity_output,
    )
    if any(item is not None for item in storage_outputs):
        exact_options = (
            args.source_interp,
            args.target_interp,
            args.source_image,
            args.target_image,
        )
        if any(item is None for item in exact_options):
            raise CorrespondenceError(
                "--source-interp, --target-interp, --source-image, "
                "and --target-image are required with storage-derived outputs"
            )
        storage_matches = match_exact_storage(
            args.source_export,
            args.target_export,
            args.source_interp,
            args.target_interp,
            args.source_image,
            args.target_image,
            args.interp_correspondence,
        )
        unique = sum(match.status == "unique" for match in storage_matches)
        if args.exact_storage_output is not None:
            write_exact_storage_matches(args.exact_storage_output, storage_matches)
            print(
                f"exact_storage={len(storage_matches)} unique={unique} "
                f"ambiguous={len(storage_matches) - unique} "
                f"output={args.exact_storage_output}"
            )
        accessor_matches = match_storage_accessors(
            args.source_export,
            args.target_export,
            args.source_interp,
            args.target_interp,
            storage_matches,
            args.interp_correspondence,
        )
        if args.storage_accessor_output is not None:
            write_storage_accessor_matches(
                args.storage_accessor_output, accessor_matches
            )
            accessor_unique = sum(
                match.status == "unique" for match in accessor_matches
            )
            print(
                f"storage_accessors={len(accessor_matches)} "
                f"unique={accessor_unique} "
                f"ambiguous={len(accessor_matches) - accessor_unique} "
                f"output={args.storage_accessor_output}"
            )
        if args.ordered_entity_output is not None:
            ordered_entities = match_entities_by_call_order(
                args.source_export,
                args.target_export,
                args.source_interp,
                args.target_interp,
                accessor_matches,
                args.interp_correspondence,
            )
            write_entities(args.ordered_entity_output, ordered_entities)
            ordered_unique = sum(
                match.status == "unique" for match in ordered_entities
            )
            print(
                f"ordered_entities={len(ordered_entities)} "
                f"unique={ordered_unique} "
                f"ambiguous={len(ordered_entities) - ordered_unique} "
                f"output={args.ordered_entity_output}"
            )
    if (
        any(item is not None for item in interp_options)
        and args.entity_output is None
        and not any(item is not None for item in storage_outputs)
        and not any(item is not None for item in structural_outputs)
    ):
        raise CorrespondenceError(
            "interpolation options require --entity-output or --exact-storage-output"
        )
    if (
        args.interp_correspondence is not None
        and args.entity_output is None
        and not any(item is not None for item in storage_outputs)
        and not any(item is not None for item in structural_outputs)
    ):
        raise CorrespondenceError(
            "--interp-correspondence requires interpolation entity output options"
        )


if __name__ == "__main__":
    main()
