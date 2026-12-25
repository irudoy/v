"""Extraction recognizes the current runtime and legacy Map Switching states.

Every case starts from a current builder output with the built-in profile and
turns it into a legacy Map Switching endpoint, an editor-edited runtime, or a
partial state.
"""

from dataclasses import replace
from functools import cache
from unittest import mock

import pytest
from romcore import rom_checksums

from patches import (
    apply_calibration,
    build_rom,
    extract_calibration,
    runtime_endpoints,
    runtime_targets,
)
from patches.can_telemetry import can_telemetry
from patches.launch_control import launch_control
from patches.map_switching import map_switching_cruise_free, map_switching_eeprom

pytestmark = pytest.mark.slow

EDITED_ROMS = ("JK08A", "JK00A")


@cache
def target(rom):
    return runtime_targets.load_runtime_target(rom)


@cache
def built(rom):
    return build_rom.build_image(target(rom).stock_image.data, source_name=f"{rom} stock").data


def closed(rom, data):
    return bytes(rom_checksums.recalculate(bytearray(data), target(rom).checksum_layout))


def extract(source, rom="JK08A"):
    return extract_calibration.extract(closed(rom, source), rom=rom)


def state(extraction):
    return dict(extraction.calibration.source[1:])


def without_live_tuning_layer(t, data):
    if t.live_tuning_layout is None:
        return bytes(data)
    cfg = t.live_tuning_layout.configuration
    if data[cfg.start : cfg.end] == bytes([0xFF]) * cfg.size:
        return bytes(data)
    return runtime_endpoints.strip_live_tuning_endpoint(
        data, t.live_tuning_layout, "current", t.checksum_layout
    )


def without_rotational_idle_layer(t, data):
    data = without_live_tuning_layer(t, data)
    if t.rotational_idle_layout is None:
        return bytes(data)
    cfg = t.rotational_idle_layout.configuration
    if data[cfg.start : cfg.end] == bytes([0xFF]) * cfg.size:
        return bytes(data)
    return runtime_endpoints.strip_rotational_idle_endpoint(
        data, t.rotational_idle_layout, "current", t.checksum_layout
    )


def without_telemetry(rom, data):
    t = target(rom)
    data = without_rotational_idle_layer(t, data)
    return runtime_endpoints.strip_telemetry_endpoint(
        data, t.telemetry_layout, "current", t.checksum_layout
    )


def without_rolling_layer(t, data):
    data = without_rotational_idle_layer(t, data)
    layout = t.launch_control_layout
    tel_owned = {
        item.address
        for item in t.telemetry_layout.hooks
        if int.from_bytes(
            data[item.address : item.address + item.width], t.telemetry_layout.byte_order
        )
        == item.replacement
    }
    source = bytearray(data)
    for span in (
        *layout.claimed_rom_ranges,
        layout.configuration,
        *layout.retired_configuration_spans,
    ):
        source[span.start : span.end] = bytes([0xFF]) * span.size
    for item in layout.hooks:
        if item.address not in tel_owned:
            source[item.address : item.address + item.width] = item.stock.to_bytes(
                item.width, layout.byte_order
            )
    for item in layout.diagnostics:
        source[item.pointer_address : item.pointer_address + 4] = item.stock.to_bytes(
            4, layout.byte_order
        )
    return source


def edited_runtime(rom, *, rolling=False, telemetry=False):
    """Return a current build whose settings an editor changed."""
    edited = bytearray(built(rom))
    if rolling:
        span = target(rom).launch_control_layout.configuration
        record = launch_control.Calibration.from_bytes(bytes(edited[span.start : span.end]))
        slots = list(record.slots)
        slots[1] = replace(slots[1], rolling_ki=3)  # Map 2 Ki.
        record = replace(
            record,
            stationary_enable_mask=0x02,
            rolling_enable_mask=0x02,
            rolling_min_speed=400,
            rolling_timeout_ticks=301,
            slots=tuple(slots),
        )
        edited[span.start : span.end] = record.to_bytes()
    if telemetry:
        layout = target(rom).telemetry_layout
        start = layout.configuration.start
        edited[start + 3] = 1  # Enable sampling after reset.
        edited[start + 6] = 7  # Snapshot divisor.
        edited[start + 8 : start + 10] = (0x6D0).to_bytes(2, "big")
        configuration = can_telemetry.Configuration.from_bytes(
            edited[start : layout.configuration.end]
        )
        record = layout.mailbox_record_address
        edited[record : record + 4] = configuration.mailbox_record()
    return closed(rom, edited)


