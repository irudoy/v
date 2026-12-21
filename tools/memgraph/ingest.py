"""Complete reproducible ingestion of one ROM into Memgraph.

Node-owner order is fixed:
  load_graph.py -> load_xrefs.py -> load_maps.py -> load_code.py
  -> load_diagnostic_bindings.py -> audit

The code structure is the tracked L0 of the ROM's layout in l0/<layout>/.

Invocation:
  uv run python tools/memgraph/ingest.py JK08A
"""

from __future__ import annotations

import argparse
import csv
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

ROOT = Path(__file__).resolve().parents[2]
MEMGRAPH = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import rom_sources  # noqa: E402
from tools.memgraph import load_code, load_diagnostic_bindings, load_maps  # noqa: E402
from tools.memgraph.provenance import ProvenanceError, analyze_claims  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

EXPORT_HEADERS = {
    "funcs.csv": ["addr", "size", "is_thunk", "is_external"],
    "calls.csv": ["src", "dst"],
    "xrefs.csv": ["func_addr", "periph_addr", "kind"],
}
BOOL_VALUES = frozenset({"true", "false"})
XREF_KINDS = frozenset({"R", "W", "D", "L", "?"})
STABLE_PYTHON = ["uv", "run", "python"]


class IngestError(ProvenanceError):
    pass


def read_export(path: Path, expected: Sequence[str]) -> list[dict[str | None, Any]]:
    if not path.exists():
        raise IngestError(f"L0 input not found: {path}")
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != list(expected):
            raise IngestError(f"{path}: header {reader.fieldnames}; expected {expected}")
        return list(reader)


def export_error(path: Path, row_number: int, message: str) -> NoReturn:
    raise IngestError(f"{path}:{row_number}: {message}")


def check_export_addr(path: Path, row_number: int, column: str, value: object) -> None:
    if not isinstance(value, str) or not load_code.ADDR_RE.match(value):
        export_error(
            path,
            row_number,
            f"{column} is not eight lowercase hexadecimal digits: {value!r}",
        )


def _validate_funcs_export(rows: Sequence[Mapping[str | None, Any]], funcs_path: Path) -> set[str]:
    func_addrs: set[str] = set()
    for row_number, row in enumerate(rows, 2):
        if None in row or any(value is None for value in row.values()):
            export_error(funcs_path, row_number, "field count does not match the header")
        check_export_addr(funcs_path, row_number, "addr", row["addr"])
        if row["addr"] in func_addrs:
            export_error(funcs_path, row_number, f"duplicate addr {row['addr']}")
        func_addrs.add(row["addr"])
        if not str(row["size"]).isdecimal() or int(row["size"]) <= 0:
            export_error(
                funcs_path,
                row_number,
                f"size is not a positive decimal number: {row['size']!r}",
            )
        for column in ("is_thunk", "is_external"):
            if row[column] not in BOOL_VALUES:
                export_error(
                    funcs_path,
                    row_number,
                    f"{column} is outside {sorted(BOOL_VALUES)}: {row[column]!r}",
                )
    return func_addrs


def _validate_calls_export(
    rows: Sequence[Mapping[str | None, Any]], calls_path: Path, func_addrs: set[str]
) -> None:
    for row_number, row in enumerate(rows, 2):
        if None in row or any(value is None for value in row.values()):
            export_error(calls_path, row_number, "field count does not match the header")
        for column in ("src", "dst"):
            check_export_addr(calls_path, row_number, column, row[column])
            if row[column] not in func_addrs:
                export_error(
                    calls_path,
                    row_number,
                    f"{column}={row[column]} is absent from funcs.csv",
                )


def _validate_xrefs_export(
    rows: Sequence[Mapping[str | None, Any]], xrefs_path: Path, func_addrs: set[str]
) -> None:
    for row_number, row in enumerate(rows, 2):
        if None in row or any(value is None for value in row.values()):
            export_error(xrefs_path, row_number, "field count does not match the header")
        check_export_addr(xrefs_path, row_number, "func_addr", row["func_addr"])
        check_export_addr(xrefs_path, row_number, "periph_addr", row["periph_addr"])
        if row["func_addr"] not in func_addrs:
            export_error(
                xrefs_path,
                row_number,
                f"func_addr={row['func_addr']} is absent from funcs.csv",
            )
        if row["kind"] not in XREF_KINDS:
            export_error(
                xrefs_path,
                row_number,
                f"kind is outside {sorted(XREF_KINDS)}: {row['kind']!r}",
            )


