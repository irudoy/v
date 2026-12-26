import tomllib
import unittest
from pathlib import Path

from tools.mapkit import (
    build_rom_defs,
    definition_model,
    presentation,
    presentation_audit,
)
from tools.mapkit import launch_control as launch_projection

ROOT = Path(__file__).resolve().parents[3]
DTC_CATEGORY = "Diagnostics / DTC"

COMMON_TABLES = {
    "Developer Immobilizer": "NATS / Immobilizer",
    "Cruise Control Switch": "Cruise Control / Steering Switch",
    "MAF Factor": "Fuelling / MAF Scaling",
    "Target Mixture - Main": "Fuelling / Target Mixture",
    "Target Mixture Multiplier - High-Detonation State": "Fuelling / Target Mixture",
    "Base Fuel Schedule K-Value": "Fuelling / MAF Scaling",
    "Internal Load Normalization Reference": "Fuelling / Load Model",
    "Ignition Timing Surface - Cold State": "Ignition Timing / State Surfaces",
    "Knock-State Path Enable - Cold State": "Ignition Timing / State Control",
    "Knock Threshold by Evaluator Channel": "Ignition Timing / Knock Control / Thresholds",
    "MAF Sensor Transfer - Bank 1": "Fuelling / MAF Scaling",
    "MAF Sensor Transfer - Bank 2": "Fuelling / MAF Scaling",
    "Stationary Engine Speed Limit": "Limiters / Engine Speed / Stationary",
    "Launch Control Stationary Enable by Map": "Launch Control / Map Enable",
    "Launch Control Rolling Enable by Map": "Launch Control / Map Enable",
}

COMMON_TABLES.update({control.name: control.category for control in launch_projection.ALL_CONTROLS})
COMMON_TABLES.update(
    {
        "Rotational Idle Enable by Map": "Rotational Idle / Map Enable",
        "Rotational Idle Maximum Cut Fraction (Engineering)": "Rotational Idle / Engineering",
        "Rotational Idle PI Proportional Gain (Engineering)": "Rotational Idle / Engineering",
        "Rotational Idle PI Integral Gain (Engineering)": "Rotational Idle / Engineering",
    }
)
COMMON_TABLES.update(
    {
        f"Rotational Idle Map {slot} {label}": f"Rotational Idle / Map {slot}"
        for slot in range(1, 6)
        for label in (
            "Target RPM",
            "Air Addition",
            "Fixed Ignition Timing",
        )
    }
)

DEFAULT_VISIBLE_TABLES = {
    "Accelerator Pedal High-State Hysteresis": (
        "Electronic Throttle Control / Accelerator Pedal / Thresholds"
    ),
    "Stationary Limiter Readiness Threshold": "Limiters / Engine Speed / Stationary",
    "Intake CVTC Target Correction - High-Detonation State": "Variable Valve Timing / Intake Cam",
    "Intake CVTC Target - Main": "Variable Valve Timing / Intake Cam",
    "Intake CVTC Target - Cold": "Variable Valve Timing / Intake Cam",
    "Exhaust CVTC Target - Cold": "Variable Valve Timing / Exhaust Cam",
    "Exhaust CVTC Target Correction - High-Detonation State": "Variable Valve Timing / Exhaust Cam",
    "Exhaust CVTC Target - Standstill Override": "Variable Valve Timing / Exhaust Cam",
    "Exhaust CVTC Standstill Override - RPM Floor": "Variable Valve Timing / Exhaust Cam",
    "Exhaust CVTC Standstill Override - RPM Ceiling": "Variable Valve Timing / Exhaust Cam",
    "Exhaust CVTC Standstill Override - Speed Threshold": "Variable Valve Timing / Exhaust Cam",
    "Requested Torque Conversion by QH0": "Electronic Throttle Control / Requested Torque",
    "Engine Torque Surface": "Torque Model / Engine Torque",
    "Stationary Limiter Readiness Step": "Limiters / Engine Speed / Stationary",
    "Injection Pulse Channel Multiplier": "Fuelling / Injection",
    "End of Injection Angle - Base": "Fuelling / Injection",
    "End of Injection Angle - Conditional": "Fuelling / Injection",
    "Throttle Angle-to-Area Conversion": "Electronic Throttle Control / Throttle Geometry",
    "Engine Torque Correction Coefficient vs RPM": "Torque Model / Engine Torque",
    "Engine Torque Base Term vs RPM": "Torque Model / Engine Torque",
}

