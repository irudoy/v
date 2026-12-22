"""Shared constants, discovery helpers, and builder state for the patch layer."""

from __future__ import annotations

import re
import tomllib
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict

from patches import rom_address_profiles, runtime_targets
from tools.mapkit import rom_defs_pack

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


class StockNode(Protocol):
    id: str
    kind: str
    addr: str


class ArchitectureView(Protocol):
    nodes: Mapping[str, StockNode]


class KnowledgeLike(Protocol):
    def model(self, layout: str, image: str | None = None) -> ArchitectureView: ...


class PatchMeta(TypedDict):
    id: str
    label: str
    status: str
    kind: str
    roms: list[str]
    profiles: list[str]
    source: str


class BlockMeta(TypedDict):
    id: str
    name: str
    patch: str
    status: str
    profiles: list[str]
    roms: list[str]
    source: str


class PatchNode(TypedDict):
    id: str
    kind: str
    marker: str
    patch: str
    patchLabel: str
    patchStatus: str
    block: str
    roms: list[str]
    profiles: list[str]
    label: str
    fullLabel: str
    addr: str
    start: int
    end: int
    space: str
    exactExtent: bool
    source: str
    description: str
    addressObjectId: str | None
    addressObjectIds: list[str]
    meta: dict[str, object]


PatchEdge = TypedDict(
    "PatchEdge",
    {
        "from": str,
        "to": str,
        "kind": str,
        "role": str,
        "patch": str,
        "profiles": list[str],
        "source": str,
        "binding": str,
    },
)


@dataclass(frozen=True)
class PatchContext:
    patch_id: str
    patch_label: str
    status: str
    roms: tuple[str, ...]
    source: str


@dataclass(frozen=True)
class NodeSpec:
    node_id: str
    kind: str
    marker: str
    label: str
    full_label: str
    start: int
    end: int
    space: str
    description: str = ""
    address_object_ids: tuple[str, ...] = ()
    exact_extent: bool = True
    meta: Mapping[str, object] | None = None


@dataclass(frozen=True)
class EdgeSpec:
    kind: str
    role: str
    binding: str


@dataclass(frozen=True)
class ClaimedRange:
    start: int
    end: int
    context: PatchContext


@dataclass(frozen=True)
class FlashContainer:
    start: int
    end: int
    node_id: str
    context: PatchContext


@dataclass(frozen=True)
class RamRange:
    start: int
    end: int
    node_id: str


@dataclass(frozen=True)
class DeferredHook:
    hook_id: str
    address: int
    stock: int | None
    replacement: int | None
    context: PatchContext


@dataclass(frozen=True)
class DeferredDid:
    did_id: str
    target: int
    context: PatchContext


@dataclass(frozen=True)
class PublishedAxis:
    address: int
    size: int
    name: str
    axis_type: str
    storage: str


@dataclass(frozen=True)
class PublishedEntry:
    start: int
    end: int
    name: str
    category: str
    table_type: str
    storage: str
    axes: tuple[PublishedAxis, ...]


@cache
def projected_relocated_target(rom: str) -> runtime_targets.RuntimeTarget:
    """Return the cached projected runtime layouts for one relocated ROM."""
    target = runtime_targets.project_relocated_target(rom)
    if not isinstance(target, runtime_targets.RuntimeTarget):
        raise TypeError(f"Expected RuntimeTarget for {rom}, got {type(target).__name__}")
    return target


STORAGE_BYTES: dict[str, int] = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "float32": 4,
}
PROFILE_ORDER: tuple[str, ...] = ("composed", "candidate", "available")
PROFILE_LABELS: dict[str, str] = {
    "stock": "Stock",
    "composed": "Composed",
    "candidate": "Candidate",
    "available": "Available",
}
PATCH_LABELS: dict[str, str] = {
    "map-switching": "Map switching",
    "rolling-launch": "Launch Control",
    "launch-control": "Launch Control",
    "can-telemetry": "CAN telemetry",
    "rotational-idle": "Rotational Idle",
    "live-tuning": "Live Tuning",
}
STOCK_KIND_PRIORITY: dict[str, int] = {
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
LAYOUT_RAM_FIELDS: tuple[tuple[str, str, str, str], ...] = (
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


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"Expected int, got {type(value).__name__}")
    return value


def _as_opt_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _as_mappings(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, (list, tuple)):
        return []
    return [_as_mapping(item) for item in value if isinstance(item, Mapping)]


def _positive_int(value: object, default: int = 1) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return max(1, value)
    if isinstance(value, str):
        try:
            return max(1, int(value))
        except ValueError:
            return default
    return default


def _humanize(value: object) -> str:
    text = str(value).replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:] if text else ""


