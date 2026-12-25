"""Composable `make check` runner keeps `.kb/lock` checks serialized and isolates lanes."""

from tools import run_checks


def test_lanes_partition_static_source_graph_and_payload_checks():
    lanes = run_checks.build_lanes("uv run python", "uv", "node", "tmp/romviz/rom-atlas")

    static_labels = {label for label, _ in lanes.static}
    source_labels = {label for label, _ in lanes.source}
    graph_labels = [label for label, _ in lanes.graph]
    payload_labels = {label for label, _ in lanes.payloads}

    assert static_labels == {
        "ruff-check",
        "ruff-format",
        "ty-check",
        "deptry-root",
        "deptry-kb",
        "deptry-romcore",
        "check-architecture",
        "vulture",
        "file-limits",
        "shellcheck",
        "actionlint",
        "tombi",
        "check-asm",
    }
    assert {
        "projection-contract",
        "single-source",
        "rom-supersessions",
        "rom-address-profiles",
        "runtime-targets",
        "definition-projections",
        "rom-homology",
        "telemetry-def",
        "node-app",
    } <= source_labels
    assert graph_labels == [
        "kb-check",
        "rom-defs",
        "validate-map-switching",
        "romviz-build",
    ]
    assert lanes.payloads == [
        ("payloads", ["tools/sh_elf_run/generate-targets.sh", "--all", "--check"]),
    ]

    # Lanes must stay mutually disjoint and exclude retired gates.
    all_sets = (static_labels, source_labels, set(graph_labels), payload_labels)
    assert sum(len(group) for group in all_sets) == len(set().union(*all_sets))
    assert "kb-bench" not in set().union(*all_sets)
    assert "version-index" not in set().union(*all_sets)
    assert "build-tracker" not in set().union(*all_sets)
    assert "architecture" not in set().union(*all_sets)


def test_main_runs_all_lanes_and_returns_nonzero_on_failure(monkeypatch, capsys):
    seen = []

    def fake_run(label, argv):
        seen.append(label)
        code = 1 if label == "single-source" else 0
        return label, argv, code, f"out {label}\n", f"err {label}\n" if code else ""

    monkeypatch.setattr(run_checks, "_run_command", fake_run)
    assert run_checks.main([]) == 1
    assert "ruff-check" in seen
    assert "single-source" in seen
    assert "kb-check" in seen
    assert "payloads" in seen
    captured = capsys.readouterr()
    assert "1 check(s) failed" in captured.err


def test_source_and_graph_lanes_run_independently_without_static_or_docker(monkeypatch):
    seen_source = []
    seen_graph = []

    def fake_source(label, argv):
        seen_source.append(label)
        return label, argv, 0, "", ""

    monkeypatch.setattr(run_checks, "_run_command", fake_source)
    assert run_checks.main(["--lane", "source"]) == 0
    assert "single-source" in seen_source
    assert "ruff-check" not in seen_source
    assert "kb-check" not in seen_source
    assert "payloads" not in seen_source

    def fake_graph(label, argv):
        seen_graph.append(label)
        return label, argv, 0, "", ""

    monkeypatch.setattr(run_checks, "_run_command", fake_graph)
    assert run_checks.main(["--lane", "graph"]) == 0
    assert seen_graph == [
        "kb-check",
        "rom-defs",
        "validate-map-switching",
        "romviz-build",
    ]
