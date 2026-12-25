import csv
import io
import unittest
from typing import Any, cast

from kb import compile as kb_compile
from kb import ledger_projection, repo, tokens

MANUAL = repo.config()["tokens"]["manual"]
ARCHIVE_PATH = (
    "git:archive/stock-proofs-2026-10-26:tools/mapkit/tests/test_candidate_identity_paths.py"
)
ARCHIVE_TEST = f"test:{ARCHIVE_PATH}#test_749bc_direct_lookup_and_arbitration"
EXPLICIT = (
    "indirect_base:0004ec9e+2",
    "indirect_base:0004ec9e+0x2",
    "indirect_base:0004ec9e+002",
    "indirect_base:0004ec9e+0",
    "test:tools/kb/tests/test_tokens.py#test_a_dependency_names_address_offset_and_property",
    "test:.checks/test_contract.py#_fixture_2",
)
INVALID_EXPLICIT = (
    "indirect_base:0004ec9e",
    "indirect_base:0004ec9e+-2",
    "indirect_base:0004ec9e+0x-2",
    "indirect_base:0004ec9e+",
    "indirect_base:004ec9e+2",
    "indirect_base:0004EC9E+2",
    "indirect_base:0004ec9e+0X2",
    "indirect_base:0004ec9e+2@structural",
    "indirect_base:0004ec9e+2+4",
    "indirect_base:7mfk:0004ec9e+2",
    "indirect_base:0004ec9e+2.0",
    "indirect_base:0004ec9e+٢",
    "test:/tmp/test_gate.py#test_path",
    "test:../test_gate.py#test_path",
    "test:tools/../test_gate.py#test_path",
    "test:./test_gate.py#test_path",
    "test:tools/./test_gate.py#test_path",
    "test:tools//test_gate.py#test_path",
    "test:C:/test_gate.py#test_path",
    "test:tools\\\\test_gate.py#test_path",
    "test:~/test_gate.py#test_path",
    "test:tools/test gate.py#test_path",
    "test:tools/test_gate.py#",
    "test:tools/test_gate.py#test_path()",
    "test:tools/test_gate.py#Suite.test_path",
    "test:tools/test_gate.py#1test_path",
    "test:tools/test_gate.py#class",
    "test:tools/test_gate.py#test_path#other",
    "test:tools/test_gate.py#test_path@structural",
    "test:tools/test_gate.txt#test_path",
    "test:tools/%2e%2e/test_gate.py#test_path",
    "test:tools/test_gate.py\x00#test_path",
)


