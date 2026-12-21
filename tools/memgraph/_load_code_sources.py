"""Source CSV readers, local claim validation, and dependency resolution for load_code."""

from __future__ import annotations

import csv
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.memgraph.provenance import (  # noqa: E402
    ADDR_RE,
    CATALOG_ROLES,
    EDGE_ROLES,
    LEVELS,
    STRUCTURAL,
    ClaimKey,
    Dependency,
    EvidenceToken,
    ProvenanceError,
    parse_evidence,
    target_property_allowed,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class _Runner(Protocol):
    def run(self, query: str, /, **params: object) -> Any: ...  # noqa: ANN401


FUNC_ROLES = {
    "",
    "accessor",
    "consumer",
    "monitor",
    "driver",
    "init",
    "kernel",
    "wrapper",
    "finisher",
    "service",
    "dispatch",
    "handler",
    "selector",
}

FUNC_FIELDS = [
    "addr",
    "role",
    "semantics",
    "contract",
    "contract_conf",
    "contract_evidence",
    "confidence",
    "evidence",
    "note",
]
VAR_FIELDS = ["addr", "semantics", "units", "confidence", "evidence", "note"]
MAP_FIELDS = [
    "addr",
    "family",
    "width",
    "height",
    "storagetype",
    "accessor",
    "confidence",
    "evidence",
    "role",
    "semantics",
    "units",
    "scale_expr",
    "to_byte",
    "scale_conf",
    "scale_evidence",
    "note",
]
AXIS_FIELDS = [
    "addr",
    "kind",
    "units",
    "scale_expr",
    "to_byte",
    "scale_conf",
    "scale_evidence",
    "note",
]

# Every evidence column belongs to exactly one ranked claim.
SOURCE_COLUMNS = {
    "Func": (("confidence", "evidence", True), ("contract_conf", "contract_evidence", True)),
    "Reg": (("confidence", "evidence", True),),
    "Map": (("confidence", "evidence", True), ("scale_conf", "scale_evidence", True)),
    "Axis": (("scale_conf", "scale_evidence", True),),
}

CAN_OFFS = {
    0x00: "MCR",
    0x02: "GSR",
    0x04: "BCR1",
    0x06: "BCR0",
    0x08: "IRR",
    0x0A: "IMR",
    0x20: "TXPR",
    0x28: "TXCR",
    0x30: "TXACK",
    0x38: "ABACK",
    0x40: "RXPR",
    0x48: "RFPR",
    0x50: "MBIMR",
    0x58: "UMSR",
    0x80: "TCNTR",
}
SCI_OFFS = {0: "SMR", 1: "BRR", 2: "SCR", 3: "TDR", 4: "SSR", 5: "RDR", 6: "SDCR"}
CODE_LABELS = frozenset({"Func", "Reg"})


class LoadError(ProvenanceError):
    pass


def classify(addr: int) -> tuple[str, str]:
    if 0xFFFFD000 <= addr <= 0xFFFFDFFF:
        base = 0xFFFFD000 if addr < 0xFFFFD800 else 0xFFFFD800
        ch = 0 if base == 0xFFFFD000 else 1
        off = addr - base
        label = (
            f"HCAN{ch}_MB{(off - 0x100) // 0x20}"
            if off >= 0x100
            else f"HCAN{ch}_" + CAN_OFFS.get(off & 0xFE, f"{off:03x}")
        )
        return "CAN", label
    if 0xFFFFF000 <= addr <= 0xFFFFF027:
        ch = (addr - 0xFFFFF000) // 8
        off = (addr - 0xFFFFF000) % 8
        return "SCI", f"SCI{ch}_" + SCI_OFFS.get(off, f"{off}")
    if 0xFFFFF720 <= addr <= 0xFFFFF77F:
        return "PORT", f"PORT_{addr:08x}"
    if 0xFFFE8000 <= addr <= 0xFFFF3FFF:  # on-chip RAM SH7059 (48 KB)
        return "RAM", f"RAM_{addr:08x}"
    if 0xFFFFC000 <= addr <= 0xFFFFFFFF:
        return "REG", f"REG_{addr:08x}"
    return "OTHER", f"{addr:08x}"


def create_indexes(session: _Runner) -> None:
    for idx in (
        "CREATE INDEX ON :Func(rom, addr)",
        "CREATE INDEX ON :Func(rom)",
        "CREATE INDEX ON :Reg(rom, addr)",
        "CREATE INDEX ON :Reg(rom)",
    ):
        try:
            session.run(idx).consume()
        except Exception as error:
            message = str(error).lower()
            if "already exists" not in message and "exists" not in message:
                raise


def read_l0_funcs(l0_dir: Path | str) -> dict[str, dict[str, str]]:
    path = Path(l0_dir) / "funcs.csv"
    if not path.is_file():
        raise LoadError(f"L0 funcs.csv not found: {path}")
    l0_funcs: dict[str, dict[str, str]] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            addr = row["addr"]
            if addr not in l0_funcs:
                l0_funcs[addr] = {
                    "addr": addr,
                    "size": row["size"],
                    "is_thunk": row["is_thunk"],
                    "is_external": row["is_external"],
                }
    return l0_funcs


def read_l0_regs(l0_dir: Path | str) -> set[str]:
    path = Path(l0_dir) / "xrefs.csv"
    if not path.is_file():
        raise LoadError(f"L0 xrefs.csv not found: {path}")
    with path.open(newline="", encoding="utf-8") as fh:
        return {row["periph_addr"] for row in csv.DictReader(fh)}


def read_rows(path: Path | str, expected: Sequence[str]) -> list[dict[str, str]]:
    source = Path(path)
    if not source.exists():
        raise LoadError(f"git source not found: {path}")
    with source.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != list(expected):
            raise LoadError(f"{path}: header {reader.fieldnames}; expected {expected}")
        rows: list[dict[str, str]] = []
        for line_number, row in enumerate(reader, 2):
            if None in row:
                raise LoadError(f"{path}:{line_number}: row has extra columns {row[None]!r}")
            missing = [field for field, value in row.items() if value is None]
            if missing:
                raise LoadError(f"{path}:{line_number}: row is missing columns {missing}")
            rows.append({str(k): str(v) for k, v in row.items()})
        return rows


def check_unique(rows: Sequence[Mapping[str, str]], path: Path | str) -> None:
    counts = Counter(r["addr"] for r in rows)
    bad_addr = sorted(a for a in counts if not ADDR_RE.match(a))
    if bad_addr:
        raise LoadError(f"{path}: addr is not eight lowercase hexadecimal digits: {bad_addr[:5]}")
    dup = sorted(a for a, n in counts.items() if n > 1)
    if dup:
        raise LoadError(f"{path}: nonunique addr values, {len(dup)}: {dup[:5]}")


def source_claims(
    rom: str, sources: Sequence[tuple[str, Sequence[Mapping[str, str]], Path | str]]
) -> list[dict[str, Any]]:
    """Build claims and evidence tokens and apply local gates before accessing the graph."""
    claims: list[dict[str, Any]] = []
    for label, rows, path in sources:
        check_unique(rows, path)
        for row in rows:
            if label == "Func" and row["role"] not in FUNC_ROLES:
                raise LoadError(
                    f"{path}:{row['addr']}: role {row['role']!r} is outside {sorted(FUNC_ROLES)}"
                )
            for prop, evidence_col, strict in SOURCE_COLUMNS[label]:
                level = row[prop]
                evidence = row[evidence_col]
                if level and level not in LEVELS:
                    raise LoadError(
                        f"{path}:{row['addr']}.{prop}: confidence {level!r} "
                        f"is outside {list(LEVELS)}"
                    )
                if evidence and not level:
                    raise LoadError(f"{path}:{row['addr']}: {evidence_col} exists without {prop}")
                if not level:
                    continue
                claim = ClaimKey(rom, label, row["addr"], prop)
                tokens = parse_evidence(evidence, prop, f"{path}:{row['addr']}.{evidence_col}")
                if strict and level in ("code", "silicon"):
                    factual = [t for t in tokens if not t.is_process]
                    if not factual:
                        raise LoadError(
                            f"confidence gate: {claim.short()} {level} without evidence"
                        )
                claims.append(
                    {
                        "claim": claim,
                        "level": level,
                        "tokens": tokens,
                        "strict": strict,
                        "path": path,
                    }
                )
    return claims


def check_func_contracts(funcs: Sequence[Mapping[str, str]], path: Path | str) -> None:
    for row in funcs:
        contract = bool(row["contract"])
        level = bool(row["contract_conf"])
        evidence = bool(row["contract_evidence"])
        if contract != level:
            raise LoadError(
                f"{path}:{row['addr']}: contract and contract_conf must appear together"
            )
        if evidence and not contract:
            raise LoadError(f"{path}:{row['addr']}: contract_evidence exists without contract")


def check_catalog_claim_levels(
    tx: _Runner, rom: str, label: str, rows: Sequence[Mapping[str, str]]
) -> None:
    """Verify that the Map/Axis owner already projected confidence levels from CSV."""
    props = [prop for prop, _, _ in SOURCE_COLUMNS[label]]
    returns = ", ".join(f"n.{prop} AS {prop}" for prop in props)
    graph = {
        row["addr"]: {prop: row[prop] or "" for prop in props}
        for row in tx.run(
            f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs "
            f"RETURN n.addr AS addr, {returns}",
            rom=rom,
            addrs=[row["addr"] for row in rows],
        )
    }
    missing = sorted(row["addr"] for row in rows if row["addr"] not in graph)
    mismatches: list[str] = []
    for row in rows:
        if row["addr"] not in graph:
            continue
        mismatches.extend(
            f"{label}:{row['addr']}.{prop} CSV={row[prop]!r}, graph={graph[row['addr']][prop]!r}"
            for prop in props
            if graph[row["addr"]][prop] != row[prop]
        )
    if missing or mismatches:
        details = []
        if missing:
            details.append(f"missing nodes {missing[:10]}")
        details.extend(mismatches[:10])
        raise LoadError(
            "Map/Axis confidence levels were not projected by load_maps.py: " + "; ".join(details)
        )


def _owner_rom(rom: str, code_rom: str | None, label: str) -> str:
    return (code_rom or rom) if label in CODE_LABELS else rom


def check_source_claim_properties(
    tx: _Runner,
    rom: str,
    label: str,
    rows: Sequence[Mapping[str, str]],
    code_rom: str | None = None,
) -> None:
    """Compare claim-specific node properties with canonical CSV files."""
    owner = _owner_rom(rom, code_rom, label)
    columns = [column for prop, evidence, _ in SOURCE_COLUMNS[label] for column in (prop, evidence)]
    returns = ", ".join(f"n.{column} AS {column}" for column in columns)
    graph = {
        row["addr"]: {column: row[column] or "" for column in columns}
        for row in tx.run(
            f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs "
            f"RETURN n.addr AS addr, {returns}",
            rom=owner,
            addrs=[row["addr"] for row in rows],
        )
    }
    missing = sorted(row["addr"] for row in rows if row["addr"] not in graph)
    mismatches: list[str] = []
    for row in rows:
        current = graph.get(row["addr"])
        if current is None:
            continue
        for column in columns:
            expected = row[column] or ""
            if current[column] != expected:
                mismatches.append(
                    f"{label}:{row['addr']}.{column} CSV={expected!r}, graph={current[column]!r}"
                )
    if missing or mismatches:
        details = []
        if missing:
            details.append(f"missing nodes {missing[:10]}")
        details.extend(mismatches[:10])
        raise LoadError("claim-specific properties do not match CSV: " + "; ".join(details))


def node_inventory(
    tx: _Runner,
    rom: str,
    wanted: Sequence[str],
    code_rom: str | None = None,
) -> dict[str, dict[str, dict[str, str]]]:
    labels = sorted({label for choices in EDGE_ROLES.values() for label in choices})
    props = {
        "Func": ("confidence", "contract_conf"),
        "Reg": ("confidence",),
        "Map": ("confidence", "scale_conf"),
        "Axis": ("confidence", "scale_conf"),
    }
    inventory: dict[str, dict[str, dict[str, str]]] = {}
    for label in labels:
        returns = ", ".join(f"n.{p} AS {p}" for p in props[label])
        rows = tx.run(
            f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs "
            f"RETURN n.addr AS addr, {returns}",
            rom=_owner_rom(rom, code_rom, label),
            addrs=wanted,
        )
        inventory[label] = {
            row["addr"]: {prop: row[prop] or "" for prop in props[label]} for row in rows
        }
    return inventory


def _resolve_dependency_token(
    rom: str,
    source: ClaimKey,
    token: EvidenceToken,
    inventory: Mapping[str, Mapping[str, Mapping[str, str]]],
    levels: dict[ClaimKey, str],
) -> tuple[Dependency | None, str | None]:
    target_addr = token.target_addr
    target_prop = token.target_prop
    if target_addr is None or target_prop is None:
        raise LoadError(f"{source.short()}: malformed dependency token {token!r}")
    label = next(
        (candidate for candidate in EDGE_ROLES[token.role] if target_addr in inventory[candidate]),
        None,
    )
    if label is None:
        miss = f"{source.short()} {token.role}:{token.value}@{target_prop}"
        if token.role in CATALOG_ROLES:
            return None, miss
        raise LoadError(f"unresolvable evidence: {miss}")
    if not target_property_allowed(label, target_prop):
        raise LoadError(f"{source.short()}: {label}.{target_prop} does not exist")
    if target_prop != STRUCTURAL:
        level = inventory[label][target_addr].get(target_prop, "")
        if level not in LEVELS:
            raise LoadError(
                f"{source.short()}: target {label}:{target_addr}.{target_prop} "
                "has no confidence level"
            )
        target = ClaimKey(rom, label, target_addr, target_prop)
        previous = levels.setdefault(target, level)
        if previous != level:
            raise LoadError(
                f"{target.short()}: source confidence {previous}; graph confidence {level}"
            )
    return (
        Dependency(
            source=source,
            role=token.role,
            target_label=label,
            target_addr=target_addr,
            target_prop=target_prop,
            ref=token.value,
        ),
        None,
    )


def resolve_claim_dependencies(
    rom: str,
    claims: Sequence[Mapping[str, Any]],
    inventory: Mapping[str, Mapping[str, Mapping[str, str]]],
) -> tuple[list[Dependency], list[str], dict[ClaimKey, str], set[ClaimKey]]:
    """Resolve evidence tokens against the completed node and confidence inventory."""
    dependencies: list[Dependency] = []
    gaps: list[str] = []
    levels: dict[ClaimKey, str] = {item["claim"]: item["level"] for item in claims}
    grounded: set[ClaimKey] = set()

    for item in claims:
        source = item["claim"]
        if not isinstance(source, ClaimKey):
            raise LoadError(f"unexpected claim key: {source!r}")
        for token in item["tokens"]:
            if token.is_terminal:
                grounded.add(source)
                continue
            if not token.is_dependency:
                continue
            dep, miss = _resolve_dependency_token(rom, source, token, inventory, levels)
            if miss is not None:
                gaps.append(miss)
            elif dep is not None:
                dependencies.append(dep)
    return dependencies, gaps, levels, grounded


def resolve_dependencies(
    tx: _Runner,
    rom: str,
    claims: Sequence[Mapping[str, Any]],
    code_rom: str | None = None,
) -> tuple[list[Dependency], list[str], dict[ClaimKey, str], set[ClaimKey]]:
    wanted = sorted(
        {
            token.target_addr
            for item in claims
            for token in item["tokens"]
            if token.is_dependency and token.target_addr is not None
        }
    )
    inventory = node_inventory(tx, rom, wanted, code_rom=code_rom)
    return resolve_claim_dependencies(rom, claims, inventory)


def require_no_gaps(gaps: Sequence[str]) -> None:
    if gaps:
        raise LoadError(f"catalog gaps in evidence: {len(gaps)}: {gaps[:10]}")
