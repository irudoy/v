#!/usr/bin/env python3
"""Validate map-switching models against primary JSON and compatibility XML definitions."""

import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import launch_control_layout
from patches import map_switching_layout
from patches import rom_checksums
from tools.mapkit import (
    build_rom_defs,
    emit_def,
    launch_control as launch_projection,
    presentation as presentation_policy,
)


def validate():
    layout = map_switching_layout.load_layout()
    image = map_switching_layout.validate_image(layout)
    model = emit_def.build_target_model(layout.rom)
    projection = model.definition_projection
    if projection is None:
        raise ValueError("common JK08A definition disables map switching")
    if projection.map_switching is None:
        raise ValueError("common JK08A definition disables map switching")
    if projection.rolling_launch is None:
        raise ValueError("common JK08A definition disables Rolling Launch controls")
    if projection.rotational_idle is None:
        raise ValueError("common JK08A definition disables Rotational Idle controls")

    rom_json = build_rom_defs.build_rom_entry(
        model,
        checksum_layout=rom_checksums.layout_for_rom(layout.rom, for_build=False),
        logparam_map=build_rom_defs._logparam_to_channel_map(),
    )
    romraider_xml = emit_def.render_xml(model)
    ET.fromstring(romraider_xml)

    materialized = map_switching_layout.materialize_calibration_copies(
        layout, image
    )
    for family in layout.families:
        source = materialized[
            family.canonical_address :
            family.canonical_address + family.byte_length
        ]
        for address in family.all_slot_addresses:
            if (
                materialized[address : address + family.byte_length]
                != source
            ):
                raise ValueError(
                    f"{family.key}: slot at {address:#x} differs from map 1"
                )

    json_tables = {
        (t["name"], t["address"], t["category"]): t for t in rom_json["tables"]
    }
    json_by_name = {t["name"]: t for t in rom_json["tables"]}

    if "Map 5 - Exhaust CVTC Target - Main" not in json_by_name:
        raise ValueError("JSON projection lacks Map 5 exhaust CVTC target")
    if (
        json_by_name["Map 5 - Exhaust CVTC Target - Main"]["category"]
        != "Variable Valve Timing / Exhaust Cam"
    ):
        raise ValueError("JSON projection lacks the exhaust CVTC group")
    if any(t["category"].startswith("Map Switching") for t in rom_json["tables"]):
        raise ValueError("JSON projection creates a separate map-switching group")
    if 'name="Map 5 - Exhaust CVTC Target - Main"' not in romraider_xml:
        raise ValueError("RomRaider projection lacks Map 5 exhaust CVTC target")
    if 'category="Variable Valve Timing//Exhaust Cam"' not in romraider_xml:
        raise ValueError("RomRaider projection lacks the exhaust CVTC group")
    if "Map Switching//" in romraider_xml:
        raise ValueError(
            "RomRaider projection creates a separate map-switching group"
        )
    if projection.slot_editor_view_count != 70:
        raise ValueError(
            "runtime does not expose 70 slot-specific editor views"
        )
    launch = projection.rolling_launch
    configuration = launch_control_layout.load_layout().configuration.start
    if (
        launch.stationary_enable_mask_address
        != f"{configuration + launch_projection.STATIONARY_ENABLE_MASK_OFFSET:08x}"
    ):
        raise ValueError("Launch Control stationary enable mask address differs")
    if (
        launch.rolling_enable_mask_address
        != f"{configuration + launch_projection.ROLLING_ENABLE_MASK_OFFSET:08x}"
    ):
        raise ValueError("Launch Control rolling enable mask address differs")
    if (
        launch.pedal_requirement_address
        != f"{configuration + launch_projection.ROLLING_PEDAL_REQUIREMENT_OFFSET:08x}"
    ):
        raise ValueError("Launch Control pedal_requirement_address differs")
    expected_controls = {
        control.key: (control.name, configuration + control.offset)
        for control in launch_projection.ALL_CONTROLS
    }
    if dict(launch.control_addresses) != {
        key: f"{address:08x}" for key, (_name, address) in expected_controls.items()
    }:
        raise ValueError("Launch Control control addresses differ")
    if launch.masked_view_count != 0:
        raise ValueError("Launch Control still exposes masked table views")
    if launch.table_count != len(expected_controls) or launch.switch_count != 0:
        raise ValueError(
            "runtime does not expose one table per Launch Control control and "
            "zero legacy pedal switches"
        )
    if launch.bitwise_switch_count != 2 or launch.enable_bit_count != 10:
        raise ValueError(
            "runtime does not expose two five-bit map-enable switches"
        )
    for name, address in expected_controls.values():
        entry = json_by_name.get(name)
        if entry is None or entry["address"] != address:
            raise ValueError(f"JSON projection lacks {name} at {address:#x}")
        if entry["type"] != "1D" or entry["x_axis"] is not None or entry["y_axis"] is not None:
            raise ValueError(f"JSON projection does not emit {name} as a native 1D scalar")
        if (
            name not in romraider_xml
            or f'storageaddress="0x{address:X}"' not in romraider_xml
        ):
            raise ValueError(f"RomRaider projection lacks {name}")
    bitwise_json = [t for t in rom_json["tables"] if t["type"] == "BitwiseSwitch"]
    if len(bitwise_json) != 3:
        raise ValueError("JSON projection lacks the expected three bitwise switches")
    all_bit_names = {
        bit["name"] for sw in bitwise_json for bit in (sw["bits"] or ())
    }
    if len(all_bit_names) != 15:
        raise ValueError("JSON bitwise switches do not contain fifteen bits")
    if romraider_xml.count('type="BitwiseSwitch"') != 3:
        raise ValueError(
            "RomRaider projection lacks the expected three bitwise switches"
        )
    if romraider_xml.count("<bit ") != 15:
        raise ValueError(
            "RomRaider bitwise switches do not contain fifteen bits"
        )
    for slot in range(1, 6):
        for branch_label in ("Stationary", "Rolling"):
            bit_name = f"Map {slot} - {branch_label} Launch Enable"
            if bit_name not in all_bit_names:
                raise ValueError(f"JSON bitwise switch lacks {bit_name}")
            if bit_name not in romraider_xml:
                raise ValueError(f"RomRaider bitwise switch lacks {bit_name}")
        ri_bit = f"Map {slot} - Rotational Idle Enable"
        if ri_bit not in all_bit_names:
            raise ValueError(f"JSON bitwise switch lacks {ri_bit}")
        if ri_bit not in romraider_xml:
            raise ValueError(f"RomRaider bitwise switch lacks {ri_bit}")
    ri = projection.rotational_idle
    if ri.table_count != 18 or ri.bitwise_switch_count != 1 or ri.enable_bit_count != 5:
        raise ValueError("Rotational Idle projection counts differ")
    for name in (
        "Rotational Idle Maximum Cut Fraction (Engineering)",
        "Rotational Idle Map 1 Target RPM",
        "Rotational Idle Map 5 Fixed Ignition Timing",
    ):
        entry = json_by_name.get(name)
        if entry is None or entry["type"] != "1D" or entry["x_axis"] is not None:
            raise ValueError(f"JSON projection lacks native 1D scalar {name}")
        if name not in romraider_xml:
            raise ValueError(f"RomRaider projection lacks {name}")

    xml_path = emit_def.xml_path_for_rom(layout.rom)
    xml_text = xml_path.read_text(encoding="utf-8")
    if "JK08A-MS5" in xml_text:
        raise ValueError("common XML definition contains a separate MS5 identity")
    xml_rom = emit_def.resolve_xml_rom(xml_path, xmlid=layout.rom)
    xml_id = xml_rom.findtext("./romid/xmlid")
    if xml_id != layout.rom:
        raise ValueError(
            f"common RomRaider identity is {xml_id!r}, expected {layout.rom}"
        )
    xml_tables = {
        (
            table.get("name"),
            table.get("storageaddress"),
            table.get("category"),
        )
        for table in xml_rom.findall("./table")
    }
    for family in layout.families:
        for slot, address in enumerate(family.all_slot_addresses, 1):
            key = f"{address:08x}"
            name = projection.overrides["table"][key]["name"]
            category = projection.overrides["table"][key]["category"]
            expected = (
                name,
                emit_def.hexa(address),
                presentation_policy.romraider_category_name(category),
            )
            if expected not in xml_tables:
                raise ValueError(
                    f"common RomRaider definition lacks {name} at "
                    f"{address:#x}"
                )
            if (name, address, category) not in json_tables:
                raise ValueError(
                    f"JSON definition lacks {name} at {address:#x}"
                )

    pack_path = ROOT / "defs" / "vq-rom-defs.json"
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    tracked_rom = next(
        (entry for entry in pack["roms"] if entry["rom_id"]["xmlid"] == layout.rom),
        None,
    )
    if tracked_rom != rom_json:
        raise ValueError(
            "tracked defs/vq-rom-defs.json JK08A entry differs from the projection"
        )

    return {
        "canonical_graph_maps": model.catalog_map_count,
        "projected_maps": len(model.maps),
        "calibration_tables": len(model.emit),
        "masked_views": len(model.view_entries),
        "slot_tables": projection.slot_table_count,
        "slot_masked_views": projection.slot_masked_view_count,
        "slot_editor_views": projection.slot_editor_view_count,
        "rolling_launch_tables": projection.rolling_launch.table_count,
        "rolling_launch_switches": projection.rolling_launch.switch_count,
        "rolling_launch_bitwise_switches": (
            projection.rolling_launch.bitwise_switch_count
        ),
        "rolling_launch_enable_bits": projection.rolling_launch.enable_bit_count,
        "rotational_idle_tables": projection.rotational_idle.table_count,
        "rotational_idle_bitwise_switches": (
            projection.rotational_idle.bitwise_switch_count
        ),
        "json_tables": len(rom_json["tables"]),
    }


def main():
    stats = validate()
    print(
        "map-switching definition model: "
        + ", ".join(f"{key}={value}" for key, value in stats.items())
    )
    print("status=PASS; primary JSON and compatibility XML matched; no ROM file was written")


if __name__ == "__main__":
    main()