def test_current_builder_output_is_the_current_runtime():
    extraction = extract(built("JK08A"))
    assert state(extraction) == {
        "map_switching": "current",
        "rolling_launch": "current",
        "can_telemetry": "current",
    }
    assert extraction.calibration.elements == ()
    assert extraction.rolling == build_rom.builtin_profile().calibration


def test_map_switching_endpoint_carries_no_settings():
    map_only = without_rolling_layer(target("JK08A"), without_telemetry("JK08A", built("JK08A")))
    extraction = extract(map_only)
    assert state(extraction) == {
        "map_switching": "current",
        "rolling_launch": "absent",
        "can_telemetry": "absent",
    }
    assert extraction.calibration.settings == ()
    assert extraction.calibration.elements == ()
    assert not extraction.has_profile


LEGACY_PRE_CF_SELECTOR_HOST = bytes.fromhex(
    "4f22d053400b0009d5526450e00534028b05e400d053400b0009a08b000984558800890b8801890188028b7b84548800"
    "8978e10630128975a078000961537104601220088b6e61537101661462146310e0063202896ae0643302896760638800"
    "89078801890188028b602338895ea00400096023203b88008b58d1386010e18020188b536063880089057301e0643302"
    "894c60338053d1306410710167106063880089038801890da02a0009607388208b40604388088b3de0018051e0018053"
    "a0380009607388088b306043880889318802891188208b29602388008926642374ffd020400b0009d51a604370018054"
    "e0018055a01e0009e0028051a01a0009607388028b1260438802891388088b0d7201e0063202890960238052e0018051"
    "a0080009e000805480558056e000805180528053d5076450d1096010e27f202924488901e280202b21004f26000b0009"
    "000d09d8ffff5d00ffff2a85ffff41aeffff2a84000d3660"
)
LEGACY_PRE_CF_STARTUP_WRAPPER = bytes.fromhex(
    "4f22d110e0002100d00d400b0009e400d00d400b00094f26000b0009ffffffffffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffff0002c648ffff5d00000d3660ffffffffffffffffffffffffffffffffffffffff"
)
LEGACY_PRE_CF_FEEDBACK_ENGINE = bytes.fromhex(
    "d5379271622d222889476323633c4219622c222889412338893f84556603880089368801890188028b37845467038800"
    "8933e106301289308456610cd4296040c98f6703606388018b02e040a0010009e000207b2400710160638801890c3132"
    "8b12845470ff200889178054e0018055e0008056000b000931228b05e0028055e0008056000b000960138056000b0009"
    "61537104601220088904e0008054805580568057000b0009ffffffffffffffffffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff5d00ffff3ada1414ffffffffffff"
    "ffffffffffffffffffffffffffffffff"
)


def legacy_pre_cruise_free_image():
    """Return a coherent pre-cruise-free JK08A build with valid checksums."""
    current = target("JK08A")
    map_layout = current.map_layout
    data = bytearray(without_rolling_layer(current, without_telemetry("JK08A", built("JK08A"))))
    for key, payload in (
        ("selector_host", LEGACY_PRE_CF_SELECTOR_HOST),
        ("startup_wrapper", LEGACY_PRE_CF_STARTUP_WRAPPER),
        ("cruise_feedback_engine", LEGACY_PRE_CF_FEEDBACK_ENGINE),
    ):
        unit = map_layout.assembly_unit_by_key[key]
        data[unit.span.start : unit.span.end] = payload
    for ext in map_layout.claimed_rom_extensions:
        data[ext.start : ext.end] = bytes([0xFF]) * ext.size
    for hook in map_layout.hooks:
        if hook.key in (
            runtime_endpoints.CRUISE_FREE_HOOK_KEYS | runtime_endpoints.EEPROM_HOOK_KEYS
        ):
            data[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
                hook.width, map_layout.byte_order
            )
    return closed("JK08A", data)


