"""Fingerprint-bound compatibility layers for the existing graph consumers.

The tracked layer algorithms share the primary compiler's driver and lock.
Owned CSV views are rendered from the model into a private temporary directory;
stale generated files in the working tree cannot supply graph facts.
"""

import csv
import io
import json
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager, redirect_stdout
from dataclasses import asdict
from pathlib import Path

from kb import compatibility_state as state
from kb import repo

MODULES = (
    "tools/rom_sources.py",
    "tools/mapkit/rom.py",
    "tools/memgraph/load_maps.py",
    "tools/memgraph/load_code.py",
    "tools/memgraph/load_diagnostic_bindings.py",
    "tools/memgraph/ingest_diagnostics.py",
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
    "tools/kb/src/kb/compatibility_state.py",
    "tools/memgraph/docker-compose.yml",
)
CORPUS_CODE = ("tools/memgraph/ingest_diagnostics.py", "tools/diagnostics/catalog.py")
EXTERNAL_CODE = ("tools/memgraph/load_vendor.py",)
ROM_CODE = tuple(path for path in MODULES if path not in CORPUS_CODE + EXTERNAL_CODE) + (
    "tools/kb/src/kb/l0.py",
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


def inputs(root=repo.ROOT):
    """Every retained layer's code and source file, excluding owned CSV views."""
    found = set(MODULES) | set(EXTERNAL)
    owned = {
        f"defs/registries/JK08A.{kind}.csv"
        for kind in ("funcs", "vars", "findings", "axes", "diagnostic-bindings")
    }
    for kind in ("funcs", "vars", "findings", "axes", "diagnostic-bindings"):
        found.update(
            path.relative_to(root).as_posix()
            for path in (root / "defs" / "registries").glob(f"*.{kind}.csv")
            if path.relative_to(root).as_posix() not in owned
        )
    directory = root / "refs/diagnostics"
    found.update(
        path.relative_to(root).as_posix()
        for path in directory.rglob("*")
        if path.is_file() and path.suffix in (".toml", ".csv", ".jsonl")
    )
    return sorted(found)


def modules(root=repo.ROOT):
    """Import the repository-contained builders without opening a connection."""
    sys.path.insert(0, str(root / "tools"))
    import rom_sources
    from memgraph import (
        ingest_diagnostics,
        load_code,
        load_diagnostic_bindings,
        load_maps,
        load_vendor,
    )

    return dict(
        diagnostics=ingest_diagnostics,
        code=load_code,
        bindings=load_diagnostic_bindings,
        maps=load_maps,
        vendor=load_vendor,
        sources=rom_sources,
    )


@contextmanager
def views(model, root=repo.ROOT):
    """Paths of exact current-model views, never a second durable authority."""
    from kb import ledger_projection
    from kb.adapters import interp

    rendered = ledger_projection.render(model)
    rendered.update(interp.render_registries(model))
    cache = root / repo.STATE / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="graph-views-", dir=cache) as temporary:
        found = {}
        for name, text in rendered.items():
            path = Path(temporary) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            found[name] = path
        yield found


def selected_path(paths, path, root):
    return paths.get(path.relative_to(root).as_posix(), path)


def empty_views(paths, code):
    """Represent an absent manual catalog as no rows, without inferred claims."""
    headers = {"Map": code.MAP_FIELDS, "Axis": code.AXIS_FIELDS}
    for label, fields in headers.items():
        path = paths[label]
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(",".join(fields) + "\n", encoding="utf-8")


def producer_files(root, code):
    return [(f"producer:{name}", root / name) for name in FRAMEWORK + code]


def group_inputs(files, values, code):
    return state.Inputs(files, values, tuple(f"producer:{name}" for name in FRAMEWORK + code))


def corpus_inputs(root):
    def files():
        found = producer_files(root, CORPUS_CODE)
        directory = root / "refs/diagnostics"
        found.extend(
            (f"corpus:{path.relative_to(directory).as_posix()}", path)
            for path in sorted(directory.rglob("*"))
            if path.is_file() and path.suffix in (".toml", ".csv", ".jsonl")
        )
        return found

    return group_inputs(files, {"scope": "diagnostic corpus"}, CORPUS_CODE)


def external_inputs(root):
    files = producer_files(root, EXTERNAL_CODE)
    files.extend(
        (name, root / name) for name in ("refs/vendor/catalog.csv", "refs/vendor/facts.csv")
    )
    return group_inputs(tuple(files), {"family": "HR"}, EXTERNAL_CODE)


