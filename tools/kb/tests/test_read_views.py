import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar, cast
from unittest import mock

from kb.answer import tokens
from kb.refs import Ref
from kb.repo import KbError

from kb import cli, mcp, read


class GapStore:
    """Required meanings unavailable: two telemetry sources of 1nd, one
    with a search and one absent, and one meaning a symbol of the family
    requires on jk00c."""

    L0 = "0123456789abcdef"
    FEATURE: ClassVar[Any] = [
        {
            "feature": "can_telemetry",
            "layout": "1nd",
            "field": "normalized_load_raw/field",
            "meaning": "normalized_load/ram",
            "current": L0,
            "status": {
                "state": "unresolved",
                "method": "masked-match",
                "target": "7mfk:0003bd1c",
                "count": 0,
                "l0": L0,
            },
        },
        {
            "feature": "can_telemetry",
            "layout": "1nd",
            "field": "knock_timing_state_raw/field",
            "meaning": "knock_timing_state/ram",
            "current": L0,
            "status": {
                "state": "absent",
                "evidence": [
                    {"kind": "registry"},
                    {"kind": "l0", "supports": "identity", "at": "1nd:0004d464"},
                ],
            },
        },
        {
            "feature": "can_telemetry",
            "layout": "jk78c",
            "field": "request_flow_raw/field",
            "meaning": "request_flow/ram",
            "current": "fedcba9876543210",
            "status": {
                "state": "unresolved",
                "method": "trace",
                "target": "request_flow/ram/7mfk",
                "count": 0,
                "l0": L0,
            },
        },
    ]
    FAMILY: ClassVar[Any] = [
        {
            "feature": "family",
            "layout": "jk00c",
            "field": None,
            "meaning": "astute-toad/tbl",
            "current": L0,
            "status": {"state": "unknown", "required": ["family"]},
        }
    ]

    def __init__(self, feature=None, family=None):
        self.feature = list(self.FEATURE) if feature is None else feature
        self.family = list(self.FAMILY) if family is None else family

    def run(self, query, **params):
        if "slug: $feature" in query:
            return (
                [{"key": "can_telemetry/feature"}] if params["feature"] == "can_telemetry" else []
            )
        rows = self.feature if ":REQUIRES]" in query else self.family
        return [
            dict(row)
            for row in rows
            if params.get("layout") in (None, row["layout"])
            and params.get("feature") in (None, row["feature"])
        ]


