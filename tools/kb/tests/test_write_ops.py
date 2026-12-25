import contextlib
import copy
import csv
import io
import tomllib
import unittest
from typing import Any, cast
from unittest import mock

import pytest
from kb.adapters import files as file_adapter
from kb.model import Meaning, SymbolKey
from kb.repo import KbError

from kb import (
    adapters,
    checks,
    ledger_projection,
    match,
    repo,
    store,
    targets,
    write,
)
from kb import compile as kb_compile
from tools.kb.tests import writer_sources
from tools.kb.tests.write_test_support import (
    BASE_WORD_HOME,
    FLOW,
    INHIBIT,
    INHIBIT_HOME,
    SELECTOR,
    SELECTOR_FILE,
    SPEC,
    TABLE,
    TABLE_EVIDENCE,
    TABLE_HOME,
    THROTTLE,
    THROTTLE_HOME,
    THROTTLE_JK78C,
    assign,
    found_search,
    isolated_feature_model,  # noqa: F401
    isolated_model,  # noqa: F401
    link,
    move,
    rename,
    source_order,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("reuse_kb_source_parses", "source_order")


class _SetBase(unittest.TestCase):
    """Shared helpers for `set` tests."""

    PROBE = "probe_feature/feature"
    PROBE_FILE = store.path_of("feature", "probe_feature")
    INHIBIT_FILE = store.path_of("ram", "fuel_inhibit")
    INHIBIT_JK00C = "fuel_inhibit/ram/jk00c-ffff251f"
    base: Any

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

    def target(self, texts):
        [target] = tomllib.loads(texts[self.PROBE_FILE])["target"]
        return target


class SetTest(_SetBase):
    """Isolated `set` tests over controlled native sources."""

    def test_set_refuses_a_code_bit_without_its_own_evidence(self):
        with self.assertRaises(KbError) as caught:
            write.plan(
                [assign(INHIBIT, {"bit": [{"bit": 2, "name": "active", "level": "code"}]})],
                self.base,
                write.model_resolver(self.base),
                root=self.base.root,
            )
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("bit active: the bit level code lacks grounding", str(caught.exception))

    def test_tables_join_and_an_unset_key_leaves_no_empty_table(self):
        texts = self.change(
            assign(self.PROBE, {"basis": {"notes": "x", "maps": "native"}}, layout="jk00c")
        ).texts()
        self.assertEqual(
            self.target(texts)["basis"], {"maps": "native", "timing": "stock", "notes": "x"}
        )
        change = self.change(
            assign(self.PROBE, {"basis": {"notes": "x"}}, ["basis"], layout="jk00c")
        )
        self.assertEqual(self.target(change.texts())["basis"], {"notes": "x"})
        self.assertEqual(change.lines, [f"set {self.PROBE} on jk00c: basis.notes; unset basis"])
        texts = self.change(
            assign(self.PROBE, unset=["basis.maps", "basis.timing"], layout="jk00c")
        ).texts()
        self.assertNotIn("basis", self.target(texts))

    def test_a_feature_takes_every_key_besides_its_targets(self):
        profiles = [{"name": "probe", "id": 6, "page_count": 11}]
        change = self.change(assign(self.PROBE, {"profiles": profiles, "pphi_hz": 20000000}))
        document = tomllib.loads(change.texts()[self.PROBE_FILE])
        self.assertEqual(
            (document["profiles"], document["pphi_hz"], len(document["target"])),
            (profiles, 20000000, 1),
        )
        self.assertEqual(change.lines, [f"set {self.PROBE}: pphi_hz, profiles"])
        self.assertIn(
            f"set writes no target of {self.PROBE}; it writes every key besides target",
            self.refused(assign(self.PROBE, {"target": []}), code=2),
        )

    def test_explicit_status_creates_a_target_and_later_operations_update_it(self):
        ops = [
            assign(self.PROBE, {"status": "planned", "basis": {"maps": "stock"}}, layout="jk00d"),
            assign(self.PROBE, {"note": "Reviewed layout"}, layout="jk00d"),
        ]
        _, texts, result = write.plan(
            ops, self.base, write.model_resolver(self.base), root=self.base.root
        )
        probe_text = texts[self.PROBE_FILE]
        assert probe_text is not None
        existing, added = tomllib.loads(probe_text)["target"]
        self.assertEqual(
            existing,
            {"layout": "jk00c", "status": "planned", "basis": {"maps": "stock", "timing": "stock"}},
        )
        self.assertEqual(
            added,
            {
                "layout": "jk00d",
                "status": "planned",
                "note": "Reviewed layout",
                "basis": {"maps": "stock"},
            },
        )
        self.assertEqual(result.targets[("probe_feature", "jk00d")].status, "planned")
        self.assertNotIn(("probe_feature", "jk00d"), self.base.targets)

    def test_set_refuses_keys_and_values_outside_its_schema(self):
        cases = [
            (assign(INHIBIT, {"symbol": []}), 2, f"set writes no symbol of {INHIBIT}"),
            (
                assign(INHIBIT, {"address": "ffff2520"}, layout="jk00c"),
                2,
                f"set writes no address of {self.INHIBIT_JK00C}",
            ),
            (
                assign(self.PROBE, unset=["layout"], layout="jk00c"),
                2,
                f"set writes no layout of {self.PROBE} on jk00c",
            ),
            (assign(INHIBIT, unset=["to_raw"]), 3, f"{INHIBIT} has no to_raw"),
            (assign(INHIBIT, {"title": "x"}, ["title"]), 2, "set writes and unsets title"),
            (assign(INHIBIT), 2, "set needs keys or unset"),
            (
                assign(
                    INHIBIT,
                    {"bit": [{"bit": 2, "evidence": [{"kind": "rom-bytes", "at": "7mfk:0"}]}]},
                ),
                2,
                "rom-bytes evidence needs value",
            ),
            (assign(INHIBIT, {"bit": [{"bit": 2, "mask": 4}]}), 2, "bit takes no mask"),
            (assign(INHIBIT, {"bit": {"bit": 2}}), 2, "bit is an array of tables"),
            (assign(INHIBIT, {"level": "sure"}), 2, "level 'sure'; the levels are"),
            (assign("nothing/feature", {"title": "x"}), 5, "no designed entity nothing/feature"),
            (
                assign(self.PROBE, {"note": "x"}, layout="jk00d"),
                5,
                f"{self.PROBE} has no target on jk00d",
            ),
            (
                assign(self.PROBE, {"status": "ready"}, layout="jk00d"),
                2,
                "target status 'ready'; the statuses are",
            ),
            (
                assign(self.PROBE, {"status": "planned"}, layout="unknown"),
                5,
                "unknown layout 'unknown'",
            ),
            (
                assign(self.PROBE, {"status": "planned", "layout": "jk00c"}, layout="jk00d"),
                2,
                f"set writes no layout of {self.PROBE} on jk00d",
            ),
            (assign(INHIBIT, {"note": "x"}, layout="1nd"), 5, f"{INHIBIT} has no symbol on 1nd"),
            (
                assign("jk00c:ffff251f", {"note": "x"}, layout="jk00d"),
                2,
                f"{self.INHIBIT_JK00C} lies on jk00c, not on jk00d",
            ),
        ]
        for op, code, message in cases:
            with self.subTest(op=op):
                self.assertIn(message, self.refused(op, code=code))

    def test_set_refuses_a_quoted_key_and_names_the_nested_key_it_spells(self):
        cases = [
            (
                assign(self.PROBE, {"basis.timing": "native"}, layout="jk00c"),
                (
                    f'set writes no "basis.timing" of {self.PROBE} on jk00c; '
                    "a key is bare, and the nested key basis.timing names a key of a table"
                ),
            ),
            (
                assign(self.PROBE, {"basis": {"maps.x": "native"}}, layout="jk00c"),
                (
                    f'set writes no "maps.x" of {self.PROBE} on jk00c; '
                    "a key is bare, and the nested key basis.maps.x names a key of a table"
                ),
            ),
            (
                assign(INHIBIT, {"channel.key": "x"}),
                (
                    f'set writes no "channel.key" of {INHIBIT}; a key is bare, and the nested key '
                    "channel.key names a key of a table"
                ),
            ),
            (
                assign(self.PROBE, {"basis": {"two words": "x"}}, layout="jk00c"),
                f'set writes no "two words" of {self.PROBE} on jk00c; a key is bare',
            ),
        ]
        for op, message in cases:
            with self.subTest(op=op):
                self.assertEqual(self.refused(op, code=2), f"op 1: {message}")

    def test_a_target_takes_the_keys_of_every_target_and_those_its_feature_states(self):
        change = self.change(
            assign("can_telemetry/feature", {"mailbox_index": 26}, layout="jk00c"),
            assign(self.PROBE, {"note": "x", "basis": {"notes": "y"}}, layout="jk00c"),
        )
        self.assertEqual(
            change.lines,
            [
                "set can_telemetry/feature on jk00c: mailbox_index",
                f"set {self.PROBE} on jk00c: basis.notes, note",
            ],
        )
        message = self.refused(assign(self.PROBE, {"mailbox_index": 26}, layout="jk00c"), code=2)
        self.assertEqual(
            message,
            f"op 1: set writes no mailbox_index of {self.PROBE} on "
            "jk00c; it writes status, note, basis, requires, unsupported; a new target "
            "key needs a declared key schema of the feature",
        )
        message = self.refused(
            assign("can_telemetry/feature", {"mailbox_indx": 26}, layout="jk00c"), code=2
        )
        self.assertIn("it writes status, note, basis, requires, ", message)
        self.assertIn("mailbox_index", message)
        self.assertTrue(
            message.endswith("a new target key needs a declared key schema of the feature")
        )

    def test_assignments_are_toml_values_or_strings(self):
        self.assertEqual(
            write.parse_assignments(
                [
                    "level=code",
                    'bit=[{bit = 7, name = "main"}]',
                    "basis.maps=a b",
                    "count=3",
                    "note=",
                ]
            ),
            (
                {
                    "level": "code",
                    "bit": [{"bit": 7, "name": "main"}],
                    "basis": {"maps": "a b"},
                    "count": 3,
                },
                ["note"],
            ),
        )
        for texts in (["level"], ["=x"], ["a..b=1"], ["a=1", "a.b=2"], ["a=1", "a=2"]):
            with self.subTest(texts=texts), self.assertRaises(KbError) as caught:
                write.parse_assignments(texts)
            self.assertEqual(caught.exception.code, 2)

    def test_set_writes_the_bits_of_a_meaning_and_the_override_of_a_symbol(self):
        change, texts, result = write.plan(
            [
                assign(INHIBIT, {"bit": [{"bit": 2, "name": "active", "level": "pattern"}]}),
                assign(
                    INHIBIT,
                    {"bit": [{"bit": 6, "name": "active"}], "note": "probe"},
                    layout="jk00c",
                ),
            ],
            self.base,
            write.model_resolver(self.base),
            root=self.base.root,
        )
        inhibit_text = texts[self.INHIBIT_FILE]
        assert inhibit_text is not None
        document = tomllib.loads(inhibit_text)
        self.assertEqual(document["bit"], [{"bit": 2, "name": "active", "level": "pattern"}])
        entry = next(entry for entry in document["symbol"] if entry["layout"] == "jk00c")
        self.assertEqual((entry["bit"], entry["note"]), ([{"bit": 6, "name": "active"}], "probe"))
        overlay = {**self.base.overlay, **texts}
        self.assertEqual(
            [
                targets.bit(INHIBIT, layout, "active", root=self.base.root, overlay=overlay)
                for layout in ("7mfk", "jk00c")
            ],
            [2, 6],
        )
        symbol = result.symbols[SymbolKey("jk00c", "ram", 0xFFFF251F)]
        self.assertEqual(symbol.value("bit"), [{"bit": 6, "name": "active"}])
        self.assertEqual(
            change.lines, [f"set {INHIBIT}: bit", f"set {self.INHIBIT_JK00C}: bit, note"]
        )


class _LinkBase(unittest.TestCase):
    """Shared helpers for `link` and `unlink` tests."""

    RPM, RPM_HOME, RPM_FILE = "rpm/ram", 0xFFFF11BC, store.path_of("ram", "rpm")
    MACHINE, BUILDER = "rev_fuel_cut_state_machine/fn", "idle_opening_area_builder/fn"
    KERNEL, KERNEL_1ND = "uptight-tiger/fn", "cryptic-heron/fn"
    ALTERNATE, AXIS = "fuel_compensation_alternate/tbl", "fascinating-hog/axis"
    ACCESSOR = "asparagus-scallop/fn"
    base: Any
    held: dict[str, Any]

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

    def links(self, texts, to):
        return [item for item in tomllib.loads(texts[self.RPM_FILE])["link"] if item["to"] == to]


class LinkTest(_LinkBase):
    """Isolated `link` and `unlink` tests over controlled native sources."""

    def test_link_refuses_reliance_on_a_missing_contract(self):
        with self.assertRaises(KbError) as caught:
            self.plan(
                link(
                    SELECTOR,
                    "depends",
                    THROTTLE,
                    keys={"role": "input", "relies": "contract"},
                    evidence=[SPEC],
                )
            )
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("which declares no contract_level", str(caught.exception))

    def test_link_joins_the_keys_and_the_evidence_of_the_held_link(self):
        change, texts, _ = self.plan(
            link(self.RPM, "reader", self.MACHINE, cmd="set-link", keys={"layouts": ["1nd"]}),
            link(self.RPM, "reader", self.MACHINE, keys={"layouts": ["1me3b"]}, evidence=[SPEC]),
        )
        [held] = [item for item in self.held["link"] if item["to"] == self.MACHINE]
        self.assertEqual(
            self.links(texts, self.MACHINE),
            [{**held, "layouts": ["1nd", "1me3b"], "evidence": [*held["evidence"], SPEC]}],
        )
        self.assertEqual(
            change.lines,
            [
                f"set-link {self.RPM} reader {self.MACHINE}",
                f"link {self.RPM} reader {self.MACHINE}: spec path tools/kb/SPEC.md",
            ],
        )

    def test_link_does_not_restrict_a_held_link_without_layouts(self):
        # The held link claims every layout where both ends have symbols.
        self.assertIn(
            f"op 1: the reader link of {self.RPM} to {self.MACHINE} has no layouts",
            self.refused(link(self.RPM, "reader", self.MACHINE, keys={"layouts": ["1nd"]})),
        )

    def test_a_link_names_its_target_by_any_of_its_names(self):
        _, texts, result = self.plan(link(self.RPM, "reader", self.KERNEL, evidence=[SPEC]))
        self.assertEqual(
            self.links(texts, self.KERNEL_1ND),
            [{"type": "reader", "to": self.KERNEL_1ND, "evidence": [SPEC]}],
        )
        rpm = result.meaning_of(SymbolKey("7mfk", "ram", self.RPM_HOME))
        self.assertIn(self.KERNEL, [item.to.key for item in rpm.links if item.type == "reader"])
        texts = self.change(link(self.RPM, "reader", self.KERNEL, cmd="unlink")).texts()
        self.assertEqual(self.links(texts, self.KERNEL_1ND), [])

    def test_unlink_removes_the_link_that_its_keys_choose(self):
        change, texts, result = self.plan(link(self.RPM, "reader", self.MACHINE, cmd="unlink"))
        self.assertEqual(self.links(texts, self.MACHINE), [])
        rpm = result.meaning_of(SymbolKey("7mfk", "ram", self.RPM_HOME))
        self.assertNotIn(self.MACHINE, [item.to.key for item in rpm.links])
        self.assertEqual(change.lines, [f"unlink {self.RPM} reader {self.MACHINE}"])
        axis = link(self.ALTERNATE, "axis", self.AXIS, keys={"slot": "y"})
        change, texts, _ = self.plan(axis, {**axis, "cmd": "unlink"})
        self.assertEqual(texts, {})
        self.assertEqual(
            change.lines,
            [
                f"link {self.ALTERNATE} axis {self.AXIS}: no evidence",
                f"unlink {self.ALTERNATE} axis {self.AXIS}",
            ],
        )
        self.assertIn(
            f"op 2: {self.ALTERNATE} has 2 axis links to {self.AXIS} (slot = 'x'; "
            "slot = 'y'); slot or offset chooses one",
            self.refused(axis, {**axis, "cmd": "unlink", "keys": {}}, code=4),
        )

    def test_unlink_withdraws_converted_dependency_tokens_at_both_claiming_ends(self):
        self.assertNotEqual(self.base.root, repo.ROOT)
        before = ledger_projection.render(self.base)
        _, _, result = self.plan(
            link(self.RPM, "reader", self.BUILDER, cmd="unlink"),
            link(self.RPM, "writer", "coherent_snapshot/fn", cmd="unlink"),
        )
        after = ledger_projection.render(result)
        builder, _ = write.model_resolver(self.base)(self.BUILDER)
        for registry, address, token in (
            ("funcs", builder.symbols["7mfk"].address, "indexed_by:ffff11bc@structural"),
            ("vars", self.RPM_HOME, "writes:00020dfe@structural"),
            ("funcs", 0x20DFE, "writes:ffff11bc@structural"),
        ):
            path = f"defs/registries/JK08A.{registry}.csv"
            old = {row["addr"]: row for row in csv.DictReader(io.StringIO(before[path]))}
            new_rows = {row["addr"]: row for row in csv.DictReader(io.StringIO(after[path]))}
            key = f"{address:08x}"
            with self.subTest(registry=registry, address=key):
                self.assertIn(token, old[key]["evidence"])
                self.assertNotIn(token, new_rows[key]["evidence"])

    def test_links_refuse_what_the_schema_or_the_files_contradict(self):
        machine = link(self.RPM, "reader", self.MACHINE)
        cases = [
            (machine, 3, f"{self.RPM} has this reader link to {self.MACHINE}"),
            (
                link(self.ALTERNATE, "reader", self.ACCESSOR, keys={"role": "consumer"}),
                3,
                (
                    f"the reader link of {self.ALTERNATE} to {self.ACCESSOR} "
                    "holds role = 'accessor'; `kb unlink` removes it"
                ),
            ),
            (
                link(self.RPM, "axis", self.AXIS),
                2,
                "the axis type joins tbl to axis, not ram to axis",
            ),
            (link(self.RPM, "depends", THROTTLE), 2, "a depends link states its role"),
            (link(self.RPM, "reader", self.RPM), 2, "a link joins two meanings"),
            (link(self.RPM, "calls", self.MACHINE), 2, "link type 'calls'; the types are"),
            (
                {**machine, "keys": {"relies": ["contract"]}},
                2,
                "relies ['contract']; the values are",
            ),
            ({**machine, "keys": {"via": "x"}}, 2, "via is an array"),
            ({**machine, "keys": {"title": "x"}}, 2, "a link takes no title here"),
            ({**machine, "keys": {"layouts": ["k9"]}}, 5, "unknown layout 'k9'"),
            (
                link(self.RPM, "reader", self.ACCESSOR, cmd="unlink"),
                5,
                f"{self.RPM} has no reader link to {self.ACCESSOR}",
            ),
            (
                {**machine, "cmd": "unlink", "keys": {"role": "consumer"}},
                2,
                "a link takes no role here; the keys are slot, offset",
            ),
        ]
        for op, code, message in cases:
            with self.subTest(op=op):
                self.assertIn(message, self.refused(op, code=code))

    def test_link_extends_the_converted_file_without_losing_its_facts(self):
        held = store.load(self.base.root, SELECTOR_FILE, self.base.overlay)
        held.pop("level", None)
        base = kb_compile.build(
            self.base.root,
            {**self.base.overlay, SELECTOR_FILE: store.render("fn", held)},
            order=cast("Any", (file_adapter,)),
        )
        change, texts, result = write.plan(
            [
                link(
                    SELECTOR,
                    "depends",
                    THROTTLE,
                    keys={"role": "input", "relies": "structure"},
                    evidence=[SPEC],
                )
            ],
            base,
            write.model_resolver(base),
            root=base.root,
        )
        self.assertEqual(list(texts), [SELECTOR_FILE])
        wanted = {
            **held,
            "link": [
                *held.get("link", ()),
                {
                    "type": "depends",
                    "to": THROTTLE,
                    "relies": "structure",
                    "role": "input",
                    "evidence": [SPEC],
                },
            ],
        }
        self.assertEqual(texts[SELECTOR_FILE], store.render("fn", wanted))
        meaning = result.meaning_of(SymbolKey("7mfk", "fn", 0x6EC68))
        assert meaning is not None
        [found] = [
            item for item in meaning.links if item.type == "depends" and item.to.key == THROTTLE
        ]
        self.assertEqual(found.props.get("relies"), "structure")
        self.assertIn(SELECTOR_FILE.as_posix(), found.sources)
        self.assertEqual(
            change.lines, [f"link {SELECTOR} depends {THROTTLE}: spec path tools/kb/SPEC.md"]
        )

    def test_a_write_refuses_an_evidence_index_that_its_ledger_still_selects(self):
        state_file = store.path_of("ram", "knock_timing_state")
        _, texts, _ = self.plan(
            assign("knock_timing_state/ram", {"evidence": [SPEC]}, layout="7mfk")
        )
        updated = tomllib.loads(texts[state_file])
        self.assertEqual(updated["ledger"][0]["identity"], [0])
        broken = copy.deepcopy(updated)
        broken["ledger"][0]["identity"] = [0, 1]
        invalid = kb_compile.build(
            self.base.root,
            {**self.base.overlay, state_file: store.render("ram", broken)},
            order=cast("Any", (file_adapter,)),
        )
        issues = checks.ledgers_check(invalid)
        self.assertTrue(issues)
        self.assertIn("invalid evidence selection", issues[0].message)

    def test_unlink_can_remove_a_word_base_relation_to_its_own_group(self):
        word = self.base.symbols[SymbolKey("7mfk", "ram", BASE_WORD_HOME)]
        assert word.meaning is not None
        _, _, result = self.plan(
            link(word.meaning.key, "base", word.meaning.key, keys={"offset": 0x12}, cmd="unlink")
        )
        found = result.meaning_of(word.key)
        self.assertFalse(
            any(
                item.owner is found
                and item.to is found
                and item.type == "base"
                and item.offset == 0x12
                for item in result.links
            )
        )
        ledger_projection.render(result)


class MoveTest(unittest.TestCase):
    """Isolated `move` correcting a JK78C symbol two bytes above the match."""

    WRONG = THROTTLE_JK78C + 2
    FILE = store.path_of("ram", "throttle_runtime")
    base: Any

    def refused(self, *ops, code=3):
        change = write.Change(self.base, write.model_resolver(self.base), root=self.base.root)
        with self.assertRaises(KbError) as caught:
            for op in ops:
                change.run(op)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)

    def test_move_corrects_the_address_with_the_evidence_of_the_search(self):
        home = self.base.symbols[SymbolKey("7mfk", "ram", THROTTLE_HOME)]
        found = found_search(home, "jk78c", address=THROTTLE_JK78C)
        with (
            mock.patch.object(match, "search", return_value=found),
            mock.patch.object(match, "verify", return_value=None),
        ):
            change, texts, result = write.plan(
                [move(f"jk78c:{self.WRONG:08x}", f"jk78c:{THROTTLE_JK78C:08x}")],
                self.base,
                write.model_resolver(self.base),
                root=self.base.root,
            )
        old, new_ref = (
            f"{THROTTLE}/jk78c-{address:08x}" for address in (self.WRONG, THROTTLE_JK78C)
        )
        file_text = texts[self.FILE]
        assert file_text is not None
        entry = next(
            entry for entry in tomllib.loads(file_text)["symbol"] if entry["layout"] == "jk78c"
        )
        self.assertEqual(
            entry,
            {
                "layout": "jk78c",
                "address": f"{THROTTLE_JK78C:08x}",
                "former": [old],
                "note": f"probe of [[{new_ref}]]",
                "evidence": [TABLE_EVIDENCE],
            },
        )
        symbol = result.symbols[SymbolKey("jk78c", "ram", THROTTLE_JK78C)]
        assert symbol.meaning is not None
        self.assertEqual((symbol.meaning.key, symbol.former), (THROTTLE, ("throttle_runtime",)))
        self.assertNotIn(SymbolKey("jk78c", "ram", self.WRONG), result.symbols)
        self.assertEqual(
            change.lines,
            [
                (
                    f"move {old} to jk78c:{THROTTLE_JK78C:08x}: "
                    f"{write.summary(TABLE_EVIDENCE)}; 1 reference rewritten"
                )
            ],
        )

    def test_moves_refuse_what_the_model_contradicts(self):
        wrong = f"jk78c:{self.WRONG:08x}"
        home = self.base.symbols[SymbolKey("7mfk", "ram", THROTTLE_HOME)]
        found = found_search(home, "jk78c", address=THROTTLE_JK78C)
        cases = [
            (move(THROTTLE, f"jk78c:{THROTTLE_JK78C:08x}"), 2, f"names the meaning {THROTTLE}"),
            (
                move(wrong, "jk00c:ffff17e8"),
                2,
                "lies on jk78c, not on jk00c; a symbol moves within its layout",
            ),
            (move(wrong, wrong), 2, f"lies at {wrong}"),
            (
                move(wrong, "jk78c:ffff107b"),
                3,
                "jk78c:ffff107b is absolute_throttle/ram/jk78c-ffff107b; `kb merge`",
            ),
            (
                move(wrong, "jk78c:ffff17a8"),
                3,
                (
                    f"finds jk78c:{THROTTLE_JK78C:08x} on jk78c, "
                    "not jk78c:ffff17a8; state the evidence"
                ),
            ),
            (
                move(f"7mfk:{THROTTLE_HOME:08x}", "7mfk:ffff1797"),
                2,
                f"is the home symbol of {THROTTLE}",
            ),
            (move(wrong, f"jk78c:{THROTTLE_JK78C:08x}", level="sure"), 2, "level 'sure'"),
        ]
        with mock.patch.object(match, "search", return_value=found):
            for op, code, message in cases:
                with self.subTest(op=op):
                    self.assertIn(message, self.refused(op, code=code))


