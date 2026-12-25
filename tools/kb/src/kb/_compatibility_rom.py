"""ROM-cohort input slicing, destinations, and legacy draining for `kb.compatibility`."""

from __future__ import annotations

import csv
import io
import json
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from kb import compatibility_state as state
from kb import repo

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import ModuleType


class _CompatGraph(Protocol):
    driver: object

    def run(self, query: str, **params: object) -> list[dict[str, object]]: ...
    def drain(self, match: str) -> int: ...


@runtime_checkable
class _SourceModel(Protocol):
    source: str


MODULES = (
    "tools/rom_sources.py",
    "tools/romcore/src/romcore/rom.py",
    "tools/memgraph/load_maps.py",
    "tools/memgraph/_load_maps_catalog.py",
    "tools/memgraph/load_code.py",
    "tools/memgraph/_load_code_sources.py",
    "tools/memgraph/load_diagnostic_bindings.py",
    "tools/memgraph/ingest_diagnostics.py",
    "tools/memgraph/_ingest_diagnostics_catalog.py",
    "tools/memgraph/_ingest_diagnostics_projection.py",
    "tools/memgraph/load_vendor.py",
    "tools/memgraph/provenance.py",
    "tools/diagnostics/catalog.py",
    "tools/kb/src/kb/ledger_projection.py",
    "tools/kb/src/kb/adapters/interp.py",
)
EXTERNAL = (
    repo.HOMOLOGY.as_posix(),
    "tools/memgraph/docker-compose.yml",
    "refs/vendor/catalog.csv",
    "refs/vendor/facts.csv",
)
FRAMEWORK = (
    "tools/kb/src/kb/compatibility.py",
    "tools/kb/src/kb/_compatibility_rom.py",
    "tools/kb/src/kb/compatibility_state.py",
    "tools/memgraph/docker-compose.yml",
)
CORPUS_CODE = (
    "tools/memgraph/ingest_diagnostics.py",
    "tools/memgraph/_ingest_diagnostics_catalog.py",
    "tools/memgraph/_ingest_diagnostics_projection.py",
    "tools/diagnostics/catalog.py",
)
EXTERNAL_CODE = ("tools/memgraph/load_vendor.py",)
ROM_CODE = (
    *(path for path in MODULES if path not in (*CORPUS_CODE, *EXTERNAL_CODE)),
    "tools/kb/src/kb/l0.py",
    "tools/kb/src/kb/_l0_core.py",
    "tools/kb/src/kb/_l0_check.py",
    "tools/kb/src/kb/repo.py",
)
ROM_LABELS = ("DiagnosticBinding", "Map", "Axis", "Interp", "Reg", "Func")
LEGACY_SINGLE_INDEXES = (
    ("Func", ("addr",)),
    ("Reg", ("addr",)),
    ("Map", ("addr",)),
    ("Axis", ("addr",)),
    ("Interp", ("addr",)),
)


def _asdict_checked(value: object) -> dict[str, Any]:
    if not is_dataclass(value) or isinstance(value, type):
        raise repo.KbError(f"expected dataclass instance, got {type(value).__name__}", code=6)
    return asdict(value)


def _callable_attr(module: ModuleType, name: str) -> Callable[..., object]:
    attr = getattr(module, name)
    if not callable(attr):
        raise repo.KbError(f"{module.__name__}.{name} is not callable", code=6)
    return attr


def _str_sequence_attr(module: ModuleType, name: str) -> tuple[str, ...]:
    attr = getattr(module, name)
    if not isinstance(attr, list | tuple) or not all(isinstance(v, str) for v in attr):
        raise repo.KbError(f"{module.__name__}.{name} is not a sequence of strings", code=6)
    return tuple(v for v in attr if isinstance(v, str))


def producer_files(root: Path, code: tuple[str, ...]) -> list[tuple[str, Path]]:
    return [(f"producer:{name}", root / name) for name in FRAMEWORK + code]


def group_inputs(
    files: state.InputFilesSource, values: state.InputValuesSource, code: tuple[str, ...]
) -> state.Inputs:
    return state.Inputs(files, values, tuple(f"producer:{name}" for name in FRAMEWORK + code))


def _rom_catalog_slice(source: Path, needed: set[str], destination: Path) -> Path:
    """Write only catalog rows for `needed` ROMs so unrelated rows do not invalidate a cohort."""
    try:
        text = source.read_text(encoding="utf-8")
    except OSError:
        return source
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None or "rom" not in header:
        return source
    rom_index = header.index("rom")
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(header)
    for row in reader:
        if len(row) > rom_index and row[rom_index] in needed:
            writer.writerow(row)
    destination.write_text(output.getvalue(), encoding="utf-8")
    return destination


