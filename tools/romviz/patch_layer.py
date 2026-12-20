"""Derive the Architecture patch layer from tracked patch layouts and profiles.

Each patch object carries a stable ID shared with its Address map object(s),
type, owning patch, applicable ROMs and profiles, address or range, and source.
Every edge between patch and stock objects requires an explicit binding in the
tracked layout, address profile, or published editor definition.
"""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import re
import tomllib

from patches import rom_address_profiles
from patches import runtime_targets
from tools.mapkit import rom_defs_pack


@lru_cache(maxsize=None)
def projected_relocated_target(rom):
    """Return the cached projected runtime layouts for one relocated ROM."""
    return runtime_targets.project_relocated_target(rom)


STORAGE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "float32": 4,
}
PROFILE_ORDER = ("composed", "candidate", "available")
PROFILE_LABELS = {
    "stock": "Stock",
    "composed": "Composed",
    "candidate": "Candidate",
    "available": "Available",
}
PATCH_LABELS = {
    "map-switching": "Map switching",
    "rolling-launch": "Launch Control",
    "launch-control": "Launch Control",
    "can-telemetry": "CAN telemetry",
    "rotational-idle": "Rotational Idle",
    "live-tuning": "Live Tuning",
}
STOCK_KIND_PRIORITY = {
    "function": 0,
    "map": 1,
    "axis": 2,
    "signal": 3,
    "register": 4,
    "rom": 5,
    "ram": 6,
    "io": 7,
    "other": 8,
}
# Named RAM sub-allocations declared in layout TOMLs: (key, start_field, size_field, label).
LAYOUT_RAM_FIELDS = (
    ("selector", "selector_start", "selector_size", "Selector state"),
    ("fuel_cut_shadow", "fuel_cut_shadow_start", "fuel_cut_shadow_size", "Fuel-cut shadow"),
    ("throttle_shadow", "throttle_shadow_start", "throttle_shadow_size", "Throttle-limit shadow"),
    ("state", "state_start", "state_size", "Runtime state"),
    ("extension", "extension_start", "extension_size", "Runtime extension"),
    ("live_adjust", "live_adjust_start", "live_adjust_size", "Live RPM adjustment"),
    ("bank_a", "bank_a_start", "bank_size", "Telemetry bank A"),
    ("bank_b", "bank_b_start", "bank_size", "Telemetry bank B"),
    ("event", "event_start", "event_size", "Telemetry event buffer"),
    ("active_reserved", "active_reserved_start", "active_reserved_size", "Active reserved RAM"),
    ("dynamic", "dynamic_start", "dynamic_size", "Dynamic telemetry slots"),
)


def _humanize(value):
    text = str(value).replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:] if text else ""


def _slug(value):
    slug = re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")
    return slug or "item"


def _hex(value, digits=6):
    return f"0x{int(value):0{digits}X}"


def _addr8(value):
    return f"{int(value):08x}"


def _applicable_roms(spec, manifest, family):
    if (
        spec.get("kind") == "layout"
        and family
        and family.get("fields", {}).get("same_address_inheritance")
        and spec.get("source_rom") == family.get("fields", {}).get("canonical")
    ):
        members = family.get("fields", {}).get("members", ())
        if manifest["rom"] in members:
            return sorted(str(item) for item in members)
    return [manifest["rom"]]


def _stock_index(architecture, knowledge):
    """Index bound stock Architecture nodes by address and (kind, address)."""
    by_addr = defaultdict(list)
    by_kind_addr = {}
    if not architecture or not knowledge:
        return by_addr, by_kind_addr
    view = knowledge.model(architecture["layout"], architecture["image"])
    for node in sorted(
        view.nodes.values(),
        key=lambda item: (STOCK_KIND_PRIORITY.get(item.kind, 99), item.id),
    ):
        address = int(node.addr, 16)
        by_addr[address].append(node)
        by_kind_addr.setdefault((node.kind, address), node)
    return by_addr, by_kind_addr


def _find_stock_node(by_addr, by_kind_addr, address, preferred_kinds=()):
    for kind in preferred_kinds:
        found = by_kind_addr.get((kind, address))
        if found is not None:
            return found
    candidates = by_addr.get(address)
    return candidates[0] if candidates else None


