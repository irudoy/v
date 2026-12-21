"""Source CSV readers, local claim validation, and dependency resolution for load_code."""

from __future__ import annotations

from collections import Counter
import csv
import os
from pathlib import Path
import sys

_MEMGRAPH_DIR = os.path.dirname(os.path.abspath(__file__))
if _MEMGRAPH_DIR not in sys.path:
    sys.path.insert(0, _MEMGRAPH_DIR)

from provenance import (  # noqa: E402
    ADDR_RE,
    CATALOG_ROLES,
    EDGE_ROLES,
    LEVELS,
    STRUCTURAL,
    ClaimKey,
    Dependency,
    ProvenanceError,
    parse_evidence,
    target_property_allowed,
)

FUNC_ROLES = {
    "", "accessor", "consumer", "monitor", "driver", "init", "kernel",
    "wrapper", "finisher", "service", "dispatch", "handler", "selector",
}

FUNC_FIELDS = [
    "addr", "role", "semantics", "contract", "contract_conf",
    "contract_evidence", "confidence", "evidence", "note",
]
VAR_FIELDS = ["addr", "semantics", "units", "confidence", "evidence", "note"]
MAP_FIELDS = [
    "addr", "family", "width", "height", "storagetype", "accessor",
    "confidence", "evidence", "role", "semantics", "units", "scale_expr",
    "to_byte", "scale_conf", "scale_evidence", "note",
]
AXIS_FIELDS = [
    "addr", "kind", "units", "scale_expr", "to_byte", "scale_conf",
    "scale_evidence", "note",
]

# Every evidence column belongs to exactly one ranked claim.
SOURCE_COLUMNS = {
    "Func": (("confidence", "evidence", True),
             ("contract_conf", "contract_evidence", True)),
    "Reg": (("confidence", "evidence", True),),
    "Map": (("confidence", "evidence", True),
            ("scale_conf", "scale_evidence", True)),
    "Axis": (("scale_conf", "scale_evidence", True),),
}

CAN_OFFS = {
    0x00: "MCR", 0x02: "GSR", 0x04: "BCR1", 0x06: "BCR0", 0x08: "IRR",
    0x0A: "IMR", 0x20: "TXPR", 0x28: "TXCR", 0x30: "TXACK", 0x38: "ABACK",
    0x40: "RXPR", 0x48: "RFPR", 0x50: "MBIMR", 0x58: "UMSR", 0x80: "TCNTR",
}
SCI_OFFS = {0: "SMR", 1: "BRR", 2: "SCR", 3: "TDR", 4: "SSR", 5: "RDR", 6: "SDCR"}
CODE_LABELS = frozenset({"Func", "Reg"})


class LoadError(ProvenanceError):
    pass


def classify(addr):
    if 0xFFFFD000 <= addr <= 0xFFFFDFFF:
        base = 0xFFFFD000 if addr < 0xFFFFD800 else 0xFFFFD800
        ch = 0 if base == 0xFFFFD000 else 1
        off = addr - base
        if off >= 0x100:
            return "CAN", f"HCAN{ch}_MB{(off - 0x100) // 0x20}"
        return "CAN", f"HCAN{ch}_" + CAN_OFFS.get(off & 0xFE, f"{off:03x}")
    if 0xFFFFF000 <= addr <= 0xFFFFF027:
        ch = (addr - 0xFFFFF000) // 8
        off = (addr - 0xFFFFF000) % 8
        return "SCI", f"SCI{ch}_" + SCI_OFFS.get(off, f"{off}")
    if 0xFFFFF720 <= addr <= 0xFFFFF77F:
        return "PORT", f"PORT_{addr:08x}"
    if 0xFFFE8000 <= addr <= 0xFFFF3FFF:            # on-chip RAM SH7059 (48 KB)
        return "RAM", f"RAM_{addr:08x}"
    if 0xFFFFC000 <= addr <= 0xFFFFFFFF:
        return "REG", f"REG_{addr:08x}"
    return "OTHER", f"{addr:08x}"


def create_indexes(session):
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


def read_l0_funcs(l0_dir):
    path = Path(l0_dir) / "funcs.csv"
    if not path.is_file():
        raise LoadError(f"L0 funcs.csv not found: {path}")
    l0_funcs = {}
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


