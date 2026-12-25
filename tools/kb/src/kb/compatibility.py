"""Fingerprint-bound compatibility layers for the existing graph consumers.

The tracked layer algorithms share the primary compiler's driver and lock.
Owned CSV views are rendered from the model into a private temporary directory;
stale generated files in the working tree cannot supply graph facts.
"""

from __future__ import annotations

import importlib
import io
import json
import sys
import tempfile
import time
import tomllib
from collections.abc import Mapping
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import compatibility_state as state
from kb import ledger_projection, repo
from kb._compatibility_rom import (
    CORPUS_CODE,
    EXTERNAL,
    EXTERNAL_CODE,
    FRAMEWORK,
    LEGACY_SINGLE_INDEXES,
    MODULES,
    ROM_CODE,
    ROM_LABELS,
    _asdict_checked,
    _callable_attr,
    _CompatGraph,
    _link_code_rom,
    _listed,
    _rom_catalog_slice,
    _rom_homology_slice,
    _rom_inputs_from_spec,
    _RomInputSpec,
    _SourceModel,
    _str_sequence_attr,
    clear_rom,
    drain_legacy_code_layer,
    existing_roms,
    group_inputs,
    producer_files,
    rom_destinations,
    rom_inputs,
)
from kb.adapters import interp

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from types import ModuleType

    from kb.model import Model

    Summary = dict[str, tuple[object, float, dict[str, object]]]

__all__ = [
    "CORPUS_CODE",
    "EXTERNAL",
    "EXTERNAL_CODE",
    "FRAMEWORK",
    "LEGACY_SINGLE_INDEXES",
    "MODULES",
    "ROM_CODE",
    "ROM_LABELS",
    "_link_code_rom",
    "_listed",
    "_rom_catalog_slice",
    "_rom_homology_slice",
    "clear_rom",
    "corpus_inputs",
    "drain_legacy_code_layer",
    "empty_views",
    "existing_roms",
    "external_inputs",
    "group_inputs",
    "inputs",
    "load",
    "modules",
    "producer_files",
    "rom_destinations",
    "rom_inputs",
    "selected_path",
    "views",
]


def inputs(root: Path = repo.ROOT) -> list[str]:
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


def modules(root: Path = repo.ROOT) -> dict[str, ModuleType]:
    """Import the repository-contained builders without opening a connection."""
    root_path = str(root)
    if root_path not in sys.path:
        sys.path.append(root_path)
    return {
        "diagnostics": importlib.import_module("tools.memgraph.ingest_diagnostics"),
        "code": importlib.import_module("tools.memgraph.load_code"),
        "bindings": importlib.import_module("tools.memgraph.load_diagnostic_bindings"),
        "maps": importlib.import_module("tools.memgraph.load_maps"),
        "vendor": importlib.import_module("tools.memgraph.load_vendor"),
        "sources": importlib.import_module("tools.rom_sources"),
    }


@contextmanager
def views(model: Model, root: Path = repo.ROOT) -> Generator[dict[str, Path], None, None]:
    """Paths of exact current-model views, never a second durable authority."""
    rendered = ledger_projection.render(model)
    rendered.update(interp.render_registries(model))
    cache = root / repo.STATE / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="graph-views-", dir=cache) as temporary:
        found: dict[str, Path] = {}
        for name, text in rendered.items():
            path = Path(temporary) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            found[name] = path
        yield found


def selected_path(paths: Mapping[str, Path], path: Path, root: Path) -> Path:
    return paths.get(path.relative_to(root).as_posix(), path)


def empty_views(paths: Mapping[str, Path], code: ModuleType) -> None:
    """Represent an absent manual catalog as no rows, without inferred claims."""
    headers = {
        "Map": _str_sequence_attr(code, "MAP_FIELDS"),
        "Axis": _str_sequence_attr(code, "AXIS_FIELDS"),
    }
    for label, fields in headers.items():
        path = paths[label]
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(",".join(fields) + "\n", encoding="utf-8")


