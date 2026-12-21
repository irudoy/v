"""Layout-TOML patch node and edge emitter for the Architecture patch layer."""

from __future__ import annotations

import tomllib

from tools.romviz.patch_layer_common import (
    LAYOUT_RAM_FIELDS,
    STORAGE_BYTES,
    _find_stock_node,
    _hex,
    _humanize,
)


def add_layout_patch(
    builder,
    *,
    path,
    patch_id,
    patch_label,
    status,
    roms,
    source_name,
):
    """Emit patch nodes and explicit edges from a ``patches/*-layout.toml`` file."""
    with path.open("rb") as handle:
        raw = tomllib.load(handle)

    if "claimed_rom_start" in raw and "claimed_rom_end" in raw:
        builder.claimed_ranges_by_patch[patch_id].append(
            (
                raw["claimed_rom_start"],
                raw["claimed_rom_end"],
                status,
                roms,
                patch_label,
                source_name,
            )
        )
    if "owned_rom_start" in raw and "owned_rom_end" in raw:
        builder.claimed_ranges_by_patch[patch_id].append(
            (raw["owned_rom_start"], raw["owned_rom_end"], status, roms, patch_label, source_name)
        )
    for ext in raw.get("claimed_rom_extension", ()):
        builder.claimed_ranges_by_patch[patch_id].append(
            (ext["start"], ext["end"], status, roms, patch_label, source_name)
        )

    unit_by_region = {}
    for unit in raw.get("assembly_unit", ()):
        for region_key in unit.get("code_regions", ()):
            unit_by_region[region_key] = unit

    for row in raw.get("code_region", ()):
        unit = unit_by_region.get(row["key"], {})
        entry = row.get("entry", row["start"])
        node_id = f"patch:{patch_id}:patch-code:{row['key']}"
        full_label = f"{patch_label}: {_humanize(row['key'])}"
        builder.add_node(
            node_id=node_id,
            kind="patch-code",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=full_label,
            full_label=full_label,
            start=row["start"],
            end=row["end"],
            space="flash",
            source=source_name,
            description=f"Injected SH-2E code region owned by {patch_label}.",
            address_object_ids=(node_id,),
            meta={
                "entry": _hex(entry),
                "assembly": unit.get("source", ""),
                "instructions": unit.get("instruction_count", ""),
                "dataBytes": unit.get("data_bytes", ""),
            },
        )
        builder.code_by_entry[entry] = node_id
        builder.code_by_patch_key[(patch_id, row["key"])] = node_id

    for unit in raw.get("assembly_unit", ()):
        if unit.get("code_regions"):
            continue
        node_id = f"patch:{patch_id}:patch-data:assembly-{unit['key']}"
        full_label = f"{patch_label}: {_humanize(unit['key'])}"
        builder.add_node(
            node_id=node_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=full_label,
            full_label=full_label,
            start=unit["start"],
            end=unit["end"],
            space="flash",
            source=source_name,
            description=f"Injected Flash data unit owned by {patch_label}.",
            address_object_ids=(node_id,),
            meta={
                "assembly": unit.get("source", ""),
                "dataBytes": unit.get("data_bytes", ""),
            },
        )
        builder.flash_containers_by_patch[patch_id].append(
            (unit["start"], unit["end"], node_id, status, roms, patch_label, source_name)
        )

    if "configuration_address" in raw and "configuration_size" in raw:
        start = raw["configuration_address"]
        end = start + raw["configuration_size"]
        node_id = f"patch:{patch_id}:patch-configuration:configuration"
        builder.add_node(
            node_id=node_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label} configuration",
            full_label=f"{patch_label} configuration",
            start=start,
            end=end,
            space="flash",
            source=source_name,
            description=f"Flash configuration record for {patch_label}.",
            address_object_ids=(node_id,),
        )
        builder.flash_containers_by_patch[patch_id].append(
            (start, end, node_id, status, roms, patch_label, source_name)
        )

    if "efficiency_address" in raw and "efficiency_size" in raw:
        start = raw["efficiency_address"]
        end = start + raw["efficiency_size"]
        node_id = f"patch:{patch_id}:patch-data:efficiency"
        builder.add_node(
            node_id=node_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label} efficiency table",
            full_label=f"{patch_label} efficiency table",
            start=start,
            end=end,
            space="flash",
            source=source_name,
            description=f"Derived torque-efficiency lookup table for {patch_label}.",
            address_object_ids=(node_id,),
        )
        builder.flash_containers_by_patch[patch_id].append(
            (start, end, node_id, status, roms, patch_label, source_name)
        )

    for sub_key, sub_label in (
        ("cruise_free", "Cruise-free configuration"),
        ("eeprom_persistence", "EEPROM persistence configuration"),
    ):
        sub = raw.get(sub_key, {})
        if "config_address" in sub and "config_size" in sub:
            start = sub["config_address"]
            end = start + sub["config_size"]
            node_id = f"patch:{patch_id}:patch-configuration:{sub_key}"
            builder.add_node(
                node_id=node_id,
                kind="patch-flash-data",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=f"{patch_label}: {sub_label}",
                full_label=f"{patch_label}: {sub_label}",
                start=start,
                end=end,
                space="flash",
                source=source_name,
                description=f"Flash configuration block for {sub_label.lower()}.",
                address_object_ids=(node_id,),
            )
            builder.flash_containers_by_patch[patch_id].append(
                (start, end, node_id, status, roms, patch_label, source_name)
            )
        if "ram_start" in sub and "ram_size" in sub:
            ram_start = sub["ram_start"]
            ram_end = ram_start + sub["ram_size"]
            ram_id = f"patch:{patch_id}:patch-ram-data:{sub_key}"
            builder.add_node(
                node_id=ram_id,
                kind="patch-ram-data",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=f"{patch_label}: {_humanize(sub_key)} RAM",
                full_label=f"{patch_label}: {_humanize(sub_key)} RAM",
                start=ram_start,
                end=ram_end,
                space="ram",
                source=source_name,
                description=f"Dedicated RAM workspace for {_humanize(sub_key).lower()}.",
            )
            builder.ram_by_start[ram_start] = ram_id
            builder.ram_ranges_by_patch[patch_id].append((ram_start, ram_end, ram_id))

    ram_table = raw.get("ram", {})
    added_ram = False
    for key, start_field, size_field, ram_label in LAYOUT_RAM_FIELDS:
        if start_field in ram_table and size_field in ram_table:
            ram_start = ram_table[start_field]
            ram_end = ram_start + ram_table[size_field]
            ram_id = f"patch:{patch_id}:patch-ram-data:{key}"
            builder.add_node(
                node_id=ram_id,
                kind="patch-ram-data",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=f"{patch_label}: {ram_label}",
                full_label=f"{patch_label}: {ram_label}",
                start=ram_start,
                end=ram_end,
                space="ram",
                source=source_name,
                description=f"Dedicated runtime RAM allocation for {patch_label}.",
            )
            builder.ram_by_start[ram_start] = ram_id
            builder.ram_ranges_by_patch[patch_id].append((ram_start, ram_end, ram_id))
            added_ram = True
    if not added_ram and "active_start" in ram_table and "active_end" in ram_table:
        ram_start = ram_table["active_start"]
        ram_end = ram_table["active_end"]
        if ram_end > ram_start:
            ram_id = f"patch:{patch_id}:patch-ram-data:active"
            builder.add_node(
                node_id=ram_id,
                kind="patch-ram-data",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=f"{patch_label}: Active RAM",
                full_label=f"{patch_label}: Active RAM",
                start=ram_start,
                end=ram_end,
                space="ram",
                source=source_name,
                description=f"Dedicated active runtime RAM allocation for {patch_label}.",
            )
            builder.ram_by_start[ram_start] = ram_id
            builder.ram_ranges_by_patch[patch_id].append((ram_start, ram_end, ram_id))

    feedback = raw.get("feedback", {})
    if "phase_counts_address" in feedback:
        start = feedback["phase_counts_address"]
        node_id = f"patch:{patch_id}:patch-data:feedback-phase-counts"
        builder.add_node(
            node_id=node_id,
            kind="patch-flash-data",
            marker="injected",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label=f"{patch_label} feedback timing",
            full_label=f"{patch_label} feedback timing",
            start=start,
            end=start + 2,
            space="flash",
            source=source_name,
            description="Cruise lamp feedback on/off frame counts.",
            address_object_ids=(node_id,),
        )
    if "config_record_address" in feedback:
        start = feedback["config_record_address"]
        node_id = f"patch:{patch_id}:patch-site:feedback-config-record"
        builder.add_node(
            node_id=node_id,
            kind="patch-hook",
            marker="hook",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label="CAN mailbox record",
            full_label=f"{patch_label} CAN mailbox record",
            start=start,
            end=start + 4,
            space="flash",
            source=source_name,
            description="Patched CAN mailbox configuration record.",
            address_object_ids=(node_id,),
        )
    if "mailbox_record_address" in raw:
        start = raw["mailbox_record_address"]
        node_id = f"patch:{patch_id}:patch-site:mailbox-record"
        builder.add_node(
            node_id=node_id,
            kind="patch-hook",
            marker="hook",
            patch_id=patch_id,
            patch_label=patch_label,
            status=status,
            roms=roms,
            label="Mailbox record",
            full_label=f"{patch_label} mailbox record",
            start=start,
            end=start + 4,
            space="flash",
            source=source_name,
            description="Patched HCAN1 mailbox configuration record.",
            address_object_ids=(node_id,),
            meta={"stock": _hex(raw.get("mailbox_record_stock", 0), 8)},
        )

    slot_count = raw.get("slot_count", 5)
    for fam in raw.get("family", ()):
        width = fam["width"] * fam["height"] * (STORAGE_BYTES.get(fam["storage_type"]) or 1)
        canonical = fam["canonical_address"]
        base_node = _find_stock_node(
            builder.stock_by_addr, builder.stock_by_kind_addr, canonical, ("map", "axis", "rom")
        )
        ptr_id = None
        if "pointer_table" in fam:
            ptr_start = fam["pointer_table"]
            ptr_id = f"patch:{patch_id}:patch-pointer-table:{fam['key']}"
            builder.add_node(
                node_id=ptr_id,
                kind="patch-flash-data",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=f"{fam['name']} pointer table",
                full_label=f"{fam['name']} pointer table",
                start=ptr_start,
                end=ptr_start + slot_count * 4,
                space="flash",
                source=source_name,
                description=f"Slot address table for {fam['name']} across {slot_count} map banks.",
                address_object_ids=(ptr_id,),
                meta={
                    "family": fam["key"],
                    "group": fam.get("group", ""),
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
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam['key']}.canonical_address={_hex(canonical)}",
                )
            adapter_key = fam.get("adapter")
            adapter_id = (
                builder.code_by_patch_key.get((patch_id, adapter_key)) if adapter_key else None
            )
            if adapter_id is not None:
                builder.add_edge(
                    adapter_id,
                    ptr_id,
                    kind="patch-control",
                    role="selects-bank",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam['key']}.adapter={adapter_key}",
                )

        if "shadow_start" in fam:
            shadow_id = builder.ram_by_start.get(fam["shadow_start"])
            if shadow_id and base_node is not None:
                builder.add_edge(
                    shadow_id,
                    base_node.id,
                    kind="patch-data",
                    role="shadows",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam['key']}.shadow_start={_hex(fam['shadow_start'], 8)}",
                )
            runtime_addr = fam.get("runtime_shadow_address")
            if shadow_id and isinstance(runtime_addr, int):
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
                        kind="patch-data",
                        role="mirrors-runtime",
                        patch_id=patch_id,
                        status=status,
                        source=source_name,
                        binding=f"family.{fam['key']}.runtime_shadow_address={_hex(runtime_addr, 8)}",
                    )

        for slot, copy_start in enumerate(fam.get("copies", ()), 2):
            copy_id = f"patch:{patch_id}:patch-map-copy:{fam['key']}-map-{slot}"
            custom_map_id = f"custom-map:{patch_id}:{fam['key']}:map-{slot}"
            copy_label = f"{fam['name']} - Map {slot}"
            builder.add_node(
                node_id=copy_id,
                kind="patch-map-copy",
                marker="injected",
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                label=copy_label,
                full_label=copy_label,
                start=copy_start,
                end=copy_start + width,
                space="flash",
                source=source_name,
                description=f"Bank {slot} calibration copy of {fam['name']} owned by {patch_label}.",
                address_object_ids=(copy_id, custom_map_id),
                meta={
                    "family": fam["key"],
                    "slot": slot,
                    "group": fam.get("group", ""),
                    "dimensions": f"{fam['width']}x{fam['height']}",
                    "storage": fam.get("storage_type", ""),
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
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam['key']}.canonical_address={_hex(canonical)}",
                )
            if ptr_id is not None:
                builder.add_edge(
                    ptr_id,
                    copy_id,
                    kind="patch-data",
                    role="indexes-copy",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"family.{fam['key']}.copies[{slot - 2}]={_hex(copy_start)}",
                )

    for row in raw.get("hook", ()):
        hook_id = f"patch:{patch_id}:patch-hook:{row['key']}"
        short_label = _humanize(row["key"])
        full_label = f"{patch_label}: {short_label}"
        stock_val = row.get("stock")
        repl_val = row.get("replacement")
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
            start=row["address"],
            end=row["address"] + row["width"],
            space="flash",
            source=source_name,
            description=row.get("purpose", ""),
            address_object_ids=(hook_id,),
            meta={
                "hookKey": row["key"],
                "widthBytes": row["width"],
                "stock": _hex(stock_val, 8) if isinstance(stock_val, int) else "",
                "replacement": _hex(repl_val, 8) if isinstance(repl_val, int) else "",
            },
        )
        builder.deferred_hooks.append(
            (hook_id, row["address"], stock_val, repl_val, patch_id, status, source_name)
        )

    for row in raw.get("diagnostic", ()):
        did_id = f"patch:{patch_id}:patch-diagnostic-pointer:did-{row['did']:04x}"
        short_label = f"DID 0x{row['did']:04X} {row['name']}"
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
            start=row["pointer_address"],
            end=row["pointer_address"] + 4,
            space="flash",
            source=source_name,
            description=f"Service 0x22 diagnostic pointer for {patch_label}.",
            address_object_ids=(did_id,),
            meta={
                "did": f"0x{row['did']:04X}",
                "target": _hex(row["target"], 8),
                "valueWidth": row["width"],
            },
        )
        builder.deferred_dids.append((did_id, row["target"], patch_id, status, source_name))