SLOT_TABLES = {
    "Exhaust CVTC Target - Main": "Variable Valve Timing / Exhaust Cam",
    "Fuel Compensation - Main": "Fuelling / Compensation",
    "DFCO Entry RPM Threshold": "Fuelling / Deceleration Fuel Cut",
    "DFCO Full Restore RPM Threshold": "Fuelling / Deceleration Fuel Cut",
    "DFCO Hold RPM Threshold": "Fuelling / Deceleration Fuel Cut",
    "DFCO Low-Speed Intermediate Restore RPM Threshold": "Fuelling / Deceleration Fuel Cut",
    "Ignition Timing Surface - High-Octane State": "Ignition Timing / State Surfaces",
    "Knock-State Path Enable - High-Octane State": "Ignition Timing / State Control",
    "Ignition Timing Surface - High-Detonation State": "Ignition Timing / State Surfaces",
    "Knock-State Path Enable - High-Detonation State": "Ignition Timing / State Control",
    "Engine Speed Limit - Fuel Cut": "Limiters / Engine Speed / Driving",
    "Engine Speed Limit - Throttle Request": "Limiters / Engine Speed / Driving",
    "Timing-State Addend - Default/Post-Transition": "Ignition Timing / State Corrections",
    "Timing-State Addend - Warm DFCO Transition": "Ignition Timing / State Corrections",
}


def slot_name(slot, name):
    return f"Map {slot} - {name}"


def load_jk08a_rom():
    from romcore import rom_defs_pack

    return rom_defs_pack.unfreeze(
        rom_defs_pack.load_resolved_pack(ROOT / "defs" / "rom-defs")["JK08A"]
    )


