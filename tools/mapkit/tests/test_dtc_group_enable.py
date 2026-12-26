"""Silicon-policy tests for native OEM group_enable BitwiseSwitch DTC emission."""

from __future__ import annotations

import pytest
from romcore import rom as romkit

from tools.mapkit import calibrator_descriptions, dtc_group_enable

CAT_C2_LAYOUTS = frozenset(
    {
        "1bu4a",
        "1ek7a",
        "1me3b",
        "1mh2a",
        "1my2a",
        "1nk6a",
        "1pn5a",
        "1ww3b",
        "3wj0c",
        "6ga0b",
        "6gc0b",
        "6ge0c",
        "6gg0c",
        "6wa0b",
        "ey00e",
        "jl26b",
    }
)


def test_check_all_roms_passes_across_34_layouts_and_187_roms():
    layouts, roms, total_bits = dtc_group_enable.check_all_roms()
    assert layouts == 34
    assert roms >= 187
    assert total_bits > 10_000


def test_p1217_published_with_warning_and_all_descriptions_hygienic_on_every_layout():
    policy = dtc_group_enable.load_policy()
    titles = dtc_group_enable.load_ecm_dtc_titles()
    for layout_id, lp in sorted(policy.layouts.items()):
        switches = dtc_group_enable.build_dtc_bitwise_switches(
            lp.rom, romkit.load(lp.rom), layout_id=layout_id, policy=policy, titles=titles
        )
        by_addr = {int(sw["address"], 16): sw for sw in switches}
        byte_01 = by_addr[lp.group_enable_start + 0x01]
        p1217_bit = next(b for b in byte_01["bit"] if b["position"] == 0)
        assert p1217_bit["name"].startswith("P1217 - ")
        assert "CAUTION: disables overheat fuel-cut" in p1217_bit["name"]
        assert "WARNING:" in byte_01["description"]
        for sw in switches:
            violations = calibrator_descriptions.find_hygiene_violations(sw["description"])
            assert not violations, f"{layout_id} {sw['name']}: {violations}"


def test_warn_code_mismatch_fails_closed():
    policy = dtc_group_enable.load_policy()
    titles = dtc_group_enable.load_ecm_dtc_titles()
    lp = policy.layouts["7mfk"]
    with pytest.raises(dtc_group_enable.DtcGroupEnableError, match="expected P1217, found P0420"):
        dtc_group_enable._build_byte_switch(
            "JK08A",
            0x01,
            [(0, 0, "P0420")],
            lp=lp,
            pol=policy,
            ecm_titles=titles,
            master_notes_map={},
            excluded_reasons=(),
        )


def test_category_b_untested_and_unlisted_bits_excluded_with_master_guidance():
    pol = dtc_group_enable.load_policy()

    # JK08A (7mfk): P0301..P0306 byte +0x05 excluded; P0300 (group 0x06 bit 7) documents master.
    jk_base = pol.layouts["7mfk"].group_enable_start
    jk08a = dtc_group_enable.build_dtc_bitwise_switches("JK08A", romkit.load("JK08A"))
    by_addr = {int(sw["address"], 16): sw for sw in jk08a}
    assert jk_base + 0x05 not in by_addr
    byte_06 = by_addr[jk_base + 0x06]
    assert "P0301" in byte_06["description"] and "P0306" in byte_06["description"]
    p0420_bit = next(b for b in byte_06["bit"] if b["position"] == 6)
    assert "CAUTION: rear-O2 A/F trim" in p0420_bit["name"]

    # 1EK7A (1ek7a): Cat C2 P0011/P0021 warned; unlisted group 0x26 bit 7 omitted; no phantom
    # +0x64 bit 3/4 master notes (those descriptors exist on 1pn5a, not 1ek7a).
    ek_base = pol.layouts["1ek7a"].group_enable_start
    ek7a = dtc_group_enable.build_dtc_bitwise_switches("1EK7A", romkit.load("1EK7A"))
    ek_by_addr = {int(sw["address"], 16): sw for sw in ek7a}
    byte_37 = ek_by_addr[ek_base + 0x37]
    for pos, code in ((3, "P0011"), (2, "P0021")):
        bit = next(b for b in byte_37["bit"] if b["position"] == pos)
        assert bit["name"].startswith(f"{code} - ")
        assert "VVEL/LTFT shift" in bit["name"]
    assert ek_base + 0x26 not in ek_by_addr
    byte_25 = ek_by_addr[ek_base + 0x25]
    bit_25_7 = next(b for b in byte_25["bit"] if b["position"] == 7)
    assert "unlisted group 0x26 bit 7" in bit_25_7["name"]
    byte_64_ek = ek_by_addr[ek_base + 0x64]
    assert "Master bit" not in byte_64_ek["description"]

    # 1PN5A (1pn5a): group 0x64 bit 4/3 excluded and documented on master bits 6/5.
    pn_base = pol.layouts["1pn5a"].group_enable_start
    pn5a = dtc_group_enable.build_dtc_bitwise_switches("1PN5A", romkit.load("1PN5A"))
    pn_by_addr = {int(sw["address"], 16): sw for sw in pn5a}
    byte_64 = pn_by_addr[pn_base + 0x64]
    positions_64 = {bit["position"] for bit in byte_64["bit"]}
    assert 4 not in positions_64 and 3 not in positions_64
    assert {6, 5} <= positions_64
    assert "group 0x64 bit 4" in byte_64["description"]
    assert "group 0x64 bit 3" in byte_64["description"]

    # 6GG0C (6gg0c): typed extra_excluded_bits hide P0524 (0x55 bit 7/6) and P1421 (0x46 bit 0)
    # and document the exclusions in the shared byte descriptions.
    gg_base = pol.layouts["6gg0c"].group_enable_start
    gg0c = dtc_group_enable.build_dtc_bitwise_switches("6GG0C", romkit.load("6GG0C"))
    gg_by_addr = {int(sw["address"], 16): sw for sw in gg0c}
    byte_55 = gg_by_addr[gg_base + 0x55]
    assert all(bit["position"] not in {7, 6} for bit in byte_55["bit"])
    assert "EXCLUDED (P0524 bit 7)" in byte_55["description"]
    assert "EXCLUDED (P0524 bit 6)" in byte_55["description"]
    byte_46 = gg_by_addr[gg_base + 0x46]
    assert all(bit["position"] != 0 for bit in byte_46["bit"])
    assert "EXCLUDED (P1421 bit 0)" in byte_46["description"]


def test_cat_c2_warning_scoped_strictly_to_16_post_1nd_sh7059_layouts():
    policy = dtc_group_enable.load_policy()
    actual_c2 = {lid for lid, lp in policy.layouts.items() if lp.has_cat_c2_vvel_ltft}
    assert actual_c2 == CAT_C2_LAYOUTS
