"""Verification checks and merge-registry helpers for L0 exports."""

from __future__ import annotations

import csv
import json
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb import _l0_core as core
from kb import ghidra_preparation as preparation
from kb import l0_store, repo
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path


@dataclass(frozen=True)
class Failure:
    path: str
    key: str
    message: str
    fix: str

    def __str__(self) -> str:
        return f"{self.path}: {self.key}: {self.message} ({self.fix})"


def _normal_cache(root: Path) -> tuple[Path, set[str]]:
    path = root / repo.STATE / "cache" / "l0-normal.json"
    try:
        raw = json.loads(path.read_text())
        return path, {entry for entry in raw if isinstance(entry, str)} if isinstance(
            raw, list
        ) else set()
    except (OSError, ValueError):
        return path, set()


def _check_manifest_metadata(
    layout: repo.Layout,
    manifest: Mapping[str, object],
    plan: core.Census,
    root: Path,
    fail: Callable[[str, str, str], None],
) -> None:
    where = f"{repo.L0}/{layout.id}/{core.MANIFEST}"
    catalog = repo.images(root)
    if manifest.get("layout") != layout.id:
        fail(where, "layout", f"names {manifest.get('layout')!r}")
    if manifest.get("image") != layout.image:
        fail(where, "image", f"names {manifest.get('image')!r}, the L0 image is {layout.image}")
    elif manifest.get("image_sha256") != catalog[layout.image].sha256:
        fail(where, "image_sha256", "differs from the image catalog")
    if manifest.get("ghidra") != repo.ghidra_version(root):
        fail(
            where,
            "ghidra",
            f"{manifest.get('ghidra')!r} differs from the pin "
            f"{repo.ghidra_version(root)} in {repo.GHIDRA_PIN}",
        )
    current = core.scripts(root)
    raw_recorded = manifest.get("scripts", {})
    recorded = raw_recorded if isinstance(raw_recorded, dict) else {}
    for script in sorted(set(current) | set(recorded)):
        if recorded.get(script) != current.get(script):
            fail(where, f"scripts.{script}", "the export script changed since the export")
    expected_census = {
        "interp": plan.interp,
        "kernels": list(plan.kernels),
        "fused": list(plan.fused),
        "copy_helpers": list(plan.copy_helpers),
    }
    if manifest.get("census") != expected_census:
        fail(where, "census", f"differs from {repo.CONFIG} and {plan.interp}")


@dataclass(frozen=True)
class _LayoutCheckCtx:
    layout: repo.Layout
    base: Path
    shown: str
    root: Path
    verified: set[str] | None
    active_keys: set[str] | None
    fail: Callable[[str, str, str], None]


def _check_one_manifest_file(ctx: _LayoutCheckCtx, name: str, entry: object) -> bool:
    entry_map = entry if isinstance(entry, dict) else {}
    path = ctx.base / name
    digest = repo.sha256_file(path)
    if digest != entry_map.get("sha256"):
        ctx.fail(f"{ctx.shown}/{name}", "sha256", "differs from the manifest")
        return False
    if ctx.verified is not None and digest in ctx.verified:
        if ctx.active_keys is not None:
            ctx.active_keys.add(digest)
        return True
    text = path.read_bytes().decode("utf-8")
    try:
        normal, rows = core.normalize(name, text, f"{ctx.shown}/{name}")
    except KbError as error:
        ctx.fail(f"{ctx.shown}/{name}", "normal-form", str(error))
        return False
    if normal != text:
        ctx.fail(f"{ctx.shown}/{name}", "normal-form", "the file is not in normal form")
        return False
    if rows != entry_map.get("rows"):
        ctx.fail(
            f"{ctx.shown}/{name}",
            "rows",
            f"{rows} rows, the manifest lists {entry_map.get('rows')}",
        )
        return False
    _record_verified(digest, ctx.verified, ctx.active_keys)
    return True


