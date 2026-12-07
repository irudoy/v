"""Tests for exact-family Launch Control (LCCF v1) editor definitions."""

import struct
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET

from patches import launch_control as contract
from patches import launch_control_layout
from tools.mapkit import build_rom_defs
from tools.mapkit import emit_def
from tools.mapkit import launch_control as projection_module


class LaunchControlDefinitionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.layout = launch_control_layout.load_layout()
        cls.base = cls.layout.configuration.start

    def test_controls_match_lccf_v1_layout_and_do_not_overlap(self):
        occupied = set()
        for control in projection_module.ALL_CONTROLS:
            width = 1 if control.storagetype == "uint8" else 2
            span = set(range(control.offset, control.offset + width))
            self.assertEqual(occupied & span, set(), f"overlap on {control.key}")
            occupied |= span
            self.assertLessEqual(control.offset + width, contract.CONFIG_SIZE)

        # Bitwise enable masks must stay disjoint from scalar controls.
        self.assertNotIn(projection_module.STATIONARY_ENABLE_MASK_OFFSET, occupied)
        self.assertNotIn(projection_module.ROLLING_ENABLE_MASK_OFFSET, occupied)
        # rolling_min_pedal, coolant_max, and target_speed_offset are scalar controls.
        self.assertIn(projection_module.ROLLING_PEDAL_REQUIREMENT_OFFSET, occupied)
        # Efficiency table stays outside the configuration record and hidden.
        self.assertEqual(self.layout.configuration.size, contract.CONFIG_SIZE)
        self.assertEqual(len(projection_module.ALL_CONTROLS), 53)

    def test_slot_offsets_match_packed_slot_record(self):
        stride = struct.calcsize(contract.SLOT_FORMAT)
        self.assertEqual(stride, 12)
        by_key = {control.key: control for control in projection_module.SLOT_CONTROLS}
        for index in range(contract.SLOT_COUNT):
            slot_base = contract.SLOT_OFFSET + index * stride
            expected = {
                "stationary_rpm_native": (0x00, "uint16"),
                "stationary_soft_width_native": (0x02, "uint16"),
                "rolling_ki": (0x04, "uint16"),
                "stationary_trim": (0x06, "uint8"),
                "rolling_trim": (0x07, "uint8"),
                "floor_command": (0x08, "uint8"),
            }
            for field, (rel, storage) in expected.items():
                ctrl = by_key[f"map_{index + 1}_{field}"]
                self.assertEqual(ctrl.offset, slot_base + rel)
                self.assertEqual(ctrl.storagetype, storage)

    def test_projection_emits_53_tables_and_2_bitwise_switches(self):
        result = projection_module.project_definition_model(
            {}, {"table": {}}, self.layout, target_rom="JK08A"
        )
        self.assertEqual(result.table_count, 53)
        self.assertEqual(result.switch_count, 0)
        self.assertEqual(result.bitwise_switch_count, 2)
        self.assertEqual(result.enable_bit_count, 10)
        self.assertEqual(result.masked_view_count, 0)
        self.assertEqual(result.editor_view_count, 55)
        self.assertEqual(
            result.stationary_enable_mask_address,
            f"{self.base + projection_module.STATIONARY_ENABLE_MASK_OFFSET:08x}",
        )
        self.assertEqual(
            result.rolling_enable_mask_address,
            f"{self.base + projection_module.ROLLING_ENABLE_MASK_OFFSET:08x}",
        )
        self.assertEqual(
            result.pedal_requirement_address,
            f"{self.base + projection_module.ROLLING_PEDAL_REQUIREMENT_OFFSET:08x}",
        )
        # Trim controls reference refresh_launch_control.py; timing floor uses deg BTDC.
        for index in range(1, contract.SLOT_COUNT + 1):
            for field in ("stationary_trim", "rolling_trim"):
                addr = result.address(f"map_{index}_{field}")
                self.assertIn("refresh_launch_control.py", result.maps[addr]["note"])
            floor_addr = result.address(f"map_{index}_floor_command")
            self.assertEqual(result.maps[floor_addr]["units"], "deg BTDC")
            self.assertEqual(result.maps[floor_addr]["scale_expr"], "110-x")
            self.assertEqual(result.maps[floor_addr]["to_byte"], "110-x")
        offset_addr = result.address("target_speed_offset")
        self.assertEqual(result.maps[offset_addr]["storagetype"], "int16")

    def test_primary_json_and_romraider_render_all_launch_control_views(self):
        result = projection_module.project_definition_model(
            {},
            {
                "table": {},
                "rom": {
                    "xmlid": "JK08A",
                    "internalidaddress": "0x2000",
                    "internalidstring": "JK08A",
                    "ecuid": "1JK08A",
                    "caseid": "7MFK",
                    "make": "Nissan",
                    "model": "Skyline",
                    "submodel": "250GT",
                    "market": "JDM",
                    "transmission": "AT",
                    "memmodel": "SH7058",
                    "endian": "big",
                    "filesize": "1024kb",
                },
            },
            self.layout,
            target_rom="JK08A",
        )
        calibrations = [result.maps[addr] for _, addr in result.control_addresses]
        xml_lines = []
        for cal in calibrations:
            xml_lines.extend(emit_def.table_xml(cal, result.overrides, {}, "JK08A"))
        bitwise = emit_def.bitwise_switches(result.overrides)
        for idx, entry in enumerate(bitwise, 1):
            xml_lines.extend(emit_def.bitwise_switch_xml(entry, idx))
        switches = result.overrides.get("switch", [])
        for idx, entry in enumerate(switches, 1):
            xml_lines.extend(emit_def.switch_xml(entry, idx))
        xml_text = "<rom>" + "\n".join(xml_lines) + "</rom>"
        root = ET.fromstring(xml_text)
        self.assertEqual(len(root.findall("./table")), 55)

        model = SimpleNamespace(
            rom="JK08A",
            ovr=result.overrides,
            axes={},
            emit=calibrations,
            views_by_source={},
            switches=switches,
            native_bitwise_switches=bitwise,
        )
        rom_entry = build_rom_defs.build_rom_entry(
            model, checksum_layout=None, logparam_map={},
        )
        json_tables = rom_entry["tables"]
        cal_json = [t for t in json_tables if t["type"] == "1D"]
        bw_json = [t for t in json_tables if t["type"] == "BitwiseSwitch"]
        self.assertEqual(len(cal_json), 53)
        self.assertEqual(len(bw_json), 2)
        self.assertEqual(sum(len(t["bits"]) for t in bw_json), 10)
        for t in cal_json:
            self.assertIsNone(t["x_axis"])
            self.assertIsNone(t["y_axis"])
        offset_tbl = next(
            tbl for tbl in cal_json
            if tbl["name"] == "Rolling Launch Target Speed Offset"
        )
        self.assertEqual(offset_tbl["storage_type"], "int16")
        bw_bit_names = {bit["name"] for t in bw_json for bit in t["bits"]}
        for slot in range(1, 6):
            self.assertIn(f"Map {slot} - Stationary Launch Enable", xml_text)
            self.assertIn(f"Map {slot} - Rolling Launch Enable", xml_text)
            self.assertIn(f"Map {slot} - Stationary Launch Enable", bw_bit_names)
            self.assertIn(f"Map {slot} - Rolling Launch Enable", bw_bit_names)


if __name__ == "__main__":
    unittest.main()