LEGACY_PRE_EEPROM_STARTUP_WRAPPER = bytes.fromhex(
    "4f22d110e0002100d00d400b0009e400d00d400b0009d00d400b00094f26000b0009ffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffff0002c648ffff5d00000d3660000d6820ffffffffffffffffffffffffffffffff"
)


def legacy_pre_eeprom_image():
    """Return a coherent Package 1 (cruise-free, pre-EEPROM) JK08A build."""
    map_layout = target("JK08A").map_layout
    data = bytearray(built("JK08A"))
    startup = map_layout.assembly_unit_by_key["startup_wrapper"]
    data[startup.span.start : startup.span.end] = LEGACY_PRE_EEPROM_STARTUP_WRAPPER
    ee_ext = map_layout.claimed_rom_extensions[-1]
    data[ee_ext.start : ee_ext.end] = bytes([0xFF]) * ee_ext.size
    for hook in map_layout.hooks:
        if hook.key in runtime_endpoints.EEPROM_HOOK_KEYS:
            data[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
                hook.width, map_layout.byte_order
            )
    return closed("JK08A", data)


@pytest.mark.parametrize("status_mask", (0x8F, 0x9F))
def test_state_6_feedback_engines_are_registered_map_endpoints(status_mask):
    map_layout = target("JK08A").map_layout
    engine = map_layout.assembly_unit_by_key["cruise_feedback_engine"]
    status_mask_immediate = engine.span.start + 0x41
    lamp_on_immediate = engine.span.start + 0x4B
    phase_counts = map_layout.feedback.phase_counts_address
    historical = bytearray(legacy_pre_cruise_free_image())
    assert historical[status_mask_immediate] == 0x8F
    assert historical[lamp_on_immediate] == 0x40
    assert historical[phase_counts : phase_counts + 2] == bytes((20, 20))
    historical[status_mask_immediate] = status_mask
    historical[lamp_on_immediate] = 0x60
    historical[phase_counts : phase_counts + 2] = bytes((30, 30))
    assert (
        build_rom.sha256(historical[engine.span.start : engine.span.end])
        in runtime_endpoints.HISTORICAL_FEEDBACK_ENGINE_SHA256
    )
    extraction = extract(historical)
    assert state(extraction)["map_switching"] == "current"
    assert extraction.map_switching is None
    assert extraction.calibration.elements == ()


def test_legacy_pre_cruise_free_map_endpoint_upgrades_cleanly():
    family = target("JK08A").map_layout.families[0]
    source = bytearray(legacy_pre_cruise_free_image())
    source[family.canonical_address] ^= 0x05
    upgraded = build_rom.upgrade_image(
        closed("JK08A", source),
        rom="JK08A",
        profile=build_rom.builtin_profile("JK08A"),
    )
    assert upgraded.data[family.canonical_address] == source[family.canonical_address]
    cf = target("JK08A").map_layout.cruise_free
    ee = target("JK08A").map_layout.eeprom_persistence
    assert upgraded.data[cf.config.start : cf.config.end] == cf.default_configuration
    assert upgraded.data[ee.config.start : ee.config.end] == ee.default_configuration


def test_legacy_pre_eeprom_map_endpoint_upgrades_cleanly():
    family = target("JK08A").map_layout.families[0]
    source = bytearray(legacy_pre_eeprom_image())
    source[family.canonical_address] ^= 0x07
    extraction = extract(closed("JK08A", source))
    assert state(extraction)["map_switching"] == "current"
    assert extraction.map_switching is not None
    assert extraction.map_switching_eeprom is None
    upgraded = build_rom.upgrade_image(closed("JK08A", source), rom="JK08A")
    assert upgraded.data[family.canonical_address] == source[family.canonical_address]
    ee = target("JK08A").map_layout.eeprom_persistence
    assert upgraded.data[ee.config.start : ee.config.end] == ee.default_configuration


