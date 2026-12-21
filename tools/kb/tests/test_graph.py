import os
import tempfile
import unittest
from functools import cache
from pathlib import Path
from typing import Any, cast
from unittest import mock
from unittest.mock import Mock

import pytest
from kb.model import Builder, SymbolKey

from kb import compile as kb_compile
from kb import fingerprint, graph, l0graph, names, read, repo, values


def model():
    return kb_compile.cached(repo.ROOT)


@cache
def l0(layout_id):
    m = model()
    layout = m.layouts[layout_id]
    return l0graph.l0_rows(layout, m.spaces[layout.mcu])


def accesses(rows, func, location):
    return {
        access["props"]["producer"]: access["props"]
        for access in rows["accesses"]
        if (access["from"], access["to"]) == (func, location)
    }


@pytest.mark.slow
class L0RowsTest(unittest.TestCase):
    def test_functions_and_calls_follow_the_l0_files(self):
        rows = l0("7mfk")
        entry = next(row for row in rows["functions"] if row["key"] == "7mfk:00026740")
        self.assertEqual(
            (entry["address"], entry["producer"], entry["src"]),
            (0x26740, "l0", "l0/7mfk/funcs.csv"),
        )
        self.assertIn("shape_sha256", entry)
        call = next(
            row
            for row in rows["calls"]
            if (row["from"], row["to"]) == ("7mfk:00000e14", "7mfk:00000e9a")
        )
        self.assertEqual(call["props"]["sites"], [0xE30])

    def test_a_pool_literal_and_its_paired_load_are_accesses_of_both_producers(self):
        found = accesses(l0("jk00d"), "jk00d:0004a430", "jk00d:ffff1034")
        self.assertEqual(found["l0"]["modes"], ["literal", "read"])
        self.assertIn({"site": 0x4A62A, "mode": "literal", "pool": 0x4A6FC}, found["l0"]["sites"])
        self.assertEqual(found["derived"]["modes"], ["load"])
        site = found["derived"]["sites"][0]
        self.assertEqual(
            (site["site"], site["literal"], site["pool"], site["base"]),
            (0x4A62E, 0xFFFF1034, 0x4A6FC, "r10"),
        )

    def test_a_rom_pointer_reference_is_an_l0_access(self):
        found = accesses(l0("7mfk"), "7mfk:0004d2a6", "7mfk:0000a4aa")
        self.assertIn({"site": 0x4D464, "mode": "param"}, found["l0"]["sites"])

    def test_a_census_copy_operand_is_a_copy_access_of_the_calling_function(self):
        found = accesses(l0("7mfk"), "7mfk:00068cb8", "7mfk:000237ac")
        self.assertEqual(set(found), {"census"})
        self.assertEqual(
            (found["census"]["modes"], found["census"]["src"]), (["copy"], "census-copies")
        )
        site = found["census"]["sites"][0]
        self.assertEqual(
            (site["site"], site["mode"], site["operand"], site["wrapper"]),
            (0x68D3A, "copy", "r4", 0x26370),
        )

    def test_a_census_operand_of_another_kind_is_no_census_access(self):
        found = accesses(l0("7mfk"), "7mfk:0004d2a6", "7mfk:0000a4aa")
        self.assertNotIn("census", found)

    def test_every_access_ends_at_a_location_of_a_space(self):
        rows = l0("7mfk")
        locations = {row["key"]: row for row in rows["locations"]}
        self.assertTrue(all(access["to"] in locations for access in rows["accesses"]))
        self.assertEqual({row["space"] for row in rows["locations"]}, {"rom", "ram", "io"})
        self.assertEqual(locations["7mfk:ffff106a"]["producer"], "l0")

    def test_graph_projections_strip_heavy_fields_while_l0_rows_retains_them(self):
        rows = l0("7mfk")
        self.assertNotIn("shared_ram", rows)
        full_fn = next(row for row in rows["functions"] if row["key"] == "7mfk:00026740")
        for key in l0graph.FUNCTION_OMIT:
            self.assertIn(key, full_fn)
        compact_fns = l0graph.graph_functions(rows["functions"])
        self.assertEqual(len(compact_fns), len(rows["functions"]))
        compact_fn = next(row for row in compact_fns if row["key"] == "7mfk:00026740")
        for key in l0graph.FUNCTION_OMIT:
            self.assertNotIn(key, compact_fn)
        self.assertEqual(
            (compact_fn["address"], compact_fn["size"], compact_fn["instructions"]),
            (full_fn["address"], full_fn["size"], full_fn["instructions"]),
        )

        compact_accesses = cast("list[dict[str, Any]]", l0graph.graph_accesses(rows["accesses"]))
        self.assertEqual(len(compact_accesses), len(rows["accesses"]))
        self.assertTrue(
            all(
                "sites" not in row["props"]
                and "src" not in row["props"]
                and "modes" in row["props"]
                and "producer" in row["props"]
                for row in compact_accesses
            )
        )
        self.assertTrue(any(row["props"]["modes"] == ["literal"] for row in compact_accesses))
        self.assertTrue(
            any(
                "read_mask" in row["props"] and "write_mask" in row["props"]
                for row in compact_accesses
            )
        )
        self.assertTrue(all("sites" in row["props"] for row in rows["accesses"]))

    def test_access_sites_cache_matches_l0_rows_accesses_exactly(self):
        rows = l0("7mfk")
        expected = {}
        for access in rows["accesses"]:
            func = int(access["from"].rsplit(":", 1)[1], 16)
            loc = int(access["to"].rsplit(":", 1)[1], 16)
            bucket = expected.setdefault(loc, {}).setdefault(func, set())
            for site in access["props"]["sites"]:
                bucket.add((site["site"], site["mode"]))
        expected = {
            loc: {func: tuple(sorted(pairs)) for func, pairs in sorted(funcs.items())}
            for loc, funcs in sorted(expected.items())
        }
        m = model()
        layout = m.layouts["7mfk"]
        spaces = m.spaces[layout.mcu]

        # Cold 3-input build matches l0_rows()["accesses"] without touching disk cache.
        cold = l0graph._build_access_sites(layout, spaces, repo.ROOT)
        self.assertEqual(cold, expected)

        # Warm-on-sync write_access_sites -> access_sites hits disk cache without rebuilding.
        l0graph.write_access_sites(layout, spaces, rows["accesses"])
        l0graph.access_sites.cache_clear()
        with mock.patch.object(
            l0graph,
            "_build_access_sites",
            side_effect=AssertionError("should hit cache"),
        ):
            warm = l0graph.access_sites("7mfk")
        self.assertEqual(warm, expected)

        # Verify read.accessors reconstructs sites from the cache when Cypher omits a.sites.
        sample_loc = 0xFFFF106A
        sample_rows = [
            {
                "function": access["from"],
                "address": int(access["from"].rsplit(":", 1)[1], 16),
                "producer": access["props"]["producer"],
                "modes": access["props"]["modes"],
                "symbol": None,
            }
            for access in rows["accesses"]
            if access["to"] == f"7mfk:{sample_loc:08x}"
        ]
        mock_graph = Mock()
        mock_graph.run.return_value = sample_rows
        entries = read.accessors(mock_graph, "7mfk", sample_loc)
        self.assertTrue(entries)
        for entry in entries:
            want = {}
            for site_addr, mode in expected[sample_loc][entry["address"]]:
                want.setdefault(site_addr, set()).add(read.MODE_NAMES.get(mode, mode))
            self.assertEqual(entry["sites"], want)


