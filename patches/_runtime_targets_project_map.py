"""Map-switching layout projection for relocated runtime targets."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from patches import target_symbols
from patches._runtime_targets_render import (
    _bind_target_source,
    _projected_unit,
    _source_literals,
)
from patches._runtime_targets_types import (
    IGNITION_STATE_ADAPTER_SOURCE,
    IGNITION_STATE_FAMILY_NAMES,
    INTAKE_CVTC_TARGET_NAME,
    VQ37_MAP_VARIANTS,
    ZERO_SHA256,
    RuntimeTargetError,
)
from patches.can_telemetry import can_telemetry_layout
from patches.map_switching import map_switching_layout

if TYPE_CHECKING:
    from collections.abc import Mapping

    from patches import rom_address_profiles


def _project_unit_prototypes(
    profile: rom_address_profiles.AddressProfile,
    base: map_switching_layout.Layout,
) -> list[map_switching_layout.AssemblyUnit]:
    custom_sources = {
        "selector_host": "map-switching-jk08a-selector-host.s",
        "startup_wrapper": "map-switching-jk08a-startup-wrapper.s",
        "cruise_feedback_engine": "map-switching-jk08a-feedback-engine.s",
    }
    if profile.map_variant in VQ37_MAP_VARIANTS:
        custom_sources.update(
            {
                "lookup_adapters": "map-switching-vq37-adapters.s",
                "limiter_commit": "map-switching-vq37-limiter-commit.s",
            }
        )
    unit_prototypes = []
    for unit in base.assembly_units:
        prototype = replace(unit, source=custom_sources.get(unit.key, unit.source))
        if profile.map_variant in VQ37_MAP_VARIANTS and unit.key == "limiter_commit":
            prototype = replace(
                prototype,
                span=map_switching_layout.AddressRange(
                    unit.span.start,
                    0x000D36E0,
                    unit.span.key,
                ),
            )
        if profile.map_variant in VQ37_MAP_VARIANTS and unit.key == "lookup_adapters":
            prototype = replace(
                prototype,
                code_regions=tuple(
                    "idle_ignition_pool_2_adapter" if key == "cvtc_target_adapter" else key
                    for key in unit.code_regions
                ),
            )
        unit_prototypes.append(prototype)
    return unit_prototypes


def _project_code_regions(
    profile: rom_address_profiles.AddressProfile,
    base: map_switching_layout.Layout,
    cf_prof: rom_address_profiles.CruiseFreeProfile,
    ee_prof: rom_address_profiles.EepromPersistenceProfile,
) -> tuple[map_switching_layout.CodeRegion, ...]:
    delta = profile.rom_delta
    c_start = cf_prof.rom.start
    e_start = ee_prof.rom.start
    extension_region_bounds = {
        "startup_wrapper": (cf_prof.startup_wrapper.start, c_start + 0x620),
        "cruise_free_startup_init": (c_start + 0x020, c_start + 0x040),
        "stationary_rx_wrapper": (c_start + 0x040, c_start + 0x100),
        "cruise_free_step": (c_start + 0x100, c_start + 0x3A0),
        "cruise_free_ascd_enabled": (c_start + 0x3A0, c_start + 0x3E0),
        "cruise_free_feedback_ext": (c_start + 0x3E0, c_start + 0x4A0),
        "tach_180_wrapper": (c_start + 0x4A0, c_start + 0x4C0),
        "tach_1f9_wrapper": (c_start + 0x4C0, c_start + 0x4E0),
        "tach_override_apply": (c_start + 0x4E0, c_start + 0x5C0),
        "cruise_free_menu": (c_start + 0x620, c_start + 0x800),
        "eeprom_boot_restore": (e_start + 0x010, e_start + 0x130),
        "eeprom_warm_sync": (e_start + 0x130, e_start + 0x1A0),
        "eeprom_task_wrapper": (e_start + 0x1A0, e_start + 0x800),
    }
    code_regions = []
    for item in base.code_regions:
        if item.key in extension_region_bounds:
            start, end = extension_region_bounds[item.key]
            code_regions.append(
                replace(
                    item,
                    span=map_switching_layout.AddressRange(start, end, item.span.key),
                    entry=start,
                )
            )
            continue
        if profile.map_variant in VQ37_MAP_VARIANTS and item.key == "cvtc_target_adapter":
            code_regions.append(
                replace(
                    item,
                    key="idle_ignition_pool_2_adapter",
                    span=map_switching_layout.AddressRange(
                        item.span.start + delta,
                        item.span.end + delta,
                        "idle_ignition_pool_2_adapter",
                    ),
                    entry=item.entry + delta,
                )
            )
            continue
        target_end = (
            0x000D36E0
            if profile.map_variant in VQ37_MAP_VARIANTS and item.key == "limiter_commit"
            else item.span.end
        )
        code_regions.append(
            replace(
                item,
                span=map_switching_layout.AddressRange(
                    item.span.start + delta,
                    target_end + delta,
                    item.span.key,
                ),
                entry=item.entry + delta,
            )
        )
    if profile.map_variant == "dual-cvtc":
        extra = profile.extra_cvtc_storage
        if extra is None:
            raise RuntimeTargetError(f"{profile.rom}: missing extra_cvtc_storage")
        code_regions.append(
            map_switching_layout.CodeRegion(
                "secondary_cvtc_target_adapter",
                map_switching_layout.AddressRange(
                    extra.adapter.start,
                    extra.adapter.end,
                    "secondary_cvtc_target_adapter",
                ),
                extra.adapter.start,
            )
        )
    if profile.ignition_state_storage is not None:
        adapter = profile.ignition_state_storage.adapter
        code_regions.append(
            map_switching_layout.CodeRegion(
                "ignition_state_adapter",
                map_switching_layout.AddressRange(
                    adapter.start,
                    adapter.end,
                    "ignition_state_adapter",
                ),
                adapter.start,
            )
        )
    return tuple(code_regions)


def _project_assembly_units(
    profile: rom_address_profiles.AddressProfile,
    unit_prototypes: list[map_switching_layout.AssemblyUnit],
    source_texts: Mapping[str, str],
    payloads: Mapping[str, bytes] | None,
) -> tuple[map_switching_layout.AssemblyUnit, ...]:
    cf_prof = profile.cruise_free
    ee_prof = profile.eeprom_persistence
    if cf_prof is None or ee_prof is None:
        raise RuntimeTargetError(f"{profile.rom}: missing cruise_free or eeprom_persistence")
    delta = profile.rom_delta
    c_start = cf_prof.rom.start
    e_start = ee_prof.rom.start
    extension_unit_bounds = {
        "startup_wrapper": (cf_prof.startup_wrapper.start, c_start + 0x620),
        "cruise_free_selector": (c_start + 0x020, c_start + 0x3E0),
        "cruise_free_feedback": (c_start + 0x3E0, c_start + 0x5C0),
        "cruise_free_menu": (c_start + 0x620, c_start + 0x800),
        "eeprom_persistence": (e_start + 0x010, e_start + 0x800),
    }
    units = tuple(
        _projected_unit(
            unit,
            source_texts[unit.key],
            extension_unit_bounds.get(unit.key, (unit.span.start + delta, unit.span.end + delta)),
            payloads,
        )
        for unit in unit_prototypes
    )
    if profile.map_variant == "dual-cvtc":
        extra = profile.extra_cvtc_storage
        if extra is None:
            raise RuntimeTargetError(f"{profile.rom}: missing extra_cvtc_storage")
        secondary_proto = map_switching_layout.AssemblyUnit(
            key="secondary_cvtc_adapter",
            source="map-switching-secondary-cvtc-adapter.s",
            span=map_switching_layout.AddressRange(
                0x000D5000, 0x000D5040, "assembly.secondary_cvtc_adapter"
            ),
            fill=0xFF,
            language="SuperH:BE:32:SH-2A",
            expected_sha256=ZERO_SHA256,
            instruction_count=0,
            data_bytes=0,
            code_regions=("secondary_cvtc_target_adapter",),
        )
        units += (
            _projected_unit(
                secondary_proto,
                source_texts["secondary_cvtc_adapter"],
                (extra.adapter.start, extra.adapter.end),
                payloads,
            ),
        )
    if profile.ignition_state_storage is not None:
        adapter = profile.ignition_state_storage.adapter
        state_proto = map_switching_layout.AssemblyUnit(
            key="ignition_state_adapter",
            source=IGNITION_STATE_ADAPTER_SOURCE,
            span=map_switching_layout.AddressRange(
                adapter.start - delta,
                adapter.end - delta,
                "assembly.ignition_state_adapter",
            ),
            fill=0xFF,
            language="SuperH:BE:32:SH-2A",
            expected_sha256=ZERO_SHA256,
            instruction_count=0,
            data_bytes=0,
            code_regions=("ignition_state_adapter",),
        )
        units += (
            _projected_unit(
                state_proto,
                source_texts["ignition_state_adapter"],
                (adapter.start, adapter.end),
                payloads,
            ),
        )
    return units


def _project_dual_cvtc_families(
    profile: rom_address_profiles.AddressProfile,
    base: map_switching_layout.Layout,
) -> tuple[map_switching_layout.Family, ...]:
    extra = profile.extra_cvtc_storage
    if extra is None:
        raise RuntimeTargetError(f"{profile.rom}: missing extra_cvtc_storage")
    delta = profile.rom_delta
    ram_delta = profile.ram_delta
    target_families = profile.map_family_by_key
    families = []
    for family in base.families:
        key = "intake_cvtc_target" if family.key == "exhaust_cvtc_target" else family.key
        canonical_address = target_families[key]
        families.append(
            replace(
                family,
                key=key,
                name=(
                    INTAKE_CVTC_TARGET_NAME if family.key == "exhaust_cvtc_target" else family.name
                ),
                canonical_address=canonical_address,
                copies=tuple(address + delta for address in family.copies),
                pointer_table=family.pointer_table + delta,
                stock_container_start=canonical_address - family.selected_offset,
                shadow_start=(
                    None if family.shadow_start is None else family.shadow_start + ram_delta
                ),
                runtime_shadow_address=(
                    None
                    if family.runtime_shadow_address is None
                    else profile.map_symbol_by_key["throttle_runtime"]
                ),
            )
        )
    exhaust = base.family_by_key["exhaust_cvtc_target"]
    exhaust_address = target_families["exhaust_cvtc_target"]
    families.append(
        replace(
            exhaust,
            key="exhaust_cvtc_target",
            canonical_address=exhaust_address,
            copies=extra.copies,
            pointer_table=extra.pointer_table,
            stock_container_start=exhaust_address,
            adapter="secondary_cvtc_target_adapter",
        )
    )
    return tuple(families)


def _project_vq37_families(
    profile: rom_address_profiles.AddressProfile,
    base: map_switching_layout.Layout,
) -> tuple[map_switching_layout.Family, ...]:
    delta = profile.rom_delta
    ram_delta = profile.ram_delta
    target_families = profile.map_family_by_key
    storage_keys = {
        "idle_ignition_timing_alternate": "rev_limit_fuel_cut",
        "fuel_compensation_main_alternate": "exhaust_cvtc_target",
    }
    source_keys = {
        "over_run_fuel_hold": "over_run_fuel_hold",
        "over_run_fuel_cut": "over_run_fuel_cut",
        "over_run_fuel_restore": "over_run_fuel_restore",
        "over_run_fuel_intermediate_restore": "over_run_fuel_intermediate_restore",
        "ignition_surface_hot": "high_octane_timing_state",
        "ignition_surface_cold": "high_detonation_timing_state",
        "cold_idle_ignition_timing": "cold_idle_ignition_timing",
        "idle_ignition_timing_default": "idle_ignition_timing",
        "idle_ignition_timing_alternate": "idle_ignition_timing",
        "fuel_compensation_main_default": "fuel_compensation_main",
        "fuel_compensation_main_alternate": "fuel_compensation_main",
    }
    # The executed VQ37 ignition pair has no canonical counterpart; it
    # reuses the geometry and storage of the two canonical 16x16 ignition
    # families and is named by the selector arm that reaches it.
    family_names = {
        "ignition_surface_hot": "Ignition Timing Surface - Hot",
        "ignition_surface_cold": "Ignition Timing Surface - Cold",
    }
    families = []
    for key, source_key in source_keys.items():
        source = base.family_by_key[source_key]
        storage = base.family_by_key[storage_keys.get(key, source_key)]
        canonical_address = target_families[key]
        families.append(
            replace(
                source,
                key=key,
                name=family_names.get(
                    key,
                    f"{source.name} - {key.rsplit('_', 1)[-1].title()}",
                ),
                canonical_address=canonical_address,
                copies=tuple(address + delta for address in storage.copies),
                pointer_table=storage.pointer_table + delta,
                stock_container_start=canonical_address,
                adapter=(
                    "idle_ignition_pool_2_adapter"
                    if key == "idle_ignition_timing_alternate"
                    else source.adapter
                ),
            )
        )
    if profile.ignition_state_storage is not None:
        for item in profile.ignition_state_storage.families:
            state_address = target_families[item.key]
            families.append(
                map_switching_layout.Family(
                    key=item.key,
                    group="ignition",
                    name=IGNITION_STATE_FAMILY_NAMES[item.key],
                    canonical_address=state_address,
                    width=8,
                    height=8,
                    storage_type="uint8",
                    access_kind="adapter",
                    adapter="ignition_state_adapter",
                    copy_alignment=64,
                    copies=item.copies,
                    pointer_table=item.pointer_table,
                    stock_container_start=state_address,
                    stock_container_size=64,
                    selected_offset=0,
                    shadow_start=None,
                    runtime_shadow_address=None,
                )
            )
    throttle = base.family_by_key["rev_limit_throttle_cut"]
    throttle_address = target_families["rev_limit_throttle_cut"]
    fuel_shadow_start = base.ram.fuel_cut_shadow.start + ram_delta
    throttle_shadow_start = base.ram.throttle_shadow.start + ram_delta + 0x18
    families.extend(
        (
            map_switching_layout.Family(
                key="rev_limit_fuel_cut_caps",
                group="rev_limiter",
                name="Engine Speed Limit - Fuel Cut Caps",
                canonical_address=target_families["rev_limit_fuel_cut_caps"],
                width=2,
                height=1,
                storage_type="uint16",
                access_kind="ram_shadow",
                adapter=None,
                copy_alignment=4,
                copies=tuple(
                    address + delta
                    for address in (
                        0x000D24F4,
                        0x000D24F8,
                        0x000D24FC,
                        0x000D353C,
                    )
                ),
                pointer_table=0x000D22EC + delta,
                stock_container_start=target_families["rev_limit_fuel_cut_caps"],
                stock_container_size=4,
                selected_offset=0,
                shadow_start=fuel_shadow_start,
                runtime_shadow_address=None,
            ),
            map_switching_layout.Family(
                key="rev_limit_fuel_cut_curves",
                group="rev_limiter",
                name="Engine Speed Limit - Fuel Cut Curves",
                canonical_address=target_families["rev_limit_fuel_cut_curves"],
                width=8,
                height=2,
                storage_type="uint16",
                access_kind="ram_shadow",
                adapter=None,
                copy_alignment=32,
                copies=tuple(
                    address + delta
                    for address in (
                        0x000D36E0,
                        0x000D3700,
                        0x000D3720,
                        0x000D3740,
                    )
                ),
                pointer_table=0x000D4068 + delta,
                stock_container_start=target_families["rev_limit_fuel_cut_curves"],
                stock_container_size=32,
                selected_offset=0,
                shadow_start=fuel_shadow_start + 4,
                runtime_shadow_address=None,
            ),
            replace(
                throttle,
                canonical_address=throttle_address,
                copies=tuple(address + delta for address in throttle.copies),
                pointer_table=throttle.pointer_table + delta,
                stock_container_start=throttle_address,
                stock_container_size=throttle.byte_length,
                selected_offset=0,
                shadow_start=throttle_shadow_start,
                runtime_shadow_address=None,
            ),
        )
    )
    return tuple(families)


def _project_extensions(
    profile: rom_address_profiles.AddressProfile,
    base: map_switching_layout.Layout,
    cf_prof: rom_address_profiles.CruiseFreeProfile,
    ee_prof: rom_address_profiles.EepromPersistenceProfile,
    can_return_pc: int,
) -> tuple[
    map_switching_layout.CruiseFreeLayout,
    map_switching_layout.EepromPersistenceLayout,
]:
    if base.cruise_free is None or base.eeprom_persistence is None:
        raise RuntimeTargetError("canonical map layout lacks cruise_free or eeprom_persistence")
    c_start = cf_prof.rom.start
    e_start = ee_prof.rom.start
    map_symbols = profile.map_symbol_by_key
    cruise_free_layout = map_switching_layout.CruiseFreeLayout(
        config=map_switching_layout.AddressRange(
            c_start, c_start + 0x20, "cruise_free.configuration"
        ),
        default_configuration=base.cruise_free.default_configuration,
        ram=map_switching_layout.AddressRange(
            cf_prof.ram.start, cf_prof.ram.end, "cruise_free.ram"
        ),
        rpm_fine_address=map_symbols["rpm_fine_address"],
        rpm_coarse_address=map_symbols["rpm_coarse_address"],
        brake_address=map_symbols["brake_address"],
        brake_mask=cf_prof.brake_mask,
        app1_address=map_symbols["app1_address"],
        app2_address=map_symbols["app2_address"],
        port_state_address=map_symbols["port_state_address"],
        port_ready_mask=cf_prof.port_ready_mask,
        hcan1_state_address=map_symbols["hcan1_state_address"],
        hcan1_init_mask=cf_prof.hcan1_init_mask,
        rx_state_address=map_symbols["rx_state_address"],
        rx_new_frame_mask=cf_prof.rx_new_frame_mask,
        rx_raw_speed_address=map_symbols["rx_raw_speed_address"],
        mil_byte_address=map_symbols["mil_byte_address"],
        mil_mask=cf_prof.mil_mask,
        tach_180_payload_address=map_symbols["tach_180_payload_address"],
        tach_1f9_payload_address=map_symbols["tach_1f9_payload_address"],
        diagnostic_state_address=map_symbols["diagnostic_state"],
    )
    eeprom_layout = map_switching_layout.EepromPersistenceLayout(
        config=map_switching_layout.AddressRange(
            e_start, e_start + 0x10, "eeprom_persistence.configuration"
        ),
        default_configuration=base.eeprom_persistence.default_configuration,
        ram=map_switching_layout.AddressRange(
            ee_prof.ram.start, ee_prof.ram.end, "eeprom_persistence.ram"
        ),
        page_a_address=ee_prof.page_a_address,
        page_b_address=ee_prof.page_b_address,
        sci2_base_address=map_symbols["sci2_base_address"],
        pcdr_address=map_symbols["pcdr_address"],
        pcdr_cs_mask=ee_prof.pcdr_cs_mask,
        pldr_address=map_symbols["pldr_address"],
        pldr_ig_mask=ee_prof.pldr_ig_mask,
        stock_sci2_acquire=map_symbols["stock_sci2_acquire"],
        stock_sci2_release=map_symbols["stock_sci2_release"],
        stock_busy_address=map_symbols["stock_busy_address"],
        port_state_address=map_symbols["port_state_address"],
        shutdown_req_address=map_symbols["eeprom_shutdown_req_address"],
        shutdown_state_address=map_symbols["eeprom_shutdown_state_address"],
        reinit_mode_address=map_symbols["eeprom_reinit_mode_address"],
        vbat_address=map_symbols["vbat_address"],
        vbat_min_raw=ee_prof.vbat_min_raw,
        ig_on_mask=ee_prof.ig_on_mask,
        start_mask=ee_prof.start_mask,
        shutdown_req_mask=ee_prof.shutdown_req_mask,
        startup_cold_return_pc=ee_prof.startup_cold_return_pc,
        startup_warm_return_pc=ee_prof.startup_warm_return_pc,
        startup_shared_pointer=ee_prof.startup_shared_pointer,
        startup_can_return_pc=can_return_pc,
        telemetry_status_address=0xFFFF5E07 + profile.ram_delta,
    )
    return cruise_free_layout, eeprom_layout


def _project_map(
    profile: rom_address_profiles.AddressProfile,
    source_sha256: str,
    payloads: Mapping[str, bytes] | None = None,
) -> map_switching_layout.Layout:
    base = map_switching_layout.load_layout()
    can_base = can_telemetry_layout.load_layout()
    cf_prof = profile.cruise_free
    ee_prof = profile.eeprom_persistence
    if cf_prof is None or ee_prof is None:
        raise RuntimeTargetError(f"{profile.rom}: missing cruise_free or eeprom_persistence")
    delta = profile.rom_delta
    ram_delta = profile.ram_delta
    can_return_pc = (
        can_base.code_region_by_key["startup_wrapper"].entry + delta + 0x24
        if profile.capabilities.can_telemetry
        else 0
    )
    unit_prototypes = _project_unit_prototypes(profile, base)
    equ_header = target_symbols.render_equ_header(profile.rom)
    source_texts = {
        unit.key: _bind_target_source(
            profile.rom, unit.source, feature_key="map_switching", equ_header=equ_header
        )
        for unit in unit_prototypes
    }
    if profile.map_variant == "dual-cvtc":
        source_texts["secondary_cvtc_adapter"] = _bind_target_source(
            profile.rom,
            "map-switching-secondary-cvtc-adapter.s",
            feature_key="map_switching",
            equ_header=equ_header,
        )
    if profile.ignition_state_storage is not None:
        source_texts["ignition_state_adapter"] = _bind_target_source(
            profile.rom,
            IGNITION_STATE_ADAPTER_SOURCE,
            feature_key="map_switching",
            equ_header=equ_header,
        )

    code_regions = _project_code_regions(profile, base, cf_prof, ee_prof)
    units = _project_assembly_units(profile, unit_prototypes, source_texts, payloads)
    families = (
        _project_dual_cvtc_families(profile, base)
        if profile.map_variant == "dual-cvtc"
        else _project_vq37_families(profile, base)
    )
    hooks = tuple(
        map_switching_layout.Hook(
            key=item.key,
            address=item.address,
            width=4,
            stock=item.stock,
            replacement=item.replacement,
            purpose=f"Projected {item.key} binding for {profile.rom}.",
        )
        for item in profile.map_hooks
    )

    map_symbols = profile.map_symbol_by_key
    can_symbols = profile.can_symbol_by_key
    feedback = replace(
        base.feedback,
        config_record_address=can_symbols["feedback_config_record_address"],
        config_record=can_symbols["feedback_config_record_value"],
        serializer=map_symbols["feedback_serializer"],
        dispatch_literal=can_symbols["feedback_dispatch_literal"],
        serializer_payload_base_literal=can_symbols["feedback_payload_base_literal"],
        serializer_payload_base=can_symbols["feedback_payload_base"],
        payload_offset=can_symbols["feedback_payload_offset"],
        payload_start=(
            can_symbols["feedback_payload_base"] + can_symbols["feedback_payload_offset"]
        ),
        status_byte_address=map_symbols["feedback_status_byte"],
        phase_counts_address=base.feedback.phase_counts_address + delta,
        encoding_evidence=f"exact_{profile.map_variant}_serializer_target_binding",
    )
    vq37 = profile.map_variant in VQ37_MAP_VARIANTS
    fuel_shadow_start = base.ram.fuel_cut_shadow.start + ram_delta
    throttle_shadow_start = base.ram.throttle_shadow.start + ram_delta + (0x18 if vq37 else 0)
    ram = replace(
        base.ram,
        reservation=map_switching_layout.AddressRange(
            base.ram.reservation.start + ram_delta,
            base.ram.reservation.end + ram_delta,
            base.ram.reservation.key,
        ),
        selector=map_switching_layout.AddressRange(
            base.ram.selector.start + ram_delta,
            base.ram.selector.end + ram_delta,
            base.ram.selector.key,
        ),
        fuel_cut_shadow=map_switching_layout.AddressRange(
            fuel_shadow_start,
            fuel_shadow_start + 36 if vq37 else base.ram.fuel_cut_shadow.end + ram_delta,
            base.ram.fuel_cut_shadow.key,
        ),
        throttle_shadow=map_switching_layout.AddressRange(
            throttle_shadow_start,
            throttle_shadow_start + 2 if vq37 else base.ram.throttle_shadow.end + ram_delta,
            base.ram.throttle_shadow.key,
        ),
        throttle_selected_offset=(
            base.ram.throttle_selected_offset if profile.map_variant == "dual-cvtc" else 0
        ),
        stock_throttle_runtime=map_symbols.get("throttle_runtime", 0),
        extension=map_switching_layout.AddressRange(
            cf_prof.ram.start,
            ee_prof.ram.end,
            "ram.extension",
        ),
    )
    cruise_free_layout, eeprom_layout = _project_extensions(
        profile, base, cf_prof, ee_prof, can_return_pc
    )
    rom_extensions = (
        map_switching_layout.AddressRange(
            cf_prof.rom.start, cf_prof.rom.end, "claimed_rom_extension[0]"
        ),
        map_switching_layout.AddressRange(
            ee_prof.rom.start, ee_prof.rom.end, "claimed_rom_extension[1]"
        ),
    )
    sci2_anchors = (
        map_switching_layout.Anchor(
            key="stock_sci2_acquire_entry",
            address=map_symbols["stock_sci2_acquire"],
            width=2,
            value=ee_prof.acquire_entry_word,
            purpose=f"Exact {profile.rom} stock SCI2 acquire helper entry word.",
        ),
        map_switching_layout.Anchor(
            key="stock_sci2_release_entry",
            address=map_symbols["stock_sci2_release"],
            width=2,
            value=ee_prof.release_entry_word,
            purpose=f"Exact {profile.rom} stock SCI2 release helper entry word.",
        ),
    )
    base_anchors = (
        tuple(anchor for anchor in base.anchors if anchor.key == "startup_clear_start_stock")
        if profile.map_variant == "dual-cvtc"
        else ()
    )
    layout = replace(
        base,
        rom=profile.rom,
        source_sha256=source_sha256,
        free_rom=map_switching_layout.AddressRange(
            profile.free_rom.start, profile.free_rom.end, "free_rom"
        ),
        claimed_rom=map_switching_layout.AddressRange(
            profile.injected_rom.start,
            profile.injected_rom.end,
            "claimed_rom",
        ),
        ram=ram,
        feedback=feedback,
        code_regions=code_regions,
        assembly_units=units,
        anchors=base_anchors + sci2_anchors,
        hooks=hooks,
        families=families,
        variant=profile.map_variant,
        claimed_rom_extensions=rom_extensions,
        free_rom_extensions=rom_extensions,
        cruise_free=cruise_free_layout,
        eeprom_persistence=eeprom_layout,
        source_texts=tuple(sorted(source_texts.items())),
    )
    return replace(
        layout,
        source_literals=_source_literals(source_texts, layout.assembly_units),
    )
