"""Existing-link contracts over independently controlled native sources."""

import contextlib
import copy
import io
from pathlib import Path
from typing import Any, cast
from unittest import mock

import pytest
from kb.adapters import files as file_adapter
from kb.repo import KbError

from kb import (
    adapters,
    catalog,
    cli,
    convert,
    evidence_ref,
    mcp,
    repo,
    store,
    write,
)
from kb import compile as kb_compile
from tools.kb.tests import selector_sources

pytestmark = pytest.mark.usefixtures("reuse_kb_source_parses")

STATE, FUNCTION = selector_sources.STATE, selector_sources.FUNCTION
SP, FP = selector_sources.STATE_PATH, selector_sources.FUNCTION_PATH
OP: dict[str, Any] = {
    "cmd": "set-link",
    "meaning": STATE,
    "type": "writer",
    "to": FUNCTION,
    "keys": {"note": "A controlled replacement condition."},
}
DEP = {
    "role": "writes",
    "to": FUNCTION,
    "type": "writer",
    "end": "owner",
    "relies": "structure",
    "supports": "identity",
}


def write_sources(root):
    hashes = selector_sources.write_sources(root)
    path = root / catalog.PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    text = ",".join(catalog.COLUMNS) + "\n"
    path.write_text(text, encoding="utf-8")
    hashes[catalog.PATH.as_posix()] = selector_sources.sha(text.encode())
    return hashes


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    root = tmp_path_factory.mktemp("set-link-writer")
    hashes = write_sources(root)
    docs = {path: store.load(root, path) for path in (SP, FP)}
    native_writer(docs[SP])["evidence"] = [
        {"kind": "spec", "path": "defs/fixture.md", "key": "controlled_identity"}
    ]
    docs[SP]["ledger"][0]["dependency"].append(copy.deepcopy(DEP))
    next(marker for marker in docs[FP]["ledger"] if marker["registry"] == "funcs")[
        "dependency"
    ].append({**DEP, "to": STATE, "end": "to"})
    overlay = {path: store.render(path.parent.name, doc) for path, doc in docs.items()}
    model = kb_compile.build(root, overlay, order=cast("Any", (file_adapter,)))
    assert set(write.checks.CHECKS) == {
        "schema",
        "canonical",
        "names",
        "references",
        "symbols",
        "homology",
        "links",
        "widths",
        "image-bytes",
        "statuses",
        "writers",
        "fields",
        "levels",
        "ledgers",
        "blocks",
        "chains",
        "catalog",
        "code",
        "census",
    }
    assert write._issues(model) == {}
    frozen = convert.dump(model)
    yield model, docs
    assert convert.dump(model) == frozen
    assert selector_sources.unchanged(root, hashes)


@pytest.fixture(autouse=True)
def native_order(request, monkeypatch):
    if request.node.name == "test_full_repository_plan_retains_every_untouched_document":
        return
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))


def plan(baseline, *ops, docs=None):
    model, _ = baseline
    if docs is not None:
        model = kb_compile.build(
            model.root,
            {
                **model.overlay,
                **{path: store.render(path.parent.name, doc) for path, doc in docs.items()},
            },
        )
    return write.plan(list(ops), model, write.model_resolver(model), model.root)


def native_writer(document):
    return next(link for link in document["link"] if link["type"] == "writer")


def refuse(baseline, *ops, docs=None, code=3, text=None):
    with pytest.raises(KbError) as caught:
        plan(baseline, *ops, docs=docs)
    assert caught.value.code == code, str(caught.value)
    if text:
        assert text in str(caught.value)


def test_changes_only_one_property_with_all_evidence_and_selectors(baseline):
    model, docs = baseline
    change, texts, result = plan(baseline, OP)
    expected = copy.deepcopy(docs[SP])
    native_writer(expected)["note"] = OP["keys"]["note"]
    assert texts == {SP: store.render("ram", expected)}
    assert not change.removed and not change.rows_changed
    assert result.overlay[FP] == model.overlay[FP]
    assert write._issues(result) == {}
    before = write.ledger_projection.render(model)
    after = write.ledger_projection.render(result)
    assert before == after