def validate_exports(
    exported: Mapping[str, Sequence[Mapping[str | None, Any]]], l0_dir: Path
) -> set[str]:
    """Validate export values and foreign keys before the first loader runs."""
    func_addrs = _validate_funcs_export(exported["funcs.csv"], l0_dir / "funcs.csv")
    _validate_calls_export(exported["calls.csv"], l0_dir / "calls.csv", func_addrs)
    _validate_xrefs_export(exported["xrefs.csv"], l0_dir / "xrefs.csv", func_addrs)
    return func_addrs


def _materialize_str_rows(
    model: rom_sources.SourceModel, label: str, rows: Sequence[Mapping[str, str]]
) -> list[dict[str, str]]:
    return [
        {key: str(value) for key, value in row.items()}
        for row in rom_sources.materialize_rows(model, label, rows)
    ]


def read_code_sources(
    rom: str,
) -> tuple[
    rom_sources.SourceModel,
    dict[str, Path],
    list[dict[str, str]],
    list[dict[str, str]],
    list[dict[str, str]],
    list[dict[str, str]],
    list[dict[str, Any]],
]:
    model = rom_sources.resolve(rom)
    rom_sources.verify_image_binding(model)
    paths = rom_sources.definition_paths(model)
    funcs = _materialize_str_rows(
        model, "Func", load_code.read_rows(str(paths["Func"]), load_code.FUNC_FIELDS)
    )
    vars_ = _materialize_str_rows(
        model, "Reg", load_code.read_rows(str(paths["Reg"]), load_code.VAR_FIELDS)
    )
    maps = _materialize_str_rows(
        model, "Map", load_code.read_rows(str(paths["Map"]), load_code.MAP_FIELDS)
    )
    axes = _materialize_str_rows(
        model, "Axis", load_code.read_rows(str(paths["Axis"]), load_code.AXIS_FIELDS)
    )
    load_code.check_func_contracts(funcs, str(paths["Func"]))
    claims = load_code.source_claims(
        rom,
        [
            ("Func", funcs, str(paths["Func"])),
            ("Reg", vars_, str(paths["Reg"])),
            ("Map", maps, str(paths["Map"])),
            ("Axis", axes, str(paths["Axis"])),
        ],
    )
    return model, paths, funcs, vars_, maps, axes, claims


def preflight_maps(
    l0_dir: Path,
    rom: str,
    model: rom_sources.SourceModel,
    paths: Mapping[str, Path],
) -> tuple[Path, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    registry = paths["Interp"]
    reg = load_maps.read_registry(str(registry))
    rows, _ = load_maps.read_censuses(str(l0_dir), reg, str(registry))
    load_maps.check_dims(rows, {entry["wrapper"]: 2 if entry["height"] else 1 for entry in reg})
    maps, axes, _, _, accesses, _ = load_maps.build(rows)
    load_maps.apply_findings(str(paths["Map"]), maps, accesses, model)
    load_maps.apply_axis_facts(str(paths["Axis"]), axes, model)
    image = load_maps.romkit.load(rom)
    load_maps.characterize(image, maps, axes)
    return registry, maps, axes, accesses


def claim_inventory(  # noqa: PLR0913, PLR0917
    export_funcs: Sequence[Mapping[str | None, Any]],
    xrefs: Sequence[Mapping[str | None, Any]],
    funcs: Sequence[Mapping[str, str]],
    vars_: Sequence[Mapping[str, str]],
    maps: Mapping[str, Mapping[str, Any]],
    axes: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, dict[str, str]]]:
    inventory: dict[str, dict[str, dict[str, str]]] = {
        "Func": {str(row["addr"]): {"confidence": "", "contract_conf": ""} for row in export_funcs},
        "Reg": {str(row["periph_addr"]): {"confidence": ""} for row in xrefs},
        "Map": {
            addr: {
                "confidence": str(row.get("confidence", "")),
                "scale_conf": str(row.get("scale_conf", "")),
            }
            for addr, row in maps.items()
        },
        "Axis": {
            addr: {
                "confidence": str(row.get("confidence", "")),
                "scale_conf": str(row.get("scale_conf", "")),
            }
            for addr, row in axes.items()
        },
    }
    for row in funcs:
        if row["addr"] not in inventory["Func"]:
            raise IngestError(f"defs function {row['addr']} is absent from exported funcs.csv")
        inventory["Func"][row["addr"]].update(
            confidence=row["confidence"],
            contract_conf=row["contract_conf"],
        )
    for row in vars_:
        inventory["Reg"].setdefault(row["addr"], {})
        inventory["Reg"][row["addr"]]["confidence"] = row["confidence"]
    return inventory


