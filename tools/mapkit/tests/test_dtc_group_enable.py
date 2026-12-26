"""Silicon-policy tests for native OEM group_enable BitwiseSwitch DTC emission."""

from __future__ import annotations

from romcore import rom as romkit

from tools.mapkit import dtc_group_enable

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


def test_p1217_hard_blocked_and_documented_on_every_layout():
    policy = dtc_group_enable.load_policy()
    titles = dtc_group_enable.load_ecm_dtc_titles()
    for layout_id, lp in sorted(policy.layouts.items()):
        switches = dtc_group_enable.build_dtc_bitwise_switches(
            lp.rom, romkit.load(lp.rom), layout_id=layout_id, policy=policy, titles=titles
        )
        all_bit_names = [bit["name"] for sw in switches for bit in sw["bit"]]
        assert not any("P1217" in name for name in all_bit_names), f"{layout_id}: leaked P1217"
        by_addr = {int(sw["address"], 16): sw for sw in switches}
        byte_01 = by_addr.get(lp.group_enable_start + 0x01)
        if byte_01 is not None:
            assert "P1217" in byte_01["description"]
            assert all(bit["position"] != 0 for bit in byte_01["bit"])


def test_category_b_untested_and_unlisted_bits_excluded_with_master_guidance():
    pol = dtc_group_enable.load_policy()

    # JK08A (7mfk): P0301..P0306 byte +0x05 excluded; P0300 (+0x06.7) documents master role.
    jk_base = pol.layouts["7mfk"].group_enable_start
    jk08a = dtc_group_enable.build_dtc_bitwise_switches("JK08A", romkit.load("JK08A"))
    by_addr = {int(sw["address"], 16): sw for sw in jk08a}
    assert jk_base + 0x05 not in by_addr
    byte_06 = by_addr[jk_base + 0x06]
    assert "P0301" in byte_06["description"] and "P0306" in byte_06["description"]
    p0420_bit = next(b for b in byte_06["bit"] if b["position"] == 6)
    assert "CAUTION: rear-O2 A/F trim" in p0420_bit["name"]

    # 1EK7A (1ek7a): Cat C2 P0011/P0021 warned; unlisted +0x26.bit7 omitted; +0x25.bit7 warned.
    ek_base = pol.layouts["1ek7a"].group_enable_start
    ek7a = dtc_group_enable.build_dtc_bitwise_switches("1EK7A", romkit.load("1EK7A"))
    ek_by_addr = {int(sw["address"], 16): sw for sw in ek7a}
    byte_37 = ek_by_addr[ek_base + 0x37]
    for pos, code in ((3, "P0011"), (2, "P0021")):
        bit = next(b for b in byte_37["bit"] if b["position"] == pos)
        assert bit["name"].startswith(f"{code} - ")
        assert "VVEL/LTFT shift" in bit["name"]
    byte_26 = ek_by_addr.get(ek_base + 0x26)
    if byte_26 is not None:
        assert all(bit["position"] not in {7, 4} for bit in byte_26["bit"])
    byte_25 = ek_by_addr[ek_base + 0x25]
    bit_25_7 = next(b for b in byte_25["bit"] if b["position"] == 7)
    assert "unlisted +0x26.bit7" in bit_25_7["name"]

    # 1PN5A (1pn5a): +0x64.4/3 excluded even though canonical RUS stock=0 (USDM siblings stock=1).
    pn_base = pol.layouts["1pn5a"].group_enable_start
    pn5a = dtc_group_enable.build_dtc_bitwise_switches("1PN5A", romkit.load("1PN5A"))
    pn_by_addr = {int(sw["address"], 16): sw for sw in pn5a}
    byte_64 = pn_by_addr[pn_base + 0x64]
    positions_64 = {bit["position"] for bit in byte_64["bit"]}
    assert 4 not in positions_64 and 3 not in positions_64
    assert {6, 5} <= positions_64

    # 6GG0C (6gg0c): deleted 2018 oil pressure +0x55.7/6 and untested +0x46.0 excluded.
    gg_base = pol.layouts["6gg0c"].group_enable_start
    gg0c = dtc_group_enable.build_dtc_bitwise_switches("6GG0C", romkit.load("6GG0C"))
    gg_by_addr = {int(sw["address"], 16): sw for sw in gg0c}
    byte_55 = gg_by_addr.get(gg_base + 0x55)
    if byte_55 is not None:
        assert all(bit["position"] not in {7, 6} for bit in byte_55["bit"])
    byte_46 = gg_by_addr.get(gg_base + 0x46)
    if byte_46 is not None:
        assert all(bit["position"] != 0 for bit in byte_46["bit"])


def test_cat_c2_warning_scoped_strictly_to_16_post_1nd_sh7059_layouts():
    policy = dtc_group_enable.load_policy()
    actual_c2 = {lid for lid, lp in policy.layouts.items() if lp.has_cat_c2_vvel_ltft}
    assert actual_c2 == CAT_C2_LAYOUTS