class GrammarTest(unittest.TestCase):
    def test_archive_test_round_trip_retains_passive_locator_and_function(self):
        from kb import match

        item = {
            "kind": "test",
            "path": ARCHIVE_PATH,
            "key": "test_749bc_direct_lookup_and_arbitration",
        }
        text = ledger_projection.terminal(cast("Any", None), cast("Any", None), item)
        self.assertEqual(text, ARCHIVE_TEST)
        [token] = tokens.parse(text)
        self.assertEqual(tokens.evidence(token, "7mfk", MANUAL), item)
        self.assertEqual(tokens.canonical(text), text)
        self.assertTrue(match.passive(item))
        self.assertEqual(match.rank(item), -1)

    def test_archive_test_keeps_the_python_path_and_function_refusals(self):
        for invalid in INVALID_EXPLICIT:
            if not invalid.startswith("test:"):
                continue
            text = "test:git:archive/stock-proofs-2026-10-26:" + invalid.removeprefix("test:")
            with self.subTest(text=text), self.assertRaises(tokens.TokenError):
                tokens.parse(text)

    def test_archive_test_refuses_malformed_git_locators(self):
        for value in (
            "git::file.py#test_path",
            "git:bad..tag:file.py#test_path",
            "git:tag.lock:file.py#test_path",
            "git:tag:file.py",
            "git:tag:file.py#test_path#other",
        ):
            text = "test:" + value
            with self.subTest(text=text), self.assertRaises(tokens.TokenError):
                tokens.parse(text)

    def test_a_dependency_names_address_offset_and_property(self):
        [token] = tokens.parse("base:ffff128c+0x10@structural")
        self.assertEqual(
            (token.role, token.address, token.offset, token.relies),
            ("base", 0xFFFF128C, 0x10, "structure"),
        )
        [token] = tokens.parse(" consumer:0003b75c@contract_conf ")
        self.assertEqual((token.address, token.offset, token.relies), (0x3B75C, None, "contract"))

    def test_malformed_tokens_are_refused(self):
        for text in (
            "writes:ffff1000",
            "writes:ffff100@structural",
            "wave",
            "unknown:1",
            "from_map:00012000@confidence",
            "site:00020000@level",
            "site:00020000;site:00020000",
            "spec:",
        ):
            with self.subTest(text=text), self.assertRaises(tokens.TokenError):
                tokens.parse(text)

    def test_explicit_terminals_have_no_dependency_and_map_to_complete_items(self):
        for text in EXPLICIT:
            with self.subTest(text=text):
                [token] = tokens.parse(text)
                self.assertIsNone(token.address)
                self.assertIsNone(token.offset)
                self.assertIsNone(token.relies)
                item = tokens.evidence(token, "7mfk", MANUAL)
                if token.role == "indirect_base":
                    self.assertEqual(
                        item,
                        {
                            "kind": "indirect",
                            "at": "7mfk:0004ec9e",
                            "mode": "base",
                            "value": 0 if text.endswith("+0") else 2,
                        },
                    )
                else:
                    path, key = token.value.split("#")
                    self.assertEqual(item, {"kind": "test", "path": path, "key": key})

    def test_explicit_terminal_grammar_rejects_unsafe_or_incomplete_values(self):
        for text in INVALID_EXPLICIT:
            with self.subTest(text=text), self.assertRaises(tokens.TokenError):
                tokens.parse(text)
        for text in EXPLICIT:
            with (
                self.subTest(duplicate=text),
                self.assertRaisesRegex(tokens.TokenError, "duplicate"),
            ):
                tokens.parse(f"{text}; {text}")

    def test_terminal_tokens_map_to_evidence_kinds(self):
        def mapped(text):
            [token] = tokens.parse(text)
            return tokens.evidence(token, "7mfk", MANUAL)

        self.assertEqual(mapped("site:0004d464"), {"kind": "l0", "at": "7mfk:0004d464"})
        self.assertEqual(
            mapped("rom_const:00011cb5=0x04080c20"),
            {"kind": "rom-bytes", "at": "7mfk:00011cb5", "value": "0x04080c20"},
        )
        self.assertEqual(mapped("rom_const:128"), {"kind": "rom-bytes", "value": "128"})
        self.assertEqual(
            mapped("spec:(168-128)*0.5=20"), {"kind": "arithmetic", "value": "(168-128)*0.5=20"}
        )
        self.assertEqual(mapped("spec:esm-ec179-tp1-depressed-lt-4.75v")["kind"], "manual")
        self.assertEqual(mapped("spec:sh7058-hw-pfdr")["kind"], "manual")
        self.assertEqual(mapped("spec:sh2-decode"), {"kind": "spec", "key": "sh2-decode"})
        self.assertEqual(
            mapped("spec:hardware-results:main_fuel_cut.vehicle_2026_09_21"),
            {"kind": "hardware", "key": "main_fuel_cut.vehicle_2026_09_21"},
        )
        self.assertEqual(
            mapped("registry:defs/registries/JK08A.interp.csv"),
            {"kind": "registry", "path": "defs/registries/JK08A.interp.csv"},
        )
        self.assertEqual(mapped("registry:Knock Slice Map")["value"], "Knock Slice Map")
        self.assertIsNone(mapped("wave:3"))


class RenderedLedgerTokensTest(unittest.TestCase):
    def test_every_rendered_ledger_cell_parses_and_maps_arithmetic_equations(self):
        rendered = ledger_projection.render(kb_compile.cached())
        cells = 0
        for path, text in rendered.items():
            if not path.startswith("defs/registries/JK08A."):
                continue
            for row in csv.DictReader(io.StringIO(text)):
                for column in tokens.SUPPORTS:
                    cell = row.get(column) or ""
                    if not cell:
                        continue
                    cells += 1
                    for token in tokens.parse(cell):
                        if token.role != "spec":
                            continue
                        item = tokens.evidence(token, "7mfk", MANUAL)
                        assert item is not None
                        self.assertEqual(
                            item["kind"] == "arithmetic", "=" in token.value, token.text
                        )
        self.assertGreater(cells, 2000)


if __name__ == "__main__":
    unittest.main()
