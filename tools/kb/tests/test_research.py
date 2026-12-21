"""Bounded lossless transfer and refusal contracts without a compiled model."""

import tomllib
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest
from kb.model import Meaning, Symbol, SymbolKey

from kb import research

SOURCE = b"""title = "Probe"
[[step]]
from = "input/ram"
to = "output/ram"
via = ["first/fn", "second/fn", "first/fn"]
effect = "selects"
sign = "none"
note = "The alternate source is selected while bit 3 is set."
specs = ["defs/probe.md"]
"""
STEP: dict[str, Any] = {
    "from": "input/ram",
    "to": "output/ram",
    "via": ["first/fn", "second/fn", "first/fn"],
    "effect": "selects",
    "sign": "none",
    "note": "The alternate source is selected while bit 3 is set.",
    "specs": ["defs/probe.md"],
}
PATH = "kb/chain/probe.toml"
COMMIT = "a" * 40
GRAMMAR = SimpleNamespace(validate=lambda text: None if text == "to = from" else "prose")


def packet():
    record = research.archive(STEP, SOURCE, COMMIT, PATH, 1)
    current: dict[str, Any] = {key: deepcopy(value) for key, value in STEP.items() if key != "note"}
    current["research"] = deepcopy(record)
    return record, current


def alias_model():
    symbols = {}
    for kind, old, new, address in (
        ("ram", "input", "renamed_input", 0xFFFF1000),
        ("ram", "output", "output", 0xFFFF1002),
        ("fn", "first", "renamed_first", 0x200),
        ("fn", "second", "second", 0x202),
    ):
        owner = Meaning(kind, name=new)
        symbol = Symbol(
            SymbolKey("7mfk", kind, address),
            name=new,
            former=(old,) if old != new else (),
            meaning=owner,
        )
        owner.symbols = {"7mfk": symbol}
        symbols[symbol.key] = symbol
    return SimpleNamespace(symbols=symbols)


def test_exact_retained_aliases_preserve_the_immutable_record_and_repeated_calls():
    record, current = packet()
    frozen = deepcopy(record)
    current["from"] = "renamed_input/ram"
    current["via"] = ["renamed_first/fn", "second/fn", "renamed_first/fn"]
    assert (
        research.validate(record, current, SOURCE, GRAMMAR, PATH, 1, model=alias_model())
        is not None
    ) is None
    assert record == frozen and current["research"] == frozen


def test_archived_spec_can_follow_its_registered_move():
    source = SOURCE.replace(b"defs/probe.md", b"defs/JK08A.cvtc.md")
    original = tomllib.loads(source.decode())["step"][0]
    record = research.archive(original, source, COMMIT, PATH, 1)
    current = {key: value for key, value in original.items() if key != "note"}
    current["specs"] = ["defs/analysis/valve-timing/JK08A.cvtc.md"]
    current["research"] = deepcopy(record)
    assert (
        research.validate(record, current, source, GRAMMAR, PATH, 1, model=alias_model())
        is not None
    ) is None
    assert record["original"] == research.exact_step(original)
    current["specs"] = ["defs/analysis/valve-timing/other.md"]
    assert (
        research.validate(record, current, source, GRAMMAR, PATH, 1, model=alias_model())
        is not None
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda step: step.update(to="renamed_input/ram"),
        lambda step: step.update(via=["renamed_first/fn", "renamed_first/fn", "second/fn"]),
        lambda step: step.update(via=["renamed_first/fn", "second/fn"]),
        lambda step: step.update(from_="renamed_input/ram"),
        lambda step: step.update(sign="positive"),
        lambda step: step.update(specs=["defs/other.md"]),
        lambda step: step.update(to="output/ram/jk78c-ffff1002"),
        lambda step: step.update(to="output/ram/7mfk-ffff1004"),
        lambda step: step.update(to="output/reg"),
    ],
)
def test_aliases_cannot_change_bindings_order_layout_address_kind_or_metadata(change):
    record, current = packet()
    current["from"] = "renamed_input/ram"
    change(current)
    assert (
        research.validate(record, current, SOURCE, GRAMMAR, PATH, 1, model=alias_model())
        is not None
    )


def test_an_ambiguous_former_name_cannot_rebind_an_archived_step():
    record, current = packet()
    current["from"] = "renamed_input/ram"
    model = alias_model()
    owner = Meaning("ram", name="different_input")
    symbol = Symbol(
        SymbolKey("7mfk", "ram", 0xFFFF1004), name=owner.name, former=("input",), meaning=owner
    )
    model.symbols[symbol.key] = symbol
    assert research.validate(record, current, SOURCE, GRAMMAR, PATH, 1, model=model) is not None


def test_generic_reference_rewrites_preserve_every_archival_byte():
    from kb import write

    record, current = packet()
    record["original"] += " [[input/ram]]"
    current["research"] = record
    for transform in (
        lambda value: write.renamed(value, {"input"}, "ram", "renamed_input"),
        lambda value: write.relocated(value, {"input/ram": "input/ram/7mfk-ffff1004"}),
    ):
        updated, _ = transform(current)
        assert updated["research"] == record