class GapsTest(unittest.TestCase):
    def test_a_feature_on_a_layout_lists_its_fields_by_status(self):
        answer = read.gaps(GapStore(), "can_telemetry", "1nd")
        self.assertEqual(
            answer.text(),
            (
                "can_telemetry on 1nd: 2 required meanings unavailable\n"
                "unresolved: 1\n"
                "  normalized_load_raw/field  normalized_load/ram  masked-match  7mfk:0003bd1c  "
                "count 0\n"
                "absent: 1\n"
                "  knock_timing_state_raw/field  knock_timing_state/ram  l0  1nd:0004d464\n"
            ),
        )

    def test_a_filled_role_is_available_and_an_unsupported_source_states_its_note(self):
        # The target fills the role of the knock branch field with another
        # meaning, and it lists the exhaust target source, which has a symbol
        # on the layout, as unsupported: as in matrix.unavailable, the first
        # field is available and the second is unavailable.
        store = GapStore(
            feature=[
                {**GapStore.FEATURE[0], "filled": False, "unsupported": []},
                {
                    "feature": "can_telemetry",
                    "layout": "1nd",
                    "field": "knock_branch_state_raw/field",
                    "meaning": "masked-inchworm/ram",
                    "current": GapStore.L0,
                    "filled": True,
                    "unsupported": [],
                    "status": {
                        "state": "unresolved",
                        "method": "masked-match",
                        "target": "7mfk:ffff2469",
                        "count": 0,
                        "l0": GapStore.L0,
                    },
                },
                {
                    "feature": "can_telemetry",
                    "layout": "1nd",
                    "field": "exhaust_cvtc_target_raw/field",
                    "meaning": "exhaust_cvtc_target/ram",
                    "current": GapStore.L0,
                    "filled": False,
                    "status": None,
                    "unsupported": ["The candidate has no reviewed producer-consumer binding."],
                },
            ]
        )
        answer = read.gaps(store, "can_telemetry", "1nd")
        self.assertEqual(
            answer.text(),
            (
                "can_telemetry on 1nd: 2 required meanings unavailable\n"
                "unresolved: 1\n"
                "  normalized_load_raw/field  normalized_load/ram  masked-match  7mfk:0003bd1c  "
                "count 0\n"
                "unsupported: 1\n"
                "  exhaust_cvtc_target_raw/field  exhaust_cvtc_target/ram  The candidate has no "
                "reviewed producer-consumer binding.\n"
            ),
        )
        data = cast("dict[str, Any]", answer.data)
        self.assertEqual([gap["state"] for gap in data["gaps"]], ["unsupported", "unresolved"])
        self.assertEqual(
            data["gap_summary"]["states"],
            {"unknown": 0, "unresolved": 1, "absent": 0, "unsupported": 1},
        )

    def test_an_unsupported_entry_precedes_a_filled_role(self):
        row = {
            "field": "f/field",
            "meaning": "m/ram",
            "status": None,
            "filled": True,
            "unsupported": ["note"],
        }
        self.assertEqual(
            read._target_gap(row),
            {
                "field": "f/field",
                "meaning": "m/ram",
                "status": {"state": "unsupported", "note": "note"},
            },
        )

    def test_without_a_feature_the_family_requirements_follow_and_a_stale_search_says_so(self):
        answer = read.gaps(GapStore())
        lines = answer.text().splitlines()
        self.assertEqual(
            lines[0], "4 required meanings unavailable on 3 layouts (can_telemetry 3, family 1)"
        )
        self.assertEqual(lines[1:3], ["unknown: 1", "  jk00c   family  astute-toad/tbl"])
        self.assertIn(
            "  jk78c   can_telemetry  request_flow_raw/field  request_flow/ram  trace  "
            "request_flow/ram/7mfk  count 0  stale",
            lines,
        )
        self.assertEqual(
            [gap["state"] for gap in cast("dict[str, Any]", answer.data)["gaps"]],
            ["absent", "unresolved", "unresolved", "unknown"],
        )

    def test_an_unknown_feature_names_the_search(self):
        with self.assertRaises(read.KbError) as missing:
            read.gaps(GapStore(), "launch_control")
        self.assertEqual(missing.exception.code, 5)


