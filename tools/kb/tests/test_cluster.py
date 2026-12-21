import unittest
from types import SimpleNamespace
from typing import Any, cast

import pytest
from kb.repo import KbError

from kb import checks, cli, cluster, mcp, reader


class ClusterHelpersTest(unittest.TestCase):
    def test_normalize_block_ref(self):
        self.assertEqual(
            cluster.normalize_block_ref("ignition-timing"),
            ("ignition_timing/block", "ignition_timing"),
        )
        self.assertEqual(
            cluster.normalize_block_ref("ignition_timing/block"),
            ("ignition_timing/block", "ignition_timing"),
        )

    def test_rank_coordinators_prefers_call_roots_and_higher_out_degree(self):
        addrs = [0x1000, 0x1020, 0x1040, 0x1060]
        calls = [(0x1040, 0x1000), (0x1040, 0x1020), (0x1020, 0x1060)]
        ordered = cluster.rank_coordinators(addrs, calls, {0x1000: 5, 0x1060: 1})
        self.assertEqual(ordered[0], 0x1040)
        self.assertEqual(ordered[1], 0x1020)

    def test_cluster_label_extracts_shared_domain_tokens(self):
        label = cluster.cluster_label(
            [
                "ignition_shuffle_damping_entry_gate",
                "ignition_shuffle_damping_permit_update",
                "ignition_shuffle_phase1_retard_builder",
            ],
            "ignition_shuffle_damping_entry_gate",
            "ignition_timing",
        )
        self.assertEqual(label, "shuffle_damping")