class _RenameMeaningBase(unittest.TestCase):
    """Shared helpers for `rename` tests."""

    base: Any

    def plan(self, *ops):
        return write.plan(
            list(ops), self.base, write.model_resolver(self.base), root=self.base.root
        )

    def refused(self, *ops, code=3, base=None):
        base = base or self.base
        change = write.Change(base, write.model_resolver(base), root=base.root)
        with self.assertRaises(KbError) as caught:
            for number, op in enumerate(ops, 1):
                change.run(op, number)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)


class RenameMeaningTest(_RenameMeaningBase):
    """Isolated `rename` tests over controlled native sources."""

    def test_rename_names_an_unnamed_meaning_and_keeps_its_generated_names_as_former_references(
        self,
    ):
        meaning = self.base.meaning_of(SymbolKey("7mfk", "tbl", TABLE_HOME))
        change, texts, result = self.plan(rename(TABLE, "probe_table"))
        self.assertIsNone(texts[store.path_of("tbl", "astute-toad")])
        document = tomllib.loads(texts[store.path_of("tbl", "probe_table")])
        self.assertNotIn("former", document)
        assert meaning is not None
        self.assertEqual(
            {entry["layout"]: (entry.get("name"), entry["former"]) for entry in document["symbol"]},
            {
                layout: (None, [f"{symbol.generated}/tbl/{layout}-{symbol.address:08x}"])
                for layout, symbol in meaning.symbols.items()
            },
        )
        home = result.symbols[SymbolKey("7mfk", "tbl", TABLE_HOME)]
        assert home.meaning is not None
        self.assertEqual((home.meaning.key, home.former), ("probe_table/tbl", ("astute-toad",)))
        self.assertRegex(
            change.lines[0], rf"^rename {TABLE} to probe_table/tbl; \d+ references? rewritten$"
        )

    def test_renames_refuse_the_names_that_the_model_holds(self):
        cases = [
            (rename(THROTTLE, "throttle_runtime"), 2, f"{THROTTLE} has the name throttle_runtime"),
            (rename(THROTTLE, "fuel_inhibit"), 3, f"{INHIBIT} exists"),
            (rename(THROTTLE, "Throttle"), 2, "'Throttle' is no semantic name"),
            (rename("nothing/ram", "probe_cell"), 5, "no meaning 'nothing/ram'"),
        ]
        for op, code, message in cases:
            with self.subTest(op=op):
                self.assertIn(message, self.refused(op, code=code))
        # A former name of INHIBIT and a former reference of its JK00C symbol.
        path = store.path_of("ram", "fuel_inhibit")
        document = tomllib.loads((self.base.root / path).read_text(encoding="utf-8"))
        document["former"] = ["throttle_cell"]
        entry = next(entry for entry in document["symbol"] if entry["layout"] == "jk00c")
        entry["former"] = [f"throttle_probe/ram/jk00c-{entry['address']}"]
        base = kb_compile.build(self.base.root, {path: store.render("ram", document)})
        self.assertIn(
            f"throttle_cell is a former name of {INHIBIT} in {path.as_posix()}",
            self.refused(rename(THROTTLE, "throttle_cell"), base=base),
        )
        self.assertIn(
            f"throttle_probe is a former name of {INHIBIT}/jk00c-{entry['address']} "
            f"in {path.as_posix()}",
            self.refused(rename(THROTTLE, "throttle_probe"), base=base),
        )

    def test_a_batch_renames_a_meaning_after_its_other_operations(self):
        renamed = rename(THROTTLE, "throttle_state")
        gate = (
            f"op 2: {THROTTLE} takes the name throttle_state/ram earlier in this change; a "
            "batch renames a meaning after its other operations"
        )
        self.assertIn(gate, self.refused(renamed, assign(THROTTLE, {"note": "probe"})))
        self.assertIn(
            gate,
            self.refused(renamed, link("rpm/ram", "depends", THROTTLE, keys={"role": "input"})),
        )
        _, texts, _ = self.plan(assign(THROTTLE, {"note": "probe"}), renamed)
        self.assertEqual(
            tomllib.loads(texts[store.path_of("ram", "throttle_state")])["note"], "probe"
        )

    def test_rename_of_a_converted_curated_function_projects_its_name_and_reserves_the_former(self):
        before = ledger_projection.render(self.base)["tools/ghidra/symbols/7mfk.csv"]
        _, _, result = self.plan(rename("knock_function/fn", "probe_selector"))
        after = ledger_projection.render(result)["tools/ghidra/symbols/7mfk.csv"]
        self.assertEqual(
            after,
            before.replace("000493e8,knock_function,", "000493e8,probe_selector,"),
        )
        meaning = result.meaning_of(SymbolKey("7mfk", "fn", 0x493E8))
        self.assertEqual(meaning.key, "probe_selector/fn")
        self.assertIn("knock_function", [name for name, _, _ in meaning.other_names])

    def test_rename_preserves_a_word_base_relation_to_its_own_group(self):
        word = self.base.symbols[SymbolKey("7mfk", "ram", BASE_WORD_HOME)]
        assert word.meaning is not None
        before = ledger_projection.render(self.base)
        _, _, result = self.plan(rename(word.meaning.key, "probe_base_word_renamed"))
        found = result.meaning_of(word.key)
        [base] = [
            item
            for item in result.links
            if item.owner is found
            and item.to is found
            and item.type == "base"
            and item.offset == 0x12
        ]
        self.assertEqual(base.offset, 0x12)
        self.assertEqual(ledger_projection.render(result), before)