def _check_manifest_files(
    ctx: _LayoutCheckCtx,
    listed: Mapping[str, object],
    present: set[str],
    plan: core.Census,
) -> set[str]:
    where = f"{ctx.shown}/{core.MANIFEST}"
    wanted = set(core.expected_files(plan))
    for name in sorted(wanted - set(listed)):
        ctx.fail(where, f"files.{name}", "the manifest lacks a required file")
    for name in sorted(present - set(listed)):
        ctx.fail(f"{ctx.shown}/{name}", "file", "the manifest does not list the file")
    for name in sorted(set(listed) - wanted):
        ctx.fail(where, f"files.{name}", "the file is not part of the layout's L0")
    valid_files = {
        name
        for name in sorted(set(listed) & present)
        if _check_one_manifest_file(ctx, name, listed[name])
    }
    for name in sorted(set(listed) - present):
        ctx.fail(f"{ctx.shown}/{name}", "file", "the file is missing")
    return valid_files


def _record_verified(key: str, verified: set[str] | None, active_keys: set[str] | None) -> None:
    if verified is not None:
        verified.add(key)
    if active_keys is not None:
        active_keys.add(key)


def _manifest_file_sha(listed: Mapping[str, object], name: str) -> str:
    entry = listed.get(name)
    return str(entry["sha256"]) if isinstance(entry, dict) and "sha256" in entry else ""


def _check_ranges_file(
    ctx: _LayoutCheckCtx,
    listed: Mapping[str, object],
    image: repo.Image,
) -> tuple[bytes | None, dict[int, tuple[tuple[int, int], ...]] | None, bool]:
    ranges_key = f"v2:ranges:{_manifest_file_sha(listed, 'function_ranges.csv')}:{image.sha256}"
    if ctx.verified is not None and ranges_key in ctx.verified:
        if ctx.active_keys is not None:
            ctx.active_keys.add(ranges_key)
        return None, None, True
    try:
        image_data = image.path.read_bytes()
        ranges = l0_store.read_ranges(ctx.base)
        l0_store.validate_ranges_bounds(ranges, len(image_data), f"{ctx.shown}/function_ranges.csv")
    except (l0_store.L0StoreError, OSError) as error:
        ctx.fail(f"{ctx.shown}/function_ranges.csv", "ranges", str(error))
        return None, None, False
    _record_verified(ranges_key, ctx.verified, ctx.active_keys)
    return image_data, ranges, True


def _check_refs_file(
    ctx: _LayoutCheckCtx,
    listed: Mapping[str, object],
    image: repo.Image,
    image_data: bytes | None,
    ranges: dict[int, tuple[tuple[int, int], ...]] | None,
) -> bytes | None:
    refs_key = (
        f"v2:refs:{_manifest_file_sha(listed, 'function_references.csv')}:"
        f"{_manifest_file_sha(listed, 'function_ranges.csv')}:{image.sha256}"
    )
    if ctx.verified is not None and refs_key in ctx.verified:
        if ctx.active_keys is not None:
            ctx.active_keys.add(refs_key)
        return image_data
    try:
        loaded_data = image.path.read_bytes() if image_data is None else image_data
        loaded_ranges = l0_store.read_ranges(ctx.base) if ranges is None else ranges
        compact_errors = l0_store.check_compact_references(ctx.base, loaded_ranges, loaded_data)
    except (l0_store.L0StoreError, OSError) as error:
        ctx.fail(f"{ctx.shown}/function_references.csv", "compact", str(error))
        return image_data
    if compact_errors:
        ctx.fail(f"{ctx.shown}/function_references.csv", "compact", compact_errors[0])
    else:
        _record_verified(refs_key, ctx.verified, ctx.active_keys)
    return loaded_data


def _check_ranges_and_refs(
    ctx: _LayoutCheckCtx,
    listed: Mapping[str, object],
    valid_files: set[str],
) -> tuple[bytes | None, bool]:
    image = repo.images(ctx.root)[ctx.layout.image]
    image_data: bytes | None = None
    ranges: dict[int, tuple[tuple[int, int], ...]] | None = None
    ranges_ok = False
    if "function_ranges.csv" in valid_files:
        image_data, ranges, ranges_ok = _check_ranges_file(ctx, listed, image)
    if ranges_ok and "function_references.csv" in valid_files:
        image_data = _check_refs_file(ctx, listed, image, image_data, ranges)
    return image_data, ranges_ok


