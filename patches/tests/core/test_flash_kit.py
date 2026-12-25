"""Tests for the single-pass flash-kit builder."""

from __future__ import annotations

import hashlib
import json
import subprocess
import zipfile
from typing import TYPE_CHECKING

import pytest

from patches import flash_kit
from patches.tests.core.test_preflash import COMMIT, RUN_URL, Runner, built, edited, map_edits

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def test_build_flash_kit_from_previous_image_in_one_pass(tmp_path):
    prev = tmp_path / "1JK08A-prev.bin"
    prev_data = edited("JK08A", built("JK08A"), map_edits("JK08A"))
    prev.write_bytes(prev_data)

    session = tmp_path / "session.json"
    session.write_text(json.dumps({"version": 1, "tabs": []}), encoding="utf-8")
    guide = tmp_path / "guide.md"
    guide.write_text("# Rollout guide\n", encoding="utf-8")

    kit_dir = tmp_path / "jk08a-kit"
    result = flash_kit.build_flash_kit(
        rom="JK08A",
        output_dir=kit_dir,
        name="1JK08A-next",
        from_image_path=prev,
        session_path=session,
        guide_path=guide,
        local_defs=True,
        runner=Runner(),
    )

    assert result.rom == "JK08A"
    assert result.commit == COMMIT
    assert result.ci_run_url == RUN_URL
    assert result.image_path == kit_dir / "firmware" / "1JK08A-next.bin"
    assert result.image_path.read_bytes() == prev_data
    # No intermediate -base.bin or manifest sidecars should exist in the kit.
    assert not list(kit_dir.rglob("*-base.bin"))
    assert not list(kit_dir.rglob("*.manifest.json"))
    # Stock image and previous image rollback are included automatically.
    assert (kit_dir / "firmware" / "1JK08A-20260726-stock.bin").is_file()
    assert (kit_dir / "firmware" / "1JK08A-prev.bin").is_file()
    assert (kit_dir / "firmware" / "1JK08A-next.calibration.toml").is_file()
    assert (kit_dir / "dashboard" / "session.json").is_file()
    assert (kit_dir / "defs" / "rom-defs" / "index.json").is_file()
    assert (kit_dir / "defs" / "rom-defs" / "7mfk.romdef.json").is_file()
    assert (kit_dir / "guide.md").is_file()

    # SHA256SUMS.txt matches every file in the kit.
    sums_lines = (kit_dir / "SHA256SUMS.txt").read_text("utf-8").splitlines()
    assert len(sums_lines) == result.file_count
    for line in sums_lines:
        digest, rel = line.split("  ", 1)
        assert hashlib.sha256((kit_dir / rel).read_bytes()).hexdigest() == digest


