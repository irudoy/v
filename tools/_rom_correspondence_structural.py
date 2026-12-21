"""Structural call-graph and instruction-reference matching for ROM correspondence."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from kb import l0_store
from tools._rom_correspondence_models import (
    ADDRESS_RE,
    CorrespondenceError,
    FunctionMatch,
    InstructionReference,
    ReferenceMatch,
    StorageAccessorMatch,
    _read_calls,
    pair_interp,
    read_census,
    read_interp,
    read_interp_correspondence,
    read_signatures,
)

NeighborCounts = Mapping[str, Counter[str]]
NeighborFingerprint = tuple[tuple[tuple[str, int], ...], tuple[tuple[str, int], ...]]
ContractSignature = tuple[tuple[int, tuple[tuple[int, tuple[str, ...]], ...]], ...]


def _accessor_contract_rows(
    export_dir: str | Path,
    entries: Sequence[dict[str, str]],
) -> defaultdict[str, defaultdict[int, list[dict[str, str]]]]:
    result: defaultdict[str, defaultdict[int, list[dict[str, str]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    cache: dict[Path, list[dict[str, str]]] = {}
    for contract, entry in enumerate(entries):
        for row in read_census(export_dir, entry["kernel"], cache):
            if row["wrapper"] == entry["wrapper"]:
                result[row["accessor"]][contract].append(row)
    return result


def _contract_call_signature(
    rows_by_contract: Mapping[int, Sequence[dict[str, str]]],
) -> ContractSignature:
    signature: list[tuple[int, tuple[tuple[int, tuple[str, ...]], ...]]] = []
    for contract, rows in sorted(rows_by_contract.items()):
        by_callsite: defaultdict[str, list[dict[str, str]]] = defaultdict(list)
        for row in rows:
            by_callsite[row["callsite"]].append(row)
        site_shape = tuple(
            sorted(
                (
                    len(site_rows),
                    tuple(sorted(row["branch"] for row in site_rows)),
                )
                for site_rows in by_callsite.values()
            )
        )
        signature.append((contract, site_shape))
    return tuple(signature)


def _fingerprint_digest(value: object) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def _add_mapping(  # noqa: PLR0913, PLR0917
    mapping: dict[str, str],
    kinds: dict[str, str],
    digests: dict[str, str],
    source: str,
    target: str,
    kind: str,
    digest: str,
) -> None:
    prior_target = mapping.get(source)
    if prior_target is not None and prior_target != target:
        raise CorrespondenceError(
            f"structural function {source} maps to both {prior_target} and {target}"
        )
    if prior_target == target:
        return
    prior_sources = [left for left, right in mapping.items() if right == target]
    if prior_sources and source not in prior_sources:
        raise CorrespondenceError(
            f"structural target {target} maps from both {prior_sources[0]} and {source}"
        )
    mapping[source] = target
    kinds[source] = kind
    digests[source] = digest


def _source_neighbor_fingerprint(
    function: str,
    outgoing: NeighborCounts,
    incoming: NeighborCounts,
    mapping: Mapping[str, str],
) -> NeighborFingerprint:
    mapped_out: Counter[str] = Counter()
    mapped_in: Counter[str] = Counter()
    for neighbor, count in outgoing[function].items():
        if neighbor in mapping:
            mapped_out[mapping[neighbor]] += count
    for neighbor, count in incoming[function].items():
        if neighbor in mapping:
            mapped_in[mapping[neighbor]] += count
    return tuple(sorted(mapped_out.items())), tuple(sorted(mapped_in.items()))


def _target_neighbor_fingerprint(
    function: str,
    outgoing: NeighborCounts,
    incoming: NeighborCounts,
    mapped_targets: set[str],
) -> NeighborFingerprint:
    mapped_out = tuple(
        sorted(
            (neighbor, count)
            for neighbor, count in outgoing[function].items()
            if neighbor in mapped_targets
        )
    )
    mapped_in = tuple(
        sorted(
            (neighbor, count)
            for neighbor, count in incoming[function].items()
            if neighbor in mapped_targets
        )
    )
    return mapped_out, mapped_in


def _seed_contract_mappings(
    pairs: Sequence[tuple[dict[str, str], dict[str, str]]],
    function_matches: Iterable[FunctionMatch],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    mapping: dict[str, str] = {}
    kinds: dict[str, str] = {}
    digests: dict[str, str] = {}
    for match in function_matches:
        _add_mapping(
            mapping,
            kinds,
            digests,
            match.source,
            match.target,
            match.kind,
            match.signature_sha256,
        )
    for source_entry, target_entry in pairs:
        for field in ("kernel", "wrapper"):
            source = source_entry[field]
            target = target_entry[field]
            _add_mapping(
                mapping,
                kinds,
                digests,
                source,
                target,
                "interpolation-contract",
                _fingerprint_digest((field, source, target)),
            )
    return mapping, kinds, digests


def _add_unique_contract_call_mappings(
    source_rows: Mapping[str, Mapping[int, Sequence[dict[str, str]]]],
    target_rows: Mapping[str, Mapping[int, Sequence[dict[str, str]]]],
    state: tuple[dict[str, str], dict[str, str], dict[str, str]],
) -> None:
    mapping, kinds, digests = state
    source_by_signature: defaultdict[ContractSignature, list[str]] = defaultdict(list)
    target_by_signature: defaultdict[ContractSignature, list[str]] = defaultdict(list)
    for accessor, rows in source_rows.items():
        source_by_signature[_contract_call_signature(rows)].append(accessor)
    for accessor, rows in target_rows.items():
        target_by_signature[_contract_call_signature(rows)].append(accessor)
    for signature, sources in sorted(source_by_signature.items()):
        targets = target_by_signature.get(signature)
        if targets is not None and len(sources) == len(targets) == 1:
            _add_mapping(
                mapping,
                kinds,
                digests,
                sources[0],
                targets[0],
                "unique-interpolation-call-signature",
                _fingerprint_digest(signature),
            )


def _propagate_neighbor_fingerprints(
    exports: tuple[str | Path, str | Path],
    signatures: tuple[Mapping[str, object], Mapping[str, object]],
    state: tuple[dict[str, str], dict[str, str], dict[str, str]],
    minimum_neighbor_anchors: int,
) -> None:
    source_export, target_export = exports
    source_signatures, target_signatures = signatures
    mapping, kinds, digests = state
    source_out, source_in = _read_calls(source_export)
    target_out, target_in = _read_calls(target_export)
    while True:
        mapped_targets = set(mapping.values())
        source_index: defaultdict[NeighborFingerprint, list[str]] = defaultdict(list)
        target_index: defaultdict[NeighborFingerprint, list[str]] = defaultdict(list)
        for function in source_signatures:
            if function in mapping:
                continue
            fingerprint = _source_neighbor_fingerprint(function, source_out, source_in, mapping)
            if len(fingerprint[0]) + len(fingerprint[1]) >= minimum_neighbor_anchors:
                source_index[fingerprint].append(function)
        for function in target_signatures:
            if function in mapped_targets:
                continue
            fingerprint = _target_neighbor_fingerprint(
                function, target_out, target_in, mapped_targets
            )
            if len(fingerprint[0]) + len(fingerprint[1]) >= minimum_neighbor_anchors:
                target_index[fingerprint].append(function)
        additions = [
            (sources[0], target_index[fingerprint][0], fingerprint)
            for fingerprint, sources in sorted(source_index.items())
            if len(sources) == 1 and len(target_index.get(fingerprint, ())) == 1
        ]
        if not additions:
            break
        for source, target, fingerprint in additions:
            _add_mapping(
                mapping,
                kinds,
                digests,
                source,
                target,
                "unique-mapped-neighbor-fingerprint",
                _fingerprint_digest(fingerprint),
            )


def match_structural_functions(  # noqa: PLR0913, PLR0917
    source_export: str | Path,
    target_export: str | Path,
    source_interp: str | Path,
    target_interp: str | Path,
    function_matches: Iterable[FunctionMatch],
    interp_correspondence: str | Path | None = None,
    *,
    minimum_neighbor_anchors: int = 2,
) -> tuple[FunctionMatch, ...]:
    """Extend hash matches with reviewed contracts and unique graph fingerprints."""
    if minimum_neighbor_anchors < 2:
        raise CorrespondenceError("structural matching needs at least two anchors")
    source_signatures = read_signatures(Path(source_export) / "function_signatures.csv")
    target_signatures = read_signatures(Path(target_export) / "function_signatures.csv")
    correspondence_rows = (
        read_interp_correspondence(interp_correspondence)
        if interp_correspondence is not None
        else None
    )
    pairs = pair_interp(
        read_interp(source_interp),
        read_interp(target_interp),
        correspondence_rows,
    )
    state = _seed_contract_mappings(pairs, function_matches)
    source_rows = _accessor_contract_rows(source_export, [source for source, _ in pairs])
    target_rows = _accessor_contract_rows(target_export, [target for _, target in pairs])
    _add_unique_contract_call_mappings(source_rows, target_rows, state)
    _propagate_neighbor_fingerprints(
        (source_export, target_export),
        (source_signatures, target_signatures),
        state,
        minimum_neighbor_anchors,
    )
    mapping, kinds, digests = state
    result: list[FunctionMatch] = []
    for source, target in sorted(mapping.items()):
        if source not in source_signatures or target not in target_signatures:
            continue
        left = source_signatures[source]
        right = target_signatures[target]
        result.append(
            FunctionMatch(
                source=source,
                target=target,
                kind=kinds[source],
                source_size=left.size,
                target_size=right.size,
                instructions=left.instructions,
                signature_sha256=digests[source],
            )
        )
    return tuple(result)


def structural_accessor_matches(  # noqa: PLR0913, PLR0917
    source_export: str | Path,
    target_export: str | Path,
    source_interp: str | Path,
    target_interp: str | Path,
    function_matches: Iterable[FunctionMatch],
    interp_correspondence: str | Path | None = None,
) -> tuple[StorageAccessorMatch, ...]:
    """Keep injective structural function pairs that share reviewed contracts."""
    correspondence_rows = (
        read_interp_correspondence(interp_correspondence)
        if interp_correspondence is not None
        else None
    )
    pairs = pair_interp(
        read_interp(source_interp),
        read_interp(target_interp),
        correspondence_rows,
    )
    source_rows = _accessor_contract_rows(source_export, [source for source, _ in pairs])
    target_rows = _accessor_contract_rows(target_export, [target for _, target in pairs])
    result: list[StorageAccessorMatch] = []
    for match in function_matches:
        source_contracts = set(source_rows.get(match.source, ()))
        target_contracts = set(target_rows.get(match.target, ()))
        common = source_contracts & target_contracts
        if not common:
            continue
        result.append(
            StorageAccessorMatch(
                source=match.source,
                target=match.target,
                status="unique",
                anchors=len(common),
                contracts=len(common),
                kind=match.kind,
            )
        )
    return tuple(result)


def read_function_sites(
    export_dir: str | Path,
    image_data: bytes | None = None,
) -> dict[tuple[str, str], tuple[int, str]]:
    try:
        return l0_store.derive_sites(export_dir, image_data=image_data)
    except l0_store.L0StoreError as error:
        raise CorrespondenceError(
            f"function-site export cannot be read: {export_dir}: {error}"
        ) from error


def read_function_references(
    export_dir: str | Path,
    image_data: bytes | None = None,
) -> tuple[InstructionReference, ...]:
    try:
        raw_rows = l0_store.read_references(export_dir, image_data=image_data, need_ordinal=True)
    except l0_store.L0StoreError as error:
        raise CorrespondenceError(
            f"function-reference export cannot be read: {export_dir}: {error}"
        ) from error

    rows: list[InstructionReference] = []
    seen: dict[tuple[str, str, str, str], tuple[int, str, int, str]] = {}
    for row in raw_rows:
        for field in (row.func_addr, row.ins_addr, row.ref_addr):
            if not ADDRESS_RE.fullmatch(field):
                raise CorrespondenceError(f"{export_dir}: invalid address {field!r}")
        ordinal = row.ordinal
        width = row.width
        if ordinal is None or ordinal < 0 or width not in {0, 1, 2, 4}:
            raise CorrespondenceError(f"{export_dir}: invalid ordinal or width")
        if not row.mnemonic or not row.ref_type:
            raise CorrespondenceError(f"{export_dir}: missing reference metadata")
        expected_hex_length = width * 2
        value_hex = row.value_hex
        if len(value_hex) != expected_hex_length or (
            value_hex and not re.fullmatch(r"[0-9a-f]+", value_hex)
        ):
            raise CorrespondenceError(f"{export_dir}: invalid value_hex")
        key = (row.func_addr, row.ins_addr, row.ref_addr, row.ref_type)
        normalized = (ordinal, row.mnemonic, width, value_hex)
        if key in seen:
            if seen[key] == normalized:
                continue
            raise CorrespondenceError(f"{export_dir}: conflicting duplicate reference")
        seen[key] = normalized
        rows.append(
            InstructionReference(
                func_addr=row.func_addr,
                ins_addr=row.ins_addr,
                ordinal=ordinal,
                mnemonic=row.mnemonic,
                ref_addr=row.ref_addr,
                width=width,
                value_hex=value_hex,
                ref_type=row.ref_type,
            )
        )
    return tuple(rows)


def match_references(
    source_export: str | Path,
    target_export: str | Path,
    function_matches: Iterable[FunctionMatch],
    source_image: str | Path | None = None,
    target_image: str | Path | None = None,
) -> tuple[ReferenceMatch, ...]:
    """Pair ROM references at equal instruction ordinals in matched functions."""
    source_data = Path(source_image).read_bytes() if source_image is not None else None
    target_data = Path(target_image).read_bytes() if target_image is not None else None
    source_rows = read_function_references(source_export, image_data=source_data)
    target_rows = read_function_references(target_export, image_data=target_data)
    functions = {match.source: match for match in function_matches}
    target_index: defaultdict[tuple[str, int, str, int, str], list[InstructionReference]] = (
        defaultdict(list)
    )
    for row in target_rows:
        target_index[
            (
                row.func_addr,
                row.ordinal,
                row.mnemonic,
                row.width,
                row.ref_type,
            )
        ].append(row)

    result: list[ReferenceMatch] = []
    for source in source_rows:
        function = functions.get(source.func_addr)
        if function is None:
            continue
        peers = target_index.get(
            (
                function.target,
                source.ordinal,
                source.mnemonic,
                source.width,
                source.ref_type,
            ),
            (),
        )
        if len(peers) != 1:
            continue
        target = peers[0]
        result.append(
            ReferenceMatch(
                source_func=source.func_addr,
                target_func=target.func_addr,
                source_ins=source.ins_addr,
                target_ins=target.ins_addr,
                ordinal=source.ordinal,
                mnemonic=source.mnemonic,
                source_ref=source.ref_addr,
                target_ref=target.ref_addr,
                width=source.width,
                source_value=source.value_hex,
                target_value=target.value_hex,
                function_kind=function.kind,
            )
        )
    return tuple(result)
