import shutil
import subprocess
import unittest
from pathlib import Path

import pytest

from tools.romviz import graph_atlas

ROOT = Path(__file__).resolve().parents[3]


class RomvizClusterExportTest(unittest.TestCase):
    def test_app_html_and_architecture_js_wire_carrier_and_cluster_controls(self):
        html = (ROOT / "tools/romviz/app.html").read_text(encoding="utf-8")
        js = (ROOT / "tools/romviz/architecture.js").read_text(encoding="utf-8")
        for elem_id in ("arch-clusters", "arch-flags", "arch-bus"):
            self.assertIn(f'id="{elem_id}"', html)
            self.assertIn(f'"{elem_id}"', js)
        if shutil.which("node") is not None:
            result = subprocess.run(
                ["node", "--check", str(ROOT / "tools/romviz/architecture.js")],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_synthetic_knowledge_exports_carrier_roles_and_clusters(self):
        rows = {
            "fingerprint": "synthetic",
            "layouts": [{"key": "7mfk", "l0": "abc"}],
            "images": [{"image": "JK08A", "layout": "7mfk"}],
            "entities": [
                {
                    "key": "control/stage",
                    "kind": "stage",
                    "title": "Control",
                    "lane": "flow",
                    "order": 1,
                },
                {
                    "key": "demo_blk/block",
                    "kind": "block",
                    "title": "Demo",
                    "home": "7mfk",
                    "order": 1,
                },
            ],
            "entity_refs": [
                {"from": "demo_blk/block", "kind": "STAGE", "to": "control/stage"},
            ],
            "meanings": [
                {
                    "key": "fn_a/fn",
                    "kind": "fn",
                    "name": "fn_a",
                    "block": "demo_blk/block",
                    "home": "7mfk",
                },
                {
                    "key": "fn_b/fn",
                    "kind": "fn",
                    "name": "fn_b",
                    "block": "demo_blk/block",
                    "home": "7mfk",
                },
                {
                    "key": "fn_c/fn",
                    "kind": "fn",
                    "name": "fn_c",
                    "block": "demo_blk/block",
                    "home": "7mfk",
                },
                {
                    "key": "fn_d/fn",
                    "kind": "fn",
                    "name": "fn_d",
                    "block": "demo_blk/block",
                    "home": "7mfk",
                },
                {"key": "bus_rpm/ram", "kind": "ram", "name": "bus_rpm", "home": "7mfk"},
                {"key": "flag_x/ram", "kind": "ram", "name": "flag_x", "home": "7mfk"},
            ],
            "symbols": [
                {
                    "meaning": "fn_a/fn",
                    "props": {
                        "key": "7mfk-00010000/fn",
                        "layout": "7mfk",
                        "kind": "fn",
                        "address": 0x10000,
                        "name": "fn_a",
                    },
                },
                {
                    "meaning": "fn_b/fn",
                    "props": {
                        "key": "7mfk-00010020/fn",
                        "layout": "7mfk",
                        "kind": "fn",
                        "address": 0x10020,
                        "name": "fn_b",
                    },
                },
                {
                    "meaning": "fn_c/fn",
                    "props": {
                        "key": "7mfk-00010040/fn",
                        "layout": "7mfk",
                        "kind": "fn",
                        "address": 0x10040,
                        "name": "fn_c",
                    },
                },
                {
                    "meaning": "fn_d/fn",
                    "props": {
                        "key": "7mfk-00010060/fn",
                        "layout": "7mfk",
                        "kind": "fn",
                        "address": 0x10060,
                        "name": "fn_d",
                    },
                },
                {
                    "meaning": "bus_rpm/ram",
                    "props": {
                        "key": "7mfk-ffff11bc/ram",
                        "layout": "7mfk",
                        "kind": "ram",
                        "address": 0xFFFF11BC,
                        "name": "bus_rpm",
                    },
                },
                {
                    "meaning": "flag_x/ram",
                    "props": {
                        "key": "7mfk-ffff247c/ram",
                        "layout": "7mfk",
                        "kind": "ram",
                        "address": 0xFFFF247C,
                        "name": "flag_x",
                    },
                },
            ],
            "carriers": {
                "7mfk": {
                    0xFFFF11BC: {"address": 0xFFFF11BC, "role": "bus"},
                    0xFFFF247C: {"address": 0xFFFF247C, "role": "flag_byte"},
                },
            },
            "clusters": {
                ("7mfk", "demo-blk"): {
                    "clusters": [
                        {
                            "id": "c1",
                            "slug": "alpha",
                            "label": "Alpha",
                            "curated": False,
                            "isolated": False,
                            "members": [0x10000, 0x10020],
                            "coordinators": [0x10000],
                        },
                        {
                            "id": "c2",
                            "slug": "beta",
                            "label": "Beta",
                            "curated": False,
                            "isolated": False,
                            "members": [0x10040, 0x10060],
                            "coordinators": [0x10040],
                        },
                    ],
                    "isolated": [],
                    "bus_signals": [0xFFFF11BC],
                },
            },
        }
        kn = graph_atlas.Knowledge(rows)
        exported = kn.model("7mfk", "JK08A").export()
        nodes = {n["id"]: n for n in exported["nodes"]}
        self.assertEqual(nodes["signal:ffff11bc"]["meta"]["carrierRole"], "bus")
        self.assertEqual(nodes["signal:ffff247c"]["meta"]["carrierRole"], "flag_byte")
        blk = exported["blocks"][0]
        self.assertEqual([c["id"] for c in blk["clusters"]], ["c1", "c2"])
        self.assertEqual(len(blk["busSignals"]), 1)


@pytest.mark.graph
class LiveRomvizClusterTest(unittest.TestCase):
    def test_jk08a_large_blocks_export_clusters_and_carrier_roles(self):
        kn = graph_atlas.snapshot()
        exported = kn.model("7mfk", "JK08A").export()
        nodes = exported["nodes"]
        roles = {n.get("meta", {}).get("carrierRole") for n in nodes if n["kind"] == "signal"}
        self.assertTrue({"flag_byte", "bus", "struct_base", "shared", "private"}.issubset(roles))
        by_id = {b["id"]: b for b in exported["blocks"]}
        ign = by_id["ignition-timing"]
        self.assertGreaterEqual(len(ign.get("clusters", [])), 6)
        self.assertTrue(all(cl["curated"] for cl in ign["clusters"]))
        self.assertGreater(len(ign.get("busSignals", [])), 0)
        # Every function member of ignition-timing belongs to exactly one exported cluster.
        fn_members = {idx for idx in ign["members"] if nodes[idx]["kind"] == "function"}
        clustered = [idx for cl in ign["clusters"] for idx in cl["members"]]
        self.assertEqual(len(clustered), len(set(clustered)))
        self.assertEqual(set(clustered), fn_members)
        # Every JK08A block with >= 15 functions has a complete curated subblock partition.
        for blk in exported["blocks"]:
            blk_fns = {idx for idx in blk["members"] if nodes[idx]["kind"] == "function"}
            if len(blk_fns) < 15:
                continue
            self.assertTrue(blk.get("clusters"), f"7mfk:{blk['id']} missing curated clusters")
            self.assertTrue(
                all(cl["curated"] and not cl.get("isolated") for cl in blk["clusters"]),
                f"7mfk:{blk['id']} has non-curated or isolated clusters",
            )
            blk_cl = [idx for cl in blk["clusters"] for idx in cl["members"]]
            self.assertEqual(len(blk_cl), len(set(blk_cl)))
            self.assertEqual(set(blk_cl), blk_fns)

        # Cross-ROM curated blocks (VQ37/8MFK/SH7059) export complete curated
        # partitions with zero standalone functions.
        for layout, image, block_ids in (
            (
                "jk78c",
                "JK78C",
                ("ignition-timing", "throttle-target", "airflow-load", "fuel-cut", "knock"),
            ),
            ("1nd", "1ND0A", ("ignition-timing", "vvel", "library", "vtc-monitors")),
            ("jk00d", "JK00D", ("fuel-cut", "cvtc-exhaust", "temperatures")),
        ):
            cross_exp = kn.model(layout, image).export()
            cross_nodes = cross_exp["nodes"]
            cross_by_id = {b["id"]: b for b in cross_exp["blocks"]}
            for bid in block_ids:
                blk = cross_by_id[bid]
                self.assertTrue(blk.get("clusters"), f"{layout}:{bid} missing clusters")
                self.assertTrue(
                    all(cl["curated"] and not cl.get("isolated") for cl in blk["clusters"]),
                    f"{layout}:{bid} has non-curated or isolated clusters",
                )
                blk_fns = {idx for idx in blk["members"] if cross_nodes[idx]["kind"] == "function"}
                blk_cl = [idx for cl in blk["clusters"] for idx in cl["members"]]
                self.assertEqual(len(blk_cl), len(set(blk_cl)))
                self.assertEqual(set(blk_cl), blk_fns)
