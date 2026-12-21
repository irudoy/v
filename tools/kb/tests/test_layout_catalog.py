"""Bounded source-coverage and candidate-channel contracts."""

import tomllib
from copy import deepcopy
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest
from kb.match import Candidate, Search
from kb.model import Entity, SymbolKey, Target
from kb.repo import KbError

from kb import catalog, cli, mcp, store, suggest


def row(name, concept="", vendor="ecutek"):
    return {
        **dict.fromkeys(catalog.COLUMNS, ""),
        "name": name,
        "concept": concept,
        "vendor": vendor,
        "doc": "document",
        "origin": "patch",
    }


def model(inventory, layouts=None):
    entities, targets = {}, {}
    for slug, raw_document in catalog.documents(inventory).items():
        document = deepcopy(raw_document)
        entity = Entity("feature", slug, props=document)
        entities["feature", slug] = entity
    return SimpleNamespace(
        entities=entities,
        targets=targets,
        layouts={"home": None, "other": None} if layouts is None else layouts,
    )


def test_only_explicit_concepts_join_and_each_source_row_is_preserved():
    inventory = [row("First", "shared"), row("Second", "shared", "uprev"), row("Unrelated")]
    found = model(inventory)
    assert len(found.entities) == 2
    assert catalog.check(found, inventory) == []
    for entity in found.entities.values():
        assert entity.props["requirements_state"] == "unresolved"
        assert entity.props.get("requires", []) == []
    assert sum(len(item.props["catalog"]) for item in found.entities.values()) == 3


@pytest.mark.parametrize(
    "failure", ["source", "duplicate", "missing", "default_target", "default_note", "bound"]
)
def test_lost_source_coverage_or_unsupported_binding_claims_refuse(failure):
    inventory = [row("First", "shared"), row("Second", "shared")]
    found = model(inventory)
    entity = found.entities["feature", "parity_shared"]
    if failure == "source":
        entity.props["catalog"][0]["original"] = "{}"
    elif failure == "duplicate":
        entity.props["catalog"][1]["order"] = 0
    elif failure == "missing":
        entity.props["catalog"].pop()
    elif failure == "default_target":
        found.targets["parity_shared", "other"] = Target("parity_shared", "other", status="planned")
    elif failure == "default_note":
        found.targets["parity_shared", "other"] = Target(
            "parity_shared",
            "other",
            status="planned",
            props={"note": [catalog.DEFAULT_TARGET_NOTE]},
        )
    else:
        entity.props["requirements_state"] = "bound"
    assert catalog.check(found, inventory)


def test_explicit_non_default_targets_pass_check_and_override_implicit_planned():
    inventory = [row("First", "shared")]
    found = model(
        inventory,
        layouts={
            "home": SimpleNamespace(has_l0=True),
            "other": SimpleNamespace(has_l0=True),
            "extra": SimpleNamespace(has_l0=True),
            "parked": SimpleNamespace(has_l0=False),
        },
    )
    found.targets["parity_shared", "home"] = Target("parity_shared", "home", status="supported")
    found.targets["parity_shared", "other"] = Target(
        "parity_shared", "other", status="unsupported", props={"note": ["Hardware absent."]}
    )
    found.targets["parity_shared", "extra"] = Target(
        "parity_shared", "extra", status="planned", props={"note": ["Custom target note."]}
    )
    assert catalog.check(found, inventory) == []
    answer = catalog.report(found)
    assert cast("dict[str, Any]", answer.data)["features"][0]["targets"] == {
        "home": "supported",
        "other": "unsupported",
        "extra": "planned",
        "parked": "no target",
    }


def test_catalog_report_exposes_planned_targets_and_unresolved_requirements():
    found = model([row("Unverified behavior", "shared")])
    answer = catalog.report(found)
    assert answer.data["unresolved_requirements"] == 1
    assert cast("dict[str, Any]", answer.data)["features"][0]["targets"] == {
        "home": "planned",
        "other": "planned",
    }
    assert "requirements unresolved" in answer.text()
    assert "acceptance:" in answer.text()


