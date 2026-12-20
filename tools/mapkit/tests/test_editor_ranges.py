"""Editor writes fit builder storage; protected axis labels retain stock data."""

import json
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET

import pytest

from patches import rom_checksums
from tools.mapkit import definition_targets, editor_ranges, rom as romkit


ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("kind", ("table", "axis", "switch"))
def test_complete_editor_extent_must_fit_one_builder_range(kind):
    if kind in {"table", "axis"}:
        xml = ('<roms><table type="2D" name="probe" storageaddress="0x10" '
               'storagetype="uint16" sizex="2"/></roms>')
    else:
        xml = ('<roms><table type="Switch" name="probe" storageaddress="0x10">'
               '<state data="00 01 02 03"/></table></roms>')
    editor_ranges.require_coverage("probe", xml, ((0x10, 0x14),))
    with pytest.raises(ValueError, match="outside builder"):
        editor_ranges.require_coverage("probe", xml, ((0x10, 0x13),))
    with pytest.raises(ValueError, match="outside builder"):
        editor_ranges.require_coverage("probe", xml, ((0x10, 0x12), (0x12, 0x14)))


@pytest.mark.parametrize("kind", ("table", "axis", "switch", "bitwise"))
def test_complete_json_extent_must_fit_one_builder_range(kind):
    if kind == "table":
        rom_entry = {
            "tables": [{
                "name": "probe",
                "type": "2D",
                "address": 0x10,
                "storage_type": "uint16",
                "size_x": 2,
                "size_y": 1,
            }]
        }
    elif kind == "axis":
        rom_entry = {
            "tables": [{
                "name": "probe",
                "type": "2D",
                "address": 0x10,
                "storage_type": "uint8",
                "size_x": 2,
                "size_y": 1,
                "x_axis": {
                    "kind": "rom",
                    "address": 0x10,
                    "storage_type": "uint16",
                    "length": 2,
                },
            }]
        }
    elif kind == "switch":
        rom_entry = {
            "tables": [{
                "name": "probe",
                "type": "Switch",
                "address": 0x10,
                "states": [
                    {"name": "Stock", "data_hex": "00 01 02 03"},
                    {"name": "Patched", "data_hex": "00 00 00 00"},
                ],
            }]
        }
    else:
        rom_entry = {
            "tables": [{
                "name": "probe",
                "type": "BitwiseSwitch",
                "address": 0x10,
                "storage_type": "uint32",
                "size_x": 1,
                "size_y": 1,
            }]
        }
    editor_ranges.require_json_coverage("probe", rom_entry, ((0x10, 0x14),))
    with pytest.raises(ValueError, match="outside builder"):
        editor_ranges.require_json_coverage("probe", rom_entry, ((0x10, 0x13),))
    with pytest.raises(ValueError, match="outside builder"):
        editor_ranges.require_json_coverage("probe", rom_entry, ((0x10, 0x12), (0x12, 0x14)))


def test_json_multi_segment_switch_must_fit_builder_ranges():
    rom_entry = {
        "tables": [{
            "name": "DTC P0420 - Catalyst System Efficiency Below Threshold Bank 1",
            "type": "Switch",
            "address": 0x10,
            "states": [
                {
                    "name": "Enabled (Stock)",
                    "segments": [
                        {"address": 0x10, "data_hex": "06 06 0C 00"},
                        {"address": 0x30, "data_hex": "00 A0"},
                    ],
                },
                {
                    "name": "Disabled",
                    "segments": [
                        {"address": 0x10, "data_hex": "00 00 00 00"},
                        {"address": 0x30, "data_hex": "00 00"},
                    ],
                },
            ],
        }]
    }
    editor_ranges.require_json_coverage("probe", rom_entry, ((0x10, 0x14), (0x30, 0x32)))
    with pytest.raises(ValueError, match="segment #1"):
        editor_ranges.require_json_coverage("probe", rom_entry, ((0x10, 0x14), (0x30, 0x31)))


