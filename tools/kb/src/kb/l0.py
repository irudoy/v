"""L0: the machine extraction of each layout, stored in `l0/<layout>/`.

`export` runs the export scripts of `tools/ghidra/` headless against the
program of the layout's L0 image, normalizes the CSV files, writes them with
`manifest.toml`, and reports each function with a `fn` symbol whose entry or
body the export changes. `check_all` is the `l0` check of `kb check`.

Usage: python -m kb.l0 <layout> [--check] [--stage DIR] [--from-stage DIR]
                       [--batch FILE]
                       [--family-draft FILE [--interp-draft FILE]]
"""

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from kb import ghidra_preparation as preparation
from kb import l0_store, lock, repo
from kb.repo import KbError

# Column types: `a` address, `i` decimal integer, `b` boolean, `h` hexadecimal
# bytes, `s` text; `?` allows an empty cell.
CORE = {
    "funcs.csv": (
        ("addr", "a"),
        ("size", "i"),
        ("is_thunk", "b"),
        ("is_external", "b"),
    ),
    "calls.csv": (("src", "a"), ("dst", "a")),
    "xrefs.csv": (("func_addr", "a"), ("periph_addr", "a"), ("kind", "s")),
    "function_signatures.csv": (
        ("addr", "a"),
        ("size", "i"),
        ("instructions", "i"),
        ("exact_sha256", "h"),
        ("mnemonic_sha256", "h"),
        ("shape_sha256", "h"),
    ),
    "function_ranges.csv": (
        ("func_addr", "a"),
        ("start", "a"),
        ("len", "i"),
    ),
    "function_references.csv": (
        ("func_addr", "a"),
        ("ins_addr", "a"),
        ("ref_addr", "a"),
        ("ref_type", "s"),
    ),
}
ACCESSORS = (
    ("kernel", "a"),
    ("wrapper", "a"),
    ("slot", "a?"),
    ("accessor", "a?"),
    ("callsite", "a"),
    ("func", "s"),
    ("bt_r4", "a?"),
    ("bt_r5", "a?"),
    ("bt_r6", "a?"),
    ("df_r4", "a?"),
    ("df_r5", "a?"),
    ("df_r6", "a?"),
    ("df_r7", "a?"),
    ("k4", "s"),
    ("k5", "s"),
    ("k6", "s"),
    ("k7", "s"),
    ("verdict", "s"),
    ("branch", "i?"),
)
# Export columns that L0 leaves out: RenameFuncs.java writes project names
# into programs, and names come from L1.
DROPPED = {"funcs.csv": {"name"}}
MANIFEST = "manifest.toml"
# The file of a raw stage that holds the census registry that the batch of
# the export renders.
PROPOSED = "proposed.interp.csv"
# The fragments that MergeFuncs.java joins into their functions, per layout.
MERGES = Path("tools/ghidra/merges")
MERGE_HEADER = ("entry", "fragment", "note")
ENTRY_RE = re.compile(r"[0-9a-f]{8}")
ADDRESS_RE = re.compile(r"[0-9a-fA-F]{1,8}")
HEX_RE = re.compile(r"[0-9a-fA-F]+")
INTEGER_RE = re.compile(r"-?[0-9]+")


@dataclass(frozen=True)
class Census:
    """The accessor census of a layout: one ResolveAccessors run per kernel."""

    interp: str
    kernels: tuple
    fused: tuple
    copy_helpers: tuple
    # The file that holds the rows of the plan in place of the registry
    # `interp`: the registry that a proposed change renders.
    source: Path | None = None

    @staticmethod
    def file(kernel):
        return f"accessors.{int(kernel, 16):x}.csv"


def census(layout_id, root=repo.ROOT, source=None):
    """The census plan of a layout from the configuration and its registry,
    or from `source`, the registry of the layout that a proposed change
    renders."""
    settings = repo.config(root).get("l0", {}).get("census", {}).get(layout_id)
    if settings is None:
        raise KbError(f"{repo.CONFIG}: [l0.census.{layout_id}] is missing")
    interp = settings["interp"]
    kernels, fused = set(), set()
    with Path(source or root / interp).open(newline="", encoding="utf-8") as rows:
        for row in csv.DictReader(rows):
            kernel = f"{int(row['kernel'], 16):08x}"
            kernels.add(kernel)
            if int(row["wrapper"], 16) == int(row["kernel"], 16):
                fused.add(kernel)
    helpers = tuple(f"{int(value, 16):08x}" for value in settings.get("copy_helpers", ()))
    return Census(interp, tuple(sorted(kernels)), tuple(sorted(fused)), helpers, source)


