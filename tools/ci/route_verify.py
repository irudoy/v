"""Classify changed repository paths into Verify workflow jobs."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

WORKFLOW_FILES = frozenset(
    {
        "Makefile",
        ".github/workflows/verify.yml",
        "tools/ci/route_verify.py",
    }
)
PYTHON_ENV_FILES = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        "tools/pytest_timeout_guard.py",
    }
)
HOOK_FILES = frozenset(
    {
        ".claude/settings.json",
        ".codex/hooks.json",
        ".agents/hooks.json",
        ".ignore",
    }
)

FIRMWARE_EXACT = frozenset(
    {
        "defs/registries/vq37-native-fuel-cut.toml",
        "defs/rom-supersessions.toml",
        "tools/rom_supersessions.py",
    }
)
FIRMWARE_PREFIXES = (
    "patches/",
    "defs/telemetry/",
    "tools/romcore/",
    "tools/protocols/",
    "tools/sh_elf_run/",
    "rom-images/",
    ".github/actions/gate-image/",
    "tools/hitachi_flasher/",
    "tools/logs/",
    "tools/mapkit/",
)
FIRMWARE_EXCLUDED_PREFIXES = (
    "patches/tests/",
    "tools/hitachi_flasher/tests/",
    "tools/logs/tests/",
    "tools/mapkit/tests/",
)

GRAPH_PREFIXES = (
    "kb/",
    "l0/",
    "defs/",
    "rom-images/",
    "refs/",
    "patches/",
    "tools/romcore/",
    "tools/protocols/",
    "tools/kb/",
    "tools/memgraph/",
    "tools/mapkit/",
    "tools/romviz/",
    "tools/diagnostics/",
    "tools/logs/",
)
GRAPH_TOPLEVEL_RE = re.compile(
    r"^tools/(_rom_|rom_|census_homology|diagnostic_context|projection_check|run_checks).*\.py$"
)

KB_TESTS_PREFIXES = (
    "kb/",
    "l0/",
    "defs/",
    "rom-images/",
    "refs/",
    "patches/",
    "tools/romcore/",
    "tools/protocols/",
    "tools/kb/",
    "tools/memgraph/",
    "tools/mapkit/",
    "tools/romviz/",
    "tools/diagnostics/",
)
KB_TESTS_TOPLEVEL_RE = re.compile(r"^tools/(_rom_|rom_|census_homology).*\.py$")

PATCHES_TESTS_EXACT = frozenset(
    {
        "tools/ghidra/EmulateMapSwitchingComposition.java",
    }
)
PATCHES_TESTS_PREFIXES = (
    "kb/",
    "l0/",
    "patches/",
    "defs/",
    "rom-images/",
    "tools/romcore/",
    "tools/protocols/",
    "tools/sh_elf_run/",
    "tools/kb/",
    "tools/logs/",
    "tools/mapkit/",
    "tools/hitachi_flasher/",
)
PATCHES_TESTS_TOPLEVEL_RE = re.compile(r"^tools/(_rom_|rom_).*\.py$")

TOOLS_TESTS_PREFIXES = (
    "kb/",
    "l0/",
    "tools/",
    "patches/",
    "defs/",
    "refs/",
    "rom-images/",
)

PIN_TRACER_PREFIXES = ("tools/pin-tracer/",)


@dataclass(frozen=True)
class RouteDecision:
    firmware: bool
    graph: bool
    kb_tests: bool
    patches_tests: bool
    tools_tests: bool
    pin_tracer: bool

    def offline_matrix(self) -> list[dict[str, object]]:
        shards: list[dict[str, object]] = []
        if self.kb_tests:
            shards.append(
                {
                    "shard": "kb-core",
                    "paths": (
                        "tools/kb/tests"
                        " --ignore=tools/kb/tests/test_write.py"
                        " --ignore=tools/kb/tests/test_write_ops.py"
                        " --ignore=tools/kb/tests/test_write_probe.py"
                        " --ignore=tools/kb/tests/test_architecture_write.py"
                    ),
                    "workers": "auto",
                    "need_match_cache": True,
                }
            )
            shards.append(
                {
                    "shard": "kb-write",
                    "paths": (
                        "tools/kb/tests/test_write.py"
                        " tools/kb/tests/test_write_ops.py"
                        " tools/kb/tests/test_write_probe.py"
                        " tools/kb/tests/test_architecture_write.py"
                    ),
                    "workers": "2",
                    "need_match_cache": True,
                }
            )
        if self.patches_tests:
            shards.append(
                {
                    "shard": "patches",
                    "paths": "patches/tests",
                    "workers": "auto",
                    "need_match_cache": False,
                }
            )
        if self.tools_tests:
            shards.append(
                {
                    "shard": "tools",
                    "paths": (
                        "tools/tests tools/mapkit/tests"
                        " tools/memgraph/tests tools/diagnostics/tests"
                        " tools/logs/tests tools/hitachi_flasher/tests"
                        " tools/romviz/tests"
                    ),
                    "workers": "auto",
                    "need_match_cache": False,
                }
            )
        return shards

    def github_outputs(self) -> dict[str, str]:
        matrix = self.offline_matrix()
        return {
            "firmware": str(self.firmware).lower(),
            "graph": str(self.graph).lower(),
            "pin_tracer": str(self.pin_tracer).lower(),
            "has_offline": str(bool(matrix)).lower(),
            "offline_matrix": json.dumps(matrix, separators=(",", ":")),
        }


def _matches_firmware(path: str) -> bool:
    if path in WORKFLOW_FILES or path in FIRMWARE_EXACT:
        return True
    if path.startswith(FIRMWARE_EXCLUDED_PREFIXES):
        return False
    return path.startswith(FIRMWARE_PREFIXES)


def _matches_graph(path: str) -> bool:
    return (
        path in WORKFLOW_FILES
        or path in PYTHON_ENV_FILES
        or path in HOOK_FILES
        or path.startswith(GRAPH_PREFIXES)
        or GRAPH_TOPLEVEL_RE.match(path) is not None
    )


def _matches_kb_tests(path: str) -> bool:
    return (
        path in WORKFLOW_FILES
        or path in PYTHON_ENV_FILES
        or path in HOOK_FILES
        or path.startswith(KB_TESTS_PREFIXES)
        or KB_TESTS_TOPLEVEL_RE.match(path) is not None
    )


def _matches_patches_tests(path: str) -> bool:
    return (
        path in WORKFLOW_FILES
        or path in PYTHON_ENV_FILES
        or path in PATCHES_TESTS_EXACT
        or path.startswith(PATCHES_TESTS_PREFIXES)
        or PATCHES_TESTS_TOPLEVEL_RE.match(path) is not None
    )


def _matches_tools_tests(path: str) -> bool:
    return (
        path in WORKFLOW_FILES
        or path in PYTHON_ENV_FILES
        or path in HOOK_FILES
        or path.startswith(TOOLS_TESTS_PREFIXES)
    )


def _matches_pin_tracer(path: str) -> bool:
    return path in WORKFLOW_FILES or path.startswith(PIN_TRACER_PREFIXES)


def route_paths(paths: Iterable[str]) -> RouteDecision:
    items = [path.strip() for path in paths if path.strip()]
    return RouteDecision(
        firmware=any(_matches_firmware(path) for path in items),
        graph=any(_matches_graph(path) for path in items),
        kb_tests=any(_matches_kb_tests(path) for path in items),
        patches_tests=any(_matches_patches_tests(path) for path in items),
        tools_tests=any(_matches_tools_tests(path) for path in items),
        pin_tracer=any(_matches_pin_tracer(path) for path in items),
    )


def changed_files(base: str, head: str, *, cwd: Path | None = None) -> list[str]:
    git_bin = shutil.which("git") or "git"
    result = subprocess.run(  # noqa: S603
        [git_bin, "diff", "--no-renames", "--name-only", f"{base}...{head}"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True, help="GitHub Actions event name")
    parser.add_argument("--base", default="", help="Pull request base SHA")
    parser.add_argument("--head", default="", help="Pull request head SHA")
    parser.add_argument("--github-output", type=Path, help="Path to $GITHUB_OUTPUT")
    args = parser.parse_args(argv)

    if args.event != "pull_request":
        decision = RouteDecision(
            firmware=True,
            graph=True,
            kb_tests=True,
            patches_tests=True,
            tools_tests=True,
            pin_tracer=True,
        )
    else:
        if not args.base or not args.head:
            parser.error("--base and --head are required for pull_request events")
        decision = route_paths(changed_files(args.base, args.head))

    lines = [f"{key}={value}\n" for key, value in decision.github_outputs().items()]
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.writelines(lines)
    else:
        sys.stdout.writelines(lines)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