def test_repeated_exact_edit_is_idempotent(baseline):
    _, _, result = plan(baseline, OP, OP)
    _, texts, _ = write.plan([OP], result, write.model_resolver(result), result.root)
    assert texts == {}


def archive_operation(baseline):
    _, docs = baseline
    docs = copy.deepcopy(docs)
    evidence = native_writer(docs[SP])["evidence"]
    evidence.insert(
        0,
        {
            "kind": "test",
            "path": "tools/tests/stock.py#test_entry",
            "key": "test_entry",
            "supports": "identity",
            "note": "Historical source only.",
        },
    )
    replacement = copy.deepcopy(evidence)
    replacement[0]["path"] = f"git:{evidence_ref.STOCK_ARCHIVE}:" + evidence[0]["path"]
    return docs, {**OP, "keys": {"evidence": replacement}}


def test_archive_refs_replace_in_place_with_both_ends_selectors(baseline):
    docs, op = archive_operation(baseline)
    _, texts, result = plan(baseline, op, docs=docs)
    expected = copy.deepcopy(docs[SP])
    native_writer(expected)["evidence"] = op["keys"]["evidence"]
    assert texts == {SP: store.render("ram", expected)}
    assert result.overlay[FP] == baseline[0].overlay[FP]
    assert write._issues(result) == {}
    before = store.load(result.root, SP, {SP: store.render("ram", docs[SP])})
    assert store.load(result.root, SP, result.overlay)["ledger"] == before["ledger"]
    _, again, _ = write.plan([op], result, write.model_resolver(result), result.root)
    assert again == {}
    plan(baseline, op, op, docs=docs)


@pytest.mark.parametrize(
    "changed", ("ref", "kind", "supports", "note", "order", "added", "removed", "property", "unset")
)
def test_archiving_cannot_change_evidence_or_relation_fields(baseline, changed):
    docs, op = archive_operation(baseline)
    evidence = op["keys"]["evidence"]
    if changed == "ref":
        evidence[0]["path"] += "_different"
    elif changed in ("kind", "supports", "note"):
        evidence[0][changed] = {"kind": "code", "supports": "contract", "note": "Changed."}[changed]
    elif changed == "order":
        evidence.reverse()
    elif changed == "added":
        evidence.append(copy.deepcopy(evidence[0]))
    elif changed == "removed":
        evidence.pop()
    elif changed == "property":
        op["keys"]["note"] = "A changed relation."
    else:
        op["unset"] = ["note"]
    refuse(baseline, op, docs=docs, code=2)


def test_archiving_cannot_adopt_an_earlier_property_change(baseline):
    docs, op = archive_operation(baseline)
    refuse(baseline, OP, op, docs=docs, text="original relation and evidence")


def ambiguous_archive_operation(baseline):
    docs, op = archive_operation(baseline)
    second = copy.deepcopy(native_writer(docs[SP]))
    second["slot"] = "bit6"
    docs[SP]["link"].append(second)
    return docs, {**op, "selector": {"slot": "bit6"}}


def test_archiving_preserves_an_existing_ambiguous_ledger_selector(baseline):
    docs, op = ambiguous_archive_operation(baseline)
    _, texts, result = plan(baseline, op, docs=docs)
    expected = copy.deepcopy(docs[SP])
    next(link for link in expected["link"] if link.get("slot") == "bit6")["evidence"] = op["keys"][
        "evidence"
    ]
    assert texts == {SP: store.render("ram", expected)}
    assert result.overlay[FP] == baseline[0].overlay[FP]
    assert write._issues(result) == {}
    refuse(
        baseline,
        {**OP, "selector": {"slot": "bit6"}},
        docs=docs,
        text="ledger dependency needs one relation, found 2",
    )


