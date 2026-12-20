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


from tools import rom_supersessions

ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"
ROMS = sorted(path.stem for path in DEFS.glob("*.xml"))
CAL_TYPES = {"1D", "2D", "3D"}


@pytest.fixture(scope="module")
def rom_defs_document():
    return json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def rom_defs_pack(rom_defs_document):
    return {entry["rom_id"]["xmlid"]: entry for entry in rom_defs_document["roms"]}


def test_json_pack_projects_supersessions(rom_defs_document):
    assert rom_defs_document["schema_version"] == 1
    assert isinstance(rom_defs_document["supersessions"], dict)
    expected = rom_supersessions.export_json(rom_supersessions.load_registry())
    assert rom_defs_document["supersessions"] == expected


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
        if states[0].get("segments") is not None:
            segs_0 = states[0]["segments"]
            segs_1 = states[1]["segments"]
            assert len(segs_0) == len(segs_1)
            for s0, s1 in zip(segs_0, segs_1):
                assert s0["address"] == s1["address"]
                stock = s0["data_hex"].replace(" ", "").lower()
                patched = s1["data_hex"].replace(" ", "").lower()
                assert len(stock) == len(patched)
                ranges.add((s0["address"], len(stock) // 2, stock, patched))
        else:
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
    xml_entries = sorted(
        (table.get("type"), int(table.get("storageaddress"), 16))
        for table in root.findall("table")
        if table.get("type") in CAL_TYPES
    )
    json_entries = []
    for table in rom_defs_pack[rom]["tables"]:
        if table["type"] not in CAL_TYPES:
            continue
        assert not table["name"].endswith(" - Validation Copy"), (rom, table["name"])
        assert ", Second Copy" not in table["name"], (rom, table["name"])
        json_entries.append((table["type"], table["address"]))
        for mirror_addr in table.get("mirrors", ()):
            json_entries.append((table["type"], mirror_addr))
    assert xml_entries == sorted(json_entries)


@pytest.mark.parametrize("rom", ROMS)
def test_dbw_validation_pairs_are_folded_into_synchronized_mirrors(rom, rom_defs_pack):
    by_name = {table["name"]: table for table in rom_defs_pack[rom]["tables"]}
    qh0 = by_name["Requested Torque Conversion by QH0"]
    assert len(qh0.get("mirrors", ())) == 1
    assert len(qh0["x_axis"].get("mirrors", ())) == 1
    assert len(qh0["y_axis"].get("mirrors", ())) == 1

    throttle = by_name["Throttle Angle-to-Area Conversion"]
    assert len(throttle.get("mirrors", ())) == 1
    assert len(throttle["x_axis"].get("mirrors", ())) == 1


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
def test_json_dtc_switches_are_unified_with_clean_titles(rom, rom_defs_pack):
    dtc_tables = [
        table
        for table in rom_defs_pack[rom]["tables"]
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
                assert isinstance(segs, list) and len(segs) == 2
                assert len(bytes.fromhex(segs[0]["data_hex"])) == 12
                assert len(bytes.fromhex(segs[1]["data_hex"])) == 2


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
