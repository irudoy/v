"""Documentation single-source and retired-path hygiene guards."""

from __future__ import annotations

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from patches import preflash
from tools.diagnostics import _extract_esm_schema
from tools.sh_elf_run import verify_map_switching

ROOT = Path(__file__).resolve().parents[2]

FIRMWARE_PATH_DOCS = (
    "AGENTS.md",
    "README.md",
    "patches/rom-builder.md",
)
FIRMWARE_PATHS_BLOCK_RE = re.compile(r"tracked firmware paths\s+\(([^)]+)\)", re.DOTALL)

RETIRED_DOC_PATHS = (
    "defs/registries/JK08A-1ME3B.interp-correspondence.csv",
    "defs/registries/JK08A-1ND0A.interp-correspondence.csv",
    "defs/registries/JK08A-1NH0C.interp-correspondence.csv",
    "defs/registries/JK08A-JK00D.interp-correspondence.csv",
    "defs/registries/JK08A-JK78C.interp-correspondence.csv",
    "defs/registries/JK08A.architecture.toml",
    "defs/registries/JK08A.axes.csv",
    "defs/registries/JK08A.diagnostic-bindings.csv",
    "defs/registries/JK08A.findings.csv",
    "defs/registries/JK08A.funcs.csv",
    "defs/registries/JK08A.maps.csv",
    "defs/registries/JK08A.vars.csv",
    "tools/kb/src/kb/_compatibility_rom.py",
    "tools/kb/src/kb/architecture_projection.py",
    "tools/kb/src/kb/compatibility.py",
    "tools/kb/src/kb/compatibility_state.py",
    "tools/kb/tests/test_architecture_projection.py",
    "tools/kb/tests/test_compatibility.py",
    "tools/kb/tests/test_compatibility_state.py",
    "tools/maps/build_tracker.py",
    "tools/maps/tests/test_build_tracker_all.py",
    "tools/memgraph/_ingest_diagnostics_catalog.py",
    "tools/memgraph/_ingest_diagnostics_projection.py",
    "tools/memgraph/_load_code_sources.py",
    "tools/memgraph/_load_maps_catalog.py",
    "tools/memgraph/ingest.py",
    "tools/memgraph/load_code.py",
    "tools/memgraph/load_diagnostic_bindings.py",
    "tools/memgraph/load_graph.py",
    "tools/memgraph/load_maps.py",
    "tools/memgraph/load_xrefs.py",
    "tools/memgraph/provenance.py",
    "tools/memgraph/provenance_report.py",
    "tools/memgraph/tests/test_ingest.py",
    "tools/memgraph/tests/test_load_maps.py",
    "tools/memgraph/tests/test_provenance.py",
    "tools/romviz/architecture.py",
    "tools/romviz/architecture_cli.py",
    "tools/romviz/architecture_loaders.py",
    "tools/romviz/architecture_queries.py",
    "tools/romviz/architecture_schema.py",
    "vq-rom-defs.json",
    "tools/sh-elf-run",
    "patches/rolling-launch.md",
)


def _single(text: str, pattern: str, label: str) -> str:
    matches = re.findall(pattern, text, re.MULTILINE)
    assert len(matches) == 1, f"{label}: expected 1 match for {pattern!r}, got {len(matches)}"
    return str(matches[0])


def test_preflash_firmware_paths_match_docs():
    expected = set(preflash.FIRMWARE_PATHS)
    for rel in FIRMWARE_PATH_DOCS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        match = FIRMWARE_PATHS_BLOCK_RE.search(text)
        assert match is not None, f"{rel}: missing 'tracked firmware paths (...)' block"
        found = set(re.findall(r"`([^`]+)`", match.group(1)))
        assert found == expected, (
            f"{rel}: documented firmware paths {sorted(found)} != "
            f"patches.preflash.FIRMWARE_PATHS {sorted(expected)}"
        )


def test_tools_readme_version_pins_match_machine_owners():
    tools_readme = (ROOT / "tools/README.md").read_text(encoding="utf-8")
    compose = (ROOT / "tools/memgraph/docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "tools/sh_elf_run/Dockerfile").read_text(encoding="utf-8")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    mage_ver = _single(compose, r"image:\s*memgraph/memgraph-mage:(\S+)", "docker-compose mage")
    lab_ver = _single(compose, r"image:\s*memgraph/lab:(\S+)", "docker-compose lab")
    gcc_ver = _single(dockerfile, r"^ARG GCC_SH_ELF_VERSION=([0-9]+\.[0-9]+\.[0-9]+)", "Dockerfile")
    binutils_ver = _single(
        dockerfile,
        r"^ARG BINUTILS_SH_ELF_VERSION=([0-9]+\.[0-9]+)",
        "Dockerfile",
    )
    sim_ver = verify_map_switching.EXPECTED_SIMULATOR_VERSION
    py_req = str(pyproject["project"]["requires-python"])
    py_minor = _single(py_req, r">=([0-9]+\.[0-9]+)", "pyproject requires-python")
    poppler_ver = _extract_esm_schema.REFERENCE_POPPLER_VERSION

    assert f"| Memgraph MAGE | {mage_ver} |" in tools_readme
    assert f"| Memgraph Lab | {lab_ver} |" in tools_readme
    assert f"GCC {gcc_ver}, binutils {binutils_ver}, GDB SH simulator {sim_ver}" in tools_readme
    assert f"| Python | {py_minor} |" in tools_readme
    assert f"| Poppler | {poppler_ver} |" in tools_readme


def test_no_dangling_retired_paths_in_tracked_markdown():
    git_bin = shutil.which("git") or "git"
    listed = subprocess.run(
        [git_bin, "ls-files", "-z", "--", "*.md"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    hits: list[str] = []
    for rel in sorted(filter(None, listed.split("\0"))):
        path = ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        hits.extend(
            f"{rel}: references retired path {retired}"
            for retired in RETIRED_DOC_PATHS
            if retired in text
        )
    assert not hits, "\n".join(hits)
