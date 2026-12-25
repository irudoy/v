"""Read-only projection checks and shared definition-model transaction reads."""

from unittest import mock

import pytest

from kb import api as kb_api
from tools import projection_check
from tools.mapkit import definition_model


def test_projection_check_accepts_matching_directory(tmp_path):
    expected = {"a.txt": b"one\n", "b.txt": b"two\n"}
    for name, content in expected.items():
        (tmp_path / name).write_bytes(content)

    projection_check.compare(expected, tmp_path, ("*.txt",), regenerate="regen")


@pytest.mark.parametrize("drift", ["changed", "missing"])
def test_projection_check_rejects_drift_without_modifying_files(tmp_path, drift):
    expected = {"a.txt": b"one\n", "b.txt": b"two\n"}
    for name, content in expected.items():
        (tmp_path / name).write_bytes(content)
    path = tmp_path / "a.txt"
    if drift == "changed":
        path.write_bytes(b"drift\n")
    else:
        path.unlink()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}

    with pytest.raises(
        ValueError, match="differs from its rendering" if drift == "changed" else "missing"
    ):
        projection_check.compare(expected, tmp_path, ("*.txt",), regenerate="regen")

    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before


def test_projection_check_rejects_unexpected_files_without_deletion(tmp_path):
    expected = {"a.txt": b"one\n"}
    (tmp_path / "a.txt").write_bytes(b"one\n")
    (tmp_path / "extra.txt").write_bytes(b"extra\n")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}

    with pytest.raises(ValueError, match="unexpected projection file"):
        projection_check.compare(expected, tmp_path, ("*.txt",), regenerate="regen")

    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before


def test_definition_fetch_borrows_the_existing_transaction():
    transaction = mock.Mock()
    transaction.run.side_effect = [
        [{"layout": "7mfk", "own_maps": 1, "fallback_rom": "JK08A"}],
        *([] for _ in range(32)),
    ]
    with mock.patch.object(kb_api, "read_session", side_effect=AssertionError("nested read")):
        assert definition_model.fetch("JK08A", graph=transaction) == ({}, {})
    assert transaction.run.call_count > 1