def _published_definition_entries(manifest, root):
    """Read published definition tables, switches, and explicit ROM axes from the JSON pack."""
    source = manifest.get("definition_pack") or manifest.get("published_definition")
    if not source:
        return None, []
    path = Path(source)
    if not path.is_absolute():
        path = root / path
    if not path.exists():
        return None, []
    by_id = rom_defs_pack.load_resolved_pack(path)
    target_rom = str(manifest.get("rom") or "").strip()
    rom_entry = by_id.get(target_rom) if target_rom else (next(iter(by_id.values())) if len(by_id) == 1 else None)
    if rom_entry is None:
        return None, []
    try:
        display = path.resolve().relative_to(root).as_posix()
    except ValueError:
        display = str(path)
    entries = []
    for table in rom_entry.get("tables") or ():
        name = (table.get("name") or "").strip()
        category = (table.get("category") or "").strip()
        table_type = (table.get("type") or "").strip()
        storage = (table.get("storage_type") or "").strip()
        if table_type == "Switch":
            states = table.get("states") or ()
            if states and any(st.get("segments") for st in states):
                for seg_idx, seg0 in enumerate(states[0].get("segments") or ()):
                    seg_addr = seg0.get("address")
                    if seg_addr is None:
                        continue
                    seg_size = max(
                        1,
                        max(len(bytes.fromhex(st["segments"][seg_idx]["data_hex"])) for st in states),
                    )
                    entries.append({
                        "start": int(seg_addr),
                        "end": int(seg_addr) + seg_size,
                        "name": name,
                        "category": category,
                        "type": table_type,
                        "storage": storage,
                        "axes": [],
                    })
                continue
            address = table.get("address")
            if address is None:
                continue
            size = max(1, max(len(bytes.fromhex(st["data_hex"])) for st in states)) if states else 1
            entries.append({
                "start": int(address),
                "end": int(address) + size,
                "name": name,
                "category": category,
                "type": table_type,
                "storage": storage,
                "axes": [],
            })
            continue

        address = table.get("address")
        if address is None:
            continue
        width = STORAGE_BYTES.get(storage, 1)
        try:
            sizex = max(1, int(table.get("size_x", 1)))
            sizey = max(1, int(table.get("size_y", 1)))
        except (TypeError, ValueError):
            sizex, sizey = 1, 1
        size = max(1, sizex * sizey * width)
        axes = []
        for axis_key, axis_type in (("x_axis", "X Axis"), ("y_axis", "Y Axis")):
            axis = table.get(axis_key)
            if not axis or axis.get("kind") != "rom" or axis.get("address") is None:
                continue
            axis_storage = (axis.get("storage_type") or "").strip()
            axis_width = STORAGE_BYTES.get(axis_storage, 1)
            try:
                axis_len = max(1, int(axis.get("length", 1)))
            except (TypeError, ValueError):
                axis_len = 1
            axes.append({
                "address": int(axis["address"]),
                "size": max(1, axis_len * axis_width),
                "name": (axis.get("name") or "").strip(),
                "type": axis_type,
                "storage": axis_storage,
            })
        entries.append({
            "start": int(address),
            "end": int(address) + size,
            "name": name,
            "category": category,
            "type": table_type,
            "storage": storage,
            "axes": axes,
        })
    return display, entries