@pytest.mark.slow
@pytest.mark.xdist_group("kb-full")
class RenameMeaningFullTest(_RenameMeaningBase):
    """Real-KB smoke test for `rename`."""

    @classmethod
    def setUpClass(cls):
        cls.base = write._base(repo.ROOT)

    @classmethod
    def tearDownClass(cls):
        del cls.base

    def test_rename_of_a_named_meaning_keeps_its_name_as_a_former_name(self):
        path = store.path_of("ram", "throttle_runtime")
        held = tomllib.loads((repo.ROOT / path).read_text(encoding="utf-8"))
        change, texts, result = self.plan(rename(THROTTLE, "throttle_state"))
        self.assertIsNone(texts[path])
        document = tomllib.loads(texts[store.path_of("ram", "throttle_state")])
        self.assertEqual(document["former"], ["throttle_runtime"])
        self.assertEqual(
            [entry["former"] for entry in document["symbol"]],
            [
                [f"{THROTTLE}/{entry['layout']}-{entry['address']}", *entry.get("former", ())]
                for entry in held["symbol"]
            ],
        )
        meaning = result.meaning_of(SymbolKey("7mfk", "ram", THROTTLE_HOME))
        self.assertEqual(meaning.key, "throttle_state/ram")
        self.assertIn("throttle_runtime", [name for name, _, _ in meaning.other_names])
        feature = texts[store.path_of("feature", "map_switching")]
        self.assertNotIn(THROTTLE, feature)
        self.assertIn("throttle_state/ram", feature)
        self.assertRegex(
            change.lines[0], rf"^rename {THROTTLE} to throttle_state/ram; \d+ references rewritten$"
        )


