import contextlib
import io
import re
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

import pytest
from kb.adapters import files as file_adapter
from kb.model import SymbolKey
from kb.repo import KbError

from kb import adapters, checks, cli, l0, names, repo, store, write
from kb import compile as kb_compile
from tools.kb.tests import writer_sources
from tools.kb.tests.write_test_support import (
    SPEC,
    assign,
    bind,
    isolated_feature_model,  # noqa: F401
    isolated_model,  # noqa: F401
    link,
    merge,
    move,
    new,
    planned,
    preserved_full_models,  # noqa: F401
    probe,
    source_order,  # noqa: F401
    stored,
)

pytestmark = pytest.mark.usefixtures("reuse_kb_source_parses", "source_order")


@pytest.fixture
def native_meaning_model(tmp_path, monkeypatch):
    """The isolated sources with a named meaning that has one JK78C symbol."""
    writer_sources.write_sources(tmp_path)
    document = {
        "summary": "Controlled JK78C word at ffff2000.",
        "width": 16,
        "signed": False,
        "symbol": [{"layout": "jk78c", "address": "ffff2000", "evidence": [SPEC]}],
    }
    path = store.path_of("ram", "native_probe")
    (tmp_path / path).write_text(store.render("ram", document), encoding="utf-8")
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    return kb_compile.build(tmp_path), path


def test_binds_on_later_layouts_keep_the_home_of_a_named_meaning(native_meaning_model):
    base, path = native_meaning_model
    _, texts, result = write.plan(
        [
            bind("native_probe/ram", "1nd:ffff3000", evidence=[SPEC]),
            bind("native_probe/ram", "1me3b:ffff3000", evidence=[SPEC]),
        ],
        base,
        write.model_resolver(base),
        root=base.root,
    )
    text = texts[path]
    assert text is not None
    assert tomllib.loads(text)["home"] == "jk78c"
    meaning = result.meaning_of(SymbolKey("jk78c", "ram", 0xFFFF2000))
    assert meaning is not None
    assert (meaning.home, sorted(meaning.symbols)) == ("jk78c", ["1me3b", "1nd", "jk78c"])


@pytest.fixture
def probe_store(tmp_path, monkeypatch):
    """A builder of the isolated sources with added ram meanings, by name."""
    writer_sources.write_sources(tmp_path)
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))

    def build(**documents):
        for name, document in documents.items():
            path = tmp_path / store.path_of("ram", name)
            path.write_text(store.render("ram", document), encoding="utf-8")
        return kb_compile.build(tmp_path)

    return build


SOURCE_ANCHOR = {"layout": "jk78c", "path": "defs/fixture.md", "anchor": "probe_word"}


@pytest.mark.parametrize("exported", [False, True])
def test_a_kernel_that_l0_holds_no_census_of_is_refused_before_any_write(
    tmp_path, monkeypatch, exported
):
    # The 1ME3B registry of the isolated sources names the image of its
    # layout, so its rows plan the census of 1me3b.
    writer_sources.write_sources(tmp_path)
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    config = tmp_path / repo.CONFIG
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "defs/registries/fixture-1me3b.interp.csv", "defs/registries/PROBE1ME3B.interp.csv"
        ),
        encoding="utf-8",
    )
    (tmp_path / "defs/registries/PROBE1ME3B.interp.csv").write_text(
        "wrapper,kernel\n", encoding="utf-8"
    )
    census = tmp_path / repo.L0 / "1me3b" / l0.Census.file("00020008")
    if exported:
        census.write_text("", encoding="utf-8")
    base = kb_compile.build(tmp_path)
    assert checks.census_check(base) == []
    # The 1me3b function of the isolated sources becomes its own kernel.
    meaning = "rev_fuel_cut_state_machine/fn"
    path = tmp_path / store.path_of("fn", "rev_fuel_cut_state_machine")
    before = path.read_text(encoding="utf-8")
    ops = [
        {
            "cmd": "set",
            "ref": meaning,
            "layout": "1me3b",
            "keys": {"interp": {"access": "implicit", "kernel": meaning, "cols": 16, "step": 16}},
        }
    ]
    if exported:
        _, texts, result = planned(base, *ops)
        assert checks.census_check(result) == []
        assert store.path_of("fn", "rev_fuel_cut_state_machine") in texts
        return
    with pytest.raises(KbError) as caught:
        planned(base, *ops)
    assert caught.value.code == 3
    assert str(caught.value) == (
        "the change adds 1 issues; nothing is written\n"
        "  census: kb/fn/rev_fuel_cut_state_machine.toml: 1me3b-00020008/fn: its [interp] plans "
        "the census of the kernel 00020008 on 1me3b, and the L0 of 1me3b lacks "
        "accessors.20008.csv; with the change in a batch file, run "
        "tools/ghidra/export-l0.sh 1me3b --batch <file>, then kb apply <file>, kb project, "
        "and make check"
    )
    assert path.read_text(encoding="utf-8") == before