def test_complete_original_text_binding_repeated_calls_and_specs_are_preserved():
    record, current = packet()
    assert research.validate(record, current, SOURCE, GRAMMAR, PATH, 1) is None
    assert record["original"] == research.exact_step(STEP)
    assert record["state"] == "unresolved"
    assert set(current) == set(STEP) - {"note"} | {"research"}


def test_source_record_round_trips_through_native_schema_and_architecture_view():
    from kb import architecture_projection, store, write

    record, current = packet()
    document = {
        "title": "Probe",
        "summary": "Declared transfer.",
        "quantity": "raw",
        "output": "output/ram",
        "home": "7mfk",
        "order": 1,
        "step": [current],
    }
    assert tomllib.loads(store.render("chain", document)) == document
    assert write.checked(store.STEP, "step", current) == current
    view = {
        "schema_version": 1,
        "rom": "JK08A",
        "summary": "Probe",
        "sources": architecture_projection.SOURCES,
        "stage": [],
        "block": [],
        "endpoint": [],
        "chain": [{"id": "probe", "name": "Probe", "step": [current]}],
    }
    assert tomllib.loads(architecture_projection.render(view))["chain"][0]["step"][0] == current
    assert record["original"] == current["research"]["original"]


@pytest.mark.parametrize(
    "change",
    [
        lambda record, current: record.update(state="verified"),
        lambda record, current: record.update(source_commit="a" * 7),
        lambda record, current: record.update(source_path="kb/chain/other.toml"),
        lambda record, current: record.update(order=2),
        lambda record, current: record.update(order=True),
        lambda record, current: record.update(source_sha256="0" * 64),
        lambda record, current: record.update(step_sha256="0" * 64),
        lambda record, current: record.update(original=record["original"] + " "),
        lambda record, current: record.update(level="code"),
        lambda record, current: current.update(via=["first/fn", "second/fn"]),
        lambda record, current: current.update(sign="positive"),
        lambda record, current: current.update(note="to = from"),
        lambda record, current: current.pop("specs"),
    ],
)
def test_source_field_loss_and_unsupported_semantic_promotions_are_refused(change):
    record, current = packet()
    change(record, current)
    assert research.validate(record, current, SOURCE, GRAMMAR, PATH, 1) is not None


def test_changed_original_with_a_recomputed_digest_is_still_refused_by_the_source():
    record, current = packet()
    altered = deepcopy(STEP)
    altered["note"] = "A different unsupported condition."
    record["original"] = research.exact_step(altered)
    record["step_sha256"] = research.sha256(record["original"].encode())
    reason = research.validate(record, current, SOURCE, GRAMMAR, PATH, 1)
    assert reason is not None and "historical source step" in reason


def test_existing_arithmetic_cannot_be_relabelled_as_unresolved_prose():
    step = {**STEP, "note": "to = from"}
    source = SOURCE.replace(STEP["note"].encode(), b"to = from")
    record = research.archive(step, source, COMMIT, PATH, 1)
    current: dict[str, Any] = {key: value for key, value in step.items() if key != "note"}
    current["research"] = record
    reason = research.validate(record, current, source, GRAMMAR, PATH, 1)
    assert reason is not None and "unresolved original prose" in reason


@pytest.mark.parametrize("replacement", [None, [], [{}]])
def test_an_existing_record_cannot_be_removed_by_generic_batch_replacement(replacement):
    _record, current = packet()
    entity = SimpleNamespace(kind="chain", key="probe/chain", steps=[current])
    before = alias_model()
    before.entities = {("chain", "probe"): entity}
    entities = (
        {} if replacement is None else {("chain", "probe"): SimpleNamespace(steps=replacement)}
    )
    after = alias_model()
    after.entities = entities
    assert research.preservation(before, after)
    assert research.preservation(before, before) == []


def test_name_only_rename_preserves_exact_before_after_bindings_and_archive():
    _, current = packet()
    before = alias_model()
    before.entities = {
        ("chain", "probe"): SimpleNamespace(
            kind="chain", key="probe/chain", props={"home": "7mfk"}, steps=[current]
        )
    }
    after = deepcopy(before)
    changed = after.entities[("chain", "probe")].steps[0]
    changed["from"] = "renamed_input/ram"
    changed["via"] = ["renamed_first/fn", "second/fn", "renamed_first/fn"]
    assert research.preservation(before, after) == []
    assert changed["research"] == current["research"]