def test_catalog_canonical_form_keeps_full_source_text_without_default_targets():
    document = next(iter(catalog.documents([row("Name, punctuation")]).values()))
    assert "target" not in document
    assert tomllib.loads(store.render("feature", document)) == document


def test_proposed_layout_is_implicitly_planned_without_touching_feature_files(
    tmp_path, monkeypatch
):
    inventory = [row("First", "shared")]
    found = model(inventory)
    found.layouts["new"] = None
    found.targets["parity_shared", "home"] = Target("parity_shared", "home", status="supported")
    found.names, found.overlay = [], {}
    monkeypatch.setattr(catalog, "rows", lambda root: inventory)
    path = store.path_of("feature", "parity_shared")
    source = catalog.documents(inventory)["parity_shared"]
    source["target"] = [{"layout": "home", "status": "supported"}]
    (tmp_path / path).parent.mkdir(parents=True)
    text = store.render("feature", source)
    (tmp_path / path).write_text(text)
    assert catalog.plan(found, tmp_path, layout="new") == {}
    assert (tmp_path / path).read_text() == text
    answer = catalog.report(found)
    assert cast("dict[str, Any]", answer.data)["features"][0]["targets"] == {
        "home": "supported",
        "other": "planned",
        "new": "planned",
    }


def test_write_set_creates_and_reverts_catalog_targets(tmp_path, monkeypatch):
    from kb import repo, write

    inventory = [row("First", "shared")]
    layouts = {
        "home": SimpleNamespace(id="home", has_l0=True),
        "other": SimpleNamespace(id="other", has_l0=True),
        "parked": SimpleNamespace(id="parked", has_l0=False),
    }
    found = model(inventory, layouts=layouts)
    found.names, found.overlay = [], {}
    monkeypatch.setattr(repo, "layout", lambda text, root=None, overlay=None: layouts[text])
    path = store.path_of("feature", "parity_shared")
    source = catalog.documents(inventory)["parity_shared"]
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(store.render("feature", source), encoding="utf-8")

    change = write.Change(found, cast("Any", None), root=tmp_path)
    change.run(
        {
            "cmd": "set",
            "ref": "parity_shared/feature",
            "layout": "home",
            "keys": {"status": "unsupported", "note": "Not fitted."},
            "unset": [],
        },
        1,
    )
    change.run(
        {
            "cmd": "set",
            "ref": "parity_shared/feature",
            "layout": "other",
            "keys": {"note": "Custom plan"},
            "unset": [],
        },
        2,
    )
    change.run(
        {
            "cmd": "set",
            "ref": "parity_shared/feature",
            "layout": "parked",
            "keys": {"status": "planned"},
            "unset": [],
        },
        3,
    )
    written_text = change.texts()[path]
    assert written_text is not None
    written = tomllib.loads(written_text)["target"]
    assert written == [
        {"layout": "home", "status": "unsupported", "note": "Not fitted."},
        {"layout": "other", "status": "planned", "note": "Custom plan"},
        {"layout": "parked", "status": "planned"},
    ]

    # Reverting L0 targets back to default planned omits them; non-L0 planned stays.
    change.run(
        {
            "cmd": "set",
            "ref": "parity_shared/feature",
            "layout": "other",
            "keys": {},
            "unset": ["note"],
        },
        4,
    )
    change.run(
        {
            "cmd": "set",
            "ref": "parity_shared/feature",
            "layout": "home",
            "keys": {"status": "planned"},
            "unset": ["note"],
        },
        5,
    )
    reverted_text = change.texts()[path]
    assert reverted_text is not None
    reverted = tomllib.loads(reverted_text)["target"]
    assert reverted == [{"layout": "parked", "status": "planned"}]

    empty = write.Change(found, cast("Any", None), root=tmp_path)
    with pytest.raises(KbError) as caught:
        empty.run(
            {
                "cmd": "set",
                "ref": "parity_shared/feature",
                "layout": "other",
                "keys": {},
                "unset": ["note"],
            },
            1,
        )
    assert caught.value.code == 5

    non_l0 = write.Change(found, cast("Any", None), root=tmp_path)
    with pytest.raises(KbError) as caught_non_l0:
        non_l0.run(
            {
                "cmd": "set",
                "ref": "parity_shared/feature",
                "layout": "parked",
                "keys": {"note": "Custom plan"},
                "unset": [],
            },
            1,
        )
    assert caught_non_l0.value.code == 5