def test_a_merge_moves_the_meaning_keys_that_the_target_lacks(probe_store):
    base = probe_store(
        probe_target=probe("1me3b:ffff4000"),
        probe_source=probe("jk78c:ffff4100", title="Probe word", source=[SOURCE_ANCHOR]),
    )
    _, texts, _ = planned(base, merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]))
    merged = stored(texts, "probe_target")
    assert (merged["title"], merged["source"]) == ("Probe word", [SOURCE_ANCHOR])
    assert texts[store.path_of("ram", "probe_source")] is None


def test_a_merge_of_two_values_of_one_key_is_refused_before_any_write(probe_store):
    base = probe_store(
        probe_target=probe("1me3b:ffff4000", title="Target word"),
        probe_source=probe("jk78c:ffff4100", title="Source word"),
    )
    with pytest.raises(KbError, match="disagree on title"):
        planned(base, merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]))


def test_a_merge_takes_the_home_of_the_prose_it_takes(probe_store):
    base = probe_store(
        probe_target=probe("1me3b:ffff4000"),
        probe_source=probe("jk78c:ffff4100", summary="JK78C word at ffff4100.", home="jk78c"),
    )
    _, texts, result = planned(base, merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]))
    merged = stored(texts, "probe_target")
    assert (merged["home"], merged["summary"]) == ("jk78c", "JK78C word at ffff4100.")
    assert result.meaning_of(SymbolKey("1me3b", "ram", 0xFFFF4000)).home == "jk78c"


def test_a_merge_keeps_the_home_of_a_target_with_its_own_prose(probe_store):
    base = probe_store(
        probe_target=probe("1me3b:ffff4000", summary="1ME3B word at ffff4000."),
        probe_source=probe("jk78c:ffff4100", home="jk78c"),
    )
    _, texts, _ = planned(base, merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]))
    assert stored(texts, "probe_target")["home"] == "1me3b"


def test_a_merge_refuses_prose_whose_home_differs_from_the_stated_home(probe_store):
    base = probe_store(
        probe_target=probe("1nd:ffff4000", "1me3b:ffff4000", home="1nd"),
        probe_source=probe("jk78c:ffff4100", summary="JK78C word at ffff4100.", home="jk78c"),
    )
    with pytest.raises(
        KbError,
        match="takes the summary of probe_source/ram, whose home is jk78c, and keeps the home 1nd",
    ):
        planned(base, merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]))


def test_a_move_carries_the_keys_of_its_entry_and_keeps_the_home_of_the_target(probe_store):
    source = probe("7mfk:ffff4100", "1nd:ffff4100", title="Source word")
    source["symbol"][1].update(signed=True, note="Note of the source meaning.")
    base = probe_store(
        probe_target=probe("jk78c:ffff4000", source=[SOURCE_ANCHOR]), probe_source=source
    )
    _, texts, _ = planned(base, move("1nd:ffff4100", "probe_target/ram", evidence=[SPEC]))
    target, left = stored(texts, "probe_target"), stored(texts, "probe_source")
    assert target["home"] == "jk78c" and target["source"] == [SOURCE_ANCHOR]
    # The entry keeps its keys besides the level and the note, which the move
    # states anew.
    [entry] = [entry for entry in target["symbol"] if entry["layout"] == "1nd"]
    assert entry["signed"] is True and "note" not in entry
    assert left["title"] == "Source word" and "home" not in left
    assert [entry["layout"] for entry in left["symbol"]] == ["7mfk"]


def anchor(place, **keys):
    """A `[[source]]` entry whose anchor names the function at `layout:address`."""
    layout, address = place.split(":")
    return {
        "layout": layout,
        "path": "defs/fixture.md",
        "sha256": "a" * 64,
        "sections": ["Probe"],
        "anchor": f"FUN_{address.upper()}",
        **keys,
    }


def by_anchor(entries):
    return sorted(entries, key=lambda entry: (entry["anchor"], entry.get("role", "")))


