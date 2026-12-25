"""Shared fixtures, constants, and operation builders for `tools/kb/tests/test_write*.py`."""

import copy
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
from kb.adapters import files as file_adapter

from kb import adapters, convert, match, store, write
from kb import compile as kb_compile
from tools.kb.tests import writer_sources

ISOLATED_MODEL_CLASSES = {
    "PlanTest",
    "NewTest",
    "MergeTest",
    "SetTest",
    "LinkTest",
    "MoveTest",
    "RenameMeaningTest",
    "MoveMeaningTest",
}

RPM_FILE = store.path_of("ram", "rpm")
TABLE_FILE = store.path_of("tbl", "astute-toad")
SELECTOR_FILE = store.path_of("fn", "accelerator_pedal_pair_selector")
THROTTLE_FILE = store.path_of("ram", "throttle_runtime")
INHIBIT_FILE = store.path_of("ram", "fuel_inhibit")
BRANCH_FILE = store.path_of("ram", "knock_direct_difference_inhibit_shared_flags")
BASE_WORD_FILE = store.path_of("ram", "probe_base_word")
PROBE_FILE = store.path_of("feature", "probe_feature")
TELEMETRY_FILE = store.path_of("feature", "can_telemetry")
BASE_WORD_HOME = 0xFFFF120E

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

_DERIVED_MODELS: dict[tuple[Path, str], Any] = {}


def found_search(home, layout, method="masked-match", address=None, evidence=None):
    """Build a synthetic `match.Search` with zero or one candidate."""
    candidates = {}
    if address is not None:
        item = TABLE_EVIDENCE if evidence is None else evidence
        candidates[address] = match.Candidate(address, item)
    return match.Search(home, layout, method, candidates)


def _derived(base, tag, builder):
    key = (base.root, tag)
    if key not in _DERIVED_MODELS:
        _DERIVED_MODELS[key] = builder(base)
    return _DERIVED_MODELS[key]


def _base_word_overlay():
    return {
        BASE_WORD_FILE: store.render(
            "ram",
            {
                "summary": "Controlled self-base word.",
                "width": 16,
                "signed": False,
                "symbol": [
                    {"layout": "7mfk", "address": f"{BASE_WORD_HOME:08x}", "evidence": [SPEC]}
                ],
                "link": [
                    {
                        "type": "base",
                        "to": "probe_base_word/ram",
                        "offset": 0x12,
                        "evidence": [SPEC],
                    }
                ],
            },
        )
    }


def _build_merge_model(base):
    evaluator = "knock_slice_evaluator/fn"
    capuchin = "vivid-capuchin/fn"
    fox = "heavenly-fox/fn"
    marmot = "sturdy-marmot/fn"
    boobook = "ruby-boobook/fn"
    hook_path = store.path_of("hook", "knock_margin_latch")
    files = {
        name: store.path_of("fn", name.partition("/")[0])
        for name in (evaluator, capuchin, fox, marmot, boobook)
    }
    eval_sym = {"layout": "7mfk", "address": "0004a238", "evidence": [SPEC]}
    jk00c_sym = {"layout": "jk00c", "address": "0004b27c", "evidence": [SPEC]}
    fox_1me3b = {
        "layout": "1me3b",
        "address": "00072920",
        "name": "heavenly-fox",
        "evidence": [SPEC],
    }
    fox_jk00d = {
        "layout": "jk00d",
        "address": "00072922",
        "name": "aboriginal-chupacabra",
        "evidence": [SPEC],
    }
    boobook_1nd = {
        "layout": "1nd",
        "address": "0006ea18",
        "name": "ruby-boobook",
        "evidence": [SPEC],
    }
    merged_eval = {"symbol": [eval_sym, jk00c_sym]}
    split_eval = {"symbol": [eval_sym]}
    jk00c_ev = [{"kind": "l0", "at": "jk00c:0004b27c"}]
    merged_hook = {
        "link": [
            {"type": "target", "to": evaluator, "evidence": [*jk00c_ev]},
            {"type": "target", "to": fox, "evidence": [{"kind": "l0", "at": "1me3b:00072920"}]},
            {"type": "target", "to": boobook, "evidence": [{"kind": "l0", "at": "1nd:0006ea18"}]},
        ]
    }
    split_hook = {
        "link": [
            {"type": "target", "to": fox, "evidence": [{"kind": "l0", "at": "1me3b:00072920"}]},
            {"type": "target", "to": boobook, "evidence": [{"kind": "l0", "at": "1nd:0006ea18"}]},
            {"type": "target", "to": capuchin, "evidence": [*jk00c_ev]},
        ]
    }
    fox_doc = {"home": "1me3b", "symbol": [fox_jk00d, fox_1me3b]}
    boobook_doc = {"home": "1nd", "symbol": [boobook_1nd]}
    capuchin_doc = {
        "symbol": [
            {
                "layout": "jk00c",
                "address": "0004b27c",
                "name": "vivid-capuchin",
                "evidence": [*jk00c_ev],
            }
        ]
    }
    marmot_doc = {"symbol": [{**fox_1me3b, "name": "sturdy-marmot", "note": "probe"}]}
    overrides = {
        files[evaluator]: store.render("fn", split_eval),
        files[capuchin]: store.render("fn", capuchin_doc),
        files[fox]: store.render("fn", fox_doc),
        files[boobook]: store.render("fn", boobook_doc),
        files[marmot]: store.render("fn", marmot_doc),
        hook_path: store.render("hook", split_hook),
    }
    model = kb_compile.build(base.root, overrides, order=cast("Any", (file_adapter,)))
    return {
        "model": model,
        "fox_symbols": {entry["layout"]: entry for entry in fox_doc["symbol"]},
        "tree": {
            files[evaluator]: store.render("fn", merged_eval),
            hook_path: store.render("hook", merged_hook),
        },
    }