class CensusAxisStore:
    """Census axes of tables with a symbol: a surface row that the note of its
    table cites on two layouts, a row of another surface that no note cites,
    an axis outside table data, and an axis that a symbol holds."""

    INVERSE = "Its census X axis is a row of [[surface/tbl]] that the lookup selects."
    TABLES: ClassVar[Any] = [
        {
            "location": "jk78c:0001552c",
            "table": "inverse/tbl",
            "notes": ["Reciprocal coordinates.", INVERSE],
            "note": None,
        },
        {"location": "jk78c:0000face", "table": "surface/tbl", "notes": None, "note": None},
        {
            "location": "1me3b:000158a6",
            "table": "inverse/tbl",
            "notes": ["Reciprocal coordinates.", INVERSE],
            "note": None,
        },
        {
            "location": "1me3b:0000fa7c",
            "table": "surface/tbl",
            "notes": None,
            "note": ["Primary surface."],
        },
        {
            "location": "jk00c:00011a00",
            "table": "curve/tbl",
            "notes": ["Axis 00011a2e is the next curve."],
            "note": "It cites [[surface/tbl]].",
        },
        {"location": "jk00c:00010492", "table": "surface/tbl", "notes": None, "note": None},
        {
            "location": "jk00c:00012000",
            "table": "gain/tbl",
            "notes": "Cites [[curve/tbl]].",
            "note": None,
        },
    ]
    MAPS: ClassVar[Any] = [
        {
            "layout": "jk78c",
            "map": "0000face",
            "width": 16,
            "height": 16,
            "storage": "uint16",
            "relation": "CENSUS_AXIS_X",
            "axis": "000150aa",
            "points": 16,
            "axis_storage": "uint16",
        },
        {
            "layout": "jk78c",
            "map": "0001552c",
            "width": 16,
            "height": None,
            "storage": "uint16",
            "relation": "CENSUS_AXIS_X",
            "axis": "0000fb0e",
            "points": 16,
            "axis_storage": "uint16",
        },
        {
            "layout": "1me3b",
            "map": "0000fa7c",
            "width": 16,
            "height": 16,
            "storage": "uint16",
            "relation": None,
            "axis": None,
            "points": None,
            "axis_storage": None,
        },
        {
            "layout": "1me3b",
            "map": "000158a6",
            "width": 16,
            "height": None,
            "storage": "uint16",
            "relation": "CENSUS_AXIS_X",
            "axis": "0000fc5c",
            "points": 16,
            "axis_storage": "uint16",
        },
        {
            "layout": "jk00c",
            "map": "00010492",
            "width": 8,
            "height": 8,
            "storage": "uint8",
            "relation": "CENSUS_AXIS_Y",
            "axis": "00013fd9",
            "points": 8,
            "axis_storage": "uint8",
        },
        {
            "layout": "jk00c",
            "map": "00011a00",
            "width": 4,
            "height": None,
            "storage": "uint8",
            "relation": "CENSUS_AXIS_X",
            "axis": "00011a2d",
            "points": 4,
            "axis_storage": "uint8",
        },
        {
            "layout": "jk00c",
            "map": "00012000",
            "width": 4,
            "height": None,
            "storage": "uint8",
            "relation": "CENSUS_AXIS_X",
            "axis": "000104a0",
            "points": 4,
            "axis_storage": "uint8",
        },
        {
            "layout": "jk00c",
            "map": "00012000",
            "width": 4,
            "height": None,
            "storage": "uint8",
            "relation": "CENSUS_AXIS_Y",
            "axis": "00011a01",
            "points": 4,
            "axis_storage": "uint8",
        },
        {
            "layout": "jk00c",
            "map": "00013000",
            "width": 4,
            "height": None,
            "storage": "uint8",
            "relation": "CENSUS_AXIS_X",
            "axis": "00013100",
            "points": 4,
            "axis_storage": "uint8",
        },
    ]
    HELD: ClassVar[Any] = [
        "jk78c:0001552c",
        "jk78c:0000face",
        "jk78c:000150aa",
        "1me3b:000158a6",
        "1me3b:0000fa7c",
        "jk00c:00011a00",
        "jk00c:00010492",
        "jk00c:00012000",
        "jk00c:00013fd9",
    ]

    def __init__(self):
        self.queries = []

    def run(self, query, **params):
        self.queries.append((query, params))

        def chosen(layout):
            return params["layout"] in (None, layout)

        if query == read.CENSUS_TABLES:
            return [dict(row) for row in self.TABLES if chosen(row["location"].split(":")[0])]
        if query == read.HELD_LOCATIONS:
            return [{"location": key} for key in self.HELD if chosen(key.split(":")[0])]
        if query == read.CENSUS_MAPS:
            return [dict(row) for row in self.MAPS if chosen(row["layout"])]
        raise AssertionError(query)


