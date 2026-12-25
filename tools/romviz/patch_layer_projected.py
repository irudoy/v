"""Projected relocated runtime patch emitter for the Architecture patch layer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches import registry
from tools.romviz.patch_layer_common import (
    DeferredHook,
    NodeSpec,
    PatchContext,
    _hex,
    _humanize,
    _PatchLayerBuilder,
    projected_relocated_target,
)
from tools.romviz.patch_layer_layouts import emit_romviz_export

if TYPE_CHECKING:
    from patches import rom_address_profiles, runtime_targets


def _emit_projected_hooks(
    builder: _PatchLayerBuilder,
    profile: rom_address_profiles.AddressProfile,
    target: runtime_targets.RuntimeTarget,
    context: PatchContext,
) -> None:
    ms_desc = registry.feature("map_switching")
    ms_context = PatchContext(
        patch_id=ms_desc.slug,
        patch_label=ms_desc.label,
        status=context.status,
        roms=context.roms,
        source=context.source,
    )
    hook_purposes = {("map", item.key): item.purpose for item in target.map_layout.hooks}
    hook_groups: list[tuple[str, PatchContext, tuple[rom_address_profiles.HookBinding, ...]]] = [
        ("map", ms_context, profile.map_hooks),
    ]
    if target.telemetry_layout is not None:
        can_desc = registry.feature("can_telemetry")
        can_context = PatchContext(
            patch_id=can_desc.slug,
            patch_label=can_desc.label,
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
    """Emit projected feature layouts and hooks for a relocated ROM via ``patches.registry``."""
    target = projected_relocated_target(profile.rom)
    rom_key = profile.rom.upper()
    for desc in registry.FEATURES:
        if not desc.kb_profile or rom_key in desc.manifest_roms:
            continue
        layout = target.layout_for(desc.key)
        if layout is None or desc.slug in builder.registered_patches:
            continue
        feature_context = PatchContext(
            patch_id=desc.slug,
            patch_label=desc.label,
            status=context.status,
            roms=context.roms,
            source=context.source,
        )
        builder.register_patch(feature_context, spec_kind)
        extra_meta = {"mapVariant": profile.map_variant} if desc.key == "map_switching" else None
        emit_romviz_export(
            builder,
            desc.export_romviz(layout),
            feature_context,
            projected=True,
            extra_code_meta=extra_meta,
        )
    _emit_projected_hooks(builder, profile, target, context)