def test_build_flash_kit_downloads_release_assets(tmp_path):
    base_runner = Runner()
    commands = []

    def runner(
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        capture_output: bool = False,
        text: bool = False,
        check: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        command = list(args)
        commands.append(command)
        if command[:3] == ["gh", "release", "download"]:
            out_dir = command[command.index("--dir") + 1]
            if "vq-defs-*.zip" in command:
                archive = tmp_path / "dl" / "vq-defs-test.zip"
                archive.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(
                        "defs/rom-defs/index.json",
                        json.dumps(
                            {
                                "schema_version": 1,
                                "pack_format": "sharded-v1",
                                "shards": [{"file": "7mfk.romdef.json", "roms": ["JK08A"]}],
                                "roms": {"JK08A": {"shard": "7mfk.romdef.json"}},
                            }
                        ),
                    )
                    zf.writestr(
                        "defs/rom-defs/7mfk.romdef.json",
                        json.dumps({"schema_version": 1, "roms": []}),
                    )
                    zf.writestr("defs/README.md", "docs\n")
                (tmp_path / "dl" / "vq-defs-test.zip").replace(f"{out_dir}/vq-defs-test.zip")
            elif "nulz-plugin-vq-v*.zip" in command:
                (tmp_path / "_dummy").write_bytes(b"plugin-zip")
                (tmp_path / "_dummy").replace(f"{out_dir}/nulz-plugin-vq-v1.0.0.zip")
            elif "nulz-v*-windows-x64-setup.exe" in command:
                for fname in (
                    "nulz-v1.0.0-windows-x64-setup.exe",
                    "nulz-v1.0.0-macos-arm64.zip",
                ):
                    (tmp_path / "_dummy").write_bytes(b"studio-bin")
                    (tmp_path / "_dummy").replace(f"{out_dir}/{fname}")
            return subprocess.CompletedProcess(command, 0, "", "")
        return base_runner(command, cwd=cwd, capture_output=capture_output, text=text, check=check)

    kit_dir = tmp_path / "kit-release"
    rc = flash_kit.main(
        [
            "--rom",
            "JK08A",
            "--output-dir",
            str(kit_dir),
            "--name",
            "1JK08A-test",
            "--release",
            "build-test",
            "--skip-ci",
        ],
        runner=runner,
    )
    assert rc == 0
    assert (kit_dir / "dashboard" / "nulz-plugin-vq-v1.0.0.zip").is_file()
    assert not (kit_dir / "dashboard" / "nulz-v1.0.0-windows-x64-setup.exe").exists()
    assert (kit_dir / "defs" / "rom-defs" / "index.json").is_file()
    assert (kit_dir / "defs" / "rom-defs" / "7mfk.romdef.json").is_file()
    assert list((kit_dir / "defs").iterdir()) == [kit_dir / "defs" / "rom-defs"]

    kit_with_studio = tmp_path / "kit-release-studio"
    rc = flash_kit.main(
        [
            "--rom",
            "JK08A",
            "--output-dir",
            str(kit_with_studio),
            "--name",
            "1JK08A-test",
            "--release",
            "build-test",
            "--studio-release",
            "v1.0.0",
            "--skip-ci",
        ],
        runner=runner,
    )
    assert rc == 0
    assert (kit_with_studio / "dashboard" / "nulz-plugin-vq-v1.0.0.zip").is_file()
    assert (kit_with_studio / "dashboard" / "nulz-v1.0.0-windows-x64-setup.exe").is_file()
    assert (kit_with_studio / "dashboard" / "nulz-v1.0.0-macos-arm64.zip").is_file()
    assert any("--repo" in cmd and flash_kit.DEFAULT_STUDIO_REPO in cmd for cmd in commands)


def test_build_flash_kit_refuses_dirty_firmware_unless_skip_ci(tmp_path, capsys):
    kit_dir = tmp_path / "kit-dirty"
    rc = flash_kit.main(
        ["--rom", "JK08A", "--output-dir", str(kit_dir)],
        runner=Runner(status=" M patches/build_rom.py\n"),
    )
    assert rc == 1
    assert "FLASH_KIT status=REFUSE" in capsys.readouterr().err
    assert not (kit_dir / "firmware").exists()


def test_build_flash_kit_packages_json_defs_for_exact_code_sibling(tmp_path):
    kit_dir = tmp_path / "jk03a-kit"
    result = flash_kit.build_flash_kit(
        rom="JK03A",
        output_dir=kit_dir,
        name="1JK03A-test",
        local_defs=True,
        skip_ci=True,
        runner=Runner(),
    )
    assert result.rom == "JK03A"
    assert (kit_dir / "defs" / "rom-defs" / "index.json").is_file()
    assert (kit_dir / "defs" / "rom-defs" / "7mfk.romdef.json").is_file()
    assert list((kit_dir / "defs").iterdir()) == [kit_dir / "defs" / "rom-defs"]

    # Release download fails closed if defs/rom-defs/index.json is absent from vq-defs-*.zip.
    def missing_json_runner(
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        capture_output: bool = False,
        text: bool = False,
        check: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        command = list(args)
        if command[:3] == ["gh", "release", "download"]:
            out_dir = command[command.index("--dir") + 1]
            if "vq-defs-*.zip" in command:
                archive = tmp_path / "dl" / "vq-defs-missing.zip"
                archive.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr("defs/README.md", "docs\n")
                archive.replace(f"{out_dir}/vq-defs-missing.zip")
            elif "nulz-plugin-vq-v*.zip" in command:
                dummy = tmp_path / "_dummy"
                dummy.write_bytes(b"plugin-zip")
                dummy.replace(f"{out_dir}/nulz-plugin-vq-v1.0.0.zip")
            return subprocess.CompletedProcess(command, 0, "", "")
        return Runner()(command, cwd=cwd, capture_output=capture_output, text=text, check=check)

    with pytest.raises(flash_kit.FlashKitError, match="missing defs/rom-defs/index.json"):
        flash_kit.build_flash_kit(
            rom="JK03A",
            output_dir=tmp_path / "jk03a-missing",
            release="build-test",
            skip_ci=True,
            runner=missing_json_runner,
        )