def corpus_inputs(root: Path) -> state.Inputs:
    def files() -> list[tuple[str, Path]]:
        found = producer_files(root, CORPUS_CODE)
        directory = root / "refs/diagnostics"
        found.extend(
            (f"corpus:{path.relative_to(directory).as_posix()}", path)
            for path in sorted(directory.rglob("*"))
            if path.is_file() and path.suffix in (".toml", ".csv", ".jsonl")
        )
        return found

    return group_inputs(files, {"scope": "diagnostic corpus"}, CORPUS_CODE)


def external_inputs(root: Path) -> state.Inputs:
    files = producer_files(root, EXTERNAL_CODE)
    files.extend(
        (name, root / name) for name in ("refs/vendor/catalog.csv", "refs/vendor/facts.csv")
    )
    return group_inputs(tuple(files), {"family": "HR"}, EXTERNAL_CODE)


def _noop_progress(_stage: str) -> None:
    return


@dataclass(frozen=True)
class _LoadContext:
    graph: _CompatGraph
    model: Model
    root: Path
    builders: Mapping[str, ModuleType]
    completed: state.Completed
    advance: Callable[[str], object]
    run: Callable[..., None]


@dataclass(frozen=True)
class _BatchEnv:
    projected: Mapping[str, Path]
    catalog_dir: Path
    corpus_digest: str
    homology_families: Mapping[str, Any] | None
    source_registry: Mapping[str, Any] | None


@dataclass(frozen=True)
class _PreparedRomPaths:
    declared: dict[str, Path]
    paths: dict[str, Path]
    original_paths: dict[str, Path]
    census: Mapping[str, Any] | None
    registry: Path | None
    needs_maps: bool


def _load_homology_families(root: Path) -> dict[str, Any] | None:
    try:
        homology_doc = tomllib.loads((root / repo.HOMOLOGY).read_text(encoding="utf-8"))
        homology_families = homology_doc.get("family")
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return homology_families if isinstance(homology_families, dict) else None


def _retire_unused_roms(ctx: _LoadContext) -> None:
    wanted = {
        f"rom:{rom}"
        for layout in ctx.model.layouts.values()
        if repo.has_l0(layout)
        for rom in layout.images
    }
    retired = existing_roms(ctx.graph) - {key.removeprefix("rom:") for key in wanted}
    for key in ctx.completed.roms():
        if key not in wanted:
            rom = ctx.completed.records[key].get("rom")
            ctx.completed.invalidate(key)
            if isinstance(rom, str):
                retired.add(rom)
    for rom in sorted(retired):
        clear_rom(ctx.graph, rom)


def _execute_rom_build(
    ctx: _LoadContext,
    captured: state.Captured,
    *,
    rom: str,
    code_rom: str,
    layout_id: str,
) -> None:
    sources = ctx.builders["sources"]
    resolve_fn = _callable_attr(sources, "resolve")
    verify_binding_fn = _callable_attr(sources, "verify_image_binding")
    arguments = json.loads(captured.arguments)
    with captured.tree(ctx.root, rom_destinations(captured)) as frozen:
        actual = resolve_fn(rom, frozen / repo.HOMOLOGY, frozen / repo.CATALOG)
        if json.loads(json.dumps(_asdict_checked(actual))) != arguments["source"]:
            raise repo.KbError(f"{rom}: captured inheritance differs from the plan", code=6)
        if arguments["image_paths"]:
            actual_images = repo.images(frozen)
            if any(
                actual_images[image].path.relative_to(frozen).as_posix() != path
                for image, path in arguments["image_paths"].items()
            ):
                raise repo.KbError(f"{rom}: captured image paths differ from the plan", code=6)
            verify_binding_fn(actual, frozen / repo.CATALOG)
        selected = {label: frozen / path for label, path in arguments["catalogs"].items()}
        directory = frozen / repo.L0 / layout_id
        clear_rom(ctx.graph, rom)
        if rom == code_rom:
            extra: tuple[str, ...] = ()
        else:
            _link_code_rom(ctx.graph, rom, code_rom, layout_id)
            extra = (code_rom,)
        if arguments["load_maps"]:
            ctx.run(
                f"{rom} maps",
                _callable_attr(ctx.builders["maps"], "load"),
                rom,
                directory,
                frozen / arguments["census"]["interp"],
                selected["Map"],
                selected["Axis"],
                frozen,
                *extra,
            )
        if selected["Func"].exists():
            ctx.run(
                f"{rom} claims",
                _callable_attr(ctx.builders["code"], "load"),
                rom,
                selected,
                frozen,
                *extra,
                l0_dir=directory,
            )
        if selected["DiagnosticBinding"].exists():
            ctx.run(
                f"{rom} bindings",
                _callable_attr(ctx.builders["bindings"], "load"),
                rom,
                selected["DiagnosticBinding"],
                frozen,
                *extra,
                l0_dir=directory,
            )