def test_json_mirror_addresses_must_fit_builder_ranges():
    rom_entry = {
        "tables": [{
            "name": "probe",
            "type": "2D",
            "address": 0x10,
            "mirrors": [0x20],
            "storage_type": "uint16",
            "size_x": 2,
            "size_y": 1,
            "x_axis": {
                "kind": "rom",
                "address": 0x30,
                "mirrors": [0x40],
                "storage_type": "uint16",
                "length": 2,
            },
        }]
    }
    editor_ranges.require_json_coverage(
        "probe", rom_entry, ((0x10, 0x14), (0x20, 0x24), (0x30, 0x34), (0x40, 0x44))
    )
    with pytest.raises(ValueError, match="mirror"):
        editor_ranges.require_json_coverage(
            "probe", rom_entry, ((0x10, 0x14), (0x30, 0x34), (0x40, 0x44))
        )
    with pytest.raises(ValueError, match="x_axis mirror"):
        editor_ranges.require_json_coverage(
            "probe", rom_entry, ((0x10, 0x14), (0x20, 0x24), (0x30, 0x34))
        )


def test_protected_axis_labels_use_exact_image_points_without_mutating_facts():
    image = romkit.Image("probe", None, bytes.fromhex("00001000"))
    axis = dict(addr="00000000", len=2, storagetype="uint16", scale_expr="x*100/40960")
    with patch.object(editor_ranges, "writable_ranges", return_value=((10, 20),)):
        result = editor_ranges.bind_axes("probe", image, {axis["addr"]: axis}, {axis["addr"]})
    assert result[axis["addr"]]["read_only_values"] == ["0", "10"]
    assert "read_only_values" not in axis


def test_editor_without_runtime_uses_stock_checksum_domain():
    rom = 'editor-probe'
    layout = rom_checksums.layout_for_rom('1ME3B')
    with patch.object(editor_ranges.rom_checksums, 'layout_for_rom', return_value=layout):
        ranges = editor_ranges.writable_ranges(rom)
    assert editor_ranges.contains(ranges, 0x9000, 2)
    assert not editor_ranges.contains(ranges, 0x8204, 2)
    assert not editor_ranges.contains(ranges, layout.runtime_a_xor_field, 4)
    assert not editor_ranges.contains(ranges, 0x20000, 2)


@pytest.fixture(scope="module")
def rom_defs_pack():
    from tools.mapkit import build_rom_defs

    raw = json.loads((ROOT / "defs/vq-rom-defs.json").read_text(encoding="utf-8"))
    return build_rom_defs.resolve_pack_roms(raw)


@pytest.mark.parametrize("rom", definition_targets.registered_targets())
def test_registered_editor_artifacts_fit_builder_ranges(rom, rom_defs_pack):
    from tools.mapkit import emit_def

    editor_ranges.require_json_coverage(rom, rom_defs_pack[rom])
    resolved_xml = ET.tostring(
        emit_def.resolve_rom_xml(rom), encoding="unicode"
    )
    editor_ranges.require_coverage(rom, resolved_xml)


@pytest.mark.parametrize("rom", definition_targets.registered_targets())
def test_registered_torque_axis_labels_match_each_stock_image(rom, rom_defs_pack):
    from tools.mapkit import emit_def

    target = definition_targets.load_target(rom)
    address = "0002378c"
    if target.definition_projection is not None:
        bindings = [row.target for row in target.definition_projection.bindings
                    if row.entity == "Axis" and row.source == address and row.mapped]
        assert len(set(bindings)) == 1
        address = bindings[0]
    expected = [format(value * 100 / 40960, ".15g")
                for value in target.image.values(address, 16, "uint16")]
    json_table = next(
        row for row in rom_defs_pack[rom]["tables"]
        if row["name"] == "Engine Torque Surface"
    )
    assert json_table["x_axis"]["kind"] == "static"
    assert [format(v, ".15g") for v in json_table["x_axis"]["static_values"]] == expected

    xml = emit_def.resolve_rom_xml(rom)
    table = next(row for row in xml.iter("table")
                 if row.get("name") == "Engine Torque Surface")
    axis = table.find("./table[@type='Static X Axis']")
    assert axis is not None
    assert "storageaddress" not in axis.attrib
    assert [item.text for item in axis.findall("data")] == expected
