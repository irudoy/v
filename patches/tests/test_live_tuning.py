"""Unit and contract tests for JK08A Live Tuning layout, protocol, and reference model."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import struct
from types import SimpleNamespace

import pytest

from patches import apply_live_tuning
from patches import build_rom
from patches import can_telemetry
from patches import can_telemetry_compose
from patches import extract_calibration
from patches import jk08a_checksums
from patches import jk08a_runtime_reservations as reservations
from patches import live_tuning as lt
from patches import live_tuning_assembly
from patches import live_tuning_compose
from patches import live_tuning_layout as lt_layout
from patches import preflash
from patches import rom_checksums
from patches import rotational_idle_compose
from patches import runtime_endpoints
from patches import runtime_targets
from tools.logs import live_tuning_protocol as proto
from tools.logs.can_telemetry_schema import crc16_ccitt_false


@pytest.fixture(scope="module")
def layout() -> lt_layout.Layout:
    return lt_layout.load_layout()


@pytest.fixture(scope="module")
def composed_base4() -> bytes:
    return rotational_idle_compose.compose(
        base=can_telemetry_compose.compose().data
    ).data


def _reply(model: lt.LiveTuningModel, frame: bytes) -> tuple[int, int, bytes]:
    resp = model.handle_frame(frame)
    op, status, data, crc_ok = proto.decode_response(resp)
    assert crc_ok
    return op, status, data


def _make_model(*, mscf_present: bool = True, active_map_slot: int = 0) -> lt.LiveTuningModel:
    cfg = lt.default_jk08a_config(mscf_present=mscf_present)
    fuel_cut_tables = tuple(
        struct.pack(">4H", 7000 + i * 100, 7100 + i * 100, 7200 + i * 100, 7300 + i * 100)
        for i in range(5)
    )
    throttle_vals = (6800, 6900, 7000, 7100, 7200)
    model = lt.LiveTuningModel(
        config=cfg,
        ms_fuel_cut_tables=fuel_cut_tables,
        ms_fuel_cut_stock_tail=b"\xAA\xBB\xCC\xDD",
        ms_throttle_stock_cluster=bytes(range(0x10, 0x10 + 28)),
        ms_throttle_values=throttle_vals,
        active_map_slot=active_map_slot,
    )
    # Seed Flash values for all 7 direct scalars and a few sample calibration spans.
    model.set_rom_bytes(0x00009284, struct.pack(">H", 0x1234))
    model.set_rom_bytes(0x00008A27, bytes((0x56,)))
    model.set_rom_bytes(0x00009534, struct.pack(">H", 0x0789))
    model.set_rom_bytes(0x00008C9E, bytes((0x33,)))
    model.set_rom_bytes(0x000084F6, bytes((0x44,)))
    model.set_rom_bytes(0x000094E8, struct.pack(">H", 0x0222))
    model.set_rom_bytes(0x000091DA, struct.pack(">4H", 0x100, 0x200, 0x300, 0x400))
    model.set_rom_bytes(0x0000A000, bytes(range(16)))
    model.set_rom_bytes(0x0000A100, bytes((10, 20, 30, 40)))
    model.set_rom_bytes(0x0000A200, struct.pack(">4H", 100, 200, 300, 400))
    model.set_rom_bytes(0x000D2410, b"\x11\x22\x33\x44")
    model.set_rom_bytes(0x000D2520, b"\x55\x66\x77\x88")
    model.set_rom_bytes(0x000D3F90, b"\x99\xAA\xBB\xCC")
    model.set_rom_bytes(0x000D4090, b"\xDD\xEE\xFF\x00")
    model.startup_reset()
    return model


def _unlock(model: lt.LiveTuningModel) -> None:
    _, status, _ = _reply(model, proto.build_unlock(model.config.session_key))
    assert status == proto.Status.OK


# ---------------------------------------------------------------------------
# 1. Canonical JK08A Layout & Composed 4-Layer ROM Hook Verification
# ---------------------------------------------------------------------------


def test_layout_matches_model_constants_and_budget(layout: lt_layout.Layout):
    assert layout.schema_version == 1
    assert layout.rom == "JK08A"
    assert layout.byte_order == "big"
    assert layout.payloads_ready is True
    assert (layout.free_rom.start, layout.free_rom.end) == (0x000DA000, 0x000E1C2A)
    assert (layout.owned_rom.start, layout.owned_rom.end) == (0x000DA000, 0x000DC400)
    assert (layout.reserved_rom.start, layout.reserved_rom.end) == (0x000DC000, 0x000DC400)
    assert lt.JK08A_CONFIG_ADDR == 0x000DBF00
    assert lt.JK08A_SCALAR_TABLE_ADDR == 0x000DBF80
    assert (layout.configuration.start, layout.configuration.size) == (
        lt.JK08A_CONFIG_ADDR,
        lt.CONFIG_SIZE,
    )
    assert (layout.scalar_table.start, layout.scalar_table.size) == (
        lt.JK08A_SCALAR_TABLE_ADDR,
        lt.SCALAR_TABLE_SIZE,
    )
    assert (layout.assembly_unit_by_key["hooks"].span.start, layout.assembly_unit_by_key["hooks"].span.end) == (
        0x000DA000,
        0x000DA300,
    )
    assert (layout.assembly_unit_by_key["wrappers"].span.start, layout.assembly_unit_by_key["wrappers"].span.end) == (
        0x000DA300,
        0x000DA600,
    )
    assert (layout.assembly_unit_by_key["protocol"].span.start, layout.assembly_unit_by_key["protocol"].span.end) == (
        0x000DA600,
        0x000DBF00,
    )
    assert layout.code_region_by_key["lt_startup_wrapper"].entry == 0x000DA300
    assert layout.code_region_by_key["lt_main_wrapper"].entry == 0x000DA380
    assert layout.code_region_by_key["lt_sle1_isr"].entry == 0x000DA4C0
    assert layout.code_region_by_key["lt_mb26_submit"].entry == 0x000DA580
    assert layout.code_region_by_key["lt_control_dispatch"].entry == 0x000DA600
    assert layout.hook_by_key["startup_chain"].replacement == 0x000DA300
    assert layout.hook_by_key["main_loop_transport"].replacement == 0x000DA380
    assert layout.hook_by_key["hcan1_sle1_vector"].replacement == 0x000DA4C0
    assert (layout.ram.active.start, layout.ram.active.end) == (0xFFFF6280, 0xFFFF6FC0)
    assert (layout.ram.future.start, layout.ram.future.end) == (0xFFFF6FC0, 0xFFFF7000)
    assert layout.ram.control_state.start == lt.JK08A_STATE_BASE
    assert layout.ram.scalar_shadow.start == lt.JK08A_SCALAR_SHADOW_BASE
    assert layout.ram.redirect_table.start == lt.JK08A_REDIRECT_TABLE_BASE
    assert layout.ram.redirect_meta.start == lt.JK08A_REDIRECT_META_BASE
    assert layout.ram.staging.start == lt.JK08A_STAGING_BASE
    assert (layout.ram.pool.start, layout.ram.pool.size) == (
        lt.JK08A_POOL_BASE,
        lt.JK08A_POOL_SIZE,
    )
    assert len(layout.assembly_units) == 3
    assert len(layout.code_regions) == 27
    assert len(layout.hooks) == 70


def test_every_hook_stock_word_matches_composed_4layer_jk08a_rom(
    layout: lt_layout.Layout,
    composed_base4: bytes,
):
    assert hashlib.sha256(composed_base4).hexdigest() == layout.base_composition_sha256
    # Owned ROM range must be completely erased (0xFF) in the 4-layer base image.
    owned_slice = composed_base4[layout.owned_rom.start : layout.owned_rom.end]
    assert owned_slice == bytes([0xFF]) * layout.owned_rom.size

    mismatches = []
    for hook in layout.hooks:
        actual = struct.unpack_from(">I", composed_base4, hook.address)[0]
        if actual != hook.stock:
            mismatches.append((hook.key, hex(hook.address), hex(hook.stock), hex(actual)))
    assert mismatches == []


def test_scalar_hooks_match_direct_scalar_descriptors(layout: lt_layout.Layout):
    for spec in lt.JK08A_DIRECT_SCALARS[: lt.JK08A_STATIC_SCALAR_COUNT]:
        prefix = f"scalar_{spec.scalar_id}_"
        matching = [h for h in layout.hooks if h.key.startswith(prefix)]
        assert matching, f"no layout hooks for scalar_id {spec.scalar_id}"
        for hook in matching:
            assert hook.stock == spec.rom_addr
            assert hook.replacement == lt.JK08A_SCALAR_SHADOW_BASE + spec.shadow_off


def test_layout_validation_fails_closed(layout: lt_layout.Layout):
    scalar_hook_idx = next(
        idx for idx, hook in enumerate(layout.hooks) if hook.key == "scalar_0_3b9a8"
    )
    scalar_hook = layout.hooks[scalar_hook_idx]

    def _with_hook(idx: int, new_hook):
        hooks = list(layout.hooks)
        hooks[idx] = new_hook
        return replace(layout, hooks=tuple(hooks))

    # ABI-only layout remains structurally valid when payloads_ready=False.
    lt_layout.validate_structure(replace(layout, payloads_ready=False))

    bad_cases = (
        replace(layout, expected_composition_sha256=lt_layout.PLACEHOLDER_SHA256),
        replace(
            layout,
            assembly_units=(
                replace(
                    layout.assembly_units[0],
                    expected_sha256=lt_layout.PLACEHOLDER_SHA256,
                ),
            )
            + layout.assembly_units[1:],
        ),
        replace(
            layout,
            assembly_units=(
                replace(layout.assembly_units[0], instruction_count=0),
            )
            + layout.assembly_units[1:],
        ),
        replace(
            layout,
            payloads_ready=False,
            assembly_units=(
                replace(layout.assembly_units[0], instruction_count=-1),
            )
            + layout.assembly_units[1:],
        ),
        replace(
            layout,
            reserved_rom=replace(layout.reserved_rom, start=layout.reserved_rom.start - 4),
        ),
        replace(
            layout,
            ram=replace(
                layout.ram,
                future=replace(layout.ram.future, end=layout.ram.future.end - 4),
            ),
        ),
        _with_hook(0, replace(layout.hooks[0], replacement=0x000DA002)),
        _with_hook(1, replace(layout.hooks[1], address=layout.hooks[0].address)),
        # stock == replacement must fail closed.
        _with_hook(0, replace(layout.hooks[0], stock=layout.hooks[0].replacement)),
        # Mismatched (stock, replacement) scalar pair (scalar 0 ROM addr -> scalar 1 shadow).
        _with_hook(scalar_hook_idx, replace(scalar_hook, replacement=0xFFFF62C2)),
        # Mismatched stock address pointing at valid scalar shadow.
        _with_hook(scalar_hook_idx, replace(scalar_hook, stock=0x00009998)),
        # Odd unallocated offset inside scalar_shadow.
        _with_hook(scalar_hook_idx, replace(scalar_hook, replacement=0xFFFF62C1)),
        # Reserved unused offset inside scalar_shadow.
        _with_hook(scalar_hook_idx, replace(scalar_hook, replacement=0xFFFF62D4)),
    )
    for bad in bad_cases:
        with pytest.raises(ValueError):
            lt_layout.validate_structure(bad)


def test_runtime_reservations_guard_live_tuning_payloads_and_erased_claims(
    layout: lt_layout.Layout,
    monkeypatch: pytest.MonkeyPatch,
):
    ledger = reservations.load_ledger()

    # payloads_ready=True composes Live Tuning on top of the 4-layer base and
    # checks every owner's future_rom reserve is erased.
    monkeypatch.setattr(
        reservations.live_tuning_layout,
        "load_layout",
        lambda: layout,
    )
    erased_rom = bytearray(b"\xff" * 0x100000)
    calls = []

    def fake_live_compose(*, base):
        calls.append(len(base))
        return SimpleNamespace(data=erased_rom)

    monkeypatch.setattr(reservations.rotational_idle_compose, "compose", lambda *_a, **_kw: SimpleNamespace(data=b"\xff" * 0x100000))
    monkeypatch.setattr(reservations.live_tuning_compose, "compose", fake_live_compose)
    reservations.validate_ledger(ledger)
    assert calls == [0x100000]

    dirty_reserve = bytearray(erased_rom)
    dirty_reserve[layout.reserved_rom.start] = 0x00
    monkeypatch.setattr(
        reservations.live_tuning_compose,
        "compose",
        lambda *, base: SimpleNamespace(data=dirty_reserve),
    )
    with pytest.raises(ValueError, match="ROM reserve is not erased"):
        reservations.validate_ledger(ledger)

    # While payloads_ready=False, non-erased bytes inside claimed_rom_ranges fail closed.
    monkeypatch.setattr(
        reservations.live_tuning_layout,
        "load_layout",
        lambda: replace(layout, payloads_ready=False),
    )
    dirty_rom = bytearray(b"\xff" * 0x100000)
    dirty_rom[layout.configuration.start] = 0x00
    monkeypatch.setattr(
        reservations.rotational_idle_compose,
        "compose",
        lambda *_args, **_kwargs: SimpleNamespace(data=dirty_rom),
    )
    with pytest.raises(ValueError, match="claimed ROM span"):
        reservations.validate_ledger(ledger)


def test_validate_assembled_blob_respects_payloads_ready(layout: lt_layout.Layout):
    unit = layout.assembly_unit_by_key["hooks"]
    blob = bytes([0xFF]) * unit.span.size
    unlocked_unit = replace(unit, expected_sha256=lt_layout.PLACEHOLDER_SHA256)
    assert lt_layout.validate_assembled_blob(unlocked_unit, blob, payloads_ready=False) == blob
    with pytest.raises(ValueError, match="expected_sha256 is unset"):
        lt_layout.validate_assembled_blob(unlocked_unit, blob, payloads_ready=True)
    locked_unit = replace(unit, expected_sha256=hashlib.sha256(blob).hexdigest())
    assert lt_layout.validate_assembled_blob(locked_unit, blob, payloads_ready=True) == blob
    assert lt_layout.validate_assembled_blob(locked_unit, blob, payloads_ready=False) == blob
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        lt_layout.validate_assembled_blob(locked_unit, b"\x00" * unit.span.size, payloads_ready=True)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        lt_layout.validate_assembled_blob(locked_unit, b"\x00" * unit.span.size, payloads_ready=False)


@pytest.mark.parametrize(
    ("rom", "payloads_path"),
    (
        ("JK08A", live_tuning_assembly.DEFAULT_PAYLOADS),
        ("1ME3B", live_tuning_assembly.ME3B_PAYLOADS),
    ),
)
def test_assembly_sources_and_instruction_semantics(rom: str, payloads_path):
    rom_layout = lt_layout.load_layout(rom)
    parsed = live_tuning_assembly.validate_assembly_sources(rom_layout)
    assert set(parsed) == set(rom_layout.assembly_unit_by_key)
    blobs = live_tuning_assembly.load_payloads(rom_layout)
    audit = live_tuning_assembly.validate_instruction_semantics(rom_layout, parsed, blobs)
    assert audit.instructions == rom_layout.assembled_instruction_count
    assert audit.instructions > 0
    assert (
        live_tuning_assembly.render_payloads(rom_layout, blobs)
        == payloads_path.read_text(encoding="utf-8")
    )


def test_compose_and_can_id_collision_rejection(
    layout: lt_layout.Layout,
    composed_base4: bytes,
):
    composed = live_tuning_compose.compose()
    assert composed.sha256 == layout.expected_composition_sha256
    assert composed.response_can_id == 0x6FE
    assert composed.hook_count == len(layout.hooks)
    assert composed.code_entry_count == len(layout.code_regions)
    assert composed.instruction_count == layout.assembled_instruction_count
    assert (
        composed.data[layout.reserved_rom.start : layout.reserved_rom.end]
        == bytes([0xFF]) * layout.reserved_rom.size
    )
    assert (
        composed.data[layout.configuration.start : layout.configuration.end]
        == lt.encode_config(lt.default_jk08a_config())
    )
    assert (
        composed.data[layout.scalar_table.start : layout.scalar_table.end]
        == lt.encode_scalar_table()
    )

    colliding = bytearray(composed_base4)
    mb1 = live_tuning_compose.HCAN1_MAILBOX_TABLE_START
    colliding[mb1 : mb1 + 4] = bytes((0x04, 0x08)) + struct.pack(">H", 0x6FE << 5)
    with pytest.raises(ValueError, match="conflicts with stock HCAN1 mailbox"):
        live_tuning_compose.compose(base=bytes(colliding), layout=layout)

    # Tampered scalar_table blobs (structurally valid but diverging from pinned ROM scalars)
    # must be rejected fail-closed.
    base_tbl = bytearray(lt.encode_scalar_table(lt.static_scalars_for_rom("JK08A")))
    cleared_flag = bytearray(base_tbl)
    cleared_flag[7] = 0  # Clear SCALAR_FLAG_REJECT_ZERO on scalar 0.
    shifted_off = bytearray(base_tbl)
    shifted_off[4] = 0x20  # Shift scalar 0 shadow_off inside 64 B shadow block.
    changed_rom = bytearray(base_tbl)
    struct.pack_into(">I", changed_rom, 0, 0x00009286)  # Alter scalar 0 rom_addr.
    for bad_tbl in (bytes(cleared_flag), bytes(shifted_off), bytes(changed_rom)):
        with pytest.raises(ValueError, match="pinned ROM direct-scalar contract"):
            live_tuning_compose.compose(
                base=composed_base4, layout=layout, scalar_table=bad_tbl
            )


def test_apply_live_tuning_patch_image_and_endpoint_guards(
    layout: lt_layout.Layout,
    composed_base4: bytes,
):
    source_rom = bytes(jk08a_checksums.recalculate(composed_base4))
    result = apply_live_tuning.patch_image(source_rom)
    assert result.response_can_id == 0x6FE
    assert result.hook_count == len(layout.hooks)
    assert result.code_entry_count == len(layout.code_regions)
    assert result.instruction_count == layout.assembled_instruction_count
    assert result.final_changed_bytes <= result.permitted_write_bytes
    jk08a_checksums.require_valid(result.data, "live tuning patched")

    # Fail closed if CAN Telemetry Mailbox 26 ROM record is inactive.
    mb26_inactive = bytearray(composed_base4)
    mb26_inactive[0x000097BE:0x000097C2] = can_telemetry.STOCK_MAILBOX_RECORD
    mb26_inactive_rom = bytes(jk08a_checksums.recalculate(mb26_inactive))
    with pytest.raises(apply_live_tuning.PatchError, match="mailbox 26 ROM record"):
        apply_live_tuning.patch_image(mb26_inactive_rom)

    # Fail closed if a stock HCAN1 mailbox collides with base + 0x0E (0x6FE).
    colliding = bytearray(composed_base4)
    mb1 = live_tuning_compose.HCAN1_MAILBOX_TABLE_START
    colliding[mb1 : mb1 + 4] = bytes((0x04, 0x08)) + struct.pack(">H", 0x6FE << 5)
    colliding_rom = bytes(jk08a_checksums.recalculate(colliding))
    with pytest.raises(
        apply_live_tuning.PatchError, match="conflicts with stock HCAN1 mailbox"
    ):
        apply_live_tuning.patch_image(colliding_rom)


# ---------------------------------------------------------------------------
# 2. Wire Protocol Codec (`tools/logs/live_tuning_protocol.py`)
# ---------------------------------------------------------------------------


def test_can_id_helpers_and_bounds():
    assert proto.response_can_id(0x6F0) == 0x6FE
    assert proto.control_can_id(0x6F0) == 0x6FF
    assert proto.response_can_id(0x7F0) == 0x7FE
    assert proto.control_can_id(0x7F0) == 0x7FF
    with pytest.raises(ValueError):
        proto.response_can_id(0x7F1)
    with pytest.raises(ValueError):
        proto.control_can_id(-1)


def test_incremental_crc16_matches_one_shot():
    payload = bytes(range(1, 30))
    crc = 0xFFFF
    for idx in range(0, len(payload), 4):
        crc = proto.crc16_ccitt_false_update(crc, payload[idx : idx + 4])
    assert crc == crc16_ccitt_false(payload)


def test_request_and_response_codec_all_13_opcodes():
    frames = (
        (proto.Opcode.LT_HELLO, proto.build_hello(2)),
        (proto.Opcode.LT_UNLOCK, proto.build_unlock(0x11223344, proto.UNLOCK_MODE_UNLOCK)),
        (proto.Opcode.LT_REVERT_ALL, proto.build_revert_all()),
        (proto.Opcode.LT_MAP_PREP, proto.build_map_prep(3, 0x0000A000, proto.MAP_FLAG_COPY_FLASH)),
        (proto.Opcode.LT_MAP_COMMIT, proto.build_map_commit(3, 0x0100, 256)),
        (proto.Opcode.LT_UNMAP, proto.build_unmap(3)),
        (proto.Opcode.LT_WRITE_SMALL, proto.build_write_small(0x0104, 0xABCD, width=2, seq=7)),
        (proto.Opcode.LT_STREAM_SET, proto.build_stream_set(0x0100, 16, proto.STREAM_MODE_STAGING)),
        (proto.Opcode.LT_STREAM_DATA, proto.build_stream_data(0, b"\xDE\xAD")),
        (proto.Opcode.LT_STREAM_COMMIT, proto.build_stream_commit(0x1234, 3, proto.COMMIT_MODE_STAGING)),
        (proto.Opcode.LT_SCALAR_SET, proto.build_scalar_set(0, 0, 0x2222, width=2, seq=9)),
        (proto.Opcode.LT_SCALAR_REVERT, proto.build_scalar_revert(0)),
        (proto.Opcode.LT_READ, proto.build_read(proto.READ_REGION_POOL, 0x0100, 4, seq=5)),
    )
    assert len(frames) == 13
    for expected_op, frame in frames:
        assert len(frame) == 8
        op, args, crc_ok = proto.decode_request(frame)
        assert op == expected_op
        assert len(args) == 5
        assert crc_ok is True
        corrupted = bytearray(frame)
        corrupted[-1] ^= 0x01
        _, _, bad_crc_ok = proto.decode_request(bytes(corrupted))
        assert bad_crc_ok is False

        resp = proto.encode_response(expected_op, proto.Status.OK, b"\x01\x02\x03\x04")
        rop, status, data, resp_crc_ok = proto.decode_response(resp)
        assert (rop, status, data, resp_crc_ok) == (
            expected_op,
            proto.Status.OK,
            b"\x01\x02\x03\x04",
            True,
        )

    with pytest.raises(ValueError, match="missing 0x80"):
        proto.decode_response(b"\x20\x00\x00\x00\x00\x00\x00\x00")


def test_hello_and_redirect_helpers_round_trip():
    p0_bytes = proto.encode_hello_page0(
        1, 3008, locked=True, stream_active=True, resp_overrun=False, active_count=5
    )
    p0 = proto.parse_hello_page0(p0_bytes)
    assert p0 == proto.HelloPage0(
        protocol_version=1,
        pool_size=3008,
        locked=True,
        stream_active=True,
        resp_overrun=False,
        active_count=5,
    )
    assert proto.parse_hello_page1(proto.encode_hello_page1(0x374D464B)).build_fingerprint == 0x374D464B
    p2 = proto.parse_hello_page2(
        proto.encode_hello_page2(16, 7, proto.CAP_MSCF_PRESENT | proto.CAP_AXIS_MONO_CHECK)
    )
    assert p2.mscf_present is True
    assert p2.dual_maf is False
    assert p2.axis_mono_check is True
    assert proto.parse_seq_response(b"\x2A\x00\x00\x00") == 0x2A
    assert proto.parse_read_response(b"\xAA\xBB\xCC\x00", 3) == b"\xAA\xBB\xCC"
    assert proto.parse_redirect_entry(struct.pack(">II", 0xA000, 0xFFFF6400)) == (
        0xA000,
        0xFFFF6400,
    )
    assert proto.parse_redirect_meta(struct.pack(">HBB", 256, 1, 3)) == (256, 1, 3)


# ---------------------------------------------------------------------------
# 3. LTCF v1 Config & Direct-Scalar Descriptor Table (`patches/live_tuning.py`)
# ---------------------------------------------------------------------------


def test_config_and_scalar_table_encode_decode_round_trip():
    cfg = lt.default_jk08a_config()
    raw_cfg = lt.encode_config(cfg)
    assert len(raw_cfg) == lt.CONFIG_SIZE
    assert lt.decode_config(raw_cfg) == cfg

    # Mutate magic, integrity, and reserved bytes -> rejected.
    bad_magic = bytearray(raw_cfg)
    bad_magic[0] = ord("X")
    with pytest.raises(ValueError, match="magic"):
        lt.decode_config(bytes(bad_magic))

    bad_tag = bytearray(raw_cfg)
    bad_tag[0x17] = ord("9")
    with pytest.raises(ValueError, match="integrity"):
        lt.decode_config(bytes(bad_tag))

    bad_pad = bytearray(raw_cfg)
    bad_pad[0x7F] = 1
    with pytest.raises(ValueError, match="reserved"):
        lt.decode_config(bytes(bad_pad))

    # Scalar descriptor table (7 static scalars, 8 B each, 16 max, zero-padded to 128 B).
    assert lt.SCALAR_RECORD_SIZE == 8
    assert lt.MAX_SCALAR_RECORDS == 16
    raw_tbl = lt.encode_scalar_table()
    assert len(raw_tbl) == lt.SCALAR_TABLE_SIZE
    assert raw_tbl[lt.JK08A_STATIC_SCALAR_COUNT * lt.SCALAR_RECORD_SIZE :] == b"\x00" * (
        lt.SCALAR_TABLE_SIZE - lt.JK08A_STATIC_SCALAR_COUNT * lt.SCALAR_RECORD_SIZE
    )
    recs = lt.decode_scalar_table(raw_tbl, lt.JK08A_STATIC_SCALAR_COUNT)
    assert len(recs) == 7
    assert recs[0] == (0x00009284, 0x00, 2, 2, lt.SCALAR_FLAG_REJECT_ZERO)
    assert recs[6] == (0x000091DA, 0x0A, 8, 2, 0)


# ---------------------------------------------------------------------------
# 4. Reference Runtime Oracle (`LiveTuningModel`)
# ---------------------------------------------------------------------------


def test_hello_unlock_lock_keep_ram_and_revert_all():
    model = _make_model()

    # Read-only HELLO pages 0..2 work while locked; bad CRC / locked write rejected.
    _, st0, d0 = _reply(model, proto.build_hello(0))
    assert st0 == proto.Status.OK
    p0 = proto.parse_hello_page0(d0)
    assert (p0.protocol_version, p0.pool_size, p0.locked, p0.active_count) == (1, 3008, True, 0)

    _, st1, d1 = _reply(model, proto.build_hello(1))
    assert st1 == proto.Status.OK
    assert proto.parse_hello_page1(d1).build_fingerprint == model.config.build_fingerprint

    _, st2, d2 = _reply(model, proto.build_hello(2))
    assert st2 == proto.Status.OK
    p2 = proto.parse_hello_page2(d2)
    assert (p2.max_slots, p2.scalar_count, p2.mscf_present, p2.dual_maf, p2.axis_mono_check) == (
        16, 7, True, True, True
    )

    _, st_bad_page, _ = _reply(model, proto.build_hello(3))
    assert st_bad_page == proto.Status.ERR_ARG

    bad_crc_frame = bytearray(proto.build_hello(0))
    bad_crc_frame[-1] ^= 0xFF
    _, st_crc, _ = _reply(model, bytes(bad_crc_frame))
    assert st_crc == proto.Status.ERR_CRC

    _, st_bad_op, _ = _reply(model, proto.encode_request(0x2F))
    assert st_bad_op == proto.Status.ERR_OPCODE

    _, st_locked, _ = _reply(model, proto.build_map_prep(0, 0x0000A000))
    assert st_locked == proto.Status.ERR_LOCKED

    # Wrong key fails closed.
    _, st_key, _ = _reply(model, proto.build_unlock(model.config.session_key ^ 1))
    assert st_key == proto.Status.ERR_LOCKED
    assert model.locked is True

    # Unlock, map a slot, edit a scalar, then LOCK_KEEP_RAM keeps RAM overlays active.
    _unlock(model)
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(0, 0, 0x4321, width=2, seq=1))[1] == proto.Status.OK
    assert model.lookup_redirect(0x0000A000) == lt.JK08A_POOL_BASE

    _, st_keep, _ = _reply(
        model, proto.build_unlock(model.config.session_key, proto.UNLOCK_MODE_LOCK_KEEP_RAM)
    )
    assert st_keep == proto.Status.OK
    assert model.locked is True
    assert model.lookup_redirect(0x0000A000) == lt.JK08A_POOL_BASE
    assert _reply(model, proto.build_write_small(0, 0x99))[1] == proto.Status.ERR_LOCKED

    # Unlock and REVERT_ALL clears redirects, restores scalars, calls limiter_commit, and relocks.
    _unlock(model)
    prev_commits = model.limiter_commit_calls
    _, st_rev, _ = _reply(model, proto.build_revert_all())
    assert st_rev == proto.Status.OK
    assert model.locked is True
    assert model.scan_limit == 0
    assert model.active_count == 0
    assert model.lookup_redirect(0x0000A000) == 0x0000A000
    assert struct.unpack_from(">H", model.scalar_shadow, 0)[0] == 0x1234
    assert model.limiter_commit_calls == prev_commits + 1


def test_map_prep_commit_windows_unmap_and_scan_limit():
    model = _make_model()
    _unlock(model)

    # All 5 allowed JK08A ROM windows succeed.
    window_samples = (
        (0, 0x0000A000, 0x0000, 16, bytes(range(16))),
        (1, 0x000D2410, 0x0010, 4, b"\x11\x22\x33\x44"),
        (2, 0x000D2520, 0x0020, 4, b"\x55\x66\x77\x88"),
        (3, 0x000D3F90, 0x0030, 4, b"\x99\xAA\xBB\xCC"),
        (5, 0x000D4090, 0x0040, 4, b"\xDD\xEE\xFF\x00"),
    )
    for slot, rom_addr, pool_off, length, expected in window_samples:
        assert _reply(model, proto.build_map_prep(slot, rom_addr, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
        assert _reply(model, proto.build_map_commit(slot, pool_off, length))[1] == proto.Status.OK
        assert model.pool[pool_off : pool_off + length] == expected
        assert model.lookup_redirect(rom_addr) == lt.JK08A_POOL_BASE + pool_off
    assert model.active_count == 5
    assert model.scan_limit == 6

    # Out-of-window and window-straddling ranges are rejected.
    for bad_addr, bad_len in ((0x000081FC, 8), (0x00020000, 4), (0x000D247E, 4), (0x000D40BE, 4)):
        assert _reply(model, proto.build_map_prep(6, bad_addr, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
        assert _reply(model, proto.build_map_commit(6, 0x0100, bad_len))[1] == proto.Status.ERR_BOUNDS

    # Duplicate rom_addr, busy slot, and overlapping pool span are rejected.
    assert _reply(model, proto.build_map_prep(6, 0x0000A000))[1] == proto.Status.ERR_SLOT_STATE
    assert _reply(model, proto.build_map_prep(0, 0x0000A020))[1] == proto.Status.ERR_SLOT_STATE
    assert _reply(model, proto.build_map_prep(6, 0x0000A020))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(6, 0x0008, 16))[1] == proto.Status.ERR_BOUNDS

    # Unmapping a lower slot leaves scan_limit at 6; unmapping slot 5 shrinks scan_limit to 4.
    assert _reply(model, proto.build_unmap(1))[1] == proto.Status.OK
    assert model.active_count == 4
    assert model.scan_limit == 6
    assert _reply(model, proto.build_unmap(5))[1] == proto.Status.OK
    assert model.active_count == 3
    assert model.scan_limit == 4

    # Unmapping remaining slots returns scan_limit to 0.
    for slot in (0, 2, 3):
        assert _reply(model, proto.build_unmap(slot))[1] == proto.Status.OK
    assert model.active_count == 0
    assert model.scan_limit == 0


def test_write_small_alignment_and_axis_rejection():
    model = _make_model()
    _unlock(model)

    # Map regular table at 0x0000 and u8 monotonic axis at 0x0020.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    assert (
        _reply(
            model,
            proto.build_map_prep(1, 0x0000A100, proto.MAP_FLAG_COPY_FLASH | proto.MAP_FLAG_AXIS_U8_MONO),
        )[1]
        == proto.Status.OK
    )
    assert _reply(model, proto.build_map_commit(1, 0x0020, 4))[1] == proto.Status.OK

    # 1-byte and aligned 2-byte writes succeed and echo seq.
    _, st1, d1 = _reply(model, proto.build_write_small(0x0003, 0x77, width=1, seq=11))
    assert st1 == proto.Status.OK and proto.parse_seq_response(d1) == 11
    assert model.pool[0x0003] == 0x77

    _, st2, d2 = _reply(model, proto.build_write_small(0x0004, 0xBEEF, width=2, seq=12))
    assert st2 == proto.Status.OK and proto.parse_seq_response(d2) == 12
    assert model.pool[0x0004:0x0006] == b"\xBE\xEF"

    # Unaligned u16 write rejected; axis write rejected; out-of-bounds rejected.
    assert _reply(model, proto.build_write_small(0x0005, 0x1234, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_write_small(0x0021, 0x25, width=1))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_write_small(lt.JK08A_POOL_SIZE - 1, 0x1234, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_write_small(lt.JK08A_POOL_SIZE, 0x01, width=1))[1] == proto.Status.ERR_BOUNDS


def test_stream_staging_ping_pong_verify_only_and_monotonic_checks():
    model = _make_model()
    _unlock(model)

    # 1. Verify-only bulk upload (5 bytes: non-multiple-of-4 tail CRC) -> MAP_COMMIT(copy_flash=0).
    payload5 = b"\x10\x20\x30\x40\x50"
    assert _reply(model, proto.build_stream_set(0x0000, 5, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
    # Non-zero trailing padding in last chunk is rejected, wrong seq is rejected.
    assert _reply(model, proto.build_stream_data(1, payload5[:4]))[1] == proto.Status.ERR_SEQ
    assert _reply(model, proto.build_stream_data(0, payload5[:4]))[1] == proto.Status.OK
    bad_tail = proto.encode_request(proto.Opcode.LT_STREAM_DATA, bytes((1, 0x50, 0x01, 0x00, 0x00)))
    assert _reply(model, bad_tail)[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_stream_data(1, payload5[4:]))[1] == proto.Status.OK
    crc5 = crc16_ccitt_false(payload5)
    assert (
        _reply(model, proto.build_stream_commit(crc5, proto.SLOT_NONE, proto.COMMIT_MODE_VERIFY_ONLY))[1]
        == proto.Status.OK
    )
    assert model.stream_active is False
    # Map pre-staged monotonic u8 axis with copy_flash=0.
    assert _reply(model, proto.build_map_prep(0, 0x0000A100, proto.MAP_FLAG_AXIS_U8_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 5))[1] == proto.Status.OK
    assert model.pool[0:5] == payload5

    # 2. Staging commit on axis slot: partial replacement and decreasing order rejected, valid full axis accepted.
    assert _reply(model, proto.build_stream_set(0x0001, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, b"\x20\x30\x40\x50"))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc16_ccitt_false(b"\x20\x30\x40\x50"), 0, proto.COMMIT_MODE_STAGING))[1]
        == proto.Status.ERR_ARG
    )

    bad_axis = b"\x10\x30\x20\x40\x50"
    assert _reply(model, proto.build_stream_set(0x0000, 5, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, bad_axis[:4]))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(1, bad_axis[4:]))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc16_ccitt_false(bad_axis), 0, proto.COMMIT_MODE_STAGING))[1]
        == proto.Status.ERR_ARG
    )
    assert model.pool[0:5] == payload5

    good_axis = b"\x10\x20\x20\x40\x60"  # non-decreasing (duplicates allowed)
    assert _reply(model, proto.build_stream_set(0x0000, 5, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, good_axis[:4]))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(1, good_axis[4:]))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc16_ccitt_false(good_axis), 0, proto.COMMIT_MODE_STAGING))[1]
        == proto.Status.OK
    )
    assert model.pool[0:5] == good_axis

    # 3. Ping-pong swap on u16 axis slot.
    assert (
        _reply(model, proto.build_map_prep(1, 0x0000A200, proto.MAP_FLAG_COPY_FLASH | proto.MAP_FLAG_AXIS_U16_MONO))[1]
        == proto.Status.OK
    )
    assert _reply(model, proto.build_map_commit(1, 0x0040, 8))[1] == proto.Status.OK
    new_u16_axis = struct.pack(">4H", 150, 250, 350, 450)
    assert _reply(model, proto.build_stream_set(0x0080, 8, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, new_u16_axis[:4]))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(1, new_u16_axis[4:]))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc16_ccitt_false(new_u16_axis), 1, proto.COMMIT_MODE_PING_PONG))[1]
        == proto.Status.OK
    )
    assert model.lookup_redirect(0x0000A200) == lt.JK08A_POOL_BASE + 0x0080

    # 4. Bad stream CRC fails cleanly and stream is cancelled on MAP_PREP / UNMAP.
    assert _reply(model, proto.build_stream_set(0x0100, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, b"\x01\x02\x03\x04"))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_commit(0x0000, proto.SLOT_NONE, proto.COMMIT_MODE_STAGING))[1] == proto.Status.ERR_STREAM_CRC
    assert _reply(model, proto.build_stream_set(0x0100, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert model.stream_active is True
    assert _reply(model, proto.build_unmap(1))[1] == proto.Status.OK
    assert model.stream_active is False


def test_scalars_limiters_mirror_isolated_revert_slot_clamp_and_read():
    model = _make_model(mscf_present=True, active_map_slot=2)
    _unlock(model)

    # Non-zero guards on scalar_id 0, 1, 2.
    assert _reply(model, proto.build_scalar_set(0, 0, 0, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(1, 0, 0, width=1))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(2, 0, 0, width=2))[1] == proto.Status.ERR_ARG

    # Scalar 6 supports u16 at sub_off in {0, 2, 4, 6} only.
    _, st6, d6 = _reply(model, proto.build_scalar_set(6, 4, 0x0999, width=2, seq=19))
    assert st6 == proto.Status.OK and proto.parse_seq_response(d6) == 19
    assert struct.unpack_from(">H", model.scalar_shadow, 0x0A + 4)[0] == 0x0999
    assert _reply(model, proto.build_scalar_set(6, 8, 0x0111, width=2))[1] == proto.Status.ERR_ARG

    # Scalar 7 (fuel cut) rejects sub_off=8 (stock tail); Scalar 8 (throttle) requires sub_off=8 and mirrors 0xFFFF1796.
    assert _reply(model, proto.build_scalar_set(7, 8, 0x1111, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(7, 2, 0x1A2B, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(8, 0, 0x1111, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(8, 8, 0x1C3D, width=2))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[24:26] == b"\x1C\x3D"
    assert bytes(model.throttle_runtime_mirror) == b"\x1C\x3D"

    # Isolated revert of 7 restores only fuel-cut bytes and preserves edited throttle limiter 8.
    assert _reply(model, proto.build_scalar_revert(7))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[0:8] == model.ms_fuel_cut_tables[2]
    assert model.ms_limiter_shadow[24:26] == b"\x1C\x3D"
    assert bytes(model.throttle_runtime_mirror) == b"\x1C\x3D"

    # Out-of-range active_map_slot (>= 5) clamps to slot 0 on revert of 8.
    model.active_map_slot = 9
    assert _reply(model, proto.build_scalar_revert(8))[1] == proto.Status.OK
    expected_slot0_throttle = struct.pack(">H", model.ms_throttle_values[0])
    assert model.ms_limiter_shadow[24:26] == expected_slot0_throttle
    assert bytes(model.throttle_runtime_mirror) == expected_slot0_throttle

    # LT_READ works across all 4 regions even while locked.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    assert _reply(model, proto.build_unlock(model.config.session_key, proto.UNLOCK_MODE_LOCK_KEEP_RAM))[1] == proto.Status.OK

    _, r0_st, r0_d = _reply(model, proto.build_read(proto.READ_REGION_POOL, 0, 4))
    assert r0_st == proto.Status.OK and r0_d == b"\x00\x01\x02\x03"
    _, r1_st, r1_d = _reply(model, proto.build_read(proto.READ_REGION_SCALARS, 0x0E, 2))
    assert r1_st == proto.Status.OK and r1_d == b"\x09\x99\x00\x00"
    _, r2_st, r2_d = _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 24, 2))
    assert r2_st == proto.Status.OK and r2_d[:2] == expected_slot0_throttle
    _, r3_st, r3_d = _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 0, 4))
    assert r3_st == proto.Status.OK and struct.unpack(">I", r3_d)[0] == 0x0000A000

    # Without MSCF, scalar_id 7/8 and READ_REGION_MS_LIMITERS return ERR_UNAVAILABLE.
    no_mscf = _make_model(mscf_present=False)
    _unlock(no_mscf)
    assert _reply(no_mscf, proto.build_scalar_set(7, 0, 7000, width=2))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_scalar_set(8, 8, 6800, width=2))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_scalar_revert(7))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_read(proto.READ_REGION_MS_LIMITERS, 0, 4))[1] == proto.Status.ERR_UNAVAILABLE


def test_slot_gen_lifecycle_across_commit_ping_pong_unmap_revert_and_reset():
    model = _make_model()
    _unlock(model)

    assert model.slot_info(0)[4] == 0

    # 1. LT_MAP_COMMIT increments gen 0 -> 1.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    assert model.slot_info(0)[4] == 1

    # 2. Ping-pong swap increments gen 1 -> 2.
    replacement = bytes(range(0x20, 0x30))
    assert _reply(model, proto.build_stream_set(0x0040, 16, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
    for seq in range(4):
        chunk = replacement[seq * 4 : seq * 4 + 4]
        assert _reply(model, proto.build_stream_data(seq, chunk))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc16_ccitt_false(replacement), 0, proto.COMMIT_MODE_PING_PONG))[1]
        == proto.Status.OK
    )
    assert model.slot_info(0)[4] == 2

    # 3. LT_UNMAP clears rom_addr/length/flags while preserving gen (2).
    assert _reply(model, proto.build_unmap(0))[1] == proto.Status.OK
    assert model.slot_info(0) == (0, 0, 0, 0, 2)

    # 4. Re-mapping slot 0 increments gen 2 -> 3.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    assert model.slot_info(0)[4] == 3

    # 5. LT_REVERT_ALL resets gen to 0.
    assert _reply(model, proto.build_revert_all())[1] == proto.Status.OK
    assert model.slot_info(0) == (0, 0, 0, 0, 0)

    # 6. startup_reset also resets gen to 0.
    _unlock(model)
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    assert model.slot_info(0)[4] == 1
    model.startup_reset()
    assert model.slot_info(0) == (0, 0, 0, 0, 0)


def test_write_small_cancels_stream_rejects_nonzero_val1_and_odd_axis_boundary():
    model = _make_model()
    _unlock(model)

    # Map an odd-length (5 B) u8 monotonic axis at pool 0x0020..0x0025.
    model.set_rom_bytes(0x0000A120, bytes((10, 20, 30, 40, 50)))
    assert (
        _reply(
            model,
            proto.build_map_prep(0, 0x0000A120, proto.MAP_FLAG_COPY_FLASH | proto.MAP_FLAG_AXIS_U8_MONO),
        )[1]
        == proto.Status.OK
    )
    assert _reply(model, proto.build_map_commit(0, 0x0020, 5))[1] == proto.Status.OK

    # Aligned 2-byte LT_WRITE_SMALL at 0x0024 crosses the odd axis tail byte 0x0024 -> ERR_ARG.
    assert _reply(model, proto.build_write_small(0x0024, 0x99AA, width=2))[1] == proto.Status.ERR_ARG
    assert model.pool[0x0024] == 50
    assert model.pool[0x0025] == 0

    # Adjacent aligned 2-byte write at 0x0026 does not intersect the axis -> OK.
    assert _reply(model, proto.build_write_small(0x0026, 0x1122, width=2))[1] == proto.Status.OK
    assert model.pool[0x0026:0x0028] == b"\x11\x22"

    # Active mode=1 stream is cancelled by LT_WRITE_SMALL, preventing a CRC bypass.
    payload = b"\x01\x02\x03\x04"
    assert _reply(model, proto.build_stream_set(0x0100, 4, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, payload))[1] == proto.Status.OK
    assert model.stream_active is True
    assert _reply(model, proto.build_write_small(0x0100, 0xFF, width=1))[1] == proto.Status.OK
    assert model.stream_active is False
    assert (
        _reply(
            model,
            proto.build_stream_commit(
                crc16_ccitt_false(payload), proto.SLOT_NONE, proto.COMMIT_MODE_VERIFY_ONLY
            ),
        )[1]
        == proto.Status.ERR_SLOT_STATE
    )

    # Non-zero val1 when w2 == 0 is rejected with ERR_ARG.
    bad_val1 = proto.encode_request(
        proto.Opcode.LT_WRITE_SMALL,
        struct.pack(">HBBB", (0x0030 << 1) | 0, 1, 0x55, 0x01),
    )
    assert _reply(model, bad_val1)[1] == proto.Status.ERR_ARG
    assert model.pool[0x0030] == 0


def test_axis_unsigned_monotonicity_min_lengths_and_map_commit_no_copy():
    model = _make_model()
    _unlock(model)

    def _stage_inactive(pool_off: int, data: bytes) -> None:
        assert _reply(model, proto.build_stream_set(pool_off, len(data), proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
        for seq, pos in enumerate(range(0, len(data), 4)):
            assert _reply(model, proto.build_stream_data(seq & 0xFF, data[pos : pos + 4]))[1] == proto.Status.OK
        assert (
            _reply(
                model,
                proto.build_stream_commit(
                    crc16_ccitt_false(data), proto.SLOT_NONE, proto.COMMIT_MODE_VERIFY_ONLY
                ),
            )[1]
            == proto.Status.OK
        )

    # Minimum axis lengths rejected by LT_MAP_COMMIT.
    assert _reply(model, proto.build_map_prep(0, 0x0000A100, proto.MAP_FLAG_COPY_FLASH | proto.MAP_FLAG_AXIS_U8_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 1))[1] == proto.Status.ERR_ARG

    assert _reply(model, proto.build_map_prep(0, 0x0000A200, proto.MAP_FLAG_COPY_FLASH | proto.MAP_FLAG_AXIS_U16_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 2))[1] == proto.Status.ERR_ARG

    assert _reply(model, proto.build_map_prep(0, 0x0000A200, proto.MAP_FLAG_COPY_FLASH | proto.MAP_FLAG_AXIS_U16_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 5))[1] == proto.Status.ERR_ARG

    # Non-monotonic u8 and u16 axes rejected in LT_MAP_COMMIT(copy_flash=0).
    _stage_inactive(0x0000, bytes((0x80, 0x7F, 0xFF)))
    assert _reply(model, proto.build_map_prep(0, 0x0000A100, proto.MAP_FLAG_AXIS_U8_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 3))[1] == proto.Status.ERR_ARG
    assert model.slot_info(0)[0] == 0

    _stage_inactive(0x0020, struct.pack(">3H", 0x8000, 0x7FFF, 0xFFFF))
    assert _reply(model, proto.build_map_prep(1, 0x0000A200, proto.MAP_FLAG_AXIS_U16_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(1, 0x0020, 6))[1] == proto.Status.ERR_ARG
    assert model.slot_info(1)[0] == 0

    # Unsigned boundary monotonicity (0x7F -> 0x80 -> 0xFF and 0x7FFF -> 0x8000 -> 0xFFFF) accepted.
    u8_unsigned = bytes((0x7F, 0x80, 0xFF))
    _stage_inactive(0x0000, u8_unsigned)
    assert _reply(model, proto.build_map_prep(0, 0x0000A100, proto.MAP_FLAG_AXIS_U8_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 3))[1] == proto.Status.OK
    assert model.pool[0x0000:0x0003] == u8_unsigned

    u16_unsigned = struct.pack(">3H", 0x7FFF, 0x8000, 0xFFFF)
    _stage_inactive(0x0020, u16_unsigned)
    assert _reply(model, proto.build_map_prep(1, 0x0000A200, proto.MAP_FLAG_AXIS_U16_MONO))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(1, 0x0020, 6))[1] == proto.Status.OK
    assert model.pool[0x0020:0x0026] == u16_unsigned


def test_max_1024_byte_stream_seq_wrap_and_257th_frame_rejected():
    model = _make_model()
    _unlock(model)

    payload = bytes((i * 37 + 11) & 0xFF for i in range(proto.MAX_SLOT_LENGTH))
    assert len(payload) == 1024
    assert _reply(model, proto.build_stream_set(0x0000, 1024, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK

    for idx in range(256):
        seq = idx & 0xFF
        _, st, data = _reply(model, proto.build_stream_data(seq, payload[idx * 4 : idx * 4 + 4]))
        assert st == proto.Status.OK
        assert proto.parse_seq_response(data) == seq

    # After 256 frames (seq 0..255), stream_seq wrapped 255 -> 0 and remaining == 0.
    assert model.stream_seq == 0
    assert model.stream_pos == 1024
    # 257th frame must fail with ERR_BOUNDS rather than overwriting past length.
    assert _reply(model, proto.build_stream_data(0, b"\xAA\xBB\xCC\xDD"))[1] == proto.Status.ERR_BOUNDS
    assert (
        _reply(
            model,
            proto.build_stream_commit(
                crc16_ccitt_false(payload), proto.SLOT_NONE, proto.COMMIT_MODE_VERIFY_ONLY
            ),
        )[1]
        == proto.Status.OK
    )
    assert bytes(model.pool[:1024]) == payload


def test_stream_commit_fail_closed_modes_cross_slot_and_overlap():
    model = _make_model()
    _unlock(model)

    # Map slot 0 at 0x0000..0x0010 and slot 1 at 0x0010..0x0020.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK
    model.set_rom_bytes(0x0000A040, bytes(range(0x40, 0x50)))
    assert _reply(model, proto.build_map_prep(1, 0x0000A040, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(1, 0x0010, 16))[1] == proto.Status.OK

    chunk4 = b"\xDE\xAD\xBE\xEF"
    crc4 = crc16_ccitt_false(chunk4)

    # Mode mismatch: STREAM_MODE_STAGING with COMMIT_MODE_PING_PONG / COMMIT_MODE_VERIFY_ONLY.
    for bad_commit_mode, target_slot in (
        (proto.COMMIT_MODE_PING_PONG, 0),
        (proto.COMMIT_MODE_VERIFY_ONLY, proto.SLOT_NONE),
    ):
        assert _reply(model, proto.build_stream_set(0x0040, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
        assert _reply(model, proto.build_stream_data(0, chunk4))[1] == proto.Status.OK
        assert _reply(model, proto.build_stream_commit(crc4, target_slot, bad_commit_mode))[1] == proto.Status.ERR_ARG

    # Mode mismatch: STREAM_MODE_INACTIVE_POOL with COMMIT_MODE_STAGING.
    assert _reply(model, proto.build_stream_set(0x0040, 4, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, chunk4))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc4, proto.SLOT_NONE, proto.COMMIT_MODE_STAGING))[1]
        == proto.Status.ERR_ARG
    )

    # Cross-slot commit_mode=0 (straddling slot 0 into slot 1, and targeting slot 1 via slot 0).
    chunk8 = b"\x11\x22\x33\x44\x55\x66\x77\x88"
    assert _reply(model, proto.build_stream_set(0x000C, 8, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, chunk8[:4]))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(1, chunk8[4:]))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc16_ccitt_false(chunk8), 0, proto.COMMIT_MODE_STAGING))[1]
        == proto.Status.ERR_BOUNDS
    )
    assert model.pool[0x000C:0x0014] == bytes((12, 13, 14, 15, 0x40, 0x41, 0x42, 0x43))

    assert _reply(model, proto.build_stream_set(0x0010, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, chunk4))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_commit(crc4, 0, proto.COMMIT_MODE_STAGING))[1] == proto.Status.ERR_BOUNDS

    # slot=0xFF (SLOT_NONE) overlapping active slot rejected with ERR_BOUNDS.
    assert _reply(model, proto.build_stream_set(0x0008, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, chunk4))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc4, proto.SLOT_NONE, proto.COMMIT_MODE_STAGING))[1]
        == proto.Status.ERR_BOUNDS
    )

    # commit_mode=2 (COMMIT_MODE_VERIFY_ONLY) with slot != 0xFF rejected with ERR_ARG.
    assert _reply(model, proto.build_stream_set(0x0040, 4, proto.STREAM_MODE_INACTIVE_POOL))[1] == proto.Status.OK
    assert _reply(model, proto.build_stream_data(0, chunk4))[1] == proto.Status.OK
    assert (
        _reply(model, proto.build_stream_commit(crc4, 0, proto.COMMIT_MODE_VERIFY_ONLY))[1]
        == proto.Status.ERR_ARG
    )


def test_unlock_clears_prep_and_stream_on_lock_unlock_and_failure():
    model = _make_model()
    _unlock(model)

    # 1. Lock (LOCK_KEEP_RAM) clears prep_valid and stream_active.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert model.prep_valid is True
    assert _reply(model, proto.build_unlock(model.config.session_key, proto.UNLOCK_MODE_LOCK_KEEP_RAM))[1] == proto.Status.OK
    assert model.locked is True
    assert model.prep_valid is False
    assert model.stream_active is False

    # 2. Unlock clears active stream and prep state.
    _unlock(model)
    assert _reply(model, proto.build_stream_set(0x0000, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert model.stream_active is True
    assert _reply(model, proto.build_unlock(model.config.session_key, proto.UNLOCK_MODE_UNLOCK))[1] == proto.Status.OK
    assert model.locked is False
    assert model.prep_valid is False
    assert model.stream_active is False

    # 3. Failed unlock (wrong key) and invalid mode both clear prep_valid/stream_active and lock.
    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert model.prep_valid is True
    assert _reply(model, proto.build_unlock(model.config.session_key ^ 0x55, proto.UNLOCK_MODE_UNLOCK))[1] == proto.Status.ERR_LOCKED
    assert model.locked is True
    assert model.prep_valid is False
    assert model.stream_active is False

    _unlock(model)
    assert _reply(model, proto.build_stream_set(0x0000, 4, proto.STREAM_MODE_STAGING))[1] == proto.Status.OK
    assert model.stream_active is True
    assert _reply(model, proto.build_unlock(model.config.session_key, 2))[1] == proto.Status.ERR_ARG
    assert model.locked is True
    assert model.prep_valid is False
    assert model.stream_active is False


def test_scalar_set_rejects_val1_for_width1_and_revert_all_scalars():
    model = _make_model(mscf_present=True, active_map_slot=1)
    _unlock(model)

    # Raw LT_SCALAR_SET with width=1 (bit7=0) and val1 != 0 rejected with ERR_ARG.
    bad_scalar_val1 = proto.encode_request(
        proto.Opcode.LT_SCALAR_SET,
        struct.pack(">BBBBB", 1, 0, 0x77, 0x01, 0x05),
    )
    assert _reply(model, bad_scalar_val1)[1] == proto.Status.ERR_ARG
    assert model.scalar_shadow[0x02] == 0x56

    # Mutate direct scalars and MSCF limiters, then LT_SCALAR_REVERT(0xFF) restores all + limiter_commit.
    assert _reply(model, proto.build_scalar_set(0, 0, 0x4444, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(1, 0, 0x77, width=1))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(6, 2, 0x0999, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(7, 0, 0x2222, width=2))[1] == proto.Status.OK
    assert _reply(model, proto.build_scalar_set(8, 8, 0x2345, width=2))[1] == proto.Status.OK

    prev_commits = model.limiter_commit_calls
    assert _reply(model, proto.build_scalar_revert(proto.SCALAR_REVERT_ALL))[1] == proto.Status.OK
    assert model.limiter_commit_calls == prev_commits + 1
    assert model.locked is False
    assert struct.unpack_from(">H", model.scalar_shadow, 0x00)[0] == 0x1234
    assert model.scalar_shadow[0x02] == 0x56
    assert struct.unpack_from(">H", model.scalar_shadow, 0x0C)[0] == 0x0200
    assert model.ms_limiter_shadow[0:8] == model.ms_fuel_cut_tables[1]
    expected_throttle = struct.pack(">H", model.ms_throttle_values[1])
    assert model.ms_limiter_shadow[24:26] == expected_throttle
    assert bytes(model.throttle_runtime_mirror) == expected_throttle


def test_read_region3_metadata_bounds_and_adjacent_window_rejection():
    model = _make_model()
    _unlock(model)

    assert _reply(model, proto.build_map_prep(0, 0x0000A000, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x0000, 16))[1] == proto.Status.OK

    # Region 3 offsets 128..191 read redirect_meta ({u16 length, u8 flags, u8 gen}).
    _, st_meta0, d_meta0 = _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 128, 4))
    assert st_meta0 == proto.Status.OK
    assert proto.parse_redirect_meta(d_meta0) == (16, proto.MAP_FLAG_COPY_FLASH, 1)

    _, st_meta_last, d_meta_last = _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 188, 4))
    assert st_meta_last == proto.Status.OK
    assert proto.parse_redirect_meta(d_meta_last) == (0, 0, 0)

    # LT_READ bounds and argument validation across all regions.
    assert _reply(model, proto.build_read(proto.READ_REGION_POOL, lt.JK08A_POOL_SIZE - 2, 4))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_SCALARS, lt.JK08A_SCALAR_SHADOW_SIZE - 2, 4))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, lt.JK08A_MS_LIMITER_SHADOW_SIZE - 2, 4))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 190, 4))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 192, 1))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_POOL, 0, 0))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_read(proto.READ_REGION_POOL, 0, 5))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_read(4, 0, 1))[1] == proto.Status.ERR_ARG

    # A span crossing the boundary of two directly adjacent allowed windows must be rejected.
    adj_cfg = replace(
        lt.default_jk08a_config(),
        allowed_windows=((0x0000A000, 0x0000A100), (0x0000A100, 0x0000A200)),
    )
    adj_model = lt.LiveTuningModel(config=adj_cfg)
    _unlock(adj_model)

    assert _reply(adj_model, proto.build_map_prep(0, 0x0000A0FC, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(adj_model, proto.build_map_commit(0, 0x0000, 4))[1] == proto.Status.OK

    assert _reply(adj_model, proto.build_map_prep(1, 0x0000A100, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(adj_model, proto.build_map_commit(1, 0x0004, 4))[1] == proto.Status.OK

    assert _reply(adj_model, proto.build_map_prep(2, 0x0000A0FE, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(adj_model, proto.build_map_commit(2, 0x0008, 4))[1] == proto.Status.ERR_BOUNDS


# ---------------------------------------------------------------------------
# 5. Builder, Extraction, Upgrade, and Preflash Integration (5-Layer JK08A)
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_build_rom_extract_upgrade_and_preflash_5layer_jk08a(
    composed_base4: bytes,
):
    target = runtime_targets.load_runtime_target("JK08A")
    stock = target.stock_image.data

    # 1. Default 5-layer JK08A build includes Live Tuning with exact counts.
    default_built = build_rom.build_image(stock, rom="JK08A", source_name="JK08A stock")
    assert default_built.live_tuning_instruction_count == 1932
    assert default_built.live_tuning_code_entry_count == 27
    assert default_built.live_tuning_configuration == lt.encode_config(lt.default_jk08a_config())

    # 2. Extract and classify the 5-layer build as live_tuning == "current".
    cls5 = runtime_endpoints.classify_runtime(default_built.data, target, "built-5layer")
    assert cls5.live_tuning == "current"
    ext5 = extract_calibration.extract(default_built.data, rom="JK08A")
    assert ext5.live_tuning == lt.default_jk08a_config()

    # 3. Classify a 4-layer (v3-8 style, no LT) image as live_tuning == "absent"
    #    and upgrade it cleanly to the exact 5-layer build.
    base4_rom = bytes(jk08a_checksums.recalculate(composed_base4))
    cls4 = runtime_endpoints.classify_runtime(base4_rom, target, "base4")
    assert cls4.live_tuning == "absent"
    assert cls4.rotational_idle == "current"
    ext4 = extract_calibration.extract(base4_rom, rom="JK08A")
    assert ext4.live_tuning is None
    upgraded_from_4 = build_rom.upgrade_image(base4_rom, rom="JK08A")
    assert upgraded_from_4.data == default_built.data

    # 4. 5-layer image with custom [live_tuning] config + user calibrations:
    #    extracts config, upgrades preserving both, and preflash.check_image qualifies byte-for-byte.
    custom_lt = lt.default_jk08a_config(
        build_fingerprint=0x2468ACE0,
        session_key=0x90ABCDEF,
    )
    custom_profile = replace(
        build_rom.builtin_profile("JK08A"),
        live_tuning=custom_lt,
        live_tuning_explicit=True,
    )
    custom_built = build_rom.build_image(
        stock, rom="JK08A", profile=custom_profile, source_name="JK08A stock"
    )
    tuned = bytearray(custom_built.data)
    cal_addr = target.map_layout.families[0].canonical_address
    tuned[cal_addr] ^= 0x01
    tuned_rom = bytes(jk08a_checksums.recalculate(tuned))

    ext_custom = extract_calibration.extract(tuned_rom, rom="JK08A")
    assert ext_custom.live_tuning == custom_lt
    assert len(ext_custom.calibration.elements) == 1

    upgraded_5 = build_rom.upgrade_image(tuned_rom, rom="JK08A")
    assert upgraded_5.data == tuned_rom

    report = preflash.check_image(tuned_rom, "JK08A")
    assert (report.rom, report.runtime, report.calibration_bytes) == ("JK08A", "current", 1)


@pytest.mark.parametrize(
    ("label", "tamper"),
    (
        ("pool_size", lambda cfg: replace(cfg, pool_size=0x8000)),
        (
            "allowed_windows",
            lambda cfg: replace(cfg, allowed_windows=((0x00008200, 0x00030000),)),
        ),
    ),
)
def test_ltcf_structural_tampering_rejected_fail_closed(
    layout: lt_layout.Layout,
    composed_base4: bytes,
    label: str,
    tamper,
):
    target = runtime_targets.load_runtime_target("JK08A")
    default_cfg = lt.default_jk08a_config()
    bad_cfg = tamper(default_cfg)
    bad_raw = lt.encode_config(bad_cfg)

    with pytest.raises(ValueError, match=label):
        lt.require_jk08a_structural_config(bad_cfg)

    with pytest.raises(ValueError, match=label):
        live_tuning_compose.compose(
            base=composed_base4, layout=layout, configuration=bad_cfg
        )

    bad_profile = replace(
        build_rom.builtin_profile("JK08A"),
        live_tuning=bad_cfg,
        live_tuning_explicit=True,
    )
    with pytest.raises(build_rom.BuildError, match=label):
        build_rom.build_image(
            target.stock_image.data, rom="JK08A", profile=bad_profile
        )

    composed5 = bytearray(
        live_tuning_compose.compose(base=composed_base4, layout=layout).data
    )
    composed5[layout.configuration.start : layout.configuration.end] = bad_raw
    tampered_rom = bytes(jk08a_checksums.recalculate(composed5))

    with pytest.raises(
        runtime_endpoints.EndpointError,
        match="partial or unknown Live Tuning state",
    ):
        runtime_endpoints.require_coherent_live_tuning_endpoint(
            tampered_rom,
            target.live_tuning_layout,
            target.live_tuning_payloads,
            "tampered",
        )

    with pytest.raises(
        extract_calibration.ExtractionError,
        match="partial or unknown Live Tuning state",
    ):
        extract_calibration.extract(tampered_rom, rom="JK08A")

    with pytest.raises(
        preflash.PreflashError,
        match="partial or unknown Live Tuning state",
    ):
        preflash.check_image(tampered_rom, "JK08A")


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
        struct.pack(">16H", *(7000 + i * 50 + j * 10 for j in range(16)))
        for i in range(5)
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
    model.set_rom_bytes(0x0013CF90, b"\x99\xAA\xBB\xCC")
    model.set_rom_bytes(0x0013D090, b"\xDD\xEE\xFF\x00")
    model.set_rom_bytes(0x0013E190, b"\xA1\xB2\xC3\xD4")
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
        lt.require_1me3b_structural_config(
            replace(cfg, allowed_windows=lt.JK08A_ALLOWED_WINDOWS)
        )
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
        (3, 0x0013CF90, 0x2000, 4, b"\x99\xAA\xBB\xCC"),
        (4, 0x0013D090, 0x3000, 4, b"\xDD\xEE\xFF\x00"),
        (5, 0x0013E190, 0x3C00, 4, b"\xA1\xB2\xC3\xD4"),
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
    assert _reply(model, proto.build_map_prep(6, 0x0013C660, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(6, 0x3D00, 4))[1] == proto.Status.ERR_BOUNDS

    # Zero-divisor guards on direct scalars 0, 1, 2.
    assert _reply(model, proto.build_scalar_set(0, 0, 0, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(1, 0, 0, width=1))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(2, 0, 0, width=2))[1] == proto.Status.ERR_ARG

    # Scalar 7 (fuel-cut caps, 4 B at +0x00): sub_off in {0, 2}; reject sub_off=4.
    assert _reply(model, proto.build_scalar_set(7, 4, 0x1111, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(7, 2, 0x1D4C, width=2, seq=3))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[2:4] == b"\x1D\x4C"

    # Scalar 8 (throttle cut, 2 B at +0x28): sub_off==0, rejects sub_off=8, no secondary mirror.
    assert _reply(model, proto.build_scalar_set(8, 8, 0x1C20, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(8, 0, 0x1C20, width=2, seq=4))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[40:42] == b"\x1C\x20"
    assert bytes(model.throttle_runtime_mirror) == b"\x00\x00"

    # Scalar 9 (fuel-cut curves, 32 B at +0x04): sub_off in 0..30 step 2; reject odd/out-of-range.
    assert _reply(model, proto.build_scalar_set(9, 1, 0x1B58, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(9, 32, 0x1B58, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_scalar_set(9, 30, 0x1E00, width=2, seq=5))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[34:36] == b"\x1E\x00"

    # Isolated reverts restore only the targeted limiter.
    assert _reply(model, proto.build_scalar_revert(7))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[0:4] == model.ms_fuel_cut_caps[2]
    assert model.ms_limiter_shadow[34:36] == b"\x1E\x00"
    assert model.ms_limiter_shadow[40:42] == b"\x1C\x20"

    assert _reply(model, proto.build_scalar_revert(9))[1] == proto.Status.OK
    assert model.ms_limiter_shadow[4:36] == model.ms_fuel_cut_curves[2]
    assert model.ms_limiter_shadow[40:42] == b"\x1C\x20"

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
    assert _reply(no_mscf, proto.build_scalar_set(7, 0, 7400, width=2))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_scalar_set(8, 0, 7200, width=2))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_scalar_set(9, 0, 7000, width=2))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_scalar_revert(9))[1] == proto.Status.ERR_UNAVAILABLE
    assert _reply(no_mscf, proto.build_read(proto.READ_REGION_MS_LIMITERS, 0, 4))[1] == proto.Status.ERR_UNAVAILABLE


def test_1me3b_model_16k_pool_bounds_limiter_edge_cases_and_reverts():
    model = _make_1me3b_model(mscf_present=True, active_map_slot=2)
    _unlock(model)

    # 16 KiB pool upper bounds for LT_WRITE_SMALL.
    assert _reply(model, proto.build_write_small(0x3FFE, 0xCAFE, width=2, seq=1))[1] == proto.Status.OK
    assert model.pool[0x3FFE:0x4000] == b"\xCA\xFE"
    assert _reply(model, proto.build_write_small(0x3FFF, 0x5A, width=1, seq=2))[1] == proto.Status.OK
    assert model.pool[0x3FFF] == 0x5A
    assert _reply(model, proto.build_write_small(0x3FFF, 0x1234, width=2))[1] == proto.Status.ERR_ARG
    assert _reply(model, proto.build_write_small(0x4000, 0x01, width=1))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_write_small(0x4000, 0x0102, width=2))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_write_small(0x7FFE, 0x01, width=1))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_write_small(0x7FFE, 0x0102, width=2))[1] == proto.Status.ERR_BOUNDS

    # 16 KiB pool upper bounds for LT_READ(region=0).
    _, st_r0_ok, d_r0_ok = _reply(model, proto.build_read(proto.READ_REGION_POOL, 0x3FFE, 2))
    assert st_r0_ok == proto.Status.OK and d_r0_ok == b"\xCA\x5A\x00\x00"
    assert _reply(model, proto.build_read(proto.READ_REGION_POOL, 0x3FFE, 3))[1] == proto.Status.ERR_BOUNDS

    # 16 KiB pool upper bounds for LT_MAP_COMMIT (1024 B max slot at 0x3C00 vs 0x3C04).
    model.set_rom_bytes(0x0000A400, bytes((i & 0xFF) for i in range(1024)))
    assert _reply(model, proto.build_map_prep(0, 0x0000A400, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
    assert _reply(model, proto.build_map_commit(0, 0x3C04, 1024))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_map_prep(0, 0x0000A400, proto.MAP_FLAG_COPY_FLASH))[1] == proto.Status.OK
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
    assert _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 42, 3))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_MS_LIMITERS, 44, 1))[1] == proto.Status.ERR_BOUNDS

    _, st_r3_meta0, d_r3_meta0 = _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 128, 4))
    assert st_r3_meta0 == proto.Status.OK
    assert proto.parse_redirect_meta(d_r3_meta0) == (1024, proto.MAP_FLAG_COPY_FLASH, 1)
    _, st_r3_last, d_r3_last = _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 188, 4))
    assert st_r3_last == proto.Status.OK and proto.parse_redirect_meta(d_r3_last) == (0, 0, 0)
    assert _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 190, 4))[1] == proto.Status.ERR_BOUNDS
    assert _reply(model, proto.build_read(proto.READ_REGION_REDIRECT_TABLE, 192, 1))[1] == proto.Status.ERR_BOUNDS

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
    assert (
        composed.data[layout_1me3b.configuration.start : layout_1me3b.configuration.end]
        == lt.encode_config(lt.default_1me3b_config())
    )
    assert (
        composed.data[layout_1me3b.scalar_table.start : layout_1me3b.scalar_table.end]
        == lt.encode_scalar_table(lt.static_scalars_for_rom("1ME3B"))
    )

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
        live_tuning_compose.compose(
            base=composed_base_1me3b, layout=mismatched_can_layout
        )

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