def test_eeprom_profile_settings_round_trip_and_explicit_default_override():
    custom_ee = map_switching_eeprom.EepromPersistenceConfig(
        flags=0,
        write_delay_ticks=300,
        wip_timeout_ticks=15,
        max_retries_per_slot=4,
    )
    profile = replace(
        build_rom.builtin_profile("JK08A"),
        map_switching_eeprom=custom_ee,
    )
    built_custom = build_rom.build_image(
        target("JK08A").stock_image.data, rom="JK08A", profile=profile
    )
    extraction = extract_calibration.extract(built_custom.data, rom="JK08A")
    assert extraction.map_switching_eeprom == custom_ee
    raw_profile = extract_calibration.profile_bytes(extraction, "custom-ee")
    parsed = build_rom.parse_profile(raw_profile, "custom-ee.toml")
    assert parsed.map_switching_eeprom == custom_ee
    assert parsed.map_switching_eeprom_explicit
    default_ee = map_switching_eeprom.EepromPersistenceConfig()
    default_profile_text = (
        build_rom.profile_text(
            "restore-defaults",
            "JK08A",
            build_rom.builtin_profile("JK08A").calibration,
        )
        + "\n[map_switching]\neeprom_persistence = true\n"
    )
    parsed_default = build_rom.parse_profile(
        default_profile_text.encode("utf-8"), "restore-defaults.toml"
    )
    assert parsed_default.map_switching_eeprom_explicit
    upgraded = build_rom.upgrade_image(built_custom.data, rom="JK08A", profile=parsed_default)
    assert extract(upgraded.data).map_switching_eeprom == default_ee


@pytest.mark.parametrize(
    "damage",
    ("legacy-non-erased-cf", "legacy-cf-hook", "current-corrupt-cfg", "current-stock-hook"),
)
def test_mixed_legacy_and_cruise_free_map_state_is_rejected(damage):
    map_layout = target("JK08A").map_layout
    if damage.startswith("legacy-"):
        data = bytearray(legacy_pre_cruise_free_image())
        if damage == "legacy-non-erased-cf":
            unit = map_layout.assembly_unit_by_key["cruise_free_selector"]
            data[unit.span.start] = 0x00
        else:
            hook = next(h for h in map_layout.hooks if h.key == "stationary_rx_dispatch")
            data[hook.address : hook.address + 4] = hook.replacement.to_bytes(4, "big")
    else:
        data = bytearray(built("JK08A"))
        if damage == "current-corrupt-cfg":
            data[map_layout.cruise_free.config.start] = 0x00
        else:
            hook = next(h for h in map_layout.hooks if h.key == "stationary_rx_dispatch")
            data[hook.address : hook.address + 4] = hook.stock.to_bytes(4, "big")
    with pytest.raises(extract_calibration.ExtractionError, match="partial or unknown"):
        extract(data)


def test_cruise_free_profile_settings_round_trip_through_build_extract_and_apply():
    custom_cf = map_switching_cruise_free.CruiseFreeConfig(
        flags=(
            map_switching_cruise_free.FLAG_CRUISE_FREE_ENABLED
            | map_switching_cruise_free.FLAG_TACH_ALLOWED
            | map_switching_cruise_free.FLAG_MIL_ENABLED
        ),
        cancel_hold_ticks=15,
        menu_timeout_ticks=400,
        debounce_ticks=3,
    )
    profile = replace(build_rom.builtin_profile("JK08A"), map_switching=custom_cf)
    built_custom = build_rom.build_image(
        target("JK08A").stock_image.data, rom="JK08A", profile=profile
    )
    extraction = extract_calibration.extract(built_custom.data, rom="JK08A")
    assert extraction.map_switching == custom_cf
    raw_profile = extract_calibration.profile_bytes(extraction, "custom-cf")
    parsed = build_rom.parse_profile(raw_profile, "custom-cf.toml")
    assert parsed.map_switching == custom_cf
    applied = apply_calibration.apply(built_custom.data, extraction.calibration)
    assert applied.data == built_custom.data
    upgraded = build_rom.upgrade_image(built_custom.data, rom="JK08A")
    assert upgraded.profile.map_switching == custom_cf


