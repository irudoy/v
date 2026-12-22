"""Projected relocated runtime patch emitter for the Architecture patch layer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tools.romviz.patch_layer_common import (
    ClaimedRange,
    DeferredHook,
    EdgeSpec,
    NodeSpec,
    PatchContext,
    _as_str,
    _find_stock_node,
    _hex,
    _humanize,
    _PatchLayerBuilder,
    projected_relocated_target,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches import rom_address_profiles, runtime_targets
    from patches.can_telemetry import can_telemetry_layout
    from patches.map_switching import map_switching_layout


def _emit_projected_code_and_units(
    builder: _PatchLayerBuilder,
    context: PatchContext,
    code_regions: Sequence[map_switching_layout.CodeRegion],
    assembly_units: Sequence[map_switching_layout.AssemblyUnit],
    *,
    extra_code_meta: Mapping[str, object] | None = None,
) -> None:
    unit_by_region: dict[str, map_switching_layout.AssemblyUnit] = {}
    for unit in assembly_units:
        for region_key in unit.code_regions:
            unit_by_region[region_key] = unit

    for region in code_regions:
        unit = unit_by_region.get(region.key)
        node_id = f"patch:{context.patch_id}:patch-code:{region.key}"
        full_label = f"{context.patch_label}: {_humanize(region.key)}"
        meta: dict[str, object] = {
            "entry": _hex(region.entry),
            "assembly": unit.source if unit is not None else "",
            "instructions": unit.instruction_count if unit is not None else "",
            "dataBytes": unit.data_bytes if unit is not None else "",
        }
        if extra_code_meta is not None:
            meta.update(extra_code_meta)
        builder.add_node(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-code",
                marker="injected",
                label=full_label,
                full_label=full_label,
                start=region.span.start,
                end=region.span.end,
                space="flash",
                description=f"Relocated SH-2E code region owned by {context.patch_label}.",
                address_object_ids=(node_id,),
                meta=meta,
            ),
        )
        builder.code_by_entry[region.entry] = node_id
        builder.code_by_patch_key[(context.patch_id, region.key)] = node_id

    for unit in assembly_units:
        if unit.code_regions:
            continue
        node_id = f"patch:{context.patch_id}:patch-data:assembly-{unit.key}"
        full_label = f"{context.patch_label}: {_humanize(unit.key)}"
        builder.add_flash_container(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                label=full_label,
                full_label=full_label,
                start=unit.span.start,
                end=unit.span.end,
                space="flash",
                description=f"Relocated Flash data unit owned by {context.patch_label}.",
                address_object_ids=(node_id,),
                meta={"assembly": unit.source, "dataBytes": unit.data_bytes},
            ),
        )


def _emit_projected_map_ram_and_subsystems(
    builder: _PatchLayerBuilder,
    map_layout: map_switching_layout.Layout,
    context: PatchContext,
) -> None:
    for ram_key, span, ram_label in (
        ("selector", map_layout.ram.selector, "Selector state"),
        ("fuel_cut_shadow", map_layout.ram.fuel_cut_shadow, "Fuel-cut shadow"),
        ("throttle_shadow", map_layout.ram.throttle_shadow, "Throttle-limit shadow"),
        ("extension", map_layout.ram.extension, "Runtime extension"),
    ):
        if span is None:
            continue
        builder.add_ram_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-ram-data:{ram_key}",
                kind="patch-ram-data",
                marker="injected",
                label=f"{context.patch_label}: {ram_label}",
                full_label=f"{context.patch_label}: {ram_label}",
                start=span.start,
                end=span.end,
                space="ram",
                description=f"Relocated runtime RAM allocation for {context.patch_label}.",
            ),
        )

    for sub_key, sub_label, sub_obj in (
        ("cruise_free", "Cruise-free configuration", map_layout.cruise_free),
        ("eeprom_persistence", "EEPROM persistence configuration", map_layout.eeprom_persistence),
    ):
        if sub_obj is None:
            continue
        cfg_id = f"patch:{context.patch_id}:patch-configuration:{sub_key}"
        builder.add_flash_container(
            context,
            NodeSpec(
                node_id=cfg_id,
                kind="patch-flash-data",
                marker="injected",
                label=f"{context.patch_label}: {sub_label}",
                full_label=f"{context.patch_label}: {sub_label}",
                start=sub_obj.config.start,
                end=sub_obj.config.end,
                space="flash",
                description=f"Flash configuration block for {sub_label.lower()}.",
                address_object_ids=(cfg_id,),
            ),
        )
        builder.add_ram_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-ram-data:{sub_key}",
                kind="patch-ram-data",
                marker="injected",
                label=f"{context.patch_label}: {_humanize(sub_key)} RAM",
                full_label=f"{context.patch_label}: {_humanize(sub_key)} RAM",
                start=sub_obj.ram.start,
                end=sub_obj.ram.end,
                space="ram",
                description=f"Dedicated RAM workspace for {_humanize(sub_key).lower()}.",
            ),
        )


def _emit_projected_map_feedback(
    builder: _PatchLayerBuilder,
    map_layout: map_switching_layout.Layout,
    context: PatchContext,
) -> None:
    fb = map_layout.feedback
    fb_phase_id = f"patch:{context.patch_id}:patch-data:feedback-phase-counts"
    builder.add_node(
        context,
        NodeSpec(
            node_id=fb_phase_id,
            kind="patch-flash-data",
            marker="injected",
            label=f"{context.patch_label} feedback timing",
            full_label=f"{context.patch_label} feedback timing",
            start=fb.phase_counts_address,
            end=fb.phase_counts_address + 2,
            space="flash",
            description="Cruise lamp feedback on/off frame counts.",
            address_object_ids=(fb_phase_id,),
        ),
    )
    fb_rec_id = f"patch:{context.patch_id}:patch-site:feedback-config-record"
    builder.add_node(
        context,
        NodeSpec(
            node_id=fb_rec_id,
            kind="patch-hook",
            marker="hook",
            label="CAN mailbox record",
            full_label=f"{context.patch_label} CAN mailbox record",
            start=fb.config_record_address,
            end=fb.config_record_address + 4,
            space="flash",
            description="Patched CAN mailbox configuration record.",
            address_object_ids=(fb_rec_id,),
        ),
    )


def _emit_projected_family(
    builder: _PatchLayerBuilder,
    fam: map_switching_layout.Family,
    slot_count: int,
    context: PatchContext,
) -> None:
    width = fam.byte_length
    canonical = fam.canonical_address
    base_node = _find_stock_node(
        builder.stock_by_addr, builder.stock_by_kind_addr, canonical, ("map", "axis", "rom")
    )
    ptr_id = f"patch:{context.patch_id}:patch-pointer-table:{fam.key}"
    builder.add_node(
        context,
        NodeSpec(
            node_id=ptr_id,
            kind="patch-flash-data",
            marker="injected",
            label=f"{fam.name} pointer table",
            full_label=f"{fam.name} pointer table",
            start=fam.pointer_table,
            end=fam.pointer_table + slot_count * 4,
            space="flash",
            description=f"Slot address table for {fam.name} across {slot_count} map banks.",
            address_object_ids=(ptr_id,),
            meta={
                "family": fam.key,
                "group": fam.group,
                "canonicalAddress": _hex(canonical),
                "slots": slot_count,
            },
        ),
    )
    if base_node is not None:
        builder.add_edge(
            ptr_id,
            base_node.id,
            context,
            EdgeSpec(
                kind="patch-data",
                role="indexes-base",
                binding=f"family.{fam.key}.canonical_address={_hex(canonical)}",
            ),
        )
    if fam.adapter is not None and fam.adapter:
        adapter_id = builder.code_by_patch_key.get((context.patch_id, fam.adapter))
        if adapter_id is not None:
            builder.add_edge(
                adapter_id,
                ptr_id,
                context,
                EdgeSpec(
                    kind="patch-control",
                    role="selects-bank",
                    binding=f"family.{fam.key}.adapter={fam.adapter}",
                ),
            )
    if fam.shadow_start is not None:
        shadow_id = builder.ram_by_start.get(fam.shadow_start)
        if shadow_id is not None and base_node is not None:
            builder.add_edge(
                shadow_id,
                base_node.id,
                context,
                EdgeSpec(
                    kind="patch-data",
                    role="shadows",
                    binding=f"family.{fam.key}.shadow_start={_hex(fam.shadow_start, 8)}",
                ),
            )
        if shadow_id is not None and fam.runtime_shadow_address is not None:
            runtime_node = _find_stock_node(
                builder.stock_by_addr,
                builder.stock_by_kind_addr,
                fam.runtime_shadow_address,
                ("signal", "ram"),
            )
            if runtime_node is not None:
                builder.add_edge(
                    shadow_id,
                    runtime_node.id,
                    context,
                    EdgeSpec(
                        kind="patch-data",
                        role="mirrors-runtime",
                        binding=(
                            f"family.{fam.key}.runtime_shadow_address="
                            f"{_hex(fam.runtime_shadow_address, 8)}"
                        ),
                    ),
                )
    for slot, copy_start in enumerate(fam.copies, 2):
        copy_id = f"patch:{context.patch_id}:patch-map-copy:{fam.key}-map-{slot}"
        copy_label = f"{fam.name} - Map {slot}"
        def_map_ids = tuple(
            _as_str(item["id"]) for item in builder.def_maps_by_start.get(copy_start, ())
        )
        builder.add_node(
            context,
            NodeSpec(
                node_id=copy_id,
                kind="patch-map-copy",
                marker="injected",
                label=copy_label,
                full_label=copy_label,
                start=copy_start,
                end=copy_start + width,
                space="flash",
                description=(
                    f"Bank {slot} calibration copy of {fam.name} owned by {context.patch_label}."
                ),
                address_object_ids=(copy_id, *def_map_ids),
                meta={
                    "family": fam.key,
                    "slot": slot,
                    "group": fam.group,
                    "dimensions": f"{fam.width}x{fam.height}",
                    "storage": fam.storage_type,
                    "bytes": width,
                    "canonicalAddress": _hex(canonical),
                    "baseNodeId": base_node.id if base_node is not None else "",
                },
            ),
        )
        if base_node is not None:
            builder.add_edge(
                copy_id,
                base_node.id,
                context,
                EdgeSpec(
                    kind="patch-data",
                    role="bank-copy-of",
                    binding=f"family.{fam.key}.canonical_address={_hex(canonical)}",
                ),
            )
        builder.add_edge(
            ptr_id,
            copy_id,
            context,
            EdgeSpec(
                kind="patch-data",
                role="indexes-copy",
                binding=f"family.{fam.key}.copies[{slot - 2}]={_hex(copy_start)}",
            ),
        )


def _emit_projected_map_switching(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    map_layout: map_switching_layout.Layout,
    context: PatchContext,
    spec_kind: str,
) -> None:
    builder.register_patch(context, spec_kind)
    for span in map_layout.claimed_rom_ranges:
        builder.claimed_ranges_by_patch[context.patch_id].append(
            ClaimedRange(span.start, span.end, context)
        )
    _emit_projected_code_and_units(
        builder,
        context,
        map_layout.code_regions,
        map_layout.assembly_units,
        extra_code_meta={"mapVariant": profile.map_variant},
    )
    _emit_projected_map_ram_and_subsystems(builder, map_layout, context)
    _emit_projected_map_feedback(builder, map_layout, context)
    for fam in map_layout.families:
        _emit_projected_family(builder, fam, map_layout.slot_count, context)


def _emit_projected_can_telemetry(
    builder: _PatchLayerBuilder,
    telemetry_layout: can_telemetry_layout.Layout,
    context: PatchContext,
    spec_kind: str,
) -> None:
    builder.register_patch(context, spec_kind)
    builder.claimed_ranges_by_patch[context.patch_id].append(
        ClaimedRange(telemetry_layout.owned_rom.start, telemetry_layout.owned_rom.end, context)
    )
    _emit_projected_code_and_units(
        builder,
        context,
        telemetry_layout.code_regions,
        telemetry_layout.assembly_units,
    )

    can_cfg_id = f"patch:{context.patch_id}:patch-configuration:configuration"
    builder.add_flash_container(
        context,
        NodeSpec(
            node_id=can_cfg_id,
            kind="patch-flash-data",
            marker="injected",
            label=f"{context.patch_label} configuration",
            full_label=f"{context.patch_label} configuration",
            start=telemetry_layout.configuration.start,
            end=telemetry_layout.configuration.end,
            space="flash",
            description=f"Flash configuration record for {context.patch_label}.",
            address_object_ids=(can_cfg_id,),
        ),
    )
    can_mb_id = f"patch:{context.patch_id}:patch-site:mailbox-record"
    builder.add_node(
        context,
        NodeSpec(
            node_id=can_mb_id,
            kind="patch-hook",
            marker="hook",
            label="Mailbox record",
            full_label=f"{context.patch_label} mailbox record",
            start=telemetry_layout.mailbox_record_address,
            end=telemetry_layout.mailbox_record_address + 4,
            space="flash",
            description="Patched HCAN1 mailbox configuration record.",
            address_object_ids=(can_mb_id,),
            meta={"stock": _hex(telemetry_layout.mailbox_record_stock, 8)},
        ),
    )
    for ram_key, span, ram_label in (
        ("state", telemetry_layout.ram.state, "Runtime state"),
        ("bank_a", telemetry_layout.ram.bank_a, "Telemetry bank A"),
        ("bank_b", telemetry_layout.ram.bank_b, "Telemetry bank B"),
        ("watch", telemetry_layout.ram.watch, "Telemetry watch slots"),
    ):
        builder.add_ram_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-ram-data:{ram_key}",
                kind="patch-ram-data",
                marker="injected",
                label=f"{context.patch_label}: {ram_label}",
                full_label=f"{context.patch_label}: {ram_label}",
                start=span.start,
                end=span.end,
                space="ram",
                description=f"Relocated runtime RAM allocation for {context.patch_label}.",
            ),
        )


def _emit_projected_hooks(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    target: runtime_targets.RuntimeTarget,
    context: PatchContext,
) -> None:
    ms_context = PatchContext(
        patch_id="map-switching",
        patch_label="Map switching",
        status=context.status,
        roms=context.roms,
        source=context.source,
    )
    hook_purposes = {("map", item.key): item.purpose for item in target.map_layout.hooks}
    hook_groups: list[tuple[str, PatchContext, tuple[rom_address_profiles.HookBinding, ...]]] = [
        ("map", ms_context, profile.map_hooks),
    ]
    if target.telemetry_layout is not None:
        can_context = PatchContext(
            patch_id="can-telemetry",
            patch_label="CAN telemetry",
            status=context.status,
            roms=context.roms,
            source=context.source,
        )
        hook_purposes.update(
            {("can", item.key): item.purpose for item in target.telemetry_layout.hooks}
        )
        hook_groups.append(("can", can_context, profile.can_hooks))

    for group, target_context, hooks in hook_groups:
        for hook in hooks:
            hook_id = f"patch:{context.patch_id}:patch-hook:{group}-{hook.key}"
            short_label = _humanize(hook.key)
            builder.add_node(
                target_context,
                NodeSpec(
                    node_id=hook_id,
                    kind="patch-hook",
                    marker="hook",
                    label=short_label,
                    full_label=f"{target_context.patch_label}: {short_label}",
                    start=hook.address,
                    end=hook.address + 4,
                    space="flash",
                    description=hook_purposes.get((group, hook.key))
                    or f"{_humanize(group)} runtime hook.",
                    address_object_ids=(hook_id,),
                    meta={
                        "group": group,
                        "hookKey": hook.key,
                        "stock": _hex(hook.stock, 8),
                        "base": _hex(hook.base, 8),
                        "replacement": _hex(hook.replacement, 8),
                    },
                ),
            )
            builder.deferred_hooks.append(
                DeferredHook(hook_id, hook.address, hook.stock, hook.replacement, target_context)
            )
            if hook.base != hook.stock:
                builder.deferred_hooks.append(
                    DeferredHook(hook_id, hook.address, hook.base, None, target_context)
                )


def add_projected_address_profile(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    context: PatchContext,
    spec_kind: str,
) -> None:
    """Emit projected Map Switching, CAN Telemetry, and hooks for a relocated ROM."""
    target = projected_relocated_target(profile.rom)
    ms_context = PatchContext(
        patch_id="map-switching",
        patch_label="Map switching",
        status=context.status,
        roms=context.roms,
        source=context.source,
    )
    _emit_projected_map_switching(builder, profile, target.map_layout, ms_context, spec_kind)

    if target.telemetry_layout is not None:
        can_context = PatchContext(
            patch_id="can-telemetry",
            patch_label="CAN telemetry",
            status=context.status,
            roms=context.roms,
            source=context.source,
        )
        _emit_projected_can_telemetry(builder, target.telemetry_layout, can_context, spec_kind)

    _emit_projected_hooks(builder, profile, target, context)
