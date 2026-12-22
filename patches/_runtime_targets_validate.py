"""CAN telemetry projection and projected-binding validation for runtime targets."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from patches import ignition_literal_consumers, rom_address_profiles, target_symbols
from patches._runtime_targets_render import (
    _bind_target_source,
    _move_field_bits,
    _projected_unit,
    _render_relocated_telemetry_tables,
    _shift_range,
    _source_literals,
)
from patches._runtime_targets_types import (
    VQ37_MAP_VARIANTS,
    ZERO_SHA256,
    RuntimeTargetError,
)
from patches.can_telemetry import can_telemetry_layout
from patches.map_switching import map_switching_layout

if TYPE_CHECKING:
    from collections.abc import Mapping

    from patches._runtime_targets_types import RuntimeTarget


def _project_can(
    profile: rom_address_profiles.AddressProfile,
    source_sha256: str,
    *,
    payloads: Mapping[str, bytes] | None = None,
    rolling_stage_sha256: str = ZERO_SHA256,
    telemetry_stage_sha256: str = ZERO_SHA256,
) -> can_telemetry_layout.Layout:
    base = can_telemetry_layout.load_layout()
    can_symbols = profile.can_symbol_by_key
    mailbox_index = can_symbols["mailbox_index"]
    control_mailbox = dict(base.control_mailbox_overrides).get(profile.rom, base.control_mailbox)
    delta = profile.rom_delta
    ram_delta = profile.ram_delta
    equ_header = target_symbols.render_equ_header(profile.rom)
    source_texts: dict[str, str] = {}
    for unit in base.assembly_units:
        if unit.key == "tables":
            source_texts[unit.key] = _render_relocated_telemetry_tables(profile)
        else:
            source_texts[unit.key] = _bind_target_source(
                profile.rom, unit.source, equ_header=equ_header
            )
            if unit.key == "capture":
                source_texts[unit.key] = _move_field_bits(source_texts[unit.key], profile)
    code_regions = tuple(
        replace(
            item,
            span=_shift_range(item.span, delta),
            entry=item.entry + delta,
        )
        for item in base.code_regions
    )
    units = tuple(
        _projected_unit(
            unit,
            source_texts[unit.key],
            (unit.span.start + delta, unit.span.end + delta),
            payloads,
        )
        for unit in base.assembly_units
    )
    hooks = tuple(
        map_switching_layout.Hook(
            key=item.key,
            address=item.address,
            width=4,
            stock=item.base,
            replacement=item.replacement,
            purpose=f"Projected {item.key} binding for {profile.rom}.",
        )
        for item in profile.can_hooks
    )
    ram = replace(
        base.ram,
        proven_free=map_switching_layout.AddressRange(
            profile.free_ram.start, profile.free_ram.end, "ram.proven_free"
        ),
        lower_runtime_end=base.ram.lower_runtime_end + ram_delta,
        reservation=_shift_range(base.ram.reservation, ram_delta),
        active=_shift_range(base.ram.active, ram_delta),
        future=_shift_range(base.ram.future, ram_delta),
        state=_shift_range(base.ram.state, ram_delta),
        bank_a=_shift_range(base.ram.bank_a, ram_delta),
        bank_b=_shift_range(base.ram.bank_b, ram_delta),
        watch=_shift_range(base.ram.watch, ram_delta),
    )
    extra = profile.extra_cvtc_storage
    state_storage = profile.ignition_state_storage
    extra_end = (
        max(item.end for item in state_storage.ranges)
        if state_storage is not None
        else base.reserved_rom.start + delta + 0x80
        if profile.map_variant in VQ37_MAP_VARIANTS
        else base.reserved_rom.start + delta
        if extra is None
        else max(
            extra.adapter.end,
            extra.pointer_table + 20,
            *(address + 0x100 for address in extra.copies),
        )
    )
    layout = replace(
        base,
        rom=profile.rom,
        source_sha256=source_sha256,
        base_composition_sha256=rolling_stage_sha256,
        expected_composition_sha256=telemetry_stage_sha256,
        free_rom=map_switching_layout.AddressRange(
            profile.free_rom.start, profile.free_rom.end, "free_rom"
        ),
        owned_rom=map_switching_layout.AddressRange(
            base.owned_rom.start + delta,
            profile.injected_rom.end,
            "owned_rom",
        ),
        reserved_rom=map_switching_layout.AddressRange(
            extra_end, profile.injected_rom.end, "reserved_rom"
        ),
        configuration=_shift_range(base.configuration, delta),
        mailbox_record_address=can_symbols["mailbox_record_address"],
        mailbox_record_stock=can_symbols["mailbox_record_stock"],
        mailbox_index=mailbox_index,
        control_mailbox=control_mailbox,
        ram=ram,
        code_regions=code_regions,
        assembly_units=units,
        hooks=hooks,
        variant=profile.telemetry_completion_variant,
        source_texts=tuple(sorted(source_texts.items())),
    )
    return replace(
        layout,
        source_literals=_source_literals(source_texts, layout.assembly_units),
    )


def _validate_projected_hooks(
    target: RuntimeTarget,
    profile: rom_address_profiles.AddressProfile,
) -> None:
    actual_map_hooks = {
        item.key: (item.address, item.stock, item.replacement) for item in target.map_layout.hooks
    }
    expected_map_hooks = {
        item.key: (item.address, item.stock, item.replacement) for item in profile.map_hooks
    }
    if actual_map_hooks != expected_map_hooks:
        raise RuntimeTargetError(f"{target.rom}: projected map hooks differ")

    if target.rolling_layout is not None or target.rolling_payloads:
        raise RuntimeTargetError(f"{target.rom}: disabled Rolling Launch has runtime artifacts")

    if target.telemetry_layout is None:
        if target.telemetry_payloads:
            raise RuntimeTargetError(f"{target.rom}: disabled CAN telemetry has runtime artifacts")
        return

    actual_can_hooks = {
        item.key: (item.address, item.stock, item.replacement)
        for item in target.telemetry_layout.hooks
    }
    expected_can_hooks = {
        item.key: (item.address, item.base, item.replacement) for item in profile.can_hooks
    }
    if actual_can_hooks != expected_can_hooks:
        raise RuntimeTargetError(f"{target.rom}: projected CAN hooks differ")


def _validate_projected_allocations(
    target: RuntimeTarget,
    profile: rom_address_profiles.AddressProfile,
) -> None:
    can_symbols = profile.can_symbol_by_key
    allocation_differs = any(
        (
            target.map_layout.claimed_rom.start != profile.injected_rom.start,
            target.map_layout.claimed_rom.end != profile.injected_rom.end,
            target.map_layout.ram.reservation.start != profile.injected_ram.start,
            *(
                (
                    target.telemetry_layout.mailbox_record_address
                    != can_symbols["mailbox_record_address"],
                    target.telemetry_layout.mailbox_record_stock
                    != can_symbols["mailbox_record_stock"],
                )
                if target.telemetry_layout is not None
                else ()
            ),
        )
    )
    if profile.map_variant == "dual-cvtc":
        extra = profile.extra_cvtc_storage
        exhaust = target.map_layout.family_by_key["exhaust_cvtc_target"]
        allocation_differs = (
            allocation_differs
            or extra is None
            or exhaust.copies != extra.copies
            or exhaust.pointer_table != extra.pointer_table
        )
    if profile.ignition_state_storage is not None:
        projected = target.map_layout.family_by_key
        allocation_differs = allocation_differs or any(
            projected[item.key].copies != item.copies
            or projected[item.key].pointer_table != item.pointer_table
            for item in profile.ignition_state_storage.families
        )
    if profile.cruise_free is not None:
        cf = target.map_layout.cruise_free
        allocation_differs = allocation_differs or (
            cf is None
            or cf.config.start != profile.cruise_free.rom.start
            or cf.ram.start != profile.cruise_free.ram.start
            or cf.ram.end != profile.cruise_free.ram.end
            or target.map_layout.code_region_by_key["startup_wrapper"].entry
            != profile.cruise_free.startup_wrapper.start
        )
    if profile.eeprom_persistence is not None:
        ee = target.map_layout.eeprom_persistence
        allocation_differs = allocation_differs or (
            ee is None
            or ee.config.start != profile.eeprom_persistence.rom.start
            or ee.ram.start != profile.eeprom_persistence.ram.start
            or ee.ram.end != profile.eeprom_persistence.ram.end
        )
    if allocation_differs:
        raise RuntimeTargetError(f"{target.rom}: projected allocation bindings differ")


def _validate_projected_bindings(target: RuntimeTarget) -> None:
    """Bind a projected layout back to every authoritative profile row."""
    profile = rom_address_profiles.profile_for_rom(target.rom)
    family_addresses = {item.key: item.canonical_address for item in target.map_layout.families}
    if family_addresses != profile.map_family_by_key:
        raise RuntimeTargetError(f"{target.rom}: projected map-family bindings differ")

    _validate_projected_hooks(target, profile)
    _validate_projected_allocations(target, profile)

    if profile.map_variant in rom_address_profiles.GATED_IGNITION_MAP_VARIANTS:
        _validate_vq37_ignition_halves(target, profile)
    if profile.map_variant in map_switching_layout.FUSED_IGNITION_VARIANTS:
        _validate_state_dispatch_coordinator(target, profile)
    if profile.ignition_state_storage is not None:
        _validate_ignition_state_pool(target, profile)


def _aligned_literal_sites(data: bytes, value: int) -> list[int]:
    needle = value.to_bytes(4, "big")
    sites = []
    position = data.find(needle)
    while position != -1:
        if position % 4 == 0:
            sites.append(position)
        position = data.find(needle, position + 1)
    return sites


def _literal_loaders(data: bytes, site: int) -> list[int]:
    """Return every PC-relative long load that addresses one literal site."""
    loaders = []
    for address in range(max(0, site - 0x400), site, 2):
        word = int.from_bytes(data[address : address + 2], "big")
        if word & 0xF000 == 0xD000 and (address & ~3) + 4 + (word & 0xFF) * 4 == site:
            loaders.append(address)
    return loaders


def _validate_ignition_state_pool(
    target: RuntimeTarget,
    profile: rom_address_profiles.AddressProfile,
) -> None:
    """Bind state-family bases to their declared lookup-load/call relations.

    Fused coordinators permit multiple base pools only with positive paired consumers and
    both explicit lookup hooks. The 1ND binding requires one pool per family.
    Neither binding derives routine reachability from an address interval.
    """
    data = bytes(target.stock_image.data)
    if profile.map_variant in map_switching_layout.FUSED_IGNITION_VARIANTS:
        adapter = target.map_layout.code_region_by_key["ignition_state_adapter"].entry
        families = target.map_layout.family_by_key
        try:
            ignition_literal_consumers.require_state_hooks(profile, adapter)
            ignition_literal_consumers.paired_state_loads(
                data,
                tuple(
                    families[key].canonical_address
                    for key in rom_address_profiles.IGNITION_STATE_FAMILY_KEYS
                ),
                tuple(
                    profile.map_hook_by_key[key].address
                    for key in ("ignition_state_lookup", "ignition_state_lookup_earlier")
                ),
                rom=target.rom,
            )
        except ignition_literal_consumers.LiteralConsumerError as error:
            raise RuntimeTargetError(f"{target.rom}: {error}") from error
        return
    hook = profile.map_hook_by_key["ignition_state_lookup"]
    families = target.map_layout.family_by_key
    hook_loaders = set(_literal_loaders(data, hook.address))
    for key in rom_address_profiles.IGNITION_STATE_FAMILY_KEYS:
        sites = _aligned_literal_sites(data, families[key].canonical_address)
        loaders = _literal_loaders(data, sites[0]) if len(sites) == 1 else []
        if not loaders or any(item + 2 not in hook_loaders for item in loaders):
            raise RuntimeTargetError(
                f"{target.rom}.{key}: table base is not a single literal of the hooked lookup pool"
            )
    if hook.address not in _aligned_literal_sites(data, hook.stock):
        raise RuntimeTargetError(f"{target.rom}: ignition state lookup literal differs")


def _validate_state_dispatch_coordinator(
    target: RuntimeTarget,
    profile: rom_address_profiles.AddressProfile,
) -> None:
    """Bind every declared 16x16 literal and its positive call operands.

    Bit 3 selects the state-code dispatch. All aligned stock lookup literals
    require the same adapter and explicit byte-bound consumers, including
    those in the earlier region. These obligations do not establish routine
    reachability or exclude arbitrary computed consumers.
    """
    symbols = profile.map_symbol_by_key
    data = bytes(target.stock_image.data)
    if not data[symbols["ignition_coordinator_config_byte"]] & 0x08:
        raise RuntimeTargetError(
            f"{target.rom}: stock configuration gates the state-code ignition dispatch off"
        )
    try:
        ignition_literal_consumers.require_hooks(
            profile, target.map_layout.code_region_by_key["ignition_adapter"].entry
        )
        binding = ignition_literal_consumers.binding_for_rom(target.rom)
    except ignition_literal_consumers.LiteralConsumerError as error:
        raise RuntimeTargetError(f"{target.rom}: {error}") from error
    if tuple(_aligned_literal_sites(data, binding.lookup)) != binding.literals:
        raise RuntimeTargetError(
            f"{target.rom}: 16x16 ignition lookup literals differ from the hooked literals"
        )
    try:
        ignition_literal_consumers.require_consumers(data, rom=target.rom)
    except ignition_literal_consumers.LiteralConsumerError as error:
        raise RuntimeTargetError(f"{target.rom}: {error}") from error


def _validate_vq37_ignition_halves(
    target: RuntimeTarget,
    profile: rom_address_profiles.AddressProfile,
) -> None:
    """Bind the VQ37 ignition families to the executed coordinator half.

    Bit 5 of the stock configuration byte sends the ignition coordinator
    through its mode-selected half, whose two 16x16 surfaces are the ignition
    families. The hooked literals also serve the gated half; its three
    surfaces hold identical stock bytes and stay outside every family, so the
    adapter passes them through unchanged.
    """
    symbols = profile.map_symbol_by_key
    data = target.stock_image.data
    if not data[symbols["ignition_coordinator_config_byte"]] & 0x20:
        raise RuntimeTargetError(
            f"{target.rom}: stock configuration gates the mode-selected ignition half off"
        )
    families = target.map_layout.family_by_key
    size = families["ignition_surface_hot"].byte_length
    gated = [symbols[f"ignition_gated_surface_{index}"] for index in (1, 2, 3)]
    family_bases = {item.canonical_address for item in target.map_layout.families}
    if family_bases.intersection(gated):
        raise RuntimeTargetError(f"{target.rom}: a gated ignition surface is a map family")
    blocks = {bytes(data[base : base + size]) for base in gated}
    if len(blocks) != 1:
        raise RuntimeTargetError(f"{target.rom}: gated ignition surfaces differ in the stock image")
