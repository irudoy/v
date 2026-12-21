"""The census of a kernel that a change adds precedes the change: the refusal
of the `census` check names the export by the batch, and the export, the
apply, and the projection then hold one registry (SPEC section 8.4)."""

import contextlib
import csv
import io
import sys
from pathlib import Path

import pytest
from kb.adapters import files as file_adapter
from kb.adapters import interp
from kb.repo import KbError

from kb import adapters, checks, l0, levels, project, repo, store, write
from kb import compile as kb_compile
from kb import ghidra_preparation as preparation
from tools.kb.tests import writer_sources

LAYOUT = "1me3b"
SECOND_LAYOUT = "1nd"
REGISTRY = "defs/registries/PROBE1ME3B.interp.csv"
MEANING = "rev_fuel_cut_state_machine"
KERNEL = "00020008"
BATCH = """[[op]]
cmd = "set"
ref = "rev_fuel_cut_state_machine/fn"
layout = "1me3b"
[op.keys.interp]
access = "implicit"
kernel = "rev_fuel_cut_state_machine/fn"
cols = {cols}
step = 16
"""


def table(header, *rows):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


@pytest.fixture
def root(tmp_path, monkeypatch):
    """Isolated sources whose registries name the images of their layouts, so
    the 1ME3B rows plan the census of `1me3b`; the graph is the model."""
    root = tmp_path / "repo"
    writer_sources.write_sources(root)
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    config = root / repo.CONFIG
    text = config.read_text(encoding="utf-8")
    for layout in repo.layouts(root).values():
        registry = f"defs/registries/{layout.image}.interp.csv"
        text = text.replace(f"defs/registries/fixture-{layout.id}.interp.csv", registry)
        (root / registry).write_text("wrapper,kernel\n", encoding="utf-8")
    config.write_text(text, encoding="utf-8")
    for layout in (LAYOUT, SECOND_LAYOUT):
        functions = root / repo.L0 / layout / "funcs.csv"
        entries = functions.read_text(encoding="utf-8").splitlines()[1:]
        functions.write_text(
            table(
                [name for name, _ in l0.CORE["funcs.csv"]],
                *((entry, "2", "false", "false") for entry in entries),
            ),
            encoding="utf-8",
        )
    for name in repo.config(root)["l0"]["scripts"]:
        target = root / repo.GHIDRA_SCRIPTS / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"class {Path(name).stem} {{}}\n", encoding="utf-8")
    (root / repo.GHIDRA_PIN).write_text("GHIDRA_VERSION=12.1.2\n", encoding="utf-8")
    (root / project.PATH).write_text(
        (repo.ROOT / project.PATH).read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(write.lock, "held", lambda root: contextlib.nullcontext())
    monkeypatch.setattr(
        write.graph, "fresh", lambda *args, **keys: contextlib.nullcontext("isolated")
    )
    monkeypatch.setattr(
        write, "graph_resolver", lambda session, model, *args: write.model_resolver(model)
    )
    monkeypatch.setattr(write.graph, "sync_held", lambda *args, **keys: None)
    monkeypatch.setattr(l0, "review", lambda *args: [])
    kb_compile.cached.cache_clear()
    yield root
    kb_compile.cached.cache_clear()


def ghidra(sessions):
    """Headless sessions that write the outputs their scripts name: the core
    files of the selected layout and one census file per kernel argument."""
    layouts = {layout.image: layout.id for layout in repo.layouts(sessions["root"]).values()}
    images = repo.images(sessions["root"])

    def run(jobs, root, workers=1, log=print):
        for program, arguments, _ in jobs:
            sessions["arguments"].append(arguments)
            script = arguments[1]
            if script == "ProgramSha256.java":
                image = Path(program).stem
                Path(arguments[2]).write_text(images[image].sha256 + "\n")
                stage = Path(arguments[2]).parent
                for name in l0.CORE:
                    (stage / name).write_bytes(
                        (root / repo.L0 / layouts[image] / name).read_bytes()
                    )
            else:
                stage, kernel = Path(arguments[2]), arguments[3]
                # One call of the fused kernel, which reads a ROM table.
                (stage / l0.Census.file(kernel)).write_text(
                    table(
                        [column for column, _ in l0.ACCESSORS],
                        (
                            kernel,
                            kernel,
                            "",
                            "",
                            "00010000",
                            "FUN_00010000",
                            "",
                            "",
                            "",
                            "00030000",
                            "",
                            "",
                            "",
                            "pool",
                            "none",
                            "none",
                            "none",
                            "agree",
                            "",
                        ),
                    )
                )

    return run


def maps_reader(root, model, tmp_path):
    """The census validation of the graph loader of the maps of 1me3b over the
    registry that `model` renders: the boundary of a graph refresh."""
    sys.path.insert(0, str(repo.ROOT / "tools"))
    from memgraph import load_maps

    registry = tmp_path / Path(REGISTRY).name
    registry.write_text(interp.render_registries(model)[REGISTRY], encoding="utf-8")
    load_maps.read_censuses(
        str(root / repo.L0 / LAYOUT), load_maps.read_registry(str(registry)), str(registry)
    )


def test_the_census_export_by_the_batch_precedes_the_change(root, tmp_path, monkeypatch):
    batch = tmp_path / "change.toml"
    batch.write_text(BATCH.format(cols=16), encoding="utf-8")
    ops = write.read_batch(batch)
    meaning = root / store.path_of("fn", MEANING)
    before = meaning.read_bytes()
    with pytest.raises(KbError) as refused:
        write.apply(ops, root, dry_run=True, log=lambda line: None)
    assert refused.value.code == 3
    assert (
        "lacks accessors.20008.csv; with the change in a batch file, run "
        "tools/ghidra/export-l0.sh 1me3b --batch <file>, then kb apply <file>, "
        "kb project, and make check"
    ) in str(refused.value)

    sessions = {"root": root, "arguments": []}
    monkeypatch.setattr(l0, "resolve_program", lambda image, root: ("PROBE1ME3B.bin", None))
    monkeypatch.setattr(l0, "run_sessions", ghidra(sessions))
    sources = []
    planned = preparation.plan
    monkeypatch.setattr(
        preparation,
        "plan",
        lambda layout_id, root, registry=None, **kwargs: (
            sources.append(registry) or planned(layout_id, root, registry, **kwargs)
        ),
    )
    stage, lines = tmp_path / "stage", []
    assert l0.export(LAYOUT, stage=stage, batch=batch, root=root, log=lines.append)
    proposed = stage / l0.PROPOSED
    # The census session of the new kernel runs; the kernel is its own wrapper.
    assert ["-postScript", "ResolveAccessors.java", str(stage), "20008", "fused"] in sessions[
        "arguments"
    ]
    assert f"census of {batch}: 1 kernels; new: {KERNEL}" in lines
    assert sources == [proposed, proposed]
    assert (root / repo.L0 / LAYOUT / l0.Census.file(KERNEL)).is_file()
    # The export plans the batch and writes no source.
    assert meaning.read_bytes() == before
    assert (root / REGISTRY).read_text(encoding="utf-8") == "wrapper,kernel\n"
    # A stage build with the same batch reproduces the export; another
    # change does not adopt the stage.
    assert l0.export(
        LAYOUT, check=True, from_stage=stage, batch=batch, root=root, log=lambda line: None
    )
    other = tmp_path / "other.toml"
    other.write_text(BATCH.format(cols=8), encoding="utf-8")
    with pytest.raises(KbError, match="the stage holds the census registry of another change"):
        l0.export(
            LAYOUT, check=True, from_stage=stage, batch=other, root=root, log=lambda line: None
        )

    # The graph loader refuses the exported census beside the registry of the
    # unwritten sources, so no write plans over a graph refresh until the
    # batch is written; the second export of a shared registry plans alike.
    with pytest.raises(SystemExit, match="censuses outside the registry: accessors.20008.csv"):
        maps_reader(root, kb_compile.build(root), tmp_path)

    def refresh(*args, **keys):
        raise AssertionError("a graph refresh before the batch is written")

    monkeypatch.setattr(write.graph, "fresh", refresh)
    assert write.pending_censuses(root) == {LAYOUT: [KERNEL]}
    assert l0.proposed(LAYOUT, batch, root, log=lambda line: None).encode() == proposed.read_bytes()
    unrelated = [{"cmd": "set", "ref": f"{MEANING}/fn", "keys": {"note": ["Probe note."]}}]
    with pytest.raises(
        KbError,
        match="the L0 of 1me3b holds accessors.20008.csv, which no "
        "registry row of the change plans",
    ) as early:
        write.apply(unrelated, root, dry_run=True, log=lambda line: None)
    assert early.value.code == 3
    synced = []
    monkeypatch.setattr(
        write.graph, "sync_held", lambda root, full, log, model: synced.append(model)
    )
    _, texts = write.apply(ops, root, log=lambda line: None)
    assert store.path_of("fn", MEANING) in texts
    # The graph loads the census with the model of the written batch.
    [model] = synced
    maps_reader(root, model, tmp_path)
    assert write.pending_censuses(root) == {LAYOUT: [KERNEL]}
    kb_compile.cached.cache_clear()
    project.write(root, ["defs/registries/*.interp.csv"])
    assert (root / REGISTRY).read_bytes() == proposed.read_bytes()
    assert write.pending_censuses(root) == {}
    assert checks.census_check(kb_compile.build(root)) == []
    assert l0.check_all(root, only=[LAYOUT]) == []


def test_the_exports_of_the_layouts_share_one_plan_of_the_batch(root, tmp_path, monkeypatch):
    batch = tmp_path / "change.toml"
    text = BATCH.format(cols=16)
    batch.write_text(text + text.replace(LAYOUT, SECOND_LAYOUT), encoding="utf-8")
    ops = write.read_batch(batch)
    plans, original = [], write.plan

    def plan(*args, **keys):
        plans.append(original(*args, **keys))
        return plans[-1]

    monkeypatch.setattr(write, "plan", plan)

    def quiet(line):
        return None

    sessions = {"root": root, "arguments": []}
    monkeypatch.setattr(l0, "resolve_program", lambda image, root: (f"{image}.bin", None))
    monkeypatch.setattr(l0, "run_sessions", ghidra(sessions))
    for layout, kernel in ((LAYOUT, KERNEL), (SECOND_LAYOUT, "00020006")):
        stage = tmp_path / layout
        assert l0.export(layout, stage=stage, batch=batch, root=root, log=quiet)
        assert (root / repo.L0 / layout / l0.Census.file(kernel)).is_file()
        assert [
            "-postScript",
            "ResolveAccessors.java",
            str(stage),
            kernel.lstrip("0"),
            "fused",
        ] in sessions["arguments"]
        assert len(plans) == 1
    assert write.pending_censuses(root) == {LAYOUT: [KERNEL], SECOND_LAYOUT: ["00020006"]}
    exported = write.registries(ops, root, log=quiet)
    assert len(plans) == 1
    for layout in (LAYOUT, SECOND_LAYOUT):
        assert (tmp_path / layout / l0.PROPOSED).read_text(encoding="utf-8") == exported[
            l0.census(layout, root).interp
        ]

    # `kb apply --dry-run` of the batch plans over the exported L0 and makes
    # the registries of the exports.
    write.apply(ops, root, dry_run=True, log=quiet)
    assert len(plans) == 2
    _, _, result = plans[-1]
    assert interp.render_registries(result) == exported

    manifest = root / repo.L0 / LAYOUT / l0.MANIFEST
    manifest_text = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        manifest_text.replace(f'kernels = ["{KERNEL}"]', f'kernels = ["{KERNEL}", "00020010"]'),
        encoding="utf-8",
    )
    with pytest.raises(KbError, match="holds accessors.20010.csv"):
        l0.proposed(SECOND_LAYOUT, batch, root, log=quiet)
    assert len(plans) == 2
    manifest.write_text(manifest_text, encoding="utf-8")

    other = tmp_path / "other.toml"
    other.write_text(
        text.replace("cols = 16", "cols = 8") + text.replace(LAYOUT, SECOND_LAYOUT),
        encoding="utf-8",
    )
    assert l0.proposed(LAYOUT, other, root, log=quiet) != exported[REGISTRY]
    assert len(plans) == 3
    assert l0.proposed(LAYOUT, batch, root, log=quiet) == exported[REGISTRY]
    assert len(plans) == 4
    note = [{"cmd": "set", "ref": f"{MEANING}/fn", "keys": {"note": ["Probe note."]}}]
    write.apply([*ops, *note], root, dry_run=False, log=quiet)
    assert l0.proposed(LAYOUT, batch, root, log=quiet) == exported[REGISTRY]
    assert len(plans) == 6