def read_l0_regs(l0_dir):
    path = Path(l0_dir) / "xrefs.csv"
    if not path.is_file():
        raise LoadError(f"L0 xrefs.csv not found: {path}")
    with path.open(newline="", encoding="utf-8") as fh:
        return {row["periph_addr"] for row in csv.DictReader(fh)}


def read_rows(path, expected):
    if not os.path.exists(path):
        raise LoadError(f"git source not found: {path}")
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != expected:
            raise LoadError(
                f"{path}: header {reader.fieldnames}; expected {expected}"
            )
        rows = []
        for line_number, row in enumerate(reader, 2):
            if None in row:
                raise LoadError(
                    f"{path}:{line_number}: row has extra columns {row[None]!r}"
                )
            missing = [field for field, value in row.items() if value is None]
            if missing:
                raise LoadError(
                    f"{path}:{line_number}: row is missing columns {missing}"
                )
            rows.append(row)
        return rows


def check_unique(rows, path):
    counts = Counter(r["addr"] for r in rows)
    bad_addr = sorted(a for a in counts if not ADDR_RE.match(a))
    if bad_addr:
        raise LoadError(f"{path}: addr is not eight lowercase hexadecimal digits: {bad_addr[:5]}")
    dup = sorted(a for a, n in counts.items() if n > 1)
    if dup:
        raise LoadError(f"{path}: nonunique addr values, {len(dup)}: {dup[:5]}")


def source_claims(rom, sources):
    """Build claims and evidence tokens and apply local gates before accessing the graph."""
    claims = []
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
                    raise LoadError(
                        f"{path}:{row['addr']}: {evidence_col} exists without {prop}"
                    )
                if not level:
                    continue
                claim = ClaimKey(rom, label, row["addr"], prop)
                tokens = parse_evidence(
                    evidence, prop, f"{path}:{row['addr']}.{evidence_col}"
                )
                if strict and level in ("code", "silicon"):
                    factual = [t for t in tokens if not t.is_process]
                    if not factual:
                        raise LoadError(
                            f"confidence gate: {claim.short()} {level} without evidence"
                        )
                claims.append({
                    "claim": claim,
                    "level": level,
                    "tokens": tokens,
                    "strict": strict,
                    "path": path,
                })
    return claims


def check_func_contracts(funcs, path):
    for row in funcs:
        contract = bool(row["contract"])
        level = bool(row["contract_conf"])
        evidence = bool(row["contract_evidence"])
        if contract != level:
            raise LoadError(
                f"{path}:{row['addr']}: contract and contract_conf must appear together"
            )
        if evidence and not contract:
            raise LoadError(
                f"{path}:{row['addr']}: contract_evidence exists without contract"
            )


def check_catalog_claim_levels(tx, rom, label, rows):
    """Verify that the Map/Axis owner already projected confidence levels from CSV."""
    props = [prop for prop, _, _ in SOURCE_COLUMNS[label]]
    returns = ", ".join(f"n.{prop} AS {prop}" for prop in props)
    graph = {
        row["addr"]: {prop: row[prop] or "" for prop in props}
        for row in tx.run(
            f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs "
            f"RETURN n.addr AS addr, {returns}",
            rom=rom, addrs=[row["addr"] for row in rows],
        )
    }
    missing = sorted(row["addr"] for row in rows if row["addr"] not in graph)
    mismatches = []
    for row in rows:
        if row["addr"] not in graph:
            continue
        for prop in props:
            if graph[row["addr"]][prop] != row[prop]:
                mismatches.append(
                    f"{label}:{row['addr']}.{prop} CSV={row[prop]!r}, "
                    f"graph={graph[row['addr']][prop]!r}"
                )
    if missing or mismatches:
        details = []
        if missing:
            details.append(f"missing nodes {missing[:10]}")
        details.extend(mismatches[:10])
        raise LoadError(
            "Map/Axis confidence levels were not projected by load_maps.py: "
            + "; ".join(details)
        )


def _owner_rom(rom, code_rom, label):
    return (code_rom or rom) if label in CODE_LABELS else rom