def test_merges_join_the_source_anchors_of_their_layouts(probe_store):
    # The second merge joins with the symbol that the first merge brings, and
    # an entry held by both sides appears once.
    base = probe_store(
        probe_target=probe("jk78c:ffff4000", source=[anchor("jk78c:ffff4000")]),
        probe_source=probe(
            "1nd:ffff4100", source=[anchor("1nd:ffff4100"), anchor("jk78c:ffff4000")]
        ),
        probe_third=probe(
            "1me3b:ffff4200",
            source=[anchor("1me3b:ffff4200"), anchor("1nd:ffff4100", role="reader")],
        ),
    )
    _, texts, _ = planned(
        base,
        merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]),
        merge("probe_target/ram", "probe_third/ram", evidence=[SPEC]),
    )
    assert by_anchor(stored(texts, "probe_target")["source"]) == by_anchor(
        [
            anchor("jk78c:ffff4000"),
            anchor("1nd:ffff4100"),
            anchor("1nd:ffff4100", role="reader"),
            anchor("1me3b:ffff4200"),
        ]
    )


@pytest.mark.parametrize(
    ("target", "other", "message"),
    [
        (
            [anchor("jk78c:ffff4000")],
            [anchor("jk78c:ffff4000", sha256="b" * 64)],
            (
                "probe_target/ram and probe_source/ram disagree on the digest of a source anchor: "
                f"probe_target/ram holds layout=jk78c path=defs/fixture.md sha256={'a' * 64} "
                "sections=['Probe'] anchor=FUN_FFFF4000 and probe_source/ram holds layout=jk78c "
                f"path=defs/fixture.md sha256={'b' * 64} sections=['Probe'] "
                "anchor=FUN_FFFF4000; the join keeps neither"
            ),
        ),
        (
            [anchor("1nd:ffff4300")],
            [],
            "the source anchor layout=1nd path=defs/fixture.md sha256="
            + "a" * 64
            + " sections=['Probe'] anchor=FUN_FFFF4300 of probe_target/ram names 1nd:ffff4300, and "
            "probe_source/ram has 1nd:ffff4100",
        ),
        (
            [{"path": "defs/fixture.md", "anchor": "probe_word"}],
            [],
            (
                "probe_target/ram holds the source anchor path=defs/fixture.md "
                "anchor=probe_word without a layout, which would cover 1nd"
            ),
        ),
    ],
    ids=["digest", "address", "layout"],
)
def test_a_merge_refuses_source_anchors_that_contradict(probe_store, target, other, message):
    base = probe_store(
        probe_target=probe("jk78c:ffff4000", source=target),
        probe_source=probe("1nd:ffff4100", source=other),
    )
    with pytest.raises(KbError, match=re.escape(message)) as caught:
        planned(base, merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]))
    assert caught.value.code == 3


def test_a_merge_of_the_files_of_one_meaning_joins_their_source_anchors(probe_store):
    base = probe_store(
        **{
            "probe_target": probe("jk78c:ffff4000", source=[anchor("jk78c:ffff4000")]),
            "sturdy-marmot": probe(
                "jk78c:ffff4000:sturdy-marmot", source=[anchor("jk78c:ffff4000", role="reader")]
            ),
        }
    )
    _, texts, _ = planned(base, merge("probe_target/ram", "sturdy-marmot/ram"))
    assert texts[store.path_of("ram", "sturdy-marmot")] is None
    assert by_anchor(stored(texts, "probe_target")["source"]) == by_anchor(
        [anchor("jk78c:ffff4000"), anchor("jk78c:ffff4000", role="reader")]
    )


def test_a_move_carries_the_source_anchors_of_its_layout(probe_store):
    base = probe_store(
        probe_target=probe("jk78c:ffff4000", source=[anchor("jk78c:ffff4000")]),
        probe_source=probe(
            "7mfk:ffff4100",
            "1nd:ffff4100",
            source=[anchor("7mfk:ffff4100"), anchor("1nd:ffff4100")],
        ),
    )
    _, texts, _ = planned(base, move("1nd:ffff4100", "probe_target/ram", evidence=[SPEC]))
    target, left = stored(texts, "probe_target"), stored(texts, "probe_source")
    assert by_anchor(target["source"]) == by_anchor(
        [anchor("jk78c:ffff4000"), anchor("1nd:ffff4100")]
    )
    assert left["source"] == [anchor("7mfk:ffff4100")]


def test_a_move_refuses_a_target_anchor_at_another_address(probe_store):
    base = probe_store(
        probe_target=probe("jk78c:ffff4000", source=[anchor("1nd:ffff4300")]),
        probe_source=probe("7mfk:ffff4100", "1nd:ffff4100"),
    )
    with pytest.raises(
        KbError,
        match=re.escape(
            "anchor=FUN_FFFF4300 of probe_target/ram names 1nd:ffff4300, and "
            "probe_source/ram/1nd-ffff4100 has 1nd:ffff4100"
        ),
    ):
        planned(base, move("1nd:ffff4100", "probe_target/ram", evidence=[SPEC]))


