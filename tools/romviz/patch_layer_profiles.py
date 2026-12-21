"""Static address-profile patch node and edge emitter for the Architecture patch layer."""

from __future__ import annotations

from dataclasses import replace

from patches import rom_address_profiles
from tools.romviz.patch_layer_common import (
    ClaimedRange,
    DeferredDid,
    DeferredHook,
    EdgeSpec,
    NodeSpec,
    PatchContext,
    _find_stock_node,
    _hex,
    _humanize,
    _PatchLayerBuilder,
)


def _add_injected_regions(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    context: PatchContext,
) -> None:
    builder.claimed_ranges_by_patch[context.patch_id].append(
        ClaimedRange(profile.injected_rom.start, profile.injected_rom.end, context)
    )
    injected_rom_id = f"patch:{context.patch_id}:patch-claim:injected-rom"
    builder.add_flash_container(
        context,
        NodeSpec(
            node_id=injected_rom_id,
            kind="patch-code",
            marker="injected",
            label=f"{context.patch_label}: Injected runtime",
            full_label=f"{context.patch_label}: Injected runtime ({profile.rom})",
            start=profile.injected_rom.start,
            end=profile.injected_rom.end,
            space="flash",
            description="Target-specific composed runtime Flash allocation.",
            address_object_ids=(injected_rom_id,),
            meta={
                "mapVariant": profile.map_variant,
                "romDelta": f"{profile.rom_delta:+#x}",
                "ramDelta": f"{profile.ram_delta:+#x}",
            },
        ),
    )

    injected_ram_id = f"patch:{context.patch_id}:patch-ram-data:injected_ram"
    builder.add_ram_node(
        context,
        NodeSpec(
            node_id=injected_ram_id,
            kind="patch-ram-data",
            marker="injected",
            label=f"{context.patch_label}: Injected RAM",
            full_label=f"{context.patch_label}: Injected RAM ({profile.rom})",
            start=profile.injected_ram.start,
            end=profile.injected_ram.end,
            space="ram",
            description="Target-specific runtime RAM allocation.",
        ),
    )


def _add_extra_cvtc_storage(
    builder: _PatchLayerBuilder,
    extra: rom_address_profiles.ExtraCvtcStorage,
    context: PatchContext,
) -> None:
    adapter_id = f"patch:{context.patch_id}:patch-code:extra_cvtc_adapter"
    builder.add_node(
        context,
        NodeSpec(
            node_id=adapter_id,
            kind="patch-code",
            marker="injected",
            label=f"{context.patch_label}: Extra CVTC adapter",
            full_label=f"{context.patch_label}: Extra CVTC adapter",
            start=extra.adapter.start,
            end=extra.adapter.end,
            space="flash",
            description="Relocated bank-selecting CVTC adapter.",
        ),
    )
    builder.code_by_entry[extra.adapter.start] = adapter_id
    ptr_id = f"patch:{context.patch_id}:patch-pointer-table:extra_cvtc"
    builder.add_node(
        context,
        NodeSpec(
            node_id=ptr_id,
            kind="patch-flash-data",
            marker="injected",
            label=f"{context.patch_label}: Extra CVTC pointer table",
            full_label=f"{context.patch_label}: Extra CVTC pointer table",
            start=extra.pointer_table,
            end=extra.pointer_table + 20,
            space="flash",
        ),
    )
    builder.add_edge(
        adapter_id,
        ptr_id,
        context,
        EdgeSpec(
            kind="patch-control",
            role="selects-bank",
            binding=f"extra_cvtc_storage.pointer_table={_hex(extra.pointer_table)}",
        ),
    )


