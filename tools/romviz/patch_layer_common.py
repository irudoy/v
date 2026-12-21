"""Shared constants, discovery helpers, and builder state for the patch layer."""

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
    rom_entry = (
        by_id.get(target_rom)
        if target_rom
        else (next(iter(by_id.values())) if len(by_id) == 1 else None)
    )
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
                        max(
                            len(bytes.fromhex(st["segments"][seg_idx]["data_hex"])) for st in states
                        ),
                    )
                    entries.append(
                        {
                            "start": int(seg_addr),
                            "end": int(seg_addr) + seg_size,
                            "name": name,
                            "category": category,
                            "type": table_type,
                            "storage": storage,
                            "axes": [],
                        }
                    )
                continue
            address = table.get("address")
            if address is None:
                continue
            size = max(1, max(len(bytes.fromhex(st["data_hex"])) for st in states)) if states else 1
            entries.append(
                {
                    "start": int(address),
                    "end": int(address) + size,
                    "name": name,
                    "category": category,
                    "type": table_type,
                    "storage": storage,
                    "axes": [],
                }
            )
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
            axes.append(
                {
                    "address": int(axis["address"]),
                    "size": max(1, axis_len * axis_width),
                    "name": (axis.get("name") or "").strip(),
                    "type": axis_type,
                    "storage": axis_storage,
                }
            )
        entries.append(
            {
                "start": int(address),
                "end": int(address) + size,
                "name": name,
                "category": category,
                "type": table_type,
                "storage": storage,
                "axes": axes,
            }
        )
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
            specs.append(
                {
                    "id": patch_id,
                    "label": PATCH_LABELS.get(patch_id, _humanize(patch_id)),
                    "kind": "layout",
                    "status": "composed" if rom in runtime_targets.SUPPORTED_ROMS else "candidate",
                    "source_rom": source_rom,
                    "path": display_path(layout_path),
                }
            )
            declared_ids.add(patch_id)
            declared_paths.add(resolved)

    if not has_address_profile:
        default_registry = rom_address_profiles.DEFAULT_REGISTRY
        if default_registry.is_file():
            profiles_by_rom = rom_address_profiles.load_registry(default_registry)
            if rom in profiles_by_rom:
                specs.append(
                    {
                        "id": "runtime-address-profile",
                        "label": "Unified production runtime profile",
                        "kind": "address-profile",
                        "status": "composed"
                        if rom in runtime_targets.SUPPORTED_ROMS
                        else "candidate",
                        "path": display_path(default_registry),
                    }
                )

    return specs


class _PatchLayerBuilder:
    """Mutable accumulator shared across layout and profile patch builders."""

    def __init__(self, objects, architecture, knowledge):
        self.stock_by_addr, self.stock_by_kind_addr = _stock_index(architecture, knowledge)
        self.object_by_id = {item["id"]: item for item in objects}
        self.switches_by_start = defaultdict(list)
        self.def_maps_by_start = defaultdict(list)
        for item in objects:
            if item["kind"] == "definition-switch":
                self.switches_by_start[item["start"]].append(item)
            elif item["kind"] == "definition-map":
                self.def_maps_by_start[item["start"]].append(item)

        self.nodes_by_id = {}
        self.edges_by_key = {}
        self.patches_meta = []
        self.blocks_meta = []
        self.registered_patches = set()
        # Explicit lookup tables for resolving hook -> payload and config -> parameter bindings.
        self.code_by_entry = {}
        self.code_by_patch_key = {}
        self.ram_by_start = {}
        self.ram_ranges_by_patch = defaultdict(list)
        self.flash_containers_by_patch = defaultdict(list)
        self.claimed_ranges_by_patch = defaultdict(list)
        self.deferred_hooks = []
        self.deferred_dids = []

    def register_patch(self, p_id, p_label, p_kind, p_status, p_roms, p_source):
        if p_id in self.registered_patches:
            return
        self.registered_patches.add(p_id)
        self.patches_meta.append(
            {
                "id": p_id,
                "label": p_label,
                "status": p_status,
                "kind": p_kind,
                "roms": list(p_roms),
                "profiles": [p_status],
                "source": p_source,
            }
        )
        self.blocks_meta.append(
            {
                "id": f"patch:{p_id}",
                "name": p_label,
                "patch": p_id,
                "status": p_status,
                "profiles": [p_status],
                "roms": list(p_roms),
                "source": p_source,
            }
        )

    def link_address_objects(self, node_id, ids):
        linked = []
        for obj_id in ids:
            item = self.object_by_id.get(obj_id)
            if item is not None:
                item["patchNodeId"] = node_id
                linked.append(obj_id)
        return linked

    def add_node(
        self,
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
        linked = self.link_address_objects(node_id, address_object_ids)
        node = {
            "id": node_id,
            "kind": kind,
            "marker": marker,
            "patch": patch_id,
            "patchLabel": patch_label,
            "patchStatus": status,
            "block": f"patch:{patch_id}",
            "roms": list(roms),
            "profiles": [status],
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
        self.nodes_by_id[node_id] = node
        return node

    def add_edge(self, source_id, target_id, *, kind, role, patch_id, status, source, binding):
        if source_id == target_id:
            return
        key = (source_id, target_id, kind, role, patch_id)
        if key in self.edges_by_key:
            return
        self.edges_by_key[key] = {
            "from": source_id,
            "to": target_id,
            "kind": kind,
            "role": role,
            "patch": patch_id,
            "profiles": [status],
            "source": source,
            "binding": binding,
        }