@pytest.mark.parametrize("changed", ("added", "removed", "property"))
def test_archiving_cannot_change_another_relation_in_the_group(baseline, changed):
    docs, op = ambiguous_archive_operation(baseline)
    if changed == "added":
        late = {
            "cmd": "link",
            "meaning": STATE,
            "type": "writer",
            "to": FUNCTION,
            "keys": {"slot": "bit7", "layouts": ["7mfk"]},
        }
    elif changed == "removed":
        op["selector"] = {}
        late = {
            "cmd": "unlink",
            "meaning": STATE,
            "type": "writer",
            "to": FUNCTION,
            "keys": {"slot": "bit6"},
        }
    else:
        late = {
            "cmd": "link",
            "meaning": STATE,
            "type": "writer",
            "to": FUNCTION,
            "keys": {"via": [FUNCTION]},
        }
    refuse(baseline, op, late, docs=docs, text="does not retain")


def test_unset_preserves_evidence_identity_and_other_properties(baseline):
    _, docs = baseline
    _, texts, _ = plan(baseline, {**OP, "keys": {}, "unset": ["note"]})
    expected = copy.deepcopy(docs[SP])
    del native_writer(expected)["note"]
    assert texts == {SP: store.render("ram", expected)}


def test_multiple_properties_are_one_retained_update(baseline):
    _, docs = baseline
    keys = {"note": "One atomic edit.", "layouts": ["7mfk"]}
    _, texts, _ = plan(baseline, {**OP, "keys": keys})
    expected = copy.deepcopy(docs[SP])
    native_writer(expected).update(keys)
    assert texts == {SP: store.render("ram", expected)}


@pytest.mark.parametrize(
    "variant",
    [
        {"evidence": []},
        {"extra": "x"},
        {"selector": []},
        {"selector": ""},
        {"keys": []},
        {"keys": False},
        {"unset": {}},
        {"unset": ""},
        {"unset": False},
        {"unset": ["note", "note"]},
        {"unset": ["note"]},
        {"unset": ["evidence"]},
        {"keys": {}},
        {"selector": {"offset": True}},
        {"selector": {"offset": 1.0}},
        {"selector": {"offset": -1}},
        {"selector": {"slot": []}},
        {"selector": {"note": "x"}},
        {"keys": {"slot": "x"}},
        {"keys": {"offset": 0}},
        {"keys": {"type": "reader"}},
        {"keys": {"to": STATE}},
        {"keys": {"evidence": []}},
        {"keys": {"layouts": "7mfk"}},
        {"keys": {"relies": "unknown"}},
        {"keys": {"supports": ["unknown"]}},
    ],
)
def test_refuses_invalid_input_and_immutable_fields(baseline, variant):
    refuse(baseline, {**OP, **variant}, code=2)


def test_missing_unset_property_is_refused(baseline):
    refuse(baseline, {**OP, "keys": {}, "unset": ["via"]}, text="no via")


def test_absent_and_zero_offset_are_distinct_native_identities(baseline):
    _, docs = baseline
    docs = copy.deepcopy(docs)
    second = copy.deepcopy(native_writer(docs[SP]))
    second["offset"] = 0
    second["note"] = "The explicit-zero relation."
    docs[SP]["link"].append(second)
    _, texts, result = plan(baseline, {**OP, "selector": {"offset": 0}}, docs=docs)
    edited = store.load(result.root, SP, result.overlay)
    absent = [link for link in edited["link"] if link["type"] == "writer" and "offset" not in link]
    assert absent == [native_writer(docs[SP])]
    zero = [link for link in edited["link"] if link.get("offset") == 0]
    assert zero == [{**second, "note": OP["keys"]["note"]}]
    assert set(texts) == {SP}


def test_slot_selects_one_existing_relation(baseline):
    _, docs = baseline
    docs = copy.deepcopy(docs)
    native_writer(docs[SP])["slot"] = "bit0"
    refuse(baseline, OP, docs=docs, text="found 0")
    _, _, result = plan(baseline, {**OP, "selector": {"slot": "bit0"}}, docs=docs)
    edited = store.load(result.root, SP, result.overlay)
    assert native_writer(edited)["slot"] == "bit0"


