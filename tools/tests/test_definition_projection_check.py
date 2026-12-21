"""Read-only byte and file-set checks for map ledgers and shared model reads."""

from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

from kb.repo import KbError
from tools import projection_check
from tools.mapkit import definition_model, definition_targets
from tools.maps import build_tracker


SOURCES = definition_targets.registered_sources()
FILES = [(build_tracker, f"{rom}.maps.csv") for rom in SOURCES]


@pytest.fixture
def renderer(tmp_path, monkeypatch):
    def prepare(module, *, fail=None):
        output = tmp_path / module.__name__.split(".")[-1]
        output.mkdir()
        active = []
        transaction = object()
        events = []

        @contextmanager
        def session():
            events.append("begin")
            active.append(transaction)
            try:
                yield transaction
            finally:
                active.pop()
                events.append("end")

        def write(rom, *paths, graph=None, **kwargs):
            assert active == [transaction]
            assert graph is transaction
            if rom == fail:
                raise RuntimeError("render failure")
            paths = (kwargs["tracker"],)
            for name in paths:
                path = Path(name)
                assert not path.is_relative_to(output)
                path.write_bytes(f"rendered {path.name}\n".encode())

        monkeypatch.setattr(module.reader, "session", session)
        monkeypatch.setattr(module, "emit_tracker", write)
        for owner, name in FILES:
            if owner is module:
                (output / name).write_bytes(f"rendered {name}\n".encode())
        return output, active, events

    return prepare


def snapshot(directory):
    return {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}


def test_check_retains_one_transaction_through_comparison_and_writes_no_outputs(renderer):
    output, active, events = renderer(build_tracker)
    before = snapshot(output)
    compare = projection_check.compare

    def compare_inside_read(*args, **kwargs):
        assert len(active) == 1
        events.append("compare")
        return compare(*args, **kwargs)

    with (
        mock.patch.object(projection_check, "compare", side_effect=compare_inside_read),
        mock.patch.object(build_tracker.os, "replace", side_effect=AssertionError("replace")),
    ):
        build_tracker.emit_all(output, check=True)
    assert events == ["begin", "compare", "end"]
    assert snapshot(output) == before
    assert len(list(output.iterdir())) == len(before)


@pytest.mark.parametrize("drift", ["changed", "missing"])
def test_every_registered_output_is_checked_and_preserved(renderer, drift):
    output, active, events = renderer(build_tracker)
    path = output / f"{SOURCES[0]}.maps.csv"
    if drift == "changed":
        path.write_bytes(path.read_bytes() + b"drift\n")
    else:
        path.unlink()
    before = snapshot(output)
    with pytest.raises(
        ValueError, match="differs from its rendering" if drift == "changed" else "missing"
    ):
        build_tracker.emit_all(output, check=True)
    assert snapshot(output) == before
    assert active == []
    assert events == ["begin", "end"]


def test_unexpected_outputs_are_rejected_without_deletion(renderer):
    output, _, _ = renderer(build_tracker)
    (output / "EXTRA.maps.csv").write_bytes(b"extra\n")
    before = snapshot(output)
    with pytest.raises(ValueError, match="unexpected projection file"):
        build_tracker.emit_all(output, check=True)
    assert snapshot(output) == before


def test_render_failure_preserves_every_existing_output(renderer):
    output, active, events = renderer(build_tracker, fail=SOURCES[0])
    before = snapshot(output)
    with pytest.raises(RuntimeError, match="render failure"):
        build_tracker.emit_all(output, check=True)
    assert snapshot(output) == before
    assert active == []
    assert events == ["begin", "end"]


def test_primary_read_failure_is_propagated_without_rendering_or_writing(renderer):
    output, _, _ = renderer(build_tracker)
    before = snapshot(output)
    with mock.patch.object(
        build_tracker.reader, "session", side_effect=KbError("unavailable", code=6)
    ):
        with pytest.raises(KbError, match="unavailable"):
            build_tracker.emit_all(output, check=True)
    assert snapshot(output) == before


def test_final_source_change_prevents_success_status(renderer, monkeypatch, capsys):
    output, _, _ = renderer(build_tracker)
    before = snapshot(output)
    original = build_tracker.emit_all
    original_session = build_tracker.reader.session

    @contextmanager
    def changed_read():
        with original_session() as transaction:
            yield transaction
        raise KbError("source fingerprint changes", code=6)

    monkeypatch.setattr(build_tracker.reader, "session", changed_read)
    monkeypatch.setattr(
        build_tracker, "emit_all", lambda output_dir=output, **kw: original(output_dir, **kw)
    )
    # The normal comparison succeeds; the final read check still refuses success.
    with pytest.raises(KbError, match="source fingerprint changes"):
        build_tracker.main(["all", "--check"])
    assert "status=PASS" not in capsys.readouterr().out
    assert snapshot(output) == before


@pytest.mark.parametrize("args", [[], ["all"]])
def test_check_cli_defaults_to_all_and_selects_check_mode(args):
    with mock.patch.object(build_tracker, "emit_all") as emit:
        build_tracker.main(args + ["--check"])
    emit.assert_called_once_with(check=True)


@pytest.mark.parametrize(
    "args", [["JK08A", "--check"], ["all", "out", "--check"], ["--check", "--check"]]
)
def test_check_cli_refuses_partial_sets_or_explicit_output_paths(args):
    with mock.patch.object(build_tracker, "emit_all") as emit:
        with pytest.raises(SystemExit):
            build_tracker.main(args)
    emit.assert_not_called()


def test_definition_fetch_borrows_the_existing_transaction():
    transaction = mock.Mock()
    transaction.run.return_value = []
    with mock.patch.object(
        definition_model.reader, "session", side_effect=AssertionError("nested read")
    ):
        assert definition_model.fetch("JK08A", graph=transaction) == ({}, {})
    assert transaction.run.call_count > 0