@pytest.mark.parametrize("supports", [("identity",), ("scale",), ("identity", "scale")])
def test_rename_preserves_ledger_self_claims_in_dry_run_and_apply(tmp_path, monkeypatch, supports):
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    hashes = writer_sources.write_sources(tmp_path)
    source = store.path_of("tbl", "astute-toad")
    target = store.path_of("tbl", "probe_table")
    document = store.load(tmp_path, source)
    document["link"] = [
        {
            "type": "depends",
            "to": TABLE,
            "role": "from_map",
            "layouts": ["7mfk"],
            "relies": "structure",
            "supports": claim,
        }
        for claim in supports
    ]
    document["ledger"] = [
        {
            "registry": "findings",
            "order": 43210,
            "fields": ["semantics"],
            "dependency": [
                {
                    "role": "from_map",
                    "to": TABLE,
                    "type": "depends",
                    "end": "owner",
                    "link_role": "from_map",
                    "relies": "structure",
                    "supports": claim,
                }
                for claim in supports
            ],
        }
    ]
    text = store.render("tbl", document)
    store.write(tmp_path, {source: text})
    hashes[str(source)] = writer_sources.sha(text.encode())
    base = kb_compile.build(tmp_path)
    assert write._issues(base) == {}
    before = ledger_projection.render(base)
    operations = [rename(TABLE, "probe_table")]
    with (
        mock.patch.object(write.graph, "fresh", return_value=contextlib.nullcontext()),
        mock.patch.object(
            write, "graph_resolver", side_effect=lambda _, model, *args: write.model_resolver(model)
        ),
        mock.patch.object(write.graph, "sync_held") as synced,
    ):
        _, planned_texts = write.apply(operations, root=tmp_path, dry_run=True)
        synced.assert_not_called()
        assert writer_sources.unchanged(tmp_path, hashes)
        _, applied = write.apply(operations, root=tmp_path)
        assert applied == planned_texts
        synced.assert_called_once()
    result = kb_compile.build(tmp_path)
    assert write._issues(result) == {}
    assert ledger_projection.render(result) == before
    meaning = result.meaning_of(SymbolKey("7mfk", "tbl", TABLE_HOME))
    assert meaning is not None
    assert meaning.key == "probe_table/tbl"
    assert "astute-toad" in meaning.symbols["7mfk"].former
    renamed_doc = store.load(tmp_path, target)
    for entry in renamed_doc["symbol"]:
        old = next(item for item in document["symbol"] if item["layout"] == entry["layout"])
        assert f"{old['name']}/tbl/{old['layout']}-{old['address']}" in entry["former"]
    assert {item["supports"] for item in renamed_doc["link"]} == set(supports)
    assert all(item["to"] == meaning.key for item in renamed_doc["link"])
    assert all(item["to"] == meaning.key for item in renamed_doc["ledger"][0]["dependency"])
    renamed_doc["link"] = []
    missing = kb_compile.build(tmp_path, {target: store.render("tbl", renamed_doc)})
    with pytest.raises(KbError, match="no matching link and claim"):
        ledger_projection.render(missing)


