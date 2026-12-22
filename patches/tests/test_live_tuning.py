"""Unit and integration tests for JK08A Live Tuning layout, composition, and patching."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

import pytest

from patches import (
    build_rom,
    extract_calibration,
    jk08a_checksums,
    preflash,
    runtime_endpoints,
    runtime_targets,
)
from patches import jk08a_runtime_reservations as reservations
from patches.can_telemetry import can_telemetry, can_telemetry_compose
from patches.live_tuning import apply_live_tuning, live_tuning_assembly, live_tuning_compose
from patches.live_tuning import live_tuning as lt
from patches.live_tuning import live_tuning_layout as lt_layout
from patches.rotational_idle import rotational_idle_compose


@pytest.fixture(scope="module")
def layout() -> lt_layout.Layout:
    return lt_layout.load_layout()


@pytest.fixture(scope="module")
def composed_base4() -> bytes:
    return rotational_idle_compose.compose(base=can_telemetry_compose.compose().data).data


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
    assert (
        layout.assembly_unit_by_key["hooks"].span.start,
        layout.assembly_unit_by_key["hooks"].span.end,
    ) == (
        0x000DA000,
        0x000DA300,
    )
    assert (
        layout.assembly_unit_by_key["wrappers"].span.start,
        layout.assembly_unit_by_key["wrappers"].span.end,
    ) == (
        0x000DA300,
        0x000DA600,
    )
    assert (
        layout.assembly_unit_by_key["protocol"].span.start,
        layout.assembly_unit_by_key["protocol"].span.end,
    ) == (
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

    def _with_hook(idx: int, new_hook: Any) -> lt_layout.Layout:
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
                *layout.assembly_units[1:],
            ),
        ),
        replace(
            layout,
            assembly_units=(
                replace(layout.assembly_units[0], instruction_count=0),
                *layout.assembly_units[1:],
            ),
        ),
        replace(
            layout,
            payloads_ready=False,
            assembly_units=(
                replace(layout.assembly_units[0], instruction_count=-1),
                *layout.assembly_units[1:],
            ),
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

    monkeypatch.setattr(
        reservations.rotational_idle_compose,
        "compose",
        lambda *_a, **_kw: SimpleNamespace(data=b"\xff" * 0x100000),
    )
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
        lt_layout.validate_assembled_blob(
            locked_unit, b"\x00" * unit.span.size, payloads_ready=True
        )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        lt_layout.validate_assembled_blob(
            locked_unit, b"\x00" * unit.span.size, payloads_ready=False
        )


@pytest.mark.parametrize(
    ("rom", "payloads_path"),
    (
        ("JK08A", live_tuning_assembly.DEFAULT_PAYLOADS),
        ("1ME3B", live_tuning_assembly.ME3B_PAYLOADS),
    ),
)
def test_assembly_sources_and_instruction_semantics(rom: str, payloads_path: Path):
    rom_layout = lt_layout.load_layout(rom)
    parsed = live_tuning_assembly.validate_assembly_sources(rom_layout)
    assert set(parsed) == set(rom_layout.assembly_unit_by_key)
    blobs = live_tuning_assembly.load_payloads(rom_layout)
    audit = live_tuning_assembly.validate_instruction_semantics(rom_layout, parsed, blobs)
    assert audit.instructions == rom_layout.assembled_instruction_count
    assert audit.instructions > 0
    assert live_tuning_assembly.render_payloads(rom_layout, blobs) == payloads_path.read_text(
        encoding="utf-8"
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
    assert composed.data[layout.configuration.start : layout.configuration.end] == lt.encode_config(
        lt.default_jk08a_config()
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
            live_tuning_compose.compose(base=composed_base4, layout=layout, scalar_table=bad_tbl)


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
    with pytest.raises(apply_live_tuning.PatchError, match="conflicts with stock HCAN1 mailbox"):
        apply_live_tuning.patch_image(colliding_rom)


# ---------------------------------------------------------------------------
# 2. Builder, Extraction, Upgrade, and Preflash Integration (5-Layer JK08A)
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
    #    extracts config, upgrades preserving both, and preflash qualifies byte-for-byte.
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
    tamper: Callable[[lt.LiveTuningConfig], lt.LiveTuningConfig],
):
    target = runtime_targets.load_runtime_target("JK08A")
    default_cfg = lt.default_jk08a_config()
    bad_cfg = tamper(default_cfg)
    bad_raw = lt.encode_config(bad_cfg)

    with pytest.raises(ValueError, match=label):
        lt.require_jk08a_structural_config(bad_cfg)

    with pytest.raises(ValueError, match=label):
        live_tuning_compose.compose(base=composed_base4, layout=layout, configuration=bad_cfg)

    bad_profile = replace(
        build_rom.builtin_profile("JK08A"),
        live_tuning=bad_cfg,
        live_tuning_explicit=True,
    )
    with pytest.raises(build_rom.BuildError, match=label):
        build_rom.build_image(target.stock_image.data, rom="JK08A", profile=bad_profile)

    composed5 = bytearray(live_tuning_compose.compose(base=composed_base4, layout=layout).data)
    composed5[layout.configuration.start : layout.configuration.end] = bad_raw
    tampered_rom = bytes(jk08a_checksums.recalculate(composed5))

    assert target.live_tuning_layout is not None
    assert target.live_tuning_payloads is not None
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
