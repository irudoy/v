import json
from pathlib import Path
import xml.etree.ElementTree as ET

from tools.mapkit import rom as romkit


ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"
ROMS = ("JK00A", "JK03A", "JK03B", "JK08A")


def _rom_defs_pack():
    raw = json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))
    return {"roms": {entry["rom_id"]["xmlid"]: entry for entry in raw["roms"]}}


def _romraider_signature(path):
    root = ET.parse(path).getroot()
    rom = root.find("rom")
    romid = rom.find("romid")
    tables = rom.findall("table")
    checksums = rom.findall("checksum")
    return {
        "xmlid": romid.findtext("xmlid"),
        "internalid": romid.findtext("internalidstring"),
        "flashmethod": romid.findtext("flashmethod"),
        "table_addresses": sorted(
            table.get("storageaddress") for table in tables
        ),
        "checksums": sorted(
            tuple(sorted(checksum.attrib.items())) for checksum in checksums
        ),
    }


def _json_signature(rom_entry):
    tables = rom_entry["tables"]
    return {
        "xmlid": rom_entry["rom_id"]["xmlid"],
        "internalid": rom_entry["rom_id"]["internal_id_string"],
        "cal_tables": sum(1 for t in tables if t["type"] in {"1D", "2D", "3D"}),
        "switches": sum(1 for t in tables if t["type"] == "Switch"),
        "bitwise": sum(1 for t in tables if t["type"] == "BitwiseSwitch"),
        "table_addresses": sorted(t["address"] for t in tables),
        "checksum_layout": rom_entry["checksum_layout"],
    }


def test_exact_family_editor_artifacts_share_structure_and_keep_identity():
    pack = _rom_defs_pack()
    xml = {
        rom: _romraider_signature(DEFS / f"{rom}.xml")
        for rom in ROMS
    }
    json_sigs = {
        rom: _json_signature(pack["roms"][rom])
        for rom in ROMS
    }
    canonical_xml = xml["JK08A"]
    canonical_json = json_sigs["JK08A"]

    for rom in ROMS:
        assert xml[rom]["xmlid"] == rom
        assert xml[rom]["internalid"] == rom
        assert xml[rom]["flashmethod"] is None
        assert xml[rom]["table_addresses"] == canonical_xml["table_addresses"]
        assert xml[rom]["checksums"] == canonical_xml["checksums"]
        assert json_sigs[rom]["xmlid"] == rom
        assert json_sigs[rom]["internalid"] == rom
        assert json_sigs[rom]["cal_tables"] == canonical_json["cal_tables"]
        assert json_sigs[rom]["switches"] == canonical_json["switches"]
        assert json_sigs[rom]["bitwise"] == canonical_json["bitwise"]
        assert json_sigs[rom]["table_addresses"] == canonical_json["table_addresses"]
        assert json_sigs[rom]["checksum_layout"] == canonical_json["checksum_layout"]
        if rom != "JK08A":
            xml_text = (DEFS / f"{rom}.xml").read_text(encoding="utf-8")
            assert f"defs/analysis/calibration/{rom}.notes.md" not in xml_text
            assert "defs/analysis/calibration/JK08A.notes.md" in xml_text


def test_1ek7a_editors_publish_the_1me3b_stock_calibration_roles():
    pack = _rom_defs_pack()
    extra_banks = tuple(f"Map {bank} - " for bank in range(2, 6))
    for source_kind in ("json", "xml"):
        stock_names = {}
        for rom in ("1ME3B", "1EK7A"):
            if source_kind == "json":
                names = [
                    table["name"]
                    for table in pack["roms"][rom]["tables"]
                    if table["type"] in {"1D", "2D", "3D"}
                ]
            else:
                root = ET.parse(DEFS / f"{rom}.xml").getroot()
                names = [table.get("name") for table in root.findall("rom/table")
                         if table.get("type") in {"1D", "2D", "3D"}]
            stock = [name.removeprefix("Map 1 - ").removesuffix(" [stored count]")
                     for name in names
                     if not name.startswith(extra_banks)]
            stock_names[rom] = set(stock)
            assert len(stock_names[rom]) == len(stock)
        assert stock_names["1EK7A"] == stock_names["1ME3B"]


def test_1ek7a_knock_threshold_uses_its_stock_engine_speed_grid():
    pack = _rom_defs_pack()
    image = romkit.load("1EK7A")
    rpm = [str(int(raw * 12.5)) for raw in image.values(0x1767E, 16, "uint16")]
    xml = ET.parse(DEFS / "1EK7A.xml").getroot()
    table = xml.find("rom/table[@storageaddress='0x12264']")
    assert table.find("scaling").get("units") == "Stored count"
    assert [cell.text for cell in table.findall("table[@type='Static X Axis']/data")] == rpm

    json_table = next(
        t for t in pack["roms"]["1EK7A"]["tables"]
        if t["name"] == "Knock Threshold by Evaluator Channel"
    )
    assert json_table["address"] == 0x12264
    assert json_table["scaling"]["units"] == "Stored count"
    assert [format(v, ".15g") for v in json_table["x_axis"]["static_values"]] == rpm