class L0CompactionTest(unittest.TestCase):
    def test_graph_functions_and_accesses_strip_omitted_keys_only(self):
        fns = [
            {
                "key": "7mfk:00001000",
                "layout": "7mfk",
                "address": 0x1000,
                "size": 16,
                "thunk": False,
                "external": False,
                "instructions": 8,
                "exact_sha256": "aa",
                "mnemonic_sha256": "bb",
                "shape_sha256": "cc",
                "producer": "l0",
                "src": "l0/7mfk/funcs.csv",
            }
        ]
        self.assertEqual(
            l0graph.graph_functions(fns),
            [
                {
                    "key": "7mfk:00001000",
                    "layout": "7mfk",
                    "address": 0x1000,
                    "size": 16,
                    "thunk": False,
                    "external": False,
                    "instructions": 8,
                    "producer": "l0",
                    "src": "l0/7mfk/funcs.csv",
                }
            ],
        )
        self.assertIn("exact_sha256", fns[0])

        accs = [
            {
                "from": "7mfk:00001000",
                "to": "7mfk:ffff1000",
                "props": {
                    "modes": ["read", "write"],
                    "sites": [{"site": 0x1004, "mode": "read"}],
                    "producer": "l0",
                    "src": "l0/7mfk/function_references.csv",
                    "read_mask": 0x04,
                    "write_mask": 0x08,
                },
            },
            {
                "from": "7mfk:00001000",
                "to": "7mfk:ffff1004",
                "props": {
                    "modes": ["literal"],
                    "sites": [{"site": 0x1008, "mode": "literal", "pool": 0x1020}],
                    "producer": "l0",
                    "src": "l0/7mfk/function_references.csv",
                },
            },
        ]
        self.assertEqual(
            l0graph.graph_accesses(accs),
            [
                {
                    "from": "7mfk:00001000",
                    "to": "7mfk:ffff1000",
                    "props": {
                        "modes": ["read", "write"],
                        "producer": "l0",
                        "read_mask": 0x04,
                        "write_mask": 0x08,
                    },
                },
                {
                    "from": "7mfk:00001000",
                    "to": "7mfk:ffff1004",
                    "props": {"modes": ["literal"], "producer": "l0"},
                },
            ],
        )
        self.assertIn("sites", accs[0]["props"])

    def test_read_accessors_keeps_inline_mock_sites(self):
        mock_graph = Mock()
        mock_graph.run.return_value = [
            {
                "function": "mock:00001000",
                "address": 0x1000,
                "producer": "l0",
                "modes": ["read"],
                "sites": [{"site": 0x1004, "mode": "read"}],
                "symbol": None,
            }
        ]
        entries = read.accessors(mock_graph, "mock", 0xFFFF1000)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["modes"], {"load"})
        self.assertEqual(entries[0]["sites"], {0x1004: {"load"}})

    def test_access_sites_bypasses_disk_and_lru_when_dependencies_are_patched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            l0_dir = root / "l0" / "syn"
            l0_dir.mkdir(parents=True)
            rom_path = root / "rom-images" / "SYN.bin"
            rom_path.parent.mkdir(parents=True)
            rom = bytearray(0x2000)
            rom[0x1004:0x1006] = (0x6010).to_bytes(2, "big")  # mov.b @r1,r0
            rom_path.write_bytes(bytes(rom))
            digest = repo.sha256_file(rom_path)
            (root / "rom-images" / "roms.csv").write_text(
                f"path,rom,sha256\nSYN.bin,SYN,{digest}\n",
                encoding="utf-8",
            )
            (l0_dir / "manifest.toml").write_text(
                f'layout = "syn"\nimage = "SYN"\nimage_sha256 = "{digest}"\n',
                encoding="utf-8",
            )
            (l0_dir / "function_ranges.csv").write_text(
                "func_addr,start,len\n00001000,00001000,8\n",
                encoding="utf-8",
            )
            (l0_dir / "function_references.csv").write_text(
                "func_addr,ins_addr,ref_addr,ref_type\n00001000,00001004,ffff1000,read\n",
                encoding="utf-8",
            )
            fake_layout = repo.Layout("syn", "fam", "hr", "SH7058", "SYN", ("SYN",), has_l0=True)
            fake_cfg = {
                "mcu": {
                    "SH7058": {
                        "rom": ["00000000", "00100000"],
                        "ram": ["ffff0000", "ffffc000"],
                        "io": ["ffffc000", "100000000"],
                    }
                }
            }
            with (
                mock.patch.object(l0graph.repo, "layout", return_value=fake_layout),
                mock.patch.object(l0graph.repo, "config", return_value=fake_cfg),
                mock.patch.object(l0graph.derive, "literal_pairs", return_value=()),
                mock.patch.object(l0graph, "census_copies", return_value={}),
            ):
                found = l0graph.access_sites("syn", root=root)
            self.assertEqual(found, {0xFFFF1000: {0x1000: ((0x1004, "read"),)}})
            self.assertFalse((root / l0graph.CACHE / "syn.access-sites.pickle").exists())

    def test_access_sites_key_reads_kernels_from_manifest_without_config_census(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            l0_dir = root / "l0" / "syn"
            l0_dir.mkdir(parents=True)
            (root / "rom-images").mkdir(parents=True)
            rom_path = root / "rom-images" / "SYN.bin"
            rom_path.write_bytes(b"\x00" * 16)
            digest = repo.sha256_file(rom_path)
            (root / "rom-images" / "roms.csv").write_text(
                f"path,rom,sha256\nSYN.bin,SYN,{digest}\n",
                encoding="utf-8",
            )
            (l0_dir / "manifest.toml").write_text(
                '[census]\nkernels = ["00001234"]\n',
                encoding="utf-8",
            )
            (l0_dir / "function_references.csv").write_text("h\n", encoding="utf-8")
            (l0_dir / "function_ranges.csv").write_text("h\n", encoding="utf-8")
            (l0_dir / "accessors.1234.csv").write_text("h\n", encoding="utf-8")
            fake_layout = repo.Layout("syn", "fam", "hr", "SH7058", "SYN", ("SYN",), has_l0=True)
            spaces = {
                "rom": (0, 0x100000),
                "ram": (0xFFFF0000, 0xFFFFC000),
                "io": (0xFFFFC000, 0x100000000),
            }
            key1 = l0graph._access_sites_key(fake_layout, spaces, root)
            (l0_dir / "accessors.1234.csv").write_text("h\nrow\n", encoding="utf-8")
            key2 = l0graph._access_sites_key(fake_layout, spaces, root)
            self.assertNotEqual(key1, key2)


class ClaimRowsTest(unittest.TestCase):
    def test_step_call_order_preserves_repeated_entries(self):
        b = Builder(repo.layouts(), kb_compile.spaces(repo.config()), {}, {})
        source = b.symbol("7mfk", "ram", 0xFFFF1000, "fixture")
        target = b.symbol("7mfk", "ram", 0xFFFF1002, "fixture")
        first = b.symbol("7mfk", "fn", 0x1000, "fixture")
        second = b.symbol("7mfk", "fn", 0x2000, "fixture")
        for key, name in (
            (source, "source"),
            (target, "target"),
            (first, "first"),
            (second, "second"),
        ):
            b.name(key, name, "file", "fixture")
        chain = b.entity("chain", "ordered", "fixture")
        chain.steps = [
            {
                "from": source,
                "to": target,
                "via": [first, second, first],
                "effect": "converts",
                "sign": "positive",
            }
        ]
        compiled = b.finish()
        names.assign(compiled, [])
        rows = cast("dict[Any, Any]", graph.claim_rows(compiled)["entity_links"])
        self.assertEqual(
            [(item["to"], item["props"]["order"]) for item in rows["THROUGH", "Step", "Meaning"]],
            [("first/fn", 1), ("second/fn", 2), ("first/fn", 3)],
        )
        self.assertEqual(rows["FROM", "Step", "Meaning"][0]["to"], "source/ram")
        self.assertEqual(rows["TO", "Step", "Meaning"][0]["to"], "target/ram")

    def test_meanings_symbols_and_links(self):
        rows = cast("dict[str, Any]", graph.claim_rows(model()))
        self.assertEqual(len(rows["has"]), len(rows["symbols"]))
        self.assertEqual(set(rows["links"]), set(rows["symbol_links"]))
        self.assertTrue(all(kind.isupper() for kind in rows["links"]))
        writer = next(
            row for row in rows["symbol_links"]["WRITER"] if row["from"] == "7mfk-ffff106a/ram"
        )
        self.assertEqual(
            (writer["to"], writer["props"]["layout"], writer["props"]["producer"]),
            ("7mfk-00020dfe/fn", "7mfk", "derived"),
        )
        symbol = next(row for row in rows["symbols"] if row["key"] == "7mfk-00020dfe/fn")
        self.assertEqual((symbol["layout"], symbol["address"]), ("7mfk", 0x20DFE))

    def test_a_required_meaning_without_a_symbol_or_a_status_is_unknown(self):
        rows = cast("dict[str, Any]", graph.claim_rows(model()))
        unknown = {
            (row["from"], row["to"]): row["props"]
            for row in rows["statuses"]
            if row["props"]["state"] == "unknown"
        }
        required = model().required()
        self.assertTrue(set(unknown) <= set(required))
        self.assertTrue(
            all(props["required"] == sorted(required[pair]) for pair, props in unknown.items())
        )
        claimed = {
            (row["from"], row["to"])
            for row in rows["statuses"]
            if row["props"]["producer"] == "claim"
        }
        self.assertEqual(set(required) - set(unknown), set(required) & claimed)
        requires = rows["entity_links"][("REQUIRES", "Entity", "Entity")]
        self.assertIn(
            {"from": "can_telemetry/feature", "to": "normalized_load_raw/field"},
            [{"from": row["from"], "to": row["to"]} for row in requires],
        )

    def test_the_requires_of_targets_reach_their_meanings_with_their_layouts(self):
        m = model()
        rows = cast("dict[str, Any]", graph.claim_rows(m))
        requires = {
            row["to"]: row["props"]["layouts"]
            for row in rows["entity_links"][("REQUIRES", "Entity", "Meaning")]
            if row["from"] == "definitions/feature"
        }
        expected = sorted(
            layout
            for (feature, layout), target in m.targets.items()
            if feature == "definitions"
            and any(
                (meaning := m.meaning_of(key)) is not None
                and meaning.key == "intake_cvtc_target/tbl"
                for key in target.needs()
            )
        )
        self.assertEqual(requires["intake_cvtc_target/tbl"], expected)
        self.assertTrue({"1ek7a", "1me3b", "1nd", "jk00c", "jk00d", "jk78c"} <= set(expected))
        targets = [row for row in rows["targets"] if row["from"] == "definitions/feature"]
        self.assertTrue(targets and all("requires" not in row["props"] for row in targets))

    def test_the_key_tables_roles_hooks_and_requires_of_targets_are_required(self):
        m = model()
        rows = cast("dict[str, Any]", graph.claim_rows(m))
        requires = {
            (row["from"], row["to"]): row["props"]["layouts"]
            for row in rows["entity_links"][("REQUIRES", "Entity", "Meaning")]
            if "layouts" in row["props"]
        }
        self.assertEqual(
            requires[("map_switching/feature", "rev_fuel_cut_state/ram")], ["1me3b", "1nd", "jk78c"]
        )
        self.assertIn("7mfk", requires[("map_switching/feature", "over_run_fuel_cut/tbl")])
        self.assertIn("7mfk", requires[("rolling_launch/feature", "fuel_inhibit/ram")])
        for (feature, layout), target in m.targets.items():
            for key in target.needs():
                meaning = m.meaning_of(key)
                if meaning is not None and meaning.name:
                    self.assertIn(layout, requires[(f"{feature}/feature", meaning.key)])

    def test_values_become_storable(self):
        stored = values.properties(
            {
                "to": SymbolKey("7mfk", "fn", 0x26740),
                "empty": [],
                "none": None,
                "set": {"b", "a"},
                "nested": [{"x": None}],
            }
        )
        self.assertEqual(stored, {"to": "7mfk-00026740/fn", "set": ["a", "b"], "nested": [{}]})


class ReadOnlyTest(unittest.TestCase):
    def test_write_clauses_are_refused_and_reads_pass(self):
        refused = [
            "MATCH (n) SET n.x = 1",
            "match (n) detach delete n",
            "CREATE INDEX ON :X(y)",
            "FREE MEMORY",
            "LOAD CSV FROM '/x' WITH HEADER AS row RETURN row",
            "MERGE (n:X {key: 1})",
        ]
        for query in refused:
            self.assertIsNotNone(graph.refusal(query), query)
        passed = [
            "MATCH (n:Meaning) RETURN n.storage AS storage",
            "RETURN {set: 1}",
            "RETURN 'CREATE (n)' AS text // DELETE",
            "CALL pagerank.get() YIELD node RETURN node",
        ]
        for query in passed:
            self.assertIsNone(graph.refusal(query), query)
        self.assertIsNotNone(graph.refusal("CALL x.write()", {"x.write"}))


@unittest.skipUnless(
    os.environ.get("KB_TEST_BOLT"), "set KB_TEST_BOLT to a scratch Memgraph server to run the load"
)
class LoadTest(unittest.TestCase):
    """Loads the whole model, about a minute, into the server of KB_TEST_BOLT,
    which the test clears."""

    def test_a_load_writes_meta_last_and_a_second_load_changes_nothing(self):
        os.environ["KB_BOLT"] = os.environ["KB_TEST_BOLT"]
        m = model()
        fp = fingerprint.compute()
        with graph.Graph() as session:
            summary = graph.load(session, m, fp, full=True, log=lambda text: None)
            self.assertEqual(
                set(summary), {*(f"l0 {layout}" for layout in m.layouts), "claims", "at"}
            )
            self.assertFalse(graph.stale(graph.meta(session), fp))
            self.assertEqual(graph.load(session, m, fp, log=lambda text: None), {})

            def verified(data, fn):
                return session.run(
                    "MATCH (:Symbol {key: $data})-[r:WRITER]->(:Symbol {key: $fn}) "
                    "RETURN r.verified AS verified",
                    data=data,
                    fn=fn,
                )[0]["verified"]

            # A direct store verifies a writer; a block copy loads only the
            # destination address and needs indirect evidence.
            self.assertTrue(verified("7mfk-ffff1072/ram", "7mfk-0003e1da/fn"))
            self.assertFalse(verified("7mfk-ffff106a/ram", "7mfk-00020dfe/fn"))


if __name__ == "__main__":
    unittest.main()