class DefinitionModelStaticAxesTest(unittest.TestCase):
    def setUp(self):
        self.map = {
            "addr": "0001108e",
            "family": "direct-row-major",
            "dims": 2,
            "width": 16,
            "height": 6,
            "storagetype": "uint16",
            "confidence": "code",
            "role": "table",
            "semantics": "Knock Slice Map",
            "units": "knock strength",
            "scale_expr": "x*0.0015259",
            "to_byte": "x/0.0015259",
            "scale_conf": "candidate",
            "note": "",
            "wrappers": [],
            "kernels": [],
            "steps": [],
            "accessors": ["00049ffc"],
            "resolver_kinds": ["manual"],
            "axis_x": [],
            "axis_y": [],
        }
        self.presentation = {
            "name": "Knock Slice Map",
            "category": "Ignition Timing / Knock Control",
            "mask": "FFFF",
            "static_axis_x_name": "Engine Speed [RPM]",
            "static_axis_x": [400 * (index + 1) for index in range(16)],
            "static_axis_y_name": "Evaluator Channel",
            "static_axis_y": [1, 2, 3, 4, 5, 6],
        }

    def test_direct_row_major_map_accepts_two_static_axes(self):
        self.assertIsNone(definition_model.emittable(self.map, {}, self.presentation))

    def test_definition_gate_requires_presentation_metadata(self):
        pres = dict(self.presentation)
        del pres["category"]
        self.assertEqual(
            definition_model.definition_failure(self.map, {}, pres),
            "missing presentation name/category",
        )

    def test_definition_gate_accepts_a_complete_visible_map(self):
        self.assertIsNone(definition_model.definition_failure(self.map, {}, self.presentation))

    def test_direct_row_major_map_rejects_wrong_axis_length(self):
        pres = dict(self.presentation)
        pres["static_axis_y"] = [1, 2, 3]
        self.assertEqual(
            definition_model.emittable(self.map, {}, pres),
            "a Static Y Axis with 6 points is required",
        )

    def test_direct_indexed_map_accepts_named_static_axis(self):
        direct_map = dict(
            self.map,
            addr="000129c0",
            family="direct-indexed",
            dims=1,
            width=6,
            height=None,
            storagetype="uint8",
            semantics="Per-channel injection pulse multiplier",
            units="ratio",
            scale_expr="x/128",
            to_byte="x*128",
            scale_conf="code",
            accessors=["0004eba2"],
        )
        pres = {
            "name": "Injection Pulse Channel Multiplier",
            "category": "Fuelling / Injection",
            "static_axis_name": "Channel",
            "static_axis": [1, 2, 3, 4, 5, 6],
        }
        self.assertIsNone(definition_model.emittable(direct_map, {}, pres))
        overrides = {"table": {direct_map["addr"]: pres}}
        x_axis, y_axis = build_rom_defs._build_table_axes(direct_map, pres, overrides, {})
        assert x_axis is not None
        self.assertEqual(x_axis["kind"], "static")
        self.assertEqual(x_axis["name"], "Channel")
        self.assertEqual(x_axis["static_values"], [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        self.assertIsNone(y_axis)

    def test_implicit_map_accepts_reviewed_physical_axis_labels(self):
        implicit_map = dict(
            self.map,
            family="implicit",
            dims=1,
            width=16,
            height=None,
            axis_x=[],
            axis_y=[],
            steps=[16],
        )
        pres = {
            "name": "Coolant-indexed RPM threshold",
            "category": "Fuel Delivery / Fuel Cut / Main",
            "static_axis_name": "Coolant Temperature [deg C]",
            "static_axis": list(range(-40, 120, 10)),
        }
        self.assertIsNone(definition_model.emittable(implicit_map, {}, pres))
        overrides = {"table": {implicit_map["addr"]: pres}}
        x_axis, y_axis = build_rom_defs._build_table_axes(implicit_map, pres, overrides, {})
        assert x_axis is not None
        self.assertEqual(x_axis["name"], "Coolant Temperature [deg C]")
        self.assertEqual(x_axis["static_values"][0], -40.0)
        self.assertNotIn("Raw input", x_axis["name"])
        self.assertIsNone(y_axis)

    def test_direct_scalar_emits_as_native_1d_without_static_axis(self):
        scalar = dict(
            self.map,
            family="direct-scalar",
            dims=1,
            width=1,
            height=None,
            axis_x=[],
            axis_y=[],
            steps=[],
        )
        pres = {
            "name": "Base Fuel Schedule K-Value",
            "category": "Fuelling / MAF Scaling",
        }
        self.assertIsNone(definition_model.emittable(scalar, {}, pres))
        self.assertTrue(definition_model.is_scalar_1d(scalar))
        self.assertEqual(build_rom_defs._table_shape(scalar), ("1D", 1, 1))
        x_axis, y_axis = build_rom_defs._build_table_axes(
            scalar, pres, {"table": {scalar["addr"]: pres}}, {}
        )
        self.assertIsNone(x_axis)
        self.assertIsNone(y_axis)

    def test_row_major_shape_and_static_axes_are_preserved(self):
        overrides = {"table": {self.map["addr"]: self.presentation}}
        self.assertEqual(build_rom_defs._table_shape(self.map), ("3D", 16, 6))
        x_axis, y_axis = build_rom_defs._build_table_axes(
            self.map, self.presentation, overrides, {}
        )
        assert x_axis is not None
        assert y_axis is not None
        self.assertEqual(x_axis["kind"], "static")
        self.assertEqual(x_axis["name"], "Engine Speed [RPM]")
        self.assertEqual(x_axis["scaling"]["units"], "RPM")
        self.assertEqual(x_axis["length"], 16)
        self.assertEqual(y_axis["kind"], "static")
        self.assertEqual(y_axis["name"], "Evaluator Channel")
        self.assertEqual(y_axis["scaling"]["units"], "raw")
        self.assertEqual(y_axis["length"], 6)

    def test_static_axis_infers_studio_compatible_physical_units(self):
        cases = (
            ("Coolant Temperature [deg C]", None, "degC"),
            ("Engine Speed [RPM]", None, "RPM"),
            ("MAF Sensor Voltage [V, cand]", None, "V"),
            ("Engine Load (Normalized BFS [%])", None, "Normalized BFS [%]"),
            ("Engine Load (Normalized BFS [%])", "Normalized BFS [%]", "Normalized BFS [%]"),
            ("Channel", None, "raw"),
        )
        for name, explicit_units, expected_units in cases:
            with self.subTest(name=name, explicit_units=explicit_units):
                axis = build_rom_defs._build_static_axis(
                    [0, 1],
                    name,
                    units=explicit_units,
                )
                self.assertEqual(axis["scaling"]["units"], expected_units)

    def test_candidate_map_keeps_a_functional_category(self):
        self.assertEqual(
            presentation.category_name("Ignition Timing / Knock Control (traced) (candidate)"),
            "Ignition Timing / Knock Control",
        )

    def test_masked_view_reuses_source_geometry_and_has_independent_scaling(self):
        addr = str(self.map["addr"])
        pres = dict(self.presentation)
        pres["mask"] = "7F"
        overrides = {
            "table": {addr: pres},
            "masked_view": [
                {
                    "source": addr,
                    "name": "Knock Window",
                    "category": "Ignition Timing / Knock Control",
                    "mask": "8000",
                    "units": "Knock Window (0: Off | 1: On)",
                    "expression": "x/32768",
                    "to_byte": "(x != 0) * 32768",
                }
            ],
        }
        entries, grouped = definition_model.masked_views(overrides, {addr: self.map})
        self.assertEqual(len(entries), 1)
        view = grouped[addr][0]
        self.assertEqual(view["mask"], "8000")
        self.assertEqual(view["expression"], "x/32768")
        self.assertEqual(view["to_byte"], "(x != 0) * 32768")

    def test_masked_view_rejects_identity_scaling_on_non_lsb_mask(self):
        addr = str(self.map["addr"])
        pres = dict(self.presentation)
        pres["mask"] = "7F"
        for expression, to_byte in (("x", "(x != 0) * 128"), ("x/128", "x"), ("x", "x")):
            overrides = {
                "table": {addr: pres},
                "masked_view": [
                    {
                        "source": addr,
                        "name": "Knock-State Path Enable",
                        "category": "Ignition Timing / State Control",
                        "mask": "80",
                        "units": "Enable flag (0: Off | 1: On)",
                        "expression": expression,
                        "to_byte": to_byte,
                    }
                ],
            }
            with (
                self.subTest(expression=expression, to_byte=to_byte),
                self.assertRaisesRegex(SystemExit, "non-LSB mask 0x80"),
            ):
                definition_model.masked_views(overrides, {addr: self.map})


class DefinitionPresentationPolicyTest(unittest.TestCase):
    def test_category_name_removes_confidence_suffixes(self):
        category = "Ignition Timing / Knock Control / Thresholds"
        self.assertEqual(presentation.category_name(category), category)
        self.assertEqual(
            presentation.category_name("Ignition Timing / Main (traced) (candidate)"),
            "Ignition Timing / Main",
        )

    def test_definitions_remain_opt_out_without_a_presentation_policy(self):
        self.assertTrue(definition_model.presentation_default_emit({}))
        self.assertTrue(definition_model.table_emit_enabled({}, True))
        self.assertFalse(definition_model.table_emit_enabled({"emit": False}, True))

    def test_allowlist_policy_requires_an_explicit_table_opt_in(self):
        overrides = {"presentation": {"default_emit": False}}
        default = definition_model.presentation_default_emit(overrides)
        self.assertFalse(definition_model.table_emit_enabled({}, default))
        self.assertTrue(definition_model.table_emit_enabled({"emit": True}, default))

    def test_visibility_controls_reject_non_boolean_values(self):
        with self.assertRaisesRegex(SystemExit, "default_emit must be a boolean"):
            definition_model.presentation_default_emit({"presentation": {"default_emit": "false"}})
        with self.assertRaisesRegex(SystemExit, "emit must be a boolean"):
            definition_model.table_emit_enabled({"emit": 1}, False, "0000991a")

    def test_jk08a_defaults_visible_and_explicitly_hides_internal_maps(self):
        with (ROOT / "defs" / "JK08A.overrides.toml").open("rb") as source:
            overrides = tomllib.load(source)
        self.assertTrue(definition_model.map_switching_enabled(overrides))
        default = definition_model.presentation_default_emit(overrides)
        self.assertTrue(default)
        internal_hidden_categories = {
            "Diagnostics / MAF",
            "Internal Calculations",
            "Diagnostics / Internal Calculations",
            "Electronic Throttle Control / Internal Coordinates",
            "Limiters / Rev Limit / Internal State",
            "Unidentified Calibrations",
        }
        explicitly_hidden = {
            address: entry
            for address, entry in overrides["table"].items()
            if entry.get("emit") is False
        }
        self.assertGreater(len(explicitly_hidden), 0)
        self.assertIn("000094b2", explicitly_hidden)
        self.assertTrue(
            all(
                entry.get("category") in internal_hidden_categories
                or address in presentation_audit.NON_TUNING_TABLES
                for address, entry in explicitly_hidden.items()
            )
        )
        self.assertTrue(
            all(
                entry.get("emit") is False
                for entry in overrides["table"].values()
                if entry.get("category") in internal_hidden_categories
            )
        )
        self.assertTrue(set(presentation_audit.NON_TUNING_TABLES) <= set(explicitly_hidden))
        self.assertTrue({"000126e4", "0001298c"} <= set(overrides["table"]))
        self.assertNotIn("axisview", overrides)

    def test_map_switching_visibility_requires_a_boolean(self):
        self.assertFalse(definition_model.map_switching_enabled({}))
        with self.assertRaisesRegex(SystemExit, "map_switching.enabled must be a boolean"):
            definition_model.map_switching_enabled({"map_switching": {"enabled": "true"}})


class DefinitionSwitchValidationTest(unittest.TestCase):
    def test_switch_rejects_state_with_wrong_byte_count(self):
        switch = {
            "name": "Test switch",
            "category": "Test",
            "address": "0x10000",
            "storage": "uint8",
            "size": 1,
            "endian": "big",
            "state": [
                {"name": "Enabled", "data": "01"},
                {"name": "Disabled", "data": "00"},
            ],
        }
        switch["state"][1]["data"] = "00 00"
        with self.assertRaisesRegex(SystemExit, "1 hexadecimal bytes"):
            definition_model.validate_switch(switch, 2)


class DefinitionDtcAndTrackedJsonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = load_jk08a_rom()
        cls.tables = cls.rom["tables"]
        cls.by_name = {table["name"]: table for table in cls.tables}

    def test_dtc_manifest_emits_atomic_multi_segment_switches(self):
        records = definition_model.dtc_records("JK08A")
        seen: set[str] = set()

        def next_id(address, name):
            base = f"0x{address:05X}:{name}"
            key = base
            suffix = 2
            while key in seen:
                key = f"{base}#{suffix}"
                suffix += 1
            seen.add(key)
            return key

        switches = build_rom_defs._build_json_dtc_switches(records, lt_ctx=None, next_id=next_id)
        self.assertEqual(len(switches), len(records))
        self.assertEqual(len({switch["name"] for switch in switches}), len(switches))
        self.assertEqual({switch["category"] for switch in switches}, {"Diagnostics / DTC"})

        p0420 = next(switch for switch in switches if switch["name"].startswith("DTC P0420 - "))
        self.assertEqual(p0420["address"], 0x1942C)
        self.assertEqual(p0420["storage_type"], "uint8")
        self.assertEqual(p0420["size_x"], 14)
        self.assertEqual(
            p0420["states"],
            [
                {
                    "name": "Enabled (Stock)",
                    "segments": [
                        {
                            "address": 0x1942C,
                            "data_hex": "06 06 0C 00 00 00 04 20 10 00 00 00",
                        },
                        {"address": 0x1603A, "data_hex": "00 A0"},
                    ],
                },
                {
                    "name": "Disabled",
                    "segments": [
                        {
                            "address": 0x1942C,
                            "data_hex": "00 00 00 00 00 00 00 00 00 00 00 00",
                        },
                        {"address": 0x1603A, "data_hex": "00 00"},
                    ],
                },
            ],
        )

    def test_p1610_emits_only_descriptor_switch(self):
        records = definition_model.dtc_records("JK08A")
        p1610 = [record for record in records if record["dtc"] == "P1610" and record["index"] == 40]
        self.assertEqual(len(p1610), 1)
        switches = build_rom_defs._build_json_dtc_switches(
            p1610, lt_ctx=None, next_id=lambda addr, name: f"0x{addr:05X}:{name}"
        )
        self.assertEqual(len(switches), 1)
        self.assertEqual(switches[0]["address"], 0x19540)
        self.assertEqual(switches[0]["size_x"], 12)
        self.assertNotIn("segments", switches[0]["states"][0])
        self.assertEqual(
            switches[0]["states"][0]["data_hex"],
            "0D 05 00 00 00 00 16 10 00 00 00 00",
        )

    def test_tracked_json_contains_exact_generated_dtc_switches(self):
        switches = {table["name"]: table for table in self.tables if table["type"] == "Switch"}
        dtc_actual = {
            name: table for name, table in switches.items() if table["category"] == DTC_CATEGORY
        }
        records = definition_model.dtc_records("JK08A")
        self.assertEqual(len(dtc_actual), len(records))
        self.assertEqual(
            set(switches) - set(dtc_actual),
            {
                "Developer Immobilizer",
                "Cruise Control Switch",
            },
        )
        p0420 = next(table for name, table in dtc_actual.items() if name.startswith("DTC P0420 - "))
        self.assertEqual(
            p0420["states"],
            [
                {
                    "name": "Enabled (Stock)",
                    "segments": [
                        {
                            "address": 0x1942C,
                            "data_hex": "06 06 0C 00 00 00 04 20 10 00 00 00",
                        },
                        {"address": 0x1603A, "data_hex": "00 A0"},
                    ],
                },
                {
                    "name": "Disabled",
                    "segments": [
                        {
                            "address": 0x1942C,
                            "data_hex": "00 00 00 00 00 00 00 00 00 00 00 00",
                        },
                        {"address": 0x1603A, "data_hex": "00 00"},
                    ],
                },
            ],
        )
        self.assertEqual(
            [
                table["name"]
                for table in self.tables
                if table["type"] == "3D" and table["category"] == DTC_CATEGORY
            ],
            [],
        )

    def test_tracked_json_exposes_default_visible_inventory(self):
        tuner_items = {
            table["name"]: table for table in self.tables if table["category"] != DTC_CATEGORY
        }
        categories = {table["category"] for table in self.tables}
        expected = dict(COMMON_TABLES)
        expected.update(DEFAULT_VISIBLE_TABLES)
        expected.update(
            {
                slot_name(slot, name): category
                for slot in range(1, 6)
                for name, category in SLOT_TABLES.items()
            }
        )
        self.assertEqual(set(tuner_items), set(expected))
        for name, category in expected.items():
            with self.subTest(name=name):
                self.assertEqual(tuner_items[name]["category"], category)
        self.assertEqual(categories, set(expected.values()) | {DTC_CATEGORY})
        self.assertTrue(
            all(
                "(candidate)" not in category and "(traced)" not in category
                for category in categories
            )
        )

    def test_tracked_json_omits_telemetry_startup_switch(self):
        self.assertNotIn("CAN Telemetry at Startup", self.by_name)

    def test_tracked_json_has_two_launch_control_bitwise_switches(self):
        switches = {
            table["name"]: table
            for table in self.tables
            if table["type"] == "BitwiseSwitch" and table["name"].startswith("Launch Control")
        }
        self.assertEqual(
            set(switches),
            {
                "Launch Control Stationary Enable by Map",
                "Launch Control Rolling Enable by Map",
            },
        )
        for branch_label, addr in (("Stationary", 0xD6325), ("Rolling", 0xD6326)):
            switch = switches[f"Launch Control {branch_label} Enable by Map"]
            self.assertEqual(switch["address"], addr)
            self.assertEqual(
                [(bit["name"], bit["position"]) for bit in switch["bits"]],
                [(f"Map {slot} - {branch_label} Launch Enable", slot - 1) for slot in range(1, 6)],
            )
        self.assertNotIn("Rolling Launch Enable Mask (Raw)", self.by_name)

    def test_tracked_json_has_rotational_idle_controls(self):
        expected = {
            "Rotational Idle Enable by Map": 0xD8005,
            "Rotational Idle Maximum Cut Fraction (Engineering)": 0xD8006,
            "Rotational Idle PI Proportional Gain (Engineering)": 0xD8008,
            "Rotational Idle PI Integral Gain (Engineering)": 0xD800A,
            "Rotational Idle Map 1 Target RPM": 0xD8010,
            "Rotational Idle Map 1 Air Addition": 0xD8012,
            "Rotational Idle Map 1 Fixed Ignition Timing": 0xD8014,
            "Rotational Idle Map 5 Target RPM": 0xD8028,
            "Rotational Idle Map 5 Fixed Ignition Timing": 0xD802C,
        }
        for name, address in expected.items():
            with self.subTest(name=name):
                tbl = self.by_name[name]
                self.assertEqual(tbl["address"], address)
                self.assertTrue((tbl.get("description") or "").strip())
        enable_switch = self.by_name["Rotational Idle Enable by Map"]
        self.assertEqual(enable_switch["type"], "BitwiseSwitch")
        self.assertEqual(
            [(bit["name"], bit["position"]) for bit in enable_switch["bits"]],
            [(f"Map {slot} - Rotational Idle Enable", slot - 1) for slot in range(1, 6)],
        )

    def test_tracked_json_has_launch_control_activation_controls(self):
        expected = {
            "Launch Control Minimum Coolant Temperature": 0xD6327,
            "Launch Control Maximum Coolant Temperature": 0xD6328,
            "Launch Control Speed Frame Age Limit": 0xD6329,
            "Stationary Launch Maximum Speed": 0xD632A,
            "Rolling Launch Minimum Speed": 0xD632C,
            "Rolling Launch Maximum Speed": 0xD632E,
            "Launch Control Minimum Engine Speed": 0xD6330,
            "Stationary Launch Minimum Pedal": 0xD6332,
            "Rolling Launch Minimum Pedal": 0xD6334,
            "Rolling Launch Target Speed Offset": 0xD633E,
            "Rolling Launch Speed Window Width": 0xD6340,
            "Rolling Launch Speed Window Top": 0xD6341,
            "Rolling Launch Torque Fraction Rate Limit": 0xD6342,
            "Rolling Launch Integrator Limit": 0xD6344,
            "Rolling Launch Abort Above Target": 0xD6346,
            "Rolling Launch Abort Below Target": 0xD6347,
            "Launch Control Map 1 Stationary Launch RPM": 0xD6350,
            "Launch Control Map 5 Timing Floor": 0xD6388,
        }
        for name, address in expected.items():
            with self.subTest(name=name):
                self.assertEqual(self.by_name[name]["address"], address)
        pedal = self.by_name["Rolling Launch Minimum Pedal"]
        self.assertEqual(pedal["type"], "1D")
        self.assertEqual(pedal["storage_type"], "uint16")
        offset = self.by_name["Rolling Launch Target Speed Offset"]
        self.assertEqual(offset["storage_type"], "int16")
        floor_scale = self.by_name["Launch Control Map 5 Timing Floor"]["scaling"]
        self.assertEqual(floor_scale["units"], "deg BTDC")
        self.assertEqual(floor_scale["expression"], "110-x")
        self.assertEqual(floor_scale["to_raw"], "110-x")

    def test_tracked_exhaust_cvtc_target_uses_centered_degree_scaling(self):
        table = self.by_name[slot_name(1, "Exhaust CVTC Target - Main")]
        scale = table["scaling"]
        self.assertEqual(scale["units"], "degCA")
        self.assertEqual(scale["expression"], "(x-128)*0.5")
        self.assertEqual(scale["to_raw"], "x*2+128")
        self.assertEqual(scale["format"], "0.0")

    def test_tracked_ignition_trim_is_labeled_as_relative_adjustment(self):
        for name in (
            "Ignition Timing Surface - Cold State",
            slot_name(1, "Ignition Timing Surface - High-Octane State"),
            slot_name(1, "Ignition Timing Surface - High-Detonation State"),
        ):
            with self.subTest(name=name):
                table = self.by_name[name]
                scale = table["scaling"]
                self.assertEqual(table["bit_mask"], 0x7F)
                self.assertEqual(scale["units"], "deg")
                self.assertEqual(scale["expression"], "x-64")
                self.assertEqual(scale["to_raw"], "x+64")

        for view_name in (
            "Knock-State Path Enable - Cold State",
            slot_name(1, "Knock-State Path Enable - High-Octane State"),
            slot_name(1, "Knock-State Path Enable - High-Detonation State"),
        ):
            with self.subTest(view_name=view_name):
                view = self.by_name[view_name]
                scale = view["scaling"]
                self.assertEqual(view["bit_mask"], 0x80)
                self.assertEqual(scale["expression"], "x/128")
                self.assertEqual(scale["to_raw"], "(x != 0) * 128")
                self.assertEqual(scale["fine"], 1.0)
                self.assertEqual(scale["coarse"], 1.0)

    def test_internal_tables_remain_outside_the_working_definition(self):
        addresses = {table["address"] for table in self.tables if table["type"] != "Switch"}
        self.assertTrue(
            {
                0xAB0A,
                0xB23A,
                0x11F6A,
                0x120BE,
                0x121A6,
                0x14E52,
            }.isdisjoint(addresses)
        )

    def test_timing_state_addends_reach_the_working_definition(self):
        by_address = {table["address"]: table for table in self.tables if table["type"] != "Switch"}
        expected = {
            0x12196: slot_name(
                1,
                "Timing-State Addend - Default/Post-Transition",
            ),
            0x1219E: slot_name(
                1,
                "Timing-State Addend - Warm DFCO Transition",
            ),
        }
        for address, name in expected.items():
            with self.subTest(address=hex(address)):
                table = by_address[address]
                self.assertEqual(table["name"], name)
                self.assertEqual(
                    table["category"],
                    "Ignition Timing / State Corrections",
                )
                scale = table["scaling"]
                self.assertEqual(scale["units"], "deg")
                self.assertEqual(scale["expression"], "x-128")
                self.assertEqual(scale["to_raw"], "x+128")
                axis = table["x_axis"]
                self.assertEqual(axis["kind"], "static")
                self.assertEqual(axis["name"], "Engine Speed [RPM]")
                self.assertEqual(
                    [int(v) for v in axis["static_values"]],
                    [0, 400, 800, 1200, 1600, 2000, 2400, 2800],
                )

        self.assertNotIn(0x121A6, by_address)

    def test_default_visible_tables_reach_the_working_definition(self):
        addresses = {table["address"] for table in self.tables if table["type"] != "Switch"}
        self.assertTrue(
            {
                0x08FDC,
                0x0911C,
                0x1108E,
                0x124D2,
            }
            <= addresses
        )

    def test_maf_tables_use_reviewed_candidate_voltage_axes(self):
        for name in (
            "MAF Sensor Transfer - Bank 1",
            "MAF Sensor Transfer - Bank 2",
        ):
            with self.subTest(name=name):
                table = self.by_name[name]
                axis = table["x_axis"]
                self.assertEqual(axis["kind"], "static")
                self.assertEqual(axis["name"], "MAF Sensor Voltage [V, cand]")
                values = axis["static_values"]
                self.assertEqual(len(values), 64)
                self.assertEqual(values[0], 0.0)
                self.assertEqual(values[-1], 5.04)

    def test_dfco_thresholds_use_coolant_axis_and_code_rpm_scale(self):
        expected = {
            slot_name(1, "DFCO Hold RPM Threshold"): 0x126E4,
            slot_name(1, "DFCO Entry RPM Threshold"): 0x12718,
            slot_name(1, "DFCO Full Restore RPM Threshold"): 0x12818,
            slot_name(1, "DFCO Low-Speed Intermediate Restore RPM Threshold"): 0x1298C,
        }
        for name, address in expected.items():
            with self.subTest(name=name):
                table = self.by_name[name]
                scaling = table["scaling"]
                axis = table["x_axis"]
                self.assertEqual(table["address"], address)
                self.assertEqual(table["storage_type"], "uint8")
                self.assertEqual(table["size_x"], 16)
                self.assertEqual(scaling["units"], "RPM")
                self.assertEqual(scaling["expression"], "x*25")
                self.assertEqual(axis["kind"], "static")
                self.assertEqual(
                    [int(v) for v in axis["static_values"]],
                    list(range(-40, 120, 10)),
                )

    def test_working_fuel_cut_uses_exact_2x2_layout_and_code_scale(self):
        table = self.by_name[slot_name(1, "Engine Speed Limit - Fuel Cut")]
        scaling = table["scaling"]
        self.assertEqual(table["address"], 0x0934E)
        self.assertEqual(table["storage_type"], "uint16")
        self.assertEqual(table["size_x"], 2)
        self.assertEqual(table["size_y"], 2)
        self.assertEqual(scaling["units"], "RPM")
        self.assertEqual(scaling["expression"], "x*12.5")
        self.assertEqual(table["x_axis"]["static_values"], ["Normal", "Reverse"])
        self.assertEqual(table["y_axis"]["static_values"], ["Cut", "Restore"])

    def test_throttle_rev_limiter_uses_exact_scalar_and_hardware_scale(self):
        table = self.by_name[slot_name(1, "Engine Speed Limit - Throttle Request")]
        scaling = table["scaling"]
        self.assertEqual(table["type"], "1D")
        self.assertEqual(table["address"], 0x0942C)
        self.assertEqual(table["storage_type"], "uint16")
        self.assertEqual(table["size_x"], 1)
        self.assertEqual(table["size_y"], 1)
        self.assertIsNone(table["x_axis"])
        self.assertEqual(scaling["units"], "RPM")
        self.assertEqual(scaling["expression"], "x*0.78125")


if __name__ == "__main__":
    unittest.main()
