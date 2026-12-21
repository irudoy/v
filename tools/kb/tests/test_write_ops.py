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
    INHIBIT,
    INHIBIT_HOME,
    SELECTOR,
    SELECTOR_HOME,
    SPEC,
    TABLE,
    TABLE_EVIDENCE,
    TABLE_HOME,
    THROTTLE,
    THROTTLE_HOME,
    THROTTLE_JK78C,
    assign,
    isolated_feature_model,  # noqa: F401
    isolated_model,  # noqa: F401
    link,
    move,
    preserved_full_models,  # noqa: F401
    rename,
    source_order,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("reuse_kb_source_parses", "source_order")


class SetTest(unittest.TestCase):
    """`set` over a base with the feature PROBE, whose target on JK00C holds
    a table of two keys."""

    PROBE = "probe_feature/feature"
    PROBE_FILE = store.path_of("feature", "probe_feature")
    INHIBIT_FILE = store.path_of("ram", "fuel_inhibit")
    INHIBIT_JK00C = "fuel_inhibit/ram/jk00c-ffff251f"

    @classmethod
    def setUpClass(cls):
        probe_doc = {
            "title": "Probe",
            "target": [
                {
                    "layout": "jk00c",
                    "status": "planned",
                    "basis": {"maps": "stock", "timing": "stock"},
                }
            ],
        }
        cls.base = kb_compile.build(repo.ROOT, {cls.PROBE_FILE: store.render("feature", probe_doc)})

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

    @pytest.mark.slow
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
                targets.bit(INHIBIT, layout, "active", overlay=overlay)
                for layout in ("7mfk", "jk00c")
            ],
            [2, 6],
        )
        symbol = result.symbols[SymbolKey("jk00c", "ram", 0xFFFF251F)]
        self.assertEqual(symbol.value("bit"), [{"bit": 6, "name": "active"}])
        self.assertEqual(
            change.lines, [f"set {INHIBIT}: bit", f"set {self.INHIBIT_JK00C}: bit, note"]
        )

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
        self.assertIn(", mailbox_index, ", message)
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


class LinkTest(unittest.TestCase):
    """`link` and `unlink` over a base whose file of RPM states its reader
    link to MACHINE and one to KERNEL by the generated name of the 1ND symbol
    of KERNEL. RPM owns its reader link to BUILDER after the ledger conversion.
    The file of ALTERNATE states its axis link to AXIS in slot x and its
    reader link to ACCESSOR with the role accessor."""

    RPM, RPM_HOME, RPM_FILE = "rpm/ram", 0xFFFF11BC, store.path_of("ram", "rpm")
    MACHINE, BUILDER = "rev_fuel_cut_state_machine/fn", "idle_opening_area_builder/fn"
    KERNEL, KERNEL_1ND = "uptight-tiger/fn", "cryptic-heron/fn"
    ALTERNATE, AXIS = "fuel_compensation_alternate/tbl", "fascinating-hog/axis"
    ACCESSOR = "asparagus-scallop/fn"

    @classmethod
    def setUpClass(cls):
        text = (repo.ROOT / cls.RPM_FILE).read_text(encoding="utf-8")
        cls.held = tomllib.loads(text)
        document = tomllib.loads(text)
        document["link"].append({"type": "reader", "to": cls.KERNEL_1ND})
        cls.base = kb_compile.build(repo.ROOT, {cls.RPM_FILE: store.render("ram", document)})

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

    @pytest.mark.slow
    def test_link_extends_the_converted_file_without_losing_its_facts(self):
        path = store.path_of("fn", "accelerator_pedal_pair_selector")
        held = store.load(repo.ROOT, path)
        change, texts, result = self.plan(
            link(
                SELECTOR,
                "depends",
                THROTTLE,
                keys={"role": "input", "relies": "structure"},
                evidence=[SPEC],
            )
        )
        self.assertEqual(list(texts), [path])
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
        self.assertEqual(texts[path], store.render("fn", wanted))
        meaning = result.meaning_of(SymbolKey("7mfk", "fn", SELECTOR_HOME))
        [found] = [
            item for item in meaning.links if item.type == "depends" and item.to.key == THROTTLE
        ]
        self.assertEqual(found.props.get("relies"), "structure")
        self.assertIn(path.as_posix(), found.sources)
        self.assertEqual(
            change.lines, [f"link {SELECTOR} depends {THROTTLE}: spec path tools/kb/SPEC.md"]
        )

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

    @pytest.mark.slow
    def test_a_write_refuses_an_evidence_index_that_its_ledger_still_selects(self):
        # Updating 7mfk symbol evidence via set resynchronizes ledger evidence indices.
        _, texts, _ = self.plan(assign(self.RPM, {"evidence": [SPEC]}, layout="7mfk"))
        updated = tomllib.loads(texts[self.RPM_FILE])
        self.assertEqual(updated["ledger"][0]["identity"], [0])
        # A raw ledger marker that still selects an out-of-range evidence index is refused.
        broken = copy.deepcopy(updated)
        broken["ledger"][0]["identity"] = [0, 1]
        invalid = kb_compile.build(repo.ROOT, {self.RPM_FILE: store.render("ram", broken)})
        issues = checks.ledgers_check(invalid)
        self.assertTrue(issues)
        self.assertIn("invalid evidence selection", issues[0].message)

    @pytest.mark.slow
    def test_unlink_can_remove_a_word_base_relation_to_its_own_group(self):
        word = self.base.symbols[SymbolKey("7mfk", "ram", 0xFFFF120E)]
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