class MoveMeaningTest(unittest.TestCase):
    """Isolated `move` of a symbol into another meaning."""

    SYMBOL = f"jk78c:{THROTTLE_JK78C:08x}"
    WRONG = f"{INHIBIT}/jk78c-{THROTTLE_JK78C:08x}"
    INHIBIT_FILE = store.path_of("ram", "fuel_inhibit")
    THROTTLE_FILE = store.path_of("ram", "throttle_runtime")
    ACCESSOR = "amber-ibex/fn"
    WRAPPER_NAME = "cobalt-ferret"
    WRAPPER_JK00C = 0x22000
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

    def test_move_joins_a_symbol_with_the_meaning_whose_search_finds_it(self):
        home = self.base.symbols[SymbolKey("7mfk", "ram", THROTTLE_HOME)]
        found = found_search(home, "jk78c", address=THROTTLE_JK78C)
        with (
            mock.patch.object(match, "search", return_value=found),
            mock.patch.object(match, "verify", return_value=None),
        ):
            change, texts, result = self.plan(move(self.SYMBOL, THROTTLE))
        self.assertEqual(sorted(texts), [self.INHIBIT_FILE, self.THROTTLE_FILE])
        inhibit = tomllib.loads(texts[self.INHIBIT_FILE])
        self.assertNotIn("jk78c", [entry["layout"] for entry in inhibit["symbol"]])
        self.assertEqual(
            inhibit["note"],
            f"probe of [[{THROTTLE}/jk78c-{THROTTLE_JK78C:08x}]] and [[{THROTTLE}/jk78c]]",
        )
        entry = next(
            entry
            for entry in tomllib.loads(texts[self.THROTTLE_FILE])["symbol"]
            if entry["layout"] == "jk78c"
        )
        self.assertEqual(
            entry,
            {
                "layout": "jk78c",
                "address": f"{THROTTLE_JK78C:08x}",
                "former": [self.WRONG],
                "evidence": [TABLE_EVIDENCE],
            },
        )
        symbol = result.symbols[SymbolKey("jk78c", "ram", THROTTLE_JK78C)]
        self.assertEqual((symbol.meaning.key, symbol.former), (THROTTLE, ("fuel_inhibit",)))
        self.assertNotIn("jk78c", result.meaning_of(SymbolKey("7mfk", "ram", INHIBIT_HOME)).symbols)
        self.assertEqual(
            change.lines,
            [
                (
                    f"move {self.WRONG} to {THROTTLE}: "
                    f"{write.summary(TABLE_EVIDENCE)}; 2 references rewritten"
                )
            ],
        )

    def test_a_symbol_keeps_its_generated_name_in_an_unnamed_meaning(self):
        key = SymbolKey("jk00c", "fn", self.WRAPPER_JK00C)
        name = self.base.symbols[key].generated
        change, texts, result = self.plan(move(key.location, self.ACCESSOR, evidence=[SPEC]))
        target = tomllib.loads(texts[store.path_of("fn", self.ACCESSOR.removesuffix("/fn"))])
        self.assertEqual(target["home"], "jk78c")
        self.assertIn(
            {
                "layout": "jk00c",
                "address": f"{self.WRAPPER_JK00C:08x}",
                "name": name,
                "evidence": [SPEC],
            },
            target["symbol"],
        )
        wrapper = tomllib.loads(texts[store.path_of("fn", self.WRAPPER_NAME)])
        self.assertNotIn("jk00c", [entry["layout"] for entry in wrapper["symbol"]])
        self.assertEqual(
            (result.meaning_of(key).key, result.symbols[key].generated), (self.ACCESSOR, name)
        )
        self.assertEqual(
            change.lines,
            [
                (
                    f"move {name}/fn/jk00c-{self.WRAPPER_JK00C:08x} to "
                    f"{self.ACCESSOR}: spec path tools/kb/SPEC.md"
                )
            ],
        )

    def test_a_move_that_the_compiled_model_undoes_is_refused(self):
        change = write.Change(self.base, write.model_resolver(self.base), root=self.base.root)
        change.run(move(self.SYMBOL, THROTTLE, evidence=[SPEC]))
        [expected] = change.expected
        self.assertIn(
            f"move {self.WRONG} to {THROTTLE}: the compiled model does not join the "
            f"symbol with {THROTTLE} alone; `kb raw {self.WRONG}` shows the registry "
            "rows that state it",
            expected(self.base) or "",
        )
        throttle = self.base.meaning_of(SymbolKey("7mfk", "ram", THROTTLE_HOME))
        inhibit = self.base.meaning_of(SymbolKey("7mfk", "ram", INHIBIT_HOME))
        assert throttle is not None and inhibit is not None
        joined = {
            SymbolKey("jk78c", "ram", THROTTLE_JK78C),
            *(symbol.key for symbol in throttle.symbols.values()),
        }
        renamed_meaning = Meaning("ram", name="throttle_state", semantic=True)
        result = mock.Mock(meaning_of=lambda key: renamed_meaning if key in joined else inhibit)
        self.assertIn(
            f"the compiled model names the meanings throttle_state/ram and {INHIBIT}",
            expected(result) or "",
        )
        with mock.patch.object(write.compile, "build", return_value=self.base):
            message = self.refused(move(self.SYMBOL, THROTTLE, evidence=[SPEC]))
        self.assertIn("the change contradicts 1 of its operations; nothing is written", message)


