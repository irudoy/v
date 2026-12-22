"""Layout-TOML patch node and edge emitter for the Architecture patch layer."""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING

from tools.romviz.patch_layer_common import (
    LAYOUT_RAM_FIELDS,
    STORAGE_BYTES,
    ClaimedRange,
    DeferredDid,
    DeferredHook,
    EdgeSpec,
    NodeSpec,
    PatchContext,
    StockNode,
    _as_int,
    _as_mapping,
    _as_mappings,
    _as_opt_int,
    _as_str,
    _find_stock_node,
    _hex,
    _humanize,
    _PatchLayerBuilder,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def _record_claimed_ranges(
    builder: _PatchLayerBuilder,
    raw: Mapping[str, object],
    context: PatchContext,
) -> None:
    claimed = builder.claimed_ranges_by_patch[context.patch_id]
    if "claimed_rom_start" in raw and "claimed_rom_end" in raw:
        claimed.append(
            ClaimedRange(
                _as_int(raw["claimed_rom_start"]), _as_int(raw["claimed_rom_end"]), context
            )
        )
    if "owned_rom_start" in raw and "owned_rom_end" in raw:
        claimed.append(
            ClaimedRange(_as_int(raw["owned_rom_start"]), _as_int(raw["owned_rom_end"]), context)
        )
    for ext in _as_mappings(raw.get("claimed_rom_extension")):
        claimed.append(ClaimedRange(_as_int(ext["start"]), _as_int(ext["end"]), context))


def _add_code_and_assembly_units(
    builder: _PatchLayerBuilder,
    raw: Mapping[str, object],
    context: PatchContext,
) -> None:
    units = _as_mappings(raw.get("assembly_unit"))
    unit_by_region: dict[str, Mapping[str, object]] = {}
    for unit in units:
        raw_regions = unit.get("code_regions")
        if isinstance(raw_regions, (list, tuple)):
            for region_key in raw_regions:
                if isinstance(region_key, str):
                    unit_by_region[region_key] = unit

    for row in _as_mappings(raw.get("code_region")):
        key = _as_str(row["key"])
        unit = unit_by_region.get(key, {})
        start = _as_int(row["start"])
        entry = _as_opt_int(row.get("entry"))
        entry_addr = start if entry is None else entry
        node_id = f"patch:{context.patch_id}:patch-code:{key}"
        full_label = f"{context.patch_label}: {_humanize(key)}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-code",
                marker="injected",
                label=full_label,
                full_label=full_label,
                start=start,
                end=_as_int(row["end"]),
                space="flash",
                description=f"Injected SH-2E code region owned by {context.patch_label}.",
                address_object_ids=(node_id,),
                meta={
                    "entry": _hex(entry_addr),
                    "assembly": unit.get("source", ""),
                    "instructions": unit.get("instruction_count", ""),
                    "dataBytes": unit.get("data_bytes", ""),
                },
            ),
        )
        builder.code_by_entry[entry_addr] = node_id
        builder.code_by_patch_key[(context.patch_id, key)] = node_id

    for unit in units:
        if unit.get("code_regions"):
            continue
        key = _as_str(unit["key"])
        node_id = f"patch:{context.patch_id}:patch-data:assembly-{key}"
        full_label = f"{context.patch_label}: {_humanize(key)}"
        builder.add_flash_container(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                label=full_label,
                full_label=full_label,
                start=_as_int(unit["start"]),
                end=_as_int(unit["end"]),
                space="flash",
                description=f"Injected Flash data unit owned by {context.patch_label}.",
                address_object_ids=(node_id,),
                meta={
                    "assembly": unit.get("source", ""),
                    "dataBytes": unit.get("data_bytes", ""),
                },
            ),
        )