def test_changing_an_l0_signature_invalidates_the_planned_candidate(root, tmp_path, monkeypatch):
    batch = tmp_path / "change.toml"
    batch.write_text(
        BATCH.format(cols=16)
        + """
[[op]]
cmd = "bind"
meaning = "rev_fuel_cut_state_machine/fn"
symbol = "jk00c:00020010"
from = "7mfk"
""",
        encoding="utf-8",
    )
    (root / repo.L0 / "jk00c" / "funcs.csv").write_text("addr\n00020010\n", encoding="utf-8")
    columns = [name for name, _ in l0.CORE["function_signatures.csv"]]
    for layout, address in (("7mfk", "00020004"), ("jk00c", "00020010")):
        signatures = root / repo.L0 / layout / "function_signatures.csv"
        signatures.write_text(
            table(columns, (address, "2", "1", "aa", "bb", "cc")), encoding="utf-8"
        )

    def quiet(line):
        return None

    stage = tmp_path / "stage"
    monkeypatch.setattr(l0, "resolve_program", lambda image, root: (f"{image}.bin", None))
    monkeypatch.setattr(l0, "run_sessions", ghidra({"root": root, "arguments": []}))
    assert l0.export(LAYOUT, stage=stage, batch=batch, root=root, log=quiet)
    # Change the actual candidate input while retaining the previous manifest
    # and on-disk matching index.
    signatures.write_text(
        table(columns, ("00020010", "2", "1", "dd", "ee", "ff")), encoding="utf-8"
    )
    with pytest.raises(KbError, match="finds no candidate on jk00c") as export:
        l0.export(SECOND_LAYOUT, batch=batch, root=root, log=quiet)
    with pytest.raises(KbError) as dry_run:
        write.apply(write.read_batch(batch), root, dry_run=True, log=quiet)
    assert str(export.value) == str(dry_run.value)


