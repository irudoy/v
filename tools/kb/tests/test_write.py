import contextlib
import json
import tomllib
import unittest
from pathlib import Path
from typing import Any, ClassVar, cast
from unittest import mock

import pytest
from kb.adapters import files as file_adapter
from kb.model import SymbolKey
from kb.repo import KbError

from kb import (
    adapters,
    checks,
    cli,
    convert,
    match,
    names,
    repo,
    store,
    suggest,
    vocab,
    write,
)
from kb import compile as kb_compile
from tools.kb.tests import writer_sources
from tools.kb.tests.write_test_support import (
    BRANCH,
    BRANCH_FILE,
    BRANCH_HOME,
    FLOW,
    FLOW_HOME,
    INHIBIT,
    INHIBIT_HOME,
    SELECTOR,
    SELECTOR_FILE,
    SELECTOR_HOME,
    SELECTOR_JK78C,
    SPEC,
    TABLE,
    TABLE_EVIDENCE,
    TABLE_FILE,
    TABLE_HOME,
    TABLE_JK00C,
    THROTTLE,
    THROTTLE_HOME,
    THROTTLE_JK78C,
    assign,
    bind,
    found_search,
    isolated_feature_model,  # noqa: F401
    isolated_model,  # noqa: F401
    isolated_plan_model,  # noqa: F401
    merge,
    new,
    rename,
    source_order,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("reuse_kb_source_parses", "source_order")


class _PlanBase(unittest.TestCase):
    """Shared planning helpers for `PlanTest` and `PlanFullTest`."""

    base: Any

    def plan(self, *ops):
        return write.plan(
            list(ops), self.base, write.model_resolver(self.base), root=self.base.root
        )

    def refused(self, *ops, code=3):
        with self.assertRaises(KbError) as caught:
            self.plan(*ops)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)