def test_a_merge_joins_layouts_and_evidence_layouts_of_one_link(probe_store):
    # RPM states its writer link to the snapshot on 7mfk by `layouts`, and a
    # ledger depends on that 7mfk claim. The link of the absorbed meaning has
    # no `layouts`, so the merge alone would narrow its claim.
    at = {**SPEC, "at": "jk78c:ffff1300"}
    base = probe_store(
        probe_source=probe(
            "jk78c:ffff1300",
            link=[
                {
                    "type": "writer",
                    "to": "coherent_snapshot/fn",
                    "relies": "structure",
                    "supports": "identity",
                    "reverse_relies": "structure",
                    "reverse_supports": "identity",
                    "evidence": [at],
                }
            ],
        )
    )
    with pytest.raises(
        KbError,
        match="joins an entry without layouts and an entry with "
        r"layouts = \['7mfk'\]",
    ) as caught:
        planned(base, merge("rpm/ram", "probe_source/ram", evidence=[SPEC]))
    assert caught.value.code == 3
    restrict = link(
        "probe_source/ram",
        "writer",
        "coherent_snapshot/fn",
        cmd="set-link",
        keys={"layouts": ["jk78c"]},
    )
    _, texts, result = planned(
        base, restrict, merge("rpm/ram", "probe_source/ram", evidence=[SPEC])
    )
    [joined] = [
        item for item in stored(texts, "rpm")["link"] if item["to"] == "coherent_snapshot/fn"
    ]
    assert (joined["layouts"], joined["evidence"]) == (["7mfk", "jk78c"], [at])
    [link_] = [
        item
        for item in result.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF11BC)).links
        if item.to.key == "coherent_snapshot/fn"
    ]
    assert link_.stated == {"7mfk", "jk78c"}


def test_a_set_link_on_a_link_to_a_merged_meaning_joins_the_merge_batch(probe_store):
    # The input link of the reader names the meaning that the merge absorbs,
    # and its restriction joins the batch of the merge in either order.
    base = probe_store(
        probe_target=probe("1me3b:ffff4000"),
        probe_source=probe("jk78c:ffff4100"),
        probe_reader=probe(
            "7mfk:ffff4300", link=[{"type": "input", "to": "probe_source/ram", "evidence": [SPEC]}]
        ),
    )
    joining = merge("probe_target/ram", "probe_source/ram", evidence=[SPEC])
    before = link(
        "probe_reader/ram", "input", "probe_source/ram", cmd="set-link", keys={"layouts": ["jk78c"]}
    )
    after = {**before, "to": "probe_target/ram"}
    _, first, between = planned(base, before)
    _, second, _ = planned(between, joining)
    for ops in ((before, joining), (joining, after)):
        _, texts, _ = planned(base, *ops)
        assert texts == {**first, **second}
    assert stored(texts, "probe_reader")["link"] == [
        {"type": "input", "to": "probe_target/ram", "layouts": ["jk78c"], "evidence": [SPEC]}
    ]
    with pytest.raises(
        KbError,
        match="op 2: probe_source/ram joins probe_target/ram earlier "
        "in this change; a later operation names "
        "probe_target/ram",
    ) as caught:
        planned(base, joining, before)
    assert caught.value.code == 3


@pytest.mark.parametrize("with_set_link", [False, True])
def test_a_merge_chain_moves_every_symbol_that_an_earlier_merge_brought(probe_store, with_set_link):
    # probe_source joins probe_target, which then joins probe_last: the
    # second merge brings the symbol that the first one moved into the
    # pending file of probe_target.
    base = probe_store(
        probe_reader=probe(
            "7mfk:ffff4300", link=[{"type": "input", "to": "probe_source/ram", "evidence": [SPEC]}]
        ),
        probe_source=probe("jk78c:ffff4100"),
        probe_target=probe("1nd:ffff4200"),
        probe_last=probe("1me3b:ffff4400"),
    )
    restrict = link(
        "probe_reader/ram", "input", "probe_source/ram", cmd="set-link", keys={"layouts": ["jk78c"]}
    )
    first = merge("probe_target/ram", "probe_source/ram", evidence=[SPEC])
    second = merge(
        "probe_last/ram",
        "probe_target/ram",
        evidence=[{**SPEC, "at": "1nd:ffff4200"}, {**SPEC, "at": "jk78c:ffff4100"}],
    )
    leading = [restrict] if with_set_link else []
    _, texts_one, between = planned(base, *leading, first)
    _, texts_two, sequential = planned(between, second)
    _, texts, result = planned(base, *leading, first, second)
    assert texts == {**texts_one, **texts_two}
    for model in (result, sequential):
        for layout, address in (("jk78c", 0xFFFF4100), ("1nd", 0xFFFF4200), ("1me3b", 0xFFFF4400)):
            assert model.meaning_of(SymbolKey(layout, "ram", address)).key == "probe_last/ram"
    assert stored(texts, "probe_reader")["link"][0]["to"] == "probe_last/ram"
    rename_op = {"cmd": "rename", "meaning": "probe_last/ram", "name": "probe_final"}
    _, texts, result = planned(base, *leading, first, second, rename_op)
    assert stored(texts, "probe_reader")["link"][0]["to"] == "probe_final/ram"
    assert result.meaning_of(SymbolKey("jk78c", "ram", 0xFFFF4100)).key == "probe_final/ram"


