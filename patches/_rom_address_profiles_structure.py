"""Structural validation of relocated ROM address profiles."""

from __future__ import annotations

from patches import can_telemetry_layout
from patches import can_telemetry_profile
from patches import map_switching_layout
from patches._rom_address_profiles_schema import (
    AddressProfileError,
    AddressRange,
    CAN_HOOK_KEYS,
    Capabilities,
    DUAL_CVTC_MAP_FAMILY_KEYS,
    EXTRA_CVTC_ADAPTER_CANONICAL,
    IGNITION_STATE_ADAPTER_CANONICAL,
    IGNITION_STATE_FAMILY_BYTES,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_MAP_VARIANTS,
    MAP_HOOK_KEYS_BY_VARIANT,
    SH7059_FAMILIES,
    VQ37_MAP_VARIANTS,
)


def _rebased(value, delta):
    return value + delta


def _map_family_sources(profile):
    if profile.map_variant == "dual-cvtc":
        result = {
            key: key
            for key in DUAL_CVTC_MAP_FAMILY_KEYS
            if key != "intake_cvtc_target"
        }
        result["intake_cvtc_target"] = "exhaust_cvtc_target"
        return result
    if profile.map_variant in VQ37_MAP_VARIANTS:
        return {
            "over_run_fuel_hold": "over_run_fuel_hold",
            "over_run_fuel_cut": "over_run_fuel_cut",
            "over_run_fuel_restore": "over_run_fuel_restore",
            "over_run_fuel_intermediate_restore": (
                "over_run_fuel_intermediate_restore"
            ),
            "ignition_surface_hot": "high_octane_timing_state",
            "ignition_surface_cold": "high_detonation_timing_state",
            "cold_idle_ignition_timing": "cold_idle_ignition_timing",
            "idle_ignition_timing_default": "idle_ignition_timing",
            "idle_ignition_timing_alternate": "idle_ignition_timing",
            "fuel_compensation_main_default": "fuel_compensation_main",
            "fuel_compensation_main_alternate": "fuel_compensation_main",
            "rev_limit_throttle_cut": "rev_limit_throttle_cut",
        }
    raise AddressProfileError(
        f"{profile.rom}: unsupported map variant {profile.map_variant!r}"
    )


def _validate_extra_storage(profile, telemetry_layout):
    extra = profile.extra_cvtc_storage
    if profile.map_variant != "dual-cvtc":
        if extra is not None:
            raise AddressProfileError(
                f"{profile.rom}: unexpected extra CVTC storage"
            )
        return
    if extra is None:
        raise AddressProfileError(
            f"{profile.rom}: missing extra CVTC storage"
        )
    expected_extra_start = (
        telemetry_layout.reserved_rom.start + profile.rom_delta
        if profile.capabilities.can_telemetry
        else _rebased(EXTRA_CVTC_ADAPTER_CANONICAL, profile.rom_delta)
    )
    if extra.adapter.start != expected_extra_start:
        raise AddressProfileError(
            f"{profile.rom}: extra exhaust adapter does not start at the "
            "future reserve"
        )
    extra_ranges = [
        extra.adapter,
        AddressRange(extra.pointer_table, extra.pointer_table + 20),
        *(AddressRange(address, address + 0x100) for address in extra.copies),
    ]
    for span in extra_ranges:
        if not profile.injected_rom.contains(span):
            raise AddressProfileError(
                f"{profile.rom}: extra exhaust storage lies outside injected ROM"
            )
    for index, left in enumerate(extra_ranges):
        for right in extra_ranges[index + 1 :]:
            if left.overlaps(right):
                raise AddressProfileError(
                    f"{profile.rom}: extra exhaust storage overlaps"
                )


def _validate_ignition_state_storage(profile):
    storage = profile.ignition_state_storage
    if profile.map_variant not in IGNITION_STATE_MAP_VARIANTS:
        if storage is not None:
            raise AddressProfileError(
                f"{profile.rom}: unexpected ignition state storage"
            )
        return
    if storage is None:
        raise AddressProfileError(
            f"{profile.rom}: missing ignition state storage"
        )
    if storage.adapter.start != _rebased(
        IGNITION_STATE_ADAPTER_CANONICAL, profile.rom_delta
    ):
        raise AddressProfileError(
            f"{profile.rom}: ignition state adapter does not follow the "
            "fuel-cut coordinator wrapper"
        )
    ranges = storage.ranges
    for span in ranges:
        if not profile.injected_rom.contains(span):
            raise AddressProfileError(
                f"{profile.rom}: ignition state storage lies outside "
                "injected ROM"
            )
    for index, left in enumerate(ranges):
        for right in ranges[index + 1 :]:
            if left.overlaps(right):
                raise AddressProfileError(
                    f"{profile.rom}: ignition state storage overlaps"
                )