def _resolve_rom_source(
    sources: ModuleType,
    source_registry: Mapping[str, object] | None,
    rom: str,
    root: Path,
) -> _SourceModel:
    if source_registry is not None:
        source_model_cls = _callable_attr(sources, "SourceModel")
        found = source_registry.get(rom)
        if found is None:
            found = source_model_cls(target=rom, source=rom, kind="canonical")
    else:
        found = _callable_attr(sources, "resolve")(rom, root / repo.HOMOLOGY, root / repo.CATALOG)
    if not isinstance(found, _SourceModel):
        raise repo.KbError(f"{rom}: invalid source model {type(found).__name__}", code=6)
    return found


def _prepare_rom_paths(
    ctx: _LoadContext,
    layout: repo.Layout,
    rom: str,
    code_rom: str,
    env: _BatchEnv,
) -> tuple[_SourceModel, _PreparedRomPaths]:
    source = _resolve_rom_source(ctx.builders["sources"], env.source_registry, rom, ctx.root)
    raw_declared = _callable_attr(ctx.builders["sources"], "definition_paths")(source, ctx.root)
    declared: dict[str, Path] = (
        {str(k): Path(v) for k, v in raw_declared.items()}
        if isinstance(raw_declared, Mapping)
        else {}
    )
    paths = {
        label: selected_path(env.projected, path, ctx.root) for label, path in declared.items()
    }
    original_paths = dict(paths)
    raw_census = ctx.model.config.get("l0", {}).get("census", {}).get(layout.id)
    census: Mapping[str, Any] | None = raw_census if isinstance(raw_census, Mapping) else None
    needs_maps = bool(census) and (
        rom == code_rom
        or original_paths["Func"].exists()
        or original_paths["DiagnosticBinding"].exists()
    )
    registry: Path | None = None
    if census is not None and needs_maps:
        interp_rel = str(census["interp"])
        registry = selected_path(env.projected, ctx.root / interp_rel, ctx.root)
        if interp_rel not in env.projected:
            raise repo.KbError(f"{rom}: interpolation view is not model-owned", code=3)
        for label in ("Map", "Axis"):
            if not paths[label].exists():
                paths[label] = registry.parent / f"{source.source}.{label}.empty.csv"
        empty_views(paths, ctx.builders["code"])
    if paths["Func"].exists():
        missing = [label for label in ("Reg", "Map", "Axis") if not paths[label].exists()]
        if missing:
            raise repo.KbError(f"{rom}: reviewed catalog lacks {missing}", code=3)
    return source, _PreparedRomPaths(declared, paths, original_paths, census, registry, needs_maps)


