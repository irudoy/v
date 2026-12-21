"""Verification checks and merge-registry helpers for L0 exports."""

import csv
from dataclasses import dataclass
import json
import tomllib

from kb import repo


@dataclass(frozen=True)
class Failure:
    path: str
    key: str
    message: str
    fix: str

    def __str__(self):
        return f"{self.path}: {self.key}: {self.message} ({self.fix})"


def _normal_cache(root):
    path = root / repo.STATE / "cache" / "l0-normal.json"
    try:
        return path, set(json.loads(path.read_text()))
    except (OSError, ValueError):
        return path, set()


def check_layout(layout, root=repo.ROOT, verified=None, *, census_plan=None, active_keys=None):
    """Failures of one layout's L0 against its manifest, the pins, and the catalog."""
    from kb import l0

    base = root / l0.repo.L0 / layout.id
    shown = f"{l0.repo.L0}/{layout.id}"
    export_cmd = f"tools/ghidra/export-l0.sh {layout.id}"
    failures = []

    def fail(path, key, message, fix=export_cmd):
        failures.append(l0.Failure(path, key, message, fix))

    manifest_path = base / l0.MANIFEST
    if not manifest_path.is_file():
        fail(f"{shown}/{l0.MANIFEST}", "layout", "the layout has no L0 export")
        return failures
    try:
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        fail(f"{shown}/{l0.MANIFEST}", "syntax", str(error))
        return failures
    where = f"{shown}/{l0.MANIFEST}"
    catalog = l0.repo.images(root)
    if manifest.get("layout") != layout.id:
        fail(where, "layout", f"names {manifest.get('layout')!r}")
    if manifest.get("image") != layout.image:
        fail(where, "image", f"names {manifest.get('image')!r}, the L0 image is {layout.image}")
    elif manifest.get("image_sha256") != catalog[layout.image].sha256:
        fail(where, "image_sha256", "differs from the image catalog")
    if manifest.get("ghidra") != l0.repo.ghidra_version(root):
        fail(
            where,
            "ghidra",
            f"{manifest.get('ghidra')!r} differs from the pin "
            f"{l0.repo.ghidra_version(root)} in {l0.repo.GHIDRA_PIN}",
        )
    current = l0.scripts(root)
    recorded = manifest.get("scripts", {})
    for script in sorted(set(current) | set(recorded)):
        if recorded.get(script) != current.get(script):
            fail(where, f"scripts.{script}", "the export script changed since the export")
    plan = census_plan if census_plan is not None else l0.census(layout.id, root)
    expected_census = {
        "interp": plan.interp,
        "kernels": list(plan.kernels),
        "fused": list(plan.fused),
        "copy_helpers": list(plan.copy_helpers),
    }
    if manifest.get("census") != expected_census:
        fail(where, "census", f"differs from {l0.repo.CONFIG} and {plan.interp}")
    listed = manifest.get("files", {})
    present = {path.name for path in base.iterdir() if path.name != l0.MANIFEST}
    wanted = set(l0.expected_files(plan))
    for name in sorted(wanted - set(listed)):
        fail(where, f"files.{name}", "the manifest lacks a required file")
    for name in sorted(present - set(listed)):
        fail(f"{shown}/{name}", "file", "the manifest does not list the file")
    for name in sorted(set(listed) - wanted):
        fail(where, f"files.{name}", "the file is not part of the layout's L0")
    valid_files = set()
    for name in sorted(set(listed) & present):
        path = base / name
        digest = l0.repo.sha256_file(path)
        if digest != listed[name].get("sha256"):
            fail(f"{shown}/{name}", "sha256", "differs from the manifest")
            continue
        if verified is not None and digest in verified:
            if active_keys is not None:
                active_keys.add(digest)
            valid_files.add(name)
            continue
        text = path.read_bytes().decode("utf-8")
        try:
            normal, rows = l0.normalize(name, text, f"{shown}/{name}")
        except l0.KbError as error:
            fail(f"{shown}/{name}", "normal-form", str(error))
            continue
        if normal != text:
            fail(f"{shown}/{name}", "normal-form", "the file is not in normal form")
        elif rows != listed[name].get("rows"):
            fail(
                f"{shown}/{name}",
                "rows",
                f"{rows} rows, the manifest lists {listed[name].get('rows')}",
            )
        else:
            valid_files.add(name)
            if verified is not None:
                verified.add(digest)
            if active_keys is not None:
                active_keys.add(digest)
    for name in sorted(set(listed) - present):
        fail(f"{shown}/{name}", "file", "the file is missing")

    image_data = None
    ranges = None
    ranges_ok = False
    image_sha = catalog[layout.image].sha256
    if "function_ranges.csv" in valid_files:
        ranges_key = f"v2:ranges:{listed['function_ranges.csv']['sha256']}:{image_sha}"
        if verified is not None and ranges_key in verified:
            ranges_ok = True
            if active_keys is not None:
                active_keys.add(ranges_key)
        else:
            try:
                image_data = catalog[layout.image].path.read_bytes()
                ranges = l0.l0_store.read_ranges(base)
                l0.l0_store.validate_ranges_bounds(
                    ranges, len(image_data), f"{shown}/function_ranges.csv"
                )
            except (l0.l0_store.L0StoreError, OSError) as error:
                fail(f"{shown}/function_ranges.csv", "ranges", str(error))
            else:
                ranges_ok = True
                if verified is not None:
                    verified.add(ranges_key)
                if active_keys is not None:
                    active_keys.add(ranges_key)

    if ranges_ok and "function_references.csv" in valid_files:
        refs_key = (
            f"v2:refs:{listed['function_references.csv']['sha256']}:"
            f"{listed['function_ranges.csv']['sha256']}:{image_sha}"
        )
        if verified is not None and refs_key in verified:
            if active_keys is not None:
                active_keys.add(refs_key)
        else:
            try:
                if image_data is None:
                    image_data = catalog[layout.image].path.read_bytes()
                if ranges is None:
                    ranges = l0.l0_store.read_ranges(base)
                compact_errors = l0.l0_store.check_compact_references(base, ranges, image_data)
            except (l0.l0_store.L0StoreError, OSError) as error:
                fail(f"{shown}/function_references.csv", "compact", str(error))
            else:
                if compact_errors:
                    fail(f"{shown}/function_references.csv", "compact", compact_errors[0])
                else:
                    if verified is not None:
                        verified.add(refs_key)
                    if active_keys is not None:
                        active_keys.add(refs_key)

    failures += l0._join_failures(
        layout,
        base,
        present,
        root,
        image_data=image_data,
        ranges_ok=ranges_ok and "funcs.csv" in valid_files,
    )
    try:
        prepared = l0.preparation.plan(layout.id, root, plan.source, layout=layout)
        expected_preparation = prepared.manifest if prepared is not None else None
        if manifest.get("preparation") != expected_preparation:
            fail(where, "preparation", "the preparation inputs differ from the accepted export")
        if prepared is not None and set(l0.CORE) <= present:
            l0.preparation.check_exports(prepared, base, root)
    except (l0.KbError, OSError, ValueError, KeyError) as error:
        fail(where, "preparation", str(error))
    return failures