def test_duplicate_entry_identity_and_colliding_concepts_refuse():
    with pytest.raises(KbError):
        catalog.documents([row("Same"), row("Same")], ["home"])
    with pytest.raises(KbError):
        catalog.documents([row("First", "same-concept"), row("Second", "same_concept")], ["home"])


def test_independent_channels_keep_distinct_evidence_and_never_promote_candidates():
    origin = SimpleNamespace(key=SymbolKey("home", "fn", 0x100))
    first = {"kind": "function-match", "at": "other:00000200", "value": "exact_sha256"}
    second = {"kind": "masked-match", "at": "other:00000202", "value": 8}
    result = Search(
        cast("Any", origin),
        "other",
        "masked-match",
        {0x200: Candidate(0x200, first, 3, [first, first, second])},
    )
    channels = suggest.symbol_channels(result)
    assert set(channels) == {"function-match", "masked-match"}
    assert channels["function-match"][0]["evidence"] == [first]
    assert channels["masked-match"][0]["evidence"] == [second]
    assert all(item["producer"] == "candidate" for rows in channels.values() for item in rows)


def test_empty_search_has_no_invented_alternative_channel():
    assert suggest.symbol_channels(Search(cast("Any", "source"), "other", "masked-match")) == {}


def test_symbol_and_block_syntax_share_read_only_mcp_without_required_reference():
    parser = cli.build_parser()
    assert (
        parser.parse_args(["suggest", "home:00000100", "--layout", "other"]).ref == "home:00000100"
    )
    assert parser.parse_args(["suggest", "--blocks", "--layout", "other"]).ref is None
    schema = {tool["name"]: tool["inputSchema"] for tool in mcp.tools(parser)}["kb_suggest"]
    assert schema["required"] == ["layout"]
    assert mcp.argv("suggest", {"ref": "home:00000100", "layout": "other"}) == [
        "suggest",
        "home:00000100",
        "--layout",
        "other",
    ]
    assert parser.parse_args(["gaps", "--catalog"]).catalog


def test_feature_adapter_populates_requires_refs_for_bound_catalog_feature():
    from kb.adapters import files as file_adapter
    from kb.model import Ref

    recorded = {}

    class StubBuilder:
        layouts: ClassVar[Any] = {"home": None}

        def entity(self, kind, slug, src, props=None, refs=None):
            recorded["entity"] = (kind, slug, props, refs)

        def target(self, feature, layout, src, status=None, props=None):
            recorded["target"] = (feature, layout, status, props)

        def issue(self, *args):
            recorded.setdefault("issues", []).append(args)

    document = {
        "title": "Bfs multiplier",
        "requirements_state": "bound",
        "requires": ["maf_fuel_k_value/tbl"],
        "target": [{"layout": "home", "status": "planned"}],
    }
    file_adapter._feature(
        cast("Any", StubBuilder()),
        "parity_bfs_multiplier",
        document,
        "kb/feature/parity_bfs_multiplier.toml",
    )
    assert "issues" not in recorded
    _, _, props, refs = recorded["entity"]
    assert "requires" not in props
    assert refs == {
        "requires": [Ref("maf_fuel_k_value/tbl", "kb/feature/parity_bfs_multiplier.toml")]
    }