class PlanTest(_PlanBase):
    """Isolated planning tests over controlled native sources."""

    def test_set_refuses_to_remove_the_block_of_a_reviewed_function(self):
        error = self.refused({"cmd": "set", "ref": SELECTOR, "unset": ["block"]})
        self.assertIn("reviewed function needs a block", error)

    def test_set_refuses_a_block_that_no_entity_declares(self):
        error = self.refused({"cmd": "set", "ref": SELECTOR, "keys": {"block": "missing/block"}})
        self.assertIn("is not a declared block", error)

    def test_a_candidate_is_the_one_match_of_its_search_and_states_why_it_is_not_bound(self):
        stated = {
            "cmd": "unresolved",
            "meaning": TABLE,
            "layout": "jk00c",
            "method": "l0",
            "target": f"7mfk:{TABLE_HOME:08x}",
        }
        note = "The identity of the candidate is not established."
        self.assertIn(
            "a search with one match states its candidate",
            self.refused({**stated, "count": 1}, code=2),
        )
        self.assertIn(
            "a candidate states in the note why it cannot be bound",
            self.refused({**stated, "count": 1, "candidate": f"jk00c:{TABLE_JK00C:08x}"}, code=2),
        )
        self.assertIn(
            f"candidate '1nd:{TABLE_JK00C:08x}' is no location on jk00c",
            self.refused(
                {**stated, "count": 1, "candidate": f"1nd:{TABLE_JK00C:08x}", "note": note}, code=2
            ),
        )
        self.assertIn(
            "a candidate is the one match of a search, which finds 2",
            self.refused(
                {**stated, "count": 2, "candidate": f"jk00c:{TABLE_JK00C:08x}", "note": note},
                code=2,
            ),
        )
        flow_home = self.base.symbols[SymbolKey("7mfk", "ram", FLOW_HOME)]
        found = match.Search(
            flow_home,
            "jk78c",
            "masked-match",
            {0xFFFF1174: match.Candidate(0xFFFF1174, TABLE_EVIDENCE)},
        )
        with mock.patch.object(match, "search", return_value=found):
            self.assertIn(
                "finds jk78c:ffff1174, not the candidate jk78c:ffff1176",
                self.refused(
                    {
                        "cmd": "unresolved",
                        "meaning": FLOW,
                        "layout": "jk78c",
                        "candidate": "jk78c:ffff1176",
                        "note": note,
                    }
                ),
            )

    def test_operations_refuse_what_the_model_contradicts(self):
        table_home = self.base.symbols[SymbolKey("7mfk", "tbl", TABLE_HOME)]
        table_found = match.Search(
            table_home,
            "jk00c",
            "masked-match",
            {TABLE_JK00C: match.Candidate(TABLE_JK00C, TABLE_EVIDENCE)},
        )
        with mock.patch.object(match, "search", return_value=table_found):
            self.assertIn(
                f"finds jk00c:{TABLE_JK00C:08x} on jk00c, not jk00c:000142d4",
                self.refused(bind(TABLE, "jk00c:000142d4")),
            )
        self.assertIn(
            "1nd:ffff11bc is rpm/ram/1nd-ffff11bc; `kb merge`",
            self.refused(bind(INHIBIT, "1nd:ffff11bc")),
        )
        self.assertIn(
            f"{THROTTLE} has {THROTTLE}/jk78c-{THROTTLE_JK78C:08x} on jk78c",
            self.refused(bind(THROTTLE, "jk78c:ffff17a6")),
        )
        flow_home = self.base.symbols[SymbolKey("7mfk", "ram", FLOW_HOME)]
        flow_found = match.Search(
            flow_home,
            "jk78c",
            "masked-match",
            {0xFFFF1174: match.Candidate(0xFFFF1174, TABLE_EVIDENCE)},
        )
        with mock.patch.object(match, "search", return_value=flow_found):
            self.assertIn(
                f"`kb bind {FLOW} jk78c:ffff1174` records it",
                self.refused({"cmd": "unresolved", "meaning": FLOW, "layout": "jk78c"}),
            )

    def test_usage_errors_name_the_operation(self):
        self.assertIn(
            "bind takes no layout", self.refused(bind(TABLE, "jk00c:0", layout="jk00c"), code=2)
        )
        self.assertIn(
            "absent needs evidence",
            self.refused({"cmd": "absent", "meaning": TABLE, "layout": "jk00c"}, code=2),
        )
        self.assertIn(
            "evidence kind 'guess'",
            self.refused(
                {
                    "cmd": "absent",
                    "meaning": TABLE,
                    "layout": "jk00c",
                    "evidence": [{"kind": "guess"}],
                },
                code=2,
            ),
        )
        self.assertIn(
            "did-table evidence needs value",
            self.refused(
                bind(TABLE, "jk00c:0", evidence=[{"kind": "did-table", "at": "jk00c:0"}]), code=2
            ),
        )
        self.assertIn(
            "method, target, and count",
            self.refused(
                {"cmd": "unresolved", "meaning": TABLE, "layout": "jk00c", "count": 2}, code=2
            ),
        )
        self.assertIn(
            "target 'the dispatcher' is neither a location nor a reference",
            self.refused(
                {
                    "cmd": "unresolved",
                    "meaning": TABLE,
                    "layout": "jk00c",
                    "method": "l0",
                    "target": "the dispatcher",
                    "count": 0,
                },
                code=2,
            ),
        )
        self.assertIn("unknown layout 'k9'", self.refused(bind(TABLE, "k9:0"), code=5))
        self.assertIn(
            "no meaning 'nothing/tbl'", self.refused(bind("nothing/tbl", "jk00c:0"), code=5)
        )
        self.assertTrue(
            self.refused(
                {"cmd": "unresolved", "meaning": TABLE, "layout": "jk00c", "count": 2},
                {"cmd": "not-a-command"},
                code=2,
            ).startswith("op 1: ")
        )
        self.assertTrue(
            self.refused(
                bind(TABLE, f"jk00c:{TABLE_JK00C:08x}", evidence=[SPEC]),
                {"cmd": "not-a-command"},
                code=2,
            ).startswith("op 2: cmd 'not-a-command'")
        )

    def test_bind_extends_an_unnamed_meaning_and_preserves_its_owned_home(self):
        table_home = store.load(self.base.root, TABLE_FILE)["symbol"][0]
        home_sym = self.base.symbols[SymbolKey("7mfk", "tbl", TABLE_HOME)]
        found = found_search(home_sym, "jk00c", address=TABLE_JK00C)
        with (
            mock.patch.object(match, "search", return_value=found),
            mock.patch.object(match, "verify", return_value=None),
        ):
            change, texts, result = self.plan(bind(TABLE, f"jk00c:{TABLE_JK00C:08x}"))
        self.assertEqual(list(texts), [TABLE_FILE])
        document = tomllib.loads(texts[TABLE_FILE])
        self.assertEqual(texts[TABLE_FILE], store.render("tbl", document))
        home, bound, _ = document["symbol"]
        self.assertEqual(home, table_home)
        self.assertEqual(bound["address"], f"{TABLE_JK00C:08x}")
        self.assertRegex(bound["name"], vocab.GENERATED_NAME)
        self.assertEqual(bound["evidence"], [TABLE_EVIDENCE])
        self.assertNotIn(("7mfk", "tbl", TABLE_HOME), {row.key for row in result.names})
        key = SymbolKey("jk00c", "tbl", TABLE_JK00C)
        meaning = result.meaning_of(key)
        self.assertEqual(meaning.key, TABLE)
        self.assertEqual(sorted(meaning.symbols), ["7mfk", "jk00c", "jk00d"])
        self.assertEqual(result.symbols[key].generated, bound["name"])
        self.assertIn(key, result.file_evidence)
        self.assertEqual(
            change.lines,
            [
                (
                    f"bind {bound['name']}/tbl/jk00c-{TABLE_JK00C:08x}: "
                    "masked-match at jk00c:0004820a to 7mfk:00047282 count 1 value 40"
                )
            ],
        )

    def test_bind_of_a_named_meaning_keeps_the_owned_former_references(self):
        selector_home = store.load(self.base.root, SELECTOR_FILE, self.base.overlay)["symbol"][0]
        home_sym = self.base.symbols[SymbolKey("7mfk", "fn", SELECTOR_HOME)]
        evidence = {
            "kind": "function-match",
            "supports": "homology",
            "at": f"jk78c:{SELECTOR_JK78C:08x}",
            "to": f"7mfk:{SELECTOR_HOME:08x}",
            "count": 1,
            "value": "mnemonic",
        }
        found = found_search(home_sym, "jk78c", "function-match", SELECTOR_JK78C, evidence)
        with (
            mock.patch.object(match, "search", return_value=found),
            mock.patch.object(match, "verify", return_value=None),
        ):
            _, texts, result = self.plan(
                bind(SELECTOR, f"jk78c:{SELECTOR_JK78C:08x}", note="probe", level="candidate")
            )
        document = tomllib.loads(texts[SELECTOR_FILE])
        home, bound = document["symbol"]
        self.assertEqual(home, selector_home)
        self.assertEqual((bound["level"], bound["note"]), ("candidate", "probe"))
        self.assertNotIn("name", bound)
        symbol = result.symbols[SymbolKey("7mfk", "fn", SELECTOR_HOME)]
        self.assertEqual(symbol.former, ("probe-heron", "probe-otter"))
        self.assertEqual(symbol.meaning.key, SELECTOR)

    def test_a_batch_writes_the_statuses_of_one_meaning_into_its_file(self):
        inhibit_home = self.base.symbols[SymbolKey("7mfk", "ram", INHIBIT_HOME)]
        empty = found_search(inhibit_home, "1nd")
        with mock.patch.object(match, "search", return_value=empty):
            change, texts, result = self.plan(
                {"cmd": "unresolved", "meaning": INHIBIT, "layout": "1nd"},
                {"cmd": "absent", "meaning": INHIBIT, "layout": "1me3b", "evidence": [SPEC]},
            )
        document = tomllib.loads(texts[Path("kb/ram/fuel_inhibit.toml")])
        self.assertEqual(
            document["status"],
            [
                {"layout": "1me3b", "state": "absent", "evidence": [SPEC]},
                {
                    "layout": "1nd",
                    "state": "unresolved",
                    "method": "masked-match",
                    "target": f"7mfk:{INHIBIT_HOME:08x}",
                    "count": 0,
                    "l0": match.search_digest("1nd", self.base.root),
                },
            ],
        )
        meaning = result.meaning_of(SymbolKey("7mfk", "ram", INHIBIT_HOME))
        self.assertEqual(
            {layout: status.state for layout, status in meaning.statuses.items()},
            {"1me3b": "absent", "1nd": "unresolved"},
        )
        self.assertEqual(checks.statuses(result), [])
        self.assertEqual(
            change.lines,
            [
                (
                    f"unresolved {INHIBIT} on 1nd: masked-match search of 7mfk:{INHIBIT_HOME:08x}, "
                    "0 matches"
                ),
                f"absent {INHIBIT} on 1me3b: spec path tools/kb/SPEC.md",
            ],
        )

    def test_a_repeated_search_keeps_the_note_of_its_status(self):
        held_doc = store.load(self.base.root, BRANCH_FILE, self.base.overlay)
        [held] = [entry for entry in held_doc["status"] if entry["layout"] == "1nd"]
        self.assertTrue(held["note"])
        branch_home = self.base.symbols[SymbolKey("7mfk", "ram", BRANCH_HOME)]
        empty = found_search(branch_home, "1nd")

        def status(**keys):
            with mock.patch.object(match, "search", return_value=empty):
                _, texts, _ = self.plan(
                    {"cmd": "unresolved", "meaning": BRANCH, "layout": "1nd", **keys}
                )
            text = texts[BRANCH_FILE] if BRANCH_FILE in texts else self.base.overlay[BRANCH_FILE]
            return next(
                entry for entry in tomllib.loads(text)["status"] if entry["layout"] == "1nd"
            )

        repeated = status()
        self.assertEqual(
            (
                repeated["method"],
                repeated["target"],
                repeated["count"],
                repeated["l0"],
                repeated["note"],
            ),
            (
                "masked-match",
                f"7mfk:{BRANCH_HOME:08x}",
                0,
                match.search_digest("1nd", self.base.root),
                held["note"],
            ),
        )
        self.assertEqual(status(note="probe")["note"], "probe")
        self.assertNotIn(
            "note", status(method="masked-match", target=f"7mfk:{BRANCH_HOME:08x}", count=2)
        )

    def _without_throttle_jk78c(self):
        path = store.path_of("ram", "throttle_runtime")
        doc = store.load(self.base.root, path, self.base.overlay)
        doc["symbol"] = [entry for entry in doc["symbol"] if entry["layout"] != "jk78c"]
        return kb_compile.build(
            self.base.root,
            {**self.base.overlay, path: store.render("ram", doc)},
            order=cast("Any", (file_adapter,)),
        )

    def test_a_status_records_one_candidate_that_cannot_be_bound(self):
        base = self._without_throttle_jk78c()
        note = "The load of the candidate lies outside every L0 function."
        candidate = f"jk78c:{THROTTLE_JK78C:08x}"
        throttle_home = base.symbols[SymbolKey("7mfk", "ram", THROTTLE_HOME)]
        found = found_search(throttle_home, "jk78c", address=THROTTLE_JK78C)
        with mock.patch.object(match, "search", return_value=found):
            change, texts, result = write.plan(
                [
                    {
                        "cmd": "unresolved",
                        "meaning": THROTTLE,
                        "layout": "jk78c",
                        "candidate": candidate,
                        "note": note,
                    }
                ],
                base,
                write.model_resolver(base),
                root=base.root,
            )
        text = texts[Path("kb/ram/throttle_runtime.toml")]
        assert text is not None
        document = tomllib.loads(text)
        [status] = [entry for entry in document["status"] if entry["layout"] == "jk78c"]
        self.assertEqual(
            status,
            {
                "layout": "jk78c",
                "state": "unresolved",
                "method": "masked-match",
                "target": f"7mfk:{THROTTLE_HOME:08x}",
                "count": 1,
                "candidate": candidate,
                "l0": match.search_digest("jk78c", self.base.root),
                "note": note,
            },
        )
        self.assertEqual(checks.statuses(result), [])
        self.assertEqual(
            change.lines,
            [
                (
                    f"unresolved {THROTTLE} on jk78c: masked-match search of "
                    f"7mfk:{THROTTLE_HOME:08x}, candidate {candidate}"
                )
            ],
        )

    def test_the_checks_of_the_result_refuse_evidence_that_l0_refutes(self):
        base = self._without_throttle_jk78c()

        def verify_stub(_model, _symbol, item):
            if item.get("kind") == "masked-match" and item.get("value") == 12:
                return "which stores ffff17a4, not ffff17a6"
            return None

        with (
            mock.patch.object(match, "verify", side_effect=verify_stub),
            self.assertRaises(KbError) as caught,
        ):
            write.plan(
                [
                    bind(
                        THROTTLE,
                        "jk78c:ffff17a6",
                        evidence=[
                            {
                                **TABLE_EVIDENCE,
                                "at": "jk78c:0002ffb8",
                                "to": "7mfk:0002ce62",
                                "value": 12,
                            }
                        ],
                    )
                ],
                base,
                write.model_resolver(base),
                root=base.root,
            )
        self.assertEqual(caught.exception.code, 3, str(caught.exception))
        message = str(caught.exception)
        self.assertIn("nothing is written", message)
        self.assertIn(
            "homology: kb/ram/throttle_runtime.toml: jk78c-ffff17a6/ram: masked-match evidence",
            message,
        )
        self.assertIn("which stores ffff17a4, not ffff17a6", message)

    def test_a_status_of_a_registry_refuses_a_symbol_on_its_layout(self):
        evidence = [{"kind": "registry", "path": "patches/rom-address-profiles.toml"}]

        class _AbsentRegistry:
            @staticmethod
            def inputs(_root):
                return []

            @staticmethod
            def declare(builder, _root):
                builder.status(
                    SymbolKey("7mfk", "ram", 0xFFFF121A),
                    "1me3b",
                    "absent",
                    "patches/1me3b-runtime-correspondence.csv",
                    evidence=evidence,
                )

            @staticmethod
            def relate(_builder, _root):
                return None

        with mock.patch.object(adapters, "ADAPTERS", (file_adapter, _AbsentRegistry)):
            base = kb_compile.build(self.base.root, self.base.overlay)
            meaning = next(
                meaning for meaning in base.meanings if meaning.key == "knock_timing_state/ram"
            )
            self.assertEqual(meaning.statuses["1me3b"].state, "absent")
            with self.assertRaises(KbError) as caught:
                write.plan(
                    [bind("knock_timing_state/ram", "1me3b:fffec000", evidence=evidence)],
                    base,
                    write.model_resolver(base),
                    root=base.root,
                )
        self.assertEqual(caught.exception.code, 3, str(caught.exception))
        self.assertIn(
            "symbols: patches/1me3b-runtime-correspondence.csv: "
            "knock_timing_state/ram: "
            "status absent on 1me3b, where the meaning has 1me3b-fffec000/ram",
            str(caught.exception),
        )


