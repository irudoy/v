"""Primary JSON pack and compatibility RomRaider XML must publish the same entities.

Both projections render from the same validated TargetDefinitionModel. Every
calibration table, reversible switch, and bitwise switch must match across all
registered ROM targets, and every 1x1 calibration scalar must be emitted as a
native 1D parameter without synthetic axes.
"""

import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"
ROMS = sorted(path.stem for path in DEFS.glob("*.xml"))
CAL_TYPES = {"1D", "2D", "3D"}


@pytest.fixture(scope="module")
def rom_defs_pack():
    raw = json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))
    return {entry["rom_id"]["xmlid"]: entry for entry in raw["roms"]}


def _romraider_ranges(rom):
    """Return every reversible RomRaider Switch range as address, stock and patched."""
    root = ET.parse(DEFS / f"{rom}.xml").getroot().find("./rom")
    ranges = set()
    for table in root.findall("table"):
        if table.get("type") != "Switch":
            continue
        states = table.findall("state")
        assert len(states) == 2, f"{rom}: {table.get('name')} is not two-state"
        address = int(table.get("storageaddress"), 16)
        stock, patched = (
            state.get("data").replace(" ", "").lower() for state in states
        )
        assert len(stock) == len(patched)
        ranges.add((address, len(stock) // 2, stock, patched))
    return ranges


def _json_ranges(rom_entry):
    """Return every reversible JSON Switch range as address, stock and patched."""
    ranges = set()
    for table in rom_entry["tables"]:
        if table["type"] != "Switch":
            continue
        states = table["states"]
        assert len(states) == 2, f"{table['name']} is not two-state"
        stock, patched = (
            state["data_hex"].replace(" ", "").lower() for state in states
        )
        assert len(stock) == len(patched)
        ranges.add((table["address"], len(stock) // 2, stock, patched))
    return ranges


def test_json_pack_covers_every_registered_rom(rom_defs_pack):
    assert sorted(rom_defs_pack) == ROMS


@pytest.mark.parametrize("rom", ROMS)
def test_calibration_tables_match(rom, rom_defs_pack):
    root = ET.parse(DEFS / f"{rom}.xml").getroot().find("./rom")
    xml_tables = sorted(
        (table.get("name"), table.get("type"), int(table.get("storageaddress"), 16))
        for table in root.findall("table")
        if table.get("type") in CAL_TYPES
    )
    json_tables = sorted(
        (table["name"], table["type"], table["address"])
        for table in rom_defs_pack[rom]["tables"]
        if table["type"] in CAL_TYPES
    )
    assert xml_tables == json_tables


@pytest.mark.parametrize("rom", ROMS)
def test_scalar_parameters_emit_as_native_1d_without_synthetic_axes(rom, rom_defs_pack):
    rom_entry = rom_defs_pack[rom]
    scalars = [
        table for table in rom_entry["tables"]
        if table["type"] in CAL_TYPES and table["size_x"] == 1 and table["size_y"] == 1
    ]
    assert scalars, f"{rom}: expected at least one 1x1 calibration scalar"
    for table in scalars:
        assert table["type"] == "1D", f"{rom}: {table['name']} should be 1D"
        assert table["x_axis"] is None, f"{rom}: {table['name']} has synthetic x_axis"
        assert table["y_axis"] is None, f"{rom}: {table['name']} has synthetic y_axis"

    root = ET.parse(DEFS / f"{rom}.xml").getroot().find("./rom")
    scalar_names = {table["name"] for table in scalars}
    for node in root.findall("table"):
        if node.get("name") in scalar_names and node.get("type") in CAL_TYPES:
            assert node.get("type") == "1D"
            assert "sizex" not in node.attrib
            assert node.findall("table") == []


@pytest.mark.parametrize("rom", ROMS)
def test_reversible_ranges_match(rom, rom_defs_pack):
    assert _romraider_ranges(rom) == _json_ranges(rom_defs_pack[rom])


@pytest.mark.parametrize("rom", ROMS)
def test_bitwise_switch_bits_match(rom, rom_defs_pack):
    root = ET.parse(DEFS / f"{rom}.xml").getroot().find("./rom")
    xml_bits = set()
    for table in root.findall("table"):
        if table.get("type") != "BitwiseSwitch":
            continue
        address = int(table.get("storageaddress"), 16)
        for bit in table.findall("bit"):
            xml_bits.add((address, 1 << int(bit.get("position")),
                          bit.get("name")))
    json_bits = set()
    for table in rom_defs_pack[rom]["tables"]:
        if table["type"] != "BitwiseSwitch":
            continue
        for bit in table["bits"]:
            json_bits.add((table["address"], 1 << int(bit["position"]), bit["name"]))
    assert xml_bits == json_bits