def _rom_homology_slice(
    source: Path,
    rom: str,
    destination: Path,
    families: Mapping[str, Any] | None = None,
) -> Path:
    """Write only the exact-code inheritance entry for `rom` to isolate cohorts."""
    if families is None:
        try:
            doc = tomllib.loads(source.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return source
        raw_families = doc.get("family")
        if not isinstance(raw_families, dict):
            return source
        families = raw_families
    lines: list[str] = []
    for name, row in families.items():
        if not isinstance(row, dict):
            continue
        if row.get("kind") != "exact-code" or not row.get("same_address_inheritance"):
            continue
        canonical = row.get("canonical")
        members = row.get("members")
        if not isinstance(members, list) or rom not in members or rom == canonical:
            continue
        lines.extend(
            [
                f"[family.{name}]",
                'kind = "exact-code"',
                f"members = {json.dumps([canonical, rom])}",
                f"canonical = {json.dumps(canonical)}",
                "same_address_inheritance = true",
                f"exact_ranges = {json.dumps(row.get('exact_ranges', []))}",
                f"evidence = {json.dumps(row.get('evidence', ''))}",
                "",
            ]
        )
        break
    destination.write_text("\n".join(lines), encoding="utf-8")
    return destination


@dataclass(frozen=True)
class _RomInputSpec:
    root: Path
    builders: Mapping[str, ModuleType]
    rom: str
    layout: repo.Layout
    source: _SourceModel
    declared: Mapping[str, Path]
    paths: Mapping[str, Path]
    census: Mapping[str, object] | None
    registry: Path | None
    corpus_digest: str
    original_paths: Mapping[str, Path]
    catalog_path: Path | None = None
    homology_path: Path | None = None
    code_rom: str | None = None
    load_maps: bool | None = None


def _base_rom_files(
    spec: _RomInputSpec,
    code_rom: str,
    catalog: Mapping[str, repo.Image],
    *,
    load_maps: bool,
    image_roms: Sequence[str],
) -> list[tuple[str, Path]]:
    root = spec.root
    has_func = spec.original_paths["Func"].exists()
    has_bindings = spec.original_paths["DiagnosticBinding"].exists()
    files = producer_files(root, ROM_CODE)
    files.append((repo.HOMOLOGY.as_posix(), spec.homology_path or (root / repo.HOMOLOGY)))
    files.append((repo.CATALOG.as_posix(), spec.catalog_path or (root / repo.CATALOG)))
    outdir = root / repo.L0 / spec.layout.id
    if spec.rom == code_rom:
        if load_maps or has_func or has_bindings:
            files.append((f"l0:{spec.layout.id}/funcs.csv", outdir / "funcs.csv"))
        if has_func or has_bindings:
            files.append((f"l0:{spec.layout.id}/xrefs.csv", outdir / "xrefs.csv"))
    files.extend(
        (f"catalog:{label}", spec.paths[label])
        for label in ("Func", "Reg", "Map", "Axis", "DiagnosticBinding")
    )
    if load_maps and spec.registry is not None:
        files.append(("interpolation", spec.registry))
    for image in image_roms:
        files.append((f"image:{image}", catalog[image].path))
    return files


def _rom_inputs_from_spec(spec: _RomInputSpec) -> state.Inputs:
    root = spec.root
    code_rom = spec.code_rom or spec.rom
    has_func = spec.original_paths["Func"].exists()
    has_bindings = spec.original_paths["DiagnosticBinding"].exists()
    if spec.load_maps is None:
        load_maps = bool(spec.census) and (spec.rom == code_rom or has_func or has_bindings)
    else:
        load_maps = bool(spec.load_maps)
    needs_binding = load_maps or has_func or has_bindings
    catalog = repo.images(root)
    image_roms = sorted({spec.rom, spec.source.source}) if needs_binding else []
    files = _base_rom_files(spec, code_rom, catalog, load_maps=load_maps, image_roms=image_roms)
    outdir = root / repo.L0 / spec.layout.id
    maps_mod = spec.builders["maps"]
    census_path_fn = _callable_attr(maps_mod, "census_path")
    read_registry_fn = _callable_attr(maps_mod, "read_registry")

    def current_files() -> list[tuple[str, Path]]:
        found = list(files)
        if load_maps and spec.registry is not None:
            selected = set(outdir.glob("accessors.*.csv"))
            raw_entries = read_registry_fn(spec.registry)
            if isinstance(raw_entries, Iterable):
                for entry in raw_entries:
                    if isinstance(entry, Mapping):
                        cpath = census_path_fn(outdir, entry["kernel"])
                        if isinstance(cpath, str | Path):
                            selected.add(Path(cpath))
            found.extend(
                (f"census:{spec.layout.id}/{path.name}", path) for path in sorted(selected)
            )
        return found

    def values() -> dict[str, object]:
        return {
            "rom": spec.rom,
            "code_rom": code_rom,
            "layout": spec.layout.id,
            "source": _asdict_checked(spec.source),
            "census": spec.census if load_maps else None,
            "load_maps": load_maps,
            "catalogs": {
                label: path.relative_to(root).as_posix() for label, path in spec.declared.items()
            },
            "image_paths": {
                image: catalog[image].path.relative_to(root).as_posix() for image in image_roms
            },
            "presence": {label: path.exists() for label, path in spec.original_paths.items()},
            "diagnostic_corpus": spec.corpus_digest,
        }

    return group_inputs(current_files, values, ROM_CODE)


def rom_inputs(  # noqa: PLR0913, PLR0917
    root: Path,
    builders: Mapping[str, ModuleType],
    rom: str,
    layout: repo.Layout,
    source: _SourceModel,
    declared: Mapping[str, Path],
    paths: Mapping[str, Path],
    census: Mapping[str, object] | None,
    registry: Path | None,
    corpus_digest: str,
    original_paths: Mapping[str, Path],
    *,
    catalog_path: Path | None = None,
    homology_path: Path | None = None,
    code_rom: str | None = None,
    load_maps: bool | None = None,
) -> state.Inputs:
    """Bind physical L0/images and logical, current-model catalog views."""
    return _rom_inputs_from_spec(
        _RomInputSpec(
            root=root,
            builders=builders,
            rom=rom,
            layout=layout,
            source=source,
            declared=declared,
            paths=paths,
            census=census,
            registry=registry,
            corpus_digest=corpus_digest,
            original_paths=original_paths,
            catalog_path=catalog_path,
            homology_path=homology_path,
            code_rom=code_rom,
            load_maps=load_maps,
        )
    )


def rom_destinations(captured: state.Captured) -> dict[str, str | Path]:
    values = json.loads(captured.arguments)
    found: dict[str, str | Path] = {
        name: name for name in (repo.HOMOLOGY.as_posix(), repo.CATALOG.as_posix())
    }
    for name, _data in captured.files:
        if name.startswith("l0:"):
            found[name] = repo.L0 / name.removeprefix("l0:")
        elif name.startswith("census:"):
            found[name] = repo.L0 / name.removeprefix("census:")
        elif name.startswith("catalog:"):
            found[name] = values["catalogs"][name.removeprefix("catalog:")]
        elif name.startswith("image:"):
            found[name] = values["image_paths"][name.removeprefix("image:")]
        elif name == "interpolation":
            found[name] = values["census"]["interp"]
    return found


def _listed(item: object) -> list[Any]:
    if item is None:
        return []
    return item if isinstance(item, list) else [item]


def drain_legacy_code_layer(graph: _CompatGraph, completed: state.Completed) -> bool:
    """Drain legacy :Func/:Reg/:CALLS/:USES state and single-property indexes on VERSION bump."""
    stale_version = any(
        row.get("kind") == "rom" and row.get("version") != state.VERSION
        for row in completed.records.values()
    )
    drained = False
    if stale_version or graph.run("MATCH ()-[r:CALLS|USES]->() RETURN 1 LIMIT 1"):
        for key in list(completed.roms()):
            completed.invalidate(key)
        graph.drain("MATCH (n:Func)")
        graph.drain("MATCH (n:Reg)")
        drained = True
    indexes = {
        (row.get("label"), tuple(_listed(row.get("property"))))
        for row in graph.run("SHOW INDEX INFO")
        if row.get("label")
    }
    for label, props in LEGACY_SINGLE_INDEXES:
        if (label, props) in indexes:
            graph.run(f"DROP INDEX ON :{label}({', '.join(props)})")
    return drained


def clear_rom(graph: _CompatGraph, rom: str) -> None:
    """Remove only this cohort's outputs, including absent optional stages."""
    for label in ROM_LABELS:
        graph.run(f"MATCH (n:{label} {{rom:$rom}}) DETACH DELETE n", rom=rom)
    graph.run("MATCH (r:Rom {id:$rom})-[e:ANNOTATIONS_FROM|CODE_FROM]->() DELETE e", rom=rom)
    graph.run(
        "MATCH (r:Rom {id:$rom}) REMOVE r.annotation_source, r.source_kind, "
        "r.source_evidence, r.target_sha256, r.source_sha256, r.source_ranges, "
        "r.code_rom",
        rom=rom,
    )


def _link_code_rom(graph: _CompatGraph, rom: str, code_rom: str, layout_id: str) -> None:
    graph.run(
        "MERGE (r:Rom {id:$rom}) MERGE (c:Rom {id:$code_rom}) "
        "MERGE (r)-[e:CODE_FROM]->(c) SET e.layout = $layout, r.code_rom = $code_rom",
        rom=rom,
        code_rom=code_rom,
        layout=layout_id,
    )


def existing_roms(graph: _CompatGraph) -> set[str]:
    parts = [f"MATCH (n:{label}) RETURN DISTINCT n.rom AS rom" for label in ROM_LABELS]
    parts.append(
        "MATCH (r:Rom) WHERE r.code_rom IS NOT NULL OR r.annotation_source IS NOT NULL "
        "OR (r)-[:CODE_FROM|ANNOTATIONS_FROM]->() RETURN DISTINCT r.id AS rom"
    )
    found: set[str] = set()
    for row in graph.run(" UNION ".join(parts)):
        rom = row.get("rom")
        if isinstance(rom, str):
            found.add(rom)
    return found
