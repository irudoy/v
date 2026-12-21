# Code-understanding layer and claim provenance. The contract is in
# tools/map-analysis-pipeline.md; rom-images/homology.toml resolves canonical sources.
# Canonical JK08A holds the only live funcs/vars/findings/axes set; exact-code ROMs inherit
# it. Memgraph nodes and :RESTS_ON relationships are projections and are rebuilt completely.
#
# This loader must run after load_graph.py, load_xrefs.py, and load_maps.py. Each owns its
# nodes and recreates them with DETACH DELETE.
#
# Invocation: uv run python tools/memgraph/load_code.py [rom]
# Default ROM: JK08A.
from __future__ import annotations

import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools import rom_sources  # noqa: E402
from tools.memgraph._load_code_sources import (  # noqa: E402
    AXIS_FIELDS,
    CAN_OFFS,
    CODE_LABELS,
    FUNC_FIELDS,
    FUNC_ROLES,
    MAP_FIELDS,
    SCI_OFFS,
    SOURCE_COLUMNS,
    VAR_FIELDS,
    LoadError,
    _owner_rom,
    check_catalog_claim_levels,
    check_func_contracts,
    check_source_claim_properties,
    check_unique,
    classify,
    create_indexes,
    node_inventory,
    read_l0_funcs,
    read_l0_regs,
    read_rows,
    require_no_gaps,
    resolve_claim_dependencies,
    resolve_dependencies,
    source_claims,
)
from tools.memgraph.provenance import (  # noqa: E402
    ADDR_RE,
    CATALOG_ROLES,
    EDGE_ROLES,
    LEVELS,
    STRUCTURAL,
    ClaimAnalysis,
    ClaimKey,
    Dependency,
    ProjectionKey,
    ProvenanceError,
    analyze_claims,
    compare_projection,
    parse_evidence,
    target_property_allowed,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from contextlib import AbstractContextManager


class _Runner(Protocol):
    def run(self, query: str, /, **params: object) -> Any: ...  # noqa: ANN401


class _Transaction(_Runner, Protocol):
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class _Session(_Runner, Protocol):
    def begin_transaction(self) -> _Transaction: ...


class _Driver(Protocol):
    def session(self) -> AbstractContextManager[_Session]: ...


__all__ = [
    "ADDR_RE",
    "AXIS_FIELDS",
    "CAN_OFFS",
    "CATALOG_ROLES",
    "CODE_LABELS",
    "EDGE_ROLES",
    "FUNC_FIELDS",
    "FUNC_ROLES",
    "LEVELS",
    "MAP_FIELDS",
    "SCI_OFFS",
    "SOURCE_COLUMNS",
    "STRUCTURAL",
    "VAR_FIELDS",
    "ClaimKey",
    "Dependency",
    "LoadError",
    "ProvenanceError",
    "_owner_rom",
    "actual_projection",
    "analyze_claims",
    "check_catalog_claim_levels",
    "check_func_contracts",
    "check_source_claim_properties",
    "check_unique",
    "classify",
    "compare_projection",
    "create_indexes",
    "ensure_sources",
    "exact_audit",
    "load",
    "main",
    "node_inventory",
    "parse_evidence",
    "project_edges",
    "project_properties",
    "project_source_model",
    "read_l0_funcs",
    "read_l0_regs",
    "read_rows",
    "report_analysis",
    "require_no_gaps",
    "resolve_claim_dependencies",
    "resolve_dependencies",
    "rom_sources",
    "source_claims",
    "target_property_allowed",
]


@dataclass(frozen=True)
class _L0StubInputs:
    func_addrs: Sequence[str]
    vars_: Sequence[Mapping[str, str]]
    claims: Sequence[Mapping[str, Any]]


def _ensure_l0_code_nodes(
    tx: _Runner,
    rom: str,
    l0_dir: Path | str,
    inputs: _L0StubInputs,
) -> None:
    l0_funcs = read_l0_funcs(l0_dir)
    l0_regs = read_l0_regs(l0_dir)
    missing = sorted(set(inputs.func_addrs) - set(l0_funcs))
    if missing:
        raise LoadError(f"funcs.csv: {len(missing)} addresses do not resolve to :Func: {missing}")
    needed_funcs = set(inputs.func_addrs)
    needed_regs = {r["addr"] for r in inputs.vars_}
    for item in inputs.claims:
        for token in item["tokens"]:
            if not (token.is_dependency and token.target_prop == STRUCTURAL):
                continue
            roles = EDGE_ROLES[token.role]
            if "Func" in roles and token.target_addr in l0_funcs:
                needed_funcs.add(token.target_addr)
            if "Reg" in roles and token.target_addr in l0_regs:
                needed_regs.add(token.target_addr)
    func_stub_rows = [l0_funcs[addr] for addr in sorted(needed_funcs)]
    if func_stub_rows:
        tx.run(
            """
            UNWIND $rows AS r
            MERGE (n:Func {rom:$rom, addr:r.addr})
            SET n.size = toInteger(r.size),
                n.is_thunk = (r.is_thunk = 'true'),
                n.is_external = (r.is_external = 'true')
            """,
            rom=rom,
            rows=func_stub_rows,
        )
    reg_stub_rows = []
    for addr in sorted(needed_regs):
        region, name = classify(int(addr, 16))
        reg_stub_rows.append({"addr": addr, "region": region, "name": name})
    if reg_stub_rows:
        tx.run(
            """
            UNWIND $rows AS r
            MERGE (n:Reg {rom:$rom, addr:r.addr})
            ON CREATE SET n.region = r.region, n.name = r.name
            """,
            rom=rom,
            rows=reg_stub_rows,
        )


def _ensure_graph_code_nodes(
    tx: _Runner,
    rom: str,
    code_rom: str,
    func_addrs: Sequence[str],
    var_rows: Sequence[Mapping[str, str]],
) -> None:
    present = {
        r["addr"]
        for r in tx.run(
            "MATCH (n:Func {rom:$rom}) WHERE n.addr IN $addrs RETURN n.addr AS addr",
            rom=code_rom,
            addrs=func_addrs,
        )
    }
    missing = sorted(set(func_addrs) - present)
    if missing:
        raise LoadError(f"funcs.csv: {len(missing)} addresses do not resolve to :Func: {missing}")

    # Some manual Reg nodes use base+offset addressing and have no direct xref. vars.csv may
    # legitimately introduce such a Reg; an arbitrary evidence target without a vars row
    # still fails.
    if code_rom == rom:
        tx.run(
            """
            UNWIND $rows AS r
            MERGE (n:Reg {rom:$rom, addr:r.addr})
            ON CREATE SET n.region = r.region, n.name = r.name
            """,
            rom=rom,
            rows=var_rows,
        )
        return
    var_addrs = [r["addr"] for r in var_rows]
    present_vars = {
        r["addr"]
        for r in tx.run(
            "MATCH (n:Reg {rom:$rom}) WHERE n.addr IN $addrs RETURN n.addr AS addr",
            rom=code_rom,
            addrs=var_addrs,
        )
    }
    missing_vars = sorted(set(var_addrs) - present_vars)
    if missing_vars:
        raise LoadError(
            f"vars.csv: {len(missing_vars)} addresses do not resolve to :Reg on "
            f"{code_rom}: {missing_vars[:10]}"
        )


def ensure_sources(  # noqa: PLR0913, PLR0917
    tx: _Runner,
    rom: str,
    funcs: Sequence[Mapping[str, str]],
    vars_: Sequence[Mapping[str, str]],
    maps: Sequence[Mapping[str, str]],
    axes: Sequence[Mapping[str, str]],
    code_rom: str | None = None,
    claims: Sequence[Mapping[str, Any]] = (),
    l0_dir: Path | str | None = None,
) -> list[dict[str, str]]:
    resolved_code_rom = code_rom or rom
    func_addrs = [r["addr"] for r in funcs]
    var_rows: list[dict[str, str]] = []
    for row in vars_:
        region, name = classify(int(row["addr"], 16))
        var_rows.append({**row, "region": region, "name": name})

    if resolved_code_rom == rom and l0_dir is not None:
        _ensure_l0_code_nodes(tx, rom, l0_dir, _L0StubInputs(func_addrs, vars_, claims))
    else:
        _ensure_graph_code_nodes(tx, rom, resolved_code_rom, func_addrs, var_rows)

    for label, rows in (("Map", maps), ("Axis", axes)):
        addrs = [r["addr"] for r in rows]
        present = {
            r["addr"]
            for r in tx.run(
                f"MATCH (n:{label} {{rom:$rom}}) WHERE n.addr IN $addrs RETURN n.addr AS addr",
                rom=rom,
                addrs=addrs,
            )
        }
        missing = sorted(set(addrs) - present)
        if missing:
            raise LoadError(
                f"{label}: {len(missing)} manual-layer addresses do not resolve: {missing}"
            )
        check_catalog_claim_levels(tx, rom, label, rows)
    return var_rows


def project_properties(  # noqa: PLR0913, PLR0917
    tx: _Runner,
    rom: str,
    source_rom: str,
    funcs: Sequence[Mapping[str, str]],
    vars_: Sequence[Mapping[str, str]],
    maps: Sequence[Mapping[str, str]],
    axes: Sequence[Mapping[str, str]],
    code_rom: str | None = None,
) -> None:
    code_rom = code_rom or rom
    # Removing stale annotations is mandatory: a row deleted from CSV must not survive in the graph.
    if code_rom == rom:
        tx.run(
            "MATCH (n:Func {rom:$rom}) REMOVE n.role, n.semantics, n.contract, "
            "n.contract_conf, n.contract_evidence, n.confidence, n.evidence, "
            "n.annotation_source",
            rom=rom,
        )
        tx.run(
            "MATCH (n:Reg {rom:$rom}) REMOVE n.semantics, n.units, n.confidence, "
            "n.evidence, n.annotation_source",
            rom=rom,
        )
    tx.run(
        "MATCH (n:Map {rom:$rom}) REMOVE n.evidence, n.scale_evidence",
        rom=rom,
    )
    tx.run(
        "MATCH (n:Axis {rom:$rom}) REMOVE n.scale_evidence",
        rom=rom,
    )

    if code_rom == rom:
        tx.run(
            """
            UNWIND $rows AS r
            MATCH (n:Func {rom:$rom, addr:r.addr})
            SET n.role = r.role, n.semantics = r.semantics,
                n.contract = r.contract, n.contract_conf = r.contract_conf,
                n.contract_evidence = r.contract_evidence,
                n.confidence = r.confidence, n.evidence = r.evidence,
                n.annotation_source = $source_rom
            """,
            rom=rom,
            source_rom=source_rom,
            rows=funcs,
        )
        tx.run(
            """
            UNWIND $rows AS r
            MATCH (n:Reg {rom:$rom, addr:r.addr})
            SET n.semantics = r.semantics, n.units = r.units,
                n.confidence = r.confidence, n.evidence = r.evidence,
                n.annotation_source = $source_rom
            """,
            rom=rom,
            source_rom=source_rom,
            rows=vars_,
        )
    tx.run(
        """
        UNWIND $rows AS r
        MATCH (n:Map {rom:$rom, addr:r.addr})
        SET n.evidence = r.evidence, n.scale_evidence = r.scale_evidence,
            n.annotation_source = $source_rom
        """,
        rom=rom,
        source_rom=source_rom,
        rows=maps,
    )
    tx.run(
        """
        UNWIND $rows AS r
        MATCH (n:Axis {rom:$rom, addr:r.addr})
        SET n.scale_evidence = r.scale_evidence,
            n.annotation_source = $source_rom
        """,
        rom=rom,
        source_rom=source_rom,
        rows=axes,
    )


def project_source_model(tx: _Runner, model: rom_sources.SourceModel) -> None:
    """Record the annotation source as a verifiable ROM-level relationship."""
    tx.run(
        """
        MERGE (r:Rom {id:$target})
        SET r.annotation_source = $source,
            r.source_kind = $kind,
            r.source_evidence = $evidence,
            r.target_sha256 = $target_sha256,
            r.source_sha256 = $source_sha256,
            r.source_ranges = $source_ranges
        WITH r
        OPTIONAL MATCH (r)-[old:ANNOTATIONS_FROM]->(:Rom)
        DELETE old
        """,
        target=model.target,
        source=model.source,
        kind=model.kind,
        evidence=model.evidence,
        target_sha256=model.target_sha256,
        source_sha256=model.source_sha256,
        source_ranges=list(model.ranges),
    )
    if model.inherited:
        tx.run(
            """
            MATCH (r:Rom {id:$target})
            MERGE (s:Rom {id:$source})
            MERGE (r)-[e:ANNOTATIONS_FROM]->(s)
            SET e.kind = $kind,
                e.evidence = $evidence,
                e.target_sha256 = $target_sha256,
                e.source_sha256 = $source_sha256,
                e.ranges = $source_ranges
            """,
            target=model.target,
            source=model.source,
            kind=model.kind,
            evidence=model.evidence,
            target_sha256=model.target_sha256,
            source_sha256=model.source_sha256,
            source_ranges=list(model.ranges),
        )


def project_edges(
    tx: _Runner,
    rom: str,
    dependencies: Sequence[Dependency],
    code_rom: str | None = None,
) -> None:
    code_rom = code_rom or rom
    owned_sources = ("Func", "Reg", "Map", "Axis") if code_rom == rom else ("Map", "Axis")
    for label in owned_sources:
        tx.run(
            f"MATCH (n:{label} {{rom:$rom}})-[e:RESTS_ON]->() DELETE e",
            rom=rom,
        )
    rows = [
        {
            "source": dep.source.addr,
            "source_prop": dep.source.prop,
            "role": dep.role,
            "target": dep.target_addr,
            "target_prop": dep.target_prop,
            "ref": dep.ref,
            "source_label": dep.source.label,
            "target_label": dep.target_label,
        }
        for dep in dependencies
    ]
    for source_label in owned_sources:
        for target_label in ("Func", "Reg", "Map", "Axis"):
            part = [
                row
                for row in rows
                if row["source_label"] == source_label and row["target_label"] == target_label
            ]
            if not part:
                continue
            tx.run(
                f"""
                UNWIND $rows AS r
                MATCH (a:{source_label} {{rom:$src_rom, addr:r.source}})
                MATCH (b:{target_label} {{rom:$dst_rom, addr:r.target}})
                MERGE (a)-[:RESTS_ON {{source_prop:r.source_prop, role:r.role,
                                      target_prop:r.target_prop, ref:r.ref}}]->(b)
                """,
                src_rom=rom,
                dst_rom=_owner_rom(rom, code_rom, target_label),
                rows=part,
            )


def actual_projection(tx: _Runner, rom: str, code_rom: str | None = None) -> list[ProjectionKey]:
    resolved_code_rom = code_rom or rom
    actual: list[ProjectionKey] = []
    for source_label in ("Func", "Reg", "Map", "Axis"):
        src_rom = _owner_rom(rom, resolved_code_rom, source_label)
        for target_label in ("Func", "Reg", "Map", "Axis"):
            dst_rom = (
                resolved_code_rom
                if source_label in CODE_LABELS
                else _owner_rom(rom, resolved_code_rom, target_label)
            )
            rows = tx.run(
                f"""
                MATCH (a:{source_label} {{rom:$src_rom}})-[e:RESTS_ON]->
                      (b:{target_label} {{rom:$dst_rom}})
                RETURN a.addr AS source, e.source_prop AS source_prop,
                       e.role AS role, b.addr AS target,
                       e.target_prop AS target_prop, e.ref AS ref
                """,
                src_rom=src_rom,
                dst_rom=dst_rom,
            )
            actual.extend(
                (
                    source_label,
                    str(row["source"]),
                    str(row["source_prop"] or ""),
                    str(row["role"] or ""),
                    target_label,
                    str(row["target"]),
                    str(row["target_prop"] or ""),
                    str(row["ref"] or ""),
                )
                for row in rows
            )
    return actual


def exact_audit(
    tx: _Runner,
    rom: str,
    dependencies: Sequence[Dependency],
    code_rom: str | None = None,
) -> int:
    expected = [dep.projection_key() for dep in dependencies]
    actual = actual_projection(tx, rom, code_rom=code_rom)
    diff = compare_projection(expected, actual)
    if not diff.clean:

        def sample(counter: Counter[ProjectionKey]) -> list[tuple[ProjectionKey, int]]:
            return list(counter.items())[:10]

        raise LoadError(
            "RESTS_ON projection differs from its source: "
            f"missing={sample(diff.missing)}, extra={sample(diff.extra)}, "
            f"duplicate_expected={sample(diff.duplicate_expected)}, "
            f"duplicate_actual={sample(diff.duplicate_actual)}"
        )
    return len(expected)


def report_analysis(
    claims: Sequence[Mapping[str, Any]],
    dependencies: Sequence[Dependency],
    levels: Mapping[ClaimKey, str],
    grounded: Iterable[ClaimKey],
    gaps: Sequence[str],
) -> ClaimAnalysis:
    analysis = analyze_claims(levels, dependencies, grounded)
    declared_code = {
        claim: level for claim, level in levels.items() if level in ("code", "silicon")
    }
    below = {
        claim: effective
        for claim, effective in analysis.below_declared(levels).items()
        if claim in declared_code
    }
    ungrounded = [claim for claim in declared_code if not analysis.grounded[claim]]
    source_keys = {item["claim"] for item in claims}
    report_only = {item["claim"] for item in claims if not item["strict"]}
    debt = sorted(
        claim for claim in report_only if claim in declared_code and not analysis.grounded[claim]
    )

    roles = Counter(dep.role for dep in dependencies)
    targets = Counter(dep.target_label for dep in dependencies)
    print(
        f"  :RESTS_ON: {len(dependencies)} "
        f"(targets: {', '.join(f'{k}={n}' for k, n in targets.most_common())})"
    )
    print("  by role: " + ", ".join(f"{k}={n}" for k, n in roles.most_common()))
    print(
        f"  ranked claims: {len(levels)}; source claims: {len(source_keys)}; "
        f"cyclic SCCs: {len(analysis.cyclic_components)}"
    )
    print(
        f"  effective below declared for code/silicon: {len(below)}; "
        f"without grounding: {len(ungrounded)}"
    )
    print(f"  report-only debt for Map/Axis code without grounding: {len(debt)}")
    if gaps:
        print(f"  catalog gaps: {len(gaps)}")
    if below:
        print("  weakest links (first 10):")
        for claim in sorted(below)[:10]:
            weak = analysis.weakest[claim]
            print(f"    {claim.short()} {levels[claim]} -> {below[claim]} through {weak.short()}")
    if analysis.ungrounded_cycles:
        print(f"  ungrounded cycles: {len(analysis.ungrounded_cycles)}")
    return analysis


def _materialize_str_rows(
    model: rom_sources.SourceModel, label: str, rows: Sequence[Mapping[str, str]]
) -> list[dict[str, str]]:
    return [
        {key: str(value) for key, value in row.items()}
        for row in rom_sources.materialize_rows(model, label, rows)
    ]


def load(  # noqa: PLR0913, PLR0917
    driver: _Driver,
    rom: str,
    paths: Mapping[str, Path],
    root: Path,
    code_rom: str | None = None,
    l0_dir: Path | str | None = None,
) -> None:
    """Load reviewed claims from views of the compiler's current model."""
    code_rom = code_rom or rom
    model = rom_sources.resolve(
        rom, root / "rom-images/homology.toml", root / "rom-images/roms.csv"
    )
    rom_sources.verify_image_binding(model, root / "rom-images/roms.csv")
    funcs = _materialize_str_rows(model, "Func", read_rows(paths["Func"], FUNC_FIELDS))
    vars_ = _materialize_str_rows(model, "Reg", read_rows(paths["Reg"], VAR_FIELDS))
    maps = _materialize_str_rows(model, "Map", read_rows(paths["Map"], MAP_FIELDS))
    axes = _materialize_str_rows(model, "Axis", read_rows(paths["Axis"], AXIS_FIELDS))
    check_func_contracts(funcs, paths["Func"])
    claims = source_claims(
        rom,
        [
            ("Func", funcs, paths["Func"]),
            ("Reg", vars_, paths["Reg"]),
            ("Map", maps, paths["Map"]),
            ("Axis", axes, paths["Axis"]),
        ],
    )

    print(
        f"Provenance layer {rom}: annotation source={model.source}, "
        f"mode={model.kind}; {len(funcs)} functions, {len(vars_)} variables, "
        f"{len(maps)} map findings, {len(axes)} axis findings"
    )

    with driver.session() as session:
        if code_rom == rom and l0_dir is not None:
            create_indexes(session)
        tx = session.begin_transaction()
        try:
            ensure_sources(
                tx,
                rom,
                funcs,
                vars_,
                maps,
                axes,
                code_rom=code_rom,
                claims=claims,
                l0_dir=l0_dir,
            )
            project_properties(tx, rom, model.source, funcs, vars_, maps, axes, code_rom=code_rom)
            for label, rows in (("Func", funcs), ("Reg", vars_), ("Map", maps), ("Axis", axes)):
                check_source_claim_properties(tx, rom, label, rows, code_rom=code_rom)
            dependencies, gaps, levels, grounded = resolve_dependencies(
                tx, rom, claims, code_rom=code_rom
            )
            require_no_gaps(gaps)
            project_edges(tx, rom, dependencies, code_rom=code_rom)
            exact_audit(tx, rom, dependencies, code_rom=code_rom)
            project_source_model(tx, model)
            report_analysis(claims, dependencies, levels, grounded, gaps)
            tx.commit()
        except Exception:
            tx.rollback()
            raise


def main() -> None:
    raise SystemExit("This layer belongs to the kb compiler; use `uv run kb sync`.")


if __name__ == "__main__":
    main()