@pytest.mark.parametrize(
    "field,index", [("from", None), ("to", None), ("via", 0), ("via", 1), ("via", 2)]
)
def test_unchanged_names_cannot_hide_moved_owned_symbols(field, index):
    record, current = packet()
    before = alias_model()
    before.entities = {
        ("chain", "probe"): SimpleNamespace(
            kind="chain", key="probe/chain", props={"home": "7mfk"}, steps=[current]
        )
    }
    after = deepcopy(before)
    reference = current[field][index] if index is not None else current[field]
    key = research.reference_binding(reference, after, "7mfk")
    assert key is not None
    symbol = after.symbols.pop(key)
    symbol.key = SymbolKey(key.layout, key.kind, key.address + 4)
    after.symbols[symbol.key] = symbol
    assert after.entities[("chain", "probe")].steps[0] == current
    assert research.validate(record, current, SOURCE, GRAMMAR, PATH, 1, model=after) is None
    assert "owned SymbolKey bindings" in "\n".join(research.preservation(before, after))


def test_explicitly_resolved_step_passes_preservation_while_unlisted_steps_stay_protected():
    _record, current = packet()
    second = deepcopy(current)
    before = alias_model()
    before.entities = {
        ("chain", "probe"): SimpleNamespace(
            kind="chain", key="probe/chain", props={"home": "7mfk"}, steps=[current, second]
        )
    }
    after = deepcopy(before)
    resolved_step = after.entities[("chain", "probe")].steps[0]
    resolved_step.pop("research")
    resolved_step["note"] = "to = from"

    # Unlisted removal is still refused.
    assert research.preservation(before, after)
    # Explicitly listing step 1 accepts step 1 while still protecting step 2.
    resolved = frozenset({("probe/chain", 1)})
    assert research.preservation(before, after, resolved=resolved) == []
    # Dropping step 2 as well without listing it is refused.
    after.entities[("chain", "probe")].steps[1].pop("research")
    after.entities[("chain", "probe")].steps[1]["note"] = "to = from"
    failures = research.preservation(before, after, resolved=resolved)
    assert len(failures) == 1 and "step 2" in failures[0]


def test_resolved_step_cannot_drop_note_or_change_metadata_or_bindings():
    _, current = packet()
    before = alias_model()
    before.entities = {
        ("chain", "probe"): SimpleNamespace(
            kind="chain", key="probe/chain", props={"home": "7mfk"}, steps=[current]
        )
    }

    missing_note = deepcopy(before)
    missing_note.entities[("chain", "probe")].steps[0].pop("research")
    assert research.preservation(before, missing_note, resolved=frozenset({("probe/chain", 1)}))

    changed_sign = deepcopy(before)
    step = changed_sign.entities[("chain", "probe")].steps[0]
    step.pop("research")
    step["note"] = "to = from"
    step["sign"] = "positive"
    assert research.preservation(before, changed_sign, resolved=frozenset({("probe/chain", 1)}))

    changed_binding = deepcopy(before)
    step = changed_binding.entities[("chain", "probe")].steps[0]
    step.pop("research")
    step["note"] = "to = from"
    step["to"] = "renamed_input/ram"
    assert research.preservation(before, changed_binding, resolved=frozenset({("probe/chain", 1)}))


def test_write_resolve_step_validates_arithmetic_and_step_sha256():
    from kb import repo, write

    record, current = packet()
    doc = {
        "title": "Probe",
        "summary": "Probe.",
        "quantity": "raw",
        "output": "output/ram",
        "home": "7mfk",
        "order": 1,
        "step": [current],
    }
    model = alias_model()
    model.entities = {
        ("chain", "probe"): SimpleNamespace(
            kind="chain", key="probe/chain", props={"home": "7mfk"}, steps=[current]
        )
    }
    model.names = ()
    model.config = repo.config()
    model.overlay = {}

    change = write.Change(model, lambda ref: (_ for _ in ()).throw(AssertionError(ref)))
    change.documents[repo.Path("kb/chain/probe.toml")] = deepcopy(doc)

    # Prose note is rejected by arithmetic grammar.
    with pytest.raises(repo.KbError, match="invalid arithmetic note"):
        change.run(
            {
                "cmd": "resolve-step",
                "chain": "probe/chain",
                "order": 1,
                "note": "The alternate source is selected while bit 3 is set.",
            }
        )

    # Wrong step_sha256 is rejected.
    with pytest.raises(repo.KbError, match="step_sha256 mismatch"):
        change.run(
            {
                "cmd": "resolve-step",
                "chain": "probe/chain",
                "order": 1,
                "note": "to = from",
                "step_sha256": "0" * 64,
            }
        )

    # Valid arithmetic note with exact step_sha256 resolves cleanly.
    change.run(
        {
            "cmd": "resolve-step",
            "chain": "probe/chain",
            "order": 1,
            "note": "to = uint16(from)",
            "step_sha256": record["step_sha256"],
        }
    )
    updated = change.documents[repo.Path("kb/chain/probe.toml")]["step"][0]
    assert "research" not in updated
    assert updated["note"] == "to = uint16(from)"
    assert ("probe/chain", 1) in change.resolved_steps

    # Resolving an already-resolved step is rejected.
    with pytest.raises(repo.KbError, match="no unresolved research record"):
        change.run(
            {"cmd": "resolve-step", "chain": "probe/chain", "order": 1, "note": "to = uint16(from)"}
        )
