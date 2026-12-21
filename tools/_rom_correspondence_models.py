"""Data types, signature/interpolation readers, and base matching for ROM correspondence."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from pathlib import Path
import re


ADDRESS_RE = re.compile(r"^[0-9a-f]{8}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SIGNATURE_FIELDS = (
    "addr",
    "size",
    "instructions",
    "exact_sha256",
    "mnemonic_sha256",
    "shape_sha256",
)
OUTPUT_FIELDS = (
    "source",
    "target",
    "kind",
    "source_size",
    "target_size",
    "instructions",
    "signature_sha256",
)
INTERP_FIELDS = (
    "family",
    "kernel",
    "wrapper",
    "width",
    "height",
    "step",
    "storagetype",
    "axistype_x",
    "axistype_y",
)
INTERP_CORRESPONDENCE_FIELDS = (
    "source_kernel",
    "source_wrapper",
    "target_kernel",
    "target_wrapper",
    "evidence",
)
INTERP_CORRESPONDENCE_STATUS_FIELDS = (
    "source_kernel",
    "source_wrapper",
    "target_kernel",
    "target_wrapper",
    "status",
    "evidence",
)
INTERP_CORRESPONDENCE_STATUSES = {"mapped", "unsupported"}
ENTITY_FIELDS = (
    "entity",
    "source",
    "target",
    "status",
    "sites",
    "function_kinds",
)
SITE_FIELDS = ("func_addr", "ins_addr", "ordinal", "mnemonic")
REFERENCE_FIELDS = (
    "func_addr",
    "ins_addr",
    "ordinal",
    "mnemonic",
    "ref_addr",
    "width",
    "value_hex",
    "ref_type",
)
CALL_FIELDS = ("src", "dst")
REFERENCE_OUTPUT_FIELDS = (
    "source_func",
    "target_func",
    "source_ins",
    "target_ins",
    "ordinal",
    "mnemonic",
    "source_ref",
    "target_ref",
    "width",
    "source_value",
    "target_value",
    "function_kind",
)
EXACT_STORAGE_FIELDS = (
    "entity",
    "source",
    "target",
    "status",
    "bytes",
    "contracts",
    "source_sites",
    "target_sites",
)
STORAGE_ACCESSOR_FIELDS = (
    "source",
    "target",
    "status",
    "anchors",
    "contracts",
)


class CorrespondenceError(ValueError):
    """Raised when an export or correspondence candidate is inconsistent."""


@dataclass(frozen=True)
class Signature:
    addr: str
    size: int
    instructions: int
    exact_sha256: str
    mnemonic_sha256: str
    shape_sha256: str


@dataclass(frozen=True)
class FunctionMatch:
    source: str
    target: str
    kind: str
    source_size: int
    target_size: int
    instructions: int
    signature_sha256: str


@dataclass(frozen=True)
class EntityMatch:
    entity: str
    source: str
    target: str
    status: str
    sites: int
    function_kinds: str


@dataclass(frozen=True)
class InstructionReference:
    func_addr: str
    ins_addr: str
    ordinal: int
    mnemonic: str
    ref_addr: str
    width: int
    value_hex: str
    ref_type: str


@dataclass(frozen=True)
class ReferenceMatch:
    source_func: str
    target_func: str
    source_ins: str
    target_ins: str
    ordinal: int
    mnemonic: str
    source_ref: str
    target_ref: str
    width: int
    source_value: str
    target_value: str
    function_kind: str


@dataclass(frozen=True)
class ExactStorageMatch:
    entity: str
    source: str
    target: str
    status: str
    bytes: int
    contracts: int
    source_sites: int
    target_sites: int


@dataclass(frozen=True)
class StorageAccessorMatch:
    source: str
    target: str
    status: str
    anchors: int
    contracts: int
    kind: str = "exact-map-storage-anchor"


def read_signatures(path):
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if tuple(reader.fieldnames or ()) != SIGNATURE_FIELDS:
                raise CorrespondenceError(
                    f"{path}: header {reader.fieldnames}; expected {list(SIGNATURE_FIELDS)}"
                )
            raw_rows = list(reader)
    except OSError as error:
        raise CorrespondenceError(f"signature export cannot be read: {path}") from error

    rows = {}
    for row_number, row in enumerate(raw_rows, 2):
        context = f"{path}:{row_number}"
        if None in row or any(value is None for value in row.values()):
            raise CorrespondenceError(f"{context}: field count differs from header")
        addr = row["addr"]
        if not ADDRESS_RE.fullmatch(addr) or addr in rows:
            raise CorrespondenceError(f"{context}: invalid or duplicate addr {addr!r}")
        try:
            size = int(row["size"])
            instructions = int(row["instructions"])
        except ValueError as error:
            raise CorrespondenceError(f"{context}: size fields must be decimal") from error
        if size <= 0 or instructions <= 0:
            raise CorrespondenceError(f"{context}: size fields must be positive")
        for field in SIGNATURE_FIELDS[3:]:
            if not SHA256_RE.fullmatch(row[field]):
                raise CorrespondenceError(f"{context}: invalid {field}")
        rows[addr] = Signature(
            addr=addr,
            size=size,
            instructions=instructions,
            exact_sha256=row["exact_sha256"],
            mnemonic_sha256=row["mnemonic_sha256"],
            shape_sha256=row["shape_sha256"],
        )
    if not rows:
        raise CorrespondenceError(f"{path}: no function signatures")
    return rows


def _unique_index(rows, key):
    index = defaultdict(list)
    for row in rows.values():
        index[key(row)].append(row)
    return {
        signature: values[0]
        for signature, values in index.items()
        if len(values) == 1
    }


def match_functions(source, target):
    """Pair unique exact bytes first, then unique normalized instruction shape."""
    source_exact = _unique_index(source, lambda row: row.exact_sha256)
    target_exact = _unique_index(target, lambda row: row.exact_sha256)
    matches = {}
    used_targets = set()
    for digest in sorted(source_exact.keys() & target_exact.keys()):
        left, right = source_exact[digest], target_exact[digest]
        if left.instructions != right.instructions or left.size != right.size:
            continue
        matches[left.addr] = FunctionMatch(
            source=left.addr,
            target=right.addr,
            kind="exact-bytes",
            source_size=left.size,
            target_size=right.size,
            instructions=left.instructions,
            signature_sha256=digest,
        )
        used_targets.add(right.addr)

    unmatched_source = {
        addr: row for addr, row in source.items() if addr not in matches
    }
    unmatched_target = {
        addr: row for addr, row in target.items() if addr not in used_targets
    }
    source_shape = _unique_index(
        unmatched_source,
        lambda row: (row.instructions, row.shape_sha256),
    )
    target_shape = _unique_index(
        unmatched_target,
        lambda row: (row.instructions, row.shape_sha256),
    )
    for signature in sorted(source_shape.keys() & target_shape.keys()):
        left, right = source_shape[signature], target_shape[signature]
        matches[left.addr] = FunctionMatch(
            source=left.addr,
            target=right.addr,
            kind="normalized-shape",
            source_size=left.size,
            target_size=right.size,
            instructions=left.instructions,
            signature_sha256=left.shape_sha256,
        )
        used_targets.add(right.addr)

    if len({match.target for match in matches.values()}) != len(matches):
        raise CorrespondenceError("function matching produced duplicate targets")
    return tuple(matches[address] for address in sorted(matches))


def explain_candidates(source_row, target):
    """Return target candidates from strongest to weakest signature."""
    predicates = (
        (
            "exact-bytes",
            lambda row: (
                row.exact_sha256 == source_row.exact_sha256
                and row.size == source_row.size
                and row.instructions == source_row.instructions
            ),
        ),
        (
            "normalized-shape",
            lambda row: (
                row.shape_sha256 == source_row.shape_sha256
                and row.instructions == source_row.instructions
            ),
        ),
        (
            "mnemonic-sequence",
            lambda row: (
                row.mnemonic_sha256 == source_row.mnemonic_sha256
                and row.instructions == source_row.instructions
            ),
        ),
    )
    result = []
    seen = set()
    for kind, predicate in predicates:
        for row in sorted(target.values(), key=lambda item: item.addr):
            if row.addr not in seen and predicate(row):
                result.append((kind, row))
                seen.add(row.addr)
    return tuple(result)


def read_interp(path):
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if tuple(reader.fieldnames or ()) != INTERP_FIELDS:
                raise CorrespondenceError(
                    f"{path}: header {reader.fieldnames}; expected {list(INTERP_FIELDS)}"
                )
            rows = list(reader)
    except OSError as error:
        raise CorrespondenceError(f"interpolation registry cannot be read: {path}") from error
    seen = set()
    for row_number, row in enumerate(rows, 2):
        context = f"{path}:{row_number}"
        for field in ("kernel", "wrapper"):
            if not ADDRESS_RE.fullmatch(row[field]):
                raise CorrespondenceError(f"{context}: invalid {field}")
        if row["wrapper"] in seen:
            raise CorrespondenceError(f"{context}: duplicate wrapper {row['wrapper']}")
        seen.add(row["wrapper"])
    if not rows:
        raise CorrespondenceError(f"{path}: no interpolation entries")
    return rows


def read_interp_correspondence(path):
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            header = tuple(reader.fieldnames or ())
            if header not in {
                INTERP_CORRESPONDENCE_FIELDS,
                INTERP_CORRESPONDENCE_STATUS_FIELDS,
            }:
                raise CorrespondenceError(
                    f"{path}: header {reader.fieldnames}; "
                    f"expected {list(INTERP_CORRESPONDENCE_FIELDS)} or "
                    f"{list(INTERP_CORRESPONDENCE_STATUS_FIELDS)}"
                )
            rows = list(reader)
    except OSError as error:
        raise CorrespondenceError(
            f"interpolation correspondence cannot be read: {path}"
        ) from error

    source_keys = set()
    target_keys = set()
    for row_number, row in enumerate(rows, 2):
        context = f"{path}:{row_number}"
        for field in ("source_kernel", "source_wrapper"):
            if not ADDRESS_RE.fullmatch(row[field]):
                raise CorrespondenceError(f"{context}: invalid {field}")
        status = row.get("status") or "mapped"
        row["status"] = status
        if status not in INTERP_CORRESPONDENCE_STATUSES:
            raise CorrespondenceError(
                f"{context}: unsupported correspondence status {status!r}"
            )
        if status == "mapped":
            for field in ("target_kernel", "target_wrapper"):
                if not ADDRESS_RE.fullmatch(row[field]):
                    raise CorrespondenceError(f"{context}: invalid {field}")
        elif row["target_kernel"] or row["target_wrapper"]:
            raise CorrespondenceError(
                f"{context}: unsupported source entry must not name a target"
            )
        source_key = (row["source_kernel"], row["source_wrapper"])
        target_key = (row["target_kernel"], row["target_wrapper"])
        if source_key in source_keys:
            raise CorrespondenceError(f"{context}: duplicate source entry")
        if status == "mapped" and target_key in target_keys:
            raise CorrespondenceError(f"{context}: duplicate target entry")
        if not row["evidence"]:
            raise CorrespondenceError(f"{context}: evidence is required")
        source_keys.add(source_key)
        if status == "mapped":
            target_keys.add(target_key)
    if not rows:
        raise CorrespondenceError(f"{path}: no interpolation correspondences")
    return rows


def _validate_interp_pair(source, target, context, kernel_pairs):
    compared = tuple(
        field for field in INTERP_FIELDS if field not in {"kernel", "wrapper"}
    )
    if any(source[field] != target[field] for field in compared):
        raise CorrespondenceError(f"interpolation entry {context} differs outside addresses")
    prior = kernel_pairs.setdefault(source["kernel"], target["kernel"])
    if prior != target["kernel"]:
        raise CorrespondenceError(
            f"source kernel {source['kernel']} maps to multiple targets"
        )


def pair_interp(source_rows, target_rows, correspondence_rows=None):
    """Pair reviewed interpolation registries with identical row semantics."""
    pairs = []
    kernel_pairs = {}
    if correspondence_rows is None:
        if len(source_rows) != len(target_rows):
            raise CorrespondenceError(
                "interpolation registries have different entry counts"
            )
        for index, (source, target) in enumerate(zip(source_rows, target_rows), 1):
            _validate_interp_pair(source, target, index, kernel_pairs)
            pairs.append((source, target))
        return tuple(pairs)

    source_index = {
        (row["kernel"], row["wrapper"]): row for row in source_rows
    }
    target_index = {
        (row["kernel"], row["wrapper"]): row for row in target_rows
    }
    mapped_sources = set()
    mapped_targets = set()
    for index, correspondence in enumerate(correspondence_rows, 1):
        source_key = (
            correspondence["source_kernel"],
            correspondence["source_wrapper"],
        )
        if source_key in mapped_sources:
            raise CorrespondenceError(
                f"interpolation correspondence {index} repeats a source entry"
            )
        if source_key not in source_index:
            raise CorrespondenceError(
                f"interpolation correspondence {index} has unknown source {source_key}"
            )
        if correspondence.get("status", "mapped") == "unsupported":
            mapped_sources.add(source_key)
            continue
        target_key = (
            correspondence["target_kernel"],
            correspondence["target_wrapper"],
        )
        if target_key in mapped_targets:
            raise CorrespondenceError(
                f"interpolation correspondence {index} repeats a target entry"
            )
        if target_key not in target_index:
            raise CorrespondenceError(
                f"interpolation correspondence {index} has unknown target {target_key}"
            )
        source = source_index[source_key]
        target = target_index[target_key]
        _validate_interp_pair(source, target, index, kernel_pairs)
        pairs.append((source, target))
        mapped_sources.add(source_key)
        mapped_targets.add(target_key)
    missing = sorted(set(source_index) - mapped_sources)
    if missing:
        rendered = ", ".join(f"{kernel}/{wrapper}" for kernel, wrapper in missing)
        raise CorrespondenceError(
            f"interpolation correspondence does not cover source entries: {rendered}"
        )
    return tuple(pairs)


def _read_census(export_dir, kernel, cache):
    path = Path(export_dir) / f"accessors.{int(kernel, 16):x}.csv"
    if path in cache:
        return cache[path]
    try:
        with path.open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
    except OSError as error:
        raise CorrespondenceError(f"accessor census cannot be read: {path}") from error
    required = {"kernel", "wrapper", "accessor", "callsite", "df_r4", "df_r5", "df_r6", "branch"}
    header = set(rows[0]) if rows else set()
    if not required <= header:
        raise CorrespondenceError(
            f"{path}: census header lacks {sorted(required - header)}"
        )
    cache[path] = rows
    return rows


def _read_calls(export_dir):
    path = Path(export_dir) / "calls.csv"
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if tuple(reader.fieldnames or ()) != CALL_FIELDS:
                raise CorrespondenceError(
                    f"{path}: header {reader.fieldnames}; expected {list(CALL_FIELDS)}"
                )
            rows = list(reader)
    except OSError as error:
        raise CorrespondenceError(f"call export cannot be read: {path}") from error

    outgoing = defaultdict(Counter)
    incoming = defaultdict(Counter)
    for row_number, row in enumerate(rows, 2):
        context = f"{path}:{row_number}"
        if not ADDRESS_RE.fullmatch(row["src"]) or not ADDRESS_RE.fullmatch(
            row["dst"]
        ):
            raise CorrespondenceError(f"{context}: invalid call address")
        outgoing[row["src"]][row["dst"]] += 1
        incoming[row["dst"]][row["src"]] += 1
    return outgoing, incoming
