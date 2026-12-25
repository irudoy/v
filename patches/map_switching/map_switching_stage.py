"""Checksum-closing Map Switching stage helper for the unified ROM builder."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING

from romcore import rom as romkit
from romcore import rom_checksums

from patches import byte_diff
from patches import jk08a_checksums as canonical_checksums
from patches.core.publish import PatchError, sha256
from patches.map_switching import map_switching_assembly as assembly_model
from patches.map_switching import map_switching_compose as composer
from patches.map_switching import map_switching_layout as layout_model

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


@dataclass(frozen=True)
class PatchResult:
    data: bytes
    source_sha256: str
    output_sha256: str
    source_checksums: rom_checksums.ChecksumValues
    output_checksums: rom_checksums.ChecksumValues
    composition_changed_bytes: int
    final_changed_bytes: int
    permitted_write_bytes: int
    checksum_changed_bytes: int


def _final_write_offsets(
    layout: layout_model.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> set[int]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    composition_offsets = set(
        chain.from_iterable(
            range(region.start, region.end) for region in composer.composition_write_ranges(layout)
        )
    )
    return composition_offsets | set(rom_checksums.checksum_byte_offsets(checksum_layout))


def _validate_slot_initialization(
    layout: layout_model.Layout,
    source: bytes,
    patched: bytes,
) -> None:
    for family in layout.families:
        canonical = source[family.canonical_address : family.canonical_address + family.byte_length]
        for address in family.copies:
            if patched[address : address + family.byte_length] != canonical:
                raise PatchError(
                    f"{family.key}: initialized map copy at {address:#x} differs from input Map 1"
                )


def _validate_preservation(
    layout: layout_model.Layout,
    source: bytes,
    patched: bytes,
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[int, int]:
    permitted = _final_write_offsets(layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"final image changes undeclared input byte at {min(outside):#x}")
    return len(changed), len(permitted)


def patch_image(  # noqa: PLR0913, PLR0917
    source: bytes | bytearray | memoryview,
    layout: layout_model.Layout | None = None,
    blobs: Mapping[str, bytes | bytearray | memoryview | str | Path] | None = None,
    source_name: str = "<memory>",
    stock_image: romkit.Image | None = None,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
    cruise_free_config: bytes | bytearray | memoryview | None = None,
    eeprom_config: bytes | bytearray | memoryview | None = None,
) -> PatchResult:
    """Return a checked, self-consistent map-switching image."""
    layout = layout or layout_model.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    source_bytes = bytes(source)
    image_rom = stock_image.rom if stock_image is not None else layout.rom
    image = romkit.Image(image_rom, source_name, source_bytes)
    try:
        source_verification = rom_checksums.require_valid(
            source_bytes, checksum_layout, source_name
        )
        layout_model.validate_compatible_image(layout, image, stock_image)
        composition = composer.compose(
            layout=layout,
            image=image,
            blobs=blobs or assembly_model.load_payloads(layout),
            source_policy="compatible",
            stock_image=stock_image,
            cruise_free_config=cruise_free_config,
            eeprom_config=eeprom_config,
        )
        patched = rom_checksums.recalculate(composition.data, checksum_layout)
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "map-switching output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    _validate_slot_initialization(layout, source_bytes, patched)
    final_changed_bytes, permitted_write_bytes = _validate_preservation(
        layout, source_bytes, patched, checksum_layout
    )
    checksum_offsets = rom_checksums.checksum_byte_offsets(checksum_layout)
    checksum_changed_bytes = sum(
        source_bytes[offset] != patched[offset] for offset in checksum_offsets
    )
    return PatchResult(
        data=patched,
        source_sha256=sha256(source_bytes),
        output_sha256=sha256(patched),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        composition_changed_bytes=composition.changed_bytes,
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
    )