def test_unregistered_feedback_engine_is_rejected():
    engine = target("JK08A").map_layout.assembly_unit_by_key["cruise_feedback_engine"]
    historical = bytearray(built("JK08A"))
    historical[engine.span.start + 0x4B] ^= 0x10
    with pytest.raises(extract_calibration.ExtractionError, match="cruise_feedback_engine differs"):
        extract(historical)


@pytest.mark.parametrize(
    ("component", "rom"),
    (("rolling_launch", "JK08A"), *(("can_telemetry", rom) for rom in EDITED_ROMS)),
)
def test_editor_settings_need_their_profile_or_an_explicit_replacement(rom, component):
    source = edited_runtime(
        rom,
        rolling=component == "rolling_launch",
        telemetry=component == "can_telemetry",
    )
    extraction = extract_calibration.extract(source, rom=rom)
    profile = build_rom.builtin_profile(target(rom).family)
    if component == "rolling_launch":
        assert extraction.rolling is not None
        assert extraction.rolling.stationary_enable_mask == 0x02
        assert extraction.rolling.rolling_enable_mask == 0x02
        assert extraction.rolling.rolling_min_speed == 400
        assert extraction.rolling.slots[1].rolling_ki == 3
        assert extraction.rolling.rolling_timeout_ticks == 301
        assert extraction.telemetry == profile.telemetry
    else:
        assert extraction.rolling == profile.calibration
        assert extraction.telemetry == can_telemetry.Configuration(True, 0x6D0, 7)
    assert extraction.calibration.elements == ()
    with pytest.raises(
        apply_calibration.ApplicationError,
        match=f"differ from the extracted settings: {component};",
    ):
        apply_calibration.apply(built(rom), extraction.calibration)


@pytest.mark.parametrize("rom", ("JK08A", "JK00A"))
def test_editor_enabling_only_map_1_travels_in_the_profile(rom):
    span = target(rom).launch_control_layout.configuration
    builtin = build_rom.builtin_profile(target(rom).family).calibration
    edited = bytearray(built(rom))
    assert edited[span.start : span.end] == builtin.to_bytes()
    assert builtin.stationary_enable_mask == 0 and builtin.rolling_enable_mask == 0
    edited[span.start + 5] |= 1  # stationary_enable_mask at offset 0x05.
    extraction = extract(edited, rom)
    assert extraction.rolling == replace(builtin, stationary_enable_mask=1)
    with pytest.raises(apply_calibration.ApplicationError, match="rolling_launch"):
        apply_calibration.apply(built(rom), extraction.calibration)


def _rolling_cases():
    layout = target("JK08A").launch_control_layout
    base = without_rotational_idle_layer(target("JK08A"), built("JK08A"))
    unknown_payload = bytearray(base)
    unknown_payload[layout.assembly_units[0].span.start] ^= 0x01
    partial_hook = bytearray(base)
    hook = layout.hooks[0]
    partial_hook[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
        hook.width, layout.byte_order
    )
    partial_did = bytearray(base)
    diagnostic = layout.diagnostics[0]
    partial_did[diagnostic.pointer_address : diagnostic.pointer_address + 4] = (
        diagnostic.stock.to_bytes(4, layout.byte_order)
    )
    invalid_configuration = bytearray(base)
    # A zero speed-window width (offset +0x20 in LCCF v1) is outside the record contract.
    invalid_configuration[layout.configuration.start + 0x20] = 0
    return {
        "unknown-payload": unknown_payload,
        "partial-hook": partial_hook,
        "partial-did": partial_did,
        "framed-invalid-configuration": invalid_configuration,
    }


