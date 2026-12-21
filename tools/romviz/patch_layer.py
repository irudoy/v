"""Derive the Architecture patch layer from tracked patch layouts and profiles.

Each patch object carries a stable ID shared with its Address map object(s),
type, owning patch, applicable ROMs and profiles, address or range, and source.
Every edge between patch and stock objects requires an explicit binding in the
tracked layout, address profile, or published editor definition.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from patches import rom_address_profiles, runtime_targets
from tools.romviz.patch_layer_common import (
    LAYOUT_RAM_FIELDS,
    PATCH_LABELS,
    PROFILE_LABELS,
    PROFILE_ORDER,
    STOCK_KIND_PRIORITY,
    STORAGE_BYTES,
    DeferredHook,
    EdgeSpec,
    KnowledgeLike,
    NodeSpec,
    PatchContext,
    PatchMeta,
    PatchNode,
    PublishedEntry,
    RamRange,
    _addr8,
    _applicable_roms,
    _as_str,
    _find_stock_node,
    _hex,
    _humanize,
    _PatchLayerBuilder,
    _published_definition_entries,
    _slug,
    discover_patch_specs,
    projected_relocated_target,
)
from tools.romviz.patch_layer_layouts import add_layout_patch
from tools.romviz.patch_layer_profiles import add_static_address_profile
from tools.romviz.patch_layer_projected import add_projected_address_profile

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

__all__ = [
    "LAYOUT_RAM_FIELDS",
    "PATCH_LABELS",
    "PROFILE_LABELS",
    "PROFILE_ORDER",
    "STOCK_KIND_PRIORITY",
    "STORAGE_BYTES",
    "build_patch_layer",
    "discover_patch_specs",
    "projected_relocated_target",
]


def _resolve_hook_replacement_target(
    builder: _PatchLayerBuilder,
    all_ram_ranges: Sequence[RamRange],
    hook: DeferredHook,
) -> str | None:
    repl_val = hook.replacement
    if repl_val is None:
        return None
    target_id = builder.code_by_entry.get(repl_val) or builder.ram_by_start.get(repl_val)
    if target_id is not None:
        return target_id
    for ram in all_ram_ranges:
        if ram.start <= repl_val < ram.end:
            return ram.node_id
    for container in builder.flash_containers_by_patch.get(hook.context.patch_id, ()):
        if container.start <= repl_val < container.end:
            return container.node_id
    return None


def _resolve_deferred_hook(
    builder: _PatchLayerBuilder,
    all_ram_ranges: Sequence[RamRange],
    hook: DeferredHook,
) -> None:
    target_id = _resolve_hook_replacement_target(builder, all_ram_ranges, hook)
    if target_id is not None and hook.replacement is not None:
        builder.add_edge(
            hook.hook_id,
            target_id,
            hook.context,
            EdgeSpec(
                kind="patch-control",
                role="redirects",
                binding=f"hook.replacement={_hex(hook.replacement, 8)}",
            ),
        )

    if hook.stock is not None:
        chained = builder.code_by_entry.get(hook.stock)
        displaced_id = chained
        if displaced_id is None:
            stock_node = _find_stock_node(
                builder.stock_by_addr,
                builder.stock_by_kind_addr,
                hook.stock,
                ("function", "map", "signal", "rom"),
            )
            displaced_id = stock_node.id if stock_node is not None else None
        if displaced_id is not None:
            builder.add_edge(
                hook.hook_id,
                displaced_id,
                hook.context,
                EdgeSpec(
                    kind="patch-control",
                    role="displaces",
                    binding=f"hook.stock={_hex(hook.stock, 8)}",
                ),
            )

    site_node = _find_stock_node(
        builder.stock_by_addr,
        builder.stock_by_kind_addr,
        hook.address,
        ("rom", "function", "map"),
    )
    if site_node is not None:
        builder.add_edge(
            hook.hook_id,
            site_node.id,
            hook.context,
            EdgeSpec(
                kind="patch-control",
                role="patches-site",
                binding=f"hook.address={_hex(hook.address, 8)}",
            ),
        )


def _resolve_deferred_bindings(builder: _PatchLayerBuilder) -> None:
    """Resolve deferred hook -> payload/stock/site and DID -> RAM edges."""
    all_ram_ranges = [entry for ranges in builder.ram_ranges_by_patch.values() for entry in ranges]

    for hook in builder.deferred_hooks:
        _resolve_deferred_hook(builder, all_ram_ranges, hook)

    for did in builder.deferred_dids:
        for ram in builder.ram_ranges_by_patch.get(did.context.patch_id, ()) or all_ram_ranges:
            if ram.start <= did.target < ram.end:
                builder.add_edge(
                    did.did_id,
                    ram.node_id,
                    did.context,
                    EdgeSpec(
                        kind="patch-data",
                        role="reads-ram",
                        binding=f"diagnostic.target={_hex(did.target, 8)}",
                    ),
                )
                break


def _find_claimed_owner(builder: _PatchLayerBuilder, address: int) -> PatchContext | None:
    for ranges in builder.claimed_ranges_by_patch.values():
        for claimed in ranges:
            if claimed.start <= address < claimed.end:
                return claimed.context
    return None


def _attach_published_axes(
    builder: _PatchLayerBuilder,
    copy_node: PatchNode,
    entry: PublishedEntry,
    def_source: str,
    rom_size: int,
) -> None:
    published = copy_node["meta"].setdefault("published", [])
    if isinstance(published, list):
        published.append({"name": entry.name, "category": entry.category})
    edge_context = PatchContext(
        patch_id=copy_node["patch"],
        patch_label=copy_node["patchLabel"],
        status=copy_node["patchStatus"],
        roms=tuple(copy_node["roms"]),
        source=def_source,
    )
    for axis in entry.axes:
        axis_addr = axis.address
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
                edge_context,
                EdgeSpec(
                    kind="patch-data",
                    role="axis",
                    binding=f"definition.axis={_hex(axis_addr)}",
                ),
            )
            continue
        owner = _find_claimed_owner(builder, axis_addr)
        if owner is None:
            continue
        axis_id = f"patch:{owner.patch_id}:patch-axis:{axis_addr:08x}"
        if axis_id not in builder.nodes_by_id:
            builder.add_node(
                replace(owner, source=def_source),
                NodeSpec(
                    node_id=axis_id,
                    kind="patch-axis",
                    marker="injected",
                    label=axis.name or f"Custom axis {_hex(axis_addr)}",
                    full_label=axis.name or f"{owner.patch_label}: Custom axis {_hex(axis_addr)}",
                    start=axis_addr,
                    end=min(rom_size, axis_addr + axis.size),
                    space="flash",
                    description="Custom calibration axis published in the editor definition.",
                    meta={"storage": axis.storage, "axisType": axis.axis_type},
                ),
            )
        builder.add_edge(
            copy_node["id"],
            axis_id,
            edge_context,
            EdgeSpec(
                kind="patch-data",
                role="axis",
                binding=f"definition.axis={_hex(axis_addr)}",
            ),
        )


def _attach_published_parameter(
    builder: _PatchLayerBuilder,
    entry: PublishedEntry,
    def_source: str,
    rom_size: int,
) -> None:
    start = entry.start
    for p_id, containers in builder.flash_containers_by_patch.items():
        matched = next(
            (item for item in containers if item.start <= start < item.end),
            None,
        )
        if matched is None:
            continue
        ctx = matched.context
        param_id = f"patch:{p_id}:patch-parameter:{start:08x}:{_slug(entry.name)}"
        if param_id in builder.nodes_by_id:
            return
        matching_switches = [
            _as_str(item["id"]) for item in builder.switches_by_start.get(start, ())
        ]
        # Keep the container's own patchNodeId pointing to the container itself.
        linked_ids = (
            builder.link_address_objects(param_id, matching_switches) if matching_switches else []
        )
        container_obj = builder.object_by_id.get(matched.node_id)
        fallback_obj_id = (
            linked_ids[0]
            if linked_ids
            else (matched.node_id if container_obj is not None else None)
        )
        node: PatchNode = {
            "id": param_id,
            "kind": "patch-parameter",
            "marker": "injected",
            "patch": p_id,
            "patchLabel": ctx.patch_label,
            "patchStatus": ctx.status,
            "block": f"patch:{p_id}",
            "roms": list(ctx.roms),
            "profiles": [ctx.status],
            "label": entry.name or f"Parameter {_hex(start)}",
            "fullLabel": entry.name or f"{ctx.patch_label}: Parameter {_hex(start)}",
            "addr": _addr8(start),
            "start": int(start),
            "end": int(min(rom_size, entry.end)),
            "space": "flash",
            "exactExtent": True,
            "source": def_source,
            "description": (
                f"Editor parameter published under {entry.category}."
                if entry.category
                else "Published patch editor parameter."
            ),
            "addressObjectId": fallback_obj_id,
            "addressObjectIds": linked_ids
            or ([fallback_obj_id] if fallback_obj_id is not None else []),
            "meta": {
                "category": entry.category,
                "tableType": entry.table_type,
                "storage": entry.storage,
                "containerId": matched.node_id,
            },
        }
        builder.nodes_by_id[param_id] = node
        builder.add_edge(
            param_id,
            matched.node_id,
            replace(ctx, source=def_source),
            EdgeSpec(
                kind="patch-data",
                role="config-field",
                binding=f"definition.address={_hex(start)}",
            ),
        )
        return


def _enrich_published_definitions(
    builder: _PatchLayerBuilder,
    manifest: Mapping[str, object],
    rom_size: int,
    root: Path,
) -> None:
    """Enrich bank copies and emit explicit editor parameters and custom axes."""
    def_source, def_entries = _published_definition_entries(manifest, root)
    if def_source is None:
        return
    map_copies_by_start = {
        node["start"]: node
        for node in builder.nodes_by_id.values()
        if node["kind"] == "patch-map-copy"
    }
    for entry in def_entries:
        copy_node = map_copies_by_start.get(entry.start)
        if copy_node is not None:
            _attach_published_axes(builder, copy_node, entry, def_source, rom_size)
        else:
            _attach_published_parameter(builder, entry, def_source, rom_size)


def _apply_patch_spec(
    builder: _PatchLayerBuilder,
    spec: Mapping[str, object],
    manifest: Mapping[str, object],
    family: Mapping[str, object] | None,
    path_ctx: tuple[Path, Callable[[Path], str]],
) -> None:
    root, display_path = path_ctx
    patch_id = _as_str(spec["id"])
    patch_label = _as_str(spec["label"])
    status = _as_str(spec["status"])
    roms = _applicable_roms(spec, manifest, family)
    spec_kind = _as_str(spec["kind"])
    raw_path = spec.get("path")
    path = Path(raw_path) if isinstance(raw_path, str) else rom_address_profiles.DEFAULT_REGISTRY
    if not path.is_absolute():
        path = root / path
    if not path.exists() and bool(spec.get("optional")):
        return

    patch_source = display_path(path)
    if spec_kind != "address-profile":
        builder.register_patch(
            PatchContext(patch_id, patch_label, status, roms, patch_source),
            spec_kind,
        )

    if spec_kind == "layout":
        add_layout_patch(
            builder,
            path,
            PatchContext(patch_id, patch_label, status, roms, patch_source),
        )
    elif spec_kind == "address-profile":
        profile = rom_address_profiles.profile_for_rom(_as_str(manifest["rom"]), path)
        source_name = f"{patch_source} [profile.{profile.rom}]"
        context = PatchContext(patch_id, patch_label, status, roms, source_name)
        use_projected = (
            profile.rom in runtime_targets.RELOCATED_ROMS
            and path.resolve() == rom_address_profiles.DEFAULT_REGISTRY.resolve()
        )
        if use_projected:
            add_projected_address_profile(builder, profile, context, spec_kind)
        else:
            add_static_address_profile(builder, profile, context, spec_kind, patch_source)


def _build_profiles(
    patches_meta: Sequence[PatchMeta],
    stock_profile: dict[str, object],
) -> list[dict[str, object]]:
    profiles: list[dict[str, object]] = [stock_profile]
    present_statuses = {item["status"] for item in patches_meta}
    profiles.extend(
        {
            "id": status,
            "label": PROFILE_LABELS.get(status, _humanize(status)),
            "hasPatches": True,
            "patches": [item["id"] for item in patches_meta if item["status"] == status],
        }
        for status in PROFILE_ORDER
        if status in present_statuses
    )
    profiles.extend(
        {
            "id": status,
            "label": _humanize(status),
            "hasPatches": True,
            "patches": [item["id"] for item in patches_meta if item["status"] == status],
        }
        for status in sorted(present_statuses - set(PROFILE_ORDER))
    )
    return profiles


def build_patch_layer(  # noqa: PLR0913
    *,
    manifest: Mapping[str, object],
    rom_size: int,
    objects: Sequence[dict[str, object]],
    architecture: Mapping[str, object] | None,
    knowledge: KnowledgeLike | None,
    family: Mapping[str, object] | None,
    root: Path,
    display_path: Callable[[Path], str],
) -> dict[str, object]:
    """Build the Architecture patch layer and link Address map objects by ID."""
    specs = discover_patch_specs(manifest, family, root, display_path)
    stock_profile: dict[str, object] = {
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
        _apply_patch_spec(builder, spec, manifest, family, (root, display_path))

    _resolve_deferred_bindings(builder)
    _enrich_published_definitions(builder, manifest, rom_size, root)

    profiles = _build_profiles(builder.patches_meta, stock_profile)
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
