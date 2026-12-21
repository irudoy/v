"""Tests for the physical line-count limit check (`tools/check_file_limits.py`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tools import check_file_limits

if TYPE_CHECKING:
    from pathlib import Path


def _write_pyproject(root: Path, *, max_lines: int = 10, test_max_lines: int = 20) -> None:
    (root / "pyproject.toml").write_text(
        "[tool.file_limits]\n"
        f"max_lines = {max_lines}\n"
        f"test_max_lines = {test_max_lines}\n"
        'exclude = [".venv", "generated/auto.py"]\n',
        encoding="utf-8",
    )


def _write_lines(path: Path, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"x = {i}\n" for i in range(count)), encoding="utf-8")


def test_load_config_reads_limits_and_excludes(tmp_path: Path) -> None:
    _write_pyproject(tmp_path, max_lines=800, test_max_lines=1500)
    cfg = check_file_limits.load_config(tmp_path / "pyproject.toml")
    assert cfg.max_lines == 800
    assert cfg.test_max_lines == 1500
    assert cfg.exclude == (".venv", "generated/auto.py")


def test_load_config_rejects_missing_or_invalid_section(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing"):
        check_file_limits.load_config(tmp_path / "pyproject.toml")

    (tmp_path / "pyproject.toml").write_text(
        "[tool.file_limits]\nmax_lines = 0\ntest_max_lines = 10\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="max_lines"):
        check_file_limits.load_config(tmp_path / "pyproject.toml")


def test_check_files_enforces_prod_test_limits_and_excludes(tmp_path: Path) -> None:
    _write_pyproject(tmp_path, max_lines=10, test_max_lines=20)
    _write_lines(tmp_path / "pkg" / "ok.py", 10)
    _write_lines(tmp_path / "pkg" / "too_big.py", 11)
    _write_lines(tmp_path / "pkg" / "tests" / "test_ok.py", 20)
    _write_lines(tmp_path / "pkg" / "tests" / "test_big.py", 21)
    _write_lines(tmp_path / "generated" / "auto.py", 50)
    _write_lines(tmp_path / ".venv" / "lib.py", 50)

    cfg = check_file_limits.load_config(tmp_path / "pyproject.toml")
    violations = check_file_limits.check_files(tmp_path, cfg)
    assert [(v.path.as_posix(), v.lines, v.limit, v.kind) for v in violations] == [
        ("pkg/tests/test_big.py", 21, 20, "test"),
        ("pkg/too_big.py", 11, 10, "prod"),
    ]


def test_main_checks_explicit_paths_and_reports_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_pyproject(tmp_path, max_lines=5, test_max_lines=10)
    _write_lines(tmp_path / "ok.py", 5)
    _write_lines(tmp_path / "bad.py", 6)

    assert check_file_limits.main(["--root", str(tmp_path), "ok.py"]) == 0
    assert check_file_limits.main(["--root", str(tmp_path), "bad.py"]) == 1
    captured = capsys.readouterr()
    assert "bad.py: 6 lines exceeds prod limit of 5" in captured.err


def test_check_files_skips_explicit_symlinks_and_counts_non_utf8_lines(tmp_path: Path) -> None:
    _write_pyproject(tmp_path, max_lines=3, test_max_lines=10)
    target = tmp_path / "target.py"
    target.write_bytes(b"# coding: latin-1\nx = '\xe9'\ny = 2\nz = 3\n")
    link = tmp_path / "link.py"
    link.symlink_to(target)

    cfg = check_file_limits.load_config(tmp_path / "pyproject.toml")
    assert check_file_limits.check_files(tmp_path, cfg, ["link.py"]) == []
    violations = check_file_limits.check_files(tmp_path, cfg, ["target.py"])
    assert [(v.path.as_posix(), v.lines) for v in violations] == [("target.py", 4)]