@pytest.mark.slow
class MoveTest(unittest.TestCase):
    """`move` over a base whose file states the JK78C symbol of THROTTLE two
    bytes above the counterpart that the search from its 7mfk symbol finds,
    with a note that cites the symbol."""

    WRONG = THROTTLE_JK78C + 2
    FILE = store.path_of("ram", "throttle_runtime")

    @classmethod
    def setUpClass(cls):
        document = tomllib.loads((repo.ROOT / cls.FILE).read_text(encoding="utf-8"))
        document["symbol"].append(
            {
                "layout": "jk78c",
                "address": f"{cls.WRONG:08x}",
                "note": f"probe of [[{THROTTLE}/jk78c-{cls.WRONG:08x}]]",
                "evidence": [
                    {**TABLE_EVIDENCE, "at": "jk78c:0002ffb8", "to": "7mfk:0002ce62", "value": 12}
                ],
            }
        )
        cls.base = kb_compile.build(repo.ROOT, {cls.FILE: store.render("ram", document)})

    def refused(self, *ops, code=3):
        change = write.Change(self.base, write.model_resolver(self.base))
        with self.assertRaises(KbError) as caught:
            for op in ops:
                change.run(op)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)

    def test_move_corrects_the_address_with_the_evidence_of_the_search(self):
        home = self.base.symbols[SymbolKey("7mfk", "ram", THROTTLE_HOME)]
        evidence = match.search(self.base, home, "jk78c").candidates[THROTTLE_JK78C].evidence
        change, texts, result = write.plan(
            [move(f"jk78c:{self.WRONG:08x}", f"jk78c:{THROTTLE_JK78C:08x}")],
            self.base,
            write.model_resolver(self.base),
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
                "evidence": [evidence],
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
                    f"{write.summary(evidence)}; 1 reference rewritten"
                )
            ],
        )

    def test_moves_refuse_what_the_model_contradicts(self):
        wrong = f"jk78c:{self.WRONG:08x}"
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
        for op, code, message in cases:
            with self.subTest(op=op):
                self.assertIn(message, self.refused(op, code=code))