def _slug(value: object) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")
    return slug or "item"


def _hex(value: int, digits: int = 6) -> str:
    return f"0x{int(value):0{digits}X}"


def _addr8(value: int) -> str:
    return f"{int(value):08x}"


def _applicable_roms(
    spec: Mapping[str, object],
    manifest: Mapping[str, object],
    family: Mapping[str, object] | None,
) -> tuple[str, ...]:
    rom = _as_str(manifest.get("rom"))
    fields = _as_mapping(family.get("fields")) if family is not None else {}
    if (
        spec.get("kind") == "layout"
        and bool(fields.get("same_address_inheritance"))
        and spec.get("source_rom") == fields.get("canonical")
    ):
        raw_members = fields.get("members")
        members = (
            [str(item) for item in raw_members] if isinstance(raw_members, (list, tuple)) else []
        )
        if rom in members:
            return tuple(sorted(members))
    return (rom,)


def _stock_index(
    architecture: Mapping[str, object] | None,
    knowledge: KnowledgeLike | None,
) -> tuple[dict[int, list[StockNode]], dict[tuple[str, int], StockNode]]:
    """Index bound stock Architecture nodes by address and (kind, address)."""
    by_addr: dict[int, list[StockNode]] = defaultdict(list)
    by_kind_addr: dict[tuple[str, int], StockNode] = {}
    if architecture is None or knowledge is None:
        return by_addr, by_kind_addr
    layout = architecture.get("layout")
    image = architecture.get("image")
    if not isinstance(layout, str) or (image is not None and not isinstance(image, str)):
        return by_addr, by_kind_addr
    view = knowledge.model(layout, image)
    for node in sorted(
        view.nodes.values(),
        key=lambda item: (STOCK_KIND_PRIORITY.get(item.kind, 99), item.id),
    ):
        address = int(node.addr, 16)
        by_addr[address].append(node)
        by_kind_addr.setdefault((node.kind, address), node)
    return by_addr, by_kind_addr


def _find_stock_node(
    by_addr: Mapping[int, Sequence[StockNode]],
    by_kind_addr: Mapping[tuple[str, int], StockNode],
    address: int,
    preferred_kinds: Sequence[str] = (),
) -> StockNode | None:
    for kind in preferred_kinds:
        found = by_kind_addr.get((kind, address))
        if found is not None:
            return found
    candidates = by_addr.get(address)
    return candidates[0] if candidates is not None and len(candidates) > 0 else None


def _load_definition_rom_entry(
    manifest: Mapping[str, object],
    root: Path,
) -> tuple[str | None, Mapping[str, object] | None]:
    source = manifest.get("definition_pack") or manifest.get("published_definition")
    if not isinstance(source, str) or not source:
        return None, None
    path = Path(source)
    if not path.is_absolute():
        path = root / path
    if not path.exists():
        return None, None
    by_id = rom_defs_pack.load_resolved_pack(path)
    target_rom = _as_str(manifest.get("rom")).strip()
    raw_entry = (
        by_id.get(target_rom)
        if target_rom
        else (next(iter(by_id.values())) if len(by_id) == 1 else None)
    )
    if not isinstance(raw_entry, Mapping):
        return None, None
    rom_entry = _as_mapping(raw_entry)
    try:
        display = path.resolve().relative_to(root).as_posix()
    except ValueError:
        display = str(path)
    return display, rom_entry


