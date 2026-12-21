import unittest
from typing import Any, cast
from unittest import mock

import pytest

from kb import carriers, read, reader
from tools.kb.tests.test_read import LinkStore, sym


class CarrierClassificationTest(unittest.TestCase):
    def test_literal_heavy_and_named_struct_bases(self):
        self.assertEqual(
            carriers.classify_carrier(
                name="throttle_idle_opening_reference_word",
                unit="raw target working array",
                total_funcs=580,
                rw_funcs=2,
                literal_only=494,
                rw_blocks=2,
            ),
            "struct_base",
        )
        self.assertEqual(
            carriers.classify_carrier(
                name="shared_stock_ram_field_base",
                total_funcs=469,
                rw_funcs=4,
                literal_only=399,
                rw_blocks=4,
            ),
            "struct_base",
        )

    def test_physics_base_quantities_are_not_struct_bases(self):
        self.assertEqual(
            carriers.classify_carrier(
                name="ignition_base_angle",
                unit="deg",
                total_funcs=8,
                rw_funcs=8,
                literal_only=0,
                rw_blocks=2,
            ),
            "shared",
        )
        self.assertEqual(
            carriers.classify_carrier(
                name="engine_torque_adjusted_base_term",
                unit="unsigned torque raw",
                total_funcs=9,
                rw_funcs=9,
                literal_only=0,
                rw_blocks=4,
            ),
            "shared",
        )

    def test_flag_bytes_vs_scalar_bus_signals(self):
        self.assertEqual(
            carriers.classify_carrier(
                name="idle_floor_and_fuel_control_flags_byte",
                unit="bitfield",
                total_funcs=71,
                rw_funcs=71,
                rw_blocks=22,
            ),
            "flag_byte",
        )
        self.assertEqual(
            carriers.classify_carrier(
                name="custom_packed_state",
                width=1,
                summary="bit 0 enables mode A; bit 7 latches fault B",
                total_funcs=12,
                rw_funcs=12,
                rw_blocks=4,
            ),
            "flag_byte",
        )
        # Scalar physical units must remain bus/shared even when summary mentions bits.
        self.assertEqual(
            carriers.classify_carrier(
                name="coolant_raw_scheduler_snapshot",
                unit="raw coolant byte",
                summary="Checked alongside bit 3 and bit 7 gates.",
                width=1,
                total_funcs=104,
                rw_funcs=104,
                rw_blocks=30,
            ),
            "bus",
        )

    def test_bus_shared_and_private_fanout_thresholds(self):
        self.assertEqual(
            carriers.classify_carrier(name="rpm", unit="rpm/12.5", rw_funcs=37, rw_blocks=16),
            "bus",
        )
        self.assertEqual(
            carriers.classify_carrier(name="knock_channel_primary", rw_funcs=17, rw_blocks=5),
            "shared",
        )
        self.assertEqual(
            carriers.classify_carrier(name="local_scratch_word", rw_funcs=3, rw_blocks=1),
            "private",
        )


class LinkGraphNoiseFilterTest(unittest.TestCase):
    def _flag_store(self):
        store = LinkStore(
            [
                sym("src_sig", "ram", 0xFFFF0001),
                sym("packed_control_flags", "ram", 0xFFFF247C),
                sym("dst_sig", "ram", 0xFFFF0002),
                sym("clean_mid", "ram", 0xFFFF0003),
                sym("clean_mid2", "ram", 0xFFFF0004),
            ],
            [
                ("packed_control_flags", "INPUT", "src_sig", []),
                ("dst_sig", "INPUT", "packed_control_flags", []),
                ("clean_mid", "INPUT", "src_sig", []),
                ("clean_mid2", "INPUT", "clean_mid", []),
                ("dst_sig", "INPUT", "clean_mid2", []),
            ],
        )
        base_run = store.run

        def run(query, **params):
            if "space: 'ram'" in query:
                return [
                    {
                        "address": 0xFFFF247C,
                        "symbol_key": store.symbols["packed_control_flags"]["key"],
                        "meaning_key": "packed_control_flags/ram",
                        "name": "packed_control_flags",
                        "unit": "bitfield",
                        "summary": "",
                        "width": 1,
                        "total_funcs": 12,
                        "rw_funcs": 12,
                        "literal_only": 0,
                        "rw_blocks": 4,
                    }
                ]
            return base_run(query, **params)

        store.run = run
        return store

    def test_path_skips_flag_byte_by_default_and_allows_include_flags(self):
        store = self._flag_store()
        with mock.patch.object(read.refs, "resolve", side_effect=store.resolve):
            clean = read.path(store, "src_sig", "dst_sig", "7mfk")
            raw = read.path(store, "src_sig", "dst_sig", "7mfk", include_flags=True)
        # Clean path avoids the 2-hop flag shortcut and takes the 3-hop clean path.
        clean_data = cast("dict[str, Any]", clean.data)
        raw_data = cast("dict[str, Any]", raw.data)
        self.assertEqual(len(clean_data["paths"][0]), 3)
        self.assertIn(store.ref("packed_control_flags"), clean_data["hubs"])
        self.assertIn("[flag_byte]", clean.text())
        # Raw path with --include-flags takes the 2-hop flag path.
        self.assertEqual(len(raw_data["paths"][0]), 2)
        self.assertEqual(raw_data["hubs"], {})


@pytest.mark.graph
class LiveCarrierGraphTest(unittest.TestCase):
    def test_canonical_7mfk_carriers(self):
        with reader.graph_session() as g:
            by_addr = carriers.classify_layout(g, "7mfk")
        self.assertEqual(by_addr[0xFFFF128C]["role"], "struct_base")
        self.assertEqual(by_addr[0xFFFF28F8]["role"], "struct_base")
        self.assertEqual(by_addr[0xFFFF4250]["role"], "flag_byte")
        self.assertEqual(by_addr[0xFFFF247C]["role"], "flag_byte")
        self.assertEqual(by_addr[0xFFFF1071]["role"], "bus")
        self.assertEqual(by_addr[0xFFFF110E]["role"], "bus")
        self.assertNotEqual(by_addr[0xFFFF23F1]["role"], "struct_base")