def test_changing_a_tracked_census_input_invalidates_l0_evidence(root, tmp_path, monkeypatch):
    registry = root / l0.census("7mfk", root).interp
    registry.write_text("wrapper,kernel\n00020004,00020004\n", encoding="utf-8")
    accessor = root / repo.L0 / "7mfk" / l0.Census.file("00020004")
    columns = [name for name, _ in l0.ACCESSORS]
    row = (
        "00020004",
        "00020004",
        "",
        "",
        "00020000",
        "FUN_00020000",
        "",
        "",
        "",
        "ffff11bc",
        "",
        "",
        "",
        "pool",
        "none",
        "none",
        "none",
        "agree",
        "",
    )
    accessor.write_text(table(columns, row), encoding="utf-8")
    batch = tmp_path / "change.toml"
    batch.write_text(
        BATCH.format(cols=16)
        + """
[[op]]
cmd = "set"
ref = "rpm/ram"
layout = "7mfk"
keys.evidence = [{ kind = "l0", supports = "identity", at = "7mfk:00020000" }]
""",
        encoding="utf-8",
    )

    def quiet(line):
        return None

    monkeypatch.setattr(l0, "resolve_program", lambda image, root: (f"{image}.bin", None))
    monkeypatch.setattr(l0, "run_sessions", ghidra({"root": root, "arguments": []}))
    assert l0.export(LAYOUT, batch=batch, root=root, log=quiet)

    accessor.write_text(table(columns), encoding="utf-8")
    with pytest.raises(KbError, match="l0 .*7mfk:00020000") as export:
        l0.export(SECOND_LAYOUT, batch=batch, root=root, log=quiet)
    with pytest.raises(KbError) as dry_run:
        write.apply(write.read_batch(batch), root, dry_run=True, log=quiet)
    assert str(export.value) == str(dry_run.value)


