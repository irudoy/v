"""Canonical-ROM map ledger projected from the graph catalog.

The graph is a reproducible projection of tracked sources and exact image
measurements. load_maps.py stores maps, interpolation wrappers, axes, and
accessors from resolver censuses and the reviewed source layer. The ledger is a
readable projection of this catalog: a reviewable reverse-engineering worklist
visible in diffs. Do not edit it directly. Geometry and findings live in the
canonical source resolved by rom-images/homology.toml; this script only renders
the graph.

Open work consists of candidate rows with empty semantics. There is no separate
status column because it would merely render confidence, role, and semantics,
duplicating adjacent facts and creating another source of divergence.

The vals column is the cell range measured from the exact image. It
partitions open work: an all-zero or all-0xFF table requires different analysis
from a populated surface.

Usage: uv run python tools/maps/build_tracker.py \
          [<rom>|all|--all] [<output.csv>]
"""

from __future__ import annotations

import csv
import os
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from kb import reader

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence


class _GraphSession(Protocol):
    def run(self, query: str, **params: Any) -> Iterable[Any]: ...  # noqa: ANN401


ROOT_PATH = Path(__file__).resolve().parents[2]
ROOT = str(ROOT_PATH)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from tools import diagnostic_context, projection_check, rom_sources  # noqa: E402
from tools.mapkit import definition_targets  # noqa: E402

FIELDS = [
    "table",
    "family",
    "via",
    "kernel",
    "dim",
    "storagetype",
    "vals",
    "scaling",
    "axis_x",
    "axis_y",
    "accessors",
    "sites",
    "confidence",
    "role",
    "semantics",
    "diag_priority",
    "diagnostic_context",
    "note",
]

# Resolved work appears first and open work last. Sort tables by confidence and
# semantic presence, then non-tunable bases such as comparator thresholds and
# calibration-disabled branches.
LEVEL_ORDER = {"silicon": 0, "code": 1, "candidate": 2, "pattern": 3}
ROLE_ORDER = {"table": 0, "threshold": 1, "dead": 2}

QUERY = """
MATCH (m:Map {rom:$rom})
OPTIONAL MATCH (m)-[:VIA]->(w:Interp {rom:$rom})
OPTIONAL MATCH (w)-[:KERNEL]->(k:Interp {rom:$rom})
OPTIONAL MATCH (m)-[:AXIS_X]->(ax:Axis {rom:$rom})
OPTIONAL MATCH (m)-[:AXIS_Y]->(ay:Axis {rom:$rom})
OPTIONAL MATCH (f:Func)-[a:ACCESSES]->(m)
RETURN m.addr AS table, m.family AS family, m.width AS width, m.height AS height,
       m.storagetype AS storagetype, m.confidence AS confidence, m.role AS role,
       m.semantics AS semantics, m.note AS note, m.vmin AS vmin, m.vmax AS vmax,
       m.units AS units, m.scale_expr AS scale_expr, m.scale_conf AS scale_conf,
       collect(DISTINCT w.addr) AS via, collect(DISTINCT k.addr) AS kernel,
       collect(DISTINCT ax.addr) AS axis_x, collect(DISTINCT ay.addr) AS axis_y,
       collect(DISTINCT f.addr) AS accessors, count(DISTINCT a) AS sites
"""


def shape(width: int | None, height: int | None) -> str:
    """Format a 2D grid or a 1D axis-point count."""
    if width is None:
        return ""
    return f"{width}x{height}" if height is not None and height != 0 else f"1D-{width}"


def scaling(r: Mapping[str, object]) -> str:
    """Format scaling on one line using its own confidence, not map confidence."""
    scale_expr = str(r["scale_expr"] or "")
    if not scale_expr or scale_expr.strip() == "x":
        return ""
    scale_conf = r["scale_conf"]
    return f"{scale_expr} {r['units']}" + (f" [{scale_conf}]" if scale_conf else "")


def _sorted_strings(value: object) -> str:
    if isinstance(value, (list, tuple, set, frozenset)):
        return ";".join(sorted(str(item) for item in value))
    return ""