# Meanings with reviewed JK78C symbols that the search from the home symbol
# finds with function-match and masked-match items: the hash pair of a
# function, and the call ordinals and aligned sites of a datum.
SUGGESTED = (("combined_maf_aggregate/fn", 0x3F97C), ("af_adjustment_b1/ram", 0xFFFF490A))


@pytest.mark.xdist_group("kb-full")
class SuggestedEvidenceTest(unittest.TestCase):
    """The candidates of `kb suggest --json` bind with their evidence items as
    `kb bind --dry-run` plans them, over a base whose files lack the JK78C
    symbols of SUGGESTED."""

    @classmethod
    def setUpClass(cls):
        overlay = {}
        for reference, _ in SUGGESTED:
            name, kind = reference.split("/")
            path = store.path_of(kind, name)
            document = store.load(repo.ROOT, path)
            document["symbol"] = [
                entry for entry in document["symbol"] if entry["layout"] != "jk78c"
            ]
            overlay[path] = store.render(kind, document)
        cls.base = kb_compile.build(repo.ROOT, overlay)

    @classmethod
    def tearDownClass(cls):
        del cls.base

    def suggested(self, reference, address):
        """The evidence items of the candidate at `address` in the JSON of
        `kb suggest <reference> --layout jk78c`, by kind."""
        meaning = next(meaning for meaning in self.base.meanings if meaning.key == reference)
        home_symbol = meaning.home_symbol
        assert home_symbol is not None
        result = match.search(self.base, home_symbol, "jk78c")
        channels = json.loads(
            json.dumps(suggest.symbol_channels(result), default=cli._json_default)
        )
        return {
            kind: row["evidence"]
            for kind, rows in channels.items()
            for row in rows
            if row["address"] == address
        }

    @pytest.mark.slow
    def test_every_suggested_item_is_bind_evidence_of_its_candidate(self):
        suggested_items: list[
            tuple[str, int, dict[str, list[dict[str, Any]]], list[dict[str, Any]]]
        ] = []
        for reference, address in SUGGESTED:
            with self.subTest(reference):
                found = self.suggested(reference, address)
                self.assertEqual(sorted(found), ["function-match", "masked-match"])
                items = [item for kind in sorted(found) for item in found[kind]]
                for item in items:
                    self.assertTrue(match.location(item["to"]), item)
                suggested_items.append((reference, address, found, items))
        # Validate both default suggested evidence (SUGGESTED[0]) and explicit
        # suggested items (SUGGESTED[1]) in a single real-KB write.plan batch.
        (ref0, addr0, found0, _), (ref1, addr1, _, items1) = suggested_items
        [default_item] = found0["function-match"]
        self.assertEqual(default_item["to"], "7mfk:0003b252")
        _, texts, _ = write.plan(
            [
                bind(ref0, f"jk78c:{addr0:08x}"),
                bind(ref1, f"jk78c:{addr1:08x}", evidence=items1),
            ],
            self.base,
            write.model_resolver(self.base),
            root=self.base.root,
        )
        for reference, _, _, expected in (
            (ref0, addr0, found0, [default_item]),
            (ref1, addr1, None, items1),
        ):
            name, kind = reference.split("/")
            text = texts[store.path_of(kind, name)]
            assert text is not None
            [entry] = [
                entry for entry in tomllib.loads(text)["symbol"] if entry["layout"] == "jk78c"
            ]
            self.assertEqual(entry["evidence"], expected)


