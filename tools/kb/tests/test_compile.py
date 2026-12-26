import copy
import csv
import io
import re
import subprocess
import tomllib
import unittest
from collections import Counter, defaultdict
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import patch

import pytest
from kb.adapters import (
    curated,
    definitions,
    interp,
    ledgers,
    native,
    profiles,
)
from kb.model import Builder, SymbolKey
from kb.repo import KbError

from kb import adapters, checks, derive, ledger_projection, levels, match, repo, tokens, vocab
from kb import compile as kb_compile
from tools.mapkit import dtc_projection


def model():
    return kb_compile.cached(repo.ROOT)


class LedgerAdapterTest(unittest.TestCase):
    def test_every_ledger_row_is_a_declared_symbol_of_its_kind(self):
        m = model()
        rendered = ledger_projection.render(m)
        kinds = {
            "funcs": ("fn",),
            "vars": ("ram", "reg"),
            "findings": ("tbl",),
            "axes": ("axis",),
            "dtc": ("dtc",),
        }
        column = {"dtc": "record_addr"}
        for ledger, allowed in kinds.items():
            text = rendered[ledgers.PATHS[ledger].as_posix()]
            for row in csv.DictReader(io.StringIO(text)):
                address = int(row[column.get(ledger, "addr")], 16)
                found = [
                    SymbolKey("7mfk", kind, address)
                    for kind in allowed
                    if SymbolKey("7mfk", kind, address) in m.symbols
                ]
                self.assertEqual(len(found), 1, f"{ledger} {address:08x}")
                self.assertFalse(m.symbols[found[0]].implicit)

    def test_an_axis_that_the_census_passes_has_identity_evidence_at_its_first_call(self):
        m = model()
        calls = native.census("7mfk")
        rendered = ledger_projection.render(m)[ledgers.PATHS["axes"].as_posix()]
        rows = list(csv.DictReader(io.StringIO(rendered)))
        self.assertGreater(len(rows), 0)
        for row in rows:
            address = int(row["addr"], 16)
            symbol = m.symbols[SymbolKey("7mfk", "axis", address)]
            first = next(site for site, _, passed in calls if address in passed)
            item = {"kind": "l0", "supports": "identity", "at": f"7mfk:{first:08x}"}
            with self.subTest(axis=row["addr"]):
                self.assertIn(item, symbol.evidence)
                self.assertIsNone(match.verify(m, symbol, item))
                self.assertEqual(symbol.meaning.props["level"], "code")

    def test_links_follow_the_token_table(self):
        m = model()
        table = m.meaning_of(SymbolKey("7mfk", "tbl", 0xA4AA))
        out = {(link.type, link.to.symbols["7mfk"].address) for link in table.links}
        self.assertIn(("index", 0xFFFF11BC), out)
        self.assertIn(("index", 0xFFFF102C), out)
        self.assertIn(("selector", 0xFFFF2458), out)
        writer = m.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF106A))
        self.assertIn(
            ("writer", 0x20DFE),
            {(link.type, link.to.symbols["7mfk"].address) for link in writer.links},
        )

    def test_curated_names_name_their_meanings(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "fn", 0x2040C))
        self.assertEqual((meaning.key, meaning.tier), ("periodic_tick_isr/fn", "file"))

    def test_the_file_of_a_meaning_wins_over_a_curated_name(self):
        # The conversion of the address profiles named the file by the symbol
        # key, which wins over the curated name.
        meaning = model().meaning_of(SymbolKey("7mfk", "fn", 0x20DFE))
        self.assertEqual((meaning.key, meaning.tier), ("coherent_snapshot/fn", "file"))
        self.assertIn(
            ("periodic_snapshot_dispatch", "former", "kb/fn/coherent_snapshot.toml"),
            meaning.other_names,
        )
        self.assertEqual(model().meaning_of(SymbolKey("1nd", "fn", 0x11363C)).name, "hcan1_init")


class ExplicitLedgerTokenTest(unittest.TestCase):
    TEXT = (
        "site:0004ec9e; rom_const:00009000=2; spec:sh2-decode; registry:probe; "
        "wave:3; arg:review; indirect_base:0004ec9e+2; "
        "test:tools/kb/tests/test_tokens.py#test_a_dependency_names_address_offset_and_property"
    )
    ROWS: ClassVar[Any] = {
        "funcs": {
            "addr": "0004ec9e",
            "role": "accessor",
            "semantics": "Probe.",
            "contract": "Probe.",
            "contract_conf": "code",
            "confidence": "code",
            "note": "",
        },
        "vars": {
            "addr": "ffff23ca",
            "semantics": "Probe.",
            "confidence": "code",
            "units": "raw",
            "note": "",
        },
        "findings": {
            "addr": "00009000",
            "family": "explicit",
            "width": "1",
            "height": "1",
            "storagetype": "uint8",
            "role": "table",
            "confidence": "code",
            "semantics": "Probe.",
            "units": "raw",
            "scale_expr": "x",
            "to_byte": "x",
            "scale_conf": "code",
            "note": "",
            "accessor": "",
        },
        "axes": {
            "addr": "00009000",
            "kind": "rpm",
            "units": "rpm",
            "scale_expr": "x",
            "to_byte": "x",
            "scale_conf": "code",
            "note": "",
        },
        "diagnostic-bindings": {
            "id": "probe",
            "firmware_addr": "ffff23ca",
            "firmware_label": "Reg",
            "kind": "live-data",
            "diagnostic_label": "Probe",
            "diagnostic_key": "probe",
            "source_claim_label": "Reg",
            "source_claim_id": "ffff23ca",
            "applicability": "",
            "rom_scope": "JK08A",
            "priority": "1",
            "confidence": "code",
            "note": "",
        },
    }

    def declare(self, ledger, column, text):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {}, repo.config())
        row = {**self.ROWS[ledger], column: text}
        with (
            patch.object(
                ledgers,
                "rows",
                side_effect=lambda _, name, overlay=None: [row] if name == ledger else (),
            ),
            patch.object(curated, "declare_layout"),
            patch.object(native, "census_call", return_value=None),
        ):
            ledgers.declare(b, repo.ROOT)
        m = b.finish()
        m.root, m.config = repo.ROOT, repo.config()
        return m

    def test_only_explicit_new_tokens_are_typed_in_each_ledger_column(self):
        columns = {
            "funcs": ("evidence", "contract_evidence"),
            "vars": ("evidence",),
            "findings": ("evidence", "scale_evidence"),
            "axes": ("scale_evidence",),
            "diagnostic-bindings": ("evidence",),
        }
        parsed = tokens.parse(self.TEXT)
        for ledger, names_ in columns.items():
            for column in names_:
                with self.subTest(ledger=ledger, column=column):
                    m = self.declare(ledger, column, self.TEXT)
                    self.assertEqual(m.issues, [])
                    [symbol] = m.symbols.values()
                    if ledger == "diagnostic-bindings":
                        [binding] = symbol.meaning.tables["diagnostic"]
                        items = binding["evidence"]
                        expected = [tokens.evidence(token, "7mfk", ()) for token in parsed]
                    else:
                        items = symbol.evidence
                        expected = [
                            {"supports": tokens.SUPPORTS[column], **item}
                            if item is not None
                            else None
                            for token in parsed
                            for item in [tokens.evidence(token, "7mfk", ())]
                        ]
                    expected = [
                        {
                            **item,
                            **(
                                {}
                                if token.role in tokens.TYPED_TERMINAL
                                else {"legacy": token.text}
                            ),
                        }
                        for token, item in zip(parsed, expected, strict=False)
                        if item is not None
                    ]
                    self.assertEqual(items, expected)
                    self.assertEqual(sum("legacy" not in item for item in items), 2)
                    self.assertFalse(checks._owned(m, symbol))

    def test_malformed_explicit_tokens_report_schema_without_typed_items(self):
        for text in ("indirect_base:0004ec9e+-2", "test:../test_probe.py#test_probe"):
            with self.subTest(text=text):
                m = self.declare("vars", "evidence", text)
                [issue] = m.issues
                self.assertEqual(
                    (issue.check, issue.path), ("schema", "defs/registries/JK08A.vars.csv")
                )
                [symbol] = m.symbols.values()
                self.assertEqual(symbol.evidence, [])

    def test_the_dependency_base_token_keeps_its_link_and_no_terminal_item(self):
        m = self.declare("vars", "evidence", "base:ffff128c+0x10@structural")
        [symbol] = m.symbols.values()
        self.assertEqual(symbol.evidence, [])
        # The dependency is deferred, not an indirect identity item.
        [pending] = m.stash[ledgers.__name__]
        self.assertEqual(
            (pending[1].role, pending[1].offset, pending[1].relies), ("base", 0x10, "structure")
        )


