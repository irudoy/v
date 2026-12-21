# Load the calibration layer described in tools/map-analysis-pipeline.md
# into Memgraph: :Interp/:Map/:Axis nodes and
# :ACCESSES/:VIA/:KERNEL/:AXIS_X/:AXIS_Y relationships. Adds what :CALLS does not
# contain: call operands identifying which table and axes an accessor passes in r4/r5/r6
# at indirect interpolation callsites.
#
# Four sources each own a distinct part:
#   defs/registries/<source>.interp.csv - interpolation-entry registry: each row is an entry with
#                              geometry recovered from its code;
#   accessors.<kernel>.csv   - resolver censuses (ResolveAccessors.java): sites and operands
#                              recovered by decompiler data flow;
#   defs/registries/<source>.findings.csv - manual map layer: facts established by a person that the
#                                census cannot provide (semantics, units, confidence, role);
#   defs/registries/<source>.axes.csv   - manual axis layer: axis semantics and units.
# rom-images/homology.toml resolves canonical <source>. An exact-code inheritor reads the L0
# of its family's layout and retains its own image and graph layer without copying these files.
#
# Invocation: uv run python tools/memgraph/load_maps.py \
#           <l0_dir> <rom_label> [<registry.csv>] [<findings.csv>] [<axes.csv>]
# Defaults: l0_dir = the L0 of the ROM's layout, rom = JK08A.
# rom-images/homology.toml resolves structural and manual-layer paths.
from __future__ import annotations