def merges(layout_id, root=repo.ROOT):
    """(entry, fragment) pairs of `tools/ghidra/merges/<layout>.csv`: the
    fragments that MergeFuncs.java joins into the function of each entry."""
    from kb import l0

    path = root / l0.MERGES / f"{layout_id}.csv"
    if not path.is_file():
        return []
    shown = (l0.MERGES / path.name).as_posix()
    lines = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    reader = csv.reader(lines)
    if tuple(next(reader, ())) != l0.MERGE_HEADER:
        raise l0.KbError(f"{shown}: the header must be {','.join(l0.MERGE_HEADER)}")
    pairs, seen = [], set()
    for row in reader:
        if len(row) != 3 or not all(l0.ENTRY_RE.fullmatch(cell) for cell in row[:2]):
            raise l0.KbError(
                f"{shown}: {','.join(row)}: expected entry,fragment,note with "
                "eight-digit addresses and no comma in the note"
            )
        entry, fragment = int(row[0], 16), int(row[1], 16)
        if fragment in seen or fragment == entry:
            raise l0.KbError(f"{shown}: {row[1]}: a fragment joins one other function")
        seen.add(fragment)
        pairs.append((entry, fragment))
    return pairs


def _join_failures(layout, base, present, root, image_data=None, ranges_ok=True):
    """Each join of the merge registry of a layout that its L0 lacks."""
    from kb import l0

    registry = (l0.MERGES / f"{layout.id}.csv").as_posix()
    fix = (
        f"run MergeFuncs.java with {registry} on the program, then "
        f"tools/ghidra/export-l0.sh {layout.id}"
    )
    try:
        joins = l0.merges(layout.id, root)
    except l0.KbError as error:
        return [l0.Failure(registry, "syntax", str(error), "correct the registry")]
    if not joins or not ranges_ok or not {"funcs.csv", "function_ranges.csv"} <= present:
        return []
    try:
        if image_data is None:
            image_data = l0.repo.images(root)[layout.image].path.read_bytes()
        sizes, bodies = l0._functions(base, image_data=image_data, root=root)
    except (l0.l0_store.L0StoreError, OSError):
        return []
    failures = []
    for entry, fragment in joins:
        if entry not in sizes:
            failures.append(
                l0.Failure(
                    registry, f"{entry:08x}", "the entry is no function entry of the L0", fix
                )
            )
        elif fragment in sizes:
            failures.append(
                l0.Failure(
                    registry,
                    f"{fragment:08x}",
                    f"the fragment of {entry:08x} is a function entry of the L0",
                    fix,
                )
            )
        elif fragment not in bodies.get(entry, set()):
            failures.append(
                l0.Failure(
                    registry,
                    f"{fragment:08x}",
                    f"the fragment lies outside the body of {entry:08x}",
                    fix,
                )
            )
    return failures


