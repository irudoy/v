"""The compiler from the tracked inputs to the model (tools/kb/SPEC.md, section 9).

`build` runs the adapters of the legacy registries in two passes, joins the
symbols into meanings, and assigns names from `kb/names.csv`. The graph loader
and the checks read the model it returns.
"""

from __future__ import annotations

import csv
import tomllib
from functools import _CacheInfo, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from kb import adapters, compatibility, names, publication, repo
from kb.allocation import allocation_phase
from kb.model import Builder, Model, SymbolKey

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.repo import Layout

    _Overlay = (
        Mapping[Path, str | None] | Mapping[str, str | None] | Mapping[Path | str, str | None]
    )


class _Adapter(Protocol):
    def declare(self, builder: Builder, root: Path, /) -> None: ...

    def relate(self, builder: Builder, root: Path, /) -> None: ...


SCHEMA = 1
PACKAGE = "tools/kb/src/kb"
# Modules of the command line, the read and write commands, the MCP server, the
# checks and the record of their passes, the projections, the conversions, the
# guard, and the instances, and the adapters of converted registries, by their
# path in the package. They do not change the graph, so they are no compiler
# inputs.
NOT_COMPILER = frozenset(
    {
        "answer.py",
        "checks.py",
        "_checks_arch.py",
        "_checks_arch_fields.py",
        "_checks_schema.py",
        "cli.py",
        "_cli_parser.py",
        "_cli_query.py",
        "_cli_write.py",
        "convert.py",
        "guard.py",
        "instance.py",
        "levels.py",
        "_levels_eval.py",
        "lock.py",
        "mcp.py",
        "passes.py",
        "project.py",
        "read.py",
        "_read_brief.py",
        "_read_format.py",
        "_read_graph.py",
        "_read_path.py",
        "_read_reports.py",
        "_read_show.py",
        "refs.py",
        "spec.py",
        "write.py",
        "_write_core.py",
        "_write_docs.py",
        "_write_helpers.py",
        "_write_links.py",
        "_write_merge.py",
        "_write_move.py",
        "_write_ops.py",
        "legacy_reservation.py",
        "architecture_projection.py",
        "ledger_projection.py",
        "history.py",
        "suggest.py",
        "arithmetic.py",
        "research.py",
        "reader.py",
        "census.py",
        "family.py",
        "publication.py",
        "adapters/_native_core.py",
        "adapters/_native_declare.py",
        "adapters/_native_declare_fuel_cut.py",
        "adapters/_native_project.py",
        "adapters/_native_project_fuel_cut.py",
        "adapters/_native_render.py",
        "adapters/_profiles_core.py",
        "adapters/_profiles_declare.py",
        "adapters/_profiles_declare_rows.py",
        "adapters/_profiles_render.py",
        "adapters/_profiles_render_profile.py",
        "adapters/_profiles_render_rows.py",
        *(f"adapters/{adapter.__name__.rsplit('.', 1)[1]}.py" for adapter in adapters.CONVERTED),
    }
)


def spaces(config: Mapping[str, object]) -> dict[str, dict[str, tuple[int, int]]]:
    """{MCU: {space: (start, end)}} from `[mcu.<name>]` of the configuration."""
    mcu_table = config["mcu"]
    if not isinstance(mcu_table, dict):
        return {}
    return {
        str(mcu): {
            str(space): (int(bounds[0], 16), int(bounds[1], 16)) for space, bounds in row.items()
        }
        for mcu, row in mcu_table.items()
    }


def functions(layouts: Mapping[str, Layout], root: Path = repo.ROOT) -> dict[str, frozenset[int]]:
    """{layout: function entries} from the L0 of every L0-backed layout."""
    found: dict[str, frozenset[int]] = {}
    for layout_id, layout in layouts.items():
        if not repo.has_l0(layout):
            found[layout_id] = frozenset()
            continue
        with (root / repo.L0 / layout_id / "funcs.csv").open(
            newline="", encoding="utf-8"
        ) as source:
            found[layout_id] = frozenset(int(row["addr"], 16) for row in csv.DictReader(source))
    return found