def _add_ignition_state_family(
    builder: _PatchLayerBuilder,
    adapter_id: str,
    fam: rom_address_profiles.FamilyStorage,
    canonical: int | None,
    context: PatchContext,
) -> None:
    base_node = (
        _find_stock_node(
            builder.stock_by_addr, builder.stock_by_kind_addr, canonical, ("map", "rom")
        )
        if canonical is not None
        else None
    )
    ptr_id = f"patch:{context.patch_id}:patch-pointer-table:{fam.key}"
    builder.add_node(
        context,
        NodeSpec(
            node_id=ptr_id,
            kind="patch-flash-data",
            marker="injected",
            label=f"{_humanize(fam.key)} pointer table",
            full_label=f"{_humanize(fam.key)} pointer table",
            start=fam.pointer_table,
            end=fam.pointer_table + 20,
            space="flash",
        ),
    )
    builder.add_edge(
        adapter_id,
        ptr_id,
        context,
        EdgeSpec(
            kind="patch-control",
            role="selects-bank",
            binding=f"ignition_state_storage.{fam.key}.pointer_table={_hex(fam.pointer_table)}",
        ),
    )
    if base_node is not None and canonical is not None:
        builder.add_edge(
            ptr_id,
            base_node.id,
            context,
            EdgeSpec(
                kind="patch-data",
                role="indexes-base",
                binding=f"map_families.{fam.key}={_hex(canonical)}",
            ),
        )
    for slot, copy_start in enumerate(fam.copies, 2):
        copy_id = f"patch:{context.patch_id}:patch-map-copy:{fam.key}-map-{slot}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=copy_id,
                kind="patch-map-copy",
                marker="injected",
                label=f"{_humanize(fam.key)} - Map {slot}",
                full_label=f"{_humanize(fam.key)} - Map {slot}",
                start=copy_start,
                end=copy_start + rom_address_profiles.IGNITION_STATE_FAMILY_BYTES,
                space="flash",
                meta={
                    "family": fam.key,
                    "slot": slot,
                    "canonicalAddress": _hex(canonical) if canonical is not None else "",
                    "baseNodeId": base_node.id if base_node is not None else "",
                },
            ),
        )
        if base_node is not None and canonical is not None:
            builder.add_edge(
                copy_id,
                base_node.id,
                context,
                EdgeSpec(
                    kind="patch-data",
                    role="bank-copy-of",
                    binding=f"map_families.{fam.key}={_hex(canonical)}",
                ),
            )
        builder.add_edge(
            ptr_id,
            copy_id,
            context,
            EdgeSpec(
                kind="patch-data",
                role="indexes-copy",
                binding=(f"ignition_state_storage.{fam.key}.copies[{slot - 2}]={_hex(copy_start)}"),
            ),
        )


def _add_ignition_state_storage(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    ign: rom_address_profiles.IgnitionStateStorage,
    context: PatchContext,
) -> None:
    adapter_id = f"patch:{context.patch_id}:patch-code:ignition_state_adapter"
    builder.add_node(
        context,
        NodeSpec(
            node_id=adapter_id,
            kind="patch-code",
            marker="injected",
            label=f"{context.patch_label}: Ignition state adapter",
            full_label=f"{context.patch_label}: Ignition state adapter",
            start=ign.adapter.start,
            end=ign.adapter.end,
            space="flash",
            description="Relocated ignition state-code bank adapter.",
        ),
    )
    builder.code_by_entry[ign.adapter.start] = adapter_id
    family_map = profile.map_family_by_key
    for fam in ign.families:
        _add_ignition_state_family(builder, adapter_id, fam, family_map.get(fam.key), context)


