"""Registry-backed patch node and edge emitter for the Architecture patch layer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches import registry
from tools.romviz.patch_layer_common import (
    ClaimedRange,
    DeferredDid,
    DeferredHook,
    EdgeSpec,
    NodeSpec,
    PatchContext,
    _as_str,
    _find_stock_node,
    _hex,
    _humanize,
    _PatchLayerBuilder,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from tools.romviz.patch_layer_common import StockNode


def _emit_code_and_data(
    builder: _PatchLayerBuilder,
    export: registry.RomvizPatchExport,
    context: PatchContext,
    *,
    projected: bool = False,
    extra_code_meta: Mapping[str, object] | None = None,
) -> None:
    prefix = "Relocated" if projected else "Injected"
    code_description = f"{prefix} SH-2E code region owned by {context.patch_label}."
    data_description = f"{prefix} Flash data unit owned by {context.patch_label}."
    for region in export.code_regions:
        node_id = f"patch:{context.patch_id}:patch-code:{region.key}"
        full_label = f"{context.patch_label}: {_humanize(region.key)}"
        meta: dict[str, object] = {
            "entry": _hex(region.entry),
            "assembly": region.assembly,
            "instructions": region.instructions,
            "dataBytes": region.data_bytes,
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
                start=region.start,
                end=region.end,
                space="flash",
                description=code_description,
                address_object_ids=(node_id,),
                meta=meta,
            ),
        )
        builder.code_by_entry[region.entry] = node_id
        builder.code_by_patch_key[(context.patch_id, region.key)] = node_id

    for unit in export.data_units:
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
                start=unit.start,
                end=unit.end,
                space="flash",
                description=data_description,
                address_object_ids=(node_id,),
                meta={"assembly": unit.assembly, "dataBytes": unit.data_bytes},
            ),
        )


def _emit_blocks_and_sites(
    builder: _PatchLayerBuilder,
    export: registry.RomvizPatchExport,
    context: PatchContext,
) -> None:
    for block in export.flash_blocks:
        node_id = f"patch:{context.patch_id}:{block.node_id_suffix}"
        spec = NodeSpec(
            node_id=node_id,
            kind="patch-flash-data",
            marker="injected",
            label=block.label,
            full_label=block.full_label,
            start=block.start,
            end=block.end,
            space="flash",
            description=block.description,
            address_object_ids=(node_id,),
        )
        if block.is_container:
            builder.add_flash_container(context, spec)
        else:
            builder.add_node(context, spec)

    for ram in export.ram_blocks:
        builder.add_ram_node(
            context,
            NodeSpec(
                node_id=f"patch:{context.patch_id}:patch-ram-data:{ram.key}",
                kind="patch-ram-data",
                marker="injected",
                label=f"{context.patch_label}: {ram.label}",
                full_label=f"{context.patch_label}: {ram.label}",
                start=ram.start,
                end=ram.end,
                space="ram",
                description=ram.description,
            ),
        )

    for site in export.site_hooks:
        node_id = f"patch:{context.patch_id}:patch-site:{site.key}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-hook",
                marker="hook",
                label=site.label,
                full_label=site.full_label,
                start=site.start,
                end=site.end,
                space="flash",
                description=site.description,
                address_object_ids=(node_id,),
                meta=site.meta,
            ),
        )


def _emit_family_shadow_edges(
    builder: _PatchLayerBuilder,
    fam: registry.RomvizMapFamily,
    base_node: StockNode | None,
    context: PatchContext,
) -> None:
    if fam.shadow_start is None:
        return
    shadow_id = builder.ram_by_start.get(fam.shadow_start)
    if shadow_id is None:
        return
    if base_node is not None:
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
    if fam.runtime_shadow_address is not None:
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


def _emit_family(
    builder: _PatchLayerBuilder,
    fam: registry.RomvizMapFamily,
    slot_count: int,
    context: PatchContext,
    *,
    projected_copy_links: bool,
) -> None:
    base_node = _find_stock_node(
        builder.stock_by_addr,
        builder.stock_by_kind_addr,
        fam.canonical_address,
        ("map", "axis", "rom"),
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
                "canonicalAddress": _hex(fam.canonical_address),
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
                binding=f"family.{fam.key}.canonical_address={_hex(fam.canonical_address)}",
            ),
        )
    if fam.adapter is not None and fam.adapter != "":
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
    _emit_family_shadow_edges(builder, fam, base_node, context)
    for slot, copy_start in enumerate(fam.copies, 2):
        copy_id = f"patch:{context.patch_id}:patch-map-copy:{fam.key}-map-{slot}"
        copy_label = f"{fam.name} - Map {slot}"
        if projected_copy_links:
            extra_ids = tuple(
                _as_str(item["id"]) for item in builder.def_maps_by_start.get(copy_start, ())
            )
        else:
            extra_ids = (f"custom-map:{context.patch_id}:{fam.key}:map-{slot}",)
        builder.add_node(
            context,
            NodeSpec(
                node_id=copy_id,
                kind="patch-map-copy",
                marker="injected",
                label=copy_label,
                full_label=copy_label,
                start=copy_start,
                end=copy_start + fam.byte_length,
                space="flash",
                description=(
                    f"Bank {slot} calibration copy of {fam.name} owned by {context.patch_label}."
                ),
                address_object_ids=(copy_id, *extra_ids),
                meta={
                    "family": fam.key,
                    "slot": slot,
                    "group": fam.group,
                    "dimensions": f"{fam.width}x{fam.height}",
                    "storage": fam.storage_type,
                    "bytes": fam.byte_length,
                    "canonicalAddress": _hex(fam.canonical_address),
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
                    binding=f"family.{fam.key}.canonical_address={_hex(fam.canonical_address)}",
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


def _emit_hooks_and_dids(
    builder: _PatchLayerBuilder,
    export: registry.RomvizPatchExport,
    context: PatchContext,
) -> None:
    for hook in export.hooks:
        hook_id = f"patch:{context.patch_id}:patch-hook:{hook.key}"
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
                end=hook.address + hook.width,
                space="flash",
                description=hook.purpose,
                address_object_ids=(hook_id,),
                meta={
                    "hookKey": hook.key,
                    "widthBytes": hook.width,
                    "stock": _hex(hook.stock, 8) if hook.stock is not None else "",
                    "replacement": (
                        _hex(hook.replacement, 8) if hook.replacement is not None else ""
                    ),
                },
            ),
        )
        builder.deferred_hooks.append(
            DeferredHook(hook_id, hook.address, hook.stock, hook.replacement, context)
        )

    for did in export.diagnostics:
        did_id = f"patch:{context.patch_id}:patch-diagnostic-pointer:did-{did.did:04x}"
        short_label = f"DID 0x{did.did:04X} {did.name}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=did_id,
                kind="patch-did",
                marker="injected",
                label=short_label,
                full_label=f"{context.patch_label}: {short_label}",
                start=did.pointer_address,
                end=did.pointer_address + 4,
                space="flash",
                description=f"Service 0x22 diagnostic pointer for {context.patch_label}.",
                address_object_ids=(did_id,),
                meta={
                    "did": f"0x{did.did:04X}",
                    "target": _hex(did.target, 8),
                    "valueWidth": did.width,
                },
            ),
        )
        builder.deferred_dids.append(DeferredDid(did_id, did.target, context))


def emit_romviz_export(
    builder: _PatchLayerBuilder,
    export: registry.RomvizPatchExport,
    context: PatchContext,
    *,
    projected: bool = False,
    extra_code_meta: Mapping[str, object] | None = None,
) -> None:
    """Emit all Architecture patch-layer nodes and edges from one ``RomvizPatchExport`` DTO."""
    for span in export.claimed_ranges:
        builder.claimed_ranges_by_patch[context.patch_id].append(
            ClaimedRange(span.start, span.end, context)
        )
    _emit_code_and_data(
        builder,
        export,
        context,
        projected=projected,
        extra_code_meta=extra_code_meta,
    )
    _emit_blocks_and_sites(builder, export, context)
    for fam in export.families:
        _emit_family(
            builder,
            fam,
            export.slot_count,
            context,
            projected_copy_links=projected,
        )
    if not projected:
        _emit_hooks_and_dids(builder, export, context)


def add_layout_patch(
    builder: _PatchLayerBuilder,
    path: Path,
    context: PatchContext,
) -> None:
    """Emit patch nodes and edges for one registered ``patches/**/*-layout.toml`` file."""
    desc = registry.feature_for_manifest(path) or registry.FEATURE_BY_SLUG.get(context.patch_id)
    if desc is None:
        raise ValueError(f"no patch feature registered for {path} ({context.patch_id!r})")
    layout = desc.load_layout(path=path)
    export = desc.export_romviz(layout)
    emit_romviz_export(builder, export, context, projected=False)