def _validate_map_bindings(profile, map_layout):
    family = profile.map_family_by_key
    canonical_families = map_layout.family_by_key
    spans = []
    for key, source_key in _map_family_sources(profile).items():
        source = canonical_families[source_key]
        span = AddressRange(family[key], family[key] + source.byte_length)
        if span.end > profile.rom_size:
            raise AddressProfileError(f"{profile.rom}.{key}: map exceeds ROM")
        spans.append(span)
    if profile.map_variant in VQ37_MAP_VARIANTS:
        for key, byte_length in (
            ("rev_limit_fuel_cut_caps", 4),
            ("rev_limit_fuel_cut_curves", 32),
        ):
            address = family[key]
            span = AddressRange(address, address + byte_length)
            if span.end > profile.rom_size:
                raise AddressProfileError(
                    f"{profile.rom}.{key}: map exceeds ROM"
                )
            spans.append(span)
    if profile.map_variant in IGNITION_STATE_MAP_VARIANTS:
        for key in IGNITION_STATE_FAMILY_KEYS:
            span = AddressRange(
                family[key], family[key] + IGNITION_STATE_FAMILY_BYTES
            )
            if span.end > profile.rom_size:
                raise AddressProfileError(
                    f"{profile.rom}.{key}: map exceeds ROM"
                )
            spans.append(span)
    for index, left in enumerate(spans):
        for right in spans[index + 1 :]:
            if left.overlaps(right):
                raise AddressProfileError(f"{profile.rom}: stock maps overlap")

    code = map_layout.code_region_by_key
    rom_delta = profile.rom_delta
    ram_delta = profile.ram_delta
    common = {
        "selector_host_call": _rebased(code["selector_host"].entry, rom_delta),
        "startup_initializer": profile.cruise_free.startup_wrapper.start,
        "overrun_cut_lookup": _rebased(
            code["full_dfco_adapter"].entry, rom_delta
        ),
        "overrun_restore_lookup": _rebased(
            code["full_dfco_adapter"].entry, rom_delta
        ),
        "cruise_feedback_serializer": _rebased(
            code["cruise_feedback_wrapper"].entry, rom_delta
        ),
        "stationary_rx_dispatch": profile.cruise_free.rom.start + 0x40,
        "tach_180_serializer": profile.cruise_free.rom.start + 0x4A0,
        "tach_1f9_serializer": profile.cruise_free.rom.start + 0x4C0,
        "eeprom_periodic_task": profile.eeprom_persistence.rom.start + 0x1A0,
    }
    if profile.map_variant == "dual-cvtc":
        extra = profile.extra_cvtc_storage
        expected = common | {
            "ignition_lookup_knock": _rebased(
                code["ignition_adapter"].entry, rom_delta
            ),
            "ignition_lookup_primary_a": _rebased(
                code["ignition_adapter"].entry, rom_delta
            ),
            "ignition_lookup_primary_b": _rebased(
                code["ignition_adapter"].entry, rom_delta
            ),
            "fuel_compensation_lookup_startup": _rebased(
                code["fuel_compensation_adapter"].entry, rom_delta
            ),
            "fuel_compensation_lookup_runtime": _rebased(
                code["fuel_compensation_adapter"].entry, rom_delta
            ),
            "intake_cvtc_target_lookup": _rebased(
                code["cvtc_target_adapter"].entry, rom_delta
            ),
            "exhaust_cvtc_target_lookup": extra.adapter.start,
            "rev_fuel_cut_base": _rebased(
                map_layout.ram.fuel_cut_shadow.start, ram_delta
            ),
            "rev_throttle_cluster_base": _rebased(
                map_layout.ram.throttle_shadow.start, ram_delta
            ),
            "rev_throttle_scalar_base": _rebased(
                map_layout.ram.throttle_shadow.start
                + map_layout.ram.throttle_selected_offset,
                ram_delta,
            ),
            "idle_ignition_lookup": _rebased(
                code["idle_ignition_adapter"].entry, rom_delta
            ),
        }
    else:
        expected = common | {
            **{
                key: _rebased(code["ignition_adapter"].entry, rom_delta)
                for key in MAP_HOOK_KEYS_BY_VARIANT[profile.map_variant]
                if key.startswith("ignition_lookup_")
            },
            "fuel_compensation_lookup_startup": _rebased(
                code["fuel_compensation_adapter"].entry, rom_delta
            ),
            "fuel_compensation_lookup_runtime": _rebased(
                code["fuel_compensation_adapter"].entry, rom_delta
            ),
            "idle_ignition_lookup_pool_1": _rebased(
                code["idle_ignition_adapter"].entry, rom_delta
            ),
            "idle_ignition_lookup_pool_2": _rebased(
                code["cvtc_target_adapter"].entry, rom_delta
            ),
            "rev_fuel_cut_caps_base": _rebased(
                map_layout.ram.fuel_cut_shadow.start, ram_delta
            ),
            "rev_throttle_scalar_base": _rebased(
                map_layout.ram.throttle_shadow.start + 0x18, ram_delta
            ),
        }
        fuel_curve_shadow = _rebased(
            map_layout.ram.fuel_cut_shadow.start + 4, ram_delta
        )
        if profile.map_variant in IGNITION_STATE_MAP_VARIANTS:
            expected.update({
                "ignition_state_lookup": (
                    profile.ignition_state_storage.adapter.start
                ),
                "rev_fuel_cut_activation_curve_base": fuel_curve_shadow,
                "rev_fuel_cut_release_curve_base": fuel_curve_shadow + 0x10,
            })
            if profile.map_variant in map_switching_layout.FUSED_IGNITION_VARIANTS:
                expected["ignition_state_lookup_earlier"] = (
                    profile.ignition_state_storage.adapter.start
                )
        else:
            expected["rev_fuel_cut_curves_base"] = fuel_curve_shadow
            expected["rev_fuel_cut_release_cap_base"] = _rebased(
                map_layout.ram.fuel_cut_shadow.start + 2, ram_delta
            )
    for key, replacement in expected.items():
        binding = profile.map_hook_by_key[key]
        if binding.replacement != replacement or binding.base != binding.stock:
            raise AddressProfileError(f"{profile.rom}.{key}: map hook chain differs")


