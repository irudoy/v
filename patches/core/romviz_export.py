"""Read-only export DTOs projecting firmware feature layouts for ``tools.romviz``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches.core.layout import Anchor, AssemblyUnit, CodeRegion, Hook


class _DiagnosticSlotLike(Protocol):
    @property
    def did(self) -> int: ...

    @property
    def name(self) -> str: ...

    @property
    def pointer_address(self) -> int: ...

    @property
    def target(self) -> int: ...

    @property
    def width(self) -> int: ...


class _CodeDataLayoutLike(Protocol):
    @property
    def assembly_units(self) -> Sequence[AssemblyUnit]: ...

    @property
    def code_regions(self) -> Sequence[CodeRegion]: ...


class _HooksLayoutLike(Protocol):
    @property
    def hooks(self) -> Sequence[Hook]: ...


class _AnchorsLayoutLike(Protocol):
    @property
    def anchors(self) -> Sequence[Anchor]: ...


class _DiagnosticsLayoutLike(Protocol):
    @property
    def diagnostics(self) -> Sequence[_DiagnosticSlotLike]: ...


@dataclass(frozen=True)
class RomvizSpan:
    start: int
    end: int
    key: str = ""


@dataclass(frozen=True)
class RomvizCodeRegion:
    key: str
    start: int
    end: int
    entry: int
    assembly: str
    instructions: int | str
    data_bytes: int | str


@dataclass(frozen=True)
class RomvizDataUnit:
    key: str
    start: int
    end: int
    assembly: str
    data_bytes: int | str


@dataclass(frozen=True)
class RomvizFlashBlock:
    node_id_suffix: str
    label: str
    full_label: str
    start: int
    end: int
    description: str
    is_container: bool = True


@dataclass(frozen=True)
class RomvizRamBlock:
    key: str
    label: str
    start: int
    end: int
    description: str


@dataclass(frozen=True)
class RomvizSiteHook:
    key: str
    label: str
    full_label: str
    start: int
    end: int
    description: str
    meta: Mapping[str, object]


@dataclass(frozen=True)
class RomvizHook:
    key: str
    address: int
    width: int
    stock: int | None
    replacement: int | None
    purpose: str


@dataclass(frozen=True)
class RomvizAnchor:
    key: str
    address: int
    width: int
    purpose: str


@dataclass(frozen=True)
class RomvizDid:
    did: int
    name: str
    pointer_address: int
    target: int
    width: int


@dataclass(frozen=True)
class RomvizMapFamily:
    key: str
    name: str
    group: str
    canonical_address: int
    width: int
    height: int
    storage_type: str
    byte_length: int
    pointer_table: int
    copies: tuple[int, ...]
    adapter: str | None
    shadow_start: int | None
    runtime_shadow_address: int | None


@dataclass(frozen=True)
class RomvizPatchExport:
    """Read-only projection of one firmware feature layout for romviz."""

    feature_key: str
    slot_count: int
    claimed_ranges: tuple[RomvizSpan, ...]
    code_regions: tuple[RomvizCodeRegion, ...]
    data_units: tuple[RomvizDataUnit, ...]
    flash_blocks: tuple[RomvizFlashBlock, ...]
    ram_blocks: tuple[RomvizRamBlock, ...]
    site_hooks: tuple[RomvizSiteHook, ...]
    families: tuple[RomvizMapFamily, ...]
    hooks: tuple[RomvizHook, ...]
    diagnostics: tuple[RomvizDid, ...]
    free_rom: RomvizSpan | None = None
    reserved_rom: RomvizSpan | None = None
    anchors: tuple[RomvizAnchor, ...] = ()


def export_code_and_data(
    layout: _CodeDataLayoutLike,
) -> tuple[tuple[RomvizCodeRegion, ...], tuple[RomvizDataUnit, ...]]:
    unit_by_region: dict[str, AssemblyUnit] = {}
    for unit in layout.assembly_units:
        for region_key in unit.code_regions:
            unit_by_region[region_key] = unit

    code_regions = tuple(
        RomvizCodeRegion(
            key=region.key,
            start=region.span.start,
            end=region.span.end,
            entry=region.entry,
            assembly=(unit.source if (unit := unit_by_region.get(region.key)) is not None else ""),
            instructions=(
                unit.instruction_count
                if (unit := unit_by_region.get(region.key)) is not None
                else ""
            ),
            data_bytes=(
                unit.data_bytes if (unit := unit_by_region.get(region.key)) is not None else ""
            ),
        )
        for region in layout.code_regions
    )
    data_units = tuple(
        RomvizDataUnit(
            key=unit.key,
            start=unit.span.start,
            end=unit.span.end,
            assembly=unit.source,
            data_bytes=unit.data_bytes,
        )
        for unit in layout.assembly_units
        if not unit.code_regions
    )
    return code_regions, data_units


def export_hooks(layout: _HooksLayoutLike) -> tuple[RomvizHook, ...]:
    return tuple(
        RomvizHook(
            key=hook.key,
            address=hook.address,
            width=hook.width,
            stock=hook.stock,
            replacement=hook.replacement,
            purpose=hook.purpose,
        )
        for hook in layout.hooks
    )


def export_anchors(layout: _AnchorsLayoutLike) -> tuple[RomvizAnchor, ...]:
    return tuple(
        RomvizAnchor(
            key=anchor.key,
            address=anchor.address,
            width=anchor.width,
            purpose=anchor.purpose,
        )
        for anchor in layout.anchors
    )


def export_diagnostics(layout: _DiagnosticsLayoutLike) -> tuple[RomvizDid, ...]:
    return tuple(
        RomvizDid(
            did=item.did,
            name=item.name,
            pointer_address=item.pointer_address,
            target=item.target,
            width=item.width,
        )
        for item in layout.diagnostics
    )


__all__ = [
    "RomvizAnchor",
    "RomvizCodeRegion",
    "RomvizDataUnit",
    "RomvizDid",
    "RomvizFlashBlock",
    "RomvizHook",
    "RomvizMapFamily",
    "RomvizPatchExport",
    "RomvizRamBlock",
    "RomvizSiteHook",
    "RomvizSpan",
    "export_anchors",
    "export_code_and_data",
    "export_diagnostics",
    "export_hooks",
]
