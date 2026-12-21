"""Derive the Architecture patch layer from tracked patch layouts and profiles.

Each patch object carries a stable ID shared with its Address map object(s),
type, owning patch, applicable ROMs and profiles, address or range, and source.
Every edge between patch and stock objects requires an explicit binding in the
tracked layout, address profile, or published editor definition.
"""

from __future__ import annotations

from pathlib import Path

from patches import rom_address_profiles
from patches import runtime_targets
from tools.romviz.patch_layer_common import (
    LAYOUT_RAM_FIELDS,
    PATCH_LABELS,
    PROFILE_LABELS,
    PROFILE_ORDER,
    STOCK_KIND_PRIORITY,
    STORAGE_BYTES,
    _PatchLayerBuilder,
    _addr8,
    _applicable_roms,
    _find_stock_node,
    _hex,
    _humanize,
    _published_definition_entries,
    _slug,
    _stock_index,
    discover_patch_specs,
    projected_relocated_target,
)
from tools.romviz.patch_layer_layouts import add_layout_patch
from tools.romviz.patch_layer_profiles import add_static_address_profile
from tools.romviz.patch_layer_projected import add_projected_address_profile


def _resolve_deferred_bindings(builder):
    """Resolve deferred hook -> payload/stock/site and DID -> RAM edges."""
    all_ram_ranges = [entry for ranges in builder.ram_ranges_by_patch.values() for entry in ranges]

    for (
        hook_id,
        address,
        stock_val,
        repl_val,
        patch_id,
        status,
        source_name,
    ) in builder.deferred_hooks:
        if isinstance(repl_val, int):
            target_id = builder.code_by_entry.get(repl_val) or builder.ram_by_start.get(repl_val)
            if target_id is None:
                for ram_start, ram_end, ram_id in all_ram_ranges:
                    if ram_start <= repl_val < ram_end:
                        target_id = ram_id
                        break
            if target_id is None:
                for (
                    start,
                    end,
                    container_id,
                    _st,
                    _roms,
                    _pl,
                    _src,
                ) in builder.flash_containers_by_patch.get(patch_id, ()):
                    if start <= repl_val < end:
                        target_id = container_id
                        break
            if target_id is not None:
                builder.add_edge(
                    hook_id,
                    target_id,
                    kind="patch-control",
                    role="redirects",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"hook.replacement={_hex(repl_val, 8)}",
                )

        if isinstance(stock_val, int):
            chained = builder.code_by_entry.get(stock_val)
            if chained is not None:
                builder.add_edge(
                    hook_id,
                    chained,
                    kind="patch-control",
                    role="displaces",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"hook.stock={_hex(stock_val, 8)}",
                )
            else:
                stock_node = _find_stock_node(
                    builder.stock_by_addr,
                    builder.stock_by_kind_addr,
                    stock_val,
                    ("function", "map", "signal", "rom"),
                )
                if stock_node is not None:
                    builder.add_edge(
                        hook_id,
                        stock_node.id,
                        kind="patch-control",
                        role="displaces",
                        patch_id=patch_id,
                        status=status,
                        source=source_name,
                        binding=f"hook.stock={_hex(stock_val, 8)}",
                    )

        site_node = _find_stock_node(
            builder.stock_by_addr,
            builder.stock_by_kind_addr,
            address,
            ("rom", "function", "map"),
        )
        if site_node is not None:
            builder.add_edge(
                hook_id,
                site_node.id,
                kind="patch-control",
                role="patches-site",
                patch_id=patch_id,
                status=status,
                source=source_name,
                binding=f"hook.address={_hex(address, 8)}",
            )

    for did_id, target_addr, patch_id, status, source_name in builder.deferred_dids:
        for ram_start, ram_end, ram_id in (
            builder.ram_ranges_by_patch.get(patch_id, ()) or all_ram_ranges
        ):
            if ram_start <= target_addr < ram_end:
                builder.add_edge(
                    did_id,
                    ram_id,
                    kind="patch-data",
                    role="reads-ram",
                    patch_id=patch_id,
                    status=status,
                    source=source_name,
                    binding=f"diagnostic.target={_hex(target_addr, 8)}",
                )
                break