def _switch_definition_entries(table: Mapping[str, object]) -> list[PublishedEntry]:
    name = _as_str(table.get("name")).strip()
    category = _as_str(table.get("category")).strip()
    table_type = _as_str(table.get("type")).strip()
    storage = _as_str(table.get("storage_type")).strip()
    states = _as_mappings(table.get("states"))
    if states and any(st.get("segments") for st in states):
        entries: list[PublishedEntry] = []
        for seg_idx, seg0 in enumerate(_as_mappings(states[0].get("segments"))):
            seg_addr = _as_opt_int(seg0.get("address"))
            if seg_addr is None:
                continue
            seg_size = (
                max(
                    (
                        len(
                            bytes.fromhex(
                                _as_str(_as_mappings(st.get("segments"))[seg_idx].get("data_hex"))
                            )
                        )
                        for st in states
                    ),
                    default=0,
                )
                or 1
            )
            entries.append(
                PublishedEntry(
                    start=seg_addr,
                    end=seg_addr + seg_size,
                    name=name,
                    category=category,
                    table_type=table_type,
                    storage=storage,
                    axes=(),
                )
            )
        return entries

    address = _as_opt_int(table.get("address"))
    if address is None:
        return []
    size = max((len(bytes.fromhex(_as_str(st.get("data_hex")))) for st in states), default=0) or 1
    return [
        PublishedEntry(
            start=address,
            end=address + size,
            name=name,
            category=category,
            table_type=table_type,
            storage=storage,
            axes=(),
        )
    ]


def _table_axes(table: Mapping[str, object]) -> tuple[PublishedAxis, ...]:
    axes: list[PublishedAxis] = []
    for axis_key, axis_type in (("x_axis", "X Axis"), ("y_axis", "Y Axis")):
        axis = _as_mapping(table.get(axis_key))
        axis_addr = _as_opt_int(axis.get("address"))
        if axis.get("kind") != "rom" or axis_addr is None:
            continue
        axis_storage = _as_str(axis.get("storage_type")).strip()
        axis_width = STORAGE_BYTES.get(axis_storage, 1)
        axis_len = _positive_int(axis.get("length"))
        axes.append(
            PublishedAxis(
                address=axis_addr,
                size=max(1, axis_len * axis_width),
                name=_as_str(axis.get("name")).strip(),
                axis_type=axis_type,
                storage=axis_storage,
            )
        )
    return tuple(axes)


def _table_definition_entry(table: Mapping[str, object]) -> PublishedEntry | None:
    address = _as_opt_int(table.get("address"))
    if address is None:
        return None
    storage = _as_str(table.get("storage_type")).strip()
    width = STORAGE_BYTES.get(storage, 1)
    sizex = _positive_int(table.get("size_x"))
    sizey = _positive_int(table.get("size_y"))
    size = max(1, sizex * sizey * width)
    return PublishedEntry(
        start=address,
        end=address + size,
        name=_as_str(table.get("name")).strip(),
        category=_as_str(table.get("category")).strip(),
        table_type=_as_str(table.get("type")).strip(),
        storage=storage,
        axes=_table_axes(table),
    )


def _published_definition_entries(
    manifest: Mapping[str, object],
    root: Path,
) -> tuple[str | None, list[PublishedEntry]]:
    """Read published definition tables, switches, and explicit ROM axes from the JSON pack."""
    display, rom_entry = _load_definition_rom_entry(manifest, root)
    if display is None or rom_entry is None:
        return None, []
    entries: list[PublishedEntry] = []
    for table in _as_mappings(rom_entry.get("tables")):
        if _as_str(table.get("type")).strip() == "Switch":
            entries.extend(_switch_definition_entries(table))
            continue
        entry = _table_definition_entry(table)
        if entry is not None:
            entries.append(entry)
    return display, entries


