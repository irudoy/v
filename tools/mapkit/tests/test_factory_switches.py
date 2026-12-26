"""Tests for 34-layout factory configuration BitwiseSwitch controls and stock invariants."""

from __future__ import annotations

from romcore import rom as romkit

from tools.mapkit import calibrator_descriptions, factory_switches


def test_check_all_roms_passes_across_34_layouts_and_187_roms():
    layouts, roms, controls = factory_switches.check_all_roms()
    assert layouts == 34
    assert roms >= 187
    assert controls == 3


def test_obd_monitor_control_exposes_only_safe_bits_7_2_1():
    reg = factory_switches.load_registry()
    obd = next(c for c in reg.controls if c.slug == "obd_monitor_config")
    positions = {b.position for b in obd.bits}
    assert positions == {7, 2, 1}
    assert positions.isdisjoint({0, 3, 4, 5, 6})
    assert {0, 3, 5, 6} <= obd.locked_bits


def test_multi_byte_option_families_never_emitted_as_standalone_switches():
    reg = factory_switches.load_registry()
    emitted_fields = {c.field for c in reg.controls}
    for forbidden in (
        "vehicle_global_feature_option_flags",
        "drivetrain_vdc_and_etc_option_flags",
        "can_body_and_electrical_option_flags",
        "asl_option_flags",
        "syncrev_option_flags",
    ):
        assert forbidden not in emitted_fields


def test_factory_bitwise_switches_hygienic_and_match_known_stock_profiles():
    reg = factory_switches.load_registry()
    for rom_id, expected_obd, expected_ltft_bit1, expected_dual_knock in (
        ("JK08A", 0x28, 0, 0),
        ("JK00A", 0x28, 0, 1),
        ("1EK7A", 0x2A, 1, 1),
        ("JK78C", 0xAE, 1, 1),
    ):
        img = romkit.load(rom_id)
        switches = factory_switches.build_factory_bitwise_switches(rom_id, img, registry=reg)
        by_name = {sw["name"]: sw for sw in switches}
        assert len(by_name) == 3
        for sw in switches:
            assert not calibrator_descriptions.find_hygiene_violations(sw["description"])
        obd_addr = int(by_name["OBD / Emissions Monitor Configuration"]["address"], 16)
        ltft_addr = int(by_name["Closed-Loop Fueling - LTFT in Open Loop"]["address"], 16)
        kn_addr = int(by_name["Knock Sensor Bank Configuration"]["address"], 16)
        assert img.data[obd_addr] == expected_obd
        assert ((img.data[ltft_addr] >> 1) & 1) == expected_ltft_bit1
        assert ((img.data[kn_addr] >> 3) & 1) == expected_dual_knock