def inputs(root=repo.ROOT):
    """The files that the `l0` check reads: every file under `l0/`, the image
    catalog, the layouts, the configuration, the Ghidra pin, the export
    scripts, the census registries, and the join registries."""
    from kb import l0

    config = l0.repo.config(root)
    found = {
        path.relative_to(root).as_posix()
        for path in (root / l0.repo.L0).rglob("*")
        if path.is_file()
    }
    found.update(
        path.as_posix()
        for path in (l0.repo.CATALOG, l0.repo.HOMOLOGY, l0.repo.CONFIG, l0.repo.GHIDRA_PIN)
    )
    found.update((l0.repo.GHIDRA_SCRIPTS / name).as_posix() for name in config["l0"]["scripts"])
    found.update(settings["interp"] for settings in config["l0"].get("census", {}).values())
    found.update((l0.MERGES / path.name).as_posix() for path in (root / l0.MERGES).glob("*.csv"))
    found.update(l0.preparation.inputs(root))
    return sorted(found)


def check_all(root=repo.ROOT, only=None):
    """The `l0` check over every layout, or over the layout ids in `only`."""
    from kb import l0

    cache_path, verified = l0._normal_cache(root)
    failures = []
    known = l0.repo.layouts(root)
    l0_known = {lid for lid, info in known.items() if l0.repo.has_l0(info)}
    active_keys = set() if (only is None or l0_known <= set(only)) else None
    for layout in known.values():
        if only is None or layout.id in only:
            failures += l0.check_layout(layout, root, verified, active_keys=active_keys)
    base = root / l0.repo.L0
    if only is None and base.is_dir():
        for path in sorted(base.iterdir()):
            if path.name not in known:
                failures.append(
                    l0.Failure(
                        f"{l0.repo.L0}/{path.name}",
                        "layout",
                        "the directory is not a layout of rom-images/homology.toml",
                        "remove it or declare the layout",
                    )
                )
    if only is None and (root / l0.MERGES).is_dir():
        for path in sorted((root / l0.MERGES).glob("*.csv")):
            if path.stem not in known:
                failures.append(
                    l0.Failure(
                        (l0.MERGES / path.name).as_posix(),
                        "layout",
                        "the registry is not of a layout of rom-images/homology.toml",
                        "remove it or declare the layout",
                    )
                )
    if only is None:
        for path in sorted((root / l0.preparation.SEEDS).glob("*.toml")):
            if path.stem not in known:
                failures.append(
                    l0.Failure(
                        path.relative_to(root).as_posix(),
                        "layout",
                        "the preparation registry names an unknown layout",
                        "declare its layout or remove the registry",
                    )
                )
    if active_keys is not None:
        verified &= active_keys
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(sorted(verified)))
    except OSError:
        pass
    return failures
