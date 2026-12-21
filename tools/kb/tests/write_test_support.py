"""Shared fixtures, constants, and operation builders for `tools/kb/tests/test_write*.py`."""

import copy
import tomllib
from typing import Any, cast
from unittest import mock

import pytest
from kb.adapters import files as file_adapter

from kb import adapters, convert, store, write
from kb import compile as kb_compile
from tools.kb.tests import writer_sources

ISOLATED_CASES = {
    ("PlanTest", "test_set_refuses_to_remove_the_block_of_a_reviewed_function"),
    ("PlanTest", "test_set_refuses_a_block_that_no_entity_declares"),
    ("NewTest", "test_new_starts_a_meaning_with_the_generated_name_of_its_row"),
    ("NewTest", "test_a_batch_sets_and_links_a_new_meaning_without_mutating_its_source"),
    ("NewTest", "test_a_batch_starts_a_field_with_its_keys"),
    ("SetTest", "test_set_refuses_a_code_bit_without_its_own_evidence"),
    (
        "RenameMeaningTest",
        "test_rename_names_an_unnamed_meaning_and_keeps_its_generated_names_as_former_references",
    ),
    ("NewTest", "test_a_failed_batch_with_a_new_meaning_writes_no_files_or_graph"),
    ("NewTest", "test_a_named_meaning_keeps_the_names_of_the_row_as_former_references"),
    ("NewTest", "test_a_new_location_does_not_shadow_an_existing_kind"),
    ("NewTest", "test_a_new_meaning_resolves_its_current_symbols_and_former_names"),
    ("NewTest", "test_an_unsupported_access_width_refuses_an_entire_batch_before_writes"),
    ("NewTest", "test_new_refuses_a_held_place_or_name_and_the_keys_of_the_other_form"),
    ("NewTest", "test_new_starts_the_empty_file_of_a_designed_entity"),
    ("SetTest", "test_a_feature_takes_every_key_besides_its_targets"),
    ("SetTest", "test_explicit_status_creates_a_target_and_later_operations_update_it"),
    ("SetTest", "test_set_refuses_keys_and_values_outside_its_schema"),
    ("SetTest", "test_tables_join_and_an_unset_key_leaves_no_empty_table"),
    ("LinkTest", "test_a_link_names_its_target_by_any_of_its_names"),
    ("LinkTest", "test_link_joins_the_keys_and_the_evidence_of_the_held_link"),
    ("LinkTest", "test_link_refuses_reliance_on_a_missing_contract"),
    ("LinkTest", "test_links_refuse_what_the_schema_or_the_files_contradict"),
    ("LinkTest", "test_unlink_removes_the_link_that_its_keys_choose"),
    ("LinkTest", "test_unlink_withdraws_converted_dependency_tokens_at_both_claiming_ends"),
    ("RenameMeaningTest", "test_a_batch_renames_a_meaning_after_its_other_operations"),
    ("RenameMeaningTest", "test_renames_refuse_the_names_that_the_model_holds"),
}

RPM_FILE = store.path_of("ram", "rpm")
PROBE_FILE = store.path_of("feature", "probe_feature")

# A table without a semantic name: the search from its symbol on 7mfk finds one
# counterpart on JK00C through 40 masked words.
TABLE, TABLE_HOME, TABLE_JK00C = "astute-toad/tbl", 0x11FF6, 0x142D3
TABLE_EVIDENCE = {
    "kind": "masked-match",
    "supports": "homology",
    "at": "jk00c:0004820a",
    "to": "7mfk:00047282",
    "count": 1,
    "value": 40,
}
# Named data with files: the search of the first finds one counterpart on
# JK78C and that of the second none on 1ND.
THROTTLE, THROTTLE_HOME, THROTTLE_JK78C = "throttle_runtime/ram", 0xFFFF1796, 0xFFFF17A4
INHIBIT, INHIBIT_HOME = "fuel_inhibit/ram", 0xFFFF2497
# Named data whose status on 1ND records a search without matches and a note.
FLOW, FLOW_HOME = "alpha_n_flow/ram", 0xFFFF1170
BRANCH, BRANCH_HOME = "knock_direct_difference_inhibit_shared_flags/ram", 0xFFFF2469
# A converted curated function: the search from its 7mfk symbol finds one
# counterpart on JK78C.
SELECTOR, SELECTOR_HOME, SELECTOR_JK78C = "accelerator_pedal_pair_selector/fn", 0x6EC68, 0x8D384
SPEC = {"kind": "spec", "path": "tools/kb/SPEC.md", "note": "section 7.4"}