@pytest.mark.parametrize("renamed", [False, True])
def test_the_reviews_follow_each_merge_and_a_later_rename(probe_store, monkeypatch, renamed):
    # A reviewed claim of probe_source follows it into probe_target, then
    # into probe_last, then to the name that the batch gives the survivor.
    base = probe_store(
        probe_source=probe("jk78c:ffff4100"),
        probe_target=probe("1nd:ffff4200"),
        probe_last=probe("1me3b:ffff4400"),
    )
    from kb import reconciliation

    calls = []
    monkeypatch.setattr(
        reconciliation, "rebase", lambda before, after, renames: calls.append(dict(renames))
    )
    ops = [
        merge("probe_target/ram", "probe_source/ram", evidence=[SPEC]),
        merge(
            "probe_last/ram",
            "probe_target/ram",
            evidence=[{**SPEC, "at": "1nd:ffff4200"}, {**SPEC, "at": "jk78c:ffff4100"}],
        ),
    ]
    if renamed:
        ops.append({"cmd": "rename", "meaning": "probe_last/ram", "name": "probe_final"})
    planned(base, *ops)
    assert calls == [
        {
            "probe_source/ram": "probe_target/ram",
            "probe_target/ram": "probe_last/ram",
            **({"probe_last/ram": "probe_final/ram"} if renamed else {}),
        }
    ]


@pytest.mark.parametrize(
    "ops,replaced",
    [
        # A meaning that the change starts joins a meaning of the base.
        (
            [merge("probe_target/ram", "probe_new/ram", evidence=[SPEC])],
            {"probe_new/ram": "probe_target/ram"},
        ),
        # It takes a meaning of the base and then joins another one.
        (
            [
                merge("probe_new/ram", "probe_target/ram", evidence=[SPEC]),
                merge(
                    "probe_last/ram",
                    "probe_new/ram",
                    evidence=[{**SPEC, "at": "jk78c:ffff4100"}, {**SPEC, "at": "1nd:ffff4200"}],
                ),
            ],
            {"probe_target/ram": "probe_new/ram", "probe_new/ram": "probe_last/ram"},
        ),
        # It takes a meaning of the base and then a new name.
        (
            [
                merge("probe_new/ram", "probe_target/ram", evidence=[SPEC]),
                {"cmd": "rename", "meaning": "probe_new/ram", "name": "probe_final"},
            ],
            {"probe_target/ram": "probe_new/ram", "probe_new/ram": "probe_final/ram"},
        ),
    ],
)
def test_a_meaning_that_the_change_starts_passes_on_what_it_joins(
    probe_store, monkeypatch, ops, replaced
):
    base = probe_store(probe_target=probe("1nd:ffff4200"), probe_last=probe("1me3b:ffff4400"))
    from kb import reconciliation

    calls = []
    monkeypatch.setattr(
        reconciliation, "rebase", lambda before, after, renames: calls.append(dict(renames))
    )
    started = new("ram", "jk78c:ffff4100", name="probe_new", evidence=[SPEC], level="candidate")
    _, _, result = planned(base, started, *ops)
    final = list(replaced.values())[-1]
    assert result.meaning_of(SymbolKey("jk78c", "ram", 0xFFFF4100)).key == final
    assert calls == [replaced]


