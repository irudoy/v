"""Projected relocated runtime patch emitter for the Architecture patch layer."""

from __future__ import annotations

from tools.romviz.patch_layer_common import (
    _find_stock_node,
    _hex,
    _humanize,
    projected_relocated_target,
)


def add_projected_address_profile(
    builder,
    *,
    profile,
    patch_id,
    spec_kind,
    status,
    roms,
    source_name,
):
    """Emit projected Map Switching, CAN Telemetry, and hooks for a relocated ROM."""
    target = projected_relocated_target(profile.rom)
    map_layout = target.map_layout
    telemetry_layout = target.telemetry_layout

    # 1. Projected Map Switching subsystem
    ms_id = "map-switching"
    ms_label = "Map switching"
    builder.register_patch(ms_id, ms_label, spec_kind, status, roms, source_name)
    for span in map_layout.claimed_rom_ranges:
        builder.claimed_ranges_by_patch[ms_id].append(
            (span.start, span.end, status, roms, ms_label, source_name)
        )
    ms_unit_by_region = {}
    for unit in map_layout.assembly_units:
        for region_key in unit.code_regions:
            ms_unit_by_region[region_key] = unit
    for region in map_layout.code_regions:
        unit = ms_unit_by_region.get(region.key)
        node_id = f"patch:{ms_id}:patch-code:{region.key}"
        full_label = f"{ms_label}: {_humanize(region.key)}"
        builder.add_node(
            node_id=node_id,
            kind="patch-code",
            marker="injected",
            patch_id=ms_id,
            patch_label=ms_label,
            status=status,
            roms=roms,
            label=full_label,
            full_label=full_label,
            start=region.span.start,
            end=region.span.end,
            space="flash",
            source=source_name,
            description=f"Relocated SH-2E code region owned by {ms_label}.",
            address_object_ids=(node_id,),
            meta={
                "entry": _hex(region.entry),
                "assembly": unit.source if unit else "",
                "instructions": unit.instruction_count if unit else "",
                "dataBytes": unit.data_bytes if unit else "",
                "mapVariant": profile.map_variant,
            },
        )
        builder.code_by_entry[region.entry] = node_id
        builder.code_by_patch_key[(ms_id, region.key)] = node_id

    for unit in map_layout.assembly_units:
        if unit.code_regions:
            continue
        node_id = f"patch:{ms_id}:patch-data:assembly-{unit.key}"
        full_label = f"{ms_label}: {_humanize(unit.key)}"
        builder.add_node(
            node_id=node_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=ms_id,
            patch_label=ms_label,
            status=status,
            roms=roms,
            label=full_label,
            full_label=full_label,
            start=unit.span.start,
            end=unit.span.end,
            space="flash",
            source=source_name,
            description=f"Relocated Flash data unit owned by {ms_label}.",
            address_object_ids=(node_id,),
            meta={"assembly": unit.source, "dataBytes": unit.data_bytes},
        )
        builder.flash_containers_by_patch[ms_id].append(
            (unit.span.start, unit.span.end, node_id, status, roms, ms_label, source_name)
        )

    for ram_key, span, ram_label in (
        ("selector", map_layout.ram.selector, "Selector state"),
        ("fuel_cut_shadow", map_layout.ram.fuel_cut_shadow, "Fuel-cut shadow"),
        ("throttle_shadow", map_layout.ram.throttle_shadow, "Throttle-limit shadow"),
        ("extension", map_layout.ram.extension, "Runtime extension"),
    ):
        if span is None:
            continue
        ram_id = f"patch:{ms_id}:patch-ram-data:{ram_key}"
        builder.add_node(
            node_id=ram_id,
            kind="patch-ram-data",
            marker="injected",
            patch_id=ms_id,
            patch_label=ms_label,
            status=status,
            roms=roms,
            label=f"{ms_label}: {ram_label}",
            full_label=f"{ms_label}: {ram_label}",
            start=span.start,
            end=span.end,
            space="ram",
            source=source_name,
            description=f"Relocated runtime RAM allocation for {ms_label}.",
        )
        builder.ram_by_start[span.start] = ram_id
        builder.ram_ranges_by_patch[ms_id].append((span.start, span.end, ram_id))

    for sub_key, sub_label, sub_obj in (
        ("cruise_free", "Cruise-free configuration", map_layout.cruise_free),
        ("eeprom_persistence", "EEPROM persistence configuration", map_layout.eeprom_persistence),
    ):
        if sub_obj is None:
            continue
        cfg_id = f"patch:{ms_id}:patch-configuration:{sub_key}"
        builder.add_node(
            node_id=cfg_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=ms_id,
            patch_label=ms_label,
            status=status,
            roms=roms,
            label=f"{ms_label}: {sub_label}",
            full_label=f"{ms_label}: {sub_label}",
            start=sub_obj.config.start,
            end=sub_obj.config.end,
            space="flash",
            source=source_name,
            description=f"Flash configuration block for {sub_label.lower()}.",
            address_object_ids=(cfg_id,),
        )
        builder.flash_containers_by_patch[ms_id].append(
            (sub_obj.config.start, sub_obj.config.end, cfg_id, status, roms, ms_label, source_name)
        )
        ram_id = f"patch:{ms_id}:patch-ram-data:{sub_key}"
        builder.add_node(
            node_id=ram_id,
            kind="patch-ram-data",
            marker="injected",
            patch_id=ms_id,
            patch_label=ms_label,
            status=status,
            roms=roms,
            label=f"{ms_label}: {_humanize(sub_key)} RAM",
            full_label=f"{ms_label}: {_humanize(sub_key)} RAM",
            start=sub_obj.ram.start,
            end=sub_obj.ram.end,
            space="ram",
            source=source_name,
            description=f"Dedicated RAM workspace for {_humanize(sub_key).lower()}.",
        )
        builder.ram_by_start[sub_obj.ram.start] = ram_id
        builder.ram_ranges_by_patch[ms_id].append((sub_obj.ram.start, sub_obj.ram.end, ram_id))

    fb = map_layout.feedback
    fb_phase_id = f"patch:{ms_id}:patch-data:feedback-phase-counts"
    builder.add_node(
        node_id=fb_phase_id,
        kind="patch-flash-data",
        marker="injected",
        patch_id=ms_id,
        patch_label=ms_label,
        status=status,
        roms=roms,
        label=f"{ms_label} feedback timing",
        full_label=f"{ms_label} feedback timing",
        start=fb.phase_counts_address,
        end=fb.phase_counts_address + 2,
        space="flash",
        source=source_name,
        description="Cruise lamp feedback on/off frame counts.",
        address_object_ids=(fb_phase_id,),
    )
    fb_rec_id = f"patch:{ms_id}:patch-site:feedback-config-record"
    builder.add_node(
        node_id=fb_rec_id,
        kind="patch-hook",
        marker="hook",
        patch_id=ms_id,
        patch_label=ms_label,
        status=status,
        roms=roms,
        label="CAN mailbox record",
        full_label=f"{ms_label} CAN mailbox record",
        start=fb.config_record_address,
        end=fb.config_record_address + 4,
        space="flash",
        source=source_name,
        description="Patched CAN mailbox configuration record.",
        address_object_ids=(fb_rec_id,),
    )

    slot_count = map_layout.slot_count
    for fam in map_layout.families:
        width = fam.byte_length
        canonical = fam.canonical_address
        base_node = _find_stock_node(
            builder.stock_by_addr, builder.stock_by_kind_addr, canonical, ("map", "axis", "rom")
        )
        ptr_id = f"patch:{ms_id}:patch-pointer-table:{fam.key}"
        builder.add_node(
            node_id=ptr_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=ms_id,
            patch_label=ms_label,
            status=status,
            roms=roms,
            label=f"{fam.name} pointer table",
            full_label=f"{fam.name} pointer table",
            start=fam.pointer_table,
            end=fam.pointer_table + slot_count * 4,
            space="flash",
            source=source_name,
            description=f"Slot address table for {fam.name} across {slot_count} map banks.",
            address_object_ids=(ptr_id,),
            meta={
                "family": fam.key,
                "group": fam.group,
                "canonicalAddress": _hex(canonical),
                "slots": slot_count,
            },
        )
        if base_node is not None:
            builder.add_edge(
                ptr_id,
                base_node.id,
                kind="patch-data",
                role="indexes-base",
                patch_id=ms_id,
                status=status,
                source=source_name,
                binding=f"family.{fam.key}.canonical_address={_hex(canonical)}",
            )
        if fam.adapter:
            adapter_id = builder.code_by_patch_key.get((ms_id, fam.adapter))
            if adapter_id is not None:
                builder.add_edge(
                    adapter_id,
                    ptr_id,
                    kind="patch-control",
                    role="selects-bank",
                    patch_id=ms_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam.key}.adapter={fam.adapter}",
                )
        if fam.shadow_start is not None:
            shadow_id = builder.ram_by_start.get(fam.shadow_start)
            if shadow_id and base_node is not None:
                builder.add_edge(
                    shadow_id,
                    base_node.id,
                    kind="patch-data",
                    role="shadows",
                    patch_id=ms_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam.key}.shadow_start={_hex(fam.shadow_start, 8)}",
                )
            if shadow_id and isinstance(fam.runtime_shadow_address, int):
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
                        kind="patch-data",
                        role="mirrors-runtime",
                        patch_id=ms_id,
                        status=status,
                        source=source_name,
                        binding=f"family.{fam.key}.runtime_shadow_address={_hex(fam.runtime_shadow_address, 8)}",
                    )
        for slot, copy_start in enumerate(fam.copies, 2):
            copy_id = f"patch:{ms_id}:patch-map-copy:{fam.key}-map-{slot}"
            copy_label = f"{fam.name} - Map {slot}"
            def_map_ids = tuple(
                item["id"] for item in builder.def_maps_by_start.get(copy_start, ())
            )
            builder.add_node(
                node_id=copy_id,
                kind="patch-map-copy",
                marker="injected",
                patch_id=ms_id,
                patch_label=ms_label,
                status=status,
                roms=roms,
                label=copy_label,
                full_label=copy_label,
                start=copy_start,
                end=copy_start + width,
                space="flash",
                source=source_name,
                description=f"Bank {slot} calibration copy of {fam.name} owned by {ms_label}.",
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
            )
            if base_node is not None:
                builder.add_edge(
                    copy_id,
                    base_node.id,
                    kind="patch-data",
                    role="bank-copy-of",
                    patch_id=ms_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam.key}.canonical_address={_hex(canonical)}",
                )
            builder.add_edge(
                ptr_id,
                copy_id,
                kind="patch-data",
                role="indexes-copy",
                patch_id=ms_id,
                status=status,
                source=source_name,
                binding=f"family.{fam.key}.copies[{slot - 2}]={_hex(copy_start)}",
            )

    # 2. Projected CAN Telemetry subsystem (when implemented on this layout)
    can_id = "can-telemetry"
    can_label = "CAN telemetry"
    if telemetry_layout is not None:
        builder.register_patch(can_id, can_label, spec_kind, status, roms, source_name)
        builder.claimed_ranges_by_patch[can_id].append(
            (
                telemetry_layout.owned_rom.start,
                telemetry_layout.owned_rom.end,
                status,
                roms,
                can_label,
                source_name,
            )
        )
        can_unit_by_region = {}
        for unit in telemetry_layout.assembly_units:
            for region_key in unit.code_regions:
                can_unit_by_region[region_key] = unit
        for region in telemetry_layout.code_regions:
            unit = can_unit_by_region.get(region.key)
            node_id = f"patch:{can_id}:patch-code:{region.key}"
            full_label = f"{can_label}: {_humanize(region.key)}"
            builder.add_node(
                node_id=node_id,
                kind="patch-code",
                marker="injected",
                patch_id=can_id,
                patch_label=can_label,
                status=status,
                roms=roms,
                label=full_label,
                full_label=full_label,
                start=region.span.start,
                end=region.span.end,
                space="flash",
                source=source_name,
                description=f"Relocated SH-2E code region owned by {can_label}.",
                address_object_ids=(node_id,),
                meta={
                    "entry": _hex(region.entry),
                    "assembly": unit.source if unit else "",
                    "instructions": unit.instruction_count if unit else "",
                    "dataBytes": unit.data_bytes if unit else "",
                },
            )
            builder.code_by_entry[region.entry] = node_id
            builder.code_by_patch_key[(can_id, region.key)] = node_id

        for unit in telemetry_layout.assembly_units:
            if unit.code_regions:
                continue
            node_id = f"patch:{can_id}:patch-data:assembly-{unit.key}"
            full_label = f"{can_label}: {_humanize(unit.key)}"
            builder.add_node(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                patch_id=can_id,
                patch_label=can_label,
                status=status,
                roms=roms,
                label=full_label,
                full_label=full_label,
                start=unit.span.start,
                end=unit.span.end,
                space="flash",
                source=source_name,
                description=f"Relocated Flash data unit owned by {can_label}.",
                address_object_ids=(node_id,),
                meta={"assembly": unit.source, "dataBytes": unit.data_bytes},
            )
            builder.flash_containers_by_patch[can_id].append(
                (unit.span.start, unit.span.end, node_id, status, roms, can_label, source_name)
            )

        can_cfg_id = f"patch:{can_id}:patch-configuration:configuration"
        builder.add_node(
            node_id=can_cfg_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=can_id,
            patch_label=can_label,
            status=status,
            roms=roms,
            label=f"{can_label} configuration",
            full_label=f"{can_label} configuration",
            start=telemetry_layout.configuration.start,
            end=telemetry_layout.configuration.end,
            space="flash",
            source=source_name,
            description=f"Flash configuration record for {can_label}.",
            address_object_ids=(can_cfg_id,),
        )
        builder.flash_containers_by_patch[can_id].append(
            (
                telemetry_layout.configuration.start,
                telemetry_layout.configuration.end,
                can_cfg_id,
                status,
                roms,
                can_label,
                source_name,
            )
        )
        can_mb_id = f"patch:{can_id}:patch-site:mailbox-record"
        builder.add_node(
            node_id=can_mb_id,
            kind="patch-hook",
            marker="hook",
            patch_id=can_id,
            patch_label=can_label,
            status=status,
            roms=roms,
            label="Mailbox record",
            full_label=f"{can_label} mailbox record",
            start=telemetry_layout.mailbox_record_address,
            end=telemetry_layout.mailbox_record_address + 4,
            space="flash",
            source=source_name,
            description="Patched HCAN1 mailbox configuration record.",
            address_object_ids=(can_mb_id,),
            meta={"stock": _hex(telemetry_layout.mailbox_record_stock, 8)},
        )
        for ram_key, span, ram_label in (
            ("state", telemetry_layout.ram.state, "Runtime state"),
            ("bank_a", telemetry_layout.ram.bank_a, "Telemetry bank A"),
            ("bank_b", telemetry_layout.ram.bank_b, "Telemetry bank B"),
            ("event", telemetry_layout.ram.event, "Telemetry event buffer"),
            ("active_reserved", telemetry_layout.ram.active_reserved, "Active reserved RAM"),
            ("dynamic", telemetry_layout.ram.dynamic, "Dynamic telemetry slots"),
        ):
            ram_id = f"patch:{can_id}:patch-ram-data:{ram_key}"
            builder.add_node(
                node_id=ram_id,
                kind="patch-ram-data",
                marker="injected",
                patch_id=can_id,
                patch_label=can_label,
                status=status,
                roms=roms,
                label=f"{can_label}: {ram_label}",
                full_label=f"{can_label}: {ram_label}",
                start=span.start,
                end=span.end,
                space="ram",
                source=source_name,
                description=f"Relocated runtime RAM allocation for {can_label}.",
            )
            builder.ram_by_start[span.start] = ram_id
            builder.ram_ranges_by_patch[can_id].append((span.start, span.end, ram_id))

    # 3. Hooks (preserving exact Address map hook object IDs)
    hook_purposes = {
        ("map", item.key): item.purpose for item in map_layout.hooks
    }
    hook_groups = [("map", ms_id, ms_label, profile.map_hooks)]
    if telemetry_layout is not None:
        hook_purposes.update(
            {("can", item.key): item.purpose for item in telemetry_layout.hooks}
        )
        hook_groups.append(("can", can_id, can_label, profile.can_hooks))
    for group, target_patch_id, target_patch_label, hooks in hook_groups:
        for hook in hooks:
            hook_id = f"patch:{patch_id}:patch-hook:{group}-{hook.key}"
            short_label = _humanize(hook.key)
            full_label = f"{target_patch_label}: {short_label}"
            builder.add_node(
                node_id=hook_id,
                kind="patch-hook",
                marker="hook",
                patch_id=target_patch_id,
                patch_label=target_patch_label,
                status=status,
                roms=roms,
                label=short_label,
                full_label=full_label,
                start=hook.address,
                end=hook.address + 4,
                space="flash",
                source=source_name,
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
            )
            builder.deferred_hooks.append(
                (
                    hook_id,
                    hook.address,
                    hook.stock,
                    hook.replacement,
                    target_patch_id,
                    status,
                    source_name,
                )
            )
            if hook.base != hook.stock:
                builder.deferred_hooks.append(
                    (
                        hook_id,
                        hook.address,
                        hook.base,
                        None,
                        target_patch_id,
                        status,
                        source_name,
                    )
                )
