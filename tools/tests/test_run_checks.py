"""Parallel `make check` runner keeps `.kb/lock` checks serialized and reports failures."""

from tools import run_checks


def test_lanes_partition_graph_docker_and_offline_checks():
    graph_lane, docker_lane, offline = run_checks.build_lanes(
        "uv run python", "uv", "node", "tmp/romviz/rom-atlas"
    )
    graph_labels = [label for label, _ in graph_lane]
    assert graph_labels == [
        "kb-check",
        "kb-bench",
        "rom-defs",
        "validate-map-switching",
        "build-tracker",
        "romviz-build",
    ]
    assert docker_lane == [
        ("payloads", ["tools/sh-elf-run/generate-targets.sh", "--all", "--check"]),
    ]
    offline_labels = {label for label, _ in offline}
    assert {
        "ruff-check",
        "ruff-format",
        "ty-check",
        "deptry-root",
        "deptry-kb",
        "vulture",
        "file-limits",
        "shellcheck",
        "actionlint",
        "tombi",
        "check-asm",
        "projection-contract",
        "single-source",
        "rom-supersessions",
        "rom-address-profiles",
        "runtime-targets",
        "definition-projections",
        "rom-homology",
        "telemetry-def",
        "architecture",
        "node-app",
    } <= offline_labels


def test_main_runs_all_lanes_and_returns_nonzero_on_failure(monkeypatch, capsys):
    seen = []

    def fake_run(label, argv):
        seen.append(label)
        code = 1 if label == "single-source" else 0
        return label, argv, code, f"out {label}\n", f"err {label}\n" if code else ""

    monkeypatch.setattr(run_checks, "_run_command", fake_run)
    assert run_checks.main([]) == 1
    assert "kb-check" in seen
    assert "payloads" in seen
    assert "single-source" in seen
    captured = capsys.readouterr()
    assert "1 check(s) failed" in captured.err