class CensusAxesTest(unittest.TestCase):
    def test_axes_inside_another_table_precede_the_others(self):
        answer = read.census_axes(CensusAxisStore())
        self.assertEqual(
            answer.text(),
            (
                "5 census axes of tables with a symbol hold no symbol on 3 layouts "
                "(4 inside another table)\n"
                "inside another table: 4\n"
                "  1me3b   0000fc5c  x  16 uint16  inverse/tbl  in surface/tbl  "
                f"{CensusAxisStore.INVERSE}\n"
                "  jk00c   000104a0  x  4 uint8  gain/tbl  in surface/tbl  "
                "no note of the table cites it\n"
                "  jk00c   00011a01  y  4 uint8  gain/tbl  in curve/tbl  Cites [[curve/tbl]].\n"
                "  jk78c   0000fb0e  x  16 uint16  inverse/tbl  in surface/tbl  "
                f"{CensusAxisStore.INVERSE}\n"
                "outside other tables: 1\n"
                "  jk00c   00011a2d  x  4 uint8  curve/tbl\n"
            ),
        )
        self.assertEqual(
            [
                (row["layout"], row["axis"], row["within"], row["reason"] is not None)
                for row in cast("dict[str, Any]", answer.data)["census_axes"]
            ],
            [
                ("1me3b", "0000fc5c", ["surface/tbl"], True),
                ("jk00c", "000104a0", ["surface/tbl"], False),
                ("jk00c", "00011a01", ["curve/tbl"], True),
                ("jk78c", "0000fb0e", ["surface/tbl"], True),
                ("jk00c", "00011a2d", [], False),
            ],
        )

    def test_a_layout_restricts_the_query_and_drops_the_layout_column(self):
        store = CensusAxisStore()
        answer = read.census_axes(store, "jk78c")
        self.assertEqual([params for _, params in store.queries], [{"layout": "jk78c"}] * 3)
        self.assertEqual(
            answer.text().splitlines(),
            [
                (
                    "on jk78c: 1 census axes of tables with a symbol hold no symbol "
                    "(1 inside another table)"
                ),
                "inside another table: 1",
                f"  0000fb0e  x  16 uint16  inverse/tbl  in surface/tbl  {CensusAxisStore.INVERSE}",
            ],
        )

    def test_an_unknown_layout_is_refused(self):
        with self.assertRaises(KbError) as refused:
            read.census_axes(CensusAxisStore(), "nolayout")
        self.assertEqual(refused.exception.code, 2)

    def test_census_axes_take_neither_a_feature_nor_the_catalog(self):
        parser = cli.build_parser()
        for extra in (["--feature", "can_telemetry"], ["--catalog"]):
            args = parser.parse_args(["gaps", "--census-axes", *extra])
            with self.assertRaises(KbError) as refused:
                cli.command_gaps(args)
            self.assertEqual(refused.exception.code, 2)


class BriefStore(GapStore):
    uri = "bolt://fixture"

    def __init__(self, rows=None, family=None, degrees=None):
        super().__init__(feature=rows, family=family)
        self.degrees = degrees or {}

    def run(self, query, **params):
        result = []
        if ":REQUIRES]" in query or "$family IN r.required" in query:
            result = super().run(query, **params)
        elif "count(r) AS degree" in query:
            result = [{"key": key, "degree": self.degrees.get(key, 0)} for key in params["keys"]]
        elif "RETURN m" in query and ":Meta" in query:
            result = [{"m": {"fingerprint": "fixture", "commit": "fixture"}}]
        elif "count(c) AS n" in query:
            result = [{"n": 0}]
        elif "r.state AS state" in query:
            grouped = {}
            unique = {(row["meaning"], row["layout"]): row for row in self.feature + self.family}
            for row in unique.values():
                key = row["layout"], (row["status"] or {}).get("state", "unknown")
                grouped[key] = grouped.get(key, 0) + 1
            result = [
                {"layout": layout, "state": state, "n": count}
                for (layout, state), count in grouped.items()
            ]
        elif "state: 'unresolved'" in query:
            result = [
                {
                    "key": row["meaning"],
                    "layout": row["layout"],
                    "l0": row["status"].get("l0"),
                    "current": row["current"],
                }
                for row in self.feature + self.family
                if (row["status"] or {}).get("state") == "unresolved"
            ]
        return result