def _enrich_published_definitions(builder, manifest, rom_size, root):
    """Enrich bank copies and emit explicit editor parameters and custom axes."""
    def_source, def_entries = _published_definition_entries(manifest, root)
    map_copies_by_start = {
        node["start"]: node
        for node in builder.nodes_by_id.values()
        if node["kind"] == "patch-map-copy"
    }
    patch_axes_by_key = {}

    def find_claimed_owner(address):
        for p_id, ranges in builder.claimed_ranges_by_patch.items():
            for start, end, st, rms, p_label, src in ranges:
                if start <= address < end:
                    return p_id, st, rms, p_label, src
        return None

    for entry in def_entries:
        start = entry["start"]
        copy_node = map_copies_by_start.get(start)
        if copy_node is not None:
            published = copy_node["meta"].setdefault("published", [])
            published.append({"name": entry["name"], "category": entry["category"]})
            for axis in entry["axes"]:
                axis_addr = axis["address"]
                stock_axis = _find_stock_node(
                    builder.stock_by_addr,
                    builder.stock_by_kind_addr,
                    axis_addr,
                    ("axis", "rom"),
                )
                if stock_axis is not None:
                    builder.add_edge(
                        copy_node["id"],
                        stock_axis.id,
                        kind="patch-data",
                        role="axis",
                        patch_id=copy_node["patch"],
                        status=copy_node["patchStatus"],
                        source=def_source,
                        binding=f"definition.axis={_hex(axis_addr)}",
                    )
                else:
                    owner = find_claimed_owner(axis_addr)
                    if owner is not None:
                        p_id, st, rms, p_label, _src = owner
                        axis_id = f"patch:{p_id}:patch-axis:{axis_addr:08x}"
                        if axis_id not in patch_axes_by_key:
                            patch_axes_by_key[axis_id] = builder.add_node(
                                node_id=axis_id,
                                kind="patch-axis",
                                marker="injected",
                                patch_id=p_id,
                                patch_label=p_label,
                                status=st,
                                roms=rms,
                                label=axis["name"] or f"Custom axis {_hex(axis_addr)}",
                                full_label=axis["name"]
                                or f"{p_label}: Custom axis {_hex(axis_addr)}",
                                start=axis_addr,
                                end=min(rom_size, axis_addr + axis["size"]),
                                space="flash",
                                source=def_source,
                                description="Custom calibration axis published in the editor definition.",
                                meta={"storage": axis["storage"], "axisType": axis["type"]},
                            )
                        builder.add_edge(
                            copy_node["id"],
                            axis_id,
                            kind="patch-data",
                            role="axis",
                            patch_id=copy_node["patch"],
                            status=copy_node["patchStatus"],
                            source=def_source,
                            binding=f"definition.axis={_hex(axis_addr)}",
                        )
            continue

        # Published parameters located inside an explicit patch configuration/data container.
        for p_id, containers in builder.flash_containers_by_patch.items():
            matched_container = None
            for c_start, c_end, c_id, st, rms, p_label, _src in containers:
                if c_start <= start < c_end:
                    matched_container = (c_id, st, rms, p_label)
                    break
            if matched_container is None:
                continue
            c_id, st, rms, p_label = matched_container
            param_id = f"patch:{p_id}:patch-parameter:{start:08x}:{_slug(entry['name'])}"
            if param_id in builder.nodes_by_id:
                break
            matching_switches = [item["id"] for item in builder.switches_by_start.get(start, ())]
            # Keep the container's own patchNodeId pointing to the container itself.
            linked_ids = (
                builder.link_address_objects(param_id, matching_switches)
                if matching_switches
                else []
            )
            container_obj = builder.object_by_id.get(c_id)
            fallback_obj_id = (
                linked_ids[0] if linked_ids else (c_id if container_obj is not None else None)
            )
            node = {
                "id": param_id,
                "kind": "patch-parameter",
                "marker": "injected",
                "patch": p_id,
                "patchLabel": p_label,
                "patchStatus": st,
                "block": f"patch:{p_id}",
                "roms": list(rms),
                "profiles": [st],
                "label": entry["name"] or f"Parameter {_hex(start)}",
                "fullLabel": entry["name"] or f"{p_label}: Parameter {_hex(start)}",
                "addr": _addr8(start),
                "start": int(start),
                "end": int(min(rom_size, entry["end"])),
                "space": "flash",
                "exactExtent": True,
                "source": def_source,
                "description": f"Editor parameter published under {entry['category']}."
                if entry["category"]
                else "Published patch editor parameter.",
                "addressObjectId": fallback_obj_id,
                "addressObjectIds": linked_ids or ([fallback_obj_id] if fallback_obj_id else []),
                "meta": {
                    "category": entry["category"],
                    "tableType": entry["type"],
                    "storage": entry["storage"],
                    "containerId": c_id,
                },
            }
            builder.nodes_by_id[param_id] = node
            builder.add_edge(
                param_id,
                c_id,
                kind="patch-data",
                role="config-field",
                patch_id=p_id,
                status=st,
                source=def_source,
                binding=f"definition.address={_hex(start)}",
            )
            break