def _add_optional_subsystems(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    context: PatchContext,
) -> None:
    if profile.cruise_free is not None:
        cf = profile.cruise_free
        cf_rom_id = f"patch:{context.patch_id}:patch-code:cruise_free"
        builder.add_node(
            context,
            NodeSpec(
                node_id=cf_rom_id,
                kind="patch-code",
                marker="injected",
                label=f"{context.patch_label}: Cruise-free runtime",
                full_label=f"{context.patch_label}: Cruise-free runtime",
                start=cf.rom.start,
                end=cf.rom.end,
                space="flash",
            ),
        )
        builder.claimed_ranges_by_patch[context.patch_id].append(
            ClaimedRange(cf.rom.start, cf.rom.end, context)
        )
        builder.code_by_entry[cf.startup_wrapper.start] = cf_rom_id
        builder.add_ram_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-ram-data:cruise_free",
                kind="patch-ram-data",
                marker="injected",
                label=f"{context.patch_label}: Cruise-free RAM",
                full_label=f"{context.patch_label}: Cruise-free RAM",
                start=cf.ram.start,
                end=cf.ram.end,
                space="ram",
            ),
        )

    if profile.eeprom_persistence is not None:
        ep = profile.eeprom_persistence
        builder.add_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-code:eeprom_persistence",
                kind="patch-code",
                marker="injected",
                label=f"{context.patch_label}: EEPROM persistence runtime",
                full_label=f"{context.patch_label}: EEPROM persistence runtime",
                start=ep.rom.start,
                end=ep.rom.end,
                space="flash",
            ),
        )
        builder.claimed_ranges_by_patch[context.patch_id].append(
            ClaimedRange(ep.rom.start, ep.rom.end, context)
        )
        builder.add_ram_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-ram-data:eeprom_persistence",
                kind="patch-ram-data",
                marker="injected",
                label=f"{context.patch_label}: EEPROM persistence RAM",
                full_label=f"{context.patch_label}: EEPROM persistence RAM",
                start=ep.ram.start,
                end=ep.ram.end,
                space="ram",
            ),
        )


def _add_profile_hooks_and_diagnostics(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    context: PatchContext,
) -> None:
    for group, hooks in (
        ("map", profile.map_hooks),
        ("rolling", profile.rolling_hooks),
        ("can", profile.can_hooks),
    ):
        for hook in hooks:
            hook_id = f"patch:{context.patch_id}:patch-hook:{group}-{hook.key}"
            short_label = _humanize(hook.key)
            builder.add_node(
                context,
                NodeSpec(
                    node_id=hook_id,
                    kind="patch-hook",
                    marker="hook",
                    label=short_label,
                    full_label=f"{context.patch_label}: {short_label}",
                    start=hook.address,
                    end=hook.address + 4,
                    space="flash",
                    description=f"{_humanize(group)} runtime hook.",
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
                DeferredHook(hook_id, hook.address, hook.stock, hook.replacement, context)
            )

    for binding in profile.rolling_diagnostics:
        did_id = f"patch:{context.patch_id}:patch-diagnostic-pointer:did-{binding.did:04x}"
        short_label = f"DID 0x{binding.did:04X} {_humanize(binding.key)}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=did_id,
                kind="patch-did",
                marker="injected",
                label=short_label,
                full_label=f"{context.patch_label}: {short_label}",
                start=binding.pointer_address,
                end=binding.pointer_address + 4,
                space="flash",
                description="Service 0x22 diagnostic pointer for Launch Control.",
                address_object_ids=(did_id,),
                meta={
                    "did": f"0x{binding.did:04X}",
                    "target": _hex(binding.target, 8),
                    "valueWidth": binding.width,
                },
            ),
        )
        builder.deferred_dids.append(DeferredDid(did_id, binding.target, context))


def add_static_address_profile(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    context: PatchContext,
    spec_kind: str,
    patch_source: str,
) -> None:
    """Emit patch nodes and edges directly from a static address-profile entry."""
    builder.register_patch(replace(context, source=patch_source), spec_kind)
    _add_injected_regions(builder, profile, context)
    if profile.extra_cvtc_storage is not None:
        _add_extra_cvtc_storage(builder, profile.extra_cvtc_storage, context)
    if profile.ignition_state_storage is not None:
        _add_ignition_state_storage(builder, profile, profile.ignition_state_storage, context)
    _add_optional_subsystems(builder, profile, context)
    _add_profile_hooks_and_diagnostics(builder, profile, context)