def test_changing_a_test_evidence_file_invalidates_the_plan(root, tmp_path, monkeypatch):
    source = root / "tools/kb/tests/test_kernel_evidence.py"
    source.parent.mkdir()
    source.write_text("def test_kernel(): pass\n", encoding="utf-8")
    batch = tmp_path / "change.toml"
    batch.write_text(
        BATCH.format(cols=16)
        + """
[[op]]
cmd = "set"
ref = "rev_fuel_cut_state_machine/fn"
layout = "1me3b"
[[op.keys.evidence]]
kind = "test"
supports = "identity"
path = "tools/kb/tests/test_kernel_evidence.py"
key = "test_kernel"
""",
        encoding="utf-8",
    )

    def quiet(line):
        return None

    monkeypatch.setattr(l0, "resolve_program", lambda image, root: (f"{image}.bin", None))
    monkeypatch.setattr(l0, "run_sessions", ghidra({"root": root, "arguments": []}))
    assert l0.export(LAYOUT, batch=batch, root=root, log=quiet)

    source.write_text("def test_renamed(): pass\n", encoding="utf-8")
    with pytest.raises(KbError, match="defines no function test_kernel") as export:
        l0.export(SECOND_LAYOUT, batch=batch, root=root, log=quiet)
    with pytest.raises(KbError) as dry_run:
        write.apply(write.read_batch(batch), root, dry_run=True, log=quiet)
    assert str(export.value) == str(dry_run.value)