def test_moves_into_a_meaning_refuse_what_the_model_contradicts(
    isolated_model,  # noqa: F811
    monkeypatch,
):
    base, _ = isolated_model
    monkeypatch.setattr(adapters, "ADAPTERS", (file_adapter,))
    inhibit_file = store.path_of("ram", "fuel_inhibit")
    inhibit_doc = store.load(base.root, inhibit_file)
    wrong_addr = THROTTLE_JK78C + 4
    inhibit_doc["symbol"].append(
        {"layout": "jk78c", "address": f"{wrong_addr:08x}", "evidence": [SPEC]}
    )
    inhibit_doc["note"] = f"probe of [[{INHIBIT}/jk78c-{wrong_addr:08x}]] and [[{INHIBIT}/jk78c]]"
    overrides = {
        inhibit_file: store.render("ram", inhibit_doc),
        store.path_of("ram", "single_probe"): store.render(
            "ram",
            {
                "home": "jk78c",
                "symbol": [{"layout": "jk78c", "address": "ffff3000", "evidence": [SPEC]}],
            },
        ),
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
        store.path_of("tbl", "probe_home_tbl"): store.render(
            "tbl",
            {
                "home": "jk78c",
                "symbol": [
                    {"layout": "jk78c", "address": "00031000", "evidence": [SPEC]},
                    {"layout": "1nd", "address": "00031002", "evidence": [SPEC]},
                    {"layout": "1me3b", "address": "00031004", "evidence": [SPEC]},
                ],
            },
        ),
        store.path_of("tbl", "probe_other_tbl"): store.render(
            "tbl",
            {"symbol": [{"layout": "7mfk", "address": "00032000", "evidence": [SPEC]}]},
        ),
    }
    model = kb_compile.build(base.root, overrides, order=cast("Any", (file_adapter,)))
    symbol = f"jk78c:{wrong_addr:08x}"
    wrong = f"{INHIBIT}/jk78c-{wrong_addr:08x}"
    accessor = "amber-ibex/fn"
    wrapper_name = "cobalt-ferret"
    wrapper_home = "cobalt-ferret/fn/jk78c-00021004"
    wrapper_jk00c = "jk00c:00022000"

    def refused(*ops, code=3):
        with pytest.raises(KbError) as caught:
            write.plan(list(ops), model, write.model_resolver(model), root=model.root)
        assert caught.value.code == code, str(caught.value)
        return str(caught.value)

    empty_search = match.Search(
        model.symbols[SymbolKey("jk78c", "fn", 0x21000)], "jk00c", "masked-match", {}
    )
    cases = [
        (move(symbol, INHIBIT), 2, f"{wrong} is a symbol of {INHIBIT}"),
        (
            move(symbol, THROTTLE),
            3,
            (
                f"{THROTTLE} has {THROTTLE}/jk78c-{THROTTLE_JK78C:08x} on jk78c; "
                "`kb move` corrects a wrong symbol"
            ),
        ),
        (move(symbol, SELECTOR), 2, f"{wrong} is a ram symbol and {SELECTOR} a fn meaning"),
        (
            move("jk78c:ffff3000", THROTTLE),
            3,
            (
                "single_probe/ram/jk78c-ffff3000 is the only symbol of single_probe/ram; "
                "`kb merge` joins the two meanings"
            ),
        ),
        (
            move("jk78c:00021004", "rev_fuel_cut_state_machine/fn"),
            3,
            (
                f"{wrapper_home} is the home symbol of {wrapper_name}/fn and gives its name; "
                f"`kb rename {wrapper_name}/fn <semantic-name>` names the meaning first"
            ),
        ),
        (
            move("jk78c:00031000", "probe_other_tbl/tbl"),
            3,
            (
                "the home of probe_home_tbl/tbl is jk78c; "
                "`kb set probe_home_tbl/tbl home=<layout>` states one of 1me3b, 1nd first"
            ),
        ),
        (move(symbol, FLOW, level="sure"), 2, "level 'sure'"),
    ]
    for op, code, message in cases:
        assert message in refused(op, code=code), op
    with mock.patch.object(match, "search", return_value=empty_search):
        assert f"on jk00c, not {wrapper_jk00c}; state the evidence" in refused(
            move(wrapper_jk00c, accessor)
        )
    assert f"op 2: {THROTTLE} takes the name throttle_state/ram earlier in this change" in refused(
        rename(THROTTLE, "throttle_state"), move(symbol, THROTTLE)
    )