def discover_patch_specs(manifest, family, root, display_path):
    """Combine manifest-declared patches with auto-discovered tracked patch sources.

    Any tracked ``patches/*-layout.toml`` matching the ROM (or its exact-code
    family canonical ROM) and any matching ``patches/rom-address-profiles.toml``
    entry is included automatically so new patches appear in the atlas without
    editing per-ROM manifests.
    """
    specs = [dict(item) for item in manifest.get("patch", ())]
    rom = manifest["rom"]
    declared_paths = set()
    declared_ids = set()
    has_address_profile = False
    for item in specs:
        if "id" in item:
            declared_ids.add(item["id"])
        if item.get("kind") == "address-profile":
            has_address_profile = True
        if "path" in item:
            raw_path = Path(item["path"])
            resolved = raw_path.resolve() if raw_path.is_absolute() else (root / raw_path).resolve()
            declared_paths.add(resolved)

    same_address = bool(family and family.get("fields", {}).get("same_address_inheritance"))
    canonical = family["fields"].get("canonical") if same_address else None
    members = set(family["fields"].get("members", ())) if same_address else set()

    patches_dir = Path(root) / "patches"
    if patches_dir.is_dir():
        for layout_path in sorted(patches_dir.glob("*-layout.toml")):
            resolved = layout_path.resolve()
            if resolved in declared_paths:
                continue
            try:
                with layout_path.open("rb") as handle:
                    raw = tomllib.load(handle)
            except (OSError, tomllib.TOMLDecodeError):
                continue
            source_rom = raw.get("rom")
            if not isinstance(source_rom, str) or not source_rom:
                continue
            matches_rom = source_rom == rom or (
                same_address and source_rom == canonical and rom in members
            )
            if not matches_rom:
                continue
            patch_id = layout_path.stem.removesuffix("-layout")
            if patch_id in declared_ids:
                continue
            specs.append({
                "id": patch_id,
                "label": PATCH_LABELS.get(patch_id, _humanize(patch_id)),
                "kind": "layout",
                "status": "composed" if rom in runtime_targets.SUPPORTED_ROMS else "candidate",
                "source_rom": source_rom,
                "path": display_path(layout_path),
            })
            declared_ids.add(patch_id)
            declared_paths.add(resolved)

    if not has_address_profile:
        default_registry = rom_address_profiles.DEFAULT_REGISTRY
        if default_registry.is_file():
            profiles_by_rom = rom_address_profiles.load_registry(default_registry)
            if rom in profiles_by_rom:
                specs.append({
                    "id": "runtime-address-profile",
                    "label": "Unified production runtime profile",
                    "kind": "address-profile",
                    "status": "composed" if rom in runtime_targets.SUPPORTED_ROMS else "candidate",
                    "path": display_path(default_registry),
                })

    return specs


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

    stock_by_addr, stock_by_kind_addr = _stock_index(architecture, knowledge)
    object_by_id = {item["id"]: item for item in objects}
    switches_by_start = defaultdict(list)
    def_maps_by_start = defaultdict(list)
    for item in objects:
        if item["kind"] == "definition-switch":
            switches_by_start[item["start"]].append(item)
        elif item["kind"] == "definition-map":
            def_maps_by_start[item["start"]].append(item)

    nodes_by_id = {}
    edges_by_key = {}
    patches_meta = []
    blocks_meta = []
    registered_patches = set()
    # Explicit lookup tables for resolving hook -> payload and config -> parameter bindings.
    code_by_entry = {}
    code_by_patch_key = {}
    ram_by_start = {}
    ram_ranges_by_patch = defaultdict(list)
    flash_containers_by_patch = defaultdict(list)
    claimed_ranges_by_patch = defaultdict(list)
    deferred_hooks = []
    deferred_dids = []

    def register_patch(p_id, p_label, p_kind, p_status, p_roms, p_source):
        if p_id in registered_patches:
            return
        registered_patches.add(p_id)
        patches_meta.append({
            "id": p_id,
            "label": p_label,
            "status": p_status,
            "kind": p_kind,
            "roms": list(p_roms),
            "profiles": [p_status],
            "source": p_source,
        })
        blocks_meta.append({
            "id": f"patch:{p_id}",
            "name": p_label,
            "patch": p_id,
            "status": p_status,
            "profiles": [p_status],
            "roms": list(p_roms),
            "source": p_source,
        })

    def link_address_objects(node_id, ids):
        linked = []
        for obj_id in ids:
            item = object_by_id.get(obj_id)
            if item is not None:
                item["patchNodeId"] = node_id
                linked.append(obj_id)
        return linked

    def add_node(
        *,
        node_id,
        kind,
        marker,
        patch_id,
        patch_label,
        status,
        roms,
        label,
        full_label,
        start,
        end,
        space,
        source,
        description="",
        address_object_ids=(),
        exact_extent=True,
        meta=None,
    ):
        linked = link_address_objects(node_id, address_object_ids)
        profiles = [status]
        node = {
            "id": node_id,
            "kind": kind,
            "marker": marker,
            "patch": patch_id,
            "patchLabel": patch_label,
            "patchStatus": status,
            "block": f"patch:{patch_id}",
            "roms": list(roms),
            "profiles": profiles,
            "label": label,
            "fullLabel": full_label,
            "addr": _addr8(start),
            "start": int(start),
            "end": int(end),
            "space": space,
            "exactExtent": bool(exact_extent),
            "source": source,
            "description": description or "",
            "addressObjectId": linked[0] if linked else None,
            "addressObjectIds": linked,
            "meta": dict(meta or {}),
        }
        nodes_by_id[node_id] = node
        return node

    def add_edge(source_id, target_id, *, kind, role, patch_id, status, source, binding):
        if source_id == target_id:
            return
        key = (source_id, target_id, kind, role, patch_id)
        if key in edges_by_key:
            return
        edges_by_key[key] = {
            "from": source_id,
            "to": target_id,
            "kind": kind,
            "role": role,
            "patch": patch_id,
            "profiles": [status],
            "source": source,
            "binding": binding,
        }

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
            register_patch(patch_id, patch_label, spec_kind, status, roms, display_path(path))

        if spec_kind == "layout":
            with path.open("rb") as handle:
                raw = tomllib.load(handle)
            source_name = display_path(path)
            if "claimed_rom_start" in raw and "claimed_rom_end" in raw:
                claimed_ranges_by_patch[patch_id].append(
                    (raw["claimed_rom_start"], raw["claimed_rom_end"], status, roms, patch_label, source_name)
                )
            if "owned_rom_start" in raw and "owned_rom_end" in raw:
                claimed_ranges_by_patch[patch_id].append(
                    (raw["owned_rom_start"], raw["owned_rom_end"], status, roms, patch_label, source_name)
                )
            for ext in raw.get("claimed_rom_extension", ()):
                claimed_ranges_by_patch[patch_id].append(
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
                add_node(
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
                code_by_entry[entry] = node_id
                code_by_patch_key[(patch_id, row["key"])] = node_id

            for unit in raw.get("assembly_unit", ()):
                if unit.get("code_regions"):
                    continue
                node_id = f"patch:{patch_id}:patch-data:assembly-{unit['key']}"
                full_label = f"{patch_label}: {_humanize(unit['key'])}"
                add_node(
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
                flash_containers_by_patch[patch_id].append(
                    (unit["start"], unit["end"], node_id, status, roms, patch_label, source_name)
                )

            if "configuration_address" in raw and "configuration_size" in raw:
                start = raw["configuration_address"]
                end = start + raw["configuration_size"]
                node_id = f"patch:{patch_id}:patch-configuration:configuration"
                add_node(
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
                flash_containers_by_patch[patch_id].append(
                    (start, end, node_id, status, roms, patch_label, source_name)
                )

            if "efficiency_address" in raw and "efficiency_size" in raw:
                start = raw["efficiency_address"]
                end = start + raw["efficiency_size"]
                node_id = f"patch:{patch_id}:patch-data:efficiency"
                add_node(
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
                flash_containers_by_patch[patch_id].append(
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
                    add_node(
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
                    flash_containers_by_patch[patch_id].append(
                        (start, end, node_id, status, roms, patch_label, source_name)
                    )
                if "ram_start" in sub and "ram_size" in sub:
                    ram_start = sub["ram_start"]
                    ram_end = ram_start + sub["ram_size"]
                    ram_id = f"patch:{patch_id}:patch-ram-data:{sub_key}"
                    add_node(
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
                    ram_by_start[ram_start] = ram_id
                    ram_ranges_by_patch[patch_id].append((ram_start, ram_end, ram_id))

            ram_table = raw.get("ram", {})
            added_ram = False
            for key, start_field, size_field, ram_label in LAYOUT_RAM_FIELDS:
                if start_field in ram_table and size_field in ram_table:
                    ram_start = ram_table[start_field]
                    ram_end = ram_start + ram_table[size_field]
                    ram_id = f"patch:{patch_id}:patch-ram-data:{key}"
                    add_node(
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
                    ram_by_start[ram_start] = ram_id
                    ram_ranges_by_patch[patch_id].append((ram_start, ram_end, ram_id))
                    added_ram = True
            if not added_ram and "active_start" in ram_table and "active_end" in ram_table:
                ram_start = ram_table["active_start"]
                ram_end = ram_table["active_end"]
                if ram_end > ram_start:
                    ram_id = f"patch:{patch_id}:patch-ram-data:active"
                    add_node(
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
                    ram_by_start[ram_start] = ram_id
                    ram_ranges_by_patch[patch_id].append((ram_start, ram_end, ram_id))

            feedback = raw.get("feedback", {})
            if "phase_counts_address" in feedback:
                start = feedback["phase_counts_address"]
                node_id = f"patch:{patch_id}:patch-data:feedback-phase-counts"
                add_node(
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
                add_node(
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
                add_node(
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
                width = (
                    fam["width"]
                    * fam["height"]
                    * (STORAGE_BYTES.get(fam["storage_type"]) or 1)
                )
                canonical = fam["canonical_address"]
                base_node = _find_stock_node(
                    stock_by_addr, stock_by_kind_addr, canonical, ("map", "axis", "rom")
                )
                ptr_id = None
                if "pointer_table" in fam:
                    ptr_start = fam["pointer_table"]
                    ptr_id = f"patch:{patch_id}:patch-pointer-table:{fam['key']}"
                    add_node(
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
                        add_edge(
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
                    adapter_id = code_by_patch_key.get((patch_id, adapter_key)) if adapter_key else None
                    if adapter_id is not None:
                        add_edge(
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
                    shadow_id = ram_by_start.get(fam["shadow_start"])
                    if shadow_id and base_node is not None:
                        add_edge(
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
                            stock_by_addr, stock_by_kind_addr, runtime_addr, ("signal", "ram")
                        )
                        if runtime_node is not None:
                            add_edge(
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
                    add_node(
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
                        add_edge(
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
                        add_edge(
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
                add_node(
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
                deferred_hooks.append((hook_id, row["address"], stock_val, repl_val, patch_id, status, source_name))

            for row in raw.get("diagnostic", ()):
                did_id = f"patch:{patch_id}:patch-diagnostic-pointer:did-{row['did']:04x}"
                short_label = f"DID 0x{row['did']:04X} {row['name']}"
                full_label = f"{patch_label}: {short_label}"
                add_node(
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
                deferred_dids.append((did_id, row["target"], patch_id, status, source_name))

        elif spec_kind == "address-profile":
            profile = rom_address_profiles.profile_for_rom(manifest["rom"], path)
            source_name = f"{display_path(path)} [profile.{profile.rom}]"
            use_projected = (
                profile.rom in runtime_targets.RELOCATED_ROMS
                and path.resolve() == rom_address_profiles.DEFAULT_REGISTRY.resolve()
            )
            if use_projected:
                target = projected_relocated_target(profile.rom)
                map_layout = target.map_layout
                telemetry_layout = target.telemetry_layout

                # 1. Projected Map Switching subsystem
                ms_id = "map-switching"
                ms_label = "Map switching"
                register_patch(ms_id, ms_label, spec_kind, status, roms, source_name)
                for span in map_layout.claimed_rom_ranges:
                    claimed_ranges_by_patch[ms_id].append(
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
                    add_node(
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
                    code_by_entry[region.entry] = node_id
                    code_by_patch_key[(ms_id, region.key)] = node_id

                for unit in map_layout.assembly_units:
                    if unit.code_regions:
                        continue
                    node_id = f"patch:{ms_id}:patch-data:assembly-{unit.key}"
                    full_label = f"{ms_label}: {_humanize(unit.key)}"
                    add_node(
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
                    flash_containers_by_patch[ms_id].append(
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
                    add_node(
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
                    ram_by_start[span.start] = ram_id
                    ram_ranges_by_patch[ms_id].append((span.start, span.end, ram_id))

                for sub_key, sub_label, sub_obj in (
                    ("cruise_free", "Cruise-free configuration", map_layout.cruise_free),
                    ("eeprom_persistence", "EEPROM persistence configuration", map_layout.eeprom_persistence),
                ):
                    if sub_obj is None:
                        continue
                    cfg_id = f"patch:{ms_id}:patch-configuration:{sub_key}"
                    add_node(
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
                    flash_containers_by_patch[ms_id].append(
                        (sub_obj.config.start, sub_obj.config.end, cfg_id, status, roms, ms_label, source_name)
                    )
                    ram_id = f"patch:{ms_id}:patch-ram-data:{sub_key}"
                    add_node(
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
                    ram_by_start[sub_obj.ram.start] = ram_id
                    ram_ranges_by_patch[ms_id].append((sub_obj.ram.start, sub_obj.ram.end, ram_id))

                fb = map_layout.feedback
                fb_phase_id = f"patch:{ms_id}:patch-data:feedback-phase-counts"
                add_node(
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
                add_node(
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
                        stock_by_addr, stock_by_kind_addr, canonical, ("map", "axis", "rom")
                    )
                    ptr_id = f"patch:{ms_id}:patch-pointer-table:{fam.key}"
                    add_node(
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
                        add_edge(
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
                        adapter_id = code_by_patch_key.get((ms_id, fam.adapter))
                        if adapter_id is not None:
                            add_edge(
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
                        shadow_id = ram_by_start.get(fam.shadow_start)
                        if shadow_id and base_node is not None:
                            add_edge(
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
                                stock_by_addr,
                                stock_by_kind_addr,
                                fam.runtime_shadow_address,
                                ("signal", "ram"),
                            )
                            if runtime_node is not None:
                                add_edge(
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
                            item["id"] for item in def_maps_by_start.get(copy_start, ())
                        )
                        add_node(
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
                            add_edge(
                                copy_id,
                                base_node.id,
                                kind="patch-data",
                                role="bank-copy-of",
                                patch_id=ms_id,
                                status=status,
                                source=source_name,
                                binding=f"family.{fam.key}.canonical_address={_hex(canonical)}",
                            )
                        add_edge(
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
                    register_patch(can_id, can_label, spec_kind, status, roms, source_name)
                    claimed_ranges_by_patch[can_id].append(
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
                        add_node(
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
                        code_by_entry[region.entry] = node_id
                        code_by_patch_key[(can_id, region.key)] = node_id

                    for unit in telemetry_layout.assembly_units:
                        if unit.code_regions:
                            continue
                        node_id = f"patch:{can_id}:patch-data:assembly-{unit.key}"
                        full_label = f"{can_label}: {_humanize(unit.key)}"
                        add_node(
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
                        flash_containers_by_patch[can_id].append(
                            (unit.span.start, unit.span.end, node_id, status, roms, can_label, source_name)
                        )

                    can_cfg_id = f"patch:{can_id}:patch-configuration:configuration"
                    add_node(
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
                    flash_containers_by_patch[can_id].append(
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
                    add_node(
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
                        add_node(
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
                        ram_by_start[span.start] = ram_id
                        ram_ranges_by_patch[can_id].append((span.start, span.end, ram_id))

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
                        add_node(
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
                        deferred_hooks.append(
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
                            deferred_hooks.append(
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
                continue

            register_patch(patch_id, patch_label, spec_kind, status, roms, display_path(path))
            claimed_ranges_by_patch[patch_id].append(
                (profile.injected_rom.start, profile.injected_rom.end, status, roms, patch_label, source_name)
            )
            injected_rom_id = f"patch:{patch_id}:patch-claim:injected-rom"
            add_node(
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
            flash_containers_by_patch[patch_id].append(
                (profile.injected_rom.start, profile.injected_rom.end, injected_rom_id, status, roms, patch_label, source_name)
            )

            injected_ram_id = f"patch:{patch_id}:patch-ram-data:injected_ram"
            add_node(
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
            ram_by_start[profile.injected_ram.start] = injected_ram_id
            ram_ranges_by_patch[patch_id].append(
                (profile.injected_ram.start, profile.injected_ram.end, injected_ram_id)
            )

            if profile.extra_cvtc_storage is not None:
                extra = profile.extra_cvtc_storage
                adapter_id = f"patch:{patch_id}:patch-code:extra_cvtc_adapter"
                add_node(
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
                code_by_entry[extra.adapter.start] = adapter_id
                ptr_id = f"patch:{patch_id}:patch-pointer-table:extra_cvtc"
                add_node(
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
                add_edge(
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
                add_node(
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
                code_by_entry[ign.adapter.start] = adapter_id
                family_map = profile.map_family_by_key
                for fam in ign.families:
                    canonical = family_map.get(fam.key)
                    base_node = (
                        _find_stock_node(stock_by_addr, stock_by_kind_addr, canonical, ("map", "rom"))
                        if canonical is not None
                        else None
                    )
                    ptr_id = f"patch:{patch_id}:patch-pointer-table:{fam.key}"
                    add_node(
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
                    add_edge(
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
                        add_edge(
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
                        add_node(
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
                            add_edge(
                                copy_id,
                                base_node.id,
                                kind="patch-data",
                                role="bank-copy-of",
                                patch_id=patch_id,
                                status=status,
                                source=source_name,
                                binding=f"map_families.{fam.key}={_hex(canonical)}",
                            )
                        add_edge(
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
                add_node(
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
                claimed_ranges_by_patch[patch_id].append(
                    (cf.rom.start, cf.rom.end, status, roms, patch_label, source_name)
                )
                code_by_entry[cf.startup_wrapper.start] = cf_rom_id
                cf_ram_id = f"patch:{patch_id}:patch-ram-data:cruise_free"
                add_node(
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
                ram_by_start[cf.ram.start] = cf_ram_id
                ram_ranges_by_patch[patch_id].append((cf.ram.start, cf.ram.end, cf_ram_id))

            if profile.eeprom_persistence is not None:
                ep = profile.eeprom_persistence
                ep_rom_id = f"patch:{patch_id}:patch-code:eeprom_persistence"
                add_node(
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
                claimed_ranges_by_patch[patch_id].append(
                    (ep.rom.start, ep.rom.end, status, roms, patch_label, source_name)
                )
                ep_ram_id = f"patch:{patch_id}:patch-ram-data:eeprom_persistence"
                add_node(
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
                ram_by_start[ep.ram.start] = ep_ram_id
                ram_ranges_by_patch[patch_id].append((ep.ram.start, ep.ram.end, ep_ram_id))

            for group, hooks in (
                ("map", profile.map_hooks),
                ("rolling", profile.rolling_hooks),
                ("can", profile.can_hooks),
            ):
                for hook in hooks:
                    hook_id = f"patch:{patch_id}:patch-hook:{group}-{hook.key}"
                    short_label = _humanize(hook.key)
                    full_label = f"{patch_label}: {short_label}"
                    add_node(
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
                    deferred_hooks.append(
                        (hook_id, hook.address, hook.stock, hook.replacement, patch_id, status, source_name)
                    )

            for binding in profile.rolling_diagnostics:
                did_id = f"patch:{patch_id}:patch-diagnostic-pointer:did-{binding.did:04x}"
                short_label = f"DID 0x{binding.did:04X} {_humanize(binding.key)}"
                full_label = f"{patch_label}: {short_label}"
                add_node(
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
                deferred_dids.append((did_id, binding.target, patch_id, status, source_name))

    # Resolve deferred explicit hook -> payload, hook -> stock, and hook -> site bindings.
    all_ram_ranges = [entry for ranges in ram_ranges_by_patch.values() for entry in ranges]
    all_flash_containers = [entry for ranges in flash_containers_by_patch.values() for entry in ranges]

    for hook_id, address, stock_val, repl_val, patch_id, status, source_name in deferred_hooks:
        if isinstance(repl_val, int):
            target_id = code_by_entry.get(repl_val) or ram_by_start.get(repl_val)
            if target_id is None:
                for ram_start, ram_end, ram_id in all_ram_ranges:
                    if ram_start <= repl_val < ram_end:
                        target_id = ram_id
                        break
            if target_id is None:
                for start, end, container_id, _st, _roms, _pl, _src in flash_containers_by_patch.get(patch_id, ()):
                    if start <= repl_val < end:
                        target_id = container_id
                        break
            if target_id is not None:
                add_edge(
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
            chained = code_by_entry.get(stock_val)
            if chained is not None:
                add_edge(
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
                    stock_by_addr, stock_by_kind_addr, stock_val, ("function", "map", "signal", "rom")
                )
                if stock_node is not None:
                    add_edge(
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
            stock_by_addr, stock_by_kind_addr, address, ("rom", "function", "map")
        )
        if site_node is not None:
            add_edge(
                hook_id,
                site_node.id,
                kind="patch-control",
                role="patches-site",
                patch_id=patch_id,
                status=status,
                source=source_name,
                binding=f"hook.address={_hex(address, 8)}",
            )

    # Resolve deferred explicit DID -> RAM bindings.
    for did_id, target_addr, patch_id, status, source_name in deferred_dids:
        for ram_start, ram_end, ram_id in ram_ranges_by_patch.get(patch_id, ()) or all_ram_ranges:
            if ram_start <= target_addr < ram_end:
                add_edge(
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

    # Enrich bank copies and emit explicit editor parameters and custom axes from the JSON definition pack.
    def_source, def_entries = _published_definition_entries(manifest, root)
    map_copies_by_start = {
        node["start"]: node
        for node in nodes_by_id.values()
        if node["kind"] == "patch-map-copy"
    }
    patch_axes_by_key = {}

    def find_claimed_owner(address):
        for p_id, ranges in claimed_ranges_by_patch.items():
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
                    stock_by_addr, stock_by_kind_addr, axis_addr, ("axis", "rom")
                )
                if stock_axis is not None:
                    add_edge(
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
                            patch_axes_by_key[axis_id] = add_node(
                                node_id=axis_id,
                                kind="patch-axis",
                                marker="injected",
                                patch_id=p_id,
                                patch_label=p_label,
                                status=st,
                                roms=rms,
                                label=axis["name"] or f"Custom axis {_hex(axis_addr)}",
                                full_label=axis["name"] or f"{p_label}: Custom axis {_hex(axis_addr)}",
                                start=axis_addr,
                                end=min(rom_size, axis_addr + axis["size"]),
                                space="flash",
                                source=def_source,
                                description="Custom calibration axis published in the editor definition.",
                                meta={"storage": axis["storage"], "axisType": axis["type"]},
                            )
                        add_edge(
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
        for p_id, containers in flash_containers_by_patch.items():
            matched_container = None
            for c_start, c_end, c_id, st, rms, p_label, _src in containers:
                if c_start <= start < c_end:
                    matched_container = (c_id, st, rms, p_label)
                    break
            if matched_container is None:
                continue
            c_id, st, rms, p_label = matched_container
            param_id = f"patch:{p_id}:patch-parameter:{start:08x}:{_slug(entry['name'])}"
            if param_id in nodes_by_id:
                break
            matching_switches = [item["id"] for item in switches_by_start.get(start, ())]
            addr_ids = tuple(matching_switches) if matching_switches else (c_id,)
            # Keep the container's own patchNodeId pointing to the container itself.
            linked_ids = link_address_objects(param_id, matching_switches) if matching_switches else []
            container_obj = object_by_id.get(c_id)
            fallback_obj_id = linked_ids[0] if linked_ids else (c_id if container_obj is not None else None)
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
                "description": f"Editor parameter published under {entry['category']}." if entry["category"] else "Published patch editor parameter.",
                "addressObjectId": fallback_obj_id,
                "addressObjectIds": linked_ids or ([fallback_obj_id] if fallback_obj_id else []),
                "meta": {
                    "category": entry["category"],
                    "tableType": entry["type"],
                    "storage": entry["storage"],
                    "containerId": c_id,
                },
            }
            nodes_by_id[param_id] = node
            add_edge(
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

    # Build profiles list in deterministic order.
    profiles = [stock_profile]
    present_statuses = {item["status"] for item in patches_meta}
    for status in PROFILE_ORDER:
        if status not in present_statuses:
            continue
        profiles.append({
            "id": status,
            "label": PROFILE_LABELS.get(status, _humanize(status)),
            "hasPatches": True,
            "patches": [item["id"] for item in patches_meta if item["status"] == status],
        })
    for status in sorted(present_statuses - set(PROFILE_ORDER)):
        profiles.append({
            "id": status,
            "label": _humanize(status),
            "hasPatches": True,
            "patches": [item["id"] for item in patches_meta if item["status"] == status],
        })

    default_profile = (
        "composed"
        if any(item["id"] == "composed" for item in profiles)
        else (profiles[1]["id"] if len(profiles) > 1 else "stock")
    )

    sorted_nodes = sorted(
        nodes_by_id.values(),
        key=lambda item: (item["patch"], item["kind"], item["start"], item["id"]),
    )
    sorted_edges = sorted(
        edges_by_key.values(),
        key=lambda item: (item["patch"], item["from"], item["to"], item["kind"], item["role"]),
    )

    return {
        "defaultProfile": default_profile,
        "profiles": profiles,
        "patches": patches_meta,
        "blocks": blocks_meta,
        "nodes": sorted_nodes,
        "edges": sorted_edges,
    }