import contextlib
import csv
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from neo4j.exceptions import Neo4jError

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools import rom_sources  # noqa: E402
from tools.mapkit import rom as romkit  # noqa: E402
from tools.memgraph._load_maps_catalog import (  # noqa: E402
    AXIS_FIELDS,
    AXIS_KINDS,
    FAMILIES,
    FINDING_FIELDS,
    IMPLICIT,
    LEVELS,
    ROLES,
    ROM_HI,
    ROM_LO,
    SCALE_CHARS,
    apply_axis_facts,
    apply_findings,
    build,
    census_path,
    characterize,
    check_dims,
    check_scale,
    geometry,
    read_censuses,
    read_registry,
    rom_addr,
    scale_roundtrip,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager

__all__ = [
    "AXIS_FIELDS",
    "AXIS_KINDS",
    "FAMILIES",
    "FINDING_FIELDS",
    "IMPLICIT",
    "LEVELS",
    "ROLES",
    "ROM_HI",
    "ROM_LO",
    "SCALE_CHARS",
    "apply_axis_facts",
    "apply_findings",
    "build",
    "census_path",
    "characterize",
    "check_dims",
    "check_scale",
    "geometry",
    "load",
    "main",
    "read_censuses",
    "read_registry",
    "report",
    "rom_addr",
    "rom_sources",
    "romkit",
    "scale_roundtrip",
]


class _Result(Protocol):
    def single(self) -> Mapping[str, Any] | None: ...
    def __iter__(self) -> Iterator[Mapping[str, Any]]: ...


class _Session(Protocol):
    def run(self, query: str, **params: Any) -> _Result: ...  # noqa: ANN401


class _Driver(Protocol):
    def session(self) -> AbstractContextManager[_Session]: ...


def _report_image_stats(
    maps: Mapping[str, Mapping[str, Any]],
    axes: Mapping[str, Mapping[str, Any]],
) -> None:
    # Stage 4 captures what the image itself says about the layer. Deduplication includes
    # both contents and shape: identical bytes with different shapes are different tables.
    print(f"  measured from the image: {len(maps)} maps, {len(axes)} axes")
    seen_ax = {tuple(x["values"]) for x in axes.values()}
    seen_m = {(m["values_hash"], m["width"], m["height"], m["storagetype"]) for m in maps.values()}
    print(
        f"    distinct by contents: {len(seen_ax)} axes of {len(axes)} "
        f"(several maps sharing an axis is normal), {len(seen_m)} maps of {len(maps)}"
    )

    # Increasing order is a core requirement rather than a semantic guess. A reverse linear
    # scan from the highest point reads only an increasing array; a nonincreasing array
    # cannot work as an axis.
    bad = sorted(x["addr"] for x in axes.values() if not x["monotonic"])
    if bad:
        print(
            "    WARNING: array is not increasing and the core cannot read it with "
            f"reverse linear search: {', '.join(bad)}"
        )
    blank_ax = [x["addr"] for x in axes.values() if romkit.erased(x["values"], x["storagetype"])]
    blank_m = [
        m["addr"]
        for m in maps.values()
        if m["vmin"] == m["vmax"] == romkit.ERASED[m["storagetype"]]
    ]
    if blank_ax or blank_m:
        print(
            "    all 0xFF (unprogrammed flash or saturated limit; a trace distinguishes them): "
            f"{len(blank_ax)} axes, {len(blank_m)} maps"
        )


def _report_disjointness(
    maps: Mapping[str, Mapping[str, Any]],
    accesses: Sequence[Mapping[str, str]],
) -> None:
    # Census disjointness: a table shared by two access families is a finding rather than
    # normal variation. The table at the end of the report gives map counts per entry.
    per_table: dict[str, set[str]] = {}
    per_family: dict[str, set[str]] = {}
    for a in accesses:
        if a["kernel"]:
            per_table.setdefault(a["base"], set()).add(a["kernel"])
    for m in maps.values():
        per_family.setdefault(m["family"], set()).add(m["addr"])
    for f in sorted(per_family):
        print(f"  family {f}: {len(per_family[f])} maps")
    shared = {b: ks for b, ks in per_table.items() if len(ks) > 1}
    for b, ks in sorted(shared.items()):
        print(f"  WARNING: table {b} is addressed by censuses {sorted(ks)}")
    if not shared:
        print(f"  table censuses are disjoint ({len(per_table)} bases)")


def report(  # noqa: PLR0913, PLR0917
    rows: Sequence[Mapping[str, str]],
    maps: Mapping[str, Mapping[str, Any]],
    axes: Mapping[str, Mapping[str, Any]],
    interps: Mapping[str, Mapping[str, Any]],
    kernels: Mapping[str, str],
    accesses: Sequence[Mapping[str, str]],
    dropped: int,
    taken: Iterable[str | Path],
    findings: tuple[int, int],
    naxes: int,
) -> None:
    nfind, nmanual = findings
    d2 = sum(1 for i in interps.values() if i["dims"] == 2)
    callsites = {row["callsite"] for row in rows}
    projected = {(row["accessor"], row["callsite"], row["base"]) for row in accesses}
    print(f"censuses: {', '.join(sorted(Path(p).name for p in taken))}")
    print(
        f"CSV: {len(rows)} rows for {len(callsites)} call sites, "
        f"{len(set(kernels.values()))} cores, {len(kernels)} entries"
    )
    print(
        f"Layer: {len(maps)} maps, {len(axes)} axes, {len(interps)} interpolation nodes "
        f"({d2} 2D entries), {len(accesses)} access rows / "
        f"{len(projected)} unique"
    )
    if dropped:
        print(f"  r6 at 1D entries not treated as an axis: {dropped} values (not a call argument)")

    _report_disjointness(maps, accesses)

    print(
        f"  manual layer: {nfind} findings, of which {nmanual} declare a map outside "
        f"access models; {naxes} axes annotated"
    )
    scaled = sum(1 for m in maps.values() if m["scale_expr"])
    named = sum(1 for m in maps.values() if m["semantics"])
    both = sum(1 for m in maps.values() if m["semantics"] and m["scale_expr"])
    print(
        f"  interpretable (semantics + scaling): {both} maps; semantics on {named}, "
        f"scaling on {scaled}"
    )
    lvl: dict[str, int] = {}
    for m in maps.values():
        lvl[m["confidence"]] = lvl.get(m["confidence"], 0) + 1
    print("  confidence levels: " + ", ".join(f"{k}={lvl[k]}" for k in LEVELS if k in lvl))
    role: dict[str, int] = {}
    for m in maps.values():
        role[m["role"]] = role.get(m["role"], 0) + 1
    print("  roles: " + ", ".join(f"{k}={role[k]}" for k in ROLES if k in role))

    # Sites where an operand did not reduce to one value: fallback recovered one path or no
    # value. These feed Stage 6 because branching selects the operand.
    sel = [a for a in accesses if a["kind"] == "sp"]
    sel_projected = {(a["accessor"], a["callsite"], a["base"]) for a in sel}
    print(
        f"  base not reduced by the decompiler (kind=sp): {len(sel)} rows / "
        f"{len(sel_projected)} unique accesses - Stage 6 input"
    )
    axsel = [a for a in accesses if "sp" in (a["kind5"], a["kind6"])]
    axsel_sites = {a["callsite"] for a in axsel}
    weak = [x for x in axes.values() if x["confidence"] == "pattern"]
    print(
        f"  axis not reduced by the decompiler (kind5/kind6=sp): "
        f"{len(axsel)} accesses at {len(axsel_sites)} call sites; "
        f"{len(weak)} axes rely only on fallback evidence (pattern confidence) - same input"
    )
    _report_image_stats(maps, axes)


def load(  # noqa: PLR0913, PLR0917
    driver: _Driver,
    rom: str,
    outdir: str | Path,
    registry: str | Path,
    findings: str | Path,
    axfile: str | Path,
    root: Path,
    code_rom: str | None = None,
) -> None:
    """Load geometry and measurements from the compiler's current views."""
    code_rom = code_rom or rom
    source_model = rom_sources.resolve(
        rom, root / "rom-images/homology.toml", root / "rom-images/roms.csv"
    )
    rom_sources.verify_image_binding(source_model, root / "rom-images/roms.csv")

    reg = read_registry(registry)
    rows, taken = read_censuses(outdir, reg, registry)
    check_dims(rows, {e["wrapper"]: 2 if e["height"] else 1 for e in reg})
    maps, axes, interps, kernels, accesses, dropped = build(rows)
    found = apply_findings(findings, maps, accesses, source_model)
    naxes = apply_axis_facts(axfile, axes, source_model)
    img = romkit.load(rom, root / "rom-images/roms.csv")
    characterize(img, maps, axes)
    print(
        f"rom={rom}; registry: {os.path.relpath(registry)} ({len(reg)} entries); "
        f"manual layer: {os.path.relpath(findings)}, {os.path.relpath(axfile)}"
    )
    print(f"annotation source={source_model.source}, mode={source_model.kind}")
    print(f"image: {os.path.relpath(img.path)} ({len(img)} B, SHA-256 verified)")
    report(rows, maps, axes, interps, kernels, accesses, dropped, taken, found, naxes)

    orphan = 0
    funcs_path = Path(outdir) / "funcs.csv"
    if funcs_path.exists():
        with funcs_path.open(newline="", encoding="utf-8") as fh:
            known_funcs = {row["addr"] for row in csv.DictReader(fh)}
        orphan = len({x["accessor"] for x in accesses} - known_funcs)

    with driver.session() as s:
        for lbl in ("Map", "Axis", "Interp"):
            s.run(f"MATCH (n:{lbl} {{rom:$rom}}) DETACH DELETE n", rom=rom)
            for idx in (
                f"CREATE INDEX ON :{lbl}(rom, addr)",
                f"CREATE INDEX ON :{lbl}(rom)",
            ):
                with contextlib.suppress(Neo4jError):
                    s.run(idx)
        for idx in (
            "CREATE INDEX ON :Func(rom, addr)",
            "CREATE INDEX ON :Func(rom)",
        ):
            with contextlib.suppress(Neo4jError):
                s.run(idx)

        s.run(
            """
            UNWIND $rows AS r
            MERGE (i:Interp {rom:$rom, addr:r.addr})
            SET i.role = r.role, i.family = r.family, i.slot = r.slot, i.dims = r.dims,
                i.width = r.width, i.height = r.height, i.step = r.step,
                i.limit = r.limit, i.storagetype = r.storagetype,
                i.annotation_source = $source_rom
            """,
            rows=list(interps.values()),
            rom=rom,
            source_rom=source_model.source,
        )
        s.run(
            """
            UNWIND $rows AS r
            MERGE (m:Map {rom:$rom, addr:r.addr})
            SET m.dims = toInteger(r.dims), m.family = r.family, m.width = r.width,
                m.height = r.height, m.storagetype = r.storagetype,
                m.confidence = r.confidence, m.resolver_kinds = r.resolver_kinds,
                m.evidence = r.evidence, m.scale_evidence = r.scale_evidence,
                m.role = r.role,
                m.semantics = r.semantics, m.note = r.note, m.units = r.units,
                m.scale_expr = r.scale_expr, m.to_byte = r.to_byte,
                m.scale_conf = r.scale_conf, m.vmin = r.vmin, m.vmax = r.vmax,
                m.values_hash = r.values_hash,
                m.annotation_source = $source_rom
            """,
            rows=list(maps.values()),
            rom=rom,
            source_rom=source_model.source,
        )
        s.run(
            """
            UNWIND $rows AS r
            MERGE (x:Axis {rom:$rom, addr:r.addr})
            SET x.confidence = r.confidence, x.storagetype = r.storagetype,
                x.len = r.len, x.kind = r.kind, x.units = r.units,
                x.scale_expr = r.scale_expr, x.to_byte = r.to_byte,
                x.scale_conf = r.scale_conf, x.scale_evidence = r.scale_evidence,
                x.note = r.note, x.values = r.values,
                x.monotonic = r.monotonic,
                x.annotation_source = $source_rom
            """,
            rows=list(axes.values()),
            rom=rom,
            source_rom=source_model.source,
        )
        s.run(
            """
            UNWIND $rows AS r
            MATCH (w:Interp {rom:$rom, addr:r.wrapper}), (k:Interp {rom:$rom, addr:r.kernel})
            MERGE (w)-[:KERNEL]->(k)
            """,
            rows=[{"wrapper": w, "kernel": k} for w, k in sorted(kernels.items()) if w != k],
            rom=rom,
        )
        s.run(
            """
            UNWIND $rows AS r
            MERGE (a:Func {rom:$code_rom, addr:r.accessor})
            WITH a, r
            MATCH (m:Map {rom:$rom, addr:r.base})
            MERGE (a)-[x:ACCESSES {callsite:r.callsite, base:r.base}]->(m)
            SET x.r4 = r.r4, x.r5 = r.r5, x.r6 = r.r6, x.kind = r.kind,
                x.kind5 = r.kind5, x.kind6 = r.kind6, x.verdict = r.verdict
            """,
            rows=accesses,
            rom=rom,
            code_rom=code_rom,
        )
        s.run(
            """
            UNWIND $rows AS r
            MATCH (m:Map {rom:$rom, addr:r.base}), (w:Interp {rom:$rom, addr:r.wrapper})
            MERGE (m)-[:VIA]->(w)
            """,
            rows=[r for r in accesses if r["wrapper"]],
            rom=rom,
        )
        for reg_name, edge, key in (("r5", "AXIS_X", "axis_x"), ("r6", "AXIS_Y", "axis_y")):
            s.run(
                f"""
                UNWIND $rows AS r
                MATCH (m:Map {{rom:$rom, addr:r.base}}), (x:Axis {{rom:$rom, addr:r.{key}}})
                MERGE (m)-[e:{edge}]->(x)
                SET e.reg = '{reg_name}'
                """,
                rows=[r for r in accesses if r[key]],
                rom=rom,
            )

        counts = s.run(
            """
            MATCH (m:Map {rom:$rom}) WITH count(m) AS maps
            MATCH (x:Axis {rom:$rom}) WITH maps, count(x) AS axes
            MATCH (:Func {rom:$code_rom})-[a:ACCESSES]->(:Map {rom:$rom})
            WITH maps, axes, count(a) AS acc
            MATCH (:Map {rom:$rom})-[v:VIA]->(:Interp {rom:$rom})
            RETURN maps, axes, acc, count(v) AS via
            """,
            rom=rom,
            code_rom=code_rom,
        ).single()
        if counts is not None:
            print(
                f"Memgraph: {counts['maps']} :Map, {counts['axes']} :Axis, "
                f"{counts['acc']} :ACCESSES, {counts['via']} :VIA"
            )
        if orphan:
            print(
                f"WARNING: {orphan} accessors are absent from funcs.csv - the L0 export predates "
                f"Stage 0 definitions; re-export with RecoverFuncs.java + ExportGraph.java"
            )

        print("Maps by interpolation entry (Stage 2 catalog):")
        rows_out = s.run(
            """
            MATCH (m:Map {rom:$rom})-[:VIA]->(w:Interp {rom:$rom})
            RETURN w.addr AS wrapper, w.family AS family, w.width AS width,
                   w.height AS height, count(DISTINCT m) AS maps
            ORDER BY family, maps DESC
            """,
            rom=rom,
        )
        for r in rows_out:
            shape = f"{r['width']}x{r['height']}" if r["height"] else f"1D-{r['width']}"
            print(f"  {r['family']:<8} entry {r['wrapper']}  {shape:<7}  maps {r['maps']:>3}")


def main() -> None:
    raise SystemExit("This layer belongs to the kb compiler; use `uv run kb sync`.")


if __name__ == "__main__":
    main()