def _rom_catalog_slice(source, needed, destination):
    """Write only the catalog rows for `needed` ROMs so unrelated rows do not invalidate a cohort."""
    try:
        text = source.read_text(encoding="utf-8")
    except OSError:
        return source
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header or "rom" not in header:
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


def _rom_homology_slice(source, rom, destination, families=None):
    """Write only the exact-code inheritance entry for `rom` so unrelated families do not invalidate a cohort."""
    if families is None:
        try:
            doc = tomllib.loads(source.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return source
        families = doc.get("family")
        if not isinstance(families, dict):
            return source
    lines = []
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


def rom_inputs(
    root,
    builders,
    rom,
    layout,
    source,
    declared,
    paths,
    census,
    registry,
    corpus_digest,
    original_paths,
    catalog_path=None,
    homology_path=None,
    code_rom=None,
    load_maps=None,
):
    """Bind physical L0/images and logical, current-model catalog views."""
    code_rom = code_rom or rom
    has_func = original_paths["Func"].exists()
    has_bindings = original_paths["DiagnosticBinding"].exists()
    if load_maps is None:
        load_maps = bool(census) and (rom == code_rom or has_func or has_bindings)
    else:
        load_maps = bool(load_maps)
    needs_binding = load_maps or has_func or has_bindings
    files = producer_files(root, ROM_CODE)
    files.append((repo.HOMOLOGY.as_posix(), homology_path or (root / repo.HOMOLOGY)))
    files.append((repo.CATALOG.as_posix(), catalog_path or (root / repo.CATALOG)))
    outdir = root / repo.L0 / layout.id
    if rom == code_rom:
        if load_maps or has_func or has_bindings:
            files.append((f"l0:{layout.id}/funcs.csv", outdir / "funcs.csv"))
        if has_func or has_bindings:
            files.append((f"l0:{layout.id}/xrefs.csv", outdir / "xrefs.csv"))
    files.extend(
        (f"catalog:{label}", paths[label])
        for label in ("Func", "Reg", "Map", "Axis", "DiagnosticBinding")
    )
    if load_maps:
        files.append(("interpolation", registry))
    catalog = repo.images(root)
    image_roms = sorted({rom, source.source}) if needs_binding else ()
    for image in image_roms:
        files.append((f"image:{image}", catalog[image].path))

    def current_files():
        found = list(files)
        if load_maps:
            # The builder also refuses extra census filenames. Bind and capture
            # their complete inventory, rather than selecting only declared cores.
            selected = set(outdir.glob("accessors.*.csv"))
            selected.update(
                Path(builders["maps"].census_path(outdir, entry["kernel"]))
                for entry in builders["maps"].read_registry(registry)
            )
            found.extend((f"census:{layout.id}/{path.name}", path) for path in sorted(selected))
        return found

    def values():
        return dict(
            rom=rom,
            code_rom=code_rom,
            layout=layout.id,
            source=asdict(source),
            census=census if load_maps else None,
            load_maps=load_maps,
            catalogs={label: path.relative_to(root).as_posix() for label, path in declared.items()},
            image_paths={
                image: catalog[image].path.relative_to(root).as_posix() for image in image_roms
            },
            presence={label: path.exists() for label, path in original_paths.items()},
            diagnostic_corpus=corpus_digest,
        )

    return group_inputs(current_files, values, ROM_CODE)


def rom_destinations(captured):
    values = json.loads(captured.arguments)
    found = {name: name for name in (repo.HOMOLOGY.as_posix(), repo.CATALOG.as_posix())}
    for name, data in captured.files:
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


def _listed(item):
    if item is None:
        return []
    return item if isinstance(item, list) else [item]


def drain_legacy_code_layer(graph, completed):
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


def clear_rom(graph, rom):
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


def _link_code_rom(graph, rom, code_rom, layout_id):
    graph.run(
        "MERGE (r:Rom {id:$rom}) MERGE (c:Rom {id:$code_rom}) "
        "MERGE (r)-[e:CODE_FROM]->(c) SET e.layout = $layout, r.code_rom = $code_rom",
        rom=rom,
        code_rom=code_rom,
        layout=layout_id,
    )


def existing_roms(graph):
    parts = [f"MATCH (n:{label}) RETURN DISTINCT n.rom AS rom" for label in ROM_LABELS]
    parts.append(
        "MATCH (r:Rom) WHERE r.code_rom IS NOT NULL OR r.annotation_source IS NOT NULL "
        "OR (r)-[:CODE_FROM|ANNOTATIONS_FROM]->() RETURN DISTINCT r.id AS rom"
    )
    return {row["rom"] for row in graph.run(" UNION ".join(parts)) if row["rom"] is not None}


def load(graph, model, root=repo.ROOT, log=print, progress=None):
    """Reuse complete exact-input cohorts before publishing overall Meta."""
    advance = progress or (lambda stage: None)
    advance("compatibility inputs")
    builders = modules(root)
    completed = state.Completed(graph, log)
    drain_legacy_code_layer(graph, completed)
    summary = {}

    def run(name, function, *args, **kwargs):
        started = time.monotonic()
        advance(name)
        state.progress(log, f"graph layer: {name} loading")
        with redirect_stdout(io.StringIO()):
            result = function(graph.driver, *args, **kwargs)
        summary[name] = (result or {}, time.monotonic() - started, {})
        advance(f"{name} complete")
        state.progress(log, f"graph layer: {name} complete ({summary[name][1]:.1f} s)")

    # Even a missing corpus checkpoint with unchanged bytes requires rebuilding
    # the corpus. Its builder deletes every ROM's DiagnosticBinding nodes.
    corpus = corpus_inputs(root)

    def build_corpus(captured):
        destinations = {
            name: Path("refs/diagnostics") / name.removeprefix("corpus:")
            for name, data in captured.files
            if name.startswith("corpus:")
        }
        with captured.tree(root, destinations) as frozen:
            run("diagnostic corpus", builders["diagnostics"].load, frozen / "refs/diagnostics")

    advance("diagnostic corpus")
    completed.run(
        "diagnostic corpus", corpus, build_corpus, kind="corpus", invalidates=completed.roms()
    )
    corpus_digest = corpus.digest()
    cache = root / repo.STATE / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    with (
        views(model, root) as projected,
        tempfile.TemporaryDirectory(prefix="graph-catalog-", dir=cache) as catalog_dir,
    ):
        sources = builders["sources"]
        try:
            homology_doc = tomllib.loads((root / repo.HOMOLOGY).read_text(encoding="utf-8"))
            homology_families = homology_doc.get("family")
            if not isinstance(homology_families, dict):
                homology_families = None
        except (OSError, tomllib.TOMLDecodeError):
            homology_families = None
        source_registry = (
            sources.read_registry(root / repo.HOMOLOGY, root / repo.CATALOG)
            if hasattr(sources, "read_registry")
            else None
        )
        wanted = {
            f"rom:{rom}"
            for layout in model.layouts.values()
            if repo.has_l0(layout)
            for rom in layout.images
        }
        retired = existing_roms(graph) - {key.removeprefix("rom:") for key in wanted}
        for key in completed.roms():
            if key not in wanted:
                rom = completed.records[key]["rom"]
                completed.invalidate(key)
                retired.add(rom)
        for rom in sorted(retired):
            clear_rom(graph, rom)
        for layout in model.layouts.values():
            if not repo.has_l0(layout):
                continue
            code_rom = getattr(layout, "image", None)
            if code_rom not in layout.images:
                code_rom = layout.images[0]
            siblings = [image for image in layout.images if image != code_rom]
            ordered = [code_rom, *siblings]
            for rom in ordered:
                advance(f"{rom} inputs")
                outdir = root / repo.L0 / layout.id
                if source_registry is not None:
                    source = source_registry.get(
                        rom, sources.SourceModel(target=rom, source=rom, kind="canonical")
                    )
                else:
                    source = sources.resolve(rom, root / repo.HOMOLOGY, root / repo.CATALOG)
                declared = sources.definition_paths(source, root)
                paths = {
                    label: selected_path(projected, path, root) for label, path in declared.items()
                }
                original_paths = dict(paths)
                census = model.config.get("l0", {}).get("census", {}).get(layout.id)
                needs_maps = bool(census) and (
                    rom == code_rom
                    or original_paths["Func"].exists()
                    or original_paths["DiagnosticBinding"].exists()
                )
                registry = None
                if needs_maps:
                    registry = selected_path(projected, root / census["interp"], root)
                    if census["interp"] not in projected:
                        raise repo.KbError(f"{rom}: interpolation view is not model-owned", code=3)
                    # Missing manual catalogs remain empty scratch views. The L0 and
                    # image still determine structure and measured contents.
                    for label in ("Map", "Axis"):
                        if not paths[label].exists():
                            paths[label] = registry.parent / f"{source.source}.{label}.empty.csv"
                    empty_views(paths, builders["code"])
                if paths["Func"].exists():
                    missing = [
                        label for label in ("Reg", "Map", "Axis") if not paths[label].exists()
                    ]
                    if missing:
                        raise repo.KbError(f"{rom}: reviewed catalog lacks {missing}", code=3)
                catalog_slice = _rom_catalog_slice(
                    root / repo.CATALOG,
                    {rom, source.source},
                    Path(catalog_dir) / f"{rom}.roms.csv",
                )
                homology_slice = _rom_homology_slice(
                    root / repo.HOMOLOGY,
                    rom,
                    Path(catalog_dir) / f"{rom}.homology.toml",
                    families=homology_families,
                )
                inputs = rom_inputs(
                    root,
                    builders,
                    rom,
                    layout,
                    source,
                    declared,
                    paths,
                    census,
                    registry,
                    corpus_digest,
                    original_paths,
                    catalog_path=catalog_slice,
                    homology_path=homology_slice,
                    code_rom=code_rom,
                    load_maps=needs_maps,
                )

                def build_rom(captured, *, _rom=rom, _code_rom=code_rom, _layout_id=layout.id):
                    arguments = json.loads(captured.arguments)
                    with captured.tree(root, rom_destinations(captured)) as frozen:
                        actual = sources.resolve(
                            _rom, frozen / repo.HOMOLOGY, frozen / repo.CATALOG
                        )
                        if json.loads(json.dumps(asdict(actual))) != arguments["source"]:
                            raise repo.KbError(
                                f"{_rom}: captured inheritance differs from the plan", code=6
                            )
                        if arguments["image_paths"]:
                            actual_images = repo.images(frozen)
                            if any(
                                actual_images[image].path.relative_to(frozen).as_posix() != path
                                for image, path in arguments["image_paths"].items()
                            ):
                                raise repo.KbError(
                                    f"{_rom}: captured image paths differ from the plan", code=6
                                )
                            sources.verify_image_binding(actual, frozen / repo.CATALOG)
                        selected = {
                            label: frozen / path for label, path in arguments["catalogs"].items()
                        }
                        directory = frozen / repo.L0 / _layout_id
                        clear_rom(graph, _rom)
                        if _rom == _code_rom:
                            extra = ()
                        else:
                            _link_code_rom(graph, _rom, _code_rom, _layout_id)
                            extra = (_code_rom,)
                        if arguments["load_maps"]:
                            run(
                                f"{_rom} maps",
                                builders["maps"].load,
                                _rom,
                                directory,
                                frozen / arguments["census"]["interp"],
                                selected["Map"],
                                selected["Axis"],
                                frozen,
                                *extra,
                            )
                        if selected["Func"].exists():
                            run(
                                f"{_rom} claims",
                                builders["code"].load,
                                _rom,
                                selected,
                                frozen,
                                *extra,
                                l0_dir=directory,
                            )
                        if selected["DiagnosticBinding"].exists():
                            run(
                                f"{_rom} bindings",
                                builders["bindings"].load,
                                _rom,
                                selected["DiagnosticBinding"],
                                frozen,
                                *extra,
                                l0_dir=directory,
                            )

                invalidates = [f"rom:{sibling}" for sibling in siblings] if rom == code_rom else ()
                completed.run(
                    f"rom:{rom}", inputs, build_rom, kind="rom", rom=rom, invalidates=invalidates
                )
                advance(f"{rom} complete")

    def build_external(captured):
        destinations = {
            name: name for name, data in captured.files if not name.startswith("producer:")
        }
        with captured.tree(root, destinations) as frozen:
            graph.run("MATCH (n:A2LEntry) DETACH DELETE n")
            run(
                "vendor vocabulary",
                builders["vendor"].load,
                "HR",
                frozen / "refs/vendor/catalog.csv",
                frozen / "refs/vendor/facts.csv",
            )

    advance("external vocabularies")
    completed.run("external vocabularies", external_inputs(root), build_external, kind="external")
    return summary