def expected_files(plan):
    return sorted(set(CORE) | {Census.file(kernel) for kernel in plan.kernels})


def columns_of(name):
    return ACCESSORS if name.startswith("accessors.") else CORE[name]


def _cell(kind, text, where):
    optional = kind.endswith("?")
    base = kind.rstrip("?")
    if text == "":
        if optional or base == "s":
            return ""
        raise KbError(f"{where}: empty cell")
    if base == "a":
        if not ADDRESS_RE.fullmatch(text):
            raise KbError(f"{where}: {text!r} is not an address")
        return f"{int(text, 16):08x}"
    if base == "i":
        if not INTEGER_RE.fullmatch(text):
            raise KbError(f"{where}: {text!r} is not an integer")
        return str(int(text))
    if base == "b":
        if text not in ("true", "false"):
            raise KbError(f"{where}: {text!r} is not a boolean")
        return text
    if base == "h":
        if not HEX_RE.fullmatch(text):
            raise KbError(f"{where}: {text!r} is not hexadecimal")
        return text.lower()
    return text


def _key(columns, row):
    key = []
    for (_, kind), value in zip(columns, row):
        base = kind.rstrip("?")
        if value == "":
            key.append((0, 0 if base in "ai" else ""))
        elif base == "a":
            key.append((1, int(value, 16)))
        elif base == "i":
            key.append((1, int(value)))
        else:
            key.append((1, value))
    return tuple(key)


def render(columns, rows):
    """The normal form: one header, minimal quoting, LF, unique sorted rows."""
    unique = sorted(set(rows), key=lambda row: _key(columns, row))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([name for name, _ in columns])
    writer.writerows(unique)
    return out.getvalue(), len(unique)


def normalize(name, text, where):
    """Normalize the rows of one export file; returns (text, rows)."""
    columns = columns_of(name)
    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, None)
    if header is None:
        raise KbError(f"{where}: empty file")
    wanted = [column for column, _ in columns]
    extra = set(header) - set(wanted) - DROPPED.get(name, set())
    missing = set(wanted) - set(header)
    if extra or missing:
        raise KbError(f"{where}: columns differ; missing={sorted(missing)} extra={sorted(extra)}")
    index = [header.index(column) for column in wanted]
    rows = []
    for number, raw in enumerate(reader, 2):
        if len(raw) != len(header):
            raise KbError(f"{where}:{number}: {len(raw)} cells, header has {len(header)}")
        rows.append(
            tuple(
                _cell(kind, raw[position], f"{where}:{number}:{column}")
                for (column, kind), position in zip(columns, index)
            )
        )
    return render(columns, rows)


def _toml_string(value):
    return json.dumps(value, ensure_ascii=False)


def _toml_array(key, values):
    inline = f"{key} = [{', '.join(_toml_string(value) for value in values)}]"
    if len(inline) <= 78:
        return inline + "\n"
    body = "".join(f"    {_toml_string(value)},\n" for value in values)
    return f"{key} = [\n{body}]\n"


def render_manifest(manifest):
    lines = [
        f"layout = {_toml_string(manifest['layout'])}\n",
        f"image = {_toml_string(manifest['image'])}\n",
        f"image_sha256 = {_toml_string(manifest['image_sha256'])}\n",
        f"program = {_toml_string(manifest['program'])}\n",
        f"ghidra = {_toml_string(manifest['ghidra'])}\n",
        "\n[census]\n",
        f"interp = {_toml_string(manifest['census']['interp'])}\n",
        _toml_array("kernels", manifest["census"]["kernels"]),
        _toml_array("fused", manifest["census"]["fused"]),
        _toml_array("copy_helpers", manifest["census"]["copy_helpers"]),
        "\n[scripts]\n",
    ]
    lines += [
        f"{_toml_string(script)} = {_toml_string(digest)}\n"
        for script, digest in sorted(manifest["scripts"].items())
    ]
    if "preparation" in manifest:
        lines += ["\n[preparation]\n", "schema_version = 1\n", "\n[preparation.inputs]\n"]
        lines += [
            f"{_toml_string(path)} = {_toml_string(digest)}\n"
            for path, digest in sorted(manifest["preparation"]["inputs"].items())
        ]
    for name, entry in sorted(manifest["files"].items()):
        lines.append(f"\n[files.{_toml_string(name)}]\n")
        lines.append(f"sha256 = {_toml_string(entry['sha256'])}\n")
        lines.append(f"rows = {entry['rows']}\n")
    return "".join(lines)