class StaleBriefStore(BriefStore):
    """Unresolved statuses whose search ran on an earlier L0 of the layout."""

    def __init__(self, stale):
        super().__init__(family=[])
        self.stale = stale

    def run(self, query, **params):
        if "state: 'unresolved'" in query:
            return [dict(row) for row in self.stale]
        return super().run(query, **params)


class BriefTest(unittest.TestCase):
    def brief(self, source):
        with (
            mock.patch.object(
                read.repo,
                "layouts",
                return_value={
                    key: mock.Mock(family="fixture") for key in ("1nd", "jk78c", "jk00c")
                },
            ),
            mock.patch.object(read, "bench", return_value={"question": []}),
            mock.patch.object(read.spec, "table", return_value=[]),
        ):
            return read.brief(source)

    def test_totals_equal_gaps_when_all_missing_bindings_are_unresolved_or_absent(self):
        source = BriefStore(family=[])
        full = read.gaps(source)
        brief = self.brief(source)
        self.assertEqual(brief.data["gaps"], full.data["gaps"])
        self.assertEqual(brief.data["gap_summary"], full.data["gap_summary"])
        self.assertEqual(
            brief.data["gap_summary"]["states"],
            {"unknown": 0, "unresolved": 2, "absent": 1, "unsupported": 0},
        )
        self.assertIn("open gaps: 3 required meanings unavailable on 2 layouts\n", brief.text())
        self.assertIn("  by feature: can_telemetry 3\n", brief.text())
        self.assertIn("  by layout: 1nd 2, jk78c 1\n", brief.text())
        self.assertIn(
            "  by state: unknown 0, unresolved 2, absent 1, unsupported 0\n", brief.text()
        )

    def test_stale_searches_are_counted_per_layout_and_listed_in_the_data(self):
        def stale(count):
            return [
                {
                    "key": f"stale_{n}/tbl",
                    "layout": ("jk78c", "1nd")[n % 2],
                    "l0": "0123456789abcdef",
                    "current": "fedcba9876543210",
                }
                for n in range(count)
            ]

        current = {
            "key": "current/tbl",
            "layout": "1nd",
            "l0": "fedcba9876543210",
            "current": "fedcba9876543210",
        }
        few = self.brief(StaleBriefStore([*stale(2), current]))
        many = self.brief(StaleBriefStore([*stale(90), current]))
        self.assertEqual(len(few.text().splitlines()), len(many.text().splitlines()))
        self.assertIn(
            "stale searches: 90; pending candidates: 0\n"
            "  by layout: 1nd 45, jk78c 45\n"
            "  kb brief --json lists each search under stale\n",
            many.text(),
        )
        self.assertNotIn("stale_0/tbl", many.text())
        self.assertEqual(
            sorted(row["key"] for row in many.data["stale"]),
            sorted(f"stale_{n}/tbl" for n in range(90)),
        )
        self.assertIn(
            "stale searches: 0; pending candidates: 0\n  none\n",
            self.brief(StaleBriefStore([current])).text(),
        )

    def test_feature_impact_precedes_degree_and_the_sample_keeps_complete_totals(self):
        row = GapStore.FEATURE[0]
        rows = [
            {**row, "meaning": "multi/ram"},
            {**row, "meaning": "multi/ram", "feature": "definitions", "field": None},
        ]
        rows += [
            {**row, "meaning": f"single_{n}/ram", "feature": "definitions", "field": None}
            for n in range(6)
        ]
        degrees = {f"single_{n}/ram": 1000 for n in range(6)}
        degrees["astute-toad/tbl"] = 9999
        source = BriefStore(rows, degrees=degrees)
        answer = self.brief(source)
        self.assertEqual(answer.data["gap_summary"], read.gaps(source).data["gap_summary"])
        self.assertEqual(answer.data["gap_summary"]["total"], 9)
        self.assertEqual(len(answer.data["gaps"]), 9)
        ranked = answer.data["gap_priorities"]
        self.assertEqual(len(ranked), 5)
        self.assertEqual(ranked[0]["meaning"], "multi/ram")
        self.assertEqual(ranked[0]["features"], ["can_telemetry", "definitions"])
        self.assertEqual(ranked[0]["fields"], ["normalized_load_raw/field"])
        self.assertNotIn("astute-toad/tbl", [item["meaning"] for item in ranked])


