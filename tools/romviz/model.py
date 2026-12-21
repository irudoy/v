#!/usr/bin/env python3
"""Build a portable address-space model from tracked ROM evidence sources."""

from __future__ import annotations

from collections import defaultdict

from tools import rom_sources
from tools.mapkit import definition_projections
from tools.romviz import graph_atlas
from tools.romviz import patch_layer
from tools.romviz.model_address_profiles import _address_profile_objects
from tools.romviz.model_calibrations import (
    _axis_objects,
    _census_confirms,
    _editor_status,
    _function_objects,
    _geometry,
    _interp_index,
    _kb_calibration_objects,
    _kb_geometry,
    _kb_meta,
    _kb_text,
    _map_objects,
    _reviewed_functions,
)
from tools.romviz.model_definitions import (
    _checksum_objects,
    _definition_pack_objects,
    _definition_rom,
    _diagnostic_objects,
    _dtc_objects,
    _published_tables,
    _switch_hex_len,
    _switch_objects,
)
from tools.romviz.model_manifests import (
    ADDRESS_RE,
    ARCHITECTURE_FIELDS,
    DEFAULT_IMAGE_REGISTRY,
    DEFAULT_MANIFEST_DIR,
    GENERIC_FUNCTION_RE,
    LAYERS,
    MANIFEST_FIELDS,
    ROOT,
    STORAGE_BYTES,
    ModelError,
    _address_list,
    _check_architecture_table,
    _dimension,
    _display_path,
    _family,
    _first_sentence,
    _hex,
    _humanize,
    _identity,
    _load_manifest,
    _materialize_tokens,
    _meta,
    _object,
    _page_metrics,
    _parse_address,
    _presentation,
    _read_csv,
    _registry_image,
    _repo_path,
    _storage_width,
    expand_manifest_values,
    registered_manifests,
    registered_roms,
    resolve_manifest,
    validate_manifest_completeness,
)
from tools.romviz.model_patches import (
    _assembly_segments,
    _patch_layout_objects,
    _patch_objects,
    _telemetry_profile_objects,
)


def _validate_objects(objects, rom_size):
    ids = set()
    for item in objects:
        if item["id"] in ids:
            raise ModelError(f"duplicate object id {item['id']}")
        ids.add(item["id"])
        if item["layer"] not in {key for key, _label in LAYERS}:
            raise ModelError(f"{item['id']}: unknown layer {item['layer']}")
        if not (0 <= item["start"] < item["end"] <= rom_size):
            raise ModelError(f"{item['id']}: range is outside ROM")


def _architecture_binding(manifest, cache):
    """Bind an image to its layout's symbols in one current graph snapshot."""
    context = f"{_display_path(manifest['_path'])} architecture"
    if "_knowledge" not in cache:
        try:
            cache["_knowledge"] = graph_atlas.snapshot(ROOT)
        except graph_atlas.repo.KbError as error:
            raise ModelError(f"{context}: {error}") from error
    knowledge = cache["_knowledge"]
    layout = manifest["architecture"]["layout"]
    actual = knowledge.images.get(manifest["rom"])
    if layout not in knowledge.layouts or actual != layout:
        raise ModelError(f'{context}: {manifest["rom"]} belongs to {actual}, not to {layout}')
    view = knowledge.model(layout, manifest["rom"])
    return {
        "source": view.view_key,
        "mode": "layout",
        "layout": layout,
        "image": manifest["rom"],
    }


def _kb_annotations(manifest, knowledge, architecture):
    """Take the annotations of a manifest without ledgers from its KB bindings."""
    if {"reviewed_functions", "map_ledger"} & set(manifest):
        return None
    return knowledge.address_annotations(architecture["layout"], manifest["rom"])


def _bind_objects(objects, architecture, knowledge):
    """Attach semantic search and placement facts without changing geometry."""
    kinds = {
        "reviewed-function": "fn",
        "function-structure": "fn",
        "map": "tbl",
        "definition-map": "tbl",
        "kb-map": "tbl",
        "axis": "axis",
        "definition-axis": "axis",
        "kb-axis": "axis",
        "diagnostic-binding": "did",
        "dtc-record": "dtc",
    }
    layout = architecture["layout"]
    for item in objects:
        kind = kinds.get(item["kind"])
        key = f'{layout}-{item["start"]:08x}/{kind}'
        found = knowledge.symbol_keys.get(key)
        if found:
            binding = knowledge.binding(found[0], layout, architecture["image"])
            if binding["symbol"] is not None:
                item["binding"] = binding