def test_missing_and_duplicate_native_links_are_refused(baseline):
    _, docs = baseline
    for links, count in (([], 0), ([native_writer(docs[SP])] * 2, 2)):
        candidate = copy.deepcopy(docs)
        candidate[SP]["link"] = copy.deepcopy(links)
        refuse(baseline, OP, docs=candidate, text=f"found {count}")


def test_new_relation_cannot_be_adopted_from_earlier_operation(baseline):
    refuse(
        baseline,
        {
            "cmd": "link",
            "meaning": STATE,
            "type": "copy",
            "to": "unrelated_probe/ram",
            "keys": {"layouts": ["7mfk"]},
        },
        {**OP, "type": "copy", "to": "unrelated_probe/ram"},
        text="found 0",
    )


def test_symbol_references_resolve_the_held_meanings(baseline):
    _, expected, _ = plan(baseline, OP)
    _, actual, _ = plan(baseline, {**OP, "meaning": "7mfk:ffff121a", "to": "7mfk:000493e8"})
    assert actual == expected


def test_final_batch_refuses_unlink_and_conflicting_replacement(baseline):
    refuse(
        baseline,
        OP,
        {"cmd": "unlink", "meaning": STATE, "type": "writer", "to": FUNCTION},
        text="updated native link is not retained",
    )
    refuse(
        baseline,
        OP,
        {**OP, "keys": {"note": "A contradictory edit."}},
        text="updated native link is not retained",
    )


def test_final_batch_retains_both_ends_ledger_dependencies(baseline):
    for owner, target in ((STATE, "capture_copy/fn"), ("unrelated_probe/ram", FUNCTION)):
        refuse(
            baseline,
            OP,
            {
                "cmd": "unlink",
                "meaning": owner,
                "type": "reader" if owner == STATE else "writer",
                "to": target,
            },
            text="does not retain ledger dependencies",
        )


def test_changed_claim_cannot_invalidate_selected_dependencies(baseline):
    for key in ("relies", "reverse_relies"):
        refuse(baseline, {**OP, "unset": [key]}, text="owned documents")
    for key in ("supports", "reverse_supports"):
        refuse(baseline, {**OP, "keys": {key: "contract"}}, text="owned documents")


def test_earlier_operations_cannot_replace_identity_or_evidence(baseline):
    unlink = {"cmd": "unlink", "meaning": STATE, "type": "writer", "to": FUNCTION}
    link = {
        **unlink,
        "cmd": "link",
        "keys": {
            "layouts": ["7mfk"],
            "relies": "structure",
            "supports": "identity",
            "reverse_relies": "structure",
            "reverse_supports": "identity",
        },
    }
    refuse(baseline, unlink, link, OP, text="identity and evidence")


def test_late_refusal_writes_no_file_or_graph(baseline):
    model, _ = baseline
    build = kb_compile.build

    def current_or_result(root, overlay=None, **kwargs):
        return model if overlay is None else build(root, overlay, **kwargs)

    @contextlib.contextmanager
    def fresh(*args, **kwargs):
        yield object()

    with (
        mock.patch.object(write.graph, "fresh", fresh),
        mock.patch.object(write.compile, "build", side_effect=current_or_result),
        mock.patch.object(write, "graph_resolver", return_value=write.model_resolver(model)),
        mock.patch.object(write.store, "write") as write_file,
        mock.patch.object(write.graph, "sync_held") as sync,
        pytest.raises(KbError),
    ):
        write.apply(
            [
                OP,
                {
                    "cmd": "set-link",
                    "meaning": STATE,
                    "type": "writer",
                    "to": FUNCTION,
                    "keys": {"note": "Contradiction."},
                },
            ],
            model.root,
        )
    write_file.assert_not_called()
    sync.assert_not_called()