@pytest.mark.slow
@pytest.mark.xdist_group("kb-full")
class RamStructureEvidenceTest(unittest.TestCase):
    PATH = "tools/kb/tests/test_ram_structure.py"
    # Fixed expectations bind the ledger items, not values inferred from ROM.
    EXPECTED: ClassVar[Any] = {
        0xFFFF5A93: ("7mfk:00097ec2", 0x37B, "test_maf_extension_record_path"),
        0xFFFF1A40: ("7mfk:0003c46e", 2, "test_indexed_word_copy_path"),
        0xFFFF1098: ("7mfk:00020f48", 4, "test_snapshot_destination_path"),
        0xFFFF111E: ("7mfk:00020f50", 10, "test_snapshot_source_and_decoder_path"),
        0xFFFF1DF2: ("7mfk:0003a9ae", 6, "test_maf_indexed_state_path"),
        0xFFFF18C2: ("7mfk:0004ea52", 0x636, "test_injection_precursor_path"),
        0xFFFF1B1D: ("7mfk:000c1dfa", 0x891, "test_indexed_mode_byte_paths"),
        0xFFFF1AA8: ("7mfk:000c1dfa", 0x81C, "test_indexed_state_longword_path"),
    }
    STRUCTURE_COUNTS: ClassVar[Any] = {
        0xFFFF5A93: 8,
        0xFFFF1A40: 1,
        0xFFFF1098: 3,
        0xFFFF111E: 1,
        0xFFFF1DF2: 3,
        0xFFFF18C2: 2,
        0xFFFF1B1D: 1,
        0xFFFF1AA8: 1,
    }

    @classmethod
    def setUpClass(cls):
        rendered = ledger_projection.render(model())[ledgers.PATHS["vars"].as_posix()]
        cls.rows = {
            int(row["addr"], 16): row
            for row in csv.DictReader(io.StringIO(rendered))
            if int(row["addr"], 16) in cls.EXPECTED
        }

    def expected_items(self, address):
        at, value, key = self.EXPECTED[address]
        return [
            {"kind": "indirect", "supports": "identity", "at": at, "mode": "base", "value": value},
            {"kind": "test", "supports": "identity", "path": self.PATH, "key": key},
        ]

    def assert_pair(self, address, items):
        # Independent execution contracts may accompany the required base pair.
        self.assertEqual(
            [
                item
                for item in items
                if item["kind"] == "indirect"
                or (item["kind"] == "test" and item.get("path") == self.PATH)
            ],
            self.expected_items(address),
        )

    def test_independent_contract_keeps_the_original_pair_required(self):
        address = 0xFFFF18C2
        pair = self.expected_items(address)
        independent = {
            "kind": "test",
            "supports": "identity",
            "path": "tools/kb/tests/test_bank_base_pulse_chain.py",
            "key": "test_bank_base_pulse_chain_owner_contract",
        }
        self.assert_pair(address, [*pair, independent])
        for omitted in range(2):
            with self.subTest(omitted=omitted), self.assertRaises(AssertionError):
                self.assert_pair(address, [pair[1 - omitted], independent])
        for index, field, value in (
            (0, "value", pair[0]["value"] + 1),
            (0, "supports", "structure"),
            (1, "key", "test_other_contract"),
            (1, "supports", "structure"),
            (1, "path", independent["path"]),
        ):
            with self.subTest(index=index, field=field):
                changed = copy.deepcopy(pair)
                changed[index][field] = value
                with self.assertRaises(AssertionError):
                    self.assert_pair(address, [*changed, independent])

    def declare(self, row):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {}, repo.config())
        with (
            patch.object(
                ledgers,
                "rows",
                side_effect=lambda _, name, overlay=None: [row] if name == "vars" else (),
            ),
            patch.object(curated, "declare_layout"),
        ):
            ledgers.declare(b, repo.ROOT)
        m = b.finish()
        m.root, m.config = repo.ROOT, repo.config()
        self.assertEqual(m.issues, [])
        return m.symbols[SymbolKey("7mfk", "ram", int(row["addr"], 16))]

    def test_eight_real_owned_symbols_keep_the_exact_base_and_test_pair(self):
        m = model()
        self.assertEqual(set(self.rows), set(self.EXPECTED))
        for address in self.rows:
            with self.subTest(address=f"{address:08x}"):
                symbol = m.symbols[SymbolKey("7mfk", "ram", address)]
                self.assert_pair(address, symbol.evidence)
                self.assertTrue(checks._owned(m, symbol))
                self.assertTrue(any(src.startswith("kb/ram/") for src in symbol.sources))
                self.assertFalse(any("legacy" in item for item in symbol.evidence))
                for item in self.expected_items(address):
                    self.assertIsNone(match.verify(m, symbol, item))

    def test_an_omitted_base_or_test_token_cannot_satisfy_the_compiled_pair(self):
        for address, row in self.rows.items():
            parsed = tokens.parse(row["evidence"])
            for role in tokens.TYPED_TERMINAL:
                with self.subTest(address=f"{address:08x}", omitted=role):
                    changed = {
                        **row,
                        "evidence": ";".join(token.text for token in parsed if token.role != role),
                    }
                    symbol = self.declare(changed)
                    with self.assertRaises(AssertionError):
                        self.assert_pair(address, symbol.evidence)
                    expected = self.expected_items(address)[1 if role == "indirect_base" else 0]
                    self.assertEqual(
                        [item for item in symbol.evidence if "legacy" not in item], [expected]
                    )

    def test_wrong_offsets_fail_homology_and_structure_grounding(self):
        m = kb_compile.build()
        failures = {}
        for address in self.EXPECTED:
            key = SymbolKey("7mfk", "ram", address)
            symbol = m.symbols[key]
            self.assert_pair(address, symbol.evidence)
            self.assertTrue(levels.held(m, symbol))
            base = self.expected_items(address)[0]
            wrong = {**base, "value": base["value"] + 1}
            symbol.evidence[symbol.evidence.index(base)] = wrong
            failure = match.verify(m, symbol, wrong)
            self.assertIsNotNone(failure)
            self.assertFalse(levels.held(m, symbol))
            failures[key.key] = failure
        issues = checks.homology(m, subjects=set(failures))
        self.assertEqual(
            Counter(issue.subject for issue in issues),
            Counter(dict.fromkeys(failures, 1)),
        )
        for issue in issues:
            self.assertIn(failures[issue.subject], issue.message)

    def test_removing_eight_base_items_restores_their_structure_findings_without_changing_claims(
        self,
    ):
        m = kb_compile.build()
        keys = {SymbolKey("7mfk", "ram", address) for address in self.EXPECTED}

        def snapshot():
            result = {}
            for key in keys:
                meaning = m.symbols[key].meaning
                assert meaning is not None
                result[key] = (
                    meaning.home,
                    copy.deepcopy(meaning.props),
                    copy.deepcopy(m.symbols[key].props),
                )
            return result

        unchanged = snapshot()
        target_keys = keys | {
            SymbolKey("7mfk", "ram", 0xFFFF1B1A),
            SymbolKey("7mfk", "ram", 0xFFFF196C),
        }
        all_claims = levels._Collector(m).collect()
        reverse_claims = defaultdict(list)
        seed_claims = []
        for claim in all_claims:
            if claim.symbol is not None and claim.symbol.key in target_keys:
                seed_claims.append(claim)
            for dep in claim.deps:
                if dep.claim is not None:
                    reverse_claims[id(dep.claim)].append(claim)
                if dep.symbol is not None and dep.symbol.key in target_keys:
                    seed_claims.append(claim)
        seen_claims = {id(claim): claim for claim in seed_claims}
        stack = list(seen_claims.values())
        while stack:
            current = stack.pop()
            for owner in reverse_claims.get(id(current), ()):
                if id(owner) not in seen_claims:
                    seen_claims[id(owner)] = owner
                    stack.append(owner)
        subjects = {claim.subject for claim in seen_claims.values()}
        subjects.update({"ltft_b1/ram", "ltft_b2/ram"})
        before = set(levels.check(m, subjects=subjects))
        state = m.symbols[SymbolKey("7mfk", "ram", 0xFFFF1AA8)]
        word = m.symbols[SymbolKey("7mfk", "ram", 0xFFFF1B1A)]
        word_base = {
            "kind": "indirect",
            "supports": "identity",
            "mode": "base",
            "at": "7mfk:000c1dfa",
            "value": 0x88E,
        }
        self.assertIn(word_base, word.evidence)
        self.assertTrue(levels.held(m, word))
        assert state.meaning is not None
        self.assertFalse([issue for issue in before if issue.subject == state.meaning.key])
        self.assertFalse(
            [issue for issue in before if "the structure of 7mfk-ffff1b1a/ram," in issue.message]
        )
        ratio = m.symbols[SymbolKey("7mfk", "ram", 0xFFFF196C)]
        self.assertTrue(levels.held(m, ratio))
        self.assertFalse(
            [issue for issue in before if "the structure of 7mfk-ffff196c/ram," in issue.message]
        )
        # Removing the input word's base item restores its own structural
        # boundary through the unchanged input link of the state longword.
        word_position = word.evidence.index(word_base)
        word_removed = word.evidence.pop(word_position)
        without_word_base = set(levels.check(m, subjects=subjects))
        [next_barrier] = [
            issue for issue in without_word_base - before if issue.subject == state.meaning.key
        ]
        self.assertIn("the structure of 7mfk-ffff1b1a/ram,", next_barrier.message)
        self.assertIn("(input link)", next_barrier.message)
        self.assertFalse(levels.held(m, word))
        self.assertFalse(
            [
                issue
                for issue in without_word_base
                if "the structure of 7mfk-ffff196c/ram," in issue.message
            ]
        )
        word.evidence.insert(word_position, word_removed)
        self.assertEqual(set(levels.check(m, subjects=subjects)), before)
        # Removing the state placement restores the earlier input boundary
        # while the input word and ratio placement stay grounded.
        base = self.expected_items(0xFFFF1AA8)[0]
        position = state.evidence.index(base)
        removed = state.evidence.pop(position)
        without_state_base = set(levels.check(m, subjects=subjects))
        [first_barrier] = [
            issue
            for issue in without_state_base - before
            if "the structure of 7mfk-ffff1aa8/ram," in issue.message
        ]
        self.assertIn("(input link)", first_barrier.message)
        self.assertNotIn(next_barrier, without_state_base)
        self.assertFalse(
            [
                issue
                for issue in without_state_base
                if "the structure of 7mfk-ffff196c/ram," in issue.message
            ]
        )
        state.evidence.insert(position, removed)
        pointed = levels.entries(m)
        for key in keys:
            symbol = m.symbols[key]
            self.assert_pair(key.address, symbol.evidence)
            symbol.evidence.remove(self.expected_items(key.address)[0])
            self.assertFalse(levels.held(m, symbol, pointed))
        after = set(levels.check(m, subjects=subjects))
        counts = Counter()
        for issue in after - before:
            found = re.search(r"the structure of 7mfk-([0-9a-f]{8})/ram,", issue.message)
            if found and int(found.group(1), 16) in self.EXPECTED:
                counts[int(found.group(1), 16)] += 1
        self.assertEqual(dict(counts), self.STRUCTURE_COUNTS)
        ltft_record_barriers = Counter(
            issue.subject
            for issue in after - before
            if issue.subject in {"ltft_b1/ram", "ltft_b2/ram"}
            and "the structure of 7mfk-ffff5a93/ram," in issue.message
        )
        self.assertEqual(ltft_record_barriers, Counter({"ltft_b1/ram": 1, "ltft_b2/ram": 1}))
        self.assertFalse(
            [issue for issue in after if "the structure of 7mfk-ffff196c/ram," in issue.message]
        )
        self.assertEqual(snapshot(), unchanged)
        # The cached model remains intact; a test cannot remove its evidence.
        for key in keys:
            self.assert_pair(key.address, model().symbols[key].evidence)