def calibration(
    layouts: Mapping[str, Layout],
    root: Path = repo.ROOT,
    overlay: Mapping[Path, str | None] | None = None,
) -> dict[str, tuple[int, int]]:
    """{layout: (start, end)} of the calibration region its family declares."""
    text = (overlay or {}).get(repo.HOMOLOGY)
    if text is None:
        text = (root / repo.HOMOLOGY).read_text(encoding="utf-8")
    document = tomllib.loads(text)
    found: dict[str, tuple[int, int]] = {}
    for layout in layouts.values():
        region = document["family"][layout.family].get("calibration_region")
        if region:
            start, end = (int(part, 16) for part in region.split(":"))
            found[layout.id] = (start, end)
    return found


def inputs(root: Path = repo.ROOT) -> list[str]:
    """Repository paths whose content the model depends on, excluding L0."""
    found = set(adapters.inputs(root))
    found.update(compatibility.inputs(root))
    found.update(names.inputs())
    found.update((repo.HOMOLOGY.as_posix(), repo.CATALOG.as_posix(), repo.CONFIG.as_posix()))
    if (root / "defs/analysis/can/JK08A.can-latch-copy.toml").is_file():
        found.add("defs/analysis/can/JK08A.can-latch-copy.toml")
    if (root / repo.OWNER_CONFIG).is_file():
        found.add(repo.OWNER_CONFIG.as_posix())
    found.update(
        path.relative_to(root).as_posix()
        for path in (root / PACKAGE).rglob("*.py")
        if path.relative_to(root / PACKAGE).as_posix() not in NOT_COMPILER
    )
    return sorted(found)


def builder_of(
    root: Path = repo.ROOT,
    overlay: _Overlay | None = None,
) -> Builder:
    """A builder over the layouts, functions, and regions of the working tree,
    whose adapters read the files of `overlay` in place of those on disk."""
    publication.require_clean(root)
    normalized_overlay: dict[Path, str | None] = {
        Path(path): text for path, text in (overlay or {}).items()
    }
    config = repo.config(root, normalized_overlay)
    layouts = repo.layouts(root, normalized_overlay)
    builder = Builder(
        layouts,
        spaces(config),
        functions(layouts, root),
        calibration(layouts, root, normalized_overlay),
        config,
    )
    builder.overlay = normalized_overlay
    return builder


@allocation_phase
def build(
    root: Path = repo.ROOT,
    overlay: _Overlay | None = None,
    order: Sequence[_Adapter] | None = None,
) -> Model:
    """The model of the working tree, with the entity files and `kb/names.csv`
    of `overlay` ({repository path: text, or None}) in place of those on
    disk, compiled by the adapters of `order`, by default the compiler's."""
    builder = builder_of(root, overlay)
    config, normalized_overlay = builder.config, builder.overlay
    rows = names.read(root, normalized_overlay)
    builder.generated.update(
        {SymbolKey(row.layout, row.kind, row.address): row.name for row in rows}
    )
    selected_order: Sequence[_Adapter] = adapters.ADAPTERS if order is None else order
    for adapter in selected_order:
        adapter.declare(builder, root)
    for adapter in selected_order:
        adapter.relate(builder, root)
    model = builder.finish()
    model.root = root
    model.overlay = normalized_overlay
    model.config = config
    model.functions = builder.functions
    model.spaces = builder.spaces
    model.names = rows
    names.assign(model, rows)
    return model


@lru_cache(maxsize=1)
def _cached(root: Path, digest: str) -> Model:
    from kb import fingerprint  # noqa: PLC0415

    model = build(root)
    if fingerprint.compute(root).value != digest:
        raise repo.KbError("compiler inputs change while building the cached model", code=3)
    return model


class _CachedModel:
    """Reuse a model only while the exact compiler fingerprint is current."""

    def __call__(self, root: Path | str = repo.ROOT) -> Model:
        from kb import fingerprint  # noqa: PLC0415

        resolved = Path(root).resolve()
        return _cached(resolved, fingerprint.compute(resolved).value)

    def cache_clear(self) -> None:
        _cached.cache_clear()

    def cache_info(self) -> _CacheInfo:
        return _cached.cache_info()


cached = _CachedModel()