FIXTURE_IDENTITY = {"kind": "spec", "path": "defs/fixture.md", "key": "controlled_identity"}
FIXTURE_ANCHOR = {"path": "defs/fixture.md", "anchor": "controlled_identity"}
UNGROUNDED_1ND, GROUNDED_1ME3B, STATED_JK00C = 0xFFFF17B0, 0xFFFF17B2, 0xFFFF17B4
INHIBIT_1ND, FLOW_1ND, FLOW_1ME3B = 0xFFFF24A0, 0xFFFF1180, 0xFFFF1182


def _candidate(layout, address, *extra, level="candidate"):
    site = {"kind": "unverified-site", "supports": "identity", "at": f"{layout}:{address:08x}"}
    return {
        "layout": layout,
        "address": f"{address:08x}",
        "level": level,
        "note": "probe",
        "evidence": [site, *extra],
    }


@pytest.fixture(scope="module")
def candidate_model(isolated_model):  # noqa: F811
    """The isolated base with candidate symbols that a retained site states:
    THROTTLE holds one on 1ND alone, one on 1ME3B that a specification also
    grounds, and one on JK00C that states the level code; INHIBIT holds one
    on 1ND under a source anchor without a layout; FLOW holds one on 1ND
    under a source anchor of 1ND and one on 1ME3B without an anchor."""
    base, _ = isolated_model
    texts = {}
    for name, symbols, sources in (
        (
            "throttle_runtime",
            [
                _candidate("1nd", UNGROUNDED_1ND),
                _candidate("1me3b", GROUNDED_1ME3B, FIXTURE_IDENTITY),
                _candidate("jk00c", STATED_JK00C, level="code"),
            ],
            [],
        ),
        ("fuel_inhibit", [_candidate("1nd", INHIBIT_1ND)], [FIXTURE_ANCHOR]),
        (
            "alpha_n_flow",
            [_candidate("1nd", FLOW_1ND), _candidate("1me3b", FLOW_1ME3B)],
            [{"layout": "1nd", **FIXTURE_ANCHOR}],
        ),
    ):
        path = store.path_of("ram", name)
        document = store.load(base.root, path)
        document["symbol"].extend(symbols)
        if sources:
            document["source"] = sources
        texts[path] = store.render("ram", document)
    return kb_compile.build(base.root, texts, order=cast("Any", (file_adapter,)))


def _plan_on(model, *ops):
    with mock.patch.object(adapters, "ADAPTERS", (file_adapter,)):
        return write.plan(list(ops), model, write.model_resolver(model), root=model.root)


def _statuses(home):
    search = {"method": "masked-match", "target": f"7mfk:{home:08x}", "count": 0}
    return ({"cmd": "absent", "evidence": [FIXTURE_IDENTITY]}, {"cmd": "unresolved", **search})


def test_a_status_replaces_a_symbol_that_its_evidence_does_not_ground(candidate_model):
    for meaning_key, home, layout, address, kept in (
        (THROTTLE, THROTTLE_HOME, "1nd", UNGROUNDED_1ND, {"7mfk", "jk78c", "1me3b", "jk00c"}),
        (FLOW, FLOW_HOME, "1me3b", FLOW_1ME3B, {"7mfk", "1nd"}),
    ):
        path = store.path_of("ram", meaning_key.split("/")[0])
        for op in _statuses(home):
            change, texts, result = _plan_on(
                candidate_model, {"meaning": meaning_key, "layout": layout, **op}
            )
            document = tomllib.loads(texts[path])
            assert {entry["layout"] for entry in document["symbol"]} == kept
            assert [status["layout"] for status in document["status"]] == [layout]
            assert result.meaning_of(SymbolKey(layout, "ram", address)) is None
            meaning = result.meaning_of(SymbolKey("7mfk", "ram", home))
            assert layout not in meaning.symbols
            assert meaning.statuses[layout].state == op["cmd"]
            assert change.lines[0] == (
                f"drop {meaning_key}/{layout}-{address:08x}: its evidence grounds no level"
            )
        assert candidate_model.meaning_of(SymbolKey(layout, "ram", address)).key == meaning_key


def test_a_status_refuses_a_symbol_that_its_evidence_grounds(candidate_model):
    # A specification grounds the 1ME3B candidate besides its retained site
    # and the JK78C symbol; the JK00C candidate states the level code; 7mfk
    # is the home; source anchors without a layout and of 1ND state the 1ND
    # candidates of INHIBIT and FLOW.
    for meaning_key, home, layout in (
        (THROTTLE, THROTTLE_HOME, "1me3b"),
        (THROTTLE, THROTTLE_HOME, "jk78c"),
        (THROTTLE, THROTTLE_HOME, "jk00c"),
        (THROTTLE, THROTTLE_HOME, "7mfk"),
        (INHIBIT, INHIBIT_HOME, "1nd"),
        (FLOW, FLOW_HOME, "1nd"),
    ):
        for op in _statuses(home):
            with pytest.raises(KbError) as caught:
                _plan_on(candidate_model, {"meaning": meaning_key, "layout": layout, **op})
            assert caught.value.code == 3
            assert f"on {layout}; `kb move` corrects a wrong symbol" in str(caught.value)


class _NewBase(unittest.TestCase):
    """Shared `new` helpers over a base reserving `probe-heron` at `FREE`."""

    FREE = 0xFFFF0FF0
    LOCATION = f"7mfk:{FREE:08x}"
    ROW = names.Row("7mfk", "ram", FREE, "probe-heron", ("probe-otter",))
    base: Any

    def plan(self, *ops):
        return write.plan(
            list(ops), self.base, write.model_resolver(self.base), root=self.base.root
        )

    def refused(self, *ops, code=3):
        change = write.Change(self.base, write.model_resolver(self.base), root=self.base.root)
        with self.assertRaises(KbError) as caught:
            for number, op in enumerate(ops, 1):
                change.run(op, number)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)


