"""Manifest schema, registry resolution, image loading, and helpers for romviz models."""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import tomllib

from patches import rom_address_profiles
from patches import rom_checksums
from patches import runtime_targets
from tools import rom_homology
from tools.mapkit import rom_defs_pack


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST_DIR = Path(__file__).with_name("roms")
DEFAULT_IMAGE_REGISTRY = ROOT / "rom-images" / "roms.csv"
LAYERS = (
    ("structure", "Firmware structure"),
    ("maps", "Maps and calibrations"),
    ("axes", "Axes"),
    ("diagnostics", "Diagnostics"),
    ("patches", "Custom patches"),
    ("integrity", "Integrity domains"),
)
STORAGE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "float32": 4,
}
GENERIC_FUNCTION_RE = re.compile(r"^(?:FUN|thunk_FUN)_[0-9a-fA-F]+$")
ADDRESS_RE = re.compile(r"^(?:0x)?([0-9a-fA-F]{1,8})$")
MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "rom",
        "label",
        "annotation_source",
        "image_registry",
        "identity_registry",
        "map_ledger",
        "axes",
        "interpolation",
        "reviewed_functions",
        "diagnostic_bindings",
        "dtc",
        "overrides",
        "definition_pack",
        "published_definition",
        "checksum_registry",
        "warnings",
        "metadata",
        "patch",
        "architecture",
    }
)
ARCHITECTURE_FIELDS = frozenset({"layout"})


class ModelError(ValueError):
    """Raised when visualization inputs violate their declared contract."""


def _current_root():
    facade = sys.modules.get("tools.romviz.model")
    if facade is not None and hasattr(facade, "ROOT"):
        return facade.ROOT
    return ROOT


def _repo_path(value):
    path = Path(value).expanduser()
    return path if path.is_absolute() else _current_root() / path


def _display_path(path):
    path = Path(path)
    try:
        return path.resolve().relative_to(_current_root()).as_posix()
    except ValueError:
        return str(path)


def _read_csv(path):
    path = Path(path)
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        rows = []
        for row in reader:
            row["_line"] = reader.line_num
            rows.append(row)
    return rows


def _parse_address(value, context="address"):
    if isinstance(value, int):
        result = value
    elif isinstance(value, str):
        match = ADDRESS_RE.fullmatch(value.strip())
        if not match:
            raise ModelError(f"{context}: invalid address {value!r}")
        result = int(match.group(1), 16)
    else:
        raise ModelError(f"{context}: invalid address {value!r}")
    if result < 0:
        raise ModelError(f"{context}: negative address")
    return result


def _hex(value, width=6):
    return f"0x{value:0{width}X}"


def _storage_width(storage):
    return STORAGE_BYTES.get((storage or "").strip().lower())


def _dimension(value):
    value = (value or "").strip()
    match = re.fullmatch(r"1D-(\d+)", value)
    if match:
        return int(match.group(1)), 1
    match = re.fullmatch(r"(\d+)x(\d+)", value)
    if match:
        return int(match.group(1)), int(match.group(2))
    raise ModelError(f"unsupported map dimension {value!r}")


def _address_list(value, context="address list"):
    return [
        _parse_address(item, context)
        for item in (value or "").split(";")
        if item.strip()
    ]


def _first_sentence(value, fallback, limit=88):
    text = " ".join((value or "").strip().split())
    if not text:
        return fallback
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 1].rstrip() + "..."


def _humanize(value):
    return " ".join(part.capitalize() for part in value.replace("_", " ").split())


def _meta(**values):
    return [
        {"label": label.replace("_", " ").capitalize(), "value": str(value)}
        for label, value in values.items()
        if value not in (None, "", [], ())
    ]


