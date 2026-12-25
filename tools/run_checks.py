"""Run composable repository check lanes while serializing `.kb/lock` readers."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

ROOT = Path(__file__).resolve().parents[1]
CommandStep = tuple[str, list[str]]
CommandOutcome = tuple[str, list[str], int, str, str]
LANE_CHOICES = ("all", "static", "source", "graph", "payloads")


@dataclass(frozen=True)
class CheckLanes:
    static: list[CommandStep]
    source: list[CommandStep]
    graph: list[CommandStep]
    payloads: list[CommandStep]


def _run_command(label: str, argv: list[str]) -> CommandOutcome:
    result = subprocess.run(  # noqa: S603
        argv,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return label, argv, result.returncode, result.stdout, result.stderr


def _run_sequence(steps: Sequence[CommandStep]) -> list[CommandOutcome]:
    results: list[CommandOutcome] = []
    for label, argv in steps:
        outcome = _run_command(label, argv)
        results.append(outcome)
        if outcome[2] != 0:
            break
    return results


def _emit(outcome: CommandOutcome) -> int:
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


def build_lanes(
    python_cmd: str,
    uv_cmd: str,
    node_cmd: str,
    romviz_output: str,
) -> CheckLanes:
    py = shlex.split(python_cmd)
    uv = shlex.split(uv_cmd)
    node = shlex.split(node_cmd)

    # Static analysis checks (no Memgraph, no Docker).
    static_checks = [
        ("ruff-check", [*uv, "run", "ruff", "check", "."]),
        ("ruff-format", [*uv, "run", "ruff", "format", "--check", "."]),
        ("ty-check", [*uv, "run", "ty", "check"]),
        ("deptry-root", [*uv, "run", "deptry", "."]),
        (
            "deptry-kb",
            [*uv, "run", "deptry", "--config", "tools/kb/pyproject.toml", "tools/kb/src"],
        ),
        (
            "deptry-romcore",
            [
                *uv,
                "run",
                "deptry",
                "--config",
                "tools/romcore/pyproject.toml",
                "tools/romcore/src",
            ],
        ),
        ("vulture", [*uv, "run", "vulture"]),
        ("file-limits", [*py, "tools/check_file_limits.py"]),
        (
            "shellcheck",
            [
                *uv,
                "run",
                "shellcheck",
                *(
                    path.relative_to(ROOT).as_posix()
                    for directory in (ROOT / "tools" / "ghidra", ROOT / "tools" / "sh-elf-run")
                    for path in sorted(directory.glob("*.sh"))
                ),
            ],
        ),
        ("actionlint", [*uv, "run", "actionlint"]),
        ("tombi", [*uv, "run", "tombi", "lint", "--offline", "--error-on-warnings"]),
        ("check-asm", [*py, "tools/check_sh2e_asm.py"]),
        ("check-architecture", [*py, "tools/check_architecture.py"]),
    ]

    # Independent offline source, projection, and JS syntax validators (no Memgraph, no Docker).
    source_checks = [
        ("projection-contract", [*py, "tools/check_projection_contract.py"]),
        ("vendor-catalog", [*py, "tools/vendor/build_catalog.py", "--check"]),
        ("extract-rom-dtc", [*py, "tools/diagnostics/extract_rom_dtc.py", "--check"]),
        ("import-370z-logger", [*py, "tools/diagnostics/import_370z_logger.py", "--check"]),
        ("import-ecudocs", [*py, "tools/diagnostics/import_ecudocs.py", "--check"]),
        ("single-source", [*py, "tools/single_source.py", "--check"]),
        ("rom-supersessions", [*py, "tools/rom_supersessions.py", "--check"]),
        ("rom-address-profiles", [*py, "patches/rom_address_profiles.py", "--check"]),
        ("runtime-targets", [*py, "patches/runtime_targets.py", "--check"]),
        ("dtc-projection", [*py, "tools/mapkit/dtc_projection.py", "--check"]),
        ("definition-projections", [*py, "tools/mapkit/definition_projections.py", "--check"]),
        ("presentation-audit", [*py, "tools/mapkit/presentation_audit.py", "--check"]),
        ("census-homology-1me3b", [*py, "tools/census_homology.py", "--check"]),
        (
            "census-homology-1ek7a",
            [*py, "tools/census_homology.py", "--source", "1ME3B", "--target", "1EK7A", "--check"],
        ),
        ("rom-homology", [*py, "tools/romcore/src/romcore/rom_homology.py", "--check"]),
        (
            "can-telemetry-profile",
            [*py, "patches/can_telemetry/can_telemetry_profile.py", "--check"],
        ),
        ("telemetry-def", [*py, "tools/logs/build_telemetry_def.py", "--check"]),
        ("architecture", [*py, "tools/romviz/architecture.py", "check"]),
        ("node-loader", [*node, "--check", "tools/romviz/loader.js"]),
        ("node-shell", [*node, "--check", "tools/romviz/shell.js"]),
        ("node-architecture", [*node, "--check", "tools/romviz/architecture.js"]),
        ("node-app", [*node, "--check", "tools/romviz/app.js"]),
    ]

    # Memgraph-backed checks that acquire `.kb/lock` or read the graph sequentially.
    graph_lane = [
        ("kb-check", [*uv, "run", "kb", "check"]),
        ("rom-defs", [*py, "tools/mapkit/build_rom_defs.py", "--check"]),
        ("validate-map-switching", [*py, "tools/mapkit/validate_map_switching.py"]),
        ("build-tracker", [*py, "tools/maps/build_tracker.py", "all", "--check"]),
        ("romviz-build", [*py, "tools/romviz/build.py", "all", "--output", romviz_output]),
    ]

    # Docker container check for the GNU SH-2E payload families.
    payload_lane = [
        ("payloads", ["tools/sh-elf-run/generate-targets.sh", "--all", "--check"]),
    ]

    return CheckLanes(
        static=static_checks,
        source=source_checks,
        graph=graph_lane,
        payloads=payload_lane,
    )


def _execute_lane(lanes: CheckLanes, lane: str) -> list[CommandOutcome]:
    if lane == "graph":
        return _run_sequence(lanes.graph)
    if lane == "payloads":
        return _run_sequence(lanes.payloads)

    parallel_steps: list[CommandStep] = []
    if lane in ("all", "static"):
        parallel_steps.extend(lanes.static)
    if lane in ("all", "source"):
        parallel_steps.extend(lanes.source)

    with ThreadPoolExecutor(max_workers=6) as pool:
        graph_future = pool.submit(_run_sequence, lanes.graph) if lane == "all" else None
        payload_future = pool.submit(_run_sequence, lanes.payloads) if lane == "all" else None
        parallel_futures = [pool.submit(_run_command, label, cmd) for label, cmd in parallel_steps]

        outcomes = [future.result() for future in parallel_futures]
        if payload_future is not None:
            outcomes.extend(payload_future.result())
        if graph_future is not None:
            outcomes.extend(graph_future.result())
    return outcomes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", choices=LANE_CHOICES, default="all")
    parser.add_argument("--python", default="uv run python")
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--node", default="node")
    parser.add_argument("--romviz-output", default="tmp/romviz/rom-atlas")
    args = parser.parse_args(argv)

    lanes = build_lanes(args.python, args.uv, args.node, args.romviz_output)
    outcomes = _execute_lane(lanes, args.lane)

    failed = 0
    for outcome in outcomes:
        if _emit(outcome) != 0:
            failed += 1
    if failed:
        scope = "make check" if args.lane == "all" else f"make {args.lane}-check"
        print(f"{scope}: {failed} check(s) failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