class NewTest(_NewBase):
    """Isolated `new` tests over controlled native sources."""

    def test_new_starts_a_meaning_with_the_generated_name_of_its_row(self):
        change, texts, result = self.plan(new("ram", self.LOCATION, evidence=[SPEC], note="probe"))
        path = store.path_of("ram", "probe-heron")
        self.assertEqual(list(texts), [names.PATH, path])
        self.assertNotIn(self.ROW.key, {row.key for row in names.parse(texts[names.PATH])})
        self.assertEqual(
            tomllib.loads(texts[path]),
            {
                "symbol": [
                    {
                        "layout": "7mfk",
                        "address": f"{self.FREE:08x}",
                        "name": "probe-heron",
                        "former": [f"probe-otter/ram/7mfk-{self.FREE:08x}"],
                        "note": "probe",
                        "evidence": [SPEC],
                    }
                ]
            },
        )
        key = SymbolKey("7mfk", "ram", self.FREE)
        self.assertEqual(result.meaning_of(key).key, "probe-heron/ram")
        self.assertEqual(result.symbols[key].former, ("probe-otter",))
        self.assertEqual(
            change.lines, [f"new probe-heron/ram/7mfk-{self.FREE:08x}: spec path tools/kb/SPEC.md"]
        )

    def test_a_named_meaning_keeps_the_names_of_the_row_as_former_references(self):
        _, texts, result = self.plan(
            new("ram", self.LOCATION, name="probe_cell", level="candidate", evidence=[SPEC])
        )
        [entry] = tomllib.loads(texts[store.path_of("ram", "probe_cell")])["symbol"]
        self.assertEqual(
            entry,
            {
                "layout": "7mfk",
                "address": f"{self.FREE:08x}",
                "former": [
                    f"{name}/ram/7mfk-{self.FREE:08x}" for name in ("probe-heron", "probe-otter")
                ],
                "level": "candidate",
                "evidence": [SPEC],
            },
        )
        symbol = result.symbols[SymbolKey("7mfk", "ram", self.FREE)]
        self.assertEqual(
            (symbol.meaning.key, symbol.former), ("probe_cell/ram", ("probe-heron", "probe-otter"))
        )

    def test_a_batch_sets_and_links_a_new_meaning_without_mutating_its_source(self):
        key = SymbolKey("7mfk", "ram", self.FREE)
        before = len(self.base.meanings), set(self.base.symbols), len(self.base.links)
        _, texts, result = self.plan(
            new("ram", self.LOCATION, name="probe_cell", evidence=[SPEC]),
            new("ram", f"7mfk:{self.FREE + 2:08x}", name="probe_gate", evidence=[SPEC]),
            assign("probe_cell/ram", {"summary": "A counter of the probe.", "unit": "counts"}),
            {
                "cmd": "link",
                "meaning": "probe_gate/ram",
                "type": "selector",
                "to": "probe_cell/ram",
                "keys": {"layouts": ["7mfk"], "relies": "structure"},
            },
            {
                "cmd": "link",
                "meaning": "probe_cell/ram",
                "type": "input",
                "to": FLOW,
                "keys": {"layouts": ["7mfk"], "relies": "structure"},
            },
        )
        probe_meaning = result.meaning_of(key)
        self.assertEqual(probe_meaning.props["summary"], "A counter of the probe.")
        self.assertTrue(
            any(item.type == "input" and item.to.key == FLOW for item in probe_meaning.links)
        )
        gate = result.meaning_of(SymbolKey("7mfk", "ram", self.FREE + 2))
        self.assertTrue(
            any(item.type == "selector" and item.to is probe_meaning for item in gate.links)
        )
        self.assertIn(store.path_of("ram", "probe_cell"), texts)
        self.assertEqual(
            (len(self.base.meanings), set(self.base.symbols), len(self.base.links)), before
        )
        self.assertNotIn(key, self.base.symbols)

    def test_a_new_meaning_resolves_its_current_symbols_and_former_names(self):
        change = write.Change(self.base, write.model_resolver(self.base), root=self.base.root)
        change.run(new("ram", self.LOCATION, name="probe_cell", evidence=[SPEC]))
        for reference in (
            "probe_cell/ram",
            "probe_cell",
            "probe-heron/ram",
            "probe-otter/ram",
            self.LOCATION,
            f"{self.FREE:08x}",
        ):
            with self.subTest(reference=reference):
                self.assertEqual(change.resolve(reference)[0].key, "probe_cell/ram")
        change.run(bind("probe_cell/ram", "jk00d:ffff0ff2", evidence=[SPEC]))
        for reference in (
            "jk00d:ffff0ff2",
            "probe_cell/ram/jk00d",
            "probe_cell/ram/jk00d-ffff0ff2",
        ):
            with self.subTest(reference=reference):
                meaning, symbol = change.resolve(reference)
                self.assertEqual(meaning.key, "probe_cell/ram")
                assert symbol is not None
                self.assertEqual(symbol.key, SymbolKey("jk00d", "ram", 0xFFFF0FF2))
        change.run(assign("probe_cell/ram/jk00d", {"width": 16}))
        resolved_sym = change.resolve("jk00d:ffff0ff2")[1]
        assert resolved_sym is not None
        self.assertEqual(resolved_sym.props["width"], 16)

    def test_a_new_location_does_not_shadow_an_existing_kind(self):
        change = write.Change(self.base, write.model_resolver(self.base), root=self.base.root)
        location = f"7mfk:{TABLE_HOME:08x}"
        change.run(new("const", location, name="probe_literal", evidence=[SPEC]))
        with self.assertRaises(KbError) as caught:
            change.resolve(location)
        self.assertEqual(caught.exception.code, 4)
        self.assertIn("names 2 entities", str(caught.exception))

    def test_a_failed_batch_with_a_new_meaning_writes_no_files_or_graph(self):
        with (
            mock.patch.object(write.lock, "held", return_value=contextlib.nullcontext()),
            mock.patch.object(write.graph, "fresh", return_value=contextlib.nullcontext()),
            mock.patch.object(write.compile, "build", return_value=self.base),
            mock.patch.object(
                write, "graph_resolver", return_value=write.model_resolver(self.base)
            ),
            mock.patch.object(write.store, "write") as files,
            mock.patch.object(write.graph, "sync_held") as graph,
        ):
            with self.assertRaises(KbError) as caught:
                write.apply(
                    [
                        new("ram", self.LOCATION, name="probe_cell", evidence=[SPEC]),
                        assign("probe_cell/ram", {"not_a_key": 1}),
                    ],
                    root=self.base.root,
                )
            self.assertEqual(caught.exception.code, 2)
            self.assertIn("op 2", str(caught.exception))
            files.assert_not_called()
            graph.assert_not_called()

    def test_an_unsupported_access_width_refuses_an_entire_batch_before_writes(self):
        build = kb_compile.build

        def build_result(root, overlay=None):
            return self.base if overlay is None else build(root, overlay)

        for reference in ("probe_cell/ram", "probe_cell/ram/jk00d"):
            with (
                self.subTest(reference=reference),
                mock.patch.object(write.lock, "held", return_value=contextlib.nullcontext()),
                mock.patch.object(write.graph, "fresh", return_value=contextlib.nullcontext()),
                mock.patch.object(write.compile, "build", side_effect=build_result),
                mock.patch.object(
                    write, "graph_resolver", return_value=write.model_resolver(self.base)
                ),
                mock.patch.object(write.store, "write") as files,
                mock.patch.object(write.graph, "sync_held") as graph,
            ):
                with self.assertRaises(KbError) as caught:
                    write.apply(
                        [
                            new("ram", self.LOCATION, name="probe_cell", evidence=[SPEC]),
                            bind("probe_cell/ram", "jk00d:ffff0ff2", evidence=[SPEC]),
                            assign(reference, {"width": 4}),
                        ],
                        root=self.base.root,
                    )
                self.assertIn("width 4 of a ram must be 8, 16, or 32 bits", str(caught.exception))
                files.assert_not_called()
                graph.assert_not_called()

    def test_new_starts_the_empty_file_of_a_designed_entity(self):
        change, texts, result = self.plan(new("feature", "probe_feature"))
        self.assertEqual(
            texts, {store.path_of("feature", "probe_feature"): store.render("feature", {})}
        )
        self.assertIn(("feature", "probe_feature"), result.entities)
        self.assertEqual(change.lines, ["new probe_feature/feature"])

    def test_a_batch_starts_a_field_with_its_keys(self):
        started = new("field", "probe_coolant_raw")
        keys = {
            "signal": "temperatures/signal",
            "source": "coolant/ram",
            "origin": "ecu_ram",
            "width": 1,
            "signed": False,
        }
        with self.assertRaises(KbError) as caught:
            self.plan(started)
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("width None is no positive number of bytes", str(caught.exception))
        self.assertIn(
            "op 1: no designed entity probe_coolant_raw/field",
            self.refused(assign("probe_coolant_raw/field", keys), started, code=5),
        )
        change, texts, result = self.plan(started, assign("probe_coolant_raw/field", keys))
        self.assertEqual(
            texts, {store.path_of("field", "probe_coolant_raw"): store.render("field", keys)}
        )
        self.assertEqual(result.entities[("field", "probe_coolant_raw")].props["width"], 1)
        self.assertEqual(
            change.lines,
            [
                "new probe_coolant_raw/field",
                "set probe_coolant_raw/field: origin, signal, signed, source, width",
            ],
        )

    def test_new_refuses_a_held_place_or_name_and_the_keys_of_the_other_form(self):
        symbol = new("ram", self.LOCATION, evidence=[SPEC])
        cases = [
            (
                {**symbol, "symbol": f"7mfk:{THROTTLE_HOME:08x}"},
                3,
                f"7mfk:{THROTTLE_HOME:08x} is {THROTTLE}/7mfk-{THROTTLE_HOME:08x}",
            ),
            (
                new("tbl", f"7mfk:{TABLE_HOME:08x}", evidence=[SPEC]),
                3,
                f"`kb rename {TABLE} <semantic-name>` names its meaning",
            ),
            ({**symbol, "name": "throttle_runtime"}, 3, f"{THROTTLE} exists"),
            ({**symbol, "name": "Probe"}, 2, "'Probe' is no semantic name"),
            (
                new("ram", self.LOCATION),
                2,
                "new needs the evidence of the identity of the symbol on its layout",
            ),
            ({**symbol, "level": "sure"}, 2, "level 'sure'"),
            (
                new("feature", self.LOCATION),
                2,
                "a feature is a designed entity; `kb new feature <slug>` starts one",
            ),
            (
                new("ram", "probe_cell"),
                2,
                "a ram meaning starts with a symbol: `kb new ram <layout>:<address>`",
            ),
            (
                new("feature", "probe_feature", name="probe"),
                2,
                "a designed entity takes its slug as its name",
            ),
            (
                new("feature", "probe_feature", evidence=[SPEC], note="probe"),
                2,
                "a designed entity takes no evidence, note",
            ),
            (new("feature", "Probe"), 2, "'Probe' is no slug"),
            (new("feature", "map_switching"), 3, "map_switching/feature exists"),
            ({"cmd": "new", "kind": "ram"}, 2, "new takes a symbol <layout>:<address> or a slug"),
            ({**symbol, "slug": "probe_cell"}, 2, "new takes a symbol"),
            (new("widget", "probe_widget"), 2, "kind 'widget'; the kinds are"),
        ]
        for op, code, message in cases:
            with self.subTest(op=op):
                self.assertIn(message, self.refused(op, code=code))
        named = {**symbol, "name": "probe_cell"}
        self.assertIn(
            f"op 2: {self.LOCATION} starts a meaning earlier in this change",
            self.refused(named, {**named, "name": "probe_store"}),
        )
        self.assertIn(
            f"op 2: {store.path_of('ram', 'probe_cell').as_posix()} exists",
            self.refused(named, {**named, "symbol": f"7mfk:{self.FREE + 1:08x}"}),
        )

    def test_a_symbol_without_a_row_draws_its_generated_name(self):
        held = {
            key.address for key in self.base.symbols if (key.layout, key.kind) == ("7mfk", "fn")
        }
        rows = {row.key for row in self.base.names}
        address = next(
            address
            for address in sorted(self.base.functions["7mfk"])
            if address not in held and ("7mfk", "fn", address) not in rows
        )
        location = f"7mfk:{address:08x}"
        with mock.patch.object(match, "verify", return_value=None):
            change, texts, result = self.plan(
                new("fn", location, evidence=[{"kind": "l0", "at": location}])
            )
        [(path, text)] = texts.items()
        [entry] = tomllib.loads(text)["symbol"]
        self.assertRegex(entry["name"], vocab.GENERATED_NAME)
        self.assertEqual(path, store.path_of("fn", entry["name"]))
        self.assertEqual(
            result.meaning_of(SymbolKey("7mfk", "fn", address)).key, f"{entry['name']}/fn"
        )
        self.assertEqual(
            change.lines, [f"new {entry['name']}/fn/7mfk-{address:08x}: l0 at {location}"]
        )