class EvidenceTest(unittest.TestCase):
    def test_items_that_differ_in_at_share_a_line(self):
        items = [
            {"kind": "l0", "supports": "identity", "at": f"7mfk:{address:08x}"}
            for address in (0x4D464, 0x4D468)
        ]
        items.append(
            {
                "kind": "trace",
                "supports": "identity",
                "to": "7mfk-000261b8/fn",
                "relies": "structure",
            }
        )
        lines = read.evidence_lines(items, {"7mfk-000261b8/fn": "puffin/fn/7mfk-000261b8"})
        self.assertEqual(
            lines,
            [
                "l0  supports identity  at 7mfk:0004d464 0004d468",
                "trace  supports identity  to puffin/fn/7mfk-000261b8  relies structure",
            ],
        )


class ShowStore:
    """The symbols of one meaning as `kb show` reads them, without links,
    statuses, steps, or roles."""

    def __init__(self, symbols):
        self.symbols = symbols

    def run(self, query, **params):
        if "-[:HAS]->(s:Kb:Symbol) RETURN s.key AS key" in query:
            return [{"key": node["key"]} for node in self.symbols]
        if "-[:HAS]->(s:Kb:Symbol) RETURN s " in query:
            return [{"s": node} for node in self.symbols]
        return []


class ShowTest(unittest.TestCase):
    """A meaning whose symbol on jk00c states a note of its own."""

    MEANING: ClassVar[Any] = {"key": "demo/ram", "kind": "ram", "home": "7mfk", "level": "code"}
    SYMBOLS: ClassVar[Any] = [
        {
            "key": "7mfk-ffff1980/ram",
            "name": "demo",
            "kind": "ram",
            "layout": "7mfk",
            "address": 0xFFFF1980,
        },
        {
            "key": "jk00c-ffff19e6/ram",
            "name": "demo",
            "kind": "ram",
            "layout": "jk00c",
            "address": 0xFFFF19E6,
            "note": ["The third load lies at offset 0x21c."],
        },
    ]

    def show(self):
        ref = Ref("meaning", self.MEANING)
        with mock.patch.object(read.refs, "resolve", return_value=ref):
            return read.show(ShowStore(self.SYMBOLS), "demo/ram")

    def test_a_symbol_note_follows_the_line_of_its_symbol(self):
        lines = self.show().text().splitlines()
        start = lines.index("layouts")
        self.assertEqual(
            lines[start + 1 : start + 4],
            [
                "  7mfk   demo/ram/7mfk-ffff1980  code",
                "  jk00c  demo/ram/jk00c-ffff19e6  code",
                "         note: The third load lies at offset 0x21c.",
            ],
        )

    def test_the_mcp_tool_returns_the_text_of_the_command(self):
        ref, session = Ref("meaning", self.MEANING), contextlib.nullcontext(ShowStore(self.SYMBOLS))
        with (
            mock.patch.object(cli.reader, "graph_session", return_value=session),
            mock.patch.object(read.refs, "resolve", return_value=ref),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["show", "demo/ram", "--no-sync"]), 0)
            code, text = mcp.run("show", {"ref": "demo/ram", "no_sync": True})
        self.assertEqual((code, text), (0, out.getvalue()))
        self.assertIn("         note: The third load lies at offset 0x21c.\n", text)

    def test_a_symbol_note_counts_toward_the_budget(self):
        answer = self.show()
        full = answer.text()
        cut = answer.text(budget=tokens(full) - 10)
        self.assertTrue(cut.startswith("TRUNCATED: "))
        self.assertNotIn("note: The third load", cut)