def _load_layout_roms(ctx: _LoadContext, layout: repo.Layout, env: _BatchEnv) -> None:
    code_rom = getattr(layout, "image", None)
    if not isinstance(code_rom, str) or code_rom not in layout.images:
        code_rom = str(layout.images[0])
    siblings = [str(image) for image in layout.images if image != code_rom]
    for rom in [code_rom, *siblings]:
        ctx.advance(f"{rom} inputs")
        source, prep = _prepare_rom_paths(ctx, layout, rom, code_rom, env)
        catalog_slice = _rom_catalog_slice(
            ctx.root / repo.CATALOG, {rom, source.source}, env.catalog_dir / f"{rom}.roms.csv"
        )
        homology_slice = _rom_homology_slice(
            ctx.root / repo.HOMOLOGY,
            rom,
            env.catalog_dir / f"{rom}.homology.toml",
            families=env.homology_families,
        )
        rom_group_inputs = _rom_inputs_from_spec(
            _RomInputSpec(
                root=ctx.root,
                builders=ctx.builders,
                rom=rom,
                layout=layout,
                source=source,
                declared=prep.declared,
                paths=prep.paths,
                census=prep.census,
                registry=prep.registry,
                corpus_digest=env.corpus_digest,
                original_paths=prep.original_paths,
                catalog_path=catalog_slice,
                homology_path=homology_slice,
                code_rom=code_rom,
                load_maps=prep.needs_maps,
            )
        )

        def build_rom(
            captured: state.Captured,
            *,
            _rom: str = rom,
            _code_rom: str = code_rom,
            _layout_id: str = layout.id,
        ) -> None:
            _execute_rom_build(ctx, captured, rom=_rom, code_rom=_code_rom, layout_id=_layout_id)

        invalidates = [f"rom:{sibling}" for sibling in siblings] if rom == code_rom else ()
        ctx.completed.run(
            f"rom:{rom}", rom_group_inputs, build_rom, kind="rom", rom=rom, invalidates=invalidates
        )
        ctx.advance(f"{rom} complete")


def load(
    graph: _CompatGraph,
    model: Model,
    root: Path = repo.ROOT,
    log: state.LogFn = print,
    progress: Callable[[str], object] | None = None,
) -> Summary:
    """Reuse complete exact-input cohorts before publishing overall Meta."""
    advance: Callable[[str], object] = progress if progress is not None else _noop_progress
    advance("compatibility inputs")
    builders = modules(root)
    completed = state.Completed(graph, log)
    drain_legacy_code_layer(graph, completed)
    summary: Summary = {}

    def run(name: str, function: Callable[..., object], *args: object, **kwargs: object) -> None:
        started = time.monotonic()
        advance(name)
        state.progress(log, f"graph layer: {name} loading")
        with redirect_stdout(io.StringIO()):
            result = function(graph.driver, *args, **kwargs)
        summary[name] = (result or {}, time.monotonic() - started, {})
        advance(f"{name} complete")
        state.progress(log, f"graph layer: {name} complete ({summary[name][1]:.1f} s)")

    ctx = _LoadContext(graph, model, root, builders, completed, advance, run)

    # Even a missing corpus checkpoint with unchanged bytes requires rebuilding
    # the corpus. Its builder deletes every ROM's DiagnosticBinding nodes.
    corpus = corpus_inputs(root)

    def build_corpus(captured: state.Captured) -> None:
        destinations: dict[str, str | Path] = {
            name: Path("refs/diagnostics") / name.removeprefix("corpus:")
            for name, _data in captured.files
            if name.startswith("corpus:")
        }
        with captured.tree(root, destinations) as frozen:
            run(
                "diagnostic corpus",
                _callable_attr(builders["diagnostics"], "load"),
                frozen / "refs/diagnostics",
            )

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
        homology_families = _load_homology_families(root)
        raw_registry = (
            _callable_attr(sources, "read_registry")(root / repo.HOMOLOGY, root / repo.CATALOG)
            if hasattr(sources, "read_registry")
            else None
        )
        source_registry = raw_registry if isinstance(raw_registry, Mapping) else None
        env = _BatchEnv(
            projected=projected,
            catalog_dir=Path(catalog_dir),
            corpus_digest=corpus_digest,
            homology_families=homology_families,
            source_registry=source_registry,
        )
        _retire_unused_roms(ctx)
        for layout in model.layouts.values():
            if not repo.has_l0(layout):
                continue
            _load_layout_roms(ctx, layout, env)

    def build_external(captured: state.Captured) -> None:
        destinations: dict[str, str | Path] = {
            name: name for name, _data in captured.files if not name.startswith("producer:")
        }
        with captured.tree(root, destinations) as frozen:
            graph.run("MATCH (n:A2LEntry) DETACH DELETE n")
            run(
                "vendor vocabulary",
                _callable_attr(builders["vendor"], "load"),
                "HR",
                frozen / "refs/vendor/catalog.csv",
                frozen / "refs/vendor/facts.csv",
            )

    advance("external vocabularies")
    completed.run("external vocabularies", external_inputs(root), build_external, kind="external")
    return summary