def _add_config_and_subsystems(
    builder: _PatchLayerBuilder,
    raw: Mapping[str, object],
    context: PatchContext,
) -> None:
    if "configuration_address" in raw and "configuration_size" in raw:
        start = _as_int(raw["configuration_address"])
        end = start + _as_int(raw["configuration_size"])
        node_id = f"patch:{context.patch_id}:patch-configuration:configuration"
        builder.add_flash_container(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                label=f"{context.patch_label} configuration",
                full_label=f"{context.patch_label} configuration",
                start=start,
                end=end,
                space="flash",
                description=f"Flash configuration record for {context.patch_label}.",
                address_object_ids=(node_id,),
            ),
        )

    if "efficiency_address" in raw and "efficiency_size" in raw:
        start = _as_int(raw["efficiency_address"])
        end = start + _as_int(raw["efficiency_size"])
        node_id = f"patch:{context.patch_id}:patch-data:efficiency"
        builder.add_flash_container(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                label=f"{context.patch_label} efficiency table",
                full_label=f"{context.patch_label} efficiency table",
                start=start,
                end=end,
                space="flash",
                description=f"Derived torque-efficiency lookup table for {context.patch_label}.",
                address_object_ids=(node_id,),
            ),
        )

    for sub_key, sub_label in (
        ("cruise_free", "Cruise-free configuration"),
        ("eeprom_persistence", "EEPROM persistence configuration"),
    ):
        sub = _as_mapping(raw.get(sub_key))
        if "config_address" in sub and "config_size" in sub:
            start = _as_int(sub["config_address"])
            end = start + _as_int(sub["config_size"])
            node_id = f"patch:{context.patch_id}:patch-configuration:{sub_key}"
            builder.add_flash_container(
                context,
                NodeSpec(
                    node_id=node_id,
                    kind="patch-flash-data",
                    marker="injected",
                    label=f"{context.patch_label}: {sub_label}",
                    full_label=f"{context.patch_label}: {sub_label}",
                    start=start,
                    end=end,
                    space="flash",
                    description=f"Flash configuration block for {sub_label.lower()}.",
                    address_object_ids=(node_id,),
                ),
            )
        if "ram_start" in sub and "ram_size" in sub:
            ram_start = _as_int(sub["ram_start"])
            ram_end = ram_start + _as_int(sub["ram_size"])
            ram_id = f"patch:{context.patch_id}:patch-ram-data:{sub_key}"
            builder.add_ram_node(
                context,
                NodeSpec(
                    node_id=ram_id,
                    kind="patch-ram-data",
                    marker="injected",
                    label=f"{context.patch_label}: {_humanize(sub_key)} RAM",
                    full_label=f"{context.patch_label}: {_humanize(sub_key)} RAM",
                    start=ram_start,
                    end=ram_end,
                    space="ram",
                    description=f"Dedicated RAM workspace for {_humanize(sub_key).lower()}.",
                ),
            )


def _add_ram_allocations(
    builder: _PatchLayerBuilder,
    raw: Mapping[str, object],
    context: PatchContext,
) -> None:
    ram_table = _as_mapping(raw.get("ram"))
    added_ram = False
    for key, start_field, size_field, ram_label in LAYOUT_RAM_FIELDS:
        if start_field in ram_table and size_field in ram_table:
            ram_start = _as_int(ram_table[start_field])
            ram_end = ram_start + _as_int(ram_table[size_field])
            ram_id = f"patch:{context.patch_id}:patch-ram-data:{key}"
            builder.add_ram_node(
                context,
                NodeSpec(
                    node_id=ram_id,
                    kind="patch-ram-data",
                    marker="injected",
                    label=f"{context.patch_label}: {ram_label}",
                    full_label=f"{context.patch_label}: {ram_label}",
                    start=ram_start,
                    end=ram_end,
                    space="ram",
                    description=f"Dedicated runtime RAM allocation for {context.patch_label}.",
                ),
            )
            added_ram = True
    if not added_ram and "active_start" in ram_table and "active_end" in ram_table:
        ram_start = _as_int(ram_table["active_start"])
        ram_end = _as_int(ram_table["active_end"])
        if ram_end > ram_start:
            ram_id = f"patch:{context.patch_id}:patch-ram-data:active"
            builder.add_ram_node(
                context,
                NodeSpec(
                    node_id=ram_id,
                    kind="patch-ram-data",
                    marker="injected",
                    label=f"{context.patch_label}: Active RAM",
                    full_label=f"{context.patch_label}: Active RAM",
                    start=ram_start,
                    end=ram_end,
                    space="ram",
                    description=(
                        f"Dedicated active runtime RAM allocation for {context.patch_label}."
                    ),
                ),
            )