@pytest.fixture(scope="module")
def preserved_full_models(reuse_kb_source_parses):
    held = {}
    base_issues = {}
    original = write._base_issues

    def cached_base_issues(model):
        key = id(model)
        if key in held:
            if key not in base_issues:
                base_issues[key] = original(model)
            return base_issues[key]
        return original(model)

    with mock.patch.object(write, "_base_issues", side_effect=cached_base_issues):
        yield held
    for cls, model, before, document in held.values():
        assert convert.dump(model) == before
        assert getattr(cls, "held", None) == document


@pytest.fixture(scope="module")
def isolated_model(reuse_kb_source_parses, tmp_path_factory):
    root = tmp_path_factory.mktemp("generic-writer")
    hashes = writer_sources.write_sources(root)
    model = kb_compile.build(root, order=cast("Any", (file_adapter,)))
    assert model.stash["ledger_rows"] and write._issues(model) == {}
    before = convert.dump(model)
    held = store.load(root, RPM_FILE)
    yield model, held
    assert convert.dump(model) == before
    assert writer_sources.unchanged(root, hashes)


@pytest.fixture(scope="module")
def isolated_feature_model(reuse_kb_source_parses, isolated_model):
    base, _ = isolated_model
    probe_doc = {
        "title": "Probe",
        "target": [
            {"layout": "jk00c", "status": "planned", "basis": {"maps": "stock", "timing": "stock"}}
        ],
    }
    model = kb_compile.build(
        base.root,
        {PROBE_FILE: store.render("feature", probe_doc)},
        order=cast("Any", (file_adapter,)),
    )
    assert model.stash["ledger_rows"] and write._issues(model) == {}
    before = convert.dump(model)
    yield model
    assert convert.dump(model) == before


@pytest.fixture
def source_order(request, monkeypatch, preserved_full_models):
    instance = request.instance
    if instance is None:
        return
    cls = type(instance)
    if hasattr(cls, "base") and id(cls.base) not in preserved_full_models:
        preserved_full_models[id(cls.base)] = (
            cls,
            cls.base,
            convert.dump(cls.base),
            copy.deepcopy(getattr(cls, "held", None)),
        )
    if (cls.__name__, request.node.name) not in ISOLATED_CASES:
        return
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    model, held = request.getfixturevalue("isolated_model")
    if cls.__name__ == "SetTest":
        model = request.getfixturevalue("isolated_feature_model")
    monkeypatch.setattr(instance, "base", model)
    if cls.__name__ == "LinkTest":
        monkeypatch.setattr(instance, "held", copy.deepcopy(held))


def bind(meaning, symbol, **keys):
    return {"cmd": "bind", "meaning": meaning, "symbol": symbol, **keys}


def new(kind, ref, **keys):
    return {"cmd": "new", "kind": kind, "symbol" if ":" in ref else "slug": ref, **keys}


def merge(meaning, other, **keys):
    return {"cmd": "merge", "meaning": meaning, "other": other, **keys}


def assign(ref, keys=None, unset=None, layout=None):
    op = {"cmd": "set", "ref": ref, "keys": keys, "unset": unset, "layout": layout}
    return {key: value for key, value in op.items() if value is not None}


def link(meaning, type_, to, cmd="link", **keys):
    return {"cmd": cmd, "meaning": meaning, "type": type_, "to": to, **keys}


def move(symbol, to, **keys):
    return {"cmd": "move", "symbol": symbol, "to": to, **keys}


def rename(meaning, name):
    return {"cmd": "rename", "meaning": meaning, "name": name}


def probe(*places, **keys):
    """A ram meaning with a symbol at each `layout:address` of `places`."""
    symbols = []
    for place in places:
        layout, address, *name = place.split(":")
        symbols.append(
            {
                "layout": layout,
                "address": address,
                **({"name": name[0]} if name else {}),
                "evidence": [SPEC],
            }
        )
    return {"width": 16, "signed": False, **keys, "symbol": symbols}


def planned(base, *ops):
    return write.plan(list(ops), base, write.model_resolver(base), root=base.root)


def stored(texts, name):
    return tomllib.loads(texts[store.path_of("ram", name)])