class RenameTest(unittest.TestCase):
    def test_relocated_references_name_the_new_address(self):
        document = {
            "to": "x/ram/jk78c-ffff450c",
            "note": "[[x/ram/jk78c-ffff450c]] and [[x/ram/jk78c]]",
            "former": ["x/ram/jk78c-ffff450c"],
            "evidence": [{"kind": "l0", "to": "jk78c:ffff450c"}],
        }
        found, count = write.relocated(document, {"x/ram/jk78c-ffff450c": "x/ram/jk78c-ffff450b"})
        self.assertEqual(count, 2)
        self.assertEqual(
            found,
            {
                **document,
                "to": "x/ram/jk78c-ffff450b",
                "note": "[[x/ram/jk78c-ffff450b]] and [[x/ram/jk78c]]",
            },
        )

    def test_references_and_citations_to_the_other_names_name_the_target(self):
        document = {
            "to": "gentle-otter/fn",
            "via": ["gentle-otter/fn/jk00c"],
            "note": "[[gentle-otter/fn]], [[gentle-otter]], and [[gentle-otter/ram]]",
            "former": ["gentle-otter/fn/jk00c-00040000"],
            "name": "gentle-otter",
            "evidence": [{"kind": "l0", "to": "gentle-otter/fn/jk00c"}],
            "other": "gentle-otter/ram",
        }
        found, count = write.renamed(document, {"gentle-otter"}, "fn", "knock_function")
        self.assertEqual(count, 5)
        self.assertEqual(
            found,
            {
                **document,
                "to": "knock_function/fn",
                "via": ["knock_function/fn/jk00c"],
                "note": "[[knock_function/fn]], [[knock_function]], and [[gentle-otter/ram]]",
                "evidence": [{"kind": "l0", "to": "knock_function/fn/jk00c"}],
            },
        )

    def test_links_of_one_key_that_agree_join(self):
        first = {
            "type": "target",
            "to": "x/fn",
            "note": "one",
            "evidence": [{"kind": "l0", "at": "jk00d:1"}],
        }
        second = {"type": "target", "to": "x/fn", "evidence": [{"kind": "l0", "at": "jk00c:1"}]}
        other = {
            "type": "target",
            "to": "x/fn",
            "note": "another",
            "evidence": [{"kind": "l0", "at": "jk78c:1"}],
        }
        self.assertEqual(
            write.joined_links([first, second, other]),
            [
                {
                    "type": "target",
                    "to": "x/fn",
                    "note": "one",
                    "evidence": [{"kind": "l0", "at": "jk00c:1"}, {"kind": "l0", "at": "jk00d:1"}],
                },
                other,
            ],
        )

    def test_links_of_one_key_with_and_without_layouts_are_refused(self):
        # The model would lift such entries into the restricted union.
        free = {"type": "reader", "to": "x/fn", "evidence": [{"kind": "l0", "at": "jk78c:1"}]}
        restricted = {"type": "reader", "to": "x/fn", "layouts": ["7mfk"]}
        for links in (
            [free, restricted],
            [restricted, free],
            [{**free, "note": "other"}, restricted],
        ):
            with self.assertRaises(KbError) as caught:
                write.joined_links(links, "kb/tbl/probe.toml")
            self.assertEqual(caught.exception.code, 3)
            self.assertIn(
                "kb/tbl/probe.toml: the reader link to x/fn joins an entry without "
                "layouts and an entry with layouts = ['7mfk']",
                str(caught.exception),
            )
        self.assertEqual(
            write.joined_links([free, {**free, "to": "y/fn", "layouts": ["7mfk"]}]),
            [free, {**free, "to": "y/fn", "layouts": ["7mfk"]}],
        )


