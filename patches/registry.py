"""Unified declarative registry of production firmware features.

Loads feature metadata from ``patches/features.toml`` and binds each registered
feature to its layout loader, assembly validator, payload loader, composer,
stage patcher, reservation owner, ROM capability predicate, and read-only
``romviz`` export DTO.
"""

from __future__ import annotations

import importlib
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from patches.core.layout import ROOT, AddressRange, require_exact_keys
from patches.core.romviz_export import (
    RomvizAnchor,
    RomvizCodeRegion,
    RomvizDataUnit,
    RomvizDid,
    RomvizFlashBlock,
    RomvizHook,
    RomvizMapFamily,
    RomvizPatchExport,
    RomvizRamBlock,
    RomvizSiteHook,
    RomvizSpan,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from types import ModuleType

    from patches.core.assembly import ParsedSource


class _ProfileLike(Protocol):
    @property
    def capabilities(self) -> object: ...


@runtime_checkable
class _CompositionLike(Protocol):
    @property
    def data(self) -> bytes: ...

    @property
    def sha256(self) -> str: ...


@runtime_checkable
class _PatchResultLike(Protocol):
    @property
    def data(self) -> bytes: ...


class _RamLayoutLike(Protocol):
    @property
    def active(self) -> AddressRange: ...


class _LayoutWithRam(Protocol):
    @property
    def ram(self) -> _RamLayoutLike: ...


class _LayoutWithFreeRom(Protocol):
    @property
    def free_rom(self) -> AddressRange: ...


DEFAULT_REGISTRY = Path(__file__).with_name("features.toml")
_FEATURE_KEYS_REQUIRED = (
    "key",
    "slug",
    "label",
    "kb_feature",
    "kb_profile",
    "runtime_state_owner",
    "directory",
    "manifest",
    "payloads",
    "specs",
    "summary",
)
_FEATURE_KEYS_OPTIONAL = ("manifests_by_rom", "payloads_by_rom")


@dataclass(frozen=True)
class RomvizFeatureSpec:
    """Declarative patch-layer discovery record emitted for one ROM."""

    feature_key: str
    patch_id: str
    label: str
    source_rom: str
    manifest_path: Path


@dataclass(frozen=True)
class FeatureDescriptor:
    """Declarative metadata and runtime contract for one firmware feature."""

    key: str
    slug: str
    label: str
    kb_feature: str
    kb_profile: bool
    runtime_state_owner: bool
    directory: Path
    manifest: Path
    payloads: Path
    specs: tuple[str, ...]
    summary: str
    manifests_by_rom: tuple[tuple[str, Path], ...] = ()
    payloads_by_rom: tuple[tuple[str, Path], ...] = ()

    @property
    def package_name(self) -> str:
        return f"patches.{self.key}"

    @property
    def manifest_rom_map(self) -> dict[str, Path]:
        return dict(self.manifests_by_rom)

    @property
    def payloads_rom_map(self) -> dict[str, Path]:
        return dict(self.payloads_by_rom)

    @property
    def manifest_roms(self) -> frozenset[str]:
        return frozenset(rom for rom, _ in self.manifests_by_rom)

    def module(self) -> ModuleType:
        return importlib.import_module(self.package_name)

    def manifest_path(self, rom: str | None = None, *, root: Path = ROOT) -> Path:
        if rom is not None:
            rom_key = str(rom).upper()
            override = self.manifest_rom_map.get(rom_key)
            if override is not None:
                return root / override
        return root / self.manifest

    def payloads_path(self, rom: str | None = None, *, root: Path = ROOT) -> Path:
        if rom is not None:
            rom_key = str(rom).upper()
            override = self.payloads_rom_map.get(rom_key)
            if override is not None:
                return root / override
        return root / self.payloads

    def manifest_dir(self, rom: str | None = None, *, root: Path = ROOT) -> Path:
        return self.manifest_path(rom, root=root).parent

    def source_path(self, filename: str, rom: str | None = None, *, root: Path = ROOT) -> Path:
        """Resolve an assembly ``.s`` filename directly from this feature's manifest directory."""
        return self.manifest_dir(rom, root=root) / filename

    def supports_rom(
        self,
        rom: str,
        *,
        exact_roms: Iterable[str] = (),
        profile: _ProfileLike | None = None,
    ) -> bool:
        """Declarative ROM capability predicate replacing per-ROM branches."""
        rom_key = str(rom).upper()
        if rom_key in {str(item).upper() for item in exact_roms}:
            return True
        if rom_key in self.manifest_roms:
            return True
        if profile is not None and self.kb_profile:
            return bool(getattr(profile.capabilities, self.kb_feature, False))
        return False

    def load_layout(self, rom: str | None = None, *, path: Path | str | None = None) -> object:
        mod = self.module()
        if path is not None:
            return mod.load_layout(Path(path))
        if rom is not None and str(rom).upper() in self.manifest_roms:
            return mod.load_layout(self.manifest_path(rom))
        return mod.load_layout()

    def validate_structure(self, layout: object) -> None:
        self.module().validate_structure(layout)

    def validate_assembly(self, layout: object) -> dict[str, ParsedSource]:
        return dict(self.module().validate_assembly_sources(layout))

    def load_payloads(self, layout: object | None = None) -> dict[str, bytes]:
        mod = self.module()
        if layout is None:
            return dict(mod.load_payloads())
        return dict(mod.load_payloads(layout))

    def compose(self, *args: object, **kwargs: object) -> _CompositionLike:
        result = self.module().compose(*args, **kwargs)
        if not isinstance(result, _CompositionLike):
            raise TypeError(f"{self.key}: unexpected compose result {type(result).__name__}")
        return result

    def composition_write_ranges(self, layout: object) -> tuple[AddressRange, ...]:
        raw = self.module().composition_write_ranges(layout)
        ranges = tuple(item for item in raw if isinstance(item, AddressRange))
        if len(ranges) != len(raw):
            raise TypeError(
                f"{self.key}: expected AddressRange entries from composition_write_ranges"
            )
        return ranges

    def patch_image(self, *args: object, **kwargs: object) -> _PatchResultLike:
        result = self.module().patch_image(*args, **kwargs)
        if not isinstance(result, _PatchResultLike):
            raise TypeError(f"{self.key}: unexpected patch_image result {type(result).__name__}")
        return result

    def active_ram_spans(self, layout: _LayoutWithRam) -> tuple[AddressRange, ...]:
        ram = layout.ram
        active_spans = getattr(ram, "active_spans", None)
        if active_spans is not None:
            spans = tuple(item for item in active_spans if isinstance(item, AddressRange))
            if len(spans) != len(active_spans):
                raise TypeError(f"{self.key}: expected AddressRange entries in ram.active_spans")
            return spans
        active = ram.active
        if not isinstance(active, AddressRange):
            raise TypeError(f"{self.key}: expected AddressRange for ram.active")
        return (active,)

    def future_rom_span(self, layout: object) -> AddressRange | None:
        span = getattr(layout, "reserved_rom", None)
        return span if isinstance(span, AddressRange) else None

    def future_ram_span(self, layout: _LayoutWithRam) -> AddressRange | None:
        span = getattr(layout.ram, "future", None)
        return span if isinstance(span, AddressRange) else None

    def free_rom_span(self, layout: _LayoutWithFreeRom) -> AddressRange:
        span = layout.free_rom
        if not isinstance(span, AddressRange):
            raise TypeError(f"{self.key}: expected AddressRange for free_rom")
        return span

    def export_romviz(self, layout: object) -> RomvizPatchExport:
        """Return a read-only ``RomvizPatchExport`` DTO for ``layout``."""
        result = self.module().export_romviz(layout, self.label)
        if not isinstance(result, RomvizPatchExport):
            raise TypeError(f"{self.key}: unexpected export_romviz result {type(result).__name__}")
        return result

    def iter_manifest_paths(self, *, root: Path = ROOT) -> tuple[Path, ...]:
        paths = [root / self.manifest]
        for _rom, rel_path in self.manifests_by_rom:
            resolved = root / rel_path
            if resolved not in paths:
                paths.append(resolved)
        return tuple(paths)


def _parse_rom_path_table(raw: object, context: str) -> tuple[tuple[str, Path], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise TypeError(f"{context}: expected a TOML table")
    items: list[tuple[str, Path]] = []
    for rom_key, rel_value in sorted(raw.items()):
        if not isinstance(rom_key, str) or not isinstance(rel_value, str):
            raise TypeError(f"{context}: expected string ROM keys and relative path values")
        items.append((rom_key.upper(), Path(rel_value)))
    return tuple(items)


@cache
def load_registry(path: Path | str = DEFAULT_REGISTRY) -> tuple[FeatureDescriptor, ...]:
    resolved = Path(path).resolve()
    with resolved.open("rb") as handle:
        document = tomllib.load(handle)
    raw = require_exact_keys(document, ("schema_version", "feature"), resolved.name)
    if raw["schema_version"] != 1:
        raise ValueError(f"{resolved}: unsupported schema_version {raw['schema_version']!r}")
    rows = raw["feature"]
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{resolved}: expected a non-empty [[feature]] list")
    descriptors: list[FeatureDescriptor] = []
    seen_keys: set[str] = set()
    seen_slugs: set[str] = set()
    for index, row in enumerate(rows):
        context = f"{resolved.name} [[feature]][{index}]"
        entry = require_exact_keys(
            row,
            _FEATURE_KEYS_REQUIRED,
            context,
            optional=_FEATURE_KEYS_OPTIONAL,
        )
        key = entry["key"]
        slug = entry["slug"]
        if key in seen_keys:
            raise ValueError(f"{context}: duplicate feature key {key!r}")
        if slug in seen_slugs:
            raise ValueError(f"{context}: duplicate feature slug {slug!r}")
        seen_keys.add(key)
        seen_slugs.add(slug)
        descriptors.append(
            FeatureDescriptor(
                key=key,
                slug=slug,
                label=entry["label"],
                kb_feature=entry["kb_feature"],
                kb_profile=bool(entry["kb_profile"]),
                runtime_state_owner=bool(entry["runtime_state_owner"]),
                directory=Path(entry["directory"]),
                manifest=Path(entry["manifest"]),
                payloads=Path(entry["payloads"]),
                specs=tuple(entry["specs"]),
                summary=entry["summary"],
                manifests_by_rom=_parse_rom_path_table(
                    entry.get("manifests_by_rom"), f"{context}.manifests_by_rom"
                ),
                payloads_by_rom=_parse_rom_path_table(
                    entry.get("payloads_by_rom"), f"{context}.payloads_by_rom"
                ),
            )
        )
    return tuple(descriptors)


FEATURES: tuple[FeatureDescriptor, ...] = load_registry()
FEATURE_BY_KEY: Mapping[str, FeatureDescriptor] = {item.key: item for item in FEATURES}
FEATURE_BY_SLUG: Mapping[str, FeatureDescriptor] = {item.slug: item for item in FEATURES}
FEATURE_KEYS: frozenset[str] = frozenset(FEATURE_BY_KEY)
RUNTIME_STATE_OWNERS: tuple[str, ...] = tuple(
    item.key for item in FEATURES if item.runtime_state_owner
)


def feature(key: str) -> FeatureDescriptor:
    try:
        return FEATURE_BY_KEY[key]
    except KeyError as error:
        raise KeyError(f"unknown firmware feature {key!r}") from error


def feature_by_slug(slug: str) -> FeatureDescriptor:
    try:
        return FEATURE_BY_SLUG[slug]
    except KeyError as error:
        raise KeyError(f"unknown firmware feature slug {slug!r}") from error


def feature_for_manifest(path: Path | str, *, root: Path = ROOT) -> FeatureDescriptor | None:
    resolved = Path(path).resolve()
    for desc in FEATURES:
        if any(
            candidate.resolve() == resolved for candidate in desc.iter_manifest_paths(root=root)
        ):
            return desc
    return None


def resolve_assembly_source(
    filename: str,
    *,
    feature_key: str | None = None,
    rom: str | None = None,
    root: Path = ROOT,
) -> Path:
    """Resolve a ``.s`` source directly from its feature manifest directory."""
    if feature_key is not None:
        return feature(feature_key).source_path(filename, rom=rom, root=root)
    matches = [
        candidate
        for desc in FEATURES
        if (candidate := desc.source_path(filename, rom=rom, root=root)).is_file()
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"ambiguous assembly source {filename!r}: {matches}")
    return root / "patches" / filename


def romviz_specs_for_rom(
    rom: str,
    *,
    canonical_rom: str | None = None,
    members: Iterable[str] = (),
    root: Path = ROOT,
) -> tuple[RomvizFeatureSpec, ...]:
    """Return every registered layout-manifest spec applicable to ``rom``."""
    rom_key = str(rom).upper()
    member_set = {str(item).upper() for item in members}
    canonical_key = (
        canonical_rom.upper() if canonical_rom is not None and canonical_rom != "" else None
    )
    specs: list[RomvizFeatureSpec] = []
    for desc in FEATURES:
        for manifest_path in desc.iter_manifest_paths(root=root):
            if not manifest_path.is_file():
                continue
            with manifest_path.open("rb") as handle:
                raw = tomllib.load(handle)
            source_rom = raw.get("rom")
            if not isinstance(source_rom, str) or not source_rom:
                continue
            source_key = source_rom.upper()
            matches_rom = source_key == rom_key or (
                canonical_key is not None and source_key == canonical_key and rom_key in member_set
            )
            if not matches_rom:
                continue
            specs.append(
                RomvizFeatureSpec(
                    feature_key=desc.key,
                    patch_id=desc.slug,
                    label=desc.label,
                    source_rom=source_rom,
                    manifest_path=manifest_path,
                )
            )
    return tuple(specs)


__all__ = [
    "DEFAULT_REGISTRY",
    "FEATURES",
    "FEATURE_BY_KEY",
    "FEATURE_BY_SLUG",
    "FEATURE_KEYS",
    "RUNTIME_STATE_OWNERS",
    "FeatureDescriptor",
    "RomvizAnchor",
    "RomvizCodeRegion",
    "RomvizDataUnit",
    "RomvizDid",
    "RomvizFeatureSpec",
    "RomvizFlashBlock",
    "RomvizHook",
    "RomvizMapFamily",
    "RomvizPatchExport",
    "RomvizRamBlock",
    "RomvizSiteHook",
    "RomvizSpan",
    "feature",
    "feature_by_slug",
    "feature_for_manifest",
    "load_registry",
    "resolve_assembly_source",
    "romviz_specs_for_rom",
]