def _discover_layout_specs(
    patches_dir: Path,
    rom: str,
    family: Mapping[str, object] | None,
    display_path: Callable[[Path], str],
) -> list[tuple[Path, dict[str, object]]]:
    if not patches_dir.is_dir():
        return []
    fields = _as_mapping(family.get("fields")) if family is not None else {}
    same_address = bool(fields.get("same_address_inheritance"))
    canonical = fields.get("canonical") if same_address else None
    raw_members = fields.get("members") if same_address else ()
    members = set(raw_members) if isinstance(raw_members, (list, tuple)) else set()
    status = "composed" if rom in runtime_targets.SUPPORTED_ROMS else "candidate"

    discovered: list[tuple[Path, dict[str, object]]] = []
    for layout_path in sorted(patches_dir.rglob("*-layout.toml")):
        if "tests" in layout_path.relative_to(patches_dir).parts:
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
        spec: dict[str, object] = {
            "id": patch_id,
            "label": PATCH_LABELS.get(patch_id, _humanize(patch_id)),
            "kind": "layout",
            "status": status,
            "source_rom": source_rom,
            "path": display_path(layout_path),
        }
        discovered.append((layout_path.resolve(), spec))
    return discovered


def _discover_address_profile_spec(
    rom: str,
    display_path: Callable[[Path], str],
) -> dict[str, object] | None:
    default_registry = rom_address_profiles.DEFAULT_REGISTRY
    if not default_registry.is_file():
        return None
    profiles_by_rom = rom_address_profiles.load_registry(default_registry)
    if rom not in profiles_by_rom:
        return None
    return {
        "id": "runtime-address-profile",
        "label": "Unified production runtime profile",
        "kind": "address-profile",
        "status": "composed" if rom in runtime_targets.SUPPORTED_ROMS else "candidate",
        "path": display_path(default_registry),
    }


def discover_patch_specs(
    manifest: Mapping[str, object],
    family: Mapping[str, object] | None,
    root: Path,
    display_path: Callable[[Path], str],
) -> list[dict[str, object]]:
    """Combine manifest-declared patches with auto-discovered tracked patch sources.

    Any tracked ``patches/**/*-layout.toml`` matching the ROM (or its exact-code
    family canonical ROM) and any matching ``patches/rom-address-profiles.toml``
    entry is included automatically so new patches appear in the atlas without
    editing per-ROM manifests.
    """
    specs: list[dict[str, object]] = [dict(item) for item in _as_mappings(manifest.get("patch"))]
    rom = _as_str(manifest.get("rom"))
    declared_paths: set[Path] = set()
    declared_ids: set[str] = set()
    has_address_profile = False
    for item in specs:
        item_id = item.get("id")
        if isinstance(item_id, str):
            declared_ids.add(item_id)
        if item.get("kind") == "address-profile":
            has_address_profile = True
        item_path = item.get("path")
        if isinstance(item_path, str):
            raw_path = Path(item_path)
            resolved = raw_path.resolve() if raw_path.is_absolute() else (root / raw_path).resolve()
            declared_paths.add(resolved)

    for resolved, spec in _discover_layout_specs(Path(root) / "patches", rom, family, display_path):
        patch_id = _as_str(spec.get("id"))
        if resolved in declared_paths or patch_id in declared_ids:
            continue
        specs.append(spec)
        declared_ids.add(patch_id)
        declared_paths.add(resolved)

    if not has_address_profile:
        profile_spec = _discover_address_profile_spec(rom, display_path)
        if profile_spec is not None:
            specs.append(profile_spec)

    return specs


