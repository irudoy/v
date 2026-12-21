"""Long-lived readers follow exact inputs and withhold incoherent answers."""

import hashlib
from argparse import Namespace
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from kb.repo import KbError

from kb import cli, derive, fingerprint, mcp, reader, repo
from kb import compile as kb_compile
from tools.kb.tests.test_derive import image


@pytest.fixture
def compiler_inputs(tmp_path, monkeypatch, isolated_compiler_cache):
    source = tmp_path / "source.txt"
    source.write_text("first")
    monkeypatch.setattr(fingerprint, "inputs", lambda root: ["source.txt"])
    kb_compile.cached.cache_clear()
    yield source
    kb_compile.cached.cache_clear()


def test_two_checks_observe_an_edit_in_the_same_process(tmp_path, monkeypatch, compiler_inputs):
    builds = []

    def build(root):
        value = compiler_inputs.read_text()
        builds.append(value)
        return SimpleNamespace(value=value)

    monkeypatch.setattr(kb_compile, "build", build)
    monkeypatch.setattr(cli.lock, "timeout_of", lambda root: 2)
    monkeypatch.setattr(
        cli,
        "CHECKS",
        {
            "probe": lambda root: (
                [] if cast("Any", kb_compile.cached(root)).value == "first" else ["edited source"]
            )
        },
    )
    monkeypatch.setattr(cli.passes, "INPUTS", {"probe": lambda root: {"source.txt"}})
    monkeypatch.setattr(cli.passes, "common", lambda root: set())
    original = cli.command_check
    monkeypatch.setattr(cli, "command_check", lambda args: original(args, tmp_path))
    assert mcp.run("check", {"only": ["probe"]})[0] == 0
    assert mcp.run("check", {"only": ["probe"]})[0] == 0
    assert builds == ["first"]
    compiler_inputs.write_text("second, changed")
    code, text = mcp.run("check", {"only": ["probe"]})
    assert code == 1 and "edited source" in text
    assert builds == ["first", "second, changed"]


def test_model_changed_during_build_is_refused_and_never_cached(
    tmp_path, monkeypatch, compiler_inputs
):
    def changed(root):
        compiler_inputs.write_text("changed while compiling")
        return object()

    monkeypatch.setattr(kb_compile, "build", changed)
    with pytest.raises(KbError, match="inputs change"):
        kb_compile.cached(tmp_path)
    assert kb_compile.cached.cache_info().currsize == 0


@pytest.fixture
def pair_inputs(tmp_path, monkeypatch, isolated_literal_pair_cache):
    ranges = tmp_path / repo.L0 / "fixture" / "function_ranges.csv"
    ranges.parent.mkdir(parents=True)
    ranges.write_text("func_addr,start,len\n00000100,00000100,4\n")
    rom = tmp_path / "stock.bin"
    rom.write_bytes(image({0x100: 0xD107, 0x102: 0x8413}, [(0x120, bytes.fromhex("ffff1234"))]))
    layout = SimpleNamespace(image="fixture")
    catalog = {"fixture": repo.Image("fixture", rom, hashlib.sha256(rom.read_bytes()).hexdigest())}
    monkeypatch.setattr(repo, "layout", lambda name, root: layout)
    monkeypatch.setattr(repo, "images", lambda root: catalog)
    derive.literal_pairs.cache_clear()
    yield ranges, rom, catalog
    derive.literal_pairs.cache_clear()


def test_literal_pair_cache_follows_ranges_and_revalidates_changed_rom(tmp_path, pair_inputs):
    ranges, rom, catalog = pair_inputs
    first = derive.literal_pairs("fixture", tmp_path)
    assert len(first) == 1 and first[0].address == 0xFFFF1237
    assert derive.literal_pairs("fixture", tmp_path) is first
    ranges.write_text("func_addr,start,len\n00000100,00000100,2\n")
    assert derive.literal_pairs("fixture", tmp_path) == ()
    data = bytearray(rom.read_bytes())
    data[0x123] = 0x40
    rom.write_bytes(data)
    with pytest.raises(KbError, match="digest differs"):
        derive.literal_pairs("fixture", tmp_path)
    catalog["fixture"] = repo.Image("fixture", rom, hashlib.sha256(data).hexdigest())
    ranges.write_text("func_addr,start,len\n00000100,00000100,4\n")
    assert derive.literal_pairs("fixture", tmp_path)[0].address == 0xFFFF1243


def test_pair_inputs_changed_during_derivation_are_not_cached(tmp_path, monkeypatch, pair_inputs):
    ranges, _, _ = pair_inputs
    original = derive.function_pairs

    def changed(*args):
        result = original(*args)
        ranges.write_text("func_addr,start,len\n")
        return result

    monkeypatch.setattr(derive, "function_pairs", changed)
    with pytest.raises(KbError, match="inputs change"):
        derive.literal_pairs("fixture", tmp_path)
    assert derive.literal_pairs.cache_info().currsize == 0


@pytest.mark.parametrize("as_json", [False, True])
def test_complete_graph_answer_is_rendered_before_final_check_and_never_partially_printed(
    monkeypatch, capsys, as_json
):
    events = []

    @contextmanager
    def isolated(*args):
        events.append("lock")
        yield None
        events.append("check")
        raise KbError("source changes", code=6)

    class Data(dict[str, Any]):
        def items(self):
            assert events == ["lock"]
            events.append("render")
            return super().items()

    found = SimpleNamespace(data=Data(value=1))

    def text(budget):
        assert events == ["lock"]
        events.append("render")
        return "complete answer\n"

    found.text = text
    monkeypatch.setattr(reader, "graph_session", isolated)
    monkeypatch.setattr(cli, "budget_of", lambda *args: None)
    with pytest.raises(KbError):
        cli._answer(
            Namespace(no_sync=True, json=as_json), "brief", lambda source: cast("Any", found)
        )
    assert events == ["lock", "render", "check"]
    assert capsys.readouterr().out == ""


def test_source_only_answer_is_withheld_when_fingerprint_changes(monkeypatch, capsys):
    monkeypatch.setattr(cli.lock, "held", lambda root, **kw: nullcontext())
    values = iter(["before", "after"])
    monkeypatch.setattr(fingerprint, "compute", lambda root: next(values))

    @cli._source_read
    def answer(args, root=repo.ROOT):
        print("partial result")
        return 0

    with pytest.raises(KbError) as refused:
        answer(Namespace(), Path("root"))
    assert refused.value.code == 6
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("as_json", [False, True])
def test_cypher_never_publishes_rows_before_final_freshness_check(monkeypatch, capsys, as_json):
    class Result(list[Any]):
        def keys(self):
            return ["value"]

    @contextmanager
    def isolated(*args):
        yield SimpleNamespace(run=lambda *args: Result([{"value": 1}]))
        raise KbError("source changes", code=6)

    monkeypatch.setattr(reader, "session", isolated)
    monkeypatch.setattr(cli, "budget_of", lambda *args: None)
    with pytest.raises(KbError):
        cli.command_cypher(
            Namespace(param=[], query="RETURN 1 AS value", no_sync=True, json=as_json)
        )
    assert capsys.readouterr().out == ""