@pytest.mark.parametrize(
    "case",
    (
        "unknown-payload",
        "partial-hook",
        "partial-did",
        "framed-invalid-configuration",
    ),
)
def test_partial_and_unknown_rolling_states_are_rejected(case):
    with pytest.raises(
        extract_calibration.ExtractionError,
        match="partial or unknown Rolling Launch state",
    ):
        extract(_rolling_cases()[case])


def test_partial_map_pointer_state_is_rejected():
    partial = bytearray(built("JK08A"))
    partial[target("JK08A").map_layout.families[0].pointer_table] ^= 1
    with pytest.raises(extract_calibration.ExtractionError, match="pointer table"):
        extract(partial)


@pytest.mark.parametrize("case", ("damaged-unit", "damaged-hook", "damaged-configuration"))
def test_partial_can_telemetry_states_are_rejected(case):
    layout = target("JK08A").telemetry_layout
    source = bytearray(without_live_tuning_layer(target("JK08A"), built("JK08A")))
    if case == "damaged-unit":
        source[layout.assembly_units[0].span.start] ^= 1
    elif case == "damaged-hook":
        hook = layout.hooks[0]
        source[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
            hook.width, layout.byte_order
        )
    else:
        source[layout.configuration.start] ^= 1
    with pytest.raises(
        extract_calibration.ExtractionError,
        match="partial or unknown CAN telemetry state",
    ):
        extract(source)


def test_occupied_telemetry_reserve_is_rejected_by_address():
    reserve = target("JK08A").telemetry_layout.reserved_rom.start
    source = bytearray(built("JK08A"))
    source[reserve] = 0
    with pytest.raises(
        extract_calibration.ExtractionError,
        match=f"change at {reserve:#x} is outside the calibration ranges",
    ):
        extract(source)


@pytest.mark.parametrize("rom", ("JK08A", "JK00C", "1ND0A"))
def test_historical_cruise_free_pair_extracts_upgrades_and_rejects_mixed(rom):
    runtime = target(rom)
    layout = runtime.map_layout
    assert rom in runtime_endpoints.HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM
    cf_sel = layout.assembly_unit_by_key["cruise_free_selector"]
    cf_fb = layout.assembly_unit_by_key["cruise_free_feedback"]

    base = bytearray(built(rom))
    prev_sel = bytearray(base[cf_sel.span.start : cf_sel.span.end])
    prev_fb = bytearray(base[cf_fb.span.start : cf_fb.span.end])
    prev_sel[0] ^= 0xFF
    prev_fb[0] ^= 0xFF
    pair = (runtime_endpoints.sha256(prev_sel), runtime_endpoints.sha256(prev_fb))

    predecessor = bytearray(base)
    predecessor[cf_sel.span.start : cf_sel.span.end] = prev_sel
    predecessor[cf_fb.span.start : cf_fb.span.end] = prev_fb
    predecessor_bytes = closed(rom, predecessor)

    mixed_sel_only = bytearray(base)
    mixed_sel_only[cf_sel.span.start : cf_sel.span.end] = prev_sel
    mixed_sel_bytes = closed(rom, mixed_sel_only)

    mixed_fb_only = bytearray(base)
    mixed_fb_only[cf_fb.span.start : cf_fb.span.end] = prev_fb
    mixed_fb_bytes = closed(rom, mixed_fb_only)

    patched_map = {
        **runtime_endpoints.HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM,
        rom: runtime_endpoints.HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM[rom] | {pair},
    }
    with mock.patch.object(runtime_endpoints, "HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM", patched_map):
        extracted = extract_calibration.extract(predecessor_bytes, rom=rom)
        assert extracted.map_switching == map_switching_cruise_free.CruiseFreeConfig()
        upgraded = build_rom.upgrade_image(predecessor_bytes, rom=rom)
        assert upgraded.data == built(rom)
        for mixed in (mixed_sel_bytes, mixed_fb_bytes):
            with pytest.raises(extract_calibration.ExtractionError, match="partial or unknown"):
                extract_calibration.extract(mixed, rom=rom)
