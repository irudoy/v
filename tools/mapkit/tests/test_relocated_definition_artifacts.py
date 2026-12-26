from pathlib import Path
from typing import TypedDict

from patches import rom_address_profiles
from tools.mapkit import definition_projections

ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"


class _TargetExpectation(TypedDict):
    checksum_sum: int
    checksum_xor: int
    runtime_b_end: int
    intake_cvtc_target: int
    exhaust_cvtc_target: int
    exhaust_cvtc_cold: int
    exhaust_cvtc_correction: int
    switches: dict[str, int]


TARGETS: dict[str, _TargetExpectation] = {
    "JK00C": {
        "checksum_sum": 0x97A0,
        "checksum_xor": 0x9798,
        "runtime_b_end": 0x22628,
        "intake_cvtc_target": 0x0B7BE,
        "exhaust_cvtc_target": 0x0B6BE,
        "exhaust_cvtc_cold": 0x0B67E,
        "exhaust_cvtc_correction": 0x0AECE,
        "switches": {
            "Developer Immobilizer": 0x873F,
            "Cruise Control Switch": 0x8B59,
        },
    },
    "JK00D": {
        "checksum_sum": 0x97B0,
        "checksum_xor": 0x97A8,
        "runtime_b_end": 0x22628,
        "intake_cvtc_target": 0x0B7CE,
        "exhaust_cvtc_target": 0x0B6CE,
        "exhaust_cvtc_cold": 0x0B68E,
        "exhaust_cvtc_correction": 0x0AEDE,
        "switches": {
            "Developer Immobilizer": 0x8740,
            "Cruise Control Switch": 0x8B5A,
        },
    },
}

JK78C_MAP_ADDRESSES = {
    "Map 1 - Fuel Compensation - Main - Default": 0x09EBA,
    "Map 1 - Fuel Compensation - Main - Alternate": 0x09FBA,
    "Map 1 - Engine Speed Limit - Fuel Cut Caps": 0x09040,
    "Map 1 - Engine Speed Limit - Fuel Cut Curves": 0x16BF4,
    "Map 1 - Timing-State Addend - Warm DFCO Transition - Default": 0x137E8,
    "Map 1 - Timing-State Addend - Warm DFCO Transition - Alternate": 0x137F0,
    "Target Mixture - Main": 0x0A3CA,
    "Target Mixture Multiplier - High-Detonation State": 0x13AD8,
}

ONE_ND_MAP_ADDRESSES = {
    "MAF Factor": 0x08939,
    "Map 1 - Fuel Compensation - Main - Default": 0x0A1C0,
    "Map 1 - Fuel Compensation - Main - Alternate": 0x0A2C0,
    "Map 1 - Engine Speed Limit - Fuel Cut Caps": 0x091D2,
    "Map 1 - Engine Speed Limit - Fuel Cut Curves": 0x17202,
    "Map 1 - Timing-State Addend - Warm DFCO Transition - Default": 0x13C1A,
    "Map 1 - Timing-State Addend - Warm DFCO Transition - Alternate": 0x13C22,
}