def _add_feedback_and_mailbox(
    builder: _PatchLayerBuilder,
    raw: Mapping[str, object],
    context: PatchContext,
) -> None:
    feedback = _as_mapping(raw.get("feedback"))
    if "phase_counts_address" in feedback:
        start = _as_int(feedback["phase_counts_address"])
        node_id = f"patch:{context.patch_id}:patch-data:feedback-phase-counts"
        builder.add_node(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                label=f"{context.patch_label} feedback timing",
                full_label=f"{context.patch_label} feedback timing",
                start=start,
                end=start + 2,
                space="flash",
                description="Cruise lamp feedback on/off frame counts.",
                address_object_ids=(node_id,),
            ),
        )
    if "config_record_address" in feedback:
        start = _as_int(feedback["config_record_address"])
        node_id = f"patch:{context.patch_id}:patch-site:feedback-config-record"
        builder.add_node(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-hook",
                marker="hook",
                label="CAN mailbox record",
                full_label=f"{context.patch_label} CAN mailbox record",
                start=start,
                end=start + 4,
                space="flash",
                description="Patched CAN mailbox configuration record.",
                address_object_ids=(node_id,),
            ),
        )
    if "mailbox_record_address" in raw:
        start = _as_int(raw["mailbox_record_address"])
        node_id = f"patch:{context.patch_id}:patch-site:mailbox-record"
        mailbox_stock = _as_opt_int(raw.get("mailbox_record_stock")) or 0
        builder.add_node(
            context,
            NodeSpec(
                node_id=node_id,
                kind="patch-hook",
                marker="hook",
                label="Mailbox record",
                full_label=f"{context.patch_label} mailbox record",
                start=start,
                end=start + 4,
                space="flash",
                description="Patched HCAN1 mailbox configuration record.",
                address_object_ids=(node_id,),
                meta={"stock": _hex(mailbox_stock, 8)},
            ),
        )


def _add_family_pointer_and_shadow(
    builder: _PatchLayerBuilder,
    fam: Mapping[str, object],
    slot_count: int,
    base_node: StockNode | None,
    context: PatchContext,
) -> str | None:
    fam_key = _as_str(fam["key"])
    fam_name = _as_str(fam["name"])
    canonical = _as_int(fam["canonical_address"])
    ptr_id: str | None = None
    if "pointer_table" in fam:
        ptr_start = _as_int(fam["pointer_table"])
        ptr_id = f"patch:{context.patch_id}:patch-pointer-table:{fam_key}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=ptr_id,
                kind="patch-flash-data",
                marker="injected",
                label=f"{fam_name} pointer table",
                full_label=f"{fam_name} pointer table",
                start=ptr_start,
                end=ptr_start + slot_count * 4,
                space="flash",
                description=f"Slot address table for {fam_name} across {slot_count} map banks.",
                address_object_ids=(ptr_id,),
                meta={
                    "family": fam_key,
                    "group": _as_str(fam.get("group")),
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
                    binding=f"family.{fam_key}.canonical_address={_hex(canonical)}",
                ),
            )
        adapter_key = fam.get("adapter")
        adapter_id = (
            builder.code_by_patch_key.get((context.patch_id, adapter_key))
            if isinstance(adapter_key, str) and adapter_key
            else None
        )
        if adapter_id is not None:
            builder.add_edge(
                adapter_id,
                ptr_id,
                context,
                EdgeSpec(
                    kind="patch-control",
                    role="selects-bank",
                    binding=f"family.{fam_key}.adapter={adapter_key}",
                ),
            )

    if "shadow_start" in fam:
        shadow_start = _as_int(fam["shadow_start"])
        shadow_id = builder.ram_by_start.get(shadow_start)
        if shadow_id is not None and base_node is not None:
            builder.add_edge(
                shadow_id,
                base_node.id,
                context,
                EdgeSpec(
                    kind="patch-data",
                    role="shadows",
                    binding=f"family.{fam_key}.shadow_start={_hex(shadow_start, 8)}",
                ),
            )
        runtime_addr = _as_opt_int(fam.get("runtime_shadow_address"))
        if shadow_id is not None and runtime_addr is not None:
            runtime_node = _find_stock_node(
                builder.stock_by_addr,
                builder.stock_by_kind_addr,
                runtime_addr,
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
                            f"family.{fam_key}.runtime_shadow_address={_hex(runtime_addr, 8)}"
                        ),
                    ),
                )
    return ptr_id