def test_entries_of_one_link_with_and_without_layouts_lift_the_restricted_union(probe_store):
    # Either order of the entries restricts the link to the listed layouts,
    # and the links check notes the narrowing without failing.
    free = {"type": "input", "to": "probe_source/ram", "evidence": [SPEC]}
    restricted = {
        "type": "input",
        "to": "probe_source/ram",
        "layouts": ["1me3b"],
        "note": "Restricted.",
    }
    for entries in ([free, restricted], [restricted, free]):
        base = probe_store(
            probe_source=probe("1me3b:ffff4100", "jk78c:ffff4100"),
            probe_reader=probe("1me3b:ffff4300", "jk78c:ffff4300", link=entries),
        )
        [lifted] = [item for item in base.links if item.owner.key == "probe_reader/ram"]
        assert lifted.props["layouts"] == ["1me3b"]
        assert checks._claimed(lifted) == ["1me3b"]
        assert base.mixed_links == [lifted]
        assert [issue.message for issue in checks.mixed_layouts(base)] == [
            (
                "input link to probe_source/ram joins entries with and without layouts and claims "
                "only 1me3b"
            )
        ]
        assert not [issue for issue in checks.links(base) if issue.subject == "probe_reader/ram"]
    base = probe_store(
        probe_source=probe("1me3b:ffff4100", "jk78c:ffff4100"),
        probe_reader=probe("1me3b:ffff4300", "jk78c:ffff4300", link=[free]),
    )
    assert base.mixed_links == [] and checks.mixed_layouts(base) == []


def test_link_evidence_outside_layouts_extends_them(probe_store):
    base = probe_store()
    at = {**SPEC, "at": "1nd:ffff11bc"}
    _, texts, result = planned(
        base, link("rpm/ram", "writer", "coherent_snapshot/fn", evidence=[at])
    )
    [held] = [item for item in stored(texts, "rpm")["link"] if item["to"] == "coherent_snapshot/fn"]
    assert (held["layouts"], held["evidence"]) == (["7mfk", "1nd"], [at])
    [link_] = [
        item
        for item in result.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF11BC)).links
        if item.to.key == "coherent_snapshot/fn"
    ]
    assert link_.stated == {"7mfk", "1nd"}


def test_a_home_change_moves_the_file_of_an_unnamed_meaning(probe_store):
    unnamed = probe(
        "1me3b:ffff4200:athletic-gharial", "jk78c:ffff4200:statuesque-puma", home="1me3b"
    )
    reader = probe(
        "7mfk:ffff4300", link=[{"type": "input", "to": "athletic-gharial/ram", "evidence": [SPEC]}]
    )
    base = probe_store(**{"athletic-gharial": unnamed, "probe_reader": reader})
    change, texts, result = planned(base, assign("athletic-gharial/ram", {"home": "jk78c"}))
    assert texts[store.path_of("ram", "athletic-gharial")] is None
    moved = stored(texts, "statuesque-puma")
    assert moved["home"] == "jk78c"
    assert store.path_of("ram", "probe_reader") not in texts
    meaning = result.meaning_of(SymbolKey("1me3b", "ram", 0xFFFF4200))
    assert (meaning.key, meaning.home) == ("statuesque-puma/ram", "jk78c")
    assert change.lines[-1] == (
        "move kb/ram/athletic-gharial.toml to "
        "kb/ram/statuesque-puma.toml: the home of "
        "athletic-gharial/ram is jk78c"
    )
    with pytest.raises(
        KbError,
        match=(
            "athletic-gharial/ram moves to statuesque-puma/ram by a change of its home earlier "
            "in this change; put the home change last in the batch"
        ),
    ):
        planned(
            base,
            assign("athletic-gharial/ram", {"home": "jk78c"}),
            assign("athletic-gharial/ram", {"note": "probe"}),
        )


class OverlayTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        for name in ("kept", "removed"):
            path = self.root / store.path_of("ram", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(store.render("ram", {"title": name}), encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def test_an_overlay_adds_replaces_and_removes_files(self):
        overlay = {
            store.path_of("ram", "added"): 'title = "added"\n',
            store.path_of("ram", "kept"): 'title="kept"\n',
            store.path_of("ram", "removed"): None,
        }
        self.assertEqual(
            [name for _, name, _ in store.files(self.root, cast("Any", overlay))], ["added", "kept"]
        )
        self.assertEqual(
            store.load(self.root, store.path_of("ram", "added"), overlay), {"title": "added"}
        )
        self.assertEqual(
            [issue.subject for issue in store.canonical(self.root, overlay)], ["kept/ram"]
        )
        self.assertEqual(store.canonical(self.root), [])
        with self.assertRaises(FileNotFoundError):
            store.load(self.root, store.path_of("ram", "removed"), overlay)

    def test_an_overlay_replaces_the_names(self):
        text = "layout,kind,address,name,former\n7mfk,ram,ffff1000,gentle-otter,brisk-lynx\n"
        self.assertEqual(
            names.read(self.root, {names.PATH: text}),
            [names.Row("7mfk", "ram", 0xFFFF1000, "gentle-otter", ("brisk-lynx",))],
        )
        self.assertEqual(names.read(self.root), [])


class ArgumentsTest(unittest.TestCase):
    def test_evidence_is_a_toml_inline_table(self):
        self.assertEqual(
            write.parse_evidence('kind = "l0", at = "7mfk:0004e070"'),
            {"kind": "l0", "at": "7mfk:0004e070"},
        )
        self.assertEqual(
            write.parse_evidence('{kind = "spec", key = "x"}'), {"kind": "spec", "key": "x"}
        )
        with self.assertRaises(KbError) as caught:
            write.parse_evidence("kind = l0")
        self.assertEqual(caught.exception.code, 2)

    def test_a_batch_holds_op_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ops.toml"
            path.write_text(
                '[[op]]\ncmd = "absent"\nmeaning = "x/ram"\nlayout = "1nd"\n\n'
                '[[op.evidence]]\nkind = "spec"\nkey = "y"\n',
                encoding="utf-8",
            )
            self.assertEqual(
                write.read_batch(path),
                [
                    {
                        "cmd": "absent",
                        "meaning": "x/ram",
                        "layout": "1nd",
                        "evidence": [{"kind": "spec", "key": "y"}],
                    }
                ],
            )
            path.write_text('title = "x"\n', encoding="utf-8")
            with self.assertRaises(KbError) as caught:
                write.read_batch(path)
            self.assertEqual(caught.exception.code, 2)

    def test_the_commands_pass_their_operations_to_apply(self):
        stub = write.Change(mock.Mock(names=[]), cast("Any", None))
        stub.lines = ["bind x"]
        path = Path("kb/ram/x.toml")
        with mock.patch.object(write, "apply", return_value=(stub, {path: "a\n"})) as applied:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(
                    [
                        "bind",
                        "x/ram",
                        "jk00c:ffff1000",
                        "--from",
                        "7mfk",
                        "--evidence",
                        'kind = "l0", at = "jk00c:00040000"',
                    ]
                )
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "kb/ram/x.toml: written\nbind x\n")
        ops = applied.call_args.args[0]
        self.assertEqual(
            ops,
            [
                {
                    "cmd": "bind",
                    "meaning": "x/ram",
                    "symbol": "jk00c:ffff1000",
                    "evidence": [{"kind": "l0", "at": "jk00c:00040000"}],
                    "from": "7mfk",
                    "level": None,
                    "note": None,
                }
            ],
        )
        self.assertFalse(applied.call_args.kwargs["dry_run"])

    def test_merge_prints_the_files_it_removes(self):
        stub = write.Change(mock.Mock(names=[]), cast("Any", None))
        stub.lines = ["merge y"]
        texts = {Path("kb/fn/x.toml"): "a\n", Path("kb/fn/y.toml"): None}
        with mock.patch.object(write, "apply", return_value=(stub, texts)) as applied:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["merge", "x/fn", "y/fn", "--from", "7mfk"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "kb/fn/x.toml: written\nkb/fn/y.toml: removed\nmerge y\n")
        self.assertEqual(
            applied.call_args.args[0],
            [{"cmd": "merge", "meaning": "x/fn", "other": "y/fn", "evidence": [], "from": "7mfk"}],
        )

    def test_set_and_move_pass_their_operations_to_apply(self):
        stub = write.Change(mock.Mock(names=[]), cast("Any", None))
        with (
            mock.patch.object(write, "apply", return_value=(stub, {})) as applied,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.main(["set", "x/ram", "level=code", "note=", "--layout", "jk00c"])
            cli.main(
                [
                    "move",
                    "x/ram/jk78c",
                    "jk78c:ffff450b",
                    "--evidence",
                    'kind = "l0", at = "jk78c:000fcbec"',
                    "--level",
                    "code",
                ]
            )
        self.assertEqual(
            [call.args[0] for call in applied.call_args_list],
            [
                [
                    {
                        "cmd": "set",
                        "ref": "x/ram",
                        "layout": "jk00c",
                        "keys": {"level": "code"},
                        "unset": ["note"],
                    }
                ],
                [
                    {
                        "cmd": "move",
                        "symbol": "x/ram/jk78c",
                        "to": "jk78c:ffff450b",
                        "evidence": [{"kind": "l0", "at": "jk78c:000fcbec"}],
                        "from": None,
                        "level": "code",
                        "note": None,
                    }
                ],
            ],
        )

    def test_new_link_unlink_and_rename_pass_their_operations_to_apply(self):
        stub = write.Change(mock.Mock(names=[]), cast("Any", None))
        with (
            mock.patch.object(write, "apply", return_value=(stub, {})) as applied,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.main(
                [
                    "new",
                    "ram",
                    "7mfk:ffff0ff0",
                    "--name",
                    "probe_cell",
                    "--evidence",
                    'kind = "spec", path = "tools/kb/SPEC.md"',
                    "--level",
                    "candidate",
                    "--note",
                    "probe",
                ]
            )
            cli.main(["new", "feature", "probe_feature"])
            cli.main(
                [
                    "link",
                    "x/ram",
                    "reader",
                    "y/fn",
                    "role=consumer",
                    'layouts=["1nd"]',
                    "--evidence",
                    'kind = "l0", at = "1nd:00040000"',
                ]
            )
            cli.main(["unlink", "x/tbl", "axis", "y/axis", "slot=x"])
            cli.main(["rename", "x/ram", "probe_cell"])
            cli.main(["move", "x/ram/jk78c", "y/ram"])
        self.assertEqual(
            [call.args[0] for call in applied.call_args_list],
            [
                [
                    {
                        "cmd": "new",
                        "kind": "ram",
                        "symbol": "7mfk:ffff0ff0",
                        "name": "probe_cell",
                        "evidence": [{"kind": "spec", "path": "tools/kb/SPEC.md"}],
                        "level": "candidate",
                        "note": "probe",
                    }
                ],
                [
                    {
                        "cmd": "new",
                        "kind": "feature",
                        "slug": "probe_feature",
                        "name": None,
                        "evidence": [],
                        "level": None,
                        "note": None,
                    }
                ],
                [
                    {
                        "cmd": "link",
                        "meaning": "x/ram",
                        "type": "reader",
                        "to": "y/fn",
                        "keys": {"role": "consumer", "layouts": ["1nd"]},
                        "evidence": [{"kind": "l0", "at": "1nd:00040000"}],
                    }
                ],
                [
                    {
                        "cmd": "unlink",
                        "meaning": "x/tbl",
                        "type": "axis",
                        "to": "y/axis",
                        "keys": {"slot": "x"},
                    }
                ],
                [{"cmd": "rename", "meaning": "x/ram", "name": "probe_cell"}],
                [
                    {
                        "cmd": "move",
                        "symbol": "x/ram/jk78c",
                        "to": "y/ram",
                        "evidence": [],
                        "from": None,
                        "level": None,
                        "note": None,
                    }
                ],
            ],
        )

    def test_a_link_key_takes_a_value(self):
        err = io.StringIO()
        with mock.patch.object(write, "apply") as applied, contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["link", "x/ram", "reader", "y/fn", "slot="]), 2)
        applied.assert_not_called()
        self.assertEqual(err.getvalue(), "error: a link key takes a value: slot\n")


class ApplyTest(unittest.TestCase):
    """`apply` plans under the lock on a current graph, then writes the files
    and loads the graph with the planned model; a dry run does neither."""

    def run_apply(self, dry_run):
        planned_result = (mock.Mock(), {Path("kb/ram/x.toml"): "a\n"}, mock.sentinel.result)
        with (
            mock.patch.object(write.lock, "held", return_value=contextlib.nullcontext()),
            mock.patch.object(write, "pending_censuses", return_value={}),
            mock.patch.object(write.graph, "fresh", return_value=contextlib.nullcontext("session")),
            mock.patch.object(write.compile, "build", return_value=mock.sentinel.base),
            mock.patch.object(write, "graph_resolver", return_value="resolve"),
            mock.patch.object(write, "plan", return_value=planned_result) as plan,
            mock.patch.object(
                write.publication, "transaction", return_value=contextlib.nullcontext()
            ),
            mock.patch.object(write.store, "write") as written,
            mock.patch.object(write.graph, "sync_held") as synced,
        ):
            write.apply(cast("Any", ["op"]), Path("/root"), dry_run=dry_run, log=print)
        # A write refuses the census issues of its change.
        plan.assert_called_once_with(
            ["op"], mock.sentinel.base, "resolve", Path("/root"), census=True
        )
        return written, synced

    def test_a_change_writes_and_loads_the_planned_model(self):
        written, synced = self.run_apply(False)
        written.assert_called_once_with(Path("/root"), {Path("kb/ram/x.toml"): "a\n"})
        synced.assert_called_once_with(Path("/root"), False, print, mock.sentinel.result)

    def test_a_dry_run_writes_nothing(self):
        written, synced = self.run_apply(True)
        written.assert_not_called()
        synced.assert_not_called()


if __name__ == "__main__":
    unittest.main()