class RawStore:
    """The symbols of one meaning as `kb raw` reads them."""

    def __init__(self, symbols):
        self.symbols = symbols

    def run(self, query, **params):
        if "-[:HAS]->(s:Kb:Symbol)" in query:
            return [{"s": node} for node in self.symbols]
        return []


class RawTest(unittest.TestCase):
    """A meaning whose file states its home symbol on 7mfk and whose symbol
    on 1nd a registry of curated names states."""

    FILE = 'name = "demo"\nkind = "fn"\n\n[[symbol]]\nlayout = "7mfk"\naddress = 0xc338a\n'
    MEANING: ClassVar[Any] = {
        "key": "demo/fn",
        "kind": "fn",
        "home": "7mfk",
        "src": ["kb/fn/demo.toml", "tools/ghidra/symbols/1nd.csv"],
    }
    HOME: ClassVar[Any] = {
        "name": "demo",
        "kind": "fn",
        "layout": "7mfk",
        "address": 0xC338A,
        "src": ["kb/fn/demo.toml"],
    }
    CURATED: ClassVar[Any] = {
        "name": "demo",
        "kind": "fn",
        "layout": "1nd",
        "address": 0x11363C,
        "src": ["tools/ghidra/symbols/1nd.csv"],
    }

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        for name, text in {
            "kb/fn/demo.toml": self.FILE,
            "kb/names.csv": "layout,kind,address,name,former\n"
            "7mfk,ram,000c338a,other-name,\n1nd,fn,0011363c,old-name,\n",
            "tools/ghidra/symbols/1nd.csv": "# Curated function names\naddr,name,note\n"
            "0011363c,demo,init\n00200000,next,\n",
        }.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def raw(self, ref):
        store = RawStore([self.HOME, self.CURATED])
        with mock.patch.object(read.refs, "resolve", return_value=ref):
            return read.raw(store, "demo", self.root)

    def test_a_meaning_shows_its_file_and_the_registry_rows_of_its_symbols(self):
        answer = self.raw(Ref("meaning", self.MEANING))
        self.assertEqual(answer.data["files"], {"kb/fn/demo.toml": self.FILE})
        self.assertEqual(
            answer.data["records"],
            [
                "  kb/names.csv:1: layout,kind,address,name,former",
                "  kb/names.csv:3: 1nd,fn,0011363c,old-name,",
                "  tools/ghidra/symbols/1nd.csv:2: addr,name,note",
                "  tools/ghidra/symbols/1nd.csv:3: 0011363c,demo,init",
            ],
        )
        lines = answer.text().splitlines()
        self.assertEqual(lines[:3], ["demo/fn", "--- kb/fn/demo.toml", 'name = "demo"'])
        self.assertIn("--- registry rows", lines)

    def test_a_symbol_shows_the_file_of_its_meaning_and_its_own_rows(self):
        answer = self.raw(Ref("symbol", self.HOME, self.MEANING, "7mfk", 0xC338A))
        self.assertEqual(answer.data["ref"], "demo/fn/7mfk-000c338a")
        self.assertEqual(answer.data["files"], {"kb/fn/demo.toml": self.FILE})
        self.assertEqual(answer.data["records"], [])

    def test_a_record_without_file_or_row_says_so(self):
        lone = {"name": "lone", "kind": "ram", "layout": "7mfk", "address": 0xFFFF8000, "src": []}
        answer = self.raw(Ref("symbol", lone, {"key": "lone/ram", "src": []}, "7mfk", 0xFFFF8000))
        self.assertEqual(
            answer.text().splitlines(),
            ["lone/ram/7mfk-ffff8000", "  no file or registry row states it"],
        )

    def test_a_location_holds_no_record(self):
        with self.assertRaises(KbError) as location:
            self.raw(Ref("location", layout="7mfk", address=0x8000))
        self.assertEqual(location.exception.code, 5)


if __name__ == "__main__":
    unittest.main()