def scripts(root=repo.ROOT):
    names = repo.config(root)["l0"]["scripts"]
    return {name: repo.sha256_file(root / repo.GHIDRA_SCRIPTS / name) for name in names}


def resolve_program(image, root=repo.ROOT):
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
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, env=_root_env(root))
    if result.returncode != 0:
        raise KbError(result.stderr.strip() or f"program lookup failed for {image}")
    program, sha256 = result.stdout.strip().split("\t")
    return program, sha256


def _root_env(root):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), env.get("PYTHONPATH")]))
    return env


def _project_dir():
    return os.environ.get("GHIDRA_PROJECT_DIR", os.path.expanduser("~/tools/ghidra-projects"))


def _project_name():
    return os.environ.get("GHIDRA_PROJECT_NAME", "vq-hr")


def output_groups(plan):
    """Files sealed by the core session and every independent census session."""
    return [("program.sha256", *sorted(CORE)), *((Census.file(kernel),) for kernel in plan.kernels)]


def sessions(plan, stage, prepared=None, root=repo.ROOT):
    """Headless script arguments of every independently prepared session."""
    stage = str(stage)
    runs = [
        [
            "-postScript",
            "ProgramSha256.java",
            f"{stage}/program.sha256",
            "-postScript",
            "ExportGraph.java",
            stage,
            "-postScript",
            "ExportXrefs.java",
            stage,
            "-postScript",
            "ExportFunctionSignatures.java",
            stage,
        ]
    ]
    # One session per kernel: a function that the resolver recovers in memory
    # must not carry over into the census of another kernel.
    for kernel in plan.kernels:
        arguments = [f"{int(kernel, 16):x}"]
        if kernel in plan.fused:
            arguments.append("fused")
        arguments += [f"{int(helper, 16):x}" for helper in plan.copy_helpers]
        runs.append(["-postScript", "ResolveAccessors.java", stage, *arguments])
    if prepared is not None:
        for number, (arguments, outputs) in enumerate(zip(runs, output_groups(plan)), 1):
            wire = Path(stage) / f"preparation-{number}.tsv"
            receipt = Path(stage) / f"preparation-{number}.json"
            preparation.write_plan(prepared, wire, root)
            runs[number - 1] = preparation.session(prepared, wire, receipt, arguments, outputs)
    return runs


def run_sessions(jobs, root=repo.ROOT, workers=1, log=print):
    """Run (program, script arguments, log path) jobs headless.

    With more than one worker, every worker opens its own copy of the project,
    because a Ghidra project admits one process at a time; the sessions are
    read-only, so the copies hold the same programs.
    """
    import concurrent.futures
    import queue

    project_dir, project_name = _project_dir(), _project_name()
    with tempfile.TemporaryDirectory(prefix="kb-l0-projects-") as copies:
        slots = queue.Queue()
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

        def run(job):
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
                result = subprocess.run(command, capture_output=True, text=True)
                Path(log_path).write_text(result.stdout + result.stderr)
                return job, result.returncode
            finally:
                slots.put(slot)

        failed = []
        with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
            for done, (job, code) in enumerate(pool.map(run, jobs), 1):
                log(f"ghidra session {done}/{len(jobs)}: {Path(job[2]).name} exit {code}")
                if code != 0:
                    failed.append(job[2])
        if failed:
            raise KbError(f"headless Ghidra failed; logs: {', '.join(map(str, failed))}")


