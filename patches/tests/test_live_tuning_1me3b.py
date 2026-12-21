"""Unit and contract tests for 1ME3B (SH7059, Standalone HCAN1) Live Tuning."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import struct

import pytest

from patches import apply_live_tuning
from patches import live_tuning as lt
from patches import live_tuning_assembly
from patches import live_tuning_compose
from patches import live_tuning_layout as lt_layout
from patches import rom_checksums
from tools.logs import live_tuning_protocol as proto


def _reply(model: lt.LiveTuningModel, frame: bytes) -> tuple[int, int, bytes]:
    resp = model.handle_frame(frame)
    op, status, data, crc_ok = proto.decode_response(resp)
    assert crc_ok
    return op, status, data


def _unlock(model: lt.LiveTuningModel) -> None:
    _, status, _ = _reply(model, proto.build_unlock(model.config.session_key))
    assert status == proto.Status.OK


# ---------------------------------------------------------------------------
# 6. Exact 1ME3B (SH7059, Standalone HCAN1) Layout, Model, Compose & Applier
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def layout_1me3b() -> lt_layout.Layout:
    return lt_layout.load_layout("1ME3B")


@pytest.fixture(scope="module")
def composed_base_1me3b() -> bytes:
    return live_tuning_compose.build_base_composition("1ME3B")


def _make_1me3b_model(
    *,
    mscf_present: bool = True,
    active_map_slot: int = 0,
) -> lt.LiveTuningModel:
    cfg = lt.default_1me3b_config(mscf_present=mscf_present)
    caps = tuple(struct.pack(">2H", 7400 + i * 50, 7500 + i * 50) for i in range(5))
    curves = tuple(
        struct.pack(">16H", *(7000 + i * 50 + j * 10 for j in range(16))) for i in range(5)
    )
    throttle_vals = (7200, 7250, 7300, 7350, 7400)
    model = lt.LiveTuningModel(
        config=cfg,
        rom="1ME3B",
        ms_fuel_cut_caps=caps,
        ms_fuel_cut_curves=curves,
        ms_throttle_values=throttle_vals,
        active_map_slot=active_map_slot,
    )
    model.set_rom_bytes(0x00009170, struct.pack(">H", 0x1A2B))
    model.set_rom_bytes(0x00008965, bytes((0x67,)))
    model.set_rom_bytes(0x000094D4, struct.pack(">H", 0x089A))
    model.set_rom_bytes(0x00008B79, bytes((0x21,)))
    model.set_rom_bytes(0x00008493, bytes((0x32,)))
    model.set_rom_bytes(0x00009492, struct.pack(">H", 0x0333))
    model.set_rom_bytes(0x00009096, struct.pack(">4H", 0x110, 0x220, 0x330, 0x440))
    model.set_rom_bytes(0x0000A344, bytes(range(16)))
    model.set_rom_bytes(0x0013B410, b"\x11\x22\x33\x44")
    model.set_rom_bytes(0x0013B520, b"\x55\x66\x77\x88")
    model.set_rom_bytes(0x0013CF90, b"\x99\xaa\xbb\xcc")
    model.set_rom_bytes(0x0013D090, b"\xdd\xee\xff\x00")
    model.set_rom_bytes(0x0013E190, b"\xa1\xb2\xc3\xd4")
    model.startup_reset()
    return model


def test_1me3b_layout_matches_model_constants_and_budget(
    layout_1me3b: lt_layout.Layout,
):
    assert layout_1me3b.schema_version == 1
    assert layout_1me3b.rom == "1ME3B"
    assert layout_1me3b.byte_order == "big"
    assert layout_1me3b.standalone_can is True
    assert layout_1me3b.can is not None
    assert layout_1me3b.can.base_can_id == 0x6F0
    assert layout_1me3b.can.response_can_id == 0x6FE
    assert layout_1me3b.can.control_can_id == 0x6FF
    assert (layout_1me3b.can.rx_mailbox_index, layout_1me3b.can.rx_mailbox_record_address) == (
        22,
        0x00009820,
    )
    assert (layout_1me3b.can.tx_mailbox_index, layout_1me3b.can.tx_mailbox_record_address) == (
        26,
        0x00009830,
    )
    assert (layout_1me3b.can.mailbox_table_start, layout_1me3b.can.mailbox_record_count) == (
        0x000097CC,
        36,
    )
    assert layout_1me3b.can.hardcoded_diag_ids == (0x7DF, 0x7E8, 0x7E0, 0x7D0)

    assert (layout_1me3b.owned_rom.start, layout_1me3b.owned_rom.end) == (0x00140000, 0x00142800)
    assert (layout_1me3b.reserved_rom.start, layout_1me3b.reserved_rom.end) == (
        0x00142400,
        0x00142800,
    )
    assert (layout_1me3b.configuration.start, layout_1me3b.configuration.size) == (
        lt.ME3B_CONFIG_ADDRESS,
        lt.CONFIG_SIZE,
    )
    assert (layout_1me3b.scalar_table.start, layout_1me3b.scalar_table.size) == (
        lt.ME3B_SCALAR_TABLE_ADDRESS,
        lt.SCALAR_TABLE_SIZE,
    )
    assert (
        layout_1me3b.assembly_unit_by_key["hooks"].span.start,
        layout_1me3b.assembly_unit_by_key["hooks"].span.end,
    ) == (0x00140000, 0x00140500)
    assert (
        layout_1me3b.assembly_unit_by_key["wrappers"].span.start,
        layout_1me3b.assembly_unit_by_key["wrappers"].span.end,
    ) == (0x00140500, 0x00140A00)
    assert (
        layout_1me3b.assembly_unit_by_key["protocol"].span.start,
        layout_1me3b.assembly_unit_by_key["protocol"].span.end,
    ) == (0x00140A00, 0x00142300)

    assert (layout_1me3b.ram.active.start, layout_1me3b.ram.active.end) == (0xFFFF1000, 0xFFFF5180)
    assert (layout_1me3b.ram.future.start, layout_1me3b.ram.future.end) == (0xFFFF5180, 0xFFFF51C0)
    assert layout_1me3b.ram.control_state.start == lt.ME3B_STATE_BASE
    assert layout_1me3b.ram.scalar_shadow.start == lt.ME3B_SCALAR_SHADOW_BASE
    assert layout_1me3b.ram.redirect_table.start == lt.ME3B_REDIRECT_TABLE_BASE
    assert layout_1me3b.ram.redirect_meta.start == lt.ME3B_REDIRECT_META_BASE
    assert layout_1me3b.ram.staging.start == lt.ME3B_STAGING_BASE
    assert (layout_1me3b.ram.pool.start, layout_1me3b.ram.pool.size) == (
        lt.ME3B_POOL_BASE,
        lt.ME3B_POOL_SIZE,
    )
    assert len(layout_1me3b.assembly_units) == 3
    assert len(layout_1me3b.code_regions) == 51
    assert layout_1me3b.code_region_by_key["lt_startup_wrapper"].entry == 0x00140500
    assert layout_1me3b.code_region_by_key["lt_early_ram_init"].entry == 0x00140510
    assert layout_1me3b.code_region_by_key["lt_warm_ram_init"].entry == 0x00140520
    assert layout_1me3b.hook_by_key["early_cold_ram_init"].address == 0x0002E048
    assert layout_1me3b.hook_by_key["early_cold_ram_init"].stock == 0x0002BF9E
    assert layout_1me3b.hook_by_key["early_cold_ram_init"].replacement == 0x00140510
    assert layout_1me3b.hook_by_key["early_warm_ram_init"].address == 0x0002E184
    assert layout_1me3b.hook_by_key["early_warm_ram_init"].stock == 0x0002C0CE
    assert layout_1me3b.hook_by_key["early_warm_ram_init"].replacement == 0x00140520
    assert layout_1me3b.hook_by_key["warm_startup_chain"].address == 0x0002E098
    assert layout_1me3b.hook_by_key["warm_startup_chain"].stock == 0x0003357C
    assert layout_1me3b.hook_by_key["warm_startup_chain"].replacement == 0x00140500
    assert layout_1me3b.hook_by_key["startup_chain"].address == 0x0002E18C
    assert layout_1me3b.hook_by_key["startup_chain"].stock == 0x0013F5C0
    assert layout_1me3b.hook_by_key["startup_chain"].replacement == 0x00140500
    assert "lt_crc16_ccitt" in layout_1me3b.code_region_by_key
    assert len(layout_1me3b.hooks) == 655

    for spec in lt.static_scalars_for_rom("1ME3B"):
        prefix = f"scalar_{spec.scalar_id}_"
        matching = [h for h in layout_1me3b.hooks if h.key.startswith(prefix)]
        assert matching, f"no 1ME3B layout hooks for scalar_id {spec.scalar_id}"
        for hook in matching:
            assert hook.stock == spec.rom_addr
            assert hook.replacement == lt.ME3B_SCALAR_SHADOW_BASE + spec.shadow_off


def test_1me3b_hooks_match_mscf_base_and_layout_fails_closed(
    layout_1me3b: lt_layout.Layout,
    composed_base_1me3b: bytes,
):
    assert hashlib.sha256(composed_base_1me3b).hexdigest() == layout_1me3b.base_composition_sha256
    owned_slice = composed_base_1me3b[layout_1me3b.owned_rom.start : layout_1me3b.owned_rom.end]
    assert owned_slice == bytes([0xFF]) * layout_1me3b.owned_rom.size

    mismatches = []
    for hook in layout_1me3b.hooks:
        actual = struct.unpack_from(">I", composed_base_1me3b, hook.address)[0]
        if actual != hook.stock:
            mismatches.append((hook.key, hex(hook.address), hex(hook.stock), hex(actual)))
    assert mismatches == []

    assert layout_1me3b.can is not None
    bad_cases = (
        replace(layout_1me3b, standalone_can=False),
        replace(layout_1me3b, can=None),
        replace(layout_1me3b, can=replace(layout_1me3b.can, base_can_id=0x6F1)),
        replace(layout_1me3b, can=replace(layout_1me3b.can, rx_mailbox_index=26)),
        replace(
            layout_1me3b,
            can=replace(layout_1me3b.can, rx_mailbox_record_address=0x00009824),
        ),
        # HCAN-II only has 32 physical mailboxes (0..31); records 32..36 alias MB1.
        replace(
            layout_1me3b,
            can=replace(
                layout_1me3b.can,
                rx_mailbox_index=32,
                rx_mailbox_record_address=layout_1me3b.can.mailbox_table_start + 31 * 4,
            ),
        ),
        replace(
            layout_1me3b,
            can=replace(
                layout_1me3b.can,
                tx_mailbox_index=32,
                tx_mailbox_record_address=layout_1me3b.can.mailbox_table_start + 31 * 4,
            ),
        ),
        replace(
            layout_1me3b,
            can=replace(
                layout_1me3b.can,
                rx_mailbox_index=0,
                rx_mailbox_record_address=layout_1me3b.can.mailbox_table_start - 4,
            ),
        ),
        replace(
            layout_1me3b,
            payloads_ready=True,
            expected_composition_sha256=lt_layout.PLACEHOLDER_SHA256,
        ),
    )
    for bad in bad_cases:
        with pytest.raises(ValueError):
            lt_layout.validate_structure(bad)


def test_1me3b_config_scalar_table_and_rom_helpers():
    cfg = lt.default_1me3b_config()
    assert cfg == lt.default_config_for_rom("1ME3B")
    assert lt.require_1me3b_structural_config(cfg) == cfg
    assert lt.require_structural_config_for_rom("1ME3B", cfg) == cfg
    assert cfg.pool_size == 16384
    assert cfg.scalar_count == 7
    assert len(cfg.allowed_windows) == 6

    raw_cfg = lt.encode_config(cfg)
    assert len(raw_cfg) == lt.CONFIG_SIZE
    assert lt.decode_config(raw_cfg) == cfg

    with pytest.raises(ValueError, match="pool_size"):
        lt.require_1me3b_structural_config(replace(cfg, pool_size=3008))
    with pytest.raises(ValueError, match="allowed_windows"):
        lt.require_1me3b_structural_config(replace(cfg, allowed_windows=lt.JK08A_ALLOWED_WINDOWS))
    with pytest.raises(ValueError, match="unsupported Live Tuning ROM"):
        lt.default_config_for_rom("UNKNOWN")

    all_scalars = lt.scalars_for_rom("1ME3B")
    assert len(all_scalars) == 10
    static_scalars = lt.static_scalars_for_rom("1ME3B")
    assert len(static_scalars) == 7
    raw_tbl = lt.encode_scalar_table(static_scalars)
    assert len(raw_tbl) == lt.SCALAR_TABLE_SIZE
    recs = lt.decode_scalar_table(raw_tbl, len(static_scalars))
    assert recs[0] == (0x00009170, 0x00, 2, 2, lt.SCALAR_FLAG_REJECT_ZERO)
    assert recs[1] == (0x00008965, 0x02, 1, 1, lt.SCALAR_FLAG_REJECT_ZERO)
    assert recs[2] == (0x000094D4, 0x04, 2, 2, lt.SCALAR_FLAG_REJECT_ZERO)
    assert recs[3] == (0x00008B79, 0x06, 1, 1, 0)
    assert recs[4] == (0x00008493, 0x07, 1, 1, 0)
    assert recs[5] == (0x00009492, 0x08, 2, 2, 0)
    assert recs[6] == (0x00009096, 0x0A, 8, 2, 0)


def test_1me3b_model_16k_pool_6_windows_and_10_scalars():
    model = _make_1me3b_model(mscf_present=True, active_map_slot=2)

    _, st0, d0 = _reply(model, proto.build_hello(0))
    assert st0 == proto.Status.OK
    p0 = proto.parse_hello_page0(d0)
    assert (p0.protocol_version, p0.pool_size, p0.locked, p0.active_count) == (
        1,
        16384,
        True,
        0,
    )

    _, st1, d1 = _reply(model, proto.build_hello(1))
    assert st1 == proto.Status.OK
    assert proto.parse_hello_page1(d1).build_fingerprint == lt.ME3B_DEFAULT_BUILD_FINGERPRINT

    _, st2, d2 = _reply(model, proto.build_hello(2))
    assert st2 == proto.Status.OK
    p2 = proto.parse_hello_page2(d2)
    assert (p2.max_slots, p2.scalar_count, p2.mscf_present, p2.dual_maf, p2.axis_mono_check) == (
        16,
        7,
        True,
        True,
        True,
    )

    _unlock(model)

    # All 6 1ME3B calibration windows succeed, including high offsets inside the 16 KiB pool.
    samples = (
        (0, 0x0000A344, 0x0000, 16, bytes(range(16))),
        (1, 0x0013B410, 0x0100, 4, b"\x11\x22\x33\x44"),
        (2, 0x0013B520, 0x1000, 4, b"\x55\x66\x77\x88"),
        (3, 0x0013CF90, 0x2000, 4, b"\x99\xaa\xbb\xcc"),
        (4, 0x0013D090, 0x3000, 4, b"\xdd\xee\xff\x00"),
        (5, 0x0013E190, 0x3C00, 4, b"\xa1\xb2\xc3\xd4"),
    )
    for slot, rom_addr, pool_off, length, expected in samples:
        assert (
            _reply(model, proto.build_map_prep(slot, rom_addr, proto.MAP_FLAG_COPY_FLASH))[1]
            == proto.Status.OK
        )
        assert _reply(model, proto.build_map_commit(slot, pool_off, length))[1] == proto.Status.OK
        assert model.pool[pool_off : pool_off + length] == expected
        assert model.lookup_redirect(rom_addr) == lt.ME3B_POOL_BASE + pool_off

    # Out-of-window range (e.g. code between MS copies) is rejected.
    assert (
        _reply(model, proto.build_map_prep(6, 0x0013C660, proto.MAP_FLAG_COPY_FLASH))[1]
        == proto.Status.OK
    )
    assert _reply(model, proto.build_map_commit(6, 0x3D00, 4))[1] == proto.Status.ERR_BOUNDS

    # Zero-divisor guards on direct scalars 0, 1, 2.
    assert _reply(model, proto.build_scalar_set(0, 0, 0, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(1, 0, 0, width=1))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(2, 0, 0, width=2))[1] == proto.Status.ERR_ARG

    # Scalar 7 (fuel-cut caps, 4 B at +0x00): sub_off in {0, 2}; reject sub_off=4.
    assert _reply(model, proto.build_scalar_set(7, 4, 0x1111, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(7, 2, 0x1D4C, width=2, seq=3))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[2:4] == b"\x1d\x4c"

    # Scalar 8 (throttle cut, 2 B at +0x28): sub_off==0, rejects sub_off=8, no secondary mirror.
    assert _reply(model, proto.build_scalar_set(8, 8, 0x1C20, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(8, 0, 0x1C20, width=2, seq=4))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[40:42] == b"\x1c\x20"
    assert bytes(model.throttle_runtime_mirror) == b"\x00\x00"

    # Scalar 9 (fuel-cut curves, 32 B at +0x04): sub_off in 0..30 step 2; reject odd/out-of-range.
    assert _reply(model, proto.build_scalar_set(9, 1, 0x1B58, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(9, 32, 0x1B58, width=2))[1] == proto.Status.ERR_ARG
    assert (
        _reply(model, proto.build_scalar_set(9, 30, 0x1E00, width=2, seq=5))[1] == proto.Status.OK
    )
    assert model.ms_limiter_shadow[34:36] == b"\x1e\x00"

    # Isolated reverts restore only the targeted limiter.
    assert _reply(model, proto.build_scalar_revert(7))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[0:4] == model.ms_fuel_cut_caps[2]
    assert model.ms_limiter_shadow[34:36] == b"\x1e\x00"
    assert model.ms_limiter_shadow[40:42] == b"\x1c\x20"

    assert _reply(model, proto.build_scalar_revert(9))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[4:36] == model.ms_fuel_cut_curves[2]
    assert model.ms_limiter_shadow[40:42] == b"\x1c\x20"

    # Slot clamp >= 5 -> slot 0 on scalar_id 8 revert.
    model.active_map_slot = 7
    assert _reply(model, proto.build_scalar_revert(8))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[40:42] == struct.pack(">H", model.ms_throttle_values[0])
    assert bytes(model.throttle_runtime_mirror) == b"\x00\x00"

    # Region 2 read returns caps, curves, and throttle offsets cleanly.
    _, r2_st, r2_d = _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 40, 2))
    assert r2_st == proto.Status.OK
    assert r2_d[:2] == struct.pack(">H", model.ms_throttle_values[0])

    # Without MSCF, scalar_id 7, 8, 9 and Region 2 return ERR_UNAVAILABLE.
    no_mscf = _make_1me3b_model(mscf_present=False)
    _unlock(no_mscf)
    assert (
        _reply(no_mscf, proto.build_scalar_set(7, 0, 7400, width=2))[1]
        == proto.Status.ERR_UNAVAILABLE
    )
    assert (
        _reply(no_mscf, proto.build_scalar_set(8, 0, 7200, width=2))[1]
        == proto.Status.ERR_UNAVAILABLE
    )
    assert (
        _reply(no_mscf, proto.build_scalar_set(9, 0, 7000, width=2))[1]
        == proto.Status.ERR_UNAVAILABLE
    )
    assert _reply(no_mscf, proto.build_scalar_revert(9))[1] == proto.Status.ERR_UNAVAILABLE
    assert (
        _reply(no_mscf, proto.build_read(proto.READ_REGION_MS_LIMITERS, 0, 4))[1]
        == proto.Status.ERR_UNAVAILABLE
    )


def test_1me3b_model_16k_pool_bounds_limiter_edge_cases_and_reverts():
    model = _make_1me3b_model(mscf_present=True, active_map_slot=2)
    _unlock(model)

    # 16 KiB pool upper bounds for LT_WRITE_SMALL.
    assert (
        _reply(model, proto.build_write_small(0x3FFE, 0xCAFE, width=2, seq=1))[1] == proto.Status.OK
    )
    assert model.pool[0x3FFE:0x4000] == b"\xca\xfe"
    assert (
        _reply(model, proto.build_write_small(0x3FFF, 0x5A, width=1, seq=2))[1] == proto.Status.OK
    )
    assert model.pool[0x3FFF] == 0x5A
    assert (
        _reply(model, proto.build_write_small(0x3FFF, 0x1234, width=2))[1] == proto.Status.ERR_ARG
    )
    assert (
        _reply(model, proto.build_write_small(0x4000, 0x01, width=1))[1] == proto.Status.ERR_BOUNDS
    )
    assert (
        _reply(model, proto.build_write_small(0x4000, 0x0102, width=2))[1]
        == proto.Status.ERR_BOUNDS
    )
    assert (
        _reply(model, proto.build_write_small(0x7FFE, 0x01, width=1))[1] == proto.Status.ERR_BOUNDS
    )
    assert (
        _reply(model, proto.build_write_small(0x7FFE, 0x0102, width=2))[1]
        == proto.Status.ERR_BOUNDS
    )

    # 16 KiB pool upper bounds for LT_READ(region=0).
    _, st_r0_ok, d_r0_ok = _reply(model, proto.build_read(proto.READ_REGION_POOL, 0x3FFE, 2))
    assert st_r0_ok == proto.Status.OK and d_r0_ok == b"\xca\x5a\x00\x00"
    assert (
        _reply(model, proto.build_read(proto.READ_REGION_POOL, 0x3FFE, 3))[1]
        == proto.Status.ERR_BOUNDS
    )

    # 16 KiB pool upper bounds for LT_MAP_COMMIT (1024 B max slot at 0x3C00 vs 0x3C04).
    model.set_rom_bytes(0x0000A400, bytes((i & 0xFF) for i in range(1024)))
    assert (
        _reply(model, proto.build_map_prep(0, 0x0000A400, proto.MAP_FLAG_COPY_FLASH))[1]
        == proto.Status.OK
    )
    assert _reply(model, proto.build_map_commit(0, 0x3C04, 1024))[1] == proto.Status.ERR_BOUNDS
    assert (
        _reply(model, proto.build_map_prep(0, 0x0000A400, proto.MAP_FLAG_COPY_FLASH))[1]
        == proto.Status.OK
    )
    assert _reply(model, proto.build_map_commit(0, 0x3C00, 1024))[1] == proto.Status.OK
    assert model.lookup_redirect(0x0000A400) == lt.ME3B_POOL_BASE + 0x3C00

    # LT_SCALAR_SET rejects width=1 (w2=0) and odd sub_off=1 on scalars 7 and 9.
    assert _reply(model, proto.build_scalar_set(7, 0, 0x55, width=1))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(7, 1, 0x1234, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(9, 0, 0x55, width=1))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(9, 1, 0x1234, width=2))[1] == proto.Status.ERR_ARG

    # LT_SCALAR_REVERT(7) and LT_SCALAR_REVERT(9) clamp active_map_slot >= 5 to slot 0.
    assert _reply(model, proto.build_scalar_set(7, 0, 0x1111, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(9, 0, 0x2222, width=2))[1] == proto.Status.OK
    model.active_map_slot = 5
    assert _reply(model, proto.build_scalar_revert(7))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[0:4] == model.ms_fuel_cut_caps[0]
    assert model.ms_limiter_shadow[4:6] == b"\x22\x22"
    model.active_map_slot = 9
    assert _reply(model, proto.build_scalar_revert(9))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[4:36] == model.ms_fuel_cut_curves[0]

    # LT_SCALAR_REVERT(0xFF) restores direct scalars 0..6 and all 1ME3B MSCF limiters, stays unlocked.
    model.active_map_slot = 3
    assert _reply(model, proto.build_scalar_set(0, 0, 0x5555, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(1, 0, 0x88, width=1))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(6, 6, 0x0999, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(7, 2, 0x3333, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(8, 0, 0x4444, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(9, 30, 0x6666, width=2))[1] == proto.Status.OK

    prev_commits = model.limiter_commit_calls
    assert _reply(model, proto.build_scalar_revert(proto.SCALAR_REVERT_ALL))[1] == proto.Status.OK
    assert model.locked is False
    assert model.limiter_commit_calls == prev_commits + 1
    assert struct.unpack_from(">H", model.scalar_shadow, 0x00)[0] == 0x1A2B
    assert model.scalar_shadow[0x02] == 0x67
    assert struct.unpack_from(">H", model.scalar_shadow, 0x0A + 6)[0] == 0x0440
    assert model.ms_limiter_shadow[0:4] == model.ms_fuel_cut_caps[3]
    assert model.ms_limiter_shadow[4:36] == model.ms_fuel_cut_curves[3]
    assert model.ms_limiter_shadow[40:42] == struct.pack(">H", model.ms_throttle_values[3])
    assert model.lookup_redirect(0x0000A400) == lt.ME3B_POOL_BASE + 0x3C00

    # LT_READ(region=2) bounds (44 B MSCF limiter shadow) and LT_READ(region=3) bounds (192 B).
    _, st_r2_ok, d_r2_ok = _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 42, 2))
    assert st_r2_ok == proto.Status.OK and d_r2_ok == b"\x00\x00\x00\x00"
    assert (
        _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 42, 3))[1]
        == proto.Status.ERR_BOUNDS
    )
    assert (
        _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 44, 1))[1]
        == proto.Status.ERR_BOUNDS
    )

    _, st_r3_meta0, d_r3_meta0 = _reply(
        model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 128, 4)
    )
    assert st_r3_meta0 == proto.Status.OK
    assert proto.parse_redirect_meta(d_r3_meta0) == (1024, proto.MAP_FLAG_COPY_FLASH, 1)
    _, st_r3_last, d_r3_last = _reply(
        model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 188, 4)
    )
    assert st_r3_last == proto.Status.OK and proto.parse_redirect_meta(d_r3_last) == (0, 0, 0)
    assert (
        _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 190, 4))[1]
        == proto.Status.ERR_BOUNDS
    )
    assert (
        _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 192, 1))[1]
        == proto.Status.ERR_BOUNDS
    )

    # LT_REVERT_ALL on 1ME3B clears redirects, restores scalars + MSCF limiters, and relocks.
    assert _reply(model, proto.build_scalar_set(0, 0, 0x7777, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(7, 0, 0x8888, width=2))[1] == proto.Status.OK
    prev_commits = model.limiter_commit_calls
    assert _reply(model, proto.build_revert_all())[1] == proto.Status.OK
    assert model.locked is True
    assert model.scan_limit == 0
    assert model.active_count == 0
    assert model.lookup_redirect(0x0000A400) == 0x0000A400
    assert model.limiter_commit_calls == prev_commits + 1
    assert struct.unpack_from(">H", model.scalar_shadow, 0x00)[0] == 0x1A2B
    assert model.ms_limiter_shadow[0:4] == model.ms_fuel_cut_caps[3]


def test_1me3b_compose_apply_can_collision_and_mailbox_guards(
    layout_1me3b: lt_layout.Layout,
    composed_base_1me3b: bytes,
):
    composed = live_tuning_compose.compose(layout=layout_1me3b)
    assert composed.sha256 == layout_1me3b.expected_composition_sha256
    assert composed.response_can_id == 0x6FE
    assert composed.hook_count == 655
    assert composed.code_entry_count == 51
    assert (
        composed.data[layout_1me3b.reserved_rom.start : layout_1me3b.reserved_rom.end]
        == bytes([0xFF]) * layout_1me3b.reserved_rom.size
    )
    assert composed.data[
        layout_1me3b.configuration.start : layout_1me3b.configuration.end
    ] == lt.encode_config(lt.default_1me3b_config())
    assert composed.data[
        layout_1me3b.scalar_table.start : layout_1me3b.scalar_table.end
    ] == lt.encode_scalar_table(lt.static_scalars_for_rom("1ME3B"))

    # Tampered scalar_table blobs must fail closed on 1ME3B.
    base_tbl = bytearray(lt.encode_scalar_table(lt.static_scalars_for_rom("1ME3B")))
    cleared_flag = bytearray(base_tbl)
    cleared_flag[7] = 0
    shifted_off = bytearray(base_tbl)
    shifted_off[4] = 0x20
    changed_rom = bytearray(base_tbl)
    struct.pack_into(">I", changed_rom, 0, 0x00009172)
    for bad_tbl in (bytes(cleared_flag), bytes(shifted_off), bytes(changed_rom)):
        with pytest.raises(ValueError, match="pinned ROM direct-scalar contract"):
            live_tuning_compose.compose(
                base=composed_base_1me3b, layout=layout_1me3b, scalar_table=bad_tbl
            )

    assert layout_1me3b.can is not None
    # Reject collisions on BOTH response (0x6FE) and control (0x6FF) in stock HCAN1 table.
    for colliding_id in (0x6FE, 0x6FF):
        colliding = bytearray(composed_base_1me3b)
        mb1 = layout_1me3b.can.mailbox_table_start
        colliding[mb1 : mb1 + 4] = bytes((0x03, 0x08)) + struct.pack(">H", colliding_id << 5)
        with pytest.raises(ValueError, match="conflicts with stock HCAN1 mailbox"):
            live_tuning_compose.compose(base=bytes(colliding), layout=layout_1me3b)

    # Reject base_can_id whose response or control ID hits an existing stock 1ME3B ID (0x6E2).
    for bad_base in (0x6D4, 0x6D3):
        bad_layout = replace(
            layout_1me3b,
            can=replace(layout_1me3b.can, base_can_id=bad_base),
        )
        with pytest.raises(ValueError, match="conflicts with stock HCAN1 mailbox"):
            live_tuning_compose.compose(base=composed_base_1me3b, layout=bad_layout)

    # Non-colliding base_can_id mismatch with wrappers CTRL0 literals must fail closed.
    mismatched_can_layout = replace(
        layout_1me3b,
        can=replace(layout_1me3b.can, base_can_id=0x6E0),
    )
    with pytest.raises(ValueError, match="lt_init_ctrl0_rx"):
        live_tuning_assembly.validate_assembly_sources(mismatched_can_layout)
    with pytest.raises(ValueError, match="lt_init_ctrl0_rx"):
        live_tuning_compose.compose(base=composed_base_1me3b, layout=mismatched_can_layout)

    # Reject active/non-inactive MB22 or MB26 ROM records.
    for mb_addr in (
        layout_1me3b.can.rx_mailbox_record_address,
        layout_1me3b.can.tx_mailbox_record_address,
    ):
        dirty_mb = bytearray(composed_base_1me3b)
        dirty_mb[mb_addr : mb_addr + 4] = bytes((0x01, 0x08)) + struct.pack(">H", 0x650 << 5)
        with pytest.raises(ValueError, match="is not inactive"):
            live_tuning_compose.compose(base=bytes(dirty_mb), layout=layout_1me3b)

    # 2-layer MSCF -> LT apply with 1ME3B checksum closure.
    cs_layout = rom_checksums.layout_for_rom("1ME3B")
    source_rom = rom_checksums.recalculate(composed_base_1me3b, cs_layout)
    result = apply_live_tuning.patch_image(source_rom, layout=layout_1me3b)
    assert result.response_can_id == 0x6FE
    assert result.hook_count == 655
    assert result.code_entry_count == 51
    assert result.final_changed_bytes <= result.permitted_write_bytes
    rom_checksums.require_valid(result.data, cs_layout, "1ME3B live tuning patched")

    # Fail closed in apply_live_tuning if MB22 is non-inactive or an MSCF hook differs.
    bad_mb_src = bytearray(composed_base_1me3b)
    mb22 = layout_1me3b.can.rx_mailbox_record_address
    bad_mb_src[mb22 : mb22 + 4] = bytes((0x01, 0x08)) + struct.pack(">H", 0x650 << 5)
    bad_mb_rom = rom_checksums.recalculate(bad_mb_src, cs_layout)
    with pytest.raises(apply_live_tuning.PatchError, match="mailbox 22 ROM record"):
        apply_live_tuning.patch_image(bad_mb_rom, layout=layout_1me3b)

    bad_ms_src = bytearray(composed_base_1me3b)
    bad_ms_src[0x0002E18C:0x0002E190] = struct.pack(">I", 0x0003357C)
    bad_ms_rom = rom_checksums.recalculate(bad_ms_src, cs_layout)
    with pytest.raises(apply_live_tuning.PatchError, match="Map Switching hook"):
        apply_live_tuning.patch_image(bad_ms_rom, layout=layout_1me3b)
