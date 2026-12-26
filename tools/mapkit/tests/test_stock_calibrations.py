"""Tests for 34-layout silicon-verified stock calibrations and DBW mirrors."""

from __future__ import annotations

from pathlib import Path

import pytest
from romcore import rom as romkit
from romcore import rom_defs_pack

from tools.mapkit import stock_calibrations

ROOT = Path(__file__).resolve().parents[3]
ROM_DEFS_DIR = ROOT / "defs" / "rom-defs"


def test_stock_calibrations_registry_loads_and_enforces_tdf_a_split():
    reg = stock_calibrations.load_registry()
    assert len(reg.by_layout) == 34
    assert len(reg.tables) >= 125
    assert reg.divergent_tdf_a_layouts == frozenset(
        {"1nd", "1pn5a", "3wj0c", "6wa0b", "ey00e", "jl26b"}
    )

    mirrored = reg.by_id["dbw_target_drive_force_a_mirrored"]
    primary = reg.by_id["dbw_target_drive_force_a_primary_split"]
    validation = reg.by_id["dbw_target_drive_force_a_validation_split"]
    assert set(mirrored.addr) | set(primary.addr) == set(reg.by_layout)
    assert set(mirrored.addr).isdisjoint(reg.divergent_tdf_a_layouts)
    assert set(primary.addr) == reg.divergent_tdf_a_layouts
    assert set(validation.addr) == reg.divergent_tdf_a_layouts
    assert not primary.mirror_addr
    assert not validation.mirror_addr


def test_stock_calibrations_check_all_187_roms_passes():
    layouts, roms, tables, mirrors = stock_calibrations.check_all_roms()
    assert layouts == 34
    assert roms >= 187
    assert tables >= 125
    assert mirrors == 600


def test_stock_calibrations_fail_closed_on_span_overlap():
    img = romkit.load("JK08A")
    reg = stock_calibrations.load_registry()
    fan_addr = reg.by_id["cooling_fan_pwm_coolant_duty"].addr["7mfk"]
    with pytest.raises(stock_calibrations.StockCalibrationError, match="overlaps"):
        stock_calibrations.build_json_tables(
            "JK08A",
            img,
            existing_spans=[(fan_addr, fan_addr + 16, "Synthetic Conflict")],
            lt_ctx=None,
            next_id=lambda addr, name: f"0x{addr:05X}:{name}",
            layout_id="7mfk",
            strict_descriptions=True,
            registry=reg,
        )


@pytest.mark.parametrize(
    ("rom_id", "expect_tdf_mirrored", "expect_mode0_accel", "expect_per_cyl_misfire"),
    [
        ("JK08A", True, False, True),
        ("JK78C", True, False, True),
        ("1ND0A", False, False, True),
        ("1EK7A", True, True, True),
        ("6GG0C", True, True, False),
    ],
)
def test_representative_romdefs_expose_stock_calibrations_and_safe_mirrors(
    rom_id: str,
    expect_tdf_mirrored: bool,
    expect_mode0_accel: bool,
    expect_per_cyl_misfire: bool,
):
    pack = rom_defs_pack.load_resolved_pack(ROM_DEFS_DIR)
    by_name = {tbl["name"]: tbl for tbl in pack[rom_id]["tables"]}

    assert "Cooling Fan PWM Duty - Coolant" in by_name
    assert "Vehicle Speed Limit - Fuel Cut" in by_name
    assert "Vehicle Speed Limit - Fuel Restore" in by_name
    assert "Gear Ratio - 5-Gear Sync Table" in by_name
    assert not by_name["Gear Ratio - 5-Gear Sync Table"].get("mirrors")
    assert "Idle Target RPM - Upper" in by_name
    assert "Injector Latency - 14V Base Offset" in by_name
    assert "Knock Control - Sensor Gain #1" in by_name
    assert "Engine Speed Limit - Fuel Cut Delay" in by_name
    assert "Target Drive Force B" in by_name
    assert by_name["Target Drive Force B"].get("mirrors")

    if expect_tdf_mirrored:
        assert "Target Drive Force A" in by_name
        assert by_name["Target Drive Force A"].get("mirrors")
        assert "Target Drive Force A (Primary)" not in by_name
    else:
        assert "Target Drive Force A" not in by_name
        assert "Target Drive Force A (Primary)" in by_name
        assert "Target Drive Force A (Validation)" in by_name
        assert not by_name["Target Drive Force A (Primary)"].get("mirrors")
        assert not by_name["Target Drive Force A (Validation)"].get("mirrors")
        tdf_p = by_name["Target Drive Force A (Primary)"]
        tdf_v = by_name["Target Drive Force A (Validation)"]
        tdf_b = by_name["Target Drive Force B"]
        assert set(tdf_p["x_axis"].get("mirrors") or ()) == {tdf_v["x_axis"]["address"]}
        assert set(tdf_v["x_axis"].get("mirrors") or ()) == {tdf_p["x_axis"]["address"]}
        assert {tdf_p["x_axis"]["address"], *tdf_p["x_axis"]["mirrors"]} == {
            tdf_b["x_axis"]["address"],
            *tdf_b["x_axis"]["mirrors"],
        }
        assert {tdf_p["y_axis"]["address"], *tdf_p["y_axis"]["mirrors"]} == {
            tdf_b["y_axis"]["address"],
            *tdf_b["y_axis"]["mirrors"],
        }

    if expect_mode0_accel:
        assert "Accelerator Pedal Map - Mode 0 Fast" in by_name
        assert by_name["Accelerator Pedal Map - Mode 0 Fast"].get("mirrors")
    else:
        assert "Accelerator Pedal Map - Normal Fast" in by_name
        assert by_name["Accelerator Pedal Map - Normal Fast"].get("mirrors")

    assert ("Misfire Monitor - Per-Cylinder Count Threshold" in by_name) is expect_per_cyl_misfire