class Ici0aRatioOwnerTest(unittest.TestCase):
    BASE: ClassVar[Any] = {
        "kind": "indirect",
        "supports": "identity",
        "at": "7mfk:00028f06",
        "mode": "base",
        "value": 0x6E0,
    }
    TEST: ClassVar[Any] = {
        "kind": "test",
        "supports": "identity",
        "path": "git:archive/stock-proofs-2026-10-26:tools/mapkit/tests/test_ici0a_ratio_path.py",
        "key": "test_ici0a_ratio_cell_path",
    }
    BARRIER_SUBJECTS = frozenset(
        {
            "engine_event_inhibit_and_control_flags_byte/ram",
            "crank_tooth_ici0a_capture_and_dispatch_isr/fn",
            "apc_gr11b_puls_reset_mask/ram",
            "apc_popcr/reg",
        }
    )

    def test_actual_ratio_has_reviewed_base_test_and_handler_access_roles(self):
        m = model()
        symbol = m.symbols[SymbolKey("7mfk", "ram", 0xFFFF196C)]
        self.assertEqual(
            [e for e in symbol.evidence if e["kind"] in ("indirect", "test")],
            [self.BASE, self.TEST],
        )
        self.assertIsNone(match.verify(m, symbol, self.BASE))
        owner = SymbolKey("7mfk", "fn", 0x28EA2)
        reader = {
            (link.type, layout, link.to.symbols[layout].key)
            for link in symbol.meaning.links
            if link.owner is symbol.meaning and link.type in ("writer", "reader")
            for layout in checks._claimed(link)
        }
        self.assertEqual(reader, {("writer", "7mfk", owner), ("reader", "7mfk", owner)})
        self.assertTrue(
            any(
                e.get("kind") == "trace" and e.get("to") == SymbolKey("7mfk", "fn", 0x21BBC)
                for e in symbol.evidence
            )
        )
        self.assertTrue(levels.held(m, symbol))
        subjects = self.BARRIER_SUBJECTS | {symbol.meaning.key}
        self.assertFalse(
            [
                i
                for i in levels.check(m, subjects=subjects)
                if "the structure of 7mfk-ffff196c/ram," in i.message
            ]
        )

    @pytest.mark.slow
    @pytest.mark.xdist_group("kb-full")
    def test_ratio_base_and_direct_references_are_independent_structural_routes(self):
        from kb import sites

        m = kb_compile.build()
        key = SymbolKey("7mfk", "ram", 0xFFFF196C)
        symbol = m.symbols[key]
        assert symbol.meaning is not None
        evidence = copy.deepcopy(symbol.evidence)
        referenced = {layout: sites.referenced(layout, m.root) for layout in m.layouts}
        props = copy.deepcopy(symbol.props), copy.deepcopy(symbol.meaning.props)
        subjects = self.BARRIER_SUBJECTS | {symbol.meaning.key}
        before = set(levels.check(m, subjects=subjects))
        self.assertIn(self.BASE, symbol.evidence)
        self.assertIn(self.TEST, symbol.evidence)
        # Accepted direct accesses and reviewed base evidence are independent
        # structural routes. Losing only one must not fabricate a deficiency.
        try:
            with patch.object(
                sites,
                "referenced",
                side_effect=lambda layout, root: (
                    frozenset({0xFFFF196C}) if layout == "7mfk" else frozenset()
                ),
            ):
                symbol.evidence = [e for e in symbol.evidence if e != self.BASE]
                self.assertTrue(levels.held(m, symbol))
            symbol.evidence = evidence
            with patch.object(
                sites,
                "referenced",
                side_effect=lambda layout, root: (
                    referenced[layout] - {key.address}
                    if layout == key.layout
                    else referenced[layout]
                ),
            ):
                self.assertTrue(levels.held(m, symbol))
                symbol.evidence = [e for e in symbol.evidence if e != self.BASE]
                self.assertFalse(levels.held(m, symbol))
                after = set(levels.check(m, subjects=subjects))
                barriers = [
                    i for i in after - before if "the structure of 7mfk-ffff196c/ram," in i.message
                ]
                self.assertEqual(len(barriers), 4)
                self.assertEqual(
                    {i.subject for i in barriers},
                    {
                        "engine_event_inhibit_and_control_flags_byte/ram",
                        "crank_tooth_ici0a_capture_and_dispatch_isr/fn",
                        "apc_gr11b_puls_reset_mask/ram",
                        "apc_popcr/reg",
                    },
                )
                self.assertTrue(all("link" in i.message for i in barriers))
                symbol.evidence = evidence
                self.assertTrue(levels.held(m, symbol))
                self.assertFalse(
                    [
                        i
                        for i in levels.check(m, subjects=subjects)
                        if "the structure of 7mfk-ffff196c/ram," in i.message
                    ]
                )
        finally:
            symbol.evidence = evidence
        self.assertEqual((symbol.props, symbol.meaning.props), props)
        self.assertEqual(set(levels.check(m, subjects=subjects)), before)
        self.assertEqual(model().symbols[key].evidence, evidence)


class DtcLedgerAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = dtc_projection.read_registry(dtc_projection.SOURCE_ROM)
        cls.tables = dtc_projection.canonical_tables()
        cls.image = derive.image_bytes(repo.layout("7mfk"))

    def declare(self, rows, root=repo.ROOT):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {}, repo.config())
        with (
            patch.object(
                ledgers,
                "rows",
                side_effect=lambda _, name, overlay=None: rows if name == "dtc" else (),
            ),
            patch.object(curated, "declare_layout"),
        ):
            ledgers.declare(b, root)
        m = b.finish()
        m.root, m.config = repo.ROOT, repo.config()
        return m

    def test_every_7mfk_ledger_dtc_has_three_complete_typed_byte_items(self):
        expected = {SymbolKey("7mfk", "dtc", int(row["record_addr"], 16)) for row in self.rows}
        self.assertEqual(len(expected), len(self.rows))
        adapter_model = self.declare(self.rows)
        self.assertEqual({key for key in adapter_model.symbols if key.kind == "dtc"}, expected)

        m = model()
        grounded = match.grounded(m, expected)
        for row in self.rows:
            key = SymbolKey("7mfk", "dtc", int(row["record_addr"], 16))
            symbol = m.symbols[key]
            spans = dtc_projection.canonical_evidence(row, self.tables, len(self.image))
            with self.subTest(index=row["index"]):
                self.assertCountEqual(
                    symbol.evidence,
                    [
                        {
                            "kind": "rom-bytes",
                            "supports": "identity",
                            "at": f"7mfk:{address:08x}",
                            "value": raw.hex(),
                        }
                        for address, raw in spans
                    ],
                )
                self.assertNotIn("images", symbol.props)
                self.assertGreaterEqual(grounded[key][0], vocab.LEVEL_RANK["code"])
                self.assertTrue(
                    all(match.verify(m, symbol, item) is None for item in symbol.evidence)
                )
        # The other converted ledgers also own typed evidence.
        table = m.symbols[SymbolKey("7mfk", "tbl", 0xA4AA)]
        self.assertFalse(any("legacy" in item for item in table.evidence))
        self.assertTrue(any(item["kind"] == "l0-context" for item in table.evidence))

    def test_row_mismatches_fail_the_schema_instead_of_creating_a_symbol(self):
        row = next(row for row in self.rows if row["index"] == "17")
        changes = {
            "negative index": {"index": "-1"},
            "upper index": {"index": str(self.tables.count)},
            "code": {"dtc": "P0430"},
            "packed prefix": {"dtc": "C0420"},
            "record": {"record_addr": "00019438"},
            "pointer": {"attribute_addr": "0001603c"},
            "stock attribute": {"stock_attribute": "00b0"},
            "short attribute": {"stock_attribute": "a0"},
            "missing evidence": {"evidence": ""},
            "untyped evidence": {"evidence": "rom_const:0001942c"},
            "short descriptor": {
                "evidence": row["evidence"].replace("06060c000000042010000000", "0420")
            },
            "wrong pointer value": {
                "evidence": row["evidence"].replace(
                    "rom_const:0001a190=0001603a", "rom_const:0001a190=0001603c"
                )
            },
            "wrong attribute value": {
                "evidence": row["evidence"].replace(
                    "rom_const:0001603a=00a0", "rom_const:0001603a=00b0"
                )
            },
        }
        for name, changed in changes.items():
            with self.subTest(change=name):
                m = self.declare([{**row, **changed}])
                self.assertEqual(len(m.issues), 1)
                self.assertEqual(m.issues[0].check, "schema")
                self.assertEqual(m.issues[0].path, ledgers.PATHS["dtc"].as_posix())
                self.assertFalse(m.symbols)

    def test_duplicate_indices_fail_and_duplicate_codes_keep_separate_symbols(self):
        row = next(row for row in self.rows if row["index"] == "17")
        m = self.declare([row, row])
        self.assertEqual([issue.message for issue in m.issues], ["duplicate index 17"])
        m = self.declare(
            [row for row in self.rows if row["index"] in ("132", "133", "134", "135", "40")]
        )
        self.assertEqual(m.issues, [])
        self.assertEqual(len(m.meanings), 5)
        for code, indices in (("P1078", [132, 134]), ("P1084", [133, 135])):
            self.assertEqual(
                sorted(
                    meaning.symbols["7mfk"].props["index"]
                    for meaning in m.meanings
                    if meaning.props["code"] == code
                ),
                indices,
            )
        nats = m.symbols[SymbolKey("7mfk", "dtc", 0x19540)]
        attribute = next(
            item for item in nats.evidence if item["at"] == "7mfk:" + nats.props["attribute"]
        )
        self.assertEqual(attribute["value"], "0000")

    def test_image_bytes_are_read_with_the_compiler_root(self):
        root = repo.ROOT / "tmp/issue63/root-probe"
        with (
            patch.object(ledgers, "_dtc_decoder", return_value=dtc_projection),
            patch.object(dtc_projection, "canonical_tables", return_value=self.tables) as tables,
            patch.object(derive, "image_bytes", return_value=self.image) as image,
        ):
            self.assertEqual(self.declare(self.rows, root).issues, [])
            self.assertIn(dtc_projection.LAYOUTS.as_posix(), ledgers.inputs(root))
        tables.assert_called_once_with(root)
        image.assert_called_once_with(repo.layout("7mfk"), root)

    @pytest.mark.slow
    def test_console_entrypoint_compiles_without_a_pythonpath_override(self):
        completed = subprocess.run(
            ["uv", "run", "kb", "project", "defs/registries/JK08A.dtc.csv", "--check"],
            cwd=repo.ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(completed.stdout, "defs/registries/JK08A.dtc.csv: current\n")


class ProfileAdapterTest(unittest.TestCase):
    def test_a_telemetry_source_joins_the_meaning_of_its_field(self):
        meaning = model().meaning_of(SymbolKey("jk00d", "ram", 0xFFFF1034))
        self.assertEqual((meaning.key, meaning.tier), ("normalized_load/ram", "file"))
        self.assertEqual(meaning.symbols["7mfk"].address, 0xFFFF102C)
        self.assertEqual(
            (meaning.symbols["1nd"].address, meaning.symbols["1nd"].value("level")),
            (0xFFFE8034, "code"),
        )
        self.assertEqual(meaning.symbols["jk78c"].address, 0xFFFF1032)

    def test_an_unavailable_field_states_absent_or_unresolved_by_its_evidence(self):
        m = model()
        knock = m.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF121A))
        self.assertEqual(
            {layout: status.state for layout, status in knock.statuses.items()},
            {"1ek7a": "absent", "1me3b": "absent"},
        )
        self.assertEqual(
            (knock.symbols["jk78c"].address, knock.symbols["1nd"].address), (0xFFFF1204, 0xFFFE8214)
        )
        branch = m.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF2469))
        self.assertEqual(
            {layout: status.state for layout, status in branch.statuses.items()},
            {"jk78c": "unresolved", "1nd": "unresolved", "1ek7a": "absent", "1me3b": "absent"},
        )
        # The status of the source meaning states the unavailable field; the
        # target holds no list of the fields.
        self.assertNotIn("unavailable", model().targets[("can_telemetry", "1nd")].props)

    def test_a_hook_word_takes_its_canonical_key(self):
        m = model()
        cases = {
            ("7mfk", 0x000496C0): "ignition_lookup_493e8",
            ("jk00d", 0x0004A70C): "ignition_lookup_493e8",
            ("1nd", 0x00074FCC): "ignition_lookup_493e8",
            ("jk00d", 0x000C3880): "exhaust_cvtc_target_lookup",
            ("1nd", 0x00074FB0): "ignition_state_lookup",
            ("jk78c", 0x00021A4C): "displaced_periodic_task",
        }
        for (layout, address), name in cases.items():
            with self.subTest(layout=layout, address=f"{address:08x}"):
                meaning = m.meaning_of(SymbolKey(layout, "hook", address))
                self.assertEqual((meaning.name, meaning.tier), (name, "file"))
        # The 8MFK key exhaust_cvtc_target_lookup names another word than the
        # canonical key of the same spelling.
        own = m.meaning_of(SymbolKey("jk00d", "hook", 0x000C5B94))
        self.assertNotEqual(own.name, "exhaust_cvtc_target_lookup")
        self.assertIs(own, m.meaning_of(SymbolKey("jk00c", "hook", 0x000C5B58)))

    def test_a_hook_word_links_to_the_meaning_at_its_stock_value(self):
        m = model()
        hook = m.meaning_of(SymbolKey("1nd", "hook", 0x00022184))
        [link] = [link for link in hook.links if link.type == "target" and "1nd" in link.to.symbols]
        self.assertEqual(link.to.symbols["1nd"].address, 0x0006D948)
        self.assertEqual(link.to.key, "knock_function/fn")

    def test_a_join_that_would_hold_two_symbols_of_a_layout_is_refused(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        mask, state = (
            b.symbol("7mfk", "ram", address, "probe.csv") for address in (0xFFFF22E0, 0xFFFF2497)
        )
        target = b.symbol("1nd", "ram", 0xFFFE92E4, "probe.csv")
        b.join(mask, target, "probe.csv:2", "homology")
        b.join(state, target, "probe.csv:3", "role")
        m = b.finish()
        self.assertEqual(
            [(issue.path, issue.subject) for issue in b.issues],
            [("probe.csv:3", "1nd-fffe92e4/ram")],
        )
        target_meaning = m.meaning_of(target)
        state_meaning = m.meaning_of(state)
        assert target_meaning is not None and state_meaning is not None
        self.assertEqual(target_meaning.symbols["7mfk"].address, 0xFFFF22E0)
        self.assertNotIn("1nd", state_meaning.symbols)

    def test_a_key_that_another_meaning_fills_on_a_layout_binds_a_role(self):
        m = model()
        state = m.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF2497))
        self.assertEqual(
            (state.key, sorted(state.symbols)), ("fuel_inhibit/ram", ["7mfk", "jk00c", "jk00d"])
        )
        config = m.targets[("map_switching", "jk78c")].props["roles"]
        self.assertEqual(
            config["ignition_coordinator_config_byte"]["symbol"], SymbolKey("jk78c", "tbl", 0x8965)
        )
        # Where no mapped row places its address, the key joins its own meaning.
        byte = m.meaning_of(SymbolKey("1me3b", "tbl", 0x8A7D))
        self.assertEqual(byte.key, "ignition_coordinator_config_byte/tbl")
        self.assertEqual(
            {layout: symbol.address for layout, symbol in byte.symbols.items()},
            {"1ek7a": 0x8AF5, "1me3b": 0x8A7D, "1nd": 0x8A2C},
        )
        self.assertFalse([issue for issue in m.issues if "refused join" in issue.message])

    def test_every_layout_writes_the_data_register_of_mailbox_26(self):
        m = model()
        address = 0xFFFFDC48
        data = m.meaning_of(SymbolKey("7mfk", "reg", address))
        layouts = {
            layout
            for (feature, layout), target in m.targets.items()
            if feature == "can_telemetry" and target.status == "supported"
        }
        self.assertEqual(data.key, "mailbox_data/reg")
        self.assertLessEqual(layouts, set(data.symbols))
        self.assertEqual(
            {layout: data.symbols[layout].address for layout in layouts},
            dict.fromkeys(layouts, address),
        )

    def test_a_register_at_another_address_fills_a_role(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        rows = [
            ("7mfk", 0xFFFFDC48, "can_symbols", "probe.py"),
            ("jk78c", 0xFFFFDC48, "can_symbols", "probe.toml"),
            *((layout, 0xFFFFDC08, "can_symbols", "probe.toml") for layout in ("jk00c", "jk00d")),
        ]
        facts = SimpleNamespace(
            roles={}, all_words=frozenset(), key_entries=lambda: ({"mailbox_data": rows}, {})
        )
        targets = defaultdict(dict)
        profiles._declare_keys(b, cast("Any", facts), targets)
        m = b.finish()
        data = m.meaning_of(SymbolKey("7mfk", "reg", 0xFFFFDC48))
        assert data is not None
        self.assertEqual((data.key, sorted(data.symbols)), ("mailbox_data/reg", ["7mfk", "jk78c"]))
        # The data register of mailbox 24 takes the key on both layouts in
        # its role, one meaning on both.
        roles = [
            targets[("can_telemetry", layout)]["roles"]["mailbox_data"]["symbol"]
            for layout in ("jk00c", "jk00d")
        ]
        self.assertEqual(
            roles, [SymbolKey(layout, "reg", 0xFFFFDC08) for layout in ("jk00c", "jk00d")]
        )
        register = m.meaning_of(roles[0])
        self.assertIs(register, m.meaning_of(roles[1]))
        self.assertIsNot(register, data)

    def test_a_native_symbol_can_have_an_explicit_unsupported_wire_role(self):
        m = model()
        source = m.entities[("field", "maf_b1_raw")].refs["source"][0]
        meaning = m.meaning_of(source)
        target = copy.copy(m.targets[("can_telemetry", "jk78c")])
        target.props = dict(target.props)
        target.props["unsupported"] = [
            {
                "symbol": meaning.symbols["jk78c"].key,
                "note": "The native bit layout requires a wire conversion.",
            }
        ]
        targets = {
            feature: held for (feature, layout), held in m.targets.items() if layout == "jk78c"
        }
        targets["can_telemetry"] = target
        fields = profiles.telemetry_fields(m)
        stocks = profiles._stocks(m)
        document = cast(
            "dict[str, Any]", profiles._profile(m, m.layouts["jk78c"], targets, fields, stocks)
        )
        self.assertIn("maf_b1_raw", document["telemetry_unavailable"])
        self.assertNotIn("maf_b1_raw", document["telemetry_sources"])
        rows = profiles.correspondence_rows(m, "jk78c", targets, fields, stocks)
        [row] = [row for row in rows if row["domain"] == "telemetry" and row["key"] == "maf_b1_raw"]
        self.assertEqual(row["status"], profiles.UNSUPPORTED)
        self.assertIn("wire conversion", row["evidence"])

    def test_a_pointer_into_a_table_row_keeps_the_row_address(self):
        m = model()
        # The release curve is the second row of the grouped rev-limit curves:
        # its hook targets the table plus 0x10, and the fuel-cut binding of the
        # same literal takes the stock word.
        stocks = profiles._stocks(m)
        self.assertEqual(stocks[SymbolKey("1nd", "hook", 0x76CAC)], 0x17212)
        self.assertEqual(stocks[SymbolKey("1me3b", "hook", 0x7B334)], 0x172C6)
        targets = cast("dict[str, Any]", native.fuel_cut_document(m)["target"])
        self.assertIn({"site": 0x76CAC, "target": 0x17212}, targets["1ND0A"]["pointer_bindings"])
        self.assertIn({"site": 0x7B334, "target": 0x172C6}, targets["1ME3B"]["pointer_bindings"])
        # A stock word beyond the 32 bytes of the curves binds no owner.
        [image] = [image for rom, _, image in native.targets(m) if rom == "1ND0A"]
        data = bytearray(native._image(image.path))
        data[0x76CAC:0x76CB0] = (0x17222).to_bytes(4, "big")
        function = m.meaning_of(SymbolKey("1nd", "fn", 0x76AD2)).symbols["1nd"]
        with self.assertRaises(KbError) as caught:
            native._function_bindings(m, function, "1nd", data)
        self.assertIn(
            "the word 00017222 at 1nd:00076cac lies outside the storage of "
            "rev_limit_fuel_cut_curves/tbl",
            str(caught.exception),
        )

    def test_a_target_specific_telemetry_row_fills_the_role_of_its_field(self):
        m = model()
        target = m.targets[("can_telemetry", "jk78c")].props
        role = target["roles"]["alpha_n_flow_raw"]
        self.assertEqual(role["symbol"], SymbolKey("jk78c", "ram", 0xFFFF22F8))
        self.assertIn("column of the target Fuel Compensation surfaces", role["note"])
        snapshot = m.meaning_of(role["symbol"])
        self.assertEqual(
            (snapshot.key, snapshot.symbols["1nd"].address),
            ("fuel_compensation_column_coordinate_snapshot/ram", 0xFFFE93AA),
        )
        self.assertNotIn("alpha_n_flow_raw", target.get("symbols", {}))
        # The source meaning of the field keeps the homolog of its producer.
        flow = m.meaning_of(SymbolKey("7mfk", "ram", 0xFFFF1170))
        self.assertEqual(
            (flow.key, flow.symbols["jk78c"].address), ("alpha_n_flow/ram", 0xFFFF115C)
        )
        self.assertIsNot(snapshot, flow)

    def test_a_record_of_the_image_byte_keys_is_one_32_bit_word(self):
        m = model()
        for layout, address in (
            ("7mfk", 0x9766),
            ("7mfk", 0x97BE),
            ("7mfk", 0x97C6),
            ("jk78c", 0x945A),
        ):
            with self.subTest(layout=layout, address=f"{address:08x}"):
                symbol = m.symbols[SymbolKey(layout, "tbl", address)]
                self.assertEqual(match.storage_size(symbol), 4)

    def test_untyped_legacy_evidence_goes_to_the_audit_under_its_registry(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        item = {"kind": "rom-bytes", "supports": "identity", "value": 1, "legacy": "rom_const:1"}
        for src in ("one.csv", "two.csv"):
            b.symbol("7mfk", "tbl", 0x9000, src, evidence=[item, {**item, "at": 0x9000}])
        found = checks.audit(b.finish(), ("untyped",))["untyped"]
        self.assertEqual(
            [(issue.path, issue.subject, issue.message) for issue in found],
            [
                (src, "7mfk-00009000/tbl", "token rom_const:1 gives rom-bytes evidence without at")
                for src in ("one.csv", "two.csv")
            ],
        )
        self.assertEqual(checks.audit(model(), ("untyped",))["untyped"], [])

    def test_an_unsupported_map_row_gives_way_to_a_target_specific_surface(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "tbl", 0x00009A1A))
        self.assertEqual(meaning.symbols["1nd"].address, 0x00009980)
        self.assertNotIn("1nd", meaning.statuses)
        self.assertEqual(meaning.statuses["1me3b"].state, "absent")

    def test_the_registries_are_their_canonical_rendering(self):
        fields = profiles.telemetry_fields(model())
        text = (repo.ROOT / profiles.PROFILES).read_text(encoding="utf-8")
        self.assertEqual(profiles.render_profiles(tomllib.loads(text), fields), text)
        for path, rows in profiles.correspondence(repo.ROOT).values():
            with self.subTest(path=path):
                self.assertEqual(
                    profiles.render_correspondence(rows, fields),
                    (repo.ROOT / path).read_text(encoding="utf-8"),
                )

    def test_a_hook_row_names_the_7mfk_word_of_its_meaning(self):
        m = model()
        for layout, (path, rows) in profiles.correspondence(repo.ROOT).items():
            for row in rows:
                if row["domain"] not in profiles.HOOK_DOMAINS:
                    continue
                with self.subTest(path=path, key=row["key"]):
                    self.assertFalse(row["variant"])
                    target = m.meaning_of(SymbolKey(layout, "hook", int(row["target"], 16)))
                    if row["source"]:
                        self.assertIs(
                            target, m.meaning_of(SymbolKey("7mfk", "hook", int(row["source"], 16)))
                        )
                    else:
                        self.assertNotIn("7mfk", target.symbols)

    def test_feature_targets_carry_hooks_allocations_and_status(self):
        m = model()
        rolling = m.targets[("rolling_launch", "7mfk")]
        self.assertEqual(rolling.status, "supported")
        self.assertIn("displaced_periodic_task", rolling.props["hooks"])
        self.assertTrue(rolling.props["allocations"])
        self.assertEqual(rolling.props["allocations"]["flags"]["address"], "ffff5d42")
        self.assertEqual(m.targets[("rolling_launch", "jk00d")].status, "planned")
        runtime = m.targets[("runtime", "1nd")]
        self.assertEqual(runtime.props["rom_delta"], 0x60000)
        self.assertEqual(runtime.props["free_ram_start"], "ffff0c00")
        self.assertIn(("feature", "map_switching"), m.entities)

    def test_feature_targets_carry_the_key_tables_of_the_profile(self):
        m = model()
        maps = m.targets[("map_switching", "1me3b")].props
        self.assertEqual(
            maps["families"]["rev_limit_fuel_cut_caps"], SymbolKey("1me3b", "tbl", 0x00009266)
        )
        self.assertEqual(maps["symbols"]["ignition_lookup"], SymbolKey("1me3b", "fn", 0x00029BA8))
        # A role key enters `roles`, not `symbols`.
        roles = m.targets[("map_switching", "jk78c")].props
        self.assertIn("ignition_coordinator_config_byte", roles["roles"])
        self.assertNotIn("ignition_coordinator_config_byte", roles["symbols"])
        canonical = m.targets[("map_switching", "7mfk")].props
        self.assertEqual(
            canonical["families"]["fuel_compensation_main"], SymbolKey("7mfk", "tbl", 0x0000A29A)
        )
        self.assertEqual(
            canonical["symbols"]["ignition_lookup"], SymbolKey("7mfk", "fn", 0x00026230)
        )
        self.assertEqual(
            m.targets[("can_telemetry", "7mfk")].props["symbols"]["mailbox_data"],
            SymbolKey("7mfk", "reg", 0xFFFFDC48),
        )

    def test_a_correspondence_row_without_a_profile_key_enters_requires(self):
        m = model()
        target = m.targets[("map_switching", "1nd")]
        required = {m.meaning_of(key).key for key in target.props["requires"]}
        self.assertEqual(
            required,
            {
                "over_run_channel_multiplier/tbl",
                "rev_fuel_cut_delay/ram",
                "rev_fuel_cut_selector/ram",
                "rev_fuel_cut_state/ram",
                "rev_fuel_cut_state_machine/fn",
                "rev_limit_fuel_cut_delay_calibration/tbl",
            },
        )
        self.assertLessEqual(set(target.props["requires"]), set(target.needs()))
        self.assertIn(target.props["families"]["over_run_fuel_cut"], target.needs())

    def test_rows_give_notes_bases_variants_and_unsupported_entries(self):
        m = model()
        runtime = m.targets[("runtime", "jk78c")].props
        self.assertEqual(sorted(runtime["notes"]), sorted(profiles.RUNTIME_KEYS[3:11]))
        self.assertEqual(sorted(runtime["basis"]), ["free_ram", "free_rom"])
        can = m.targets[("can_telemetry", "jk78c")].props
        self.assertEqual(sorted(can["notes"]), sorted(profiles.CAN_KEYS))
        self.assertEqual(sorted(can["basis"]), ["can", "telemetry"])
        self.assertEqual(
            m.targets[("can_telemetry", "7mfk")].props["feedback_payload_offset"], 0x20
        )
        maps = m.targets[("map_switching", "1nd")].props
        self.assertIn(
            {"symbol": SymbolKey("1nd", "tbl", 0x0000A2C0), "variant": "alternate"},
            maps["variants"],
        )
        unsupported = {m.meaning_of(item["symbol"]).key for item in maps["unsupported"]}
        self.assertIn("exhaust_cvtc_target/tbl", unsupported)
        self.assertTrue(maps["note"])
        # The allocation rows give the canonical runtime envelope.
        self.assertEqual(
            m.targets[("runtime", "7mfk")].props,
            {
                "injected_rom_start": "000d2108",
                "injected_rom_end": "000d6000",
                "injected_ram_start": "ffff5d00",
                "injected_ram_end": "ffff6000",
            },
        )

    def test_a_later_feature_states_its_hook_text_in_its_target(self):
        m = model()
        word = SymbolKey("1nd", "hook", 0x0002B398)
        self.assertEqual(
            profiles.row_item(m.symbols[word], "the word")[1]["note"],
            "Literal call target identifies the exact startup initializer",
        )
        self.assertNotIn(
            "note", m.targets[("map_switching", "1nd")].props["hooks"]["startup_initializer"]
        )
        entry = m.targets[("can_telemetry", "1nd")].props["hooks"]["startup_state_clear"]
        self.assertEqual(
            (entry["hook"], entry["note"]),
            (word, "Telemetry clear can chain from the startup literal"),
        )


class DefinitionAdapterTest(unittest.TestCase):
    def test_a_table_and_axis_operand_gives_a_symbol_of_each_kind(self):
        m = model()
        for kind in ("tbl", "axis"):
            meaning = m.meaning_of(SymbolKey("7mfk", kind, 0x0000E98E))
            self.assertIs(meaning, m.meaning_of(SymbolKey("jk00d", kind, 0x000104A2)))
            self.assertIs(meaning, m.meaning_of(SymbolKey("jk00c", kind, 0x00010492)))
        self.assertIsNot(
            m.meaning_of(SymbolKey("7mfk", "tbl", 0x0000E98E)),
            m.meaning_of(SymbolKey("7mfk", "axis", 0x0000E98E)),
        )

    def test_the_function_kind_is_the_kind_of_the_row_evidence(self):
        m = model()
        symbol = m.symbols[SymbolKey("jk00d", "axis", 0x000104A2)]
        state, item = definitions.row_item(symbol)
        assert item is not None
        self.assertEqual(
            (state, item["kind"], item["to"]), (definitions.HOMOLOGOUS, "l0", "7mfk:0000e98e")
        )
        self.assertIsNone(match.verify(m, symbol, item))

    @pytest.mark.slow
    def test_a_reviewed_target_is_an_anchor_of_the_source_meaning(self):
        m = model()
        meaning = m.meaning_of(SymbolKey("7mfk", "tbl", 0x0000B43A))
        self.assertEqual(meaning.name, "intake_cvtc_target")
        self.assertEqual(meaning.symbols["jk00d"].address, 0x0000B7CE)
        self.assertIn(
            {"kind": "l0", "supports": "identity"},
            [
                {key: item[key] for key in ("kind", "supports")}
                for item in meaning.symbols["jk00d"].evidence
            ],
        )

    def test_an_unsupported_row_states_its_reason(self):
        m = model()
        self.assertEqual(
            m.meaning_of(SymbolKey("7mfk", "tbl", 0x0000AB4A)).statuses["1nd"].state, "absent"
        )
        for source, targets in (
            (0xA9AA, (("1nd", 0xA7D0), ("1me3b", 0xA704))),
            (0x12552, (("1nd", 0x13F0A), ("1me3b", 0x13CE6))),
        ):
            meaning = m.meaning_of(SymbolKey("7mfk", "tbl", source))
            for layout, address in targets:
                self.assertIs(m.meaning_of(SymbolKey(layout, "tbl", address)), meaning)
                self.assertNotIn(layout, meaning.statuses)
        inert = m.meaning_of(SymbolKey("7mfk", "tbl", 0x0000991A))
        self.assertEqual(inert.symbols["1nd"].address, 0x00009880)
        omitted = m.targets[("definitions", "1nd")].props["omitted"]
        self.assertIn(SymbolKey("1nd", "tbl", 0x00009880), [item["symbol"] for item in omitted])

    def test_projections_give_the_image_entries_of_the_definitions_target(self):
        m = model()
        target = m.targets[("definitions", "1nd")]
        self.assertEqual(target.status, "supported")
        self.assertEqual(sorted(target.props["images"]), ["1ND0A", "1ND3B", "JU66B"])
        self.assertEqual(
            target.props["images"]["1ND3B"]["switch"],
            {"developer_immobilizer": "00008668", "cruise_control_switch": "00008a11"},
        )
        self.assertEqual(
            [item["variant"] for item in target.props["variants"]], ["default", "default"]
        )
        self.assertEqual([issue for issue in m.issues if issue.check == "schema"], [])


class InterpFilesTest(unittest.TestCase):
    """The interpolation facts that the entity files own from stage 3."""

    def test_a_kernel_entry_inside_a_function_names_the_function_and_the_offset(self):
        m = model()
        interp = m.meaning_of(SymbolKey("7mfk", "fn", 0x000263F4)).props["interp"]
        self.assertEqual(
            {key: value for key, value in interp.items() if key != "kernel"},
            {"access": "implicit", "offset": 4, "cols": 16, "step": 4096},
        )
        kernel = m.meaning_of(interp["kernel"])
        self.assertEqual(interp["kernel"], SymbolKey("7mfk", "fn", 0x00026A60))
        expected = {
            "7mfk": 0x26A60,
            "jk00c": 0x27664,
            "jk00d": 0x27664,
            "1nd": 0x28EA4,
            "1nh0c": 0x27FDC,
            "jk78c": 0x28888,
        }
        self.assertTrue(set(expected) <= set(kernel.symbols))
        for layout, address in expected.items():
            self.assertEqual(kernel.symbols[layout].address, address)
        found = {
            item["key"]
            for item in kernel.symbols["jk00d"].evidence
            if item["kind"] == "interp-contract"
        }
        self.assertEqual(
            found,
            {"00026a60", "00026a64", "00026a74", "00026a7c", "00026a80", "00026a84", "00026a88"},
        )

    def test_a_fused_leaf_keeps_its_own_signature_as_an_override(self):
        m = model()
        meaning = m.meaning_of(SymbolKey("1me3b", "fn", 0x00029BA8))
        self.assertEqual(meaning.key, "ignition_lookup/fn")
        self.assertEqual(meaning.props["interp"]["kernel"], SymbolKey("7mfk", "fn", 0x00026944))
        own = meaning.symbols["1me3b"].props["interp"]
        self.assertEqual(own["kernel"], SymbolKey("1me3b", "fn", 0x00029BA8))
        self.assertEqual(
            {key: value for key, value in own.items() if key != "kernel"},
            {key: value for key, value in meaning.props["interp"].items() if key != "kernel"},
        )
        self.assertNotIn("interp", meaning.symbols["jk00d"].props)

    def test_a_copied_wrapper_carries_its_bytes_and_its_call_of_the_kernel_entry(self):
        m = model()
        symbol = m.symbols[SymbolKey("jk00c", "fn", 0x00026FC0)]
        self.assertIs(symbol.meaning, m.meaning_of(SymbolKey("jk00d", "fn", 0x00026FC0)))
        self.assertEqual(
            [(item["kind"], item["at"], item.get("to")) for item in symbol.evidence],
            [
                ("byte-identical", "jk00c:00026fc0", "jk00d:00026fc0"),
                ("l0", "jk00c:00026fc8", None),
            ],
        )
        found_entry = match.interp_entry(m, symbol)
        assert found_entry is not None
        _, entry = found_entry
        self.assertEqual(match.kernel_calls(m, symbol, entry)[0], 0x00026FC8)
        self.assertTrue(all(source.startswith("kb/fn/") for source in symbol.sources))

    def test_an_unsupported_correspondence_is_an_absent_or_unresolved_status(self):
        meaning = model().meaning_of(SymbolKey("7mfk", "fn", 0x000261B8))
        for layout in ("1nd", "jk78c"):
            status = meaning.statuses[layout]
            self.assertEqual(status.state, "absent")
            self.assertTrue(list(status.evidence))

    def test_the_registries_are_projections_of_the_files(self):
        m = model()
        registries = interp.render_registries(m)
        correspondences = interp.render_correspondences(m)
        self.assertEqual(set(registries), set(interp.owners(m)))
        core_registries = {
            f"defs/registries/{name}"
            for name in (
                "1EK7A.interp.csv",
                "1ME3B.interp.csv",
                "1ND0A.interp.csv",
                "1NH0C.interp.csv",
                "JK00D.interp.csv",
                "JK08A.interp.csv",
                "JK78C.interp.csv",
            )
        }
        core_correspondences = {
            f"defs/registries/{name}"
            for name in (
                "JK08A-1ME3B.interp-correspondence.csv",
                "JK08A-1ND0A.interp-correspondence.csv",
                "JK08A-1NH0C.interp-correspondence.csv",
                "JK08A-JK00D.interp-correspondence.csv",
                "JK08A-JK78C.interp-correspondence.csv",
            )
        }
        self.assertTrue(core_registries <= set(registries))
        self.assertTrue(core_correspondences <= set(correspondences))
        self.assertTrue(all(path.startswith("defs/registries/") for path in correspondences))
        for path, text in registries.items():
            with self.subTest(path=path):
                self.assertEqual((repo.ROOT / path).read_text(encoding="utf-8"), text)
        self.assertNotIn(interp, adapters.ADAPTERS)


if __name__ == "__main__":
    unittest.main()
