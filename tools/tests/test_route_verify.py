"""Verify workflow path routing covers KB inputs, pytest plugins, imports, and renames."""

from __future__ import annotations

import ast
import subprocess
import tomllib
from pathlib import Path

from kb import fingerprint
from tools.ci import route_verify

ROOT = Path(__file__).resolve().parents[2]


def _module_index() -> dict[str, str]:
    index: dict[str, str] = {}
    sibling_dirs = {
        ROOT / "tools",
        ROOT / "patches",
        ROOT / "tools" / "sh_elf_run",
        ROOT / "tools" / "memgraph",
        ROOT / "tools" / "mapkit",
        ROOT / "tools" / "logs",
    }
    for base in (
        ROOT / "tools",
        ROOT / "patches",
        ROOT / "tools" / "kb" / "src",
        ROOT / "tools" / "romcore" / "src",
    ):
        for path in base.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(base) if base.name == "src" else path.relative_to(ROOT)
            parts = list(rel.with_suffix("").parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            if parts:
                index[".".join(parts)] = str(path.relative_to(ROOT))
            if path.parent in sibling_dirs:
                index.setdefault(path.stem, str(path.relative_to(ROOT)))
    return index


def _import_closure(roots: list[str], index: dict[str, str]) -> set[str]:
    seen = set(roots)
    queue = list(roots)
    while queue:
        current = queue.pop()
        tree = ast.parse((ROOT / current).read_text(encoding="utf-8"), filename=current)
        pkg = current.rsplit("/", 1)[0].replace("/", ".")
        pkg = pkg.removeprefix("tools.kb.src.").removeprefix("tools.romcore.src.")
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    pkg_parts = pkg.split(".")
                    up = pkg_parts[: len(pkg_parts) - node.level + 1]
                    base = ".".join(up + ([base] if base else []))
                if base:
                    modules.add(base)
                    for alias in node.names:
                        modules.add(f"{base}.{alias.name}")
        for module in modules:
            candidate = module
            while candidate:
                target = index.get(candidate)
                if target is not None:
                    if target not in seen:
                        seen.add(target)
                        queue.append(target)
                    break
                if "." not in candidate:
                    break
                candidate = candidate.rsplit(".", 1)[0]
    return seen


def test_every_kb_fingerprint_input_triggers_graph_and_kb_tests():
    missed_graph: list[str] = []
    missed_kb: list[str] = []
    for path in sorted(fingerprint.inputs()):
        decision = route_verify.route_paths([path])
        if not decision.graph:
            missed_graph.append(path)
        if not decision.kb_tests:
            missed_kb.append(path)
    assert not missed_graph, f"KB fingerprint inputs missed by graph job: {missed_graph[:10]}"
    assert not missed_kb, f"KB fingerprint inputs missed by kb_tests shard: {missed_kb[:10]}"


def test_global_pytest_plugins_in_pyproject_trigger_all_pytest_jobs():
    with (ROOT / "pyproject.toml").open("rb") as handle:
        addopts = tomllib.load(handle)["tool"]["pytest"]["ini_options"].get("addopts", [])
    plugins: list[str] = []
    for i, opt in enumerate(addopts):
        if opt == "-p" and i + 1 < len(addopts):
            plugins.append(addopts[i + 1])
        elif opt.startswith("-p") and len(opt) > 2:
            plugins.append(opt[2:])
    assert plugins
    for plugin in plugins:
        if plugin.startswith("no:"):
            continue
        rel = plugin.replace(".", "/") + ".py"
        assert (ROOT / rel).is_file(), f"configured pytest plugin {plugin} not found at {rel}"
        decision = route_verify.route_paths([rel])
        assert decision.graph, f"{rel} must trigger graph tests"
        assert decision.kb_tests, f"{rel} must trigger kb_tests"
        assert decision.patches_tests, f"{rel} must trigger patches_tests"
        assert decision.tools_tests, f"{rel} must trigger tools_tests"


def test_transitive_import_closures_are_covered_by_each_job():
    index = _module_index()
    shards = {
        "kb_tests": (
            [str(p.relative_to(ROOT)) for p in (ROOT / "tools" / "kb" / "tests").rglob("*.py")],
            lambda d: d.kb_tests,
        ),
        "patches_tests": (
            [str(p.relative_to(ROOT)) for p in (ROOT / "patches" / "tests").rglob("*.py")],
            lambda d: d.patches_tests,
        ),
        "tools_tests": (
            [
                str(p.relative_to(ROOT))
                for rel in (
                    "tools/tests",
                    "tools/mapkit/tests",
                    "tools/memgraph/tests",
                    "tools/diagnostics/tests",
                    "tools/logs/tests",
                    "tools/hitachi_flasher/tests",
                    "tools/romviz/tests",
                )
                for p in (ROOT / rel).rglob("*.py")
            ],
            lambda d: d.tools_tests,
        ),
        "firmware": (
            [str(p.relative_to(ROOT)) for p in (ROOT / "tools" / "sh_elf_run").rglob("*.py")],
            lambda d: d.firmware,
        ),
        "graph": (
            [
                "tools/run_checks.py",
                "tools/romviz/build.py",
                "tools/diagnostic_context.py",
                "tools/projection_check.py",
                "tools/memgraph/load_vendor.py",
                "tools/memgraph/ingest_diagnostics.py",
                "tools/kb/src/kb/api.py",
                "tools/kb/src/kb/census_graph.py",
                "tools/kb/src/kb/_graph_external.py",
                "tools/kb/src/kb/cli.py",
            ],
            lambda d: d.graph,
        ),
    }
    for name, (roots, predicate) in shards.items():
        missed = sorted(
            path
            for path in _import_closure(roots, index)
            if not predicate(route_verify.route_paths([path]))
        )
        assert not missed, f"{name} missed transitive imports: {missed}"


def test_non_python_dependencies_and_docs_routing():
    assert route_verify.route_paths(["defs/rom-defs/JK08A.json"]).patches_tests
    assert route_verify.route_paths(
        ["tools/ghidra/EmulateMapSwitchingComposition.java"]
    ).patches_tests
    assert route_verify.route_paths(["patches/hardware-results.toml"]).tools_tests
    assert route_verify.route_paths(["tools/protocols/can_telemetry_wire.py"]).graph
    for kb_source in ("kb/ram/bfs.toml", "l0/7mfk/funcs.csv"):
        kb_decision = route_verify.route_paths([kb_source])
        assert kb_decision.graph, kb_source
        assert kb_decision.kb_tests, kb_source
        assert kb_decision.patches_tests, kb_source
        assert kb_decision.tools_tests, kb_source
    for layer0_path in (
        "tools/romcore/src/romcore/rom.py",
        "tools/protocols/live_tuning_protocol.py",
        "defs/telemetry/can-telemetry-schema.json",
    ):
        decision = route_verify.route_paths([layer0_path])
        assert decision.firmware, layer0_path
        assert decision.graph, layer0_path
        assert decision.patches_tests, layer0_path
        assert decision.tools_tests, layer0_path

    docs = route_verify.route_paths(["README.md", "docs/notes.md"])
    assert not docs.firmware
    assert not docs.graph
    assert not docs.kb_tests
    assert not docs.patches_tests
    assert not docs.tools_tests
    assert not docs.pin_tracer
    assert docs.github_outputs()["has_offline"] == "false"


def test_changed_files_includes_both_paths_on_rename(tmp_path):
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True, capture_output=True)
    subprocess.run([*git, "config", "user.email", "test@example.com"], check=True)
    subprocess.run([*git, "config", "user.name", "Test"], check=True)
    (tmp_path / "patches").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "patches" / "moved.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run([*git, "add", "patches/moved.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    base = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run([*git, "mv", "patches/moved.py", "docs/moved.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "move"], check=True)
    head = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()

    paths = route_verify.changed_files(base, head, cwd=tmp_path)
    assert paths == ["docs/moved.py", "patches/moved.py"]
    decision = route_verify.route_paths(paths)
    assert decision.firmware
    assert decision.patches_tests
    assert decision.tools_tests