def _validate_can_bindings(profile, telemetry_layout):
    if profile.capabilities.can_telemetry:
        rom_delta = profile.rom_delta
        telemetry_code = telemetry_layout.code_region_by_key
        expected = {
            "coherent_snapshot_call": _rebased(
                telemetry_code["main_wrapper"].entry, rom_delta
            ),
            "knock_interval_latch": _rebased(
                telemetry_code["knock_wrapper"].entry, rom_delta
            ),
            "knock_margin_latch": _rebased(
                telemetry_code["knock_margin_wrapper"].entry, rom_delta
            ),
            "startup_state_clear": _rebased(
                telemetry_code["startup_wrapper"].entry, rom_delta
            ),
            "hcan1_sle1_vector": _rebased(
                telemetry_code["sle1_isr"].entry, rom_delta
            ),
            "hcan1_primary_init": _rebased(
                telemetry_code["hcan1_init_wrapper"].entry, rom_delta
            ),
            "hcan1_recovery_init": _rebased(
                telemetry_code["hcan1_init_wrapper"].entry, rom_delta
            ),
        }
        hooks = profile.can_hook_by_key
        for key, replacement in expected.items():
            if hooks[key].replacement != replacement:
                raise AddressProfileError(
                    f"{profile.rom}.{key}: CAN replacement differs"
                )
        startup_base = profile.map_hook_by_key["startup_initializer"].replacement
        if hooks["startup_state_clear"].base != startup_base:
            raise AddressProfileError(f"{profile.rom}: CAN startup hook chain is open")
        for key in CAN_HOOK_KEYS - {"startup_state_clear"}:
            if hooks[key].base != hooks[key].stock:
                raise AddressProfileError(
                    f"{profile.rom}.{key}: unexpected CAN base hook"
                )
    if not profile.can_symbols:
        return

    symbols = profile.can_symbol_by_key
    if profile.telemetry_completion_variant != "mailbox26-tail-chain":
        raise AddressProfileError(
            f"{profile.rom}: unsupported telemetry completion variant "
            f"{profile.telemetry_completion_variant!r}"
        )
    mailbox_index = symbols["mailbox_index"]
    if (
        not 16 <= mailbox_index <= 31
        or mailbox_index in {27, 28, 29, 30}
    ):
        raise AddressProfileError(
            f"{profile.rom}: telemetry mailbox_index {mailbox_index} must be "
            "a non-diagnostic mailbox in HCAN1 group 16..31"
        )
    if profile.capabilities.can_telemetry:
        control_mailbox = dict(telemetry_layout.control_mailbox_overrides).get(
            profile.rom, telemetry_layout.control_mailbox
        )
        if mailbox_index == control_mailbox:
            raise AddressProfileError(
                f"{profile.rom}: telemetry mailbox_index {mailbox_index} "
                "conflicts with control mailbox"
            )
    mailbox_data = 0xFFFFD900 + mailbox_index * 0x20 + 8
    mailbox_mask = 1 << (mailbox_index - 16)
    feedback_record = (
        0xA308AA20
        if profile.family in SH7059_FAMILIES
        else 0x0308AA20
    )
    if (
        symbols["mailbox_data"] != mailbox_data
        or symbols["mailbox_mask"] != mailbox_mask
        or symbols["mailbox_record_stock"] != 0x05000000
        or symbols["occupied_mailbox_record_stock"] != 0x04000000
        or symbols["feedback_config_record_value"] != feedback_record
    ):
        raise AddressProfileError(f"{profile.rom}: mailbox contract differs")
    if (
        symbols["feedback_status_byte"]
        != profile.map_symbol_by_key["feedback_status_byte"]
        or symbols["feedback_status_byte"]
        != symbols["feedback_payload_base"]
        + symbols["feedback_payload_offset"]
        + 5
    ):
        raise AddressProfileError(f"{profile.rom}: feedback status binding differs")

    if not profile.capabilities.can_telemetry:
        return

    manifest = can_telemetry_profile.load_manifest()
    widths = {
        field.name: field.width
        for field in manifest.fields
        if field.kind == "ecu_ram"
    }
    telemetry = profile.telemetry_source_by_name
    telemetry_addresses = list(telemetry.values())
    if len(telemetry_addresses) != len(set(telemetry_addresses)):
        raise AddressProfileError(f"{profile.rom}: duplicate telemetry sources")
    if profile.family in SH7059_FAMILIES:
        lower_bound, upper_bound = 0xFFFE8000, 0xFFFF0000
    else:
        lower_bound, upper_bound = 0xFFFF0000, 0xFFFFC000
    for key, address in telemetry.items():
        span = AddressRange(address, address + widths[key])
        if (
            address < lower_bound
            or span.end > upper_bound
            or span.overlaps(profile.free_ram)
        ):
            raise AddressProfileError(
                f"{profile.rom}.{key}: telemetry source enters injected RAM"
            )
    if profile.telemetry_unavailable:
        active_reserved = AddressRange(
            telemetry_layout.ram.active_reserved.start + profile.ram_delta,
            telemetry_layout.ram.active_reserved.end + profile.ram_delta,
        )
        zero_width = max(widths[key] for key in profile.telemetry_unavailable)
        zero_span = AddressRange(
            profile.telemetry_zero_source,
            profile.telemetry_zero_source + zero_width,
        )
        if not active_reserved.contains(zero_span):
            raise AddressProfileError(
                f"{profile.rom}: unavailable telemetry zero source is not "
                "cleared runtime RAM"
            )
    elif profile.telemetry_zero_source is not None and profile.capabilities.can_telemetry:
        raise AddressProfileError(
            f"{profile.rom}: unexpected telemetry zero source"
        )