def _add_family(
    builder: _PatchLayerBuilder,
    fam: Mapping[str, object],
    slot_count: int,
    context: PatchContext,
) -> None:
    fam_key = _as_str(fam["key"])
    fam_name = _as_str(fam["name"])
    storage = _as_str(fam.get("storage_type"))
    width = _as_int(fam["width"]) * _as_int(fam["height"]) * (STORAGE_BYTES.get(storage) or 1)
    canonical = _as_int(fam["canonical_address"])
    base_node = _find_stock_node(
        builder.stock_by_addr, builder.stock_by_kind_addr, canonical, ("map", "axis", "rom")
    )
    ptr_id = _add_family_pointer_and_shadow(builder, fam, slot_count, base_node, context)

    raw_copies = fam.get("copies")
    copies = [_as_int(item) for item in raw_copies] if isinstance(raw_copies, (list, tuple)) else []
    for slot, copy_start in enumerate(copies, 2):
        copy_id = f"patch:{context.patch_id}:patch-map-copy:{fam_key}-map-{slot}"
        custom_map_id = f"custom-map:{context.patch_id}:{fam_key}:map-{slot}"
        copy_label = f"{fam_name} - Map {slot}"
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
                    f"Bank {slot} calibration copy of {fam_name} owned by {context.patch_label}."
                ),
                address_object_ids=(copy_id, custom_map_id),
                meta={
                    "family": fam_key,
                    "slot": slot,
                    "group": _as_str(fam.get("group")),
                    "dimensions": f"{_as_int(fam['width'])}x{_as_int(fam['height'])}",
                    "storage": storage,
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
                    binding=f"family.{fam_key}.canonical_address={_hex(canonical)}",
                ),
            )
        if ptr_id is not None:
            builder.add_edge(
                ptr_id,
                copy_id,
                context,
                EdgeSpec(
                    kind="patch-data",
                    role="indexes-copy",
                    binding=f"family.{fam_key}.copies[{slot - 2}]={_hex(copy_start)}",
                ),
            )


def _add_hooks_and_diagnostics(
    builder: _PatchLayerBuilder,
    raw: Mapping[str, object],
    context: PatchContext,
) -> None:
    for row in _as_mappings(raw.get("hook")):
        key = _as_str(row["key"])
        hook_id = f"patch:{context.patch_id}:patch-hook:{key}"
        short_label = _humanize(key)
        address = _as_int(row["address"])
        width = _as_int(row["width"])
        stock_val = _as_opt_int(row.get("stock"))
        repl_val = _as_opt_int(row.get("replacement"))
        builder.add_node(
            context,
            NodeSpec(
                node_id=hook_id,
                kind="patch-hook",
                marker="hook",
                label=short_label,
                full_label=f"{context.patch_label}: {short_label}",
                start=address,
                end=address + width,
                space="flash",
                description=_as_str(row.get("purpose")),
                address_object_ids=(hook_id,),
                meta={
                    "hookKey": key,
                    "widthBytes": width,
                    "stock": _hex(stock_val, 8) if stock_val is not None else "",
                    "replacement": _hex(repl_val, 8) if repl_val is not None else "",
                },
            ),
        )
        builder.deferred_hooks.append(DeferredHook(hook_id, address, stock_val, repl_val, context))

    for row in _as_mappings(raw.get("diagnostic")):
        did = _as_int(row["did"])
        target = _as_int(row["target"])
        pointer_address = _as_int(row["pointer_address"])
        did_id = f"patch:{context.patch_id}:patch-diagnostic-pointer:did-{did:04x}"
        short_label = f"DID 0x{did:04X} {_as_str(row['name'])}"
        builder.add_node(
            context,
            NodeSpec(
                node_id=did_id,
                kind="patch-did",
                marker="injected",
                label=short_label,
                full_label=f"{context.patch_label}: {short_label}",
                start=pointer_address,
                end=pointer_address + 4,
                space="flash",
                description=f"Service 0x22 diagnostic pointer for {context.patch_label}.",
                address_object_ids=(did_id,),
                meta={
                    "did": f"0x{did:04X}",
                    "target": _hex(target, 8),
                    "valueWidth": _as_int(row["width"]),
                },
            ),
        )
        builder.deferred_dids.append(DeferredDid(did_id, target, context))


def add_layout_patch(
    builder: _PatchLayerBuilder,
    path: Path,
    context: PatchContext,
) -> None:
    """Emit patch nodes and explicit edges from a ``patches/**/*-layout.toml`` file."""
    with path.open("rb") as handle:
        raw: Mapping[str, object] = tomllib.load(handle)

    _record_claimed_ranges(builder, raw, context)
    _add_code_and_assembly_units(builder, raw, context)
    _add_config_and_subsystems(builder, raw, context)
    _add_ram_allocations(builder, raw, context)
    _add_feedback_and_mailbox(builder, raw, context)

    slot_count = _as_opt_int(raw.get("slot_count")) or 5
    for fam in _as_mappings(raw.get("family")):
        _add_family(builder, fam, slot_count, context)

    _add_hooks_and_diagnostics(builder, raw, context)