class _PatchLayerBuilder:
    """Mutable accumulator shared across layout and profile patch builders."""

    def __init__(
        self,
        objects: Sequence[dict[str, object]],
        architecture: Mapping[str, object] | None,
        knowledge: KnowledgeLike | None,
    ) -> None:
        self.stock_by_addr, self.stock_by_kind_addr = _stock_index(architecture, knowledge)
        self.object_by_id: dict[str, dict[str, object]] = {
            _as_str(item["id"]): item for item in objects
        }
        self.switches_by_start: defaultdict[int, list[dict[str, object]]] = defaultdict(list)
        self.def_maps_by_start: defaultdict[int, list[dict[str, object]]] = defaultdict(list)
        for item in objects:
            if item.get("kind") == "definition-switch":
                self.switches_by_start[_as_int(item["start"])].append(item)
            elif item.get("kind") == "definition-map":
                self.def_maps_by_start[_as_int(item["start"])].append(item)

        self.nodes_by_id: dict[str, PatchNode] = {}
        self.edges_by_key: dict[tuple[str, str, str, str, str], PatchEdge] = {}
        self.patches_meta: list[PatchMeta] = []
        self.blocks_meta: list[BlockMeta] = []
        self.registered_patches: set[str] = set()
        # Explicit lookup tables for resolving hook -> payload and config -> parameter bindings.
        self.code_by_entry: dict[int, str] = {}
        self.code_by_patch_key: dict[tuple[str, str], str] = {}
        self.ram_by_start: dict[int, str] = {}
        self.ram_ranges_by_patch: defaultdict[str, list[RamRange]] = defaultdict(list)
        self.flash_containers_by_patch: defaultdict[str, list[FlashContainer]] = defaultdict(list)
        self.claimed_ranges_by_patch: defaultdict[str, list[ClaimedRange]] = defaultdict(list)
        self.deferred_hooks: list[DeferredHook] = []
        self.deferred_dids: list[DeferredDid] = []

    def register_patch(self, context: PatchContext, kind: str) -> None:
        if context.patch_id in self.registered_patches:
            return
        self.registered_patches.add(context.patch_id)
        self.patches_meta.append(
            {
                "id": context.patch_id,
                "label": context.patch_label,
                "status": context.status,
                "kind": kind,
                "roms": list(context.roms),
                "profiles": [context.status],
                "source": context.source,
            }
        )
        self.blocks_meta.append(
            {
                "id": f"patch:{context.patch_id}",
                "name": context.patch_label,
                "patch": context.patch_id,
                "status": context.status,
                "profiles": [context.status],
                "roms": list(context.roms),
                "source": context.source,
            }
        )

    def link_address_objects(self, node_id: str, ids: Sequence[str]) -> list[str]:
        linked: list[str] = []
        for obj_id in ids:
            item = self.object_by_id.get(obj_id)
            if item is not None:
                item["patchNodeId"] = node_id
                linked.append(obj_id)
        return linked

    def add_node(self, context: PatchContext, spec: NodeSpec) -> PatchNode:
        linked = self.link_address_objects(spec.node_id, spec.address_object_ids)
        node: PatchNode = {
            "id": spec.node_id,
            "kind": spec.kind,
            "marker": spec.marker,
            "patch": context.patch_id,
            "patchLabel": context.patch_label,
            "patchStatus": context.status,
            "block": f"patch:{context.patch_id}",
            "roms": list(context.roms),
            "profiles": [context.status],
            "label": spec.label,
            "fullLabel": spec.full_label,
            "addr": _addr8(spec.start),
            "start": int(spec.start),
            "end": int(spec.end),
            "space": spec.space,
            "exactExtent": bool(spec.exact_extent),
            "source": context.source,
            "description": spec.description,
            "addressObjectId": linked[0] if linked else None,
            "addressObjectIds": linked,
            "meta": dict(spec.meta or {}),
        }
        self.nodes_by_id[spec.node_id] = node
        return node

    def add_ram_node(self, context: PatchContext, spec: NodeSpec) -> PatchNode:
        node = self.add_node(context, spec)
        self.ram_by_start[spec.start] = spec.node_id
        self.ram_ranges_by_patch[context.patch_id].append(
            RamRange(spec.start, spec.end, spec.node_id)
        )
        return node

    def add_flash_container(self, context: PatchContext, spec: NodeSpec) -> PatchNode:
        node = self.add_node(context, spec)
        self.flash_containers_by_patch[context.patch_id].append(
            FlashContainer(spec.start, spec.end, spec.node_id, context)
        )
        return node

    def add_edge(
        self,
        source_id: str,
        target_id: str,
        context: PatchContext,
        spec: EdgeSpec,
    ) -> None:
        if source_id == target_id:
            return
        key = (source_id, target_id, spec.kind, spec.role, context.patch_id)
        if key in self.edges_by_key:
            return
        self.edges_by_key[key] = {
            "from": source_id,
            "to": target_id,
            "kind": spec.kind,
            "role": spec.role,
            "patch": context.patch_id,
            "profiles": [context.status],
            "source": context.source,
            "binding": spec.binding,
        }
