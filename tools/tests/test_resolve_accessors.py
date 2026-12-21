"""Synthetic Ghidra operand provenance, independent of stock ROM exports."""

import csv
import json
import os
import shutil
import subprocess

import pytest

from kb import repo


@pytest.mark.slow
def test_census_provenance_with_the_installed_ghidra(tmp_path):
    if not os.environ.get("GHIDRA_HOME", ""):
        brew = shutil.which("brew")
        if brew is None:
            pytest.skip("Ghidra requires GHIDRA_HOME or its Homebrew installation")
        installed = subprocess.run(
            [brew, "--prefix", "ghidra"], capture_output=True, text=True, check=False
        )
        if installed.returncode:
            pytest.skip("Ghidra is not installed in Homebrew")
    project = tmp_path / "project"
    project.mkdir()
    image = tmp_path / "synthetic.bin"
    image.write_bytes(b"\x00")
    result = subprocess.run(
        [
            str(repo.ROOT / "tools/ghidra/headless-analyze.sh"),
            str(project),
            "census-invariant",
            "-import",
            str(image),
            "-processor",
            "SuperH:BE:32:SH-2A",
            "-loader",
            "BinaryLoader",
            "-loader-baseAddr",
            "0x0",
            "-noanalysis",
            "-readOnly",
            "-deleteProject",
            "-scriptPath",
            str(repo.ROOT / "tools/ghidra"),
            "-postScript",
            "CensusInvariant.java",
            str(tmp_path),
            "-log",
            str(tmp_path / "headless.log"),
            "-scriptlog",
            str(tmp_path / "script.log"),
        ],
        cwd=repo.ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=180,
        check=False,
    )
    (tmp_path / "process.log").write_text(result.stdout)
    assert result.returncode == 0, result.stdout[-12000:]
    receipt = tmp_path / "result.json"
    assert receipt.is_file(), result.stdout[-12000:]
    assert json.loads(receipt.read_text()) == {"result": "pass"}
    with (tmp_path / "selector.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    assert [(row["df_r4"], row["df_r5"], row["k5"]) for row in rows] == [
        ("00015022", "", "dyn"),
        ("00015042", "0000c3ff", "phi"),
    ]
    with (tmp_path / "nested.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    assert [(row["df_r4"], row["df_r5"], row["df_r6"]) for row in rows] == [
        ("0000a09a", "00013026", "00013046"),
        ("0000a0da", "00013026", "00013046"),
        ("0000a01a", "00013026", "0001304e"),
        ("0000a05a", "00013026", "0001304e"),
    ]
    with (tmp_path / "omitted-axis.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    assert {row["df_r4"]: (row["df_r5"], row["k5"]) for row in rows} == {
        "00016fa6": ("", "dyn"),
        "00016fe6": ("00016e26", "phi"),
    }
    for kind in ("shared_sp", "shared_copy"):
        with (tmp_path / f"{kind}.csv").open(newline="") as source:
            rows = list(csv.DictReader(source))
        assert [(row["df_r4"], row["df_r5"], row["k5"]) for row in rows] == [
            ("00015022", "00015d60", kind),
            ("00015042", "00015d60", kind),
        ]