def test_public_apply_dry_run_and_write_use_the_checked_result(baseline):
    model, _ = baseline
    build = kb_compile.build

    def current_or_result(root, overlay=None, **kwargs):
        return model if overlay is None else build(root, overlay, **kwargs)

    @contextlib.contextmanager
    def fresh(*args, **kwargs):
        yield object()

    for dry_run in (True, False):
        with (
            mock.patch.object(write.graph, "fresh", fresh),
            mock.patch.object(write.compile, "build", side_effect=current_or_result),
            mock.patch.object(write, "graph_resolver", return_value=write.model_resolver(model)),
            mock.patch.object(write.store, "write") as write_file,
            mock.patch.object(write.graph, "sync_held") as sync,
        ):
            _, texts = write.apply([OP], model.root, dry_run=dry_run)
        assert set(texts) == {SP}
        if dry_run:
            write_file.assert_not_called()
            sync.assert_not_called()
        else:
            write_file.assert_called_once_with(model.root, texts)
            sync.assert_called_once()
            result = sync.call_args.args[3]
            assert write._issues(result) == {}
            assert result.overlay[SP] == texts[SP]


def test_cli_keeps_selectors_separate_from_mutable_keys(baseline):
    model, _ = baseline
    args = cli.build_parser().parse_args(
        [
            "set-link",
            STATE,
            "writer",
            FUNCTION,
            "note=Condition.",
            "via=",
            "--offset",
            "0x20",
            "--slot",
            "bit0",
            "--dry-run",
        ]
    )
    with mock.patch.object(cli, "_write", return_value=0) as apply:
        assert args.handler(args, root=model.root) == 0
    assert apply.call_args.args == (
        args,
        [
            {
                "cmd": "set-link",
                "meaning": STATE,
                "type": "writer",
                "to": FUNCTION,
                "selector": {"slot": "bit0", "offset": 32},
                "keys": {"note": "Condition."},
                "unset": ["via"],
            }
        ],
        model.root,
    )
    args = cli.build_parser().parse_args(["set-link", STATE, "writer", FUNCTION, "note=Plain."])
    with mock.patch.object(cli, "_write", return_value=0) as apply:
        args.handler(args)
    assert apply.call_args.args[1][0]["selector"] == {}


def test_cli_and_mcp_batch_take_the_same_primary_writer(baseline, tmp_path):
    model, _ = baseline
    batch = tmp_path / "set-link.toml"
    batch.write_text("""[[op]]
cmd = "set-link"
meaning = "knock_timing_state/ram"
type = "writer"
to = "knock_function/fn"
[op.keys]
note = "A controlled replacement condition."
""")
    assert write.read_batch(batch) == [OP]
    args = cli.build_parser().parse_args(
        ["set-link", STATE, "writer", FUNCTION, "note=" + OP["keys"]["note"], "--dry-run"]
    )
    stub = mock.Mock(lines=[], diff=mock.Mock(return_value=""))
    with (
        mock.patch.object(write, "apply", return_value=(stub, {})) as apply,
        contextlib.redirect_stdout(io.StringIO()),
    ):
        args.handler(args, root=model.root)
    assert apply.call_args.args[0][0] == {**OP, "selector": {}, "unset": []}
    assert apply.call_args.kwargs["dry_run"] is True
    with mock.patch.object(write, "apply", return_value=(stub, {})) as apply:
        code, _ = mcp.run("apply", {"batch": str(batch), "dry_run": True})
    assert code == 0
    assert apply.call_args.args[0] == [OP]
    assert apply.call_args.kwargs["dry_run"] is True
    assert "kb_set-link" not in {tool["name"] for tool in mcp.tools()}


def test_exact_source_file_reference_does_not_edit_another_owned_file(baseline):
    _, docs = baseline
    docs = copy.deepcopy(docs)
    alias = Path("kb/ram/knock_timing_alias.toml")
    docs[alias] = {
        "summary": "A second controlled owned file.",
        "symbol": copy.deepcopy(docs[SP]["symbol"]),
        "link": [
            {
                "type": "copy",
                "to": "unrelated_probe/ram",
                "layouts": ["7mfk"],
                "note": "Retain the alias relation.",
            }
        ],
    }
    _, texts, result = plan(
        baseline,
        {**OP, "meaning": "knock_timing_alias/ram", "type": "copy", "to": "unrelated_probe/ram"},
        docs=docs,
    )
    expected = copy.deepcopy(docs[alias])
    expected["link"][0]["note"] = OP["keys"]["note"]
    assert texts == {alias: store.render("ram", expected)}
    assert result.overlay[SP] == store.render("ram", docs[SP])