def _object(
    *,
    object_id,
    layer,
    kind,
    start,
    end,
    label,
    source,
    description="",
    note="",
    confidence="",
    role="",
    reviewed=True,
    exact_extent=True,
    patch="",
    patch_status="",
    tags=(),
    meta=(),
    related=(),
):
    start = int(start)
    end = int(end)
    if start < 0 or end <= start:
        raise ModelError(f"{object_id}: invalid range [{start:#x}, {end:#x})")
    return {
        "id": object_id,
        "layer": layer,
        "kind": kind,
        "start": start,
        "end": end,
        "label": label,
        "source": source,
        "description": description or "",
        "note": note or "",
        "confidence": confidence or "",
        "role": role or "",
        "reviewed": bool(reviewed),
        "exactExtent": bool(exact_extent),
        "patch": patch or "",
        "patchStatus": patch_status or "",
        "tags": sorted({str(item) for item in tags if item}),
        "meta": list(meta),
        "related": list(related),
    }


def _load_manifest(path):
    path = Path(path)
    with path.open("rb") as source:
        raw = tomllib.load(source)
    required = {"schema_version", "rom", "label", "image_registry"}
    missing = sorted(required - set(raw))
    extra = sorted(set(raw) - MANIFEST_FIELDS)
    if raw.get("schema_version") != 2 or missing or extra:
        raise ModelError(
            f"{path}: unsupported manifest; missing={missing}; extra={extra}"
        )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", raw["rom"]):
        raise ModelError(f"{path}: invalid ROM label")
    source_fields = {"map_ledger", "axes", "interpolation"}
    present_sources = source_fields & set(raw)
    if present_sources and present_sources != source_fields:
        raise ModelError(
            f"{path}: canonical map source is incomplete; "
            f"missing={sorted(source_fields - present_sources)}"
        )
    if present_sources and "definition_pack" in raw:
        raise ModelError(f"{path}: canonical map source and definition_pack conflict")
    if "published_definition" in raw and "definition_pack" in raw:
        raise ModelError(
            f"{path}: definition_pack is the published definition; "
            "published_definition conflicts with it"
        )
    warnings = raw.get("warnings", [])
    if not isinstance(warnings, list) or any(
        not isinstance(value, str) or not value.strip() for value in warnings
    ):
        raise ModelError(f"{path}: warnings must be an array of nonempty strings")
    if "metadata" in raw and not isinstance(raw["metadata"], dict):
        raise ModelError(f"{path}: metadata must be a table")
    if "patch" in raw and not isinstance(raw["patch"], list):
        raise ModelError(f"{path}: patch must be an array of tables")
    if "architecture" in raw:
        _check_architecture_table(path, raw["architecture"])
    raw["_path"] = path
    return raw


def _check_architecture_table(path, table):
    if not isinstance(table, dict):
        raise ModelError(f"{path}: architecture must be a table")
    missing = sorted(ARCHITECTURE_FIELDS - set(table))
    extra = sorted(set(table) - ARCHITECTURE_FIELDS)
    if missing or extra:
        raise ModelError(
            f"{path}: architecture fields differ; missing={missing}; extra={extra}"
        )
    if not isinstance(table["layout"], str) or not re.fullmatch("[0-9a-z]+", table["layout"]):
        raise ModelError(f"{path}: architecture.layout must name a layout")


def resolve_manifest(value):
    candidate = Path(value)
    if candidate.suffix == ".toml" or candidate.exists():
        return candidate.resolve()
    return (DEFAULT_MANIFEST_DIR / f"{value}.toml").resolve()


def registered_roms(registry=DEFAULT_IMAGE_REGISTRY):
    """Return every active registered flash ROM in deterministic registry order."""
    roms = tuple(
        row.get("rom", "").strip()
        for row in _read_csv(registry)
        if row.get("rom", "").strip()
        and (row.get("stage", "").strip() or "active") != "parked"
    )
    if len(roms) != len(set(roms)):
        raise ModelError(f"{registry}: duplicate ROM labels")
    return roms


def registered_manifests(registry=DEFAULT_IMAGE_REGISTRY):
    """Resolve one tracked romviz manifest for every registered flash ROM."""
    roms = registered_roms(registry)
    paths = tuple(resolve_manifest(rom) for rom in roms)
    missing = [path for path in paths if not path.is_file()]
    if missing:
        raise ModelError(
            "registered ROM manifests are missing: "
            + ", ".join(_display_path(path) for path in missing)
        )
    return paths