def check_layout(
    layout: repo.Layout,
    root: Path = repo.ROOT,
    verified: set[str] | None = None,
    *,
    census_plan: core.Census | None = None,
    active_keys: set[str] | None = None,
) -> list[Failure]:
    """Failures of one layout's L0 against its manifest, the pins, and the catalog."""
    base = root / repo.L0 / layout.id
    shown = f"{repo.L0}/{layout.id}"
    export_cmd = f"tools/ghidra/export-l0.sh {layout.id}"
    failures: list[Failure] = []

    def fail(path: str, key: str, message: str, fix: str = export_cmd) -> None:
        failures.append(Failure(path, key, message, fix))

    manifest_path = base / core.MANIFEST
    if not manifest_path.is_file():
        fail(f"{shown}/{core.MANIFEST}", "layout", "the layout has no L0 export")
        return failures
    try:
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        fail(f"{shown}/{core.MANIFEST}", "syntax", str(error))
        return failures
    where = f"{shown}/{core.MANIFEST}"
    plan = census_plan if census_plan is not None else core.census(layout.id, root)
    _check_manifest_metadata(layout, manifest, plan, root, fail)
    raw_listed = manifest.get("files", {})
    listed = raw_listed if isinstance(raw_listed, dict) else {}
    present = {path.name for path in base.iterdir() if path.name != core.MANIFEST}
    ctx = _LayoutCheckCtx(layout, base, shown, root, verified, active_keys, fail)
    valid_files = _check_manifest_files(ctx, listed, present, plan)
    image_data, ranges_ok = _check_ranges_and_refs(ctx, listed, valid_files)
    if ranges_ok and "funcs.csv" in valid_files:
        failures += _join_failures(layout, base, present, root, image_data=image_data)
    try:
        prepared = preparation.plan(layout.id, root, plan.source, layout=layout)
        expected_preparation = prepared.manifest if prepared is not None else None
        if manifest.get("preparation") != expected_preparation:
            fail(where, "preparation", "the preparation inputs differ from the accepted export")
        if prepared is not None and set(core.CORE) <= present:
            preparation.check_exports(prepared, base, root)
    except (KbError, OSError, ValueError, KeyError) as error:
        fail(where, "preparation", str(error))
    return failures


def merges(layout_id: str, root: Path = repo.ROOT) -> list[tuple[int, int]]:
    """(entry, fragment) pairs of `tools/ghidra/merges/<layout>.csv`: the
    fragments that MergeFuncs.java joins into the function of each entry."""
    path = root / core.MERGES / f"{layout_id}.csv"
    if not path.is_file():
        return []
    shown = (core.MERGES / path.name).as_posix()
    lines = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    reader = csv.reader(lines)
    if tuple(next(reader, ())) != core.MERGE_HEADER:
        raise KbError(f"{shown}: the header must be {','.join(core.MERGE_HEADER)}")
    pairs: list[tuple[int, int]] = []
    seen: set[int] = set()
    for row in reader:
        if len(row) != 3 or not all(core.ENTRY_RE.fullmatch(cell) for cell in row[:2]):
            raise KbError(
                f"{shown}: {','.join(row)}: expected entry,fragment,note with "
                "eight-digit addresses and no comma in the note"
            )
        entry, fragment = int(row[0], 16), int(row[1], 16)
        if fragment in seen or fragment == entry:
            raise KbError(f"{shown}: {row[1]}: a fragment joins one other function")
        seen.add(fragment)
        pairs.append((entry, fragment))
    return pairs