def check_source_claim_properties(tx, rom, label, rows, code_rom=None):
    """Compare claim-specific node properties with canonical CSV files."""
    owner = _owner_rom(rom, code_rom, label)
    columns = [
        column
        for prop, evidence, _ in SOURCE_COLUMNS[label]
        for column in (prop, evidence)
    ]
    returns = ", ".join(f"n.{column} AS {column}" for column in columns)
    graph = {
        row["addr"]: {column: row[column] or "" for column in columns}
        for row in tx.run(
            f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs "
            f"RETURN n.addr AS addr, {returns}",
            rom=owner, addrs=[row["addr"] for row in rows],
        )
    }
    missing = sorted(row["addr"] for row in rows if row["addr"] not in graph)
    mismatches = []
    for row in rows:
        current = graph.get(row["addr"])
        if current is None:
            continue
        for column in columns:
            expected = row[column] or ""
            if current[column] != expected:
                mismatches.append(
                    f"{label}:{row['addr']}.{column} CSV={expected!r}, "
                    f"graph={current[column]!r}"
                )
    if missing or mismatches:
        details = []
        if missing:
            details.append(f"missing nodes {missing[:10]}")
        details.extend(mismatches[:10])
        raise LoadError(
            "claim-specific properties do not match CSV: " + "; ".join(details)
        )


def node_inventory(tx, rom, wanted, code_rom=None):
    labels = sorted({label for choices in EDGE_ROLES.values() for label in choices})
    props = {
        "Func": ("confidence", "contract_conf"),
        "Reg": ("confidence",),
        "Map": ("confidence", "scale_conf"),
        "Axis": ("confidence", "scale_conf"),
    }
    inventory = {}
    for label in labels:
        returns = ", ".join(f"n.{p} AS {p}" for p in props[label])
        rows = tx.run(
            f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs "
            f"RETURN n.addr AS addr, {returns}",
            rom=_owner_rom(rom, code_rom, label), addrs=wanted,
        )
        inventory[label] = {
            row["addr"]: {prop: row[prop] or "" for prop in props[label]}
            for row in rows
        }
    return inventory


def resolve_claim_dependencies(rom, claims, inventory):
    """Resolve evidence tokens against the completed node and confidence inventory."""
    dependencies = []
    gaps = []
    levels = {item["claim"]: item["level"] for item in claims}
    grounded = set()

    for item in claims:
        source = item["claim"]
        for token in item["tokens"]:
            if token.is_terminal:
                grounded.add(source)
                continue
            if not token.is_dependency:
                continue
            label = next(
                (candidate for candidate in EDGE_ROLES[token.role]
                 if token.target_addr in inventory[candidate]),
                None,
            )
            if label is None:
                miss = f"{source.short()} {token.role}:{token.value}@{token.target_prop}"
                if token.role in CATALOG_ROLES:
                    gaps.append(miss)
                    continue
                raise LoadError(f"unresolvable evidence: {miss}")
            if not target_property_allowed(label, token.target_prop):
                raise LoadError(
                    f"{source.short()}: {label}.{token.target_prop} does not exist"
                )
            if token.target_prop != STRUCTURAL:
                level = inventory[label][token.target_addr].get(token.target_prop, "")
                if level not in LEVELS:
                    raise LoadError(
                        f"{source.short()}: target {label}:{token.target_addr}."
                        f"{token.target_prop} has no confidence level"
                    )
                target = ClaimKey(rom, label, token.target_addr, token.target_prop)
                previous = levels.setdefault(target, level)
                if previous != level:
                    raise LoadError(
                        f"{target.short()}: source confidence {previous}; graph confidence {level}"
                    )
            dependencies.append(Dependency(
                source=source,
                role=token.role,
                target_label=label,
                target_addr=token.target_addr,
                target_prop=token.target_prop,
                ref=token.value,
            ))
    return dependencies, gaps, levels, grounded


def resolve_dependencies(tx, rom, claims, code_rom=None):
    wanted = sorted({
        token.target_addr
        for item in claims
        for token in item["tokens"]
        if token.is_dependency
    })
    inventory = node_inventory(tx, rom, wanted, code_rom=code_rom)
    return resolve_claim_dependencies(rom, claims, inventory)


def require_no_gaps(gaps):
    if gaps:
        raise LoadError(f"catalog gaps in evidence: {len(gaps)}: {gaps[:10]}")