def _validate_structure(profile):
    contracts = {
        "dual-cvtc": (
            "sh7058_8mfk",
            0x100000,
            "mailbox26-tail-chain",
            Capabilities(True, False, False),
        ),
        "sh7059-1nd": (
            "sh7059_1nd",
            0x180000,
            "mailbox26-tail-chain",
            Capabilities(True, False, False),
        ),
        "sh7059-1me3b": (
            "sh7059_1me3b",
            0x180000,
            "mailbox26-tail-chain",
            Capabilities(True, False, False),
        ),
        "sh7059-1ek7a": (
            "sh7059_1ek7a",
            0x180000,
            "mailbox26-tail-chain",
            Capabilities(True, False, False),
        ),
        "sh7058-jk78": (
            "sh7058_jk78c",
            0x100000,
            "mailbox26-tail-chain",
            Capabilities(True, False, False),
        ),
    }
    family, rom_size, can_variant, capabilities = contracts[profile.map_variant]
    if profile.layout_source != "JK08A" or profile.family != family:
        raise AddressProfileError(
            f"{profile.rom}: unsupported runtime family or layout source"
        )
    if profile.rom_size != rom_size:
        raise AddressProfileError(f"{profile.rom}: unexpected ROM size")
    if profile.telemetry_completion_variant != can_variant:
        raise AddressProfileError(f"{profile.rom}: unsupported runtime variant")
    if profile.capabilities != capabilities:
        raise AddressProfileError(f"{profile.rom}: capability contract differs")
    if profile.rom_delta % 0x100 or profile.ram_delta % 0x100:
        raise AddressProfileError(
            f"{profile.rom}: ROM and RAM deltas must preserve 256-byte alignment"
        )

    map_layout = map_switching_layout.load_layout()
    telemetry_layout = can_telemetry_layout.load_layout()
    expected_rom_start = map_layout.free_rom.start + profile.rom_delta
    active_rom_end = (
        telemetry_layout.reserved_rom.start + profile.rom_delta
        if profile.capabilities.can_telemetry
        else telemetry_layout.owned_rom.start + profile.rom_delta
    )
    maximum_rom_end = telemetry_layout.owned_rom.end + profile.rom_delta
    expected_ram = AddressRange(
        map_layout.ram.reservation.start + profile.ram_delta,
        telemetry_layout.ram.reservation.end + profile.ram_delta,
    )
    if (
        profile.injected_rom.start != expected_rom_start
        or not active_rom_end <= profile.injected_rom.end <= maximum_rom_end
    ):
        raise AddressProfileError(
            f"{profile.rom}: injected ROM does not contain the active "
            "rebased layout or exceeds its canonical budget"
        )
    if profile.injected_ram != expected_ram:
        raise AddressProfileError(
            f"{profile.rom}: injected RAM does not match the rebased layout"
        )
    if not profile.free_rom.contains(profile.injected_rom):
        raise AddressProfileError(f"{profile.rom}: injected ROM is not audited free")
    if not profile.free_ram.contains(profile.injected_ram):
        raise AddressProfileError(f"{profile.rom}: injected RAM is not audited free")

    if profile.cruise_free is not None and profile.eeprom_persistence is not None:
        cf = profile.cruise_free
        ee = profile.eeprom_persistence
        if cf.rom.end > profile.rom_size or ee.rom.end > profile.rom_size:
            raise AddressProfileError(f"{profile.rom}: extension ROM exceeds image")
        if cf.rom.overlaps(ee.rom):
            raise AddressProfileError(
                f"{profile.rom}: cruise_free and eeprom_persistence ROM claims overlap"
            )
        for existing in (profile.injected_rom,):
            if cf.rom.overlaps(existing) or ee.rom.overlaps(existing):
                raise AddressProfileError(
                    f"{profile.rom}: extension ROM overlaps base injected ROM"
                )
        if cf.ram.end != ee.ram.start:
            raise AddressProfileError(
                f"{profile.rom}: cruise_free and eeprom_persistence RAM must be contiguous"
            )
        ext_ram = AddressRange(cf.ram.start, ee.ram.end)
        if not profile.free_ram.contains(ext_ram):
            raise AddressProfileError(
                f"{profile.rom}: extension RAM is outside audited free_ram"
            )
        if ext_ram.overlaps(profile.injected_ram):
            raise AddressProfileError(
                f"{profile.rom}: extension RAM overlaps base injected RAM"
            )

    _validate_extra_storage(profile, telemetry_layout)
    _validate_ignition_state_storage(profile)
    _validate_map_bindings(profile, map_layout)
    _validate_can_bindings(profile, telemetry_layout)
