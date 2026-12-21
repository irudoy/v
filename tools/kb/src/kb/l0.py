"""L0: the machine extraction of each layout, stored in `l0/<layout>/`.

`export` runs the export scripts of `tools/ghidra/` headless against the
program of the layout's L0 image, normalizes the CSV files, writes them with
`manifest.toml`, and reports each function with a `fn` symbol whose entry or
body the export changes. `check_all` is the `l0` check of `kb check`.

Usage: python -m kb.l0 <layout> [--check] [--stage DIR] [--from-stage DIR]
                       [--batch FILE]
                       [--family-draft FILE [--interp-draft FILE]]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import importlib
import io
import os
import queue
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from kb import ghidra_preparation as preparation
from kb import l0_store, lock, repo
from kb._l0_check import (
    Failure,
    _join_failures,
    _normal_cache,
    check_all,
    check_layout,
    inputs,
    merges,
)
from kb._l0_core import (
    ACCESSORS,
    ADDRESS_RE,
    CORE,
    DROPPED,
    ENTRY_RE,
    HEX_RE,
    INTEGER_RE,
    MANIFEST,
    MERGE_HEADER,
    MERGES,
    PROPOSED,
    Census,
    _cell,
    _functions,
    _key,
    _toml_array,
    _toml_string,
    census,
    columns_of,
    expected_files,
    normalize,
    render,
    render_manifest,
    scripts,
)
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from kb.ghidra_preparation import Plan

    SessionJob = tuple[str, list[str], Path]

__all__ = [
    "ACCESSORS",
    "ADDRESS_RE",
    "CORE",
    "DROPPED",
    "ENTRY_RE",
    "HEX_RE",
    "INTEGER_RE",
    "MANIFEST",
    "MERGES",
    "MERGE_HEADER",
    "PROPOSED",
    "Census",
    "Failure",
    "_cell",
    "_functions",
    "_join_failures",
    "_key",
    "_normal_cache",
    "_toml_array",
    "_toml_string",
    "body_changes",
    "build",
    "census",
    "check_all",
    "check_layout",
    "columns_of",
    "compare_dirs",
    "expected_files",
    "export",
    "inputs",
    "main",
    "merges",
    "normalize",
    "output_groups",
    "proposed",
    "render",
    "render_manifest",
    "resolve_program",
    "review",
    "run_sessions",
    "scripts",
    "sessions",
    "stage_jobs",
    "verify_stage",
]


def resolve_program(image: str, root: Path = repo.ROOT) -> tuple[str, str]:
    """Program name and image digest through tools/ghidra/program_name.py."""
    command = [
        sys.executable,
        "-m",
        "tools.ghidra.program_name",
        image,
        "--project-dir",
        _project_dir(),
        "--project-name",
        _project_name(),
    ]
    result = subprocess.run(  # noqa: S603
        command, cwd=root, capture_output=True, text=True, env=_root_env(root), check=False
    )
    if result.returncode != 0:
        raise KbError(result.stderr.strip() or f"program lookup failed for {image}")
    program, sha256 = result.stdout.strip().split("\t")
    return program, sha256


def _root_env(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), env.get("PYTHONPATH")]))
    return env


def _project_dir() -> str:
    return os.environ.get("GHIDRA_PROJECT_DIR", str(Path("~/tools/ghidra-projects").expanduser()))


def _project_name() -> str:
    return os.environ.get("GHIDRA_PROJECT_NAME", "vq-hr")


def output_groups(plan: Census) -> list[tuple[str, ...]]:
    """Files sealed by the core session and every independent census session."""
    return [("program.sha256", *sorted(CORE)), *((Census.file(kernel),) for kernel in plan.kernels)]


def sessions(
    plan: Census,
    stage: str | Path,
    prepared: Plan | None = None,
    root: Path = repo.ROOT,
) -> list[list[str]]:
    """Headless script arguments of every independently prepared session."""
    stage_str = str(stage)
    runs = [
        [
            "-postScript",
            "ProgramSha256.java",
            f"{stage_str}/program.sha256",
            "-postScript",
            "ExportGraph.java",
            stage_str,
            "-postScript",
            "ExportXrefs.java",
            stage_str,
            "-postScript",
            "ExportFunctionSignatures.java",
            stage_str,
        ]
    ]
    # One session per kernel: a function that the resolver recovers in memory
    # must not carry over into the census of another kernel.
    for kernel in plan.kernels:
        arguments = [f"{int(kernel, 16):x}"]
        if kernel in plan.fused:
            arguments.append("fused")
        arguments += [f"{int(helper, 16):x}" for helper in plan.copy_helpers]
        runs.append(["-postScript", "ResolveAccessors.java", stage_str, *arguments])
    if prepared is not None:
        for number, (arguments, outputs) in enumerate(
            zip(runs, output_groups(plan), strict=True), 1
        ):
            wire = Path(stage_str) / f"preparation-{number}.tsv"
            receipt = Path(stage_str) / f"preparation-{number}.json"
            preparation.write_plan(prepared, wire, root)
            runs[number - 1] = preparation.session(prepared, wire, receipt, arguments, outputs)
    return runs


def run_sessions(
    jobs: Sequence[SessionJob],
    root: Path = repo.ROOT,
    workers: int = 1,
    log: Callable[[str], object] = print,
) -> None:
    """Run (program, script arguments, log path) jobs headless.

    With more than one worker, every worker opens its own copy of the project,
    because a Ghidra project admits one process at a time; the sessions are
    read-only, so the copies hold the same programs.
    """
    project_dir, project_name = _project_dir(), _project_name()
    with tempfile.TemporaryDirectory(prefix="kb-l0-projects-") as copies:
        slots: queue.Queue[str] = queue.Queue()
        if workers <= 1:
            slots.put(project_dir)
        else:
            for number in range(workers):
                target = Path(copies) / f"p{number}"
                target.mkdir()
                shutil.copy2(Path(project_dir) / f"{project_name}.gpr", target)
                shutil.copytree(
                    Path(project_dir) / f"{project_name}.rep",
                    target / f"{project_name}.rep",
                )
                slots.put(str(target))

        def run(job: SessionJob) -> tuple[SessionJob, int]:
            program, arguments, log_path = job
            slot = slots.get()
            try:
                command = [
                    str(root / repo.GHIDRA_PIN),
                    slot,
                    project_name,
                    "-process",
                    program,
                    "-noanalysis",
                    "-readOnly",
                    "-scriptPath",
                    str(root / repo.GHIDRA_SCRIPTS),
                    *arguments,
                ]
                result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
                Path(log_path).write_text(result.stdout + result.stderr)
                return job, result.returncode
            finally:
                slots.put(slot)

        failed: list[Path] = []
        with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
            for done, (job, code) in enumerate(pool.map(run, jobs), 1):
                log(f"ghidra session {done}/{len(jobs)}: {Path(job[2]).name} exit {code}")
                if code != 0:
                    failed.append(job[2])
        if failed:
            raise KbError(f"headless Ghidra failed; logs: {', '.join(map(str, failed))}")


def stage_jobs(
    layout: repo.Layout, plan: Census, stage: str | Path, root: Path = repo.ROOT
) -> list[SessionJob]:
    """The headless jobs of one layout; writes program.txt into the stage."""
    program, _ = resolve_program(layout.image, root)
    stage_dir = Path(stage)
    stage_dir.mkdir(parents=True, exist_ok=True)
    (stage_dir / "program.txt").write_text(program + "\n")
    prepared = preparation.plan(layout.id, root, plan.source, layout=layout)
    return [
        (program, arguments, stage_dir / f"session-{number}.log")
        for number, arguments in enumerate(sessions(plan, stage_dir, prepared, root), 1)
    ]


def verify_stage(layout: repo.Layout, stage: str | Path, root: Path = repo.ROOT) -> None:
    recorded = (Path(stage) / "program.sha256").read_text().strip()
    expected = repo.images(root)[layout.image].sha256
    if recorded != expected:
        program = (Path(stage) / "program.txt").read_text().strip()
        raise KbError(
            f"program {program} holds {recorded}; the registered {layout.image} image is {expected}"
        )


def build(
    layout: repo.Layout,
    plan: Census,
    stage: str | Path,
    out_dir: str | Path,
    root: Path = repo.ROOT,
) -> dict[str, object]:
    """Normalize a staged export into `out_dir`, compact references, and write its manifest."""
    stage_dir, target_dir = Path(stage), Path(out_dir)
    catalog = repo.images(root)
    verify_stage(layout, stage_dir, root)
    prepared = preparation.plan(layout.id, root, plan.source, layout=layout)
    preparation.verify_stage(prepared, stage_dir, output_groups(plan), root)
    image_data = catalog[layout.image].path.read_bytes()
    target_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict[str, object]] = {}
    for name in expected_files(plan):
        if name == "function_references.csv":
            continue
        source = stage_dir / name
        if not source.is_file():
            raise KbError(f"{source}: the export lacks {name}; a partial export is refused")
        text, rows = normalize(name, source.read_text(encoding="utf-8"), str(source))
        target = target_dir / name
        target.write_text(text, encoding="utf-8", newline="")
        files[name] = {"sha256": repo.sha256_file(target), "rows": rows}
    ranges = l0_store.read_ranges(target_dir)
    l0_store.validate_ranges_bounds(
        ranges, len(image_data), str(target_dir / "function_ranges.csv")
    )

    ref_source = stage_dir / "function_references.csv"
    if not ref_source.is_file():
        raise KbError(
            f"{ref_source}: the export lacks function_references.csv; a partial export is refused"
        )
    raw_ref_text, _ = normalize(
        "function_references.csv", ref_source.read_text(encoding="utf-8"), str(ref_source)
    )
    raw_rows = [tuple(row) for row in list(csv.reader(io.StringIO(raw_ref_text)))[1:]]
    compacted = l0_store.compact_references(raw_rows, ranges, image_data)
    expanded = l0_store.expand_references_4col(
        compacted,
        ranges,
        image_data,
        need_ordinal=True,
        include_pool_reads=True,
        include_flow_refs=True,
    )
    rebuilt_quads = {(r.func_addr, r.ins_addr, r.ref_addr, r.ref_type) for r in expanded}
    raw_quads = set(raw_rows)
    if rebuilt_quads != raw_quads:
        raise KbError(
            f"{ref_source}: compacted function_references.csv failed round-trip verification "
            f"(missing={len(raw_quads - rebuilt_quads)}, extra={len(rebuilt_quads - raw_quads)})"
        )
    ref_text, ref_rows = normalize(
        "function_references.csv",
        l0_store.render_references_v2_csv(compacted),
        str(ref_source),
    )
    ref_target = target_dir / "function_references.csv"
    ref_target.write_text(ref_text, encoding="utf-8", newline="")
    files["function_references.csv"] = {"sha256": repo.sha256_file(ref_target), "rows": ref_rows}

    manifest: dict[str, object] = {
        "layout": layout.id,
        "image": layout.image,
        "image_sha256": catalog[layout.image].sha256,
        "program": (stage_dir / "program.txt").read_text().strip(),
        "ghidra": repo.ghidra_version(root),
        "census": {
            "interp": plan.interp,
            "kernels": list(plan.kernels),
            "fused": list(plan.fused),
            "copy_helpers": list(plan.copy_helpers),
        },
        "scripts": scripts(root),
        "files": files,
    }
    if prepared is not None:
        preparation.check_exports(prepared, target_dir, root)
        manifest["preparation"] = prepared.manifest
    (target_dir / MANIFEST).write_text(render_manifest(manifest), encoding="utf-8")
    return manifest


def body_changes(
    old: str | Path,
    new: str | Path,
    names: Mapping[int, str],
    *,
    image_data: bytes | None = None,
    root: Path = repo.ROOT,
) -> list[str]:
    """Lines for each entry of `names` ({entry: name}) whose function differs
    between the L0 directories `old` and `new`: the entry is no function entry,
    its size differs, or a new entry lies in its former body."""
    old_sizes, old_bodies = _functions(old, image_data=image_data, root=root)
    new_sizes, new_bodies = _functions(new, image_data=image_data, root=root)
    holders: dict[int, set[int]] = {}
    for entry, body in new_bodies.items():
        for address in body:
            holders.setdefault(address, set()).add(entry)
    added = set(new_sizes) - set(old_sizes)
    lines: list[str] = []
    for entry in sorted(set(names) & set(old_sizes)):
        label = f"{entry:08x} {names[entry]}"
        if entry not in new_sizes:
            where = ", ".join(f"{owner:08x}" for owner in sorted(holders.get(entry, ())))
            lines.append(
                f"{label}: no function entry; the instruction lies in {where or 'no function'}"
            )
            continue
        parts: list[str] = []
        if new_sizes[entry] != old_sizes[entry]:
            parts.append(f"size {old_sizes[entry]} -> {new_sizes[entry]}")
        inside = sorted(added & old_bodies.get(entry, set()))
        if inside:
            parts.append(
                "new entries in the former body: "
                + ", ".join(f"{address:08x}" for address in inside)
            )
        if parts:
            lines.append(f"{label}: " + "; ".join(parts))
    return lines


def review(layout_id: str, old: str | Path, new: str | Path, root: Path = repo.ROOT) -> list[str]:
    """`body_changes` for the functions with a `fn` symbol of the layout."""
    kb_compile = importlib.import_module("kb.compile")
    try:
        model = kb_compile.cached(root)
    except KbError as error:
        return [f"the model does not compile, so no function is compared: {error}"]
    names: dict[int, str] = {}
    for key, symbol in model.symbols.items():
        if key.layout == layout_id and key.kind == "fn":
            names[key.address] = symbol.meaning.key if symbol.meaning is not None else key.key
    image_data = repo.images(root)[repo.layout(layout_id, root).image].path.read_bytes()
    return body_changes(old, new, names, image_data=image_data, root=root)


def proposed(
    layout_id: str,
    batch: str | Path,
    root: Path = repo.ROOT,
    log: Callable[[str], object] = print,
) -> str:
    """The census registry of a layout that the native batch file `batch`
    renders, planned as `kb apply --dry-run` plans the batch; nothing is
    written."""
    kb_write = importlib.import_module("kb.write")
    interp = census(layout_id, root).interp
    return str(kb_write.registries(kb_write.read_batch(Path(batch)), root, log)[interp])


def _draft_layout(layout_id: str, family_draft: Path, root: Path) -> repo.Layout:
    kb_family = importlib.import_module("kb.family")
    layout = kb_family.draft_layout(layout_id, family_draft, root)
    if not isinstance(layout, repo.Layout):
        raise KbError(f"{family_draft}: invalid drafted layout for {layout_id}")
    return layout


def _prepare_batch_source(
    layout_id: str,
    batch: str | Path,
    staged: Path,
    *,
    from_stage: bool,
    root_and_log: tuple[Path, Callable[[str], object]],
) -> Path:
    root, log = root_and_log
    source = staged / PROPOSED
    text = proposed(layout_id, batch, root, log)
    if from_stage:
        if not source.is_file() or source.read_bytes() != text.encode("utf-8"):
            raise KbError(
                f"{source}: the stage holds the census registry of another change than {batch}"
            )
    else:
        staged.mkdir(parents=True, exist_ok=True)
        source.write_bytes(text.encode("utf-8"))
    return source


def _promote_export(
    layout: repo.Layout,
    built: Path,
    target: Path,
    *,
    family_draft: Path | None,
    root: Path,
) -> None:
    if family_draft is None:
        preparation.promote_directory(built, target)
        return
    with lock.held(root):
        if _draft_layout(layout.id, family_draft, root) != layout:
            raise KbError("the proposed layout changed during export", code=6)
        preparation.promote_directory(built, target)


def export(  # noqa: PLR0913
    layout_id: str,
    *,
    check: bool = False,
    stage: str | Path | None = None,
    from_stage: str | Path | None = None,
    workers: int = 1,
    batch: str | Path | None = None,
    family_draft: str | Path | None = None,
    interp_draft: str | Path | None = None,
    root: Path = repo.ROOT,
    log: Callable[[str], object] = print,
) -> bool:
    """Export one layout into l0/<layout>/, or compare a fresh export with it.
    Each function with a `fn` symbol whose entry or body the export changes
    is logged as a `review:` line. With `batch`, a native batch file, the
    census follows the registry that the batch renders, which the stage keeps
    as PROPOSED, so the L0 holds every census that the batch plans before
    `kb apply` writes it."""
    draft_path = Path(family_draft) if family_draft is not None else None
    layout = (
        repo.layout(layout_id, root)
        if draft_path is None
        else _draft_layout(layout_id, draft_path, root)
    )
    if interp_draft is not None and (draft_path is None or batch is not None):
        raise KbError("an interpolation draft requires a family draft and no batch", code=2)
    if draft_path is not None and batch is not None:
        raise KbError("use an interpolation draft to export a proposed family", code=2)
    with tempfile.TemporaryDirectory(prefix=f"kb-l0-{layout_id}-") as scratch:
        scratch_dir = Path(scratch)
        staged = Path(from_stage or stage or scratch_dir / "stage")
        source: Path | None = Path(interp_draft) if interp_draft is not None else None
        if batch is not None:
            source = _prepare_batch_source(
                layout_id, batch, staged, from_stage=bool(from_stage), root_and_log=(root, log)
            )
        plan = census(layout_id, root, source)
        if batch is not None:
            added = sorted(set(plan.kernels) - set(census(layout_id, root).kernels))
            log(
                f"census of {batch}: {len(plan.kernels)} kernels; new: {', '.join(added) or 'none'}"
            )
        if from_stage is None or not from_stage:
            run_sessions(stage_jobs(layout, plan, staged, root), root, workers, log)
        built = scratch_dir / "l0"
        build(layout, plan, staged, built, root)
        target = root / repo.L0 / layout_id
        if (
            draft_path is None
            and (target / "funcs.csv").is_file()
            and (target / "function_ranges.csv").is_file()
        ):
            for line in review(layout_id, target, built, root):
                log(f"review: {line}")
        if check:
            differences = compare_dirs(built, target)
            for line in differences:
                log(f"differs: {line}")
            return not differences
        _promote_export(layout, built, target, family_draft=draft_path, root=root)
        log(f"wrote {target.relative_to(root)}")
        return True


def compare_dirs(left: str | Path, right: str | Path) -> list[str]:
    left_dir, right_dir = Path(left), Path(right)
    names = {path.name for path in left_dir.iterdir()}
    if right_dir.is_dir():
        names |= {path.name for path in right_dir.iterdir()}
    differences: list[str] = []
    for name in sorted(names):
        a, b = left_dir / name, right_dir / name
        if not a.exists() or not b.exists() or a.read_bytes() != b.read_bytes():
            differences.append(name)
    return differences


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the L0 of one layout.")
    parser.add_argument("layout")
    parser.add_argument(
        "--check", action="store_true", help="export into a temporary directory and compare"
    )
    parser.add_argument("--stage", help="keep the raw export in this directory")
    parser.add_argument("--from-stage", help="normalize a raw export instead of running Ghidra")
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="parallel headless sessions, each on a copy of the project",
    )
    parser.add_argument(
        "--batch",
        help="plan the census from the registry that this kb batch file "
        "renders, before kb apply writes the batch",
    )
    parser.add_argument("--family-draft", help="a proposed family from kb family new --draft")
    parser.add_argument("--interp-draft", help="a proposed interpolation registry for that layout")
    args = parser.parse_args(argv)
    try:
        same = export(
            args.layout,
            check=args.check,
            stage=args.stage,
            from_stage=args.from_stage,
            workers=args.jobs,
            batch=args.batch,
            family_draft=args.family_draft,
            interp_draft=args.interp_draft,
        )
    except (KbError, OSError) as error:
        sys.stderr.write(f"error: {error}\n")
        code = getattr(error, "code", 1)
        return code if isinstance(code, int) else 1
    if args.check:
        sys.stdout.write(f"l0 {args.layout}: {'identical' if same else 'differs'}\n")
        return 0 if same else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
