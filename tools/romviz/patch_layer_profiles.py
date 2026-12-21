"""Static address-profile patch node and edge emitter for the Architecture patch layer."""

from __future__ import annotations

from patches import rom_address_profiles
from tools.romviz.patch_layer_common import (
    _find_stock_node,
    _hex,
    _humanize,
)


def add_static_address_profile(
    builder,
    *,
    profile,
    path,
    patch_id,
    patch_label,
    spec_kind,
    status,
    roms,
    source_name,
    display_path,
):
    """Emit patch nodes and edges directly from a static address-profile entry."""
    builder.register_patch(patch_id, patch_label, spec_kind, status, roms, display_path(path))
    builder.claimed_ranges_by_patch[patch_id].append(
        (
            profile.injected_rom.start,
            profile.injected_rom.end,
            status,
            roms,
            patch_label,
            source_name,
        )
    )
    injected_rom_id = f"patch:{patch_id}:patch-claim:injected-rom"
    builder.add_node(
        node_id=injected_rom_id,
        kind="patch-code",
        marker="injected",
        patch_id=patch_id,
        patch_label=patch_label,
        status=status,
        roms=roms,
        label=f"{patch_label}: Injected runtime",
        full_label=f"{patch_label}: Injected runtime ({profile.rom})",
        start=profile.injected_rom.start,
        end=profile.injected_rom.end,
        space="flash",
        source=source_name,
        description="Target-specific composed runtime Flash allocation.",
        address_object_ids=(injected_rom_id,),
        meta={
            "mapVariant": profile.map_variant,
            "romDelta": f"{profile.rom_delta:+#x}",
            "ramDelta": f"{profile.ram_delta:+#x}",
        },
    )
    builder.flash_containers_by_patch[patch_id].append(
        (
            profile.injected_rom.start,
            profile.injected_rom.end,
            injected_rom_id,
            status,
            roms,
            patch_label,
            source_name,
        )
    )

    injected_ram_id = f"patch:{patch_id}:patch-ram-data:injected_ram"
    builder.add_node(
        node_id=injected_ram_id,
        kind="patch-ram-data",
        marker="injected",
        patch_id=patch_id,
        patch_label=patch_label,
        status=status,
        roms=roms,
        label=f"{patch_label}: Injected RAM",
        full_label=f"{patch_label}: Injected RAM ({profile.rom})",
        start=profile.injected_ram.start,
        end=profile.injected_ram.end,
        space="ram",
        source=source_name,
        description="Target-specific runtime RAM allocation.",
    )
    builder.ram_by_start[profile.injected_ram.start] = injected_ram_id
    builder.ram_ranges_by_patch[patch_id].append(
        (profile.injected_ram.start, profile.injected_ram.end, injected_ram_id)
    )

    if profile.extra_cvtc_storage is not None:
        extra = profile.extra_cvtc_storage
        adapter_id = f"patch:{patch_id}:patch-code:extra_cvtc_adapter"
        builder.add_node(
            node_id=adapter_id,
            kind="patch-code",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: Extra CVTC adapter",
            full_label=f"{patch_label}: Extra CVTC adapter",
            start=extra.adapter.start,
            end=extra.adapter.end,
            space="flash",
            source=source_name,
            description="Relocated bank-selecting CVTC adapter.",
        )
        builder.code_by_entry[extra.adapter.start] = adapter_id
        ptr_id = f"patch:{patch_id}:patch-pointer-table:extra_cvtc"
        builder.add_node(
            node_id=ptr_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: Extra CVTC pointer table",
            full_label=f"{patch_label}: Extra CVTC pointer table",
            start=extra.pointer_table,
            end=extra.pointer_table + 20,
            space="flash",
            source=source_name,
        )
        builder.add_edge(
            adapter_id,
            ptr_id,
            kind="patch-control",
            role="selects-bank",
            patch_id=patch_id,
            status=status,
            source=source_name,
            binding=f"extra_cvtc_storage.pointer_table={_hex(extra.pointer_table)}",
        )

    if profile.ignition_state_storage is not None:
        ign = profile.ignition_state_storage
        adapter_id = f"patch:{patch_id}:patch-code:ignition_state_adapter"
        builder.add_node(
            node_id=adapter_id,
            kind="patch-code",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: Ignition state adapter",
            full_label=f"{patch_label}: Ignition state adapter",
            start=ign.adapter.start,
            end=ign.adapter.end,
            space="flash",
            source=source_name,
            description="Relocated ignition state-code bank adapter.",
        )
        builder.code_by_entry[ign.adapter.start] = adapter_id
        family_map = profile.map_family_by_key
        for fam in ign.families:
            canonical = family_map.get(fam.key)
            base_node = (
                _find_stock_node(
                    builder.stock_by_addr, builder.stock_by_kind_addr, canonical, ("map", "rom")
                )
                if canonical is not None
                else None
            )
            ptr_id = f"patch:{patch_id}:patch-pointer-table:{fam.key}"
            builder.add_node(
                node_id=ptr_id,
                kind="patch-flash-data",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=f"{_humanize(fam.key)} pointer table",
                full_label=f"{_humanize(fam.key)} pointer table",
                start=fam.pointer_table,
                end=fam.pointer_table + 20,
                space="flash",
                source=source_name,
            )
            builder.add_edge(
                adapter_id,
                ptr_id,
                kind="patch-control",
                role="selects-bank",
                patch_id=patch_id,
                status=status,
                source=source_name,
                binding=f"ignition_state_storage.{fam.key}.pointer_table={_hex(fam.pointer_table)}",
            )
            if base_node is not None:
                builder.add_edge(
                    ptr_id,
                    base_node.id,
                    kind="patch-data",
                    role="indexes-base",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"map_families.{fam.key}={_hex(canonical)}",
                )
            for slot, copy_start in enumerate(fam.copies, 2):
                copy_id = f"patch:{patch_id}:patch-map-copy:{fam.key}-map-{slot}"
                builder.add_node(
                    node_id=copy_id,
                    kind="patch-map-copy",
                    marker="injected",
                    patch_id=patch_id,
                    patch_label=patch_label,
                    status=status,
                    roms=roms,
                    label=f"{_humanize(fam.key)} - Map {slot}",
                    full_label=f"{_humanize(fam.key)} - Map {slot}",
                    start=copy_start,
                    end=copy_start + rom_address_profiles.IGNITION_STATE_FAMILY_BYTES,
                    space="flash",
                    source=source_name,
                    meta={
                        "family": fam.key,
                        "slot": slot,
                        "canonicalAddress": _hex(canonical) if canonical is not None else "",
                        "baseNodeId": base_node.id if base_node is not None else "",
                    },
                )
                if base_node is not None:
                    builder.add_edge(
                        copy_id,
                        base_node.id,
                        kind="patch-data",
                        role="bank-copy-of",
                        patch_id=patch_id,
                        status=status,
                        source=source_name,
                        binding=f"map_families.{fam.key}={_hex(canonical)}",
                    )
                builder.add_edge(
                    ptr_id,
                    copy_id,
                    kind="patch-data",
                    role="indexes-copy",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"ignition_state_storage.{fam.key}.copies[{slot - 2}]={_hex(copy_start)}",
                )

    if profile.cruise_free is not None:
        cf = profile.cruise_free
        cf_rom_id = f"patch:{patch_id}:patch-code:cruise_free"
        builder.add_node(
            node_id=cf_rom_id,
            kind="patch-code",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: Cruise-free runtime",
            full_label=f"{patch_label}: Cruise-free runtime",
            start=cf.rom.start,
            end=cf.rom.end,
            space="flash",
            source=source_name,
        )
        builder.claimed_ranges_by_patch[patch_id].append(
            (cf.rom.start, cf.rom.end, status, roms, patch_label, source_name)
        )
        builder.code_by_entry[cf.startup_wrapper.start] = cf_rom_id
        cf_ram_id = f"patch:{patch_id}:patch-ram-data:cruise_free"
        builder.add_node(
            node_id=cf_ram_id,
            kind="patch-ram-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: Cruise-free RAM",
            full_label=f"{patch_label}: Cruise-free RAM",
            start=cf.ram.start,
            end=cf.ram.end,
            space="ram",
            source=source_name,
        )
        builder.ram_by_start[cf.ram.start] = cf_ram_id
        builder.ram_ranges_by_patch[patch_id].append((cf.ram.start, cf.ram.end, cf_ram_id))

    if profile.eeprom_persistence is not None:
        ep = profile.eeprom_persistence
        ep_rom_id = f"patch:{patch_id}:patch-code:eeprom_persistence"
        builder.add_node(
            node_id=ep_rom_id,
            kind="patch-code",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: EEPROM persistence runtime",
            full_label=f"{patch_label}: EEPROM persistence runtime",
            start=ep.rom.start,
            end=ep.rom.end,
            space="flash",
            source=source_name,
        )
        builder.claimed_ranges_by_patch[patch_id].append(
            (ep.rom.start, ep.rom.end, status, roms, patch_label, source_name)
        )
        ep_ram_id = f"patch:{patch_id}:patch-ram-data:eeprom_persistence"
        builder.add_node(
            node_id=ep_ram_id,
            kind="patch-ram-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label}: EEPROM persistence RAM",
            full_label=f"{patch_label}: EEPROM persistence RAM",
            start=ep.ram.start,
            end=ep.ram.end,
            space="ram",
            source=source_name,
        )
        builder.ram_by_start[ep.ram.start] = ep_ram_id
        builder.ram_ranges_by_patch[patch_id].append((ep.ram.start, ep.ram.end, ep_ram_id))

    for group, hooks in (
        ("map", profile.map_hooks),
        ("rolling", profile.rolling_hooks),
        ("can", profile.can_hooks),
    ):
        for hook in hooks:
            hook_id = f"patch:{patch_id}:patch-hook:{group}-{hook.key}"
            short_label = _humanize(hook.key)
            full_label = f"{patch_label}: {short_label}"
            builder.add_node(
                node_id=hook_id,
                kind="patch-hook",
                marker="hook",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=short_label,
                full_label=full_label,
                start=hook.address,
                end=hook.address + 4,
                space="flash",
                source=source_name,
                description=f"{_humanize(group)} runtime hook.",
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
                (hook_id, hook.address, hook.stock, hook.replacement, patch_id, status, source_name)
            )

    for binding in profile.rolling_diagnostics:
        did_id = f"patch:{patch_id}:patch-diagnostic-pointer:did-{binding.did:04x}"
        short_label = f"DID 0x{binding.did:04X} {_humanize(binding.key)}"
        full_label = f"{patch_label}: {short_label}"
        builder.add_node(
            node_id=did_id,
            kind="patch-did",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=short_label,
            full_label=full_label,
            start=binding.pointer_address,
            end=binding.pointer_address + 4,
            space="flash",
            source=source_name,
            description="Service 0x22 diagnostic pointer for Launch Control.",
            address_object_ids=(did_id,),
            meta={
                "did": f"0x{binding.did:04X}",
                "target": _hex(binding.target, 8),
                "valueWidth": binding.width,
            },
        )
        builder.deferred_dids.append((did_id, binding.target, patch_id, status, source_name))