def _build_link_model(base):
    model = kb_compile.build(base.root, _base_word_overlay(), order=cast("Any", (file_adapter,)))
    assert write._issues(model) == {}
    return model


def _build_move_model(base):
    wrong = THROTTLE_JK78C + 2
    doc = store.load(base.root, THROTTLE_FILE)
    doc["symbol"] = [entry for entry in doc["symbol"] if entry["layout"] != "jk78c"]
    doc["symbol"].append(
        {
            "layout": "jk78c",
            "address": f"{wrong:08x}",
            "note": f"probe of [[{THROTTLE}/jk78c-{wrong:08x}]]",
            "evidence": [SPEC],
        }
    )
    overrides = {
        THROTTLE_FILE: store.render("ram", doc),
        store.path_of("ram", "absolute_throttle"): store.render(
            "ram",
            {
                "home": "jk78c",
                "symbol": [{"layout": "jk78c", "address": "ffff107b", "evidence": [SPEC]}],
            },
        ),
    }
    model = kb_compile.build(base.root, overrides, order=cast("Any", (file_adapter,)))
    assert write._issues(model) == {}
    return model


def _build_move_meaning_model(base):
    wrong = f"{INHIBIT}/jk78c-{THROTTLE_JK78C:08x}"
    inhibit_doc = store.load(base.root, INHIBIT_FILE)
    inhibit_doc["symbol"].append(
        {"layout": "jk78c", "address": f"{THROTTLE_JK78C:08x}", "evidence": [SPEC]}
    )
    inhibit_doc["note"] = f"probe of [[{wrong}]] and [[{INHIBIT}/jk78c]]"
    throttle_doc = store.load(base.root, THROTTLE_FILE)
    throttle_doc["symbol"] = [
        entry for entry in throttle_doc["symbol"] if entry["layout"] != "jk78c"
    ]
    overrides = {
        INHIBIT_FILE: store.render("ram", inhibit_doc),
        THROTTLE_FILE: store.render("ram", throttle_doc),
        store.path_of("fn", "amber-ibex"): store.render(
            "fn",
            {
                "home": "jk78c",
                "symbol": [
                    {
                        "layout": "jk78c",
                        "address": "00021000",
                        "name": "amber-ibex",
                        "evidence": [SPEC],
                    }
                ],
            },
        ),
        store.path_of("fn", "cobalt-ferret"): store.render(
            "fn",
            {
                "home": "jk78c",
                "symbol": [
                    {
                        "layout": "jk78c",
                        "address": "00021004",
                        "name": "cobalt-ferret",
                        "evidence": [SPEC],
                    },
                    {
                        "layout": "jk00c",
                        "address": "00022000",
                        "name": "amber-marmot",
                        "evidence": [SPEC],
                    },
                ],
            },
        ),
    }
    model = kb_compile.build(base.root, overrides, order=cast("Any", (file_adapter,)))
    assert write._issues(model) == {}
    return model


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
def isolated_plan_model(reuse_kb_source_parses, isolated_model):
    base, _ = isolated_model
    table_doc = store.load(base.root, TABLE_FILE)
    table_doc["symbol"] = [entry for entry in table_doc["symbol"] if entry["layout"] != "jk00c"]
    selector_doc = store.load(base.root, SELECTOR_FILE)
    [selector_home] = [entry for entry in selector_doc["symbol"] if entry["layout"] == "7mfk"]
    selector_home["former"] = [
        *selector_home.get("former", ()),
        f"probe-heron/fn/7mfk-{SELECTOR_HOME:08x}",
        f"probe-otter/fn/7mfk-{SELECTOR_HOME:08x}",
    ]
    selector_doc["symbol"] = [selector_home]
    branch_doc = {
        "summary": "Controlled shared inhibit flags.",
        "width": 16,
        "signed": False,
        "symbol": [{"layout": "7mfk", "address": f"{BRANCH_HOME:08x}", "evidence": [SPEC]}],
        "status": [
            {
                "layout": "1nd",
                "state": "unresolved",
                "method": "masked-match",
                "target": f"7mfk:{BRANCH_HOME:08x}",
                "count": 0,
                "l0": match.search_digest("1nd", base.root),
                "note": "Controlled held note.",
            }
        ],
    }
    model = kb_compile.build(
        base.root,
        {
            TABLE_FILE: store.render("tbl", table_doc),
            SELECTOR_FILE: store.render("fn", selector_doc),
            BRANCH_FILE: store.render("ram", branch_doc),
        },
        order=cast("Any", (file_adapter,)),
    )
    assert model.stash["ledger_rows"] and write._issues(model) == {}
    before = convert.dump(model)
    yield model
    assert convert.dump(model) == before