def project(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for r in rows:
        priority, context = diagnostic_context.summarize(r.get("diagnostic_bindings", []))
        out.append(
            {
                "table": str(r["table"]),
                "family": str(r["family"]),
                "via": _sorted_strings(r["via"]),
                "kernel": _sorted_strings(r["kernel"]),
                "dim": shape(r["width"], r["height"]),
                "storagetype": str(r["storagetype"] or ""),
                "vals": f"{r['vmin']}..{r['vmax']}",
                "scaling": scaling(r),
                "axis_x": _sorted_strings(r["axis_x"]),
                "axis_y": _sorted_strings(r["axis_y"]),
                "accessors": _sorted_strings(r["accessors"]),
                "sites": str(r["sites"]),
                "confidence": str(r["confidence"]),
                "role": str(r["role"]),
                "semantics": str(r["semantics"]),
                "diag_priority": str(priority) if priority else "",
                "diagnostic_context": "; ".join(context),
                "note": str(r["note"]),
            }
        )
    out.sort(
        key=lambda r: (
            ROLE_ORDER.get(r["role"], 9),
            LEVEL_ORDER.get(r["confidence"], 9),
            -int(r["diag_priority"] or 0),
            r["semantics"] == "",
            r["family"],
            r["dim"],
            r["table"],
        )
    )
    return out


def report(out: Sequence[Mapping[str, str]], tracker: Path | str) -> None:
    tally: dict[str, int] = {}
    for r in out:
        tally[r["confidence"]] = tally.get(r["confidence"], 0) + 1
    fam: dict[str, int] = {}
    role: dict[str, int] = {}
    for r in out:
        fam[r["family"]] = fam.get(r["family"], 0) + 1
        role[r["role"]] = role.get(r["role"], 0) + 1
    print(f"{os.path.relpath(tracker)}: {len(out)} maps")
    print("  confidence: " + ", ".join(f"{k}={tally[k]}" for k in LEVEL_ORDER if k in tally))
    print("  roles: " + ", ".join(f"{k}={role[k]}" for k in ROLE_ORDER if k in role))
    print("  families: " + ", ".join(f"{k}={fam[k]}" for k in sorted(fam)))
    named = sum(1 for r in out if r["semantics"])
    empty = [r for r in out if not r["via"] and not r["accessors"]]
    print(f"  with semantics: {named}/{len(out)}")
    diagnostic = sum(1 for r in out if r["diagnostic_context"])
    print(f"  with static diagnostic context: {diagnostic}/{len(out)}")
    print(
        f"  open (candidate without semantics): "
        f"{sum(1 for r in out if r['confidence'] == 'candidate' and not r['semantics'])}"
    )
    if empty:
        print(
            f"WARNING: {len(empty)} maps have no wrapper or accessor; retained roles and reasons:"
        )
        for row in sorted(empty, key=lambda row: row["table"]):
            reason = " ".join((row["note"] or "Review required: no reason recorded.").split())
            print(f"  {row['table']}: role={row['role']}, confidence={row['confidence']}; {reason}")


def emit_tracker(
    rom: str,
    tracker: Path | str | None = None,
    display_tracker: Path | str | None = None,
    *,
    graph: _GraphSession | None = None,
) -> None:
    """Generate one canonical map ledger."""
    try:
        source_model = rom_sources.resolve(rom)
        rom_sources.verify_image_binding(source_model)
    except ValueError as error:
        sys.exit(str(error))
    if tracker is None and source_model.inherited:
        sys.exit(
            f"{rom} inherits annotations from {source_model.source}; "
            "its ledger is not stored in defs, so specify a temporary output.csv"
        )
    tracker_path = (
        ROOT_PATH / "defs" / "registries" / f"{rom}.maps.csv" if tracker is None else Path(tracker)
    )

    with reader.session() if graph is None else nullcontext(graph) as s:
        rows = [r.data() for r in s.run(QUERY, rom=rom)]
        bindings = diagnostic_context.map_bindings(s, rom)
    if not rows:
        sys.exit(f"no maps for rom={rom} in graph; tools/memgraph/load_maps.py builds the layer")
    for row in rows:
        row["diagnostic_bindings"] = bindings.get(row["table"], [])

    out = project(rows)
    with tracker_path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(out)
    report(out, display_tracker or tracker_path)


def emit_all(
    output_dir: Path | str | None = None,
    *,
    check: bool = False,
    graph: _GraphSession | None = None,
) -> None:
    """Generate all canonical ledgers without partial output on render failure."""
    if check and graph is None:
        with reader.session() as transaction:
            emit_all(output_dir, check=True, graph=transaction)
        return
    out_path = Path(output_dir) if output_dir is not None else ROOT_PATH / "defs" / "registries"
    sources = definition_targets.registered_sources()
    with tempfile.TemporaryDirectory(
        prefix=".build-tracker-", dir=None if check else str(out_path)
    ) as stage_dir:
        stage_root = Path(stage_dir)
        staged: list[tuple[Path, Path]] = []
        for rom in sources:
            final_path = out_path / f"{rom}.maps.csv"
            stage_path = stage_root / f"{rom}.maps.csv"
            emit_tracker(
                rom,
                tracker=stage_path,
                display_tracker=final_path,
                **({"graph": graph} if graph is not None else {}),
            )
            staged.append((stage_path, final_path))
        if check:
            projection_check.compare(
                {path.name: path.read_bytes() for path, _ in staged},
                str(out_path),
                ("*.maps.csv",),
                regenerate="make defs-generate",
            )
        else:
            for staged_path, final_path in staged:
                staged_path.replace(final_path)


def main(argv: Sequence[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    check = "--check" in args
    if check:
        if args.count("--check") != 1:
            sys.exit("--check must appear once")
        args.remove("--check")
    if not args:
        args = ["all"]
    if args[0].lower() in {"all", "--all"}:
        if len(args) != 1:
            sys.exit("all mode does not accept an explicit output path")
        if check:
            try:
                emit_all(check=True)
            except (OSError, ValueError) as error:
                sys.exit(str(error))
            print("status=PASS; every canonical map ledger matches its rendering")
        else:
            emit_all()
        return
    if check:
        sys.exit("--check requires all canonical sources and no explicit output path")
    if len(args) > 2:
        sys.exit("usage: build_tracker.py [<rom>|all|--all] [<output.csv>]")
    emit_tracker(*args)


if __name__ == "__main__":
    main()