def preflight(
    l0_dir: Path, rom: str, *, strict: bool = False
) -> tuple[Path, rom_sources.SourceModel, dict[str, Path]]:
    exported = {name: read_export(l0_dir / name, header) for name, header in EXPORT_HEADERS.items()}
    exported_func_addrs = validate_exports(exported, l0_dir)

    model, paths, funcs, vars_, _, _, claims = read_code_sources(rom)
    binding_rows = load_diagnostic_bindings.validate_rows(
        load_diagnostic_bindings.read_rows(paths["DiagnosticBinding"]),
        paths["DiagnosticBinding"],
    )
    binding_rows = load_diagnostic_bindings.materialize_rows(model, binding_rows)
    registry, maps, axes, accesses = preflight_maps(l0_dir, rom, model, paths)

    orphans = sorted(
        {row["accessor"] for row in accesses if row["accessor"] not in exported_func_addrs}
    )
    if orphans:
        raise IngestError(
            f"export predates RecoverFuncs: {len(orphans)} accessors without Func nodes: "
            f"{orphans[:10]}"
        )

    inventory = claim_inventory(
        exported["funcs.csv"], exported["xrefs.csv"], funcs, vars_, maps, axes
    )
    dependencies, gaps, levels, grounded = load_code.resolve_claim_dependencies(
        rom, claims, inventory
    )
    load_code.require_no_gaps(gaps)
    analysis = analyze_claims(levels, dependencies, grounded)
    code = {claim for claim, level in levels.items() if level in ("code", "silicon")}
    below = [claim for claim in code if analysis.effective[claim] != levels[claim]]
    ungrounded = [claim for claim in code if not analysis.grounded[claim]]
    if strict and (below or ungrounded):
        raise IngestError(
            f"strict provenance: below declared={len(below)}, without grounding={len(ungrounded)}"
        )
    print(
        f"Preflight {rom}: funcs={len(exported['funcs.csv'])}, "
        f"xrefs={len(exported['xrefs.csv'])}, maps={len(maps)}, axes={len(axes)}, "
        f"claims={len(levels)}, RESTS_ON={len(dependencies)}, "
        f"diagnostic_bindings={len(binding_rows)}"
    )
    print(f"  annotation source={model.source}, mode={model.kind}, value image={rom}")
    print(
        f"  code/silicon below declared={len(below)}, "
        f"without grounding={len(ungrounded)}, cyclic_SCC={len(analysis.cyclic_components)}"
    )
    return registry, model, paths


def commands(
    l0_dir: Path,
    rom: str,
    registry: Path,
    paths: Mapping[str, Path],
    *,
    strict: bool = False,
) -> list[list[str]]:
    python = sys.executable
    result = [
        [python, str(MEMGRAPH / "load_graph.py"), str(l0_dir), rom],
        [python, str(MEMGRAPH / "load_xrefs.py"), str(l0_dir), rom],
        [
            python,
            str(MEMGRAPH / "load_maps.py"),
            str(l0_dir),
            rom,
            str(registry),
            str(paths["Map"]),
            str(paths["Axis"]),
        ],
        [python, str(MEMGRAPH / "load_code.py"), rom],
        [python, str(MEMGRAPH / "load_diagnostic_bindings.py"), rom],
        [python, str(MEMGRAPH / "provenance_report.py"), "audit", rom],
    ]
    if strict:
        result[-1].append("--strict")
    return result


def display_command(command: Sequence[str]) -> list[str]:
    """Return a stable command that remains valid after the temporary uv environment is removed."""
    return [*STABLE_PYTHON, *command[1:]]


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(description=__doc__)
    out.add_argument("rom", nargs="?", default="JK08A")
    out.add_argument(
        "--l0-dir",
        type=Path,
        help="directory in the L0 format, such as a staged export; "
        "default: the tracked L0 of the ROM's layout, checked against its manifest",
    )
    out.add_argument(
        "--strict",
        action="store_true",
        help="treat an effective downgrade or missing grounding as an error",
    )
    out.add_argument(
        "--dry-run",
        action="store_true",
        help="run preflight and display commands without changing the graph",
    )
    return out


def main() -> int:
    args = parser().parse_args()
    if not args.dry_run:
        print(
            "Graph construction belongs to the kb compiler; use `uv run kb sync`.", file=sys.stderr
        )
        return 2
    try:
        if args.l0_dir:
            l0_dir = args.l0_dir.expanduser().resolve()
        else:
            l0_dir = rom_sources.l0_dir(args.rom)
            rom_sources.verify_l0(args.rom)
        registry, _model, paths = preflight(l0_dir, args.rom, strict=args.strict)
    except (OSError, ProvenanceError, ValueError) as error:
        sys.exit(str(error))

    steps = commands(l0_dir, args.rom, registry, paths, strict=args.strict)
    for number, command in enumerate(steps, 1):
        print(
            f"[{number}/{len(steps)}] {shlex.join(display_command(command))}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
