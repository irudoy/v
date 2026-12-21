"""Contract checks for the project-native JSON ROM definition pack."""

import json
from pathlib import Path

import pytest

from tools import rom_supersessions
from tools.mapkit import build_rom_defs, definition_targets, rom_defs_pack

ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"
ROMS = sorted(definition_targets.registered_targets())
CAL_TYPES = {"1D", "2D", "3D"}


@pytest.fixture(scope="module")
def rom_defs_document():
    return rom_defs_pack.load_pack_document(DEFS / "rom-defs")


@pytest.fixture(scope="module")
def rom_defs_resolved():
    return rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")


def test_json_pack_projects_supersessions(rom_defs_document):
    assert rom_defs_document["schema_version"] == 1
    assert isinstance(rom_defs_document["supersessions"], dict)
    expected = rom_supersessions.export_json(rom_supersessions.load_registry())
    assert rom_defs_document["supersessions"] == expected


def test_json_pack_covers_every_registered_rom(rom_defs_resolved):
    assert sorted(rom_defs_resolved) == ROMS


@pytest.mark.parametrize("rom", ROMS)
def test_dbw_validation_pairs_are_folded_into_synchronized_mirrors(rom, rom_defs_resolved):
    by_name = {table["name"]: table for table in rom_defs_resolved[rom]["tables"]}
    for table in rom_defs_resolved[rom]["tables"]:
        if table["type"] in CAL_TYPES:
            assert not table["name"].endswith(" - Validation Copy"), (rom, table["name"])
            assert ", Second Copy" not in table["name"], (rom, table["name"])

    qh0 = by_name["Requested Torque Conversion by QH0"]
    assert len(qh0.get("mirrors", ())) == 1
    assert len(qh0["x_axis"].get("mirrors", ())) == 1
    assert len(qh0["y_axis"].get("mirrors", ())) == 1

    throttle = by_name["Throttle Angle-to-Area Conversion"]
    assert len(throttle.get("mirrors", ())) == 1
    assert len(throttle["x_axis"].get("mirrors", ())) == 1


@pytest.mark.parametrize("rom", ROMS)
def test_scalar_parameters_emit_as_native_1d_without_synthetic_axes(rom, rom_defs_resolved):
    rom_entry = rom_defs_resolved[rom]
    scalars = [
        table
        for table in rom_entry["tables"]
        if table["type"] in CAL_TYPES and table["size_x"] == 1 and table["size_y"] == 1
    ]
    assert scalars, f"{rom}: expected at least one 1x1 calibration scalar"
    for table in scalars:
        assert table["type"] == "1D", f"{rom}: {table['name']} should be 1D"
        assert table["x_axis"] is None, f"{rom}: {table['name']} has synthetic x_axis"
        assert table["y_axis"] is None, f"{rom}: {table['name']} has synthetic y_axis"


@pytest.mark.parametrize("rom", ROMS)
def test_json_dtc_switches_are_unified_with_clean_titles(rom, rom_defs_resolved):
    dtc_tables = [
        table
        for table in rom_defs_resolved[rom]["tables"]
        if table["type"] == "Switch" and table["category"] == "Diagnostics / DTC"
    ]
    assert dtc_tables, f"{rom}: expected at least one DTC switch"
    names = [table["name"] for table in dtc_tables]
    assert len(names) == len(set(names)), f"{rom}: duplicate DTC switch titles"
    for table in dtc_tables:
        name = table["name"]
        assert "1/2 Descriptor" not in name
        assert "2/2 Attribute" not in name
        assert "[index " not in name
        assert name.startswith("DTC ") and " - " in name
        code = name.split()[1]
        assert f"({code})" not in name
        if code == "P1610":
            assert "segments" not in table["states"][0]
            assert name == "DTC P1610 - NATS Lock Mode Immobilizer Fault"
        else:
            for st in table["states"]:
                segs = st.get("segments")
                assert isinstance(segs, (list, tuple)) and len(segs) == 2
                assert len(bytes.fromhex(segs[0]["data_hex"])) == 12
                assert len(bytes.fromhex(segs[1]["data_hex"])) == 2