def test_a_set_link_on_an_owned_file_joins_the_merge_of_that_file(baseline):
    # The alias file of the state meaning changes a link and then joins the
    # state file; one batch writes what the two batches write.
    _, docs = baseline
    docs = copy.deepcopy(docs)
    alias = store.path_of("ram", "knock_timing_alias")
    docs[alias] = {
        "symbol": copy.deepcopy(docs[SP]["symbol"]),
        "link": [
            {
                "type": "copy",
                "to": "unrelated_probe/ram",
                "layouts": ["7mfk"],
                "note": "Original alias note.",
            }
        ],
    }
    update = {
        **OP,
        "meaning": "knock_timing_alias/ram",
        "type": "copy",
        "to": "unrelated_probe/ram",
    }
    joining = {"cmd": "merge", "meaning": STATE, "other": "knock_timing_alias/ram"}
    _, first, between = plan(baseline, update, docs=docs)
    _, second, _ = write.plan([joining], between, write.model_resolver(between), between.root)
    _, combined, _ = plan(baseline, update, joining, docs=docs)
    assert combined == {**first, **second}
    assert OP["keys"]["note"] in combined[SP]


def test_no_owned_file_cannot_be_created_by_property_edit(baseline):
    model, _ = baseline
    shallow = copy.copy(model)
    owner, _ = write.model_resolver(model)(STATE)
    shallow.files = {key: value for key, value in model.files.items() if value[0] is not owner}
    with pytest.raises(KbError, match="existing owned file"):
        write.plan([OP], shallow, write.model_resolver(shallow), shallow.root)


@pytest.mark.slow
def test_full_repository_plan_retains_every_untouched_document():
    model = kb_compile.build(repo.ROOT)
    operation = {**OP, "keys": {"note": "Controlled existing-link planning contract."}}
    change, texts, result = write.plan([operation], model, write.model_resolver(model))
    _, _, path = change._file_of(STATE)
    assert path is not None
    original = store.load(repo.ROOT, path, model.overlay)
    expected = copy.deepcopy(original)
    selected = [
        link
        for link in expected["link"]
        if link["type"] == "writer"
        and link["to"] == FUNCTION
        and "slot" not in link
        and "offset" not in link
    ]
    assert len(selected) == 1
    selected[0]["note"] = operation["keys"]["note"]
    assert texts == {path: store.render(path.parent.name, expected)}
    assert not write.refusals(model, result)
    assert write.ledger_projection.render(model) == write.ledger_projection.render(result)


def test_actual_owned_file_write_and_dry_run_are_atomic(baseline, tmp_path):
    _, docs = baseline
    write_sources(tmp_path)
    store.write(tmp_path, {path: store.render(path.parent.name, doc) for path, doc in docs.items()})
    model = kb_compile.build(tmp_path)
    assert write._issues(model) == {}

    def sources():
        """The files of the tree; the caches of `.kb/` are no source."""
        return {
            path.relative_to(tmp_path): path.read_bytes()
            for path in tmp_path.rglob("*")
            if path.is_file() and repo.STATE not in path.relative_to(tmp_path).parents
        }

    before = sources()

    @contextlib.contextmanager
    def fresh(*args, **kwargs):
        yield object()

    with (
        mock.patch.object(write.graph, "fresh", fresh),
        mock.patch.object(
            write,
            "graph_resolver",
            side_effect=lambda session, base, *a: write.model_resolver(base),
        ),
        mock.patch.object(write.graph, "sync_held") as sync,
    ):
        _, dry_texts = write.apply([OP], tmp_path, dry_run=True)
        assert sources() == before
        sync.assert_not_called()
        _, texts = write.apply([OP], tmp_path)
    assert texts == dry_texts
    assert set(texts) == {SP}
    assert (tmp_path / SP).read_text() == texts[SP]
    assert all(
        (tmp_path / path).read_bytes() == data for path, data in before.items() if path != SP
    )
    sync.assert_called_once()