class HomeTest(unittest.TestCase):
    def test_a_second_symbol_states_the_current_home(self):
        for meaning in (
            Meaning("fn", symbols=cast("Any", {"jk00d": object()})),
            Meaning(
                "fn",
                name="probe_routine",
                semantic=True,
                symbols=cast("Any", {"jk00d": object()}),
            ),
        ):
            for layouts in (["jk78c"], ["jk00c"], ["jk78c", "7mfk"]):
                document = {}
                write.Change._keep_home(meaning, layouts, document)
                self.assertEqual(document, {"home": "jk00d"})

    def test_the_7mfk_default_a_stated_home_and_a_single_symbol_state_nothing(self):
        cases = (
            (Meaning("fn", symbols=cast("Any", {"7mfk": object()})), {}),
            (Meaning("fn", props={"home": "jk00d"}, symbols=cast("Any", {"jk00d": object()})), {}),
            (Meaning("fn", symbols=cast("Any", {"jk00d": object()})), {"home": "jk00d"}),
            (Meaning("fn", symbols={}), {}),
        )
        for meaning, document in cases:
            before = dict(document)
            write.Change._keep_home(meaning, ["jk78c"], document)
            self.assertEqual(document, before)

    def test_a_batch_states_the_layout_of_the_first_symbol_of_a_new_meaning(self):
        document = {"symbol": [{"layout": "jk78c", "address": "00020000"}]}
        write.Change._keep_home(Meaning("fn", symbols={}), ["1nd"], document)
        self.assertEqual(document["home"], "jk78c")


if __name__ == "__main__":
    unittest.main()