def build_patch_layer(
    *,
    manifest,
    rom_size,
    objects,
    architecture,
    knowledge,
    family,
    root,
    display_path,
):
    """Build the Architecture patch layer and link Address map objects by ID."""
    specs = discover_patch_specs(manifest, family, root, display_path)
    stock_profile = {
        "id": "stock",
        "label": PROFILE_LABELS["stock"],
        "hasPatches": False,
        "patches": [],
    }
    if not specs:
        return {
            "defaultProfile": "stock",
            "profiles": [stock_profile],
            "patches": [],
            "blocks": [],
            "nodes": [],
            "edges": [],
        }

    builder = _PatchLayerBuilder(objects, architecture, knowledge)

    for spec in specs:
        patch_id = spec["id"]
        patch_label = spec["label"]
        status = spec["status"]
        roms = _applicable_roms(spec, manifest, family)
        spec_kind = spec["kind"]
        path = Path(spec["path"]) if "path" in spec else rom_address_profiles.DEFAULT_REGISTRY
        if not path.is_absolute():
            path = root / path
        if not path.exists() and spec.get("optional"):
            continue

        if spec_kind != "address-profile":
            builder.register_patch(
                patch_id, patch_label, spec_kind, status, roms, display_path(path)
            )

        if spec_kind == "layout":
            add_layout_patch(
                builder,
                path=path,
                patch_id=patch_id,
                patch_label=patch_label,
                status=status,
                roms=roms,
                source_name=display_path(path),
            )
        elif spec_kind == "address-profile":
            profile = rom_address_profiles.profile_for_rom(manifest["rom"], path)
            source_name = f"{display_path(path)} [profile.{profile.rom}]"
            use_projected = (
                profile.rom in runtime_targets.RELOCATED_ROMS
                and path.resolve() == rom_address_profiles.DEFAULT_REGISTRY.resolve()
            )
            if use_projected:
                add_projected_address_profile(
                    builder,
                    profile=profile,
                    patch_id=patch_id,
                    spec_kind=spec_kind,
                    status=status,
                    roms=roms,
                    source_name=source_name,
                )
            else:
                add_static_address_profile(
                    builder,
                    profile=profile,
                    path=path,
                    patch_id=patch_id,
                    patch_label=patch_label,
                    spec_kind=spec_kind,
                    status=status,
                    roms=roms,
                    source_name=source_name,
                    display_path=display_path,
                )

    _resolve_deferred_bindings(builder)
    _enrich_published_definitions(builder, manifest, rom_size, root)

    # Build profiles list in deterministic order.
    profiles = [stock_profile]
    present_statuses = {item["status"] for item in builder.patches_meta}
    for status in PROFILE_ORDER:
        if status not in present_statuses:
            continue
        profiles.append(
            {
                "id": status,
                "label": PROFILE_LABELS.get(status, _humanize(status)),
                "hasPatches": True,
                "patches": [
                    item["id"] for item in builder.patches_meta if item["status"] == status
                ],
            }
        )
    for status in sorted(present_statuses - set(PROFILE_ORDER)):
        profiles.append(
            {
                "id": status,
                "label": _humanize(status),
                "hasPatches": True,
                "patches": [
                    item["id"] for item in builder.patches_meta if item["status"] == status
                ],
            }
        )

    default_profile = (
        "composed"
        if any(item["id"] == "composed" for item in profiles)
        else (profiles[1]["id"] if len(profiles) > 1 else "stock")
    )

    sorted_nodes = sorted(
        builder.nodes_by_id.values(),
        key=lambda item: (item["patch"], item["kind"], item["start"], item["id"]),
    )
    sorted_edges = sorted(
        builder.edges_by_key.values(),
        key=lambda item: (item["patch"], item["from"], item["to"], item["kind"], item["role"]),
    )

    return {
        "defaultProfile": default_profile,
        "profiles": profiles,
        "patches": builder.patches_meta,
        "blocks": builder.blocks_meta,
        "nodes": sorted_nodes,
        "edges": sorted_edges,
    }
