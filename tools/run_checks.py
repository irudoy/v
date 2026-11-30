#!/usr/bin/env python3
"""Run independent `make check` lanes in parallel while serializing `.kb/lock` readers."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shlex
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def _run_command(label, argv):
    result = subprocess.run(
        argv,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return label, argv, result.returncode, result.stdout, result.stderr


def _run_sequence(steps):
    results = []
    for label, argv in steps:
        outcome = _run_command(label, argv)
        results.append(outcome)
        if outcome[2] != 0:
            break
    return results


def _emit(outcome):
    label, argv, returncode, stdout, stderr = outcome
    print(f"check[{label}]: {' '.join(argv)}", flush=True)
    if stdout:
        sys.stdout.write(stdout)
        if not stdout.endswith("\n"):
            sys.stdout.write("\n")
    if stderr:
        sys.stderr.write(stderr)
        if not stderr.endswith("\n"):
            sys.stderr.write("\n")
    sys.stdout.flush()
    sys.stderr.flush()
    return returncode


def build_lanes(python_cmd, uv_cmd, node_cmd, romviz_output):
    py = shlex.split(python_cmd)
    uv = shlex.split(uv_cmd)
    node = shlex.split(node_cmd)

    # Lane A: commands that acquire `.kb/lock` or read Memgraph sequentially.
    graph_lane = [
        ("kb-check", [*uv, "run", "kb", "check"]),
        ("kb-bench", [*uv, "run", "kb", "bench", "--check"]),
        ("emit-def", [*py, "tools/mapkit/emit_def.py", "all", "--check"]),
        ("build-tracker", [*py, "tools/maps/build_tracker.py", "all", "--check"]),
        ("romviz-build", [*py, "tools/romviz/build.py", "all", "--output", romviz_output]),
    ]

    # Lane B: single Docker container check for all four GNU SH-2E payload families.
    docker_lane = [
        ("payloads", ["tools/sh-elf-run/generate-targets.sh", "--all", "--check"]),
    ]

    # Lane C: independent offline source and projection checks.
    offline_checks = [
        ("projection-contract", [*py, "tools/check_projection_contract.py"]),
        ("version-index", [*py, "tools/version_index.py", "--check"]),
        ("package-locks", [*py, "tools/can_dashboard/package_locks.py", "--check"]),
        ("vendor-catalog", [*py, "tools/vendor/build_catalog.py", "--check"]),
        ("extract-rom-dtc", [*py, "tools/diagnostics/extract_rom_dtc.py", "--check"]),
        ("import-370z-logger", [*py, "tools/diagnostics/import_370z_logger.py", "--check"]),
        ("import-ecudocs", [*py, "tools/diagnostics/import_ecudocs.py", "--check"]),
        ("single-source", [*py, "tools/single_source.py", "--check"]),
        ("rom-address-profiles", [*py, "patches/rom_address_profiles.py", "--check"]),
        ("runtime-targets", [*py, "patches/runtime_targets.py", "--check"]),
        ("dtc-projection", [*py, "tools/mapkit/dtc_projection.py", "--check"]),
        ("definition-projections", [*py, "tools/mapkit/definition_projections.py", "--check"]),
        ("presentation-audit", [*py, "tools/mapkit/presentation_audit.py", "--check"]),
        ("census-homology-1me3b", [*py, "tools/census_homology.py", "--check"]),
        ("census-homology-1ek7a", [*py, "tools/census_homology.py", "--source", "1ME3B", "--target", "1EK7A", "--check"]),
        ("rom-homology", [*py, "tools/rom_homology.py", "--check"]),
        ("can-telemetry-profile", [*py, "patches/can_telemetry_profile.py", "--check"]),
        ("feed-table", [*py, "tools/can_dashboard/feed_table.py", "--check"]),
        ("rom-defs", [*py, "tools/mapkit/build_rom_defs.py", "--check"]),
        ("validate-map-switching", [*py, "tools/mapkit/validate_map_switching.py"]),
        ("architecture", [*py, "tools/romviz/architecture.py", "check"]),
        ("node-loader", [*node, "--check", "tools/romviz/loader.js"]),
        ("node-shell", [*node, "--check", "tools/romviz/shell.js"]),
        ("node-architecture", [*node, "--check", "tools/romviz/architecture.js"]),
        ("node-app", [*node, "--check", "tools/romviz/app.js"]),
    ]

    return graph_lane, docker_lane, offline_checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default="uv run python")
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--node", default="node")
    parser.add_argument("--romviz-output", default="tmp/romviz/rom-atlas")
    args = parser.parse_args(argv)

    graph_lane, docker_lane, offline_checks = build_lanes(
        args.python, args.uv, args.node, args.romviz_output
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        graph_future = pool.submit(_run_sequence, graph_lane)
        docker_future = pool.submit(_run_sequence, docker_lane)
        offline_futures = [
            pool.submit(_run_command, label, cmd) for label, cmd in offline_checks
        ]

        outcomes = []
        outcomes.extend(future.result() for future in offline_futures)
        outcomes.extend(docker_future.result())
        outcomes.extend(graph_future.result())

    failed = 0
    for outcome in outcomes:
        if _emit(outcome) != 0:
            failed += 1
    if failed:
        print(f"make check: {failed} check(s) failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