def stage_jobs(layout, plan, stage, root=repo.ROOT):
    """The headless jobs of one layout; writes program.txt into the stage."""
    program, _ = resolve_program(layout.image, root)
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    (stage / "program.txt").write_text(program + "\n")
    prepared = preparation.plan(layout.id, root, plan.source, layout=layout)
    return [
        (program, arguments, stage / f"session-{number}.log")
        for number, arguments in enumerate(sessions(plan, stage, prepared, root), 1)
    ]


def verify_stage(layout, stage, root=repo.ROOT):
    recorded = (Path(stage) / "program.sha256").read_text().strip()
    expected = repo.images(root)[layout.image].sha256
    if recorded != expected:
        program = (Path(stage) / "program.txt").read_text().strip()
        raise KbError(
            f"program {program} holds {recorded}; the registered {layout.image} image is {expected}"
        )


def build(layout, plan, stage, out_dir, root=repo.ROOT):
    """Normalize a staged export into `out_dir`, compact references, and write its manifest."""
    stage, out_dir = Path(stage), Path(out_dir)
    catalog = repo.images(root)
    verify_stage(layout, stage, root)
    prepared = preparation.plan(layout.id, root, plan.source, layout=layout)
    preparation.verify_stage(prepared, stage, output_groups(plan), root)
    image_data = catalog[layout.image].path.read_bytes()
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    expected = expected_files(plan)
    for name in expected:
        if name == "function_references.csv":
            continue
        source = stage / name
        if not source.is_file():
            raise KbError(f"{source}: the export lacks {name}; a partial export is refused")
        text, rows = normalize(name, source.read_text(encoding="utf-8"), str(source))
        target = out_dir / name
        target.write_text(text, encoding="utf-8", newline="")
        files[name] = {"sha256": repo.sha256_file(target), "rows": rows}
    ranges = l0_store.read_ranges(out_dir)
    l0_store.validate_ranges_bounds(ranges, len(image_data), str(out_dir / "function_ranges.csv"))

    ref_source = stage / "function_references.csv"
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
    ref_target = out_dir / "function_references.csv"
    ref_target.write_text(ref_text, encoding="utf-8", newline="")
    files["function_references.csv"] = {"sha256": repo.sha256_file(ref_target), "rows": ref_rows}

    manifest = {
        "layout": layout.id,
        "image": layout.image,
        "image_sha256": catalog[layout.image].sha256,
        "program": (stage / "program.txt").read_text().strip(),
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
        preparation.check_exports(prepared, out_dir, root)
        manifest["preparation"] = prepared.manifest
    (out_dir / MANIFEST).write_text(render_manifest(manifest), encoding="utf-8")
    return manifest


def _functions(base, *, image_data=None, root=repo.ROOT):
    """{entry: size} and {entry: instruction addresses} of an L0 directory."""
    with (Path(base) / "funcs.csv").open(newline="", encoding="utf-8") as source:
        sizes = {int(row["addr"], 16): int(row["size"]) for row in csv.DictReader(source)}
    bodies = {
        entry: set(addrs)
        for entry, addrs in l0_store.bodies_from_dir(base, image_data=image_data, root=root).items()
    }
    return sizes, bodies


def body_changes(old, new, names, *, image_data=None, root=repo.ROOT):
    """Lines for each entry of `names` ({entry: name}) whose function differs
    between the L0 directories `old` and `new`: the entry is no function entry,
    its size differs, or a new entry lies in its former body."""
    old_sizes, old_bodies = _functions(old, image_data=image_data, root=root)
    new_sizes, new_bodies = _functions(new, image_data=image_data, root=root)
    holders = {}
    for entry, body in new_bodies.items():
        for address in body:
            holders.setdefault(address, set()).add(entry)
    added = set(new_sizes) - set(old_sizes)
    lines = []
    for entry in sorted(set(names) & set(old_sizes)):
        label = f"{entry:08x} {names[entry]}"
        if entry not in new_sizes:
            where = ", ".join(f"{owner:08x}" for owner in sorted(holders.get(entry, ())))
            lines.append(
                f"{label}: no function entry; the instruction lies in {where or 'no function'}"
            )
            continue
        parts = []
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


def review(layout_id, old, new, root=repo.ROOT):
    """`body_changes` for the functions with a `fn` symbol of the layout."""
    from kb import compile  # the compiler reads L0 through the adapters

    try:
        model = compile.cached(root)
    except KbError as error:
        return [f"the model does not compile, so no function is compared: {error}"]
    names = {}
    for key, symbol in model.symbols.items():
        if key.layout == layout_id and key.kind == "fn":
            names[key.address] = symbol.meaning.key if symbol.meaning is not None else key.key
    image_data = repo.images(root)[repo.layout(layout_id, root).image].path.read_bytes()
    return body_changes(old, new, names, image_data=image_data, root=root)


def proposed(layout_id, batch, root=repo.ROOT, log=print):
    """The census registry of a layout that the native batch file `batch`
    renders, planned as `kb apply --dry-run` plans the batch; nothing is
    written."""
    from kb import write

    interp = census(layout_id, root).interp
    return write.registries(write.read_batch(Path(batch)), root, log)[interp]


def export(
    layout_id,
    *,
    check=False,
    stage=None,
    from_stage=None,
    workers=1,
    batch=None,
    family_draft=None,
    interp_draft=None,
    root=repo.ROOT,
    log=print,
):
    """Export one layout into l0/<layout>/, or compare a fresh export with it.
    Each function with a `fn` symbol whose entry or body the export changes
    is logged as a `review:` line. With `batch`, a native batch file, the
    census follows the registry that the batch renders, which the stage keeps
    as PROPOSED, so the L0 holds every census that the batch plans before
    `kb apply` writes it."""
    if family_draft is None:
        layout = repo.layout(layout_id, root)
    else:
        from kb import family

        family_draft = Path(family_draft)
        layout = family.draft_layout(layout_id, family_draft, root)
    if interp_draft is not None and (family_draft is None or batch is not None):
        raise KbError("an interpolation draft requires a family draft and no batch", code=2)
    if family_draft is not None and batch is not None:
        raise KbError("use an interpolation draft to export a proposed family", code=2)
    with tempfile.TemporaryDirectory(prefix=f"kb-l0-{layout_id}-") as scratch:
        scratch = Path(scratch)
        staged = Path(from_stage or stage or scratch / "stage")
        source = Path(interp_draft) if interp_draft is not None else None
        if batch is not None:
            source = staged / PROPOSED
            text = proposed(layout_id, batch, root, log)
            if from_stage:
                if not source.is_file() or source.read_bytes() != text.encode("utf-8"):
                    raise KbError(
                        f"{source}: the stage holds the census registry of "
                        f"another change than {batch}"
                    )
            else:
                staged.mkdir(parents=True, exist_ok=True)
                source.write_bytes(text.encode("utf-8"))
        plan = census(layout_id, root, source)
        if batch is not None:
            added = sorted(set(plan.kernels) - set(census(layout_id, root).kernels))
            log(
                f"census of {batch}: {len(plan.kernels)} kernels; new: {', '.join(added) or 'none'}"
            )
        if not from_stage:
            run_sessions(stage_jobs(layout, plan, staged, root), root, workers, log)
        built = scratch / "l0"
        build(layout, plan, staged, built, root)
        target = root / repo.L0 / layout_id
        if (
            family_draft is None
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
        if family_draft is None:
            preparation.promote_directory(built, target)
        else:
            with lock.held(root):
                if family.draft_layout(layout_id, family_draft, root) != layout:
                    raise KbError("the proposed layout changed during export", code=6)
                preparation.promote_directory(built, target)
        log(f"wrote {target.relative_to(root)}")
        return True


def compare_dirs(left, right):
    left, right = Path(left), Path(right)
    names = {path.name for path in left.iterdir()}
    if right.is_dir():
        names |= {path.name for path in right.iterdir()}
    differences = []
    for name in sorted(names):
        a, b = left / name, right / name
        if not a.exists() or not b.exists() or a.read_bytes() != b.read_bytes():
            differences.append(name)
    return differences


from kb._l0_check import (  # noqa: E402, F401
    Failure,
    _join_failures,
    _normal_cache,
    check_all,
    check_layout,
    inputs,
    merges,
)


def main(argv=None):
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
        print(f"error: {error}", file=sys.stderr)
        return getattr(error, "code", 1)
    if args.check:
        print(f"l0 {args.layout}: {'identical' if same else 'differs'}")
        return 0 if same else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