class ClusterMockGraphTest(unittest.TestCase):
    def _mock_graph(self, *, has_procedure=True):
        class FakeGraph:
            def run(self, query, **params):
                result = []
                if "MATCH (b:Kb:Entity {kind: 'block'})" in query:
                    if params["key"] == "demo_blk/block":
                        result = [
                            {
                                "key": "demo_blk/block",
                                "name": None,
                                "title": "Demo block",
                                "home": "7mfk",
                                "summary": "Demo",
                            }
                        ]
                elif "CALL mg.procedures()" in query:
                    if has_procedure:
                        result = [{"name": params["name"], "is_write": False}]
                elif "kind: 'fn'" in query and "collect(DISTINCT" in query:
                    result = [
                        {
                            "address": 0x1000,
                            "meaning": "demo_coord/fn",
                            "name": "demo_coord",
                            "symbol_name": "demo_coord",
                            "maps": [
                                {"address": 0x9000, "meaning": "demo_tbl/tbl", "name": "demo_tbl"}
                            ],
                        },
                        {
                            "address": 0x1020,
                            "meaning": "demo_worker/fn",
                            "name": "demo_worker",
                            "symbol_name": "demo_worker",
                            "maps": [],
                        },
                        {
                            "address": 0x1040,
                            "meaning": "demo_alone/fn",
                            "name": "demo_alone",
                            "symbol_name": "demo_alone",
                            "maps": [],
                        },
                    ]
                elif "-[:CALL]->" in query and "NOT b.address IN" not in query:
                    result = [{"caller": 0x1000, "callee": 0x1020}]
                elif "space: 'ram'" in query and "total_funcs" in query:
                    result = [
                        {
                            "address": 0xFFFF247C,
                            "symbol_key": "7mfk-ffff247c/ram",
                            "meaning_key": "shared_flags/ram",
                            "name": "shared_flags",
                            "unit": "bitfield",
                            "summary": "",
                            "width": 1,
                            "total_funcs": 30,
                            "rw_funcs": 30,
                            "literal_only": 0,
                            "rw_blocks": 10,
                        },
                        {
                            "address": 0xFFFF1071,
                            "symbol_key": "7mfk-ffff1071/ram",
                            "meaning_key": "coolant/ram",
                            "name": "coolant",
                            "unit": "degC",
                            "summary": "",
                            "width": 1,
                            "total_funcs": 80,
                            "rw_funcs": 80,
                            "literal_only": 0,
                            "rw_blocks": 20,
                        },
                        {
                            "address": 0xFFFF3000,
                            "symbol_key": "7mfk-ffff3000/ram",
                            "meaning_key": "demo_signal/ram",
                            "name": "demo_signal",
                            "unit": "deg",
                            "summary": "",
                            "width": 2,
                            "total_funcs": 2,
                            "rw_funcs": 2,
                            "literal_only": 0,
                            "rw_blocks": 1,
                        },
                    ]
                elif "a.modes AS modes" in query and "f.address IN $addrs" in query:
                    result = [
                        {"func_addr": 0x1000, "ram_addr": 0xFFFF3000, "modes": ["write"]},
                        {"func_addr": 0x1020, "ram_addr": 0xFFFF3000, "modes": ["read"]},
                        {"func_addr": 0x1000, "ram_addr": 0xFFFF247C, "modes": ["write"]},
                        {"func_addr": 0x1040, "ram_addr": 0xFFFF247C, "modes": ["read"]},
                        {"func_addr": 0x1000, "ram_addr": 0xFFFF1071, "modes": ["read"]},
                    ]
                elif (
                    "community_detection.get_subgraph" in query
                    or "leiden_community_detection.get_subgraph" in query
                ):
                    result = [
                        {"address": 0x1000, "community": 7},
                        {"address": 0x1020, "community": 7},
                        {"address": 0x1040, "community": -1},
                    ]
                return result

        return FakeGraph()

    def test_block_clusters_clean_subgraph_and_excludes_flag_and_bus(self):
        ans = cluster.block(self._mock_graph(), "demo-blk", "7mfk")
        data = cast("dict[str, Any]", ans.data)
        self.assertEqual(data["function_count"], 3)
        self.assertEqual(len(data["clusters"]), 1)
        self.assertEqual(data["clusters"][0]["coordinators"][0]["name"], "demo_coord")
        self.assertEqual(len(data["clusters"][0]["maps"]), 1)
        self.assertEqual([item["name"] for item in data["isolated"]], ["demo_alone"])
        self.assertEqual(data["excluded_carriers"], {"bus": 1, "flag_byte": 1})
        self.assertEqual(data["bus_signals"][0]["name"], "coolant")

    def test_missing_block_and_missing_procedure_exit_codes(self):
        with self.assertRaises(KbError) as err:
            cluster.block(self._mock_graph(), "no-such-block", "7mfk")
        self.assertEqual(err.exception.code, 5)
        with self.assertRaises(KbError) as err:
            cluster.block(self._mock_graph(has_procedure=False), "demo-blk", "7mfk")
        self.assertEqual(err.exception.code, 6)

    def test_mcp_schema_exposes_cluster_and_include_flags(self):
        tools = {tool["name"]: tool["inputSchema"] for tool in mcp.tools(cli.build_parser())}
        self.assertIn("kb_cluster", tools)
        cl = tools["kb_cluster"]
        self.assertEqual(cl["required"], ["block"])
        self.assertEqual(cl["properties"]["algorithm"]["enum"], ["louvain", "leiden"])
        self.assertEqual(cl["properties"]["resolution"]["type"], "number")
        self.assertEqual(cl["properties"]["include_flags"]["type"], "boolean")
        self.assertEqual(cl["properties"]["include_bus"]["type"], "boolean")
        self.assertEqual(
            mcp.argv(
                "cluster",
                {
                    "block": "ignition-timing",
                    "algorithm": "leiden",
                    "resolution": 0.1,
                    "auto": True,
                },
            ),
            [
                "cluster",
                "ignition-timing",
                "--algorithm",
                "leiden",
                "--resolution",
                "0.1",
                "--auto",
            ],
        )
        self.assertEqual(cl["properties"]["auto"]["type"], "boolean")
        self.assertEqual(tools["kb_impact"]["properties"]["include_flags"]["type"], "boolean")
        self.assertEqual(tools["kb_path"]["properties"]["include_flags"]["type"], "boolean")