class RenameMeaningTest(unittest.TestCase):
    """`rename` over the working tree, where TABLE has a file with symbols
    on three layouts and the map switching feature cites THROTTLE."""

    @classmethod
    def setUpClass(cls):
        cls.base = kb_compile.cached(repo.ROOT)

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

    @pytest.mark.slow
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

    @pytest.mark.slow
    def test_rename_of_a_converted_curated_function_projects_its_name_and_reserves_the_former(self):
        before = ledger_projection.render(self.base)["tools/ghidra/symbols/7mfk.csv"]
        _, _, result = self.plan(rename(SELECTOR, "probe_selector"))
        after = ledger_projection.render(result)["tools/ghidra/symbols/7mfk.csv"]
        self.assertEqual(
            after,
            before.replace(
                f"{SELECTOR_HOME:08x},accelerator_pedal_pair_selector,",
                f"{SELECTOR_HOME:08x},probe_selector,",
            ),
        )
        meaning = result.meaning_of(SymbolKey("7mfk", "fn", SELECTOR_HOME))
        self.assertEqual(meaning.key, "probe_selector/fn")
        self.assertIn(
            "accelerator_pedal_pair_selector", [name for name, _, _ in meaning.other_names]
        )

    @pytest.mark.slow
    def test_rename_preserves_a_word_base_relation_to_its_own_group(self):
        word = self.base.symbols[SymbolKey("7mfk", "ram", 0xFFFF120E)]
        assert word.meaning is not None
        before = ledger_projection.render(self.base)
        _, _, result = self.plan(rename(word.meaning.key, "probe_base_word"))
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
    """`move` of a symbol into another meaning over a base whose file of
    INHIBIT states the JK78C counterpart of THROTTLE, which the search from
    the 7mfk symbol of THROTTLE finds, with a note that cites it. WRAPPER and
    ACCESSOR are unnamed functions: WRAPPER has five symbols, and ACCESSOR has
    one on JK78C."""

    SYMBOL = f"jk78c:{THROTTLE_JK78C:08x}"
    WRONG = f"{INHIBIT}/jk78c-{THROTTLE_JK78C:08x}"
    INHIBIT_FILE = store.path_of("ram", "fuel_inhibit")
    THROTTLE_FILE = store.path_of("ram", "throttle_runtime")

    @classmethod
    def setUpClass(cls):
        document = tomllib.loads((repo.ROOT / cls.INHIBIT_FILE).read_text(encoding="utf-8"))
        document["symbol"].append(
            {"layout": "jk78c", "address": f"{THROTTLE_JK78C:08x}", "evidence": [SPEC]}
        )
        document["note"] = f"probe of [[{cls.WRONG}]] and [[{INHIBIT}/jk78c]]"
        overrides = {cls.INHIBIT_FILE: store.render("ram", document)}
        probe_model = kb_compile.build(repo.ROOT, overrides)
        jk78c_free = sorted(
            addr
            for addr in probe_model.functions["jk78c"]
            if SymbolKey("jk78c", "fn", addr) not in probe_model.symbols
        )
        jk00c_addr = max(
            addr
            for addr in probe_model.functions["jk00c"]
            if SymbolKey("jk00c", "fn", addr) not in probe_model.symbols
        )
        accessor_name = "amber-ibex"
        wrapper_name = "cobalt-ferret"
        overrides[store.path_of("fn", accessor_name)] = store.render(
            "fn",
            {
                "home": "jk78c",
                "symbol": [
                    {
                        "layout": "jk78c",
                        "address": f"{jk78c_free[0]:08x}",
                        "name": accessor_name,
                        "evidence": [SPEC],
                    }
                ],
            },
        )
        overrides[store.path_of("fn", wrapper_name)] = store.render(
            "fn",
            {
                "home": "jk78c",
                "symbol": [
                    {
                        "layout": "jk78c",
                        "address": f"{jk78c_free[1]:08x}",
                        "name": wrapper_name,
                        "evidence": [SPEC],
                    },
                    {
                        "layout": "jk00c",
                        "address": f"{jk00c_addr:08x}",
                        "name": "amber-marmot",
                        "evidence": [SPEC],
                    },
                ],
            },
        )
        cls.base = kb_compile.build(repo.ROOT, overrides)
        accessor = cls.base.meaning_of(SymbolKey("jk78c", "fn", jk78c_free[0]))
        wrapper = cls.base.meaning_of(SymbolKey("jk78c", "fn", jk78c_free[1]))
        assert accessor is not None and wrapper is not None
        assert wrapper.name is not None and wrapper.home is not None
        cls.ACCESSOR = accessor.key
        cls.WRAPPER = wrapper.key
        cls.WRAPPER_NAME = wrapper.name
        cls.WRAPPER_HOME = wrapper.symbols[wrapper.home].key
        cls.WRAPPER_JK00C = wrapper.symbols["jk00c"].address

    def plan(self, *ops):
        return write.plan(list(ops), self.base, write.model_resolver(self.base))

    def refused(self, *ops, code=3):
        with self.assertRaises(KbError) as caught:
            self.plan(*ops)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)

    @pytest.mark.slow
    def test_move_joins_a_symbol_with_the_meaning_whose_search_finds_it(self):
        home = self.base.symbols[SymbolKey("7mfk", "ram", THROTTLE_HOME)]
        evidence = match.search(self.base, home, "jk78c").candidates[THROTTLE_JK78C].evidence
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
                "evidence": [evidence],
            },
        )
        symbol = result.symbols[SymbolKey("jk78c", "ram", THROTTLE_JK78C)]
        self.assertEqual((symbol.meaning.key, symbol.former), (THROTTLE, ("fuel_inhibit",)))
        self.assertNotIn("jk78c", result.meaning_of(SymbolKey("7mfk", "ram", INHIBIT_HOME)).symbols)
        self.assertEqual(
            change.lines,
            [f"move {self.WRONG} to {THROTTLE}: {write.summary(evidence)}; 2 references rewritten"],
        )

    @pytest.mark.slow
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

    @pytest.mark.slow
    def test_a_move_that_the_compiled_model_undoes_is_refused(self):
        change = write.Change(self.base, write.model_resolver(self.base))
        change.run(move(self.SYMBOL, THROTTLE, evidence=[SPEC]))
        [expected] = change.expected
        self.assertIn(
            f"move {self.WRONG} to {THROTTLE}: the compiled model does not join the "
            f"symbol with {THROTTLE} alone; `kb raw {self.WRONG}` shows the registry "
            "rows that state it",
            expected(self.base) or "",
        )
        # A registry name of the symbol that names the target in the result.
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

    def test_moves_into_a_meaning_refuse_what_the_model_contradicts(self):
        alternate = next(
            meaning
            for meaning in self.base.meanings
            if meaning.key == "fuel_compensation_alternate/tbl"
        )
        single = next(
            meaning
            for meaning in self.base.meanings
            if meaning.kind == "ram" and set(meaning.symbols) == {"jk78c"}
        )
        single_sym = single.symbols["jk78c"]
        inverse = self.base.meaning_of(SymbolKey("7mfk", "tbl", 0x14114))
        assert inverse is not None
        wrapper = f"jk00c:{self.WRAPPER_JK00C:08x}"
        remaining_layouts = ", ".join(sorted(set(alternate.symbols) - {"jk78c"}))
        cases = [
            (move(self.SYMBOL, INHIBIT), 2, f"{self.WRONG} is a symbol of {INHIBIT}"),
            (
                move(self.SYMBOL, "absolute_throttle/ram"),
                3,
                (
                    "absolute_throttle/ram has "
                    "absolute_throttle/ram/jk78c-ffff107b on jk78c; "
                    "`kb move` corrects a wrong symbol"
                ),
            ),
            (
                move(self.SYMBOL, SELECTOR),
                2,
                f"{self.WRONG} is a ram symbol and {SELECTOR} a fn meaning",
            ),
            (
                move(single_sym.key.location, THROTTLE),
                3,
                (
                    f"{single.key}/{single_sym.key.layout}-{single_sym.key.address:08x} "
                    f"is the only symbol of {single.key}; `kb merge` joins the two meanings"
                ),
            ),
            (
                move(self.WRAPPER_HOME.location, "fuel_cut_coordinator/fn"),
                3,
                (
                    f"{self.WRAPPER}/{self.WRAPPER_HOME.layout}-{self.WRAPPER_HOME.address:08x} "
                    f"is the home symbol of {self.WRAPPER} and gives its name; "
                    f"`kb rename {self.WRAPPER} <semantic-name>` names the meaning first"
                ),
            ),
            # The remaining relocated symbols require a stated home.
            (
                move(alternate.symbols["jk78c"].key.location, inverse.key),
                3,
                (
                    f"the home of {alternate.key} is jk78c; `kb set {alternate.key} home=<layout>` "
                    f"states one of {remaining_layouts} first"
                ),
            ),
            (move(self.SYMBOL, THROTTLE, level="sure"), 2, "level 'sure'"),
            (move(wrapper, self.ACCESSOR), 3, f"on jk00c, not {wrapper}; state the evidence"),
        ]
        for op, code, message in cases:
            with self.subTest(op=op):
                self.assertIn(message, self.refused(op, code=code))
        self.assertIn(
            f"op 2: {THROTTLE} takes the name throttle_state/ram earlier in this change",
            self.refused(rename(THROTTLE, "throttle_state"), move(self.SYMBOL, THROTTLE)),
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