def test_the_base_issues_of_unchanged_sources_are_checked_once(root, monkeypatch):
    calls = {name: [] for name in checks.CHECKS}

    def count(name, check):
        def call(*args, **keys):
            calls[name].append(args)
            return check(*args, **keys)

        return call

    monkeypatch.setattr(
        checks, "CHECKS", {name: count(name, check) for name, check in checks.CHECKS.items()}
    )

    def note(text):
        return [{"cmd": "set", "ref": f"{MEANING}/fn", "keys": {"note": [text]}}]

    def quiet(line):
        return None

    def runs():
        found = {len(made) for made in calls.values()}
        assert len(found) == 1
        return found.pop()

    write.apply(note("Probe note."), root, dry_run=True, log=quiet)
    assert runs() == 2
    # A further plan over the same sources checks only its result, and the
    # recorded base issues are those of the base model.
    write.apply(note("Probe note."), root, dry_run=True, log=quiet)
    assert runs() == 3
    base = write._base(root)
    assert write._base_issues(base) == write._issues(base)
    assert runs() == 4
    write.apply(note("Probe note."), root, log=quiet)
    assert runs() == 5
    # The written change is a changed source.
    write.apply(note("Another probe note."), root, dry_run=True, log=quiet)
    assert runs() == 7
    write.apply(note("Another probe note."), root, dry_run=True, log=quiet)
    assert runs() == 8
    # The hardware results that the `levels` check reads are an input too.
    hardware = root / levels.HARDWARE
    hardware.write_text(
        hardware.read_text(encoding="utf-8") + "\n# Probe edit.\n", encoding="utf-8"
    )
    write.apply(note("Another probe note."), root, dry_run=True, log=quiet)
    assert runs() == 10