class MergeTest(unittest.TestCase):
    """Isolated merges over five synthetic functions and one hook."""

    EVALUATOR, CAPUCHIN, FOX, MARMOT, BOOBOOK = (
        "knock_slice_evaluator/fn",
        "vivid-capuchin/fn",
        "heavenly-fox/fn",
        "sturdy-marmot/fn",
        "ruby-boobook/fn",
    )
    HOOK = store.path_of("hook", "knock_margin_latch")
    FILES: ClassVar[Any] = {
        name: store.path_of("fn", name.partition("/")[0])
        for name in (EVALUATOR, CAPUCHIN, FOX, MARMOT, BOOBOOK)
    }
    base: Any
    fox_symbols: dict[str, dict[str, Any]]
    tree: dict[Path, str]

    def plan(self, *ops):
        return write.plan(
            list(ops), self.base, write.model_resolver(self.base), root=self.base.root
        )

    def change(self, *ops):
        change = write.Change(self.base, write.model_resolver(self.base), root=self.base.root)
        for number, op in enumerate(ops, 1):
            change.run(op, number)
        return change

    def refused(self, *ops, code=3):
        with self.assertRaises(KbError) as caught:
            self.change(*ops)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)

    def test_a_merge_of_a_homologous_meaning_gives_the_files_of_the_tree(self):
        eval_home = self.base.symbols[SymbolKey("7mfk", "fn", 0x4A238)]
        evidence = {
            "kind": "function-match",
            "supports": "homology",
            "at": "jk00c:0004b27c",
            "to": "7mfk:0004a238",
            "count": 1,
            "value": "mnemonic",
        }
        found = found_search(eval_home, "jk00c", "function-match", 0x4B27C, evidence)
        with (
            mock.patch.object(match, "search", return_value=found),
            mock.patch.object(match, "verify", return_value=None),
        ):
            change, texts, result = self.plan(merge(self.EVALUATOR, self.CAPUCHIN))
        self.assertEqual(
            {
                self.FILES[self.EVALUATOR]: store.render(
                    "fn",
                    {
                        "symbol": [
                            {"layout": "7mfk", "address": "0004a238", "evidence": [SPEC]},
                            {
                                "layout": "jk00c",
                                "address": "0004b27c",
                                "former": ["vivid-capuchin/fn/jk00c-0004b27c"],
                                "evidence": [{"kind": "l0", "at": "jk00c:0004b27c"}, evidence],
                            },
                        ]
                    },
                ),
                self.FILES[self.CAPUCHIN]: None,
                self.HOOK: self.tree[self.HOOK],
            },
            texts,
        )
        symbol = result.symbols[SymbolKey("jk00c", "fn", 0x4B27C)]
        self.assertEqual(symbol.meaning.key, self.EVALUATOR)
        self.assertEqual(symbol.former, ("vivid-capuchin",))
        eval_meaning = self.base.meaning_of(SymbolKey("7mfk", "fn", 0x4A238))
        assert eval_meaning is not None
        self.assertEqual(sorted(symbol.meaning.symbols), sorted({*eval_meaning.symbols, "jk00c"}))
        self.assertEqual(
            change.lines,
            [
                (
                    f"merge {self.CAPUCHIN} into {self.EVALUATOR}: "
                    "jk00c:0004b27c function-match at "
                    "jk00c:0004b27c to 7mfk:0004a238 count 1 value mnemonic; 1 reference rewritten"
                )
            ],
        )
        self.assertIn("--- a/kb/fn/vivid-capuchin.toml\n+++ /dev/null\n", change.diff(texts))

    def test_a_merge_joins_the_files_of_one_meaning(self):
        meaning = self.base.meaning_of(SymbolKey("1me3b", "fn", 0x72920))
        assert meaning is not None
        self.assertEqual(meaning.key, self.MARMOT)
        change, texts, result = self.plan(merge(self.FOX, self.MARMOT))
        path = self.FILES[self.FOX]
        self.assertEqual(sorted(texts), [path, self.FILES[self.MARMOT]])
        self.assertIsNone(texts[self.FILES[self.MARMOT]])
        symbols = {item["layout"]: item for item in tomllib.loads(texts[path])["symbol"]}
        entry = symbols.pop("1me3b")
        self.assertEqual(
            symbols,
            {layout: item for layout, item in self.fox_symbols.items() if layout != "1me3b"},
        )
        self.assertEqual(
            (entry["name"], entry["note"], entry["former"]),
            ("heavenly-fox", "probe", ["sturdy-marmot/fn/1me3b-00072920"]),
        )
        self.assertEqual(entry["evidence"], self.fox_symbols["1me3b"]["evidence"])
        self.assertEqual(result.meaning_of(SymbolKey("1me3b", "fn", 0x72920)).key, self.FOX)
        self.assertNotIn(
            "the files hold one meaning; merge them", {key[2] for key in write._issues(result)}
        )
        self.assertEqual(
            change.lines,
            [
                (
                    f"merge {self.MARMOT} into {self.FOX}: kb/fn/sturdy-marmot.toml joins "
                    "kb/fn/heavenly-fox.toml"
                )
            ],
        )

    def test_a_merge_rewrites_the_references_to_the_other_name(self):
        texts = self.change(merge(self.MARMOT, self.FOX)).texts()
        self.assertIsNone(texts[self.FILES[self.FOX]])
        document = tomllib.loads(texts[self.FILES[self.MARMOT]])
        symbols = {item["layout"]: item for item in document["symbol"]}
        entry = symbols.pop("1me3b")
        self.assertEqual(
            symbols,
            {layout: item for layout, item in self.fox_symbols.items() if layout != "1me3b"},
        )
        self.assertEqual(
            (entry["name"], entry["former"]), ("sturdy-marmot", ["heavenly-fox/fn/1me3b-00072920"])
        )
        links = tomllib.loads(texts[self.HOOK])["link"]
        self.assertIn(self.MARMOT, [item["to"] for item in links])
        self.assertNotIn(self.FOX, [item["to"] for item in links])

    def test_merges_refuse_what_the_model_contradicts(self):
        eval_home = self.base.symbols[SymbolKey("7mfk", "fn", 0x4A238)]
        empty = found_search(eval_home, "1nd")
        self.assertIn(
            f"{self.EVALUATOR} has {self.EVALUATOR}/7mfk-0004a238 on 7mfk",
            self.refused(merge(self.EVALUATOR, SELECTOR)),
        )
        with mock.patch.object(match, "search", return_value=empty):
            self.assertIn(
                "the masked-match search from 7mfk:0004a238 finds no candidate on 1nd, "
                "not 1nd:0006ea18; state the evidence",
                self.refused(merge(self.EVALUATOR, "ruby-boobook/fn")),
            )
        capuchin_found = found_search(eval_home, "jk00c", address=0x4B27C)
        with mock.patch.object(match, "search", return_value=capuchin_found):
            self.assertIn(
                f"op 2: {self.CAPUCHIN} joins {self.EVALUATOR} earlier in this change",
                self.refused(
                    merge(self.EVALUATOR, self.CAPUCHIN), merge(self.EVALUATOR, self.CAPUCHIN)
                ),
            )
        self.assertIn(
            f"{self.EVALUATOR} has a semantic name and {self.CAPUCHIN} a generated one",
            self.refused(merge(self.CAPUCHIN, self.EVALUATOR), code=2),
        )
        self.assertIn(
            "is a fn meaning and throttle_runtime/ram a ram one",
            self.refused(merge(self.EVALUATOR, THROTTLE), code=2),
        )
        self.assertIn("name one meaning", self.refused(merge(self.CAPUCHIN, self.CAPUCHIN), code=2))
        self.assertIn(
            "join without evidence",
            self.refused(merge(self.FOX, self.MARMOT, evidence=[SPEC]), code=2),
        )

    def test_a_rename_waits_for_the_merge_of_the_files_of_its_meaning(self):
        paths = ", ".join(self.FILES[name].as_posix() for name in (self.FOX, self.MARMOT))
        self.assertIn(
            f"{self.MARMOT} has 2 files, {paths}; `kb merge` joins them first",
            self.refused(rename(self.MARMOT, "probe_routine")),
        )