def build_rom_model(manifest_path, architecture_cache=None):
    manifest = _load_manifest(manifest_path)
    image_path, image, digest, registry_row = _registry_image(manifest)
    rom_size = len(image)
    warnings = list(manifest.get("warnings", []))
    overrides_path = None
    overrides = {}
    presentation = {}
    if "overrides" in manifest:
        overrides_path = _repo_path(manifest["overrides"])
        overrides, presentation = _presentation(overrides_path, manifest["rom"])

    cache = {} if architecture_cache is None else architecture_cache
    architecture = knowledge = annotations = None
    if "architecture" in manifest:
        architecture = _architecture_binding(manifest, cache)
        knowledge = cache["_knowledge"]
        annotations = _kb_annotations(manifest, knowledge, architecture)
    layout = architecture["layout"] if architecture else ""

    objects = []
    objects.extend(
        _function_objects(manifest, rom_size, warnings, annotations, layout, cache=cache)
    )
    if "map_ledger" in manifest:
        map_objects, axis_uses = _map_objects(manifest, presentation, rom_size)
        objects.extend(map_objects)
        objects.extend(_axis_objects(manifest, axis_uses, rom_size))
    elif "definition_pack" in manifest:
        definition_maps, definition_axes, definition_switches = (
            _definition_pack_objects(manifest, rom_size)
        )
        objects.extend(definition_maps)
        objects.extend(definition_axes)
        objects.extend(definition_switches)
    else:
        warnings.append("Map and axis evidence is not declared for this ROM.")
    if annotations is not None:
        calibrations, conflicts = _kb_calibration_objects(
            annotations, objects, knowledge, manifest["rom"], layout, rom_size
        )
        if conflicts:
            raise ModelError(
                f"{manifest['rom']}: KB table and axis geometry disagrees with the census "
                f"or the published definition: " + "; ".join(conflicts)
            )
        objects.extend(calibrations)

    if "diagnostic_bindings" in manifest:
        objects.extend(_diagnostic_objects(manifest, rom_size))
    else:
        warnings.append("Diagnostic bindings are not declared for this ROM.")
    if "dtc" in manifest:
        objects.extend(_dtc_objects(manifest, rom_size))
    else:
        warnings.append("DTC storage evidence is not declared for this ROM.")
    if overrides_path:
        objects.extend(_switch_objects(overrides_path, overrides, rom_size))
    if "checksum_registry" in manifest:
        objects.extend(_checksum_objects(
            manifest["rom"], manifest["checksum_registry"], rom_size
        ))
    else:
        warnings.append("A checksum layout is not registered for this ROM.")
    family = _family(manifest["rom"])
    objects.extend(_patch_objects(manifest, rom_size, warnings, family))
    if architecture:
        _bind_objects(objects, architecture, knowledge)
    else:
        warnings.append("A firmware architecture model is not declared for this ROM.")
    rom_patch_layer = patch_layer.build_patch_layer(
        manifest=manifest,
        rom_size=rom_size,
        objects=objects,
        architecture=architecture,
        knowledge=knowledge,
        family=family,
        root=ROOT,
        display_path=_display_path,
    )
    _validate_objects(objects, rom_size)
    objects.sort(key=lambda item: (item["start"], item["end"], item["layer"], item["id"]))

    counts = defaultdict(int)
    reviewed_functions = 0
    structural_functions = 0
    for item in objects:
        counts[item["layer"]] += 1
        if item["kind"] in {"reviewed-function", "function-structure"}:
            structural_functions += 1
            reviewed_functions += int(item["reviewed"])

    rom_info = _identity(manifest)
    return {
        "id": manifest["rom"],
        "label": manifest["label"],
        "size": rom_size,
        "sha256": digest,
        "image": _display_path(image_path),
        "metadata": {
            "ECU ID": rom_info.get("ecuid", ""),
            "Vehicle": " ".join(filter(None, (rom_info.get("make"), rom_info.get("model")))),
            "Engine": rom_info.get("submodel", ""),
            "MCU": rom_info.get("memmodel", ""),
            "Byte order": rom_info.get("endian", ""),
            "Annotation source": manifest.get("annotation_source", manifest["rom"]),
        },
        "identity": dict(rom_info),
        "registry": {
            name: value for name, value in registry_row.items() if name != "_line"
        },
        "layout": layout,
        "family": family,
        "published": _published_tables(manifest),
        "counts": dict(counts),
        "reviewedFunctions": reviewed_functions,
        "structuralFunctions": structural_functions,
        "pageMetrics": _page_metrics(image),
        "warnings": warnings,
        "architecture": architecture,
        "patchLayer": rom_patch_layer,
        "objects": objects,
    }


def build_atlas(manifests, architecture_cache=None):
    values = expand_manifest_values(manifests)
    cache = {} if architecture_cache is None else architecture_cache
    roms = [build_rom_model(resolve_manifest(value), cache) for value in values]
    ids = [rom["id"] for rom in roms]
    if len(set(ids)) != len(ids):
        raise ModelError(f"duplicate ROM models: {ids}")
    architectures = {}
    knowledge = cache.get("_knowledge")
    models = knowledge.models.values() if knowledge else []
    for architecture in sorted(models, key=lambda item: item.view_key):
        if architecture.view_key in architectures:
            raise ModelError(f"duplicate architecture models for {architecture.view_key}")
        architectures[architecture.view_key] = architecture.export()
    found = {
        "schemaVersion": 1,
        "layers": [{"id": key, "label": label} for key, label in LAYERS],
        "roms": roms,
        "architectures": architectures,
    }
    if knowledge:
        found["coverage"] = knowledge.coverage(
            sorted({rom["architecture"]["layout"] for rom in roms if rom.get("architecture")})
        )
    return found