def validate_manifest_completeness(manifest_paths=None, registry=DEFAULT_IMAGE_REGISTRY):
    """Ensure every ROM manifest declares every tracked registry source available for it."""
    paths = tuple(
        Path(path).resolve()
        for path in (manifest_paths if manifest_paths is not None else registered_manifests(registry))
    )
    manifests = {}
    for path in paths:
        manifest = _load_manifest(path)
        manifests[manifest["rom"]] = manifest

    profiles_by_rom = rom_address_profiles.load_registry()
    _checksum_layouts, checksum_by_rom = rom_checksums.load_registry()
    _settings, families, _relationships = rom_homology.load_homology()
    root = _current_root()
    identity_path = root / "defs" / "rom-identities.toml"
    identities = {}
    if identity_path.is_file():
        with identity_path.open("rb") as source:
            identities = tomllib.load(source).get("rom", {})
    pack_path = root / "defs" / "rom-defs"
    pack_roms = {}
    if pack_path.exists():
        try:
            pack_roms = rom_defs_pack.load_resolved_pack(pack_path)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise ModelError(f"definition pack cannot be loaded: {pack_path}: {error}") from error

    layout_by_rom = {}
    exact_family_by_rom = {}
    for family in families.values():
        for layout_key, layout_roms in (family.get("layouts") or {}).items():
            members = (layout_roms,) if isinstance(layout_roms, str) else tuple(layout_roms)
            for member in members:
                layout_by_rom[member] = layout_key
        if family.get("same_address_inheritance"):
            canonical = family.get("canonical")
            for member in family.get("members", ()):
                exact_family_by_rom[member] = canonical

    errors = []
    for rom, manifest in sorted(manifests.items()):
        rel = _display_path(manifest["_path"])
        if rom in pack_roms:
            declared_def = manifest.get("definition_pack") or manifest.get("published_definition")
            if not declared_def:
                errors.append(
                    f"{rel}: {rom} is present in defs/rom-defs but neither definition_pack nor published_definition is declared"
                )
        dtc_candidate = root / "defs" / "registries" / f"{rom}.dtc.csv"
        if dtc_candidate.is_file() and "dtc" not in manifest:
            errors.append(
                f"{rel}: defs/registries/{rom}.dtc.csv exists but dtc is not declared"
            )
        if rom in identities and "identity_registry" not in manifest:
            errors.append(
                f"{rel}: {rom} is registered in defs/rom-identities.toml but identity_registry is not declared"
            )
        if rom in checksum_by_rom and "checksum_registry" not in manifest:
            errors.append(
                f"{rel}: {rom} has a checksum layout in patches/checksum-layouts.toml but checksum_registry is not declared"
            )
        expected_layout = layout_by_rom.get(rom)
        if expected_layout is not None:
            declared_layout = (manifest.get("architecture") or {}).get("layout")
            if declared_layout != expected_layout:
                errors.append(
                    f"{rel}: architecture.layout is {declared_layout!r}, expected {expected_layout!r} from rom-images/homology.toml"
                )
        patches = manifest.get("patch", ())
        if rom in profiles_by_rom:
            address_patches = [spec for spec in patches if spec.get("kind") == "address-profile"]
            if not address_patches:
                errors.append(
                    f"{rel}: {rom} is registered in patches/rom-address-profiles.toml but no address-profile [[patch]] is declared"
                )
            else:
                expected_composed = rom in runtime_targets.SUPPORTED_ROMS
                for spec in address_patches:
                    status = spec.get("status")
                    if expected_composed and status != "composed":
                        errors.append(
                            f"{rel}: {rom} is in runtime_targets.SUPPORTED_ROMS but address-profile status is {status!r} (expected 'composed')"
                        )
                    elif not expected_composed and status == "composed":
                        errors.append(
                            f"{rel}: {rom} is not in runtime_targets.SUPPORTED_ROMS but address-profile status is 'composed'"
                        )
        canonical = exact_family_by_rom.get(rom)
        if canonical and canonical != rom and canonical in manifests:
            canonical_sig = [
                (spec.get("id"), spec.get("kind"), spec.get("status"), spec.get("path"))
                for spec in manifests[canonical].get("patch", ())
            ]
            member_sig = [
                (spec.get("id"), spec.get("kind"), spec.get("status"), spec.get("path"))
                for spec in patches
            ]
            if member_sig != canonical_sig:
                errors.append(
                    f"{rel}: exact-family [[patch]] entries differ from canonical {canonical}"
                )

    if errors:
        raise ModelError(
            "romviz manifest completeness check failed:\n- " + "\n- ".join(errors)
        )
    return tuple(sorted(manifests))