@pytest.fixture(scope="module")
def isolated_feature_model(reuse_kb_source_parses, isolated_model):
    base, _ = isolated_model
    probe_doc = {
        "title": "Probe",
        "target": [
            {"layout": "jk00c", "status": "planned", "basis": {"maps": "stock", "timing": "stock"}}
        ],
    }
    telemetry_doc = {"target": [{"layout": "jk00c", "status": "planned", "mailbox_index": 26}]}
    model = kb_compile.build(
        base.root,
        {
            PROBE_FILE: store.render("feature", probe_doc),
            TELEMETRY_FILE: store.render("feature", telemetry_doc),
        },
        order=cast("Any", (file_adapter,)),
    )
    assert model.stash["ledger_rows"] and write._issues(model) == {}
    before = convert.dump(model)
    yield model
    assert convert.dump(model) == before


@pytest.fixture
def source_order(request, monkeypatch):
    instance = request.instance
    if instance is None:
        return
    cls = type(instance)
    if cls.__name__ not in ISOLATED_MODEL_CLASSES:
        return
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    model, held = request.getfixturevalue("isolated_model")
    if cls.__name__ == "PlanTest":
        model = request.getfixturevalue("isolated_plan_model")
    elif cls.__name__ == "SetTest":
        model = request.getfixturevalue("isolated_feature_model")
    elif cls.__name__ == "MergeTest":
        bundle = _derived(model, "merge", _build_merge_model)
        model = bundle["model"]
        monkeypatch.setattr(instance, "fox_symbols", bundle["fox_symbols"], raising=False)
        monkeypatch.setattr(instance, "tree", bundle["tree"], raising=False)
    elif cls.__name__ in ("LinkTest", "RenameMeaningTest"):
        model = _derived(model, "link", _build_link_model)
    elif cls.__name__ == "MoveTest":
        model = _derived(model, "move", _build_move_model)
    elif cls.__name__ == "MoveMeaningTest":
        model = _derived(model, "move_meaning", _build_move_meaning_model)
    monkeypatch.setattr(instance, "base", model, raising=False)
    if cls.__name__ == "LinkTest":
        monkeypatch.setattr(instance, "held", copy.deepcopy(held), raising=False)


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
