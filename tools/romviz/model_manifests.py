"""Manifest schema, registry resolution, image loading, and helpers for romviz models."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from patches import rom_address_profiles, rom_checksums, runtime_targets
from tools import rom_homology
from tools.mapkit import rom_defs_pack

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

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


@dataclass(frozen=True, slots=True)
class _ObjectSpec:
    object_id: str
    layer: str
    kind: str
    start: int
    end: int
    label: str
    source: str
    description: str = ""
    note: str = ""
    confidence: str = ""
    role: str = ""
    reviewed: bool = True
    exact_extent: bool = True
    patch: str = ""
    patch_status: str = ""
    tags: Iterable[str] = ()
    meta: Iterable[dict[str, str]] = ()
    related: Iterable[dict[str, Any]] = ()


@dataclass(frozen=True, slots=True)
class _PatchDetails:
    description: str = ""
    source: str | None = None
    meta: Sequence[dict[str, str]] = ()
    related: Sequence[dict[str, Any]] = ()


@dataclass(frozen=True, slots=True)
class _PatchScope:
    patch_id: str
    patch_label: str
    status: str
    source_name: str
    path: Path
    rom_size: int
    objects: list[dict[str, Any]]
    default_description: str = ""
    error_prefix: str = ""

    def add(
        self,
        kind: str,
        key: str,
        bounds: tuple[int, int],
        label: str,
        details: _PatchDetails | None = None,
    ) -> None:
        start, end = bounds
        if not (0 <= start < end <= self.rom_size):
            prefix = f"{self.error_prefix}:" if self.error_prefix else ""
            raise ModelError(f"{self.path}: {prefix}{kind}.{key} is outside ROM")
        extra = details if details is not None else _PatchDetails()
        self.objects.append(
            _object(
                _ObjectSpec(
                    object_id=f"patch:{self.patch_id}:{kind}:{key}",
                    layer="patches",
                    kind=kind,
                    start=start,
                    end=end,
                    label=label,
                    source=extra.source if extra.source is not None else self.source_name,
                    description=extra.description or self.default_description,
                    role=self.patch_label,
                    patch=self.patch_id,
                    patch_status=self.status,
                    tags=("patch", self.patch_id, self.status, kind),
                    meta=extra.meta,
                    related=extra.related,
                )
            )
        )


@dataclass(frozen=True, slots=True)
class _CompletenessSources:
    root: Path
    profiles_by_rom: Mapping[str, Any]
    checksum_by_rom: Mapping[str, Any]
    identities: Mapping[str, Any]
    pack_roms: Mapping[str, Any]
    layout_by_rom: Mapping[str, str]
    exact_family_by_rom: Mapping[str, str]


def _current_root() -> Path:
    facade = sys.modules.get("tools.romviz.model")
    facade_root = getattr(facade, "ROOT", None)
    if isinstance(facade_root, Path):
        return facade_root
    return ROOT


def _repo_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else _current_root() / path


def _display_path(path: str | Path) -> str:
    path = Path(path)
    try:
        return path.resolve().relative_to(_current_root()).as_posix()
    except ValueError:
        return str(path)


def _read_csv(path: str | Path) -> list[dict[str, Any]]:
    path = Path(path)
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        rows: list[dict[str, Any]] = []
        for raw_row in reader:
            row: dict[str, Any] = dict(raw_row)
            row["_line"] = reader.line_num
            rows.append(row)
    return rows


def _parse_address(value: object, context: str = "address") -> int:
    if isinstance(value, int) and not isinstance(value, bool):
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


def _hex(value: int, width: int = 6) -> str:
    return f"0x{value:0{width}X}"


def _storage_width(storage: str | None) -> int | None:
    return STORAGE_BYTES.get((storage or "").strip().lower())


def _dimension(value: str | None) -> tuple[int, int]:
    cleaned = (value or "").strip()
    match = re.fullmatch(r"1D-(\d+)", cleaned)
    if match:
        return int(match.group(1)), 1
    match = re.fullmatch(r"(\d+)x(\d+)", cleaned)
    if match:
        return int(match.group(1)), int(match.group(2))
    raise ModelError(f"unsupported map dimension {cleaned!r}")


def _address_list(value: str | None, context: str = "address list") -> list[int]:
    return [_parse_address(item, context) for item in (value or "").split(";") if item.strip()]


def _first_sentence(value: str | None, fallback: str, limit: int = 88) -> str:
    text = " ".join((value or "").strip().split())
    if not text:
        return fallback
    sentence = str(re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0])
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 1].rstrip() + "..."


def _humanize(value: str) -> str:
    return " ".join(part.capitalize() for part in value.replace("_", " ").split())


def _meta(**values: object) -> list[dict[str, str]]:
    return [
        {"label": label.replace("_", " ").capitalize(), "value": str(value)}
        for label, value in values.items()
        if value not in (None, "", [], ())
    ]


def _object(spec: _ObjectSpec) -> dict[str, Any]:
    start = int(spec.start)
    end = int(spec.end)
    if start < 0 or end <= start:
        raise ModelError(f"{spec.object_id}: invalid range [{start:#x}, {end:#x})")
    return {
        "id": spec.object_id,
        "layer": spec.layer,
        "kind": spec.kind,
        "start": start,
        "end": end,
        "label": spec.label,
        "source": spec.source,
        "description": spec.description or "",
        "note": spec.note or "",
        "confidence": spec.confidence or "",
        "role": spec.role or "",
        "reviewed": bool(spec.reviewed),
        "exactExtent": bool(spec.exact_extent),
        "patch": spec.patch or "",
        "patchStatus": spec.patch_status or "",
        "tags": sorted({str(item) for item in spec.tags if item}),
        "meta": list(spec.meta),
        "related": list(spec.related),
    }


def _load_manifest(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    with path.open("rb") as source:
        raw: dict[str, Any] = tomllib.load(source)
    required = {"schema_version", "rom", "label", "image_registry"}
    missing = sorted(required - set(raw))
    extra = sorted(set(raw) - MANIFEST_FIELDS)
    if raw.get("schema_version") != 2 or missing or extra:
        raise ModelError(f"{path}: unsupported manifest; missing={missing}; extra={extra}")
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


def _check_architecture_table(path: str | Path, table: object) -> None:
    if not isinstance(table, dict):
        raise ModelError(f"{path}: architecture must be a table")
    missing = sorted(ARCHITECTURE_FIELDS - set(table))
    extra = sorted(set(table) - ARCHITECTURE_FIELDS)
    if missing or extra:
        raise ModelError(f"{path}: architecture fields differ; missing={missing}; extra={extra}")
    if not isinstance(table["layout"], str) or not re.fullmatch("[0-9a-z]+", table["layout"]):
        raise ModelError(f"{path}: architecture.layout must name a layout")


def resolve_manifest(value: str | Path) -> Path:
    candidate = Path(value)
    if candidate.suffix == ".toml" or candidate.exists():
        return candidate.resolve()
    return (DEFAULT_MANIFEST_DIR / f"{value}.toml").resolve()


def registered_roms(registry: str | Path = DEFAULT_IMAGE_REGISTRY) -> tuple[str, ...]:
    """Return every active registered flash ROM in deterministic registry order."""
    roms = tuple(
        str(row.get("rom", "")).strip()
        for row in _read_csv(registry)
        if str(row.get("rom", "")).strip()
        and (str(row.get("stage", "")).strip() or "active") != "parked"
    )
    if len(roms) != len(set(roms)):
        raise ModelError(f"{registry}: duplicate ROM labels")
    return roms


def registered_manifests(registry: str | Path = DEFAULT_IMAGE_REGISTRY) -> tuple[Path, ...]:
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


def _index_homology_families(
    families: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    layout_by_rom: dict[str, str] = {}
    exact_family_by_rom: dict[str, str] = {}
    for family in families.values():
        layouts = family.get("layouts")
        if isinstance(layouts, dict):
            for layout_key, layout_roms in layouts.items():
                members = (layout_roms,) if isinstance(layout_roms, str) else tuple(layout_roms)
                for member in members:
                    layout_by_rom[str(member)] = str(layout_key)
        if family.get("same_address_inheritance"):
            canonical = family.get("canonical")
            family_members = family.get("members")
            if (
                isinstance(canonical, str)
                and canonical
                and isinstance(family_members, (list, tuple))
            ):
                for member in family_members:
                    exact_family_by_rom[str(member)] = canonical
    return layout_by_rom, exact_family_by_rom


def _load_completeness_sources() -> _CompletenessSources:
    profiles_by_rom = rom_address_profiles.load_registry()
    _checksum_layouts, checksum_by_rom = rom_checksums.load_registry()
    _settings, families, _relationships = rom_homology.load_homology()
    root = _current_root()
    identity_path = root / "defs" / "rom-identities.toml"
    identities: dict[str, Any] = {}
    if identity_path.is_file():
        with identity_path.open("rb") as source:
            identities = tomllib.load(source).get("rom", {})
    pack_path = root / "defs" / "rom-defs"
    pack_roms: Mapping[str, Any] = {}
    if pack_path.exists():
        try:
            pack_roms = rom_defs_pack.load_resolved_pack(pack_path)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise ModelError(f"definition pack cannot be loaded: {pack_path}: {error}") from error

    layout_by_rom, exact_family_by_rom = _index_homology_families(families)
    return _CompletenessSources(
        root=root,
        profiles_by_rom=profiles_by_rom,
        checksum_by_rom=checksum_by_rom,
        identities=identities,
        pack_roms=pack_roms,
        layout_by_rom=layout_by_rom,
        exact_family_by_rom=exact_family_by_rom,
    )


def _check_manifest_patches(
    rom: str,
    rel: str,
    manifest: Mapping[str, Any],
    sources: _CompletenessSources,
    manifests: Mapping[str, dict[str, Any]],
) -> list[str]:
    errors: list[str] = []
    patches = manifest.get("patch", ())
    if rom in sources.profiles_by_rom:
        address_patches = [spec for spec in patches if spec.get("kind") == "address-profile"]
        if not address_patches:
            errors.append(
                f"{rel}: {rom} is registered in patches/rom-address-profiles.toml "
                "but no address-profile [[patch]] is declared"
            )
        else:
            expected_composed = rom in runtime_targets.SUPPORTED_ROMS
            for spec in address_patches:
                status = spec.get("status")
                if expected_composed and status != "composed":
                    errors.append(
                        f"{rel}: {rom} is in runtime_targets.SUPPORTED_ROMS "
                        f"but address-profile status is {status!r} (expected 'composed')"
                    )
                elif not expected_composed and status == "composed":
                    errors.append(
                        f"{rel}: {rom} is not in runtime_targets.SUPPORTED_ROMS "
                        "but address-profile status is 'composed'"
                    )
    canonical = sources.exact_family_by_rom.get(rom)
    if canonical is not None and canonical != rom and canonical in manifests:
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
    return errors


def _check_manifest_completeness(
    rom: str,
    manifest: Mapping[str, Any],
    sources: _CompletenessSources,
    manifests: Mapping[str, dict[str, Any]],
) -> list[str]:
    errors: list[str] = []
    rel = _display_path(manifest["_path"])
    if rom in sources.pack_roms:
        declared_def = manifest.get("definition_pack") or manifest.get("published_definition")
        if not declared_def:
            errors.append(
                f"{rel}: {rom} is present in defs/rom-defs "
                "but neither definition_pack nor published_definition is declared"
            )
    dtc_candidate = sources.root / "defs" / "registries" / f"{rom}.dtc.csv"
    if dtc_candidate.is_file() and "dtc" not in manifest:
        errors.append(f"{rel}: defs/registries/{rom}.dtc.csv exists but dtc is not declared")
    if rom in sources.identities and "identity_registry" not in manifest:
        errors.append(
            f"{rel}: {rom} is registered in defs/rom-identities.toml "
            "but identity_registry is not declared"
        )
    if rom in sources.checksum_by_rom and "checksum_registry" not in manifest:
        errors.append(
            f"{rel}: {rom} has a checksum layout in patches/checksum-layouts.toml "
            "but checksum_registry is not declared"
        )
    expected_layout = sources.layout_by_rom.get(rom)
    if expected_layout is not None:
        declared_layout = (manifest.get("architecture") or {}).get("layout")
        if declared_layout != expected_layout:
            errors.append(
                f"{rel}: architecture.layout is {declared_layout!r}, "
                f"expected {expected_layout!r} from rom-images/homology.toml"
            )
    errors.extend(_check_manifest_patches(rom, rel, manifest, sources, manifests))
    return errors


def validate_manifest_completeness(
    manifest_paths: Iterable[str | Path] | None = None,
    registry: str | Path = DEFAULT_IMAGE_REGISTRY,
) -> tuple[str, ...]:
    """Ensure every ROM manifest declares every tracked registry source available for it."""
    selected = manifest_paths if manifest_paths is not None else registered_manifests(registry)
    paths = tuple(Path(path).resolve() for path in selected)
    manifests: dict[str, dict[str, Any]] = {}
    for path in paths:
        manifest = _load_manifest(path)
        manifests[manifest["rom"]] = manifest

    sources = _load_completeness_sources()
    errors: list[str] = []
    for rom, manifest in sorted(manifests.items()):
        errors.extend(_check_manifest_completeness(rom, manifest, sources, manifests))

    if errors:
        raise ModelError("romviz manifest completeness check failed:\n- " + "\n- ".join(errors))
    return tuple(sorted(manifests))


def expand_manifest_values(values: Iterable[str | Path] | None) -> list[str | Path]:
    """Expand an empty selection or the explicit all token to the registry."""
    items: list[str | Path] = list(values or [])
    all_indexes = [
        index for index, value in enumerate(items) if str(value).strip().lower() == "all"
    ]
    if not items or (all_indexes == [0] and len(items) == 1):
        return list(registered_manifests())
    if all_indexes:
        raise ModelError("ROM selection 'all' cannot be combined with explicit manifests")
    return items


def _registry_image(manifest: Mapping[str, Any]) -> tuple[Path, bytes, str, dict[str, Any]]:
    registry = _repo_path(manifest["image_registry"])
    matches = [row for row in _read_csv(registry) if row.get("rom", "").strip() == manifest["rom"]]
    if len(matches) != 1:
        raise ModelError(
            f"{registry}: expected one image for {manifest['rom']}, found {len(matches)}"
        )
    row = matches[0]
    image_path = registry.parent / row["path"]
    data = image_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != row["sha256"]:
        raise ModelError(f"{image_path}: SHA-256 is {digest}, expected {row['sha256']}")
    return image_path, data, digest, row


def _page_metrics(data: bytes, page_size: int = 256) -> dict[str, Any]:
    pages: list[dict[str, float]] = []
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
        pages.append(
            {
                "entropy": round(entropy / 8, 4),
                "erased": round(counts[0xFF] / len(page), 4),
            }
        )
    return {"pageSize": page_size, "pages": pages}


def _materialize_tokens(value: object, target_rom: str) -> object:
    """Replace only explicit target placeholders in presentation text."""
    if isinstance(value, str):
        return value.replace("{target_rom}", target_rom)
    if isinstance(value, list):
        return [_materialize_tokens(item, target_rom) for item in value]
    if isinstance(value, dict):
        return {key: _materialize_tokens(item, target_rom) for key, item in value.items()}
    return value


def _presentation(
    path: str | Path, target_rom: str
) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    path = Path(path)
    with path.open("rb") as source:
        materialized = _materialize_tokens(tomllib.load(source), target_rom)
    raw = materialized if isinstance(materialized, dict) else {}
    return raw, {_parse_address(key): value for key, value in raw.get("table", {}).items()}


def _identity(manifest: Mapping[str, Any]) -> dict[str, Any]:
    if "identity_registry" not in manifest:
        return dict(manifest.get("metadata", {}))
    path = _repo_path(manifest["identity_registry"])
    with path.open("rb") as source:
        document = tomllib.load(source)
    try:
        identity = document["rom"][manifest["rom"]]
    except (KeyError, TypeError) as error:
        raise ModelError(f"{path}: identity for {manifest['rom']} is unavailable") from error
    if not isinstance(identity, dict):
        raise ModelError(f"{path}: identity for {manifest['rom']} is not a table")
    return identity


def _family(rom: str) -> dict[str, Any] | None:
    """Return the homology family of a ROM with the relationships that name it."""
    _, families, relationships = rom_homology.load_homology()
    keys = [
        key
        for key, family in families.items()
        if isinstance(members := family.get("members"), (list, tuple)) and rom in members
    ]
    if len(keys) > 1:
        raise ModelError(f"{rom} is a member of several homology families: {keys}")
    if not keys:
        return None
    key = keys[0]
    sides = ("left_family", "right_family")
    related: list[dict[str, Any]] = []
    if not isinstance(relationships, list):
        raise ModelError("homology relationships must be a list")
    for relationship in relationships:
        if not isinstance(relationship, dict):
            continue
        left, right = (relationship.get(side) for side in sides)
        if key not in (left, right):
            continue
        related.append(
            {
                "family": right if left == key else left,
                **{name: value for name, value in relationship.items() if name not in sides},
            }
        )
    return {"key": key, "fields": dict(families[key]), "relationships": related}