class SubblockCheckTest(unittest.TestCase):
    def _model(self, subblocks):
        stage = SimpleNamespace(
            kind="stage",
            slug="control",
            key="control/stage",
            props={"title": "Control", "lane": "flow", "summary": "Control"},
            refs={},
            sources={"kb/stage/control.toml"},
        )
        block = SimpleNamespace(
            kind="block",
            slug="demo",
            key="demo/block",
            props={"title": "Demo", "summary": "Demo", "subblock": subblocks},
            refs={"stage": [("stage", "control")]},
            sources={"kb/block/demo.toml"},
        )
        fn_a = SimpleNamespace(
            key="fn_a/fn",
            name="fn_a",
            kind="fn",
            props={"block": "demo/block"},
            home="7mfk",
            symbols={},
            sources={"kb/fn/fn_a.toml"},
        )
        fn_b = SimpleNamespace(
            key="fn_b/fn",
            name="fn_b",
            kind="fn",
            props={"block": "other/block"},
            home="7mfk",
            symbols={},
            sources={"kb/fn/fn_b.toml"},
        )
        other = SimpleNamespace(
            kind="block",
            slug="other",
            key="other/block",
            props={"title": "Other", "summary": "Other"},
            refs={"stage": [("stage", "control")]},
            sources={"kb/block/other.toml"},
        )
        return SimpleNamespace(
            entities={
                ("stage", "control"): stage,
                ("block", "demo"): block,
                ("block", "other"): other,
            },
            meanings=[fn_a, fn_b],
            layouts={},
            symbols={},
            root=None,
        )

    def test_valid_and_invalid_subblocks(self):
        ok = self._model(
            [{"id": "group_a", "title": "Group A", "summary": "A", "members": ["fn_a/fn"]}]
        )
        self.assertEqual(checks.blocks(ok), [])
        bad = self._model(
            [
                {"id": "Bad-ID", "title": "", "members": ["fn_a/fn", "fn_b/fn"]},
                {"id": "group_dup", "title": "Dup", "members": ["fn_a/fn"]},
            ]
        )
        messages = [issue.message for issue in checks.blocks(bad)]
        self.assertTrue(any("semantic name" in msg for msg in messages))
        self.assertTrue(any("non-empty title" in msg for msg in messages))
        self.assertTrue(any("belongs to" in msg for msg in messages))
        self.assertTrue(any("more than one subblock" in msg for msg in messages))


@pytest.mark.graph
class LiveClusterGraphTest(unittest.TestCase):
    def test_large_blocks_partition_cleanly_and_deterministically(self):
        with reader.graph_session() as g:
            curated = cast("dict[str, Any]", cluster.block(g, "ignition-timing", "7mfk").data)
            auto_first = cast(
                "dict[str, Any]", cluster.block(g, "ignition-timing", "7mfk", auto=True).data
            )
            auto_second = cast(
                "dict[str, Any]", cluster.block(g, "ignition-timing", "7mfk", auto=True).data
            )
            fcl = cast("dict[str, Any]", cluster.block(g, "fuel-closed-loop", "7mfk").data)
            inj_out = cast("dict[str, Any]", cluster.block(g, "injector-output", "7mfk").data)
            jk78c_ign = cast("dict[str, Any]", cluster.block(g, "ignition-timing", "jk78c").data)
            jk78c_af = cast("dict[str, Any]", cluster.block(g, "airflow-load", "jk78c").data)
            vvel_1nd = cast("dict[str, Any]", cluster.block(g, "vvel", "1nd").data)
            fc_jk00d = cast("dict[str, Any]", cluster.block(g, "fuel-cut", "jk00d").data)
        self.assertTrue(curated["curated"])
        self.assertEqual(curated["isolated"], [])
        self.assertEqual(sum(c["size"] for c in curated["clusters"]), curated["function_count"])
        self.assertFalse(auto_first["curated"])
        self.assertEqual(auto_first, auto_second)
        self.assertGreaterEqual(len(auto_first["clusters"]), 4)
        self.assertEqual(
            sum(c["size"] for c in auto_first["clusters"]) + len(auto_first["isolated"]),
            auto_first["function_count"],
        )
        self.assertGreater(auto_first["excluded_carriers"].get("flag_byte", 0), 0)
        self.assertGreater(auto_first["excluded_carriers"].get("bus", 0), 0)
        self.assertTrue(fcl["curated"])
        self.assertEqual(sum(c["size"] for c in fcl["clusters"]), fcl["function_count"])
        # Cross-ROM curated subblocks cover VQ37/8MFK/SH7059 functions with zero isolated entries.
        for cross in (jk78c_ign, jk78c_af, vvel_1nd, fc_jk00d):
            self.assertTrue(cross["curated"])
            self.assertEqual(cross["isolated"], [])
            self.assertEqual(sum(c["size"] for c in cross["clusters"]), cross["function_count"])
        # Small uncurated block falls back cleanly to deterministic MAGE auto-clusters.
        self.assertFalse(inj_out["curated"])
        self.assertGreaterEqual(len(inj_out["clusters"]), 3)