def expand_manifest_values(values):
    """Expand an empty selection or the explicit all token to the registry."""
    values = list(values or [])
    all_indexes = [
        index
        for index, value in enumerate(values)
        if str(value).strip().lower() == "all"
    ]
    if not values or all_indexes == [0] and len(values) == 1:
        return list(registered_manifests())
    if all_indexes:
        raise ModelError("ROM selection 'all' cannot be combined with explicit manifests")
    return values


def _registry_image(manifest):
    registry = _repo_path(manifest["image_registry"])
    matches = [
        row
        for row in _read_csv(registry)
        if row.get("rom", "").strip() == manifest["rom"]
    ]
    if len(matches) != 1:
        raise ModelError(
            f"{registry}: expected one image for {manifest['rom']}, found {len(matches)}"
        )
    row = matches[0]
    image_path = registry.parent / row["path"]
    data = image_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != row["sha256"]:
        raise ModelError(
            f"{image_path}: SHA-256 is {digest}, expected {row['sha256']}"
        )
    return image_path, data, digest, row


def _page_metrics(data, page_size=256):
    pages = []
    for start in range(0, len(data), page_size):
        page = data[start : start + page_size]
        counts = [0] * 256
        for value in page:
            counts[value] += 1
        entropy = 0.0
        for count in counts:
            if count:
                probability = count / len(page)
                entropy -= probability * math.log2(probability)
        pages.append({
            "entropy": round(entropy / 8, 4),
            "erased": round(counts[0xFF] / len(page), 4),
        })
    return {"pageSize": page_size, "pages": pages}


def _materialize_tokens(value, target_rom):
    """Replace only explicit target placeholders in presentation text."""
    if isinstance(value, str):
        return value.replace("{target_rom}", target_rom)
    if isinstance(value, list):
        return [_materialize_tokens(item, target_rom) for item in value]
    if isinstance(value, dict):
        return {
            key: _materialize_tokens(item, target_rom)
            for key, item in value.items()
        }
    return value


def _presentation(path, target_rom):
    path = Path(path)
    with path.open("rb") as source:
        raw = _materialize_tokens(tomllib.load(source), target_rom)
    return raw, {
        _parse_address(key): value
        for key, value in raw.get("table", {}).items()
    }


def _identity(manifest):
    if "identity_registry" not in manifest:
        return dict(manifest.get("metadata", {}))
    path = _repo_path(manifest["identity_registry"])
    with path.open("rb") as source:
        document = tomllib.load(source)
    try:
        identity = document["rom"][manifest["rom"]]
    except (KeyError, TypeError) as error:
        raise ModelError(
            f"{path}: identity for {manifest['rom']} is unavailable"
        ) from error
    if not isinstance(identity, dict):
        raise ModelError(f"{path}: identity for {manifest['rom']} is not a table")
    return identity


def _family(rom):
    """Return the homology family of a ROM with the relationships that name it."""
    _, families, relationships = rom_homology.load_homology()
    keys = [key for key, family in families.items() if rom in family.get("members", ())]
    if len(keys) > 1:
        raise ModelError(f"{rom} is a member of several homology families: {keys}")
    if not keys:
        return None
    key = keys[0]
    sides = ("left_family", "right_family")
    related = []
    for relationship in relationships:
        left, right = (relationship.get(side) for side in sides)
        if key not in (left, right):
            continue
        related.append({
            "family": right if left == key else left,
            **{name: value for name, value in relationship.items() if name not in sides},
        })
    return {"key": key, "fields": dict(families[key]), "relationships": related}