@pytest.fixture
def pending_binding_model(tmp_path, monkeypatch):
    hashes = writer_sources.write_sources(tmp_path)
    path = store.path_of("ram", "alpha_n_flow")
    document = store.load(tmp_path, path)
    document.update(unit="ratio", scale="x/128", to_raw="x*128", scale_level="candidate")
    scale_evidence = {**SPEC, "supports": "scale"}
    document["symbol"][0]["evidence"].append(scale_evidence)
    text = store.render("ram", document)
    (tmp_path / path).write_text(text, encoding="utf-8")
    hashes[str(path)] = writer_sources.sha(text.encode())
    domain = "# Controlled naming dictionary for writer contracts.\n"
    (tmp_path / names.DOMAIN).write_text(domain, encoding="utf-8")
    hashes[str(names.DOMAIN)] = writer_sources.sha(domain.encode())
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    return kb_compile.build(tmp_path), hashes


class TestPendingBindings:
    LOCATION = "jk78c:ffff0ff2"
    KEY = SymbolKey("jk78c", "ram", 0xFFFF0FF2)
    OVERRIDE: ClassVar[Any] = {
        "unit": "raw",
        "scale": "x",
        "to_raw": "x",
        "scale_level": "candidate",
    }

    def operations(self):
        return [
            bind(
                FLOW,
                self.LOCATION,
                level="candidate",
                evidence=[SPEC, {**SPEC, "supports": "scale"}],
            ),
            assign(FLOW, self.OVERRIDE, layout="jk78c"),
        ]

    @pytest.mark.parametrize(
        "reference",
        [
            "alpha_n_flow/ram/jk78c",
            "alpha_n_flow/jk78c",
            "alpha_n_flow/ram/jk78c-ffff0ff2",
            "jk78c:ffff0ff2",
            "ffff0ff2",
            "stale-prefix/ram/jk78c-ffff0ff2",
        ],
    )
    def test_existing_meaning_resolves_and_sets_its_pending_symbol(
        self, pending_binding_model, reference
    ):
        base, _ = pending_binding_model
        before = convert.dump(base)
        source = base.meaning_of(SymbolKey("7mfk", "ram", FLOW_HOME))
        change = write.Change(base, write.model_resolver(base), root=base.root)
        change.run(self.operations()[0])
        for name in (FLOW, "alpha_n_flow"):
            assert change.resolve(name) == (source, None)
        meaning, symbol = change.resolve(reference)
        assert (
            meaning is source
            and symbol is not None
            and symbol.key == self.KEY
            and symbol.meaning is source
        )
        change.run(assign(reference, self.OVERRIDE))
        current = change.resolve(reference)[1]
        assert current is not None
        assert all(current.value(key) == value for key, value in self.OVERRIDE.items())
        assert convert.dump(base) == before
        assert self.KEY not in base.symbols and "jk78c" not in source.symbols

    def test_layout_assignment_preserves_the_source_scale(self, pending_binding_model):
        base, _ = pending_binding_model
        before = convert.dump(base)
        _, texts, result = write.plan(
            self.operations(), base, write.model_resolver(base), root=base.root
        )
        source = result.meaning_of(self.KEY)
        assert source is not None
        assert source.props["scale"] == "x/128"
        assert source.symbols["7mfk"].value("scale") == "x/128"
        assert source.symbols["jk78c"].value("scale") == "x"
        assert source.symbols["jk78c"].value("scale_level") == "candidate"
        flow_text = texts[store.path_of("ram", "alpha_n_flow")]
        assert flow_text is not None
        document = tomllib.loads(flow_text)
        assert document["scale"] == "x/128"
        assert next(s for s in document["symbol"] if s["layout"] == "jk78c")["scale"] == "x"
        assert convert.dump(base) == before

    def test_generated_binding_names_resolve_within_the_batch(self, pending_binding_model):
        base, _ = pending_binding_model
        change = write.Change(base, write.model_resolver(base), root=base.root)
        change.run(bind(TABLE, "jk78c:00030004", evidence=[SPEC]))
        _, document = change.document(change.resolve(TABLE)[0])
        name = next(s["name"] for s in document["symbol"] if s["layout"] == "jk78c")
        for ref in (
            name,
            f"{name}/tbl",
            f"{name}/tbl/jk78c-00030004",
            "astute-toad/tbl/jk78c-00030004",
            f"{name}/tbl/jk78c-00030005",
        ):
            resolved_meaning, resolved_sym = change.resolve(ref)
            assert resolved_meaning.key == TABLE
            assert resolved_sym is not None
            assert resolved_sym.key == SymbolKey("jk78c", "tbl", 0x30004)
        change.run(assign(f"{name}/tbl", {"note": "Target-only qualification."}))
        assert "note" not in document
        assert "note" not in next(s for s in document["symbol"] if s["layout"] == "7mfk")
        qualified = change.resolve("jk78c:00030004")[1]
        assert qualified is not None
        assert qualified.props["note"] == "Target-only qualification."

    @pytest.mark.parametrize(
        "duplicate",
        [
            bind(FLOW, "jk78c:ffff0ff2", evidence=[SPEC]),
            bind(FLOW, "jk78c:ffff0ff4", evidence=[SPEC]),
            bind(INHIBIT, "jk78c:ffff0ff2", evidence=[SPEC]),
            new("ram", "jk78c:ffff0ff2", name="probe_duplicate", evidence=[SPEC]),
        ],
    )
    def test_pending_bindings_refuse_duplicate_layouts_and_locations(
        self, pending_binding_model, duplicate
    ):
        base, _ = pending_binding_model
        before = convert.dump(base)
        change = write.Change(base, write.model_resolver(base), root=base.root)
        change.run(self.operations()[0])
        with pytest.raises(KbError) as caught:
            change.run(duplicate, 2)
        assert caught.value.code == 3 and "op 2" in str(caught.value)
        assert convert.dump(base) == before

    def test_a_pending_binding_can_supply_the_next_search_source(self, pending_binding_model):
        base, _ = pending_binding_model
        change = write.Change(base, write.model_resolver(base), root=base.root)
        change.run(self.operations()[0])
        with mock.patch.object(change, "_found", return_value=[SPEC]) as found:
            change.run(bind(FLOW, "jk00d:ffff0ff4", **{"from": "jk78c"}))
        assert found.call_args.args[0].key == self.KEY
        assert found.call_args.args[1] == SymbolKey("jk00d", "ram", 0xFFFF0FF4)

    def test_dry_run_and_apply_have_identical_output(self, pending_binding_model):
        base, hashes = pending_binding_model
        before = convert.dump(base)
        operations = [bind(TABLE, "jk78c:00030004", evidence=[SPEC]), *self.operations()]
        with (
            mock.patch.object(write.graph, "fresh", return_value=contextlib.nullcontext()),
            mock.patch.object(
                write,
                "graph_resolver",
                side_effect=lambda _, model, *args: write.model_resolver(model),
            ),
            mock.patch.object(write.graph, "sync_held") as synced,
        ):
            change, planned_texts = write.apply(operations, root=base.root, dry_run=True)
            synced.assert_not_called()
            assert writer_sources.unchanged(base.root, hashes)
            diff = change.diff(planned_texts)
            assert '+layout = "jk78c"' in diff and '+scale = "x"' in diff
            _, applied = write.apply(operations, root=base.root)
            assert applied == planned_texts
            for path, text in planned_texts.items():
                assert (base.root / path).read_text(encoding="utf-8") == text
            synced.assert_called_once()
        assert convert.dump(base) == before

    def test_a_later_failure_writes_no_files_or_graph(self, pending_binding_model):
        base, hashes = pending_binding_model
        before = convert.dump(base)
        operations = [*self.operations(), assign(self.LOCATION, {"not_a_key": 1})]
        with (
            mock.patch.object(write.graph, "fresh", return_value=contextlib.nullcontext()),
            mock.patch.object(
                write,
                "graph_resolver",
                side_effect=lambda _, model, *args: write.model_resolver(model),
            ),
            mock.patch.object(write.store, "write") as written,
            mock.patch.object(write.graph, "sync_held") as synced,
        ):
            with pytest.raises(KbError) as caught:
                write.apply(operations, root=base.root)
            assert caught.value.code == 2 and "op 3" in str(caught.value)
            written.assert_not_called()
            synced.assert_not_called()
        assert writer_sources.unchanged(base.root, hashes)
        assert convert.dump(base) == before


if __name__ == "__main__":
    unittest.main()