def _json_pack():
    from romcore import rom_defs_pack

    return {"roms": rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")}


def _json_tables(pack, rom):
    rom_entry = pack["roms"][rom]
    return rom_entry, {table["name"]: table for table in rom_entry["tables"]}


def _runtime32_by_key(rom_entry):
    return {domain["key"]: domain for domain in rom_entry["checksum_layout"]["runtime32"]}


def test_native_fuel_artifacts_publish_code_scales_and_mixed_axis_storage():
    names = (
        "Fuel Composite - Additional Multiplier",
        "Transient Fuel Term - Additional Multiplier",
        "Fuel Four-Factor Term - Surface Multiplier",
    )
    # Table, row axis, column axis, column element width, (col_unit, col_expr, row_unit, row_expr).
    bindings = {
        "JK78C": (
            (
                0xA38A,
                0x13BA0,
                0x13B98,
                8,
                "IVC [degCA]",
                "x+420",
                "Normalized Load [%]",
                "x*100/256",
            ),
            (0x9B1A, 0x137C0, 0x137B8, 8, "IVC [degCA]", "x+420", "IVO [degCA]", "x+220"),
            (0xB1CA, 0x14258, 0x14250, 8, "IVC [degCA]", "x+420", "IVO [degCA]", "x+220"),
        ),
        "1ND0A": (
            (
                0xA790,
                0x13FFA,
                0x13FF2,
                8,
                "IVC [degCA]",
                "x+420",
                "Normalized Load [%]",
                "x*100/256",
            ),
            (0x9E20, 0x13BF2, 0x13BEA, 8, "IVC [degCA]", "x+420", "IVO [degCA]", "x+220"),
            (0xB610, 0x146EE, 0x146E6, 8, "IVC [degCA]", "x+420", "IVO [degCA]", "x+220"),
        ),
        "1ME3B": (
            (
                0xA684,
                0x13E7C,
                0x1667C,
                16,
                "IVO [degCA]",
                "x/64",
                "Normalized Load [%]",
                "x*100/256",
            ),
            (0x9D94, 0x139EE, 0x139E6, 8, "IVC [degCA]", "x+420", "IVO [degCA]", "x+220"),
            (0xB6C4, 0x145A2, 0x1459A, 8, "IVC [degCA]", "x+420", "IVO [degCA]", "x+220"),
        ),
    }
    bindings["1ND3B"] = bindings["1ND0A"]
    pack = _json_pack()
    for rom, rows in bindings.items():
        _, jtables = _json_tables(pack, rom)
        for name, (address, row, column, column_bits, col_u, col_e, row_u, row_e) in zip(
            names, rows, strict=True
        ):
            jt = jtables[name]
            assert jt["address"] == address
            assert (jt["storage_type"], jt["size_x"], jt["size_y"]) == ("uint8", 8, 8)
            assert (
                jt["scaling"]["units"],
                jt["scaling"]["expression"],
                jt["scaling"]["to_raw"],
            ) == ("%", "x*100/128", "x*1.28")
            for axis_address, bits, axis_key, exp_u, exp_e in (
                (column, column_bits, "x_axis", col_u, col_e),
                (row, 8, "y_axis", row_u, row_e),
            ):
                jaxis = jt[axis_key]
                assert jaxis["kind"] == "rom"
                assert jaxis["address"] == axis_address
                assert jaxis["storage_type"] == f"uint{bits}"
                assert jaxis["length"] == 8
                assert (jaxis["scaling"]["units"], jaxis["scaling"]["expression"]) == (exp_u, exp_e)


def test_sh7059_mixture_artifacts_keep_q7_values_and_candidate_rpm_axes():
    bindings = {
        "1ND0A": (0xA7D0, 0x13F0A, 0x137B9, 0x13640, 0x137C1),
        "1ND3B": (0xA7D0, 0x13F0A, 0x137B9, 0x13640, 0x137C1),
        "1ME3B": (0xA704, 0x13CE6, 0x1350D, 0x13384, 0x13515),
    }
    pack = _json_pack()
    for rom, (main, high, rpm, load, high_rpm) in bindings.items():
        _, jtables = _json_tables(pack, rom)
        for name, address, rpm_address, axis_key in (
            ("Target Mixture - Main", main, rpm, "y_axis"),
            ("Target Mixture Multiplier - High-Detonation State", high, high_rpm, "x_axis"),
        ):
            jt = jtables[name]
            assert jt["address"] == address
            assert jt["scaling"]["expression"] == "x/128"
            assert jt[axis_key]["address"] == rpm_address
            assert jt[axis_key]["scaling"]["units"] == "RPM [cand]"
        load_axis = jtables["Target Mixture - Main"]["x_axis"]
        assert load_axis["address"] == load
        assert load_axis["scaling"]["units"] == "Normalized BFS [%]"


def test_relocated_json_artifacts_keep_target_addresses_and_checksums():
    pack = _json_pack()
    for rom, expected in TARGETS.items():
        rom_entry, jtables = _json_tables(pack, rom)
        romid = rom_entry["rom_id"]
        rt = _runtime32_by_key(rom_entry)

        assert romid["xmlid"] == rom
        assert romid["internal_id_string"] == rom
        assert rt["runtime_b"]["end"] == expected["runtime_b_end"]
        assert rt["runtime_a"]["sum_field"] == expected["checksum_sum"]
        assert rt["runtime_a"]["xor_field"] == expected["checksum_xor"]
        dtc_count = sum(
            1
            for t in jtables.values()
            if t["type"] == "BitwiseSwitch" and t["category"] == "Diagnostics / DTC"
        )
        assert dtc_count > 50
        non_dtc_bitwise = {
            name
            for name, t in jtables.items()
            if t["type"] == "BitwiseSwitch" and t["category"] != "Diagnostics / DTC"
        }
        assert non_dtc_bitwise == {
            "OBD / Emissions Monitor Configuration",
            "Closed-Loop Fueling - LTFT in Open Loop",
            "Knock Sensor Bank Configuration",
        }

        for name, address in expected["switches"].items():
            assert jtables[name]["address"] == address
        assert not any("Rolling Launch" in name for name in jtables)
        assert (
            jtables["Map 1 - Intake CVTC Target - Main"]["address"]
            == expected["intake_cvtc_target"]
        )
        assert (
            jtables["Map 1 - Exhaust CVTC Target - Main"]["address"]
            == expected["exhaust_cvtc_target"]
        )
        assert "Intake CVTC Target - Cold" in jtables
        assert "Intake CVTC Target Correction - High-Detonation State" in jtables
        assert jtables["Exhaust CVTC Target - Cold"]["address"] == expected["exhaust_cvtc_cold"]
        assert (
            jtables["Exhaust CVTC Target Correction - High-Detonation State"]["address"]
            == expected["exhaust_cvtc_correction"]
        )
        assert "Stationary Engine Speed Limit" in jtables
        assert "Stationary Limiter Readiness Threshold" in jtables
        assert "Stationary Limiter Readiness Step" in jtables
        assert "Accelerator Pedal High-State Hysteresis" in jtables


def _scale_confidence_and_logger_bindings(table):
    candidate = {}
    if table.get("scaling") is not None:
        candidate[table["type"]] = table["scaling"]["units"].endswith(" [cand]")
    bindings = set()
    for axis_key in ("x_axis", "y_axis"):
        axis = table.get(axis_key)
        if not axis:
            continue
        if axis.get("kind") == "rom":
            if axis.get("scaling") is not None:
                candidate[axis_key] = axis["scaling"]["units"].endswith(" [cand]")
            assert axis.get("logparam") is None
            if axis.get("channel_key"):
                bindings.add((axis_key, axis["channel_key"]))
    return candidate, bindings


def test_8mfk_artifacts_keep_jk08a_scale_confidence_and_logger_bindings():
    pack = _json_pack()
    _, source = _json_tables(pack, "JK08A")
    published = set(definition_projections.published_channel_fields())
    for rom in TARGETS:
        telemetry_enabled = rom_address_profiles.profile_for_rom(rom).capabilities.can_telemetry
        _, tables = _json_tables(pack, rom)
        for name in sorted(set(source) & set(tables)):
            candidate, bindings = _scale_confidence_and_logger_bindings(tables[name])
            expected, expected_bindings = _scale_confidence_and_logger_bindings(source[name])
            if not telemetry_enabled:
                expected_bindings = {
                    (axis_key, param)
                    for axis_key, param in expected_bindings
                    if param not in published
                }
            # A target-native table may store an axis that JK08A leaves implicit.
            parts = candidate.keys() & expected.keys()
            assert {part: candidate[part] for part in parts} == {
                part: expected[part] for part in parts
            }, (rom, name)
            assert bindings == expected_bindings, (rom, name)


def test_jk78c_artifacts_expose_reviewed_runtime_capabilities():
    pack = _json_pack()
    rom_entry, jtables = _json_tables(pack, "JK78C")
    romid = rom_entry["rom_id"]
    rt = _runtime32_by_key(rom_entry)

    assert romid["xmlid"] == "JK78C"
    assert romid["internal_id_string"] == "JK78C"
    assert romid["memmodel"] == "SH7058"
    assert romid["file_size"] == 1024 * 1024
    assert rt["runtime_b"]["end"] == 0x22604
    assert rt["runtime_b"]["sum_field"] == 0x20404
    assert rt["runtime_b"]["xor_field"] == 0x20408
    assert rt["runtime_a"]["sum_field"] == 0x93DC
    assert rt["runtime_a"]["xor_field"] == 0x93D4
    assert len(rom_entry["tables"]) == len(jtables) > 0
    assert "Engine Speed Limit - Throttle Request - Oil Temperature" in jtables
    assert jtables["Map 1 - Ignition Timing Surface - Hot Coolant"]["address"] == 0x0A10A
    assert jtables["Map 1 - Ignition Timing Surface - Cold Coolant"]["address"] == 0x0A20A
    hot_slot = jtables["Map 3 - Ignition Timing Surface - Hot Coolant"]
    assert hot_slot["address"] == 0x1D000
    assert hot_slot["bit_mask"] == 0x7F
    assert hot_slot["scaling"]["units"] == "deg"
    assert hot_slot["scaling"]["expression"] == "x-64"
    assert jtables["Map 3 - Ignition Timing Surface - Cold Coolant"]["address"] == 0x1D400
    assert not any(
        name.endswith(("Cold State", "High-Octane State", "High-Detonation State"))
        and "Ignition" in name
        for name in jtables
    )
    assert not any("Knock-State Path Enable" in name for name in jtables)
    assert any(
        name.startswith("DTC Monitor Enable ") and table["type"] == "BitwiseSwitch"
        for name, table in jtables.items()
    )
    assert not any("Rolling Launch" in name for name in jtables)
    assert any(name.startswith("Map 2 -") for name in jtables)
    assert "Map 2 - Engine Speed Limit - Fuel Cut" not in jtables
    assert "Map 2 - Engine Speed Limit - Fuel Cut Caps" in jtables
    assert "Map 2 - Engine Speed Limit - Fuel Cut Curves" in jtables
    assert "Map 2 - Engine Speed Limit - Throttle Request" in jtables
    assert "Map 2 - Fuel Compensation - Main - Default" in jtables
    assert "Map 2 - Fuel Compensation - Main - Alternate" in jtables
    assert "CAN Telemetry at Startup" not in jtables
    assert all(table["address"] != 0x099DB0 for table in jtables.values())
    non_dtc_switches = {
        name
        for name, table in jtables.items()
        if table["type"] == "Switch" and not name.startswith("DTC ")
    }
    assert non_dtc_switches == {
        "Developer Immobilizer",
        "Cruise Control Switch",
    }
    assert jtables["Cruise Control Switch"]["address"] == 0x894F
    assert {
        name
        for name, table in jtables.items()
        if table["type"] == "BitwiseSwitch" and table["category"] != "Diagnostics / DTC"
    } == {
        "OBD / Emissions Monitor Configuration",
        "Closed-Loop Fueling - LTFT in Open Loop",
        "Knock Sensor Bank Configuration",
    }
    for name, address in JK78C_MAP_ADDRESSES.items():
        assert jtables[name]["address"] == address


def test_1nd_artifacts_use_shared_sh7059_definition_projection():
    pack = _json_pack()
    for rom in ("1ND0A", "1ND3B"):
        rom_entry, jtables = _json_tables(pack, rom)
        romid = rom_entry["rom_id"]
        rt = _runtime32_by_key(rom_entry)

        assert romid["xmlid"] == rom
        assert romid["internal_id_string"] == rom
        assert romid["ecu_id"] == f"1{rom}"
        assert romid["case_id"] == "8FZ35NEE6"
        assert romid["memmodel"] == "SH7059"
        assert romid["file_size"] == 1536 * 1024
        assert set(rt) == {"runtime_a", "runtime_b"}
        assert rt["runtime_a"]["start"] == 0x8200
        assert rt["runtime_a"]["end"] == 0x180000
        assert rt["runtime_a"]["sum_field"] == 0x9618
        assert rt["runtime_a"]["xor_field"] == 0x9610
        assert rt["runtime_b"]["start"] == 0x2040C
        assert rt["runtime_b"]["end"] == 0x22950
        assert rt["runtime_b"]["sum_field"] == 0x20404
        assert rt["runtime_b"]["xor_field"] == 0x20408
        assert len(rom_entry["tables"]) == len(jtables) > 0
        assert "Engine Speed Limit - Throttle Request - Oil Temperature" in jtables
        assert (
            jtables["Map 1 - Ignition Timing Surface - VVEL State Codes 2 and 8"]["address"]
            == 0x0A410
        )
        assert jtables["Map 1 - Ignition Timing Surface - VVEL State Code 1"]["address"] == 0x0A510
        cold_slot = jtables["Map 3 - Ignition Timing Surface - VVEL State Code 1"]
        assert cold_slot["address"] == 0x132A00
        assert cold_slot["bit_mask"] == 0x7F
        assert not any(
            name.endswith(("Cold State", "High-Octane State", "High-Detonation State"))
            and "Ignition" in name
            for name in jtables
        )
        assert not any("Knock-State Path Enable" in name for name in jtables)
        assert (
            jtables["Map 1 - Ignition Timing Surface - VVEL State Codes 6 and 7"]["address"]
            == 0x0A6D0
        )
        state_slot = jtables["Map 3 - Ignition Timing Surface - VVEL State Code 3"]
        assert state_slot["address"] == 0x1351C0
        assert (state_slot["size_x"], state_slot["size_y"]) == (8, 8)
        assert state_slot["bit_mask"] == 0x7F
        assert (
            jtables["Map 5 - Ignition Timing Surface - VVEL State Codes 6 and 7"]["address"]
            == 0x135540
        )
        assert any(
            name.startswith("DTC Monitor Enable ") and table["type"] == "BitwiseSwitch"
            for name, table in jtables.items()
        )
        assert not any("Rolling Launch" in name for name in jtables)
        assert any(name.startswith("Map 2 -") for name in jtables)
        assert "CAN Telemetry at Startup" not in jtables
        assert jtables["Cruise Control Switch"]["address"] == 0x8A11
        assert "Map 2 - Engine Speed Limit - Fuel Cut" not in jtables
        assert "Map 2 - Engine Speed Limit - Fuel Cut Caps" in jtables
        assert "Map 2 - Engine Speed Limit - Fuel Cut Curves" in jtables
        assert "Map 2 - Engine Speed Limit - Throttle Request" in jtables
        assert "Map 2 - Fuel Compensation - Main - Default" in jtables
        assert "Map 2 - Fuel Compensation - Main - Alternate" in jtables
        assert "Map 2 - Timing-State Addend - Warm DFCO Transition - Default" in jtables
        assert "Map 2 - Timing-State Addend - Warm DFCO Transition - Alternate" in jtables
        non_dtc_switches = {
            name
            for name, table in jtables.items()
            if table["type"] == "Switch" and not name.startswith("DTC ")
        }
        assert non_dtc_switches == {
            "Developer Immobilizer",
            "Cruise Control Switch",
        }
        assert {
            name
            for name, table in jtables.items()
            if table["type"] == "BitwiseSwitch" and table["category"] != "Diagnostics / DTC"
        } == {
            "OBD / Emissions Monitor Configuration",
            "Closed-Loop Fueling - LTFT in Open Loop",
            "Knock Sensor Bank Configuration",
        }
        for name, address in ONE_ND_MAP_ADDRESSES.items():
            assert jtables[name]["address"] == address


def test_1me3b_artifacts_publish_the_correspondence_and_runtime_allocation():
    pack = _json_pack()
    rom_entry, jtables = _json_tables(pack, "1ME3B")
    romid = rom_entry["rom_id"]
    rt = _runtime32_by_key(rom_entry)

    assert romid["xmlid"] == "1ME3B"
    assert romid["internal_id_string"] == "1ME3B"
    assert romid["ecu_id"] == "11ME3B"
    assert romid["case_id"] == "9FZ3V5DD1"
    assert romid["memmodel"] == "SH7059"
    assert romid["file_size"] == 1536 * 1024
    assert set(rt) == {"runtime_a", "runtime_b"}
    assert rt["runtime_a"]["start"] == 0x8200
    assert rt["runtime_a"]["end"] == 0x180000
    assert rt["runtime_a"]["sum_field"] == 0x96FC
    assert rt["runtime_a"]["xor_field"] == 0x96F4
    assert rt["runtime_b"]["start"] == 0x2040C
    assert rt["runtime_b"]["end"] == 0x229CC
    assert rt["runtime_b"]["sum_field"] == 0x20404
    assert rt["runtime_b"]["xor_field"] == 0x20408
    assert len(rom_entry["tables"]) == len(jtables) > 0
    assert "Engine Speed Limit - Throttle Request - Oil Temperature" in jtables
    assert any(name.startswith("DTC ") for name in jtables)
    assert jtables["MAF Factor"]["address"] == 0x08965
    assert jtables["MAF Factor"]["type"] == "1D"
    assert jtables["MAF Factor"]["x_axis"] is None
    assert jtables["Map 1 - Fuel Compensation - Main - Default"]["address"] == 0x0A0F4
    assert jtables["Map 1 - Fuel Compensation - Main - Alternate"]["address"] == 0x0A1F4
    assert jtables["VVEL Duration Target - Running"]["address"] == 0x17276
    assert jtables["VVEL Duration Target - Hot Intake Idle"]["address"] == 0x0E17C
    assert jtables["Base Fuel Schedule K-Value"]["address"] == 0x09170
    assert jtables["Developer Immobilizer"]["address"] == 0x8671
    assert not any(
        name.endswith(("Cold State", "High-Octane State", "High-Detonation State"))
        and "Ignition" in name
        for name in jtables
    )
    hot = jtables["Map 1 - Ignition Timing Surface - VVEL State Codes 2 and 8"]
    assert hot["address"] == 0x0A344
    assert hot["bit_mask"] == 0x7F
    assert jtables["Map 1 - Ignition Timing Surface - VVEL State Code 1"]["address"] == 0x0A444
    cold_slot = jtables["Map 3 - Ignition Timing Surface - VVEL State Code 1"]
    assert cold_slot["address"] == 0x13BA00
    assert cold_slot["bit_mask"] == 0x7F
    assert jtables["Map 1 - Ignition Timing Surface - VVEL State Code 3"]["address"] == 0x0A544
    assert (
        jtables["Map 1 - Ignition Timing Surface - VVEL State Codes 6 and 7"]["address"] == 0x0A604
    )
    state_slot = jtables["Map 3 - Ignition Timing Surface - VVEL State Code 3"]
    assert state_slot["address"] == 0x13E1C0
    assert (state_slot["size_x"], state_slot["size_y"]) == (8, 8)
    assert state_slot["bit_mask"] == 0x7F
    assert (
        jtables["Map 5 - Ignition Timing Surface - VVEL State Codes 6 and 7"]["address"] == 0x13E540
    )
    assert not any("Rolling Launch" in name for name in jtables)
    assert "CAN Telemetry at Startup" not in jtables
    assert "Map 2 - Engine Speed Limit - Fuel Cut" not in jtables
    assert jtables["Map 2 - Engine Speed Limit - Fuel Cut Caps"]["address"] == 0x13B4F4
    assert jtables["Map 2 - Engine Speed Limit - Fuel Cut Curves"]["address"] == 0x13C6E0
    assert jtables["Map 2 - Engine Speed Limit - Throttle Request"]["address"] == 0x13C520
    assert "Map 2 - Fuel Compensation - Main - Default" in jtables
    assert "Map 2 - Fuel Compensation - Main - Alternate" in jtables
    assert {
        name
        for name, table in jtables.items()
        if table["type"] == "Switch" and not name.startswith("DTC ")
    } == {
        "Developer Immobilizer",
        "Cruise Control Switch",
    }
    assert jtables["Cruise Control Switch"]["address"] == 0x8A62
    assert {
        name
        for name, table in jtables.items()
        if table["type"] == "BitwiseSwitch" and table["category"] != "Diagnostics / DTC"
    } == {
        "OBD / Emissions Monitor Configuration",
        "Closed-Loop Fueling - LTFT in Open Loop",
        "Knock Sensor Bank Configuration",
    }