def _join_failures(
    layout: repo.Layout,
    base: Path,
    present: set[str],
    root: Path,
    *,
    image_data: bytes | None = None,
) -> list[Failure]:
    """Each join of the merge registry of a layout that its L0 lacks."""
    registry = (core.MERGES / f"{layout.id}.csv").as_posix()
    fix = (
        f"run MergeFuncs.java with {registry} on the program, then "
        f"tools/ghidra/export-l0.sh {layout.id}"
    )
    try:
        joins = merges(layout.id, root)
    except KbError as error:
        return [Failure(registry, "syntax", str(error), "correct the registry")]
    if not joins or not {"funcs.csv", "function_ranges.csv"} <= present:
        return []
    try:
        if image_data is None:
            image_data = repo.images(root)[layout.image].path.read_bytes()
        sizes, bodies = core._functions(base, image_data=image_data, root=root)  # noqa: SLF001
    except (l0_store.L0StoreError, OSError):
        return []
    failures: list[Failure] = []
    for entry, fragment in joins:
        if entry not in sizes:
            failures.append(
                Failure(registry, f"{entry:08x}", "the entry is no function entry of the L0", fix)
            )
        elif fragment in sizes:
            failures.append(
                Failure(
                    registry,
                    f"{fragment:08x}",
                    f"the fragment of {entry:08x} is a function entry of the L0",
                    fix,
                )
            )
        elif fragment not in bodies.get(entry, set()):
            failures.append(
                Failure(
                    registry,
                    f"{fragment:08x}",
                    f"the fragment lies outside the body of {entry:08x}",
                    fix,
                )
            )
    return failures


def inputs(root: Path = repo.ROOT) -> list[str]:
    """The files that the `l0` check reads: every file under `l0/`, the image
    catalog, the layouts, the configuration, the Ghidra pin, the export
    scripts, the census registries, and the join registries."""
    config = repo.config(root)
    found = {
        path.relative_to(root).as_posix() for path in (root / repo.L0).rglob("*") if path.is_file()
    }
    found.update(
        path.as_posix() for path in (repo.CATALOG, repo.HOMOLOGY, repo.CONFIG, repo.GHIDRA_PIN)
    )
    found.update((repo.GHIDRA_SCRIPTS / name).as_posix() for name in config["l0"]["scripts"])
    found.update(settings["interp"] for settings in config["l0"].get("census", {}).values())
    found.update(
        (core.MERGES / path.name).as_posix() for path in (root / core.MERGES).glob("*.csv")
    )
    found.update(preparation.inputs(root))
    return sorted(found)


def _unknown_layout_failures(root: Path, known: Mapping[str, repo.Layout]) -> list[Failure]:
    failures: list[Failure] = []
    base = root / repo.L0
    if base.is_dir():
        failures.extend(
            Failure(
                f"{repo.L0}/{path.name}",
                "layout",
                "the directory is not a layout of rom-images/homology.toml",
                "remove it or declare the layout",
            )
            for path in sorted(base.iterdir())
            if path.name not in known
        )
    if (root / core.MERGES).is_dir():
        failures.extend(
            Failure(
                (core.MERGES / path.name).as_posix(),
                "layout",
                "the registry is not of a layout of rom-images/homology.toml",
                "remove it or declare the layout",
            )
            for path in sorted((root / core.MERGES).glob("*.csv"))
            if path.stem not in known
        )
    failures.extend(
        Failure(
            path.relative_to(root).as_posix(),
            "layout",
            "the preparation registry names an unknown layout",
            "declare its layout or remove the registry",
        )
        for path in sorted((root / preparation.SEEDS).glob("*.toml"))
        if path.stem not in known
    )
    return failures


def check_all(root: Path = repo.ROOT, only: Iterable[str] | None = None) -> list[Failure]:
    """The `l0` check over every layout, or over the layout ids in `only`."""
    cache_path, verified = _normal_cache(root)
    failures: list[Failure] = []
    known = repo.layouts(root)
    only_set = set(only) if only is not None else None
    l0_known = {lid for lid, info in known.items() if repo.has_l0(info)}
    active_keys: set[str] | None = set() if (only_set is None or l0_known <= only_set) else None
    for layout in known.values():
        if only_set is None or layout.id in only_set:
            failures += check_layout(layout, root, verified, active_keys=active_keys)
    if only_set is None:
        failures += _unknown_layout_failures(root, known)
    if active_keys is not None:
        verified &= active_keys
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(sorted(verified)))
    except OSError:
        pass
    return failures
