"""Compose and validate a 7MFKAVN86 map-switching fixture in memory.

The default input is the exact stock ROM selected by the authoritative layout.
Callers may explicitly select the compatible-input policy for a calibrated
exact-family image that retains the protected code ranges and patch anchors.
The tool applies calibration copies, pointer tables, hook literals, and all
SHA-locked Ghidra assembly units, then verifies the complete byte result
against the declared write set.

There is intentionally no output-file option. Stored checksum fields remain
unchanged, so the resulting bytes are a non-flashable verification fixture.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass
from itertools import chain, pairwise
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import byte_diff  # noqa: E402
from patches.map_switching import map_switching_assembly as assembly_model  # noqa: E402
from patches.map_switching import map_switching_cruise_free as cruise_free_model  # noqa: E402
from patches.map_switching import map_switching_eeprom as eeprom_model  # noqa: E402
from patches.map_switching import map_switching_layout as layout_model  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from romcore import rom as romkit

BlobInput = bytes | bytearray | memoryview | str | Path


@dataclass(frozen=True)
class Composition:
    data: bytes
    sha256: str
    changed_bytes: int
    permitted_write_bytes: int
    instruction_count: int
    code_entry_count: int
    checksums_recalculated: bool = False


@dataclass(frozen=True)
class _ComposeRequest:
    layout: layout_model.Layout
    image: romkit.Image
    blobs: Mapping[str, bytes]
    source_policy: str
    stock_image: romkit.Image | None = None
    cruise_free_config: bytes | bytearray | memoryview | None = None
    eeprom_config: bytes | bytearray | memoryview | None = None


def composition_write_ranges(layout: layout_model.Layout) -> tuple[layout_model.AddressRange, ...]:
    """Return the complete, non-overlapping ROM write set."""
    ranges = [
        layout_model.AddressRange(
            unit.span.start,
            unit.span.end,
            f"assembly.{unit.key}",
        )
        for unit in layout.assembly_units
    ]
    for family in layout.families:
        ranges.extend(
            layout_model.AddressRange(
                address,
                address + family.byte_length,
                f"{family.key}.map_{slot}",
            )
            for slot, address in enumerate(family.copies, 2)
        )
        ranges.append(
            layout_model.AddressRange(
                family.pointer_table,
                family.pointer_table + layout.pointer_table_size,
                f"{family.key}.pointer_table",
            )
        )
    if layout.cruise_free is not None:
        ranges.append(layout.cruise_free.config)
    if layout.eeprom_persistence is not None:
        ranges.append(layout.eeprom_persistence.config)
    ranges.extend(
        layout_model.AddressRange(
            hook.address,
            hook.address + hook.width,
            f"hook.{hook.key}",
        )
        for hook in layout.hooks
    )
    ranges.sort(key=lambda item: (item.start, item.end, item.key))
    for left, right in pairwise(ranges):
        if left.overlaps(right):
            raise ValueError(f"composition writes overlap: {left.key} and {right.key}")
    return tuple(ranges)


def _validated_blobs(
    layout: layout_model.Layout,
    blobs: Mapping[str, BlobInput],
) -> dict[str, bytes]:
    expected = set(layout.assembly_unit_by_key)
    actual = set(blobs)
    missing = expected - actual
    extra = actual - expected
    if missing or extra:
        raise ValueError(
            f"assembly blob set differs; missing={sorted(missing)}; extra={sorted(extra)}"
        )
    return {
        unit.key: layout_model.validate_assembled_blob(unit, blobs[unit.key])
        for unit in layout.assembly_units
    }


def _validate_source(
    layout: layout_model.Layout,
    image: romkit.Image | None,
    source_policy: str,
    stock_image: romkit.Image | None = None,
) -> romkit.Image:
    if source_policy == "exact":
        return layout_model.validate_image(layout, image)
    if source_policy == "compatible":
        return layout_model.validate_compatible_image(layout, image, stock_image)
    raise ValueError(
        f"unsupported source policy {source_policy!r}; expected 'exact' or 'compatible'"
    )


def _resolve_cruise_free_config(
    layout: layout_model.Layout,
    cruise_free_config: bytes | bytearray | memoryview | None,
) -> bytes | None:
    if layout.cruise_free is None:
        if cruise_free_config is not None:
            raise ValueError(f"{layout.rom}: layout does not support cruise-free config")
        return None
    raw = (
        layout.cruise_free.default_configuration
        if cruise_free_config is None
        else bytes(cruise_free_config)
    )
    decoded = cruise_free_model.CruiseFreeConfig.from_bytes(raw)
    if not decoded.is_valid() or decoded.to_bytes() != raw:
        raise ValueError("cruise-free configuration record is invalid")
    return raw


def _resolve_eeprom_config(
    layout: layout_model.Layout,
    eeprom_config: bytes | bytearray | memoryview | None,
) -> bytes | None:
    if layout.eeprom_persistence is None:
        if eeprom_config is not None:
            raise ValueError(f"{layout.rom}: layout does not support EEPROM persistence config")
        return None
    raw = (
        layout.eeprom_persistence.default_configuration
        if eeprom_config is None
        else bytes(eeprom_config)
    )
    decoded = eeprom_model.EepromPersistenceConfig.from_bytes(raw)
    if not decoded.is_valid() or decoded.to_bytes() != raw:
        raise ValueError("EEPROM persistence configuration record is invalid")
    return raw


def _build_expected(request: _ComposeRequest) -> bytes:
    layout = request.layout
    data = bytearray(
        layout_model.materialize_calibration_copies(
            layout,
            request.image,
            source_policy=request.source_policy,
            stock_image=request.stock_image,
        )
    )
    for hook in layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
            hook.width, layout.byte_order
        )
    for unit in layout.assembly_units:
        data[unit.span.start : unit.span.end] = request.blobs[unit.key]
    cf_bytes = _resolve_cruise_free_config(layout, request.cruise_free_config)
    if cf_bytes is not None and layout.cruise_free is not None:
        span = layout.cruise_free.config
        data[span.start : span.end] = cf_bytes
    ee_bytes = _resolve_eeprom_config(layout, request.eeprom_config)
    if ee_bytes is not None and layout.eeprom_persistence is not None:
        span = layout.eeprom_persistence.config
        data[span.start : span.end] = ee_bytes
    start = layout.feedback.phase_counts_address
    data[start : start + 2] = layout.feedback.counts_bytes()
    return bytes(data)


def endpoint_unit_bytes(
    layout: layout_model.Layout,
    blobs: Mapping[str, bytes],
    unit: layout_model.AssemblyUnit,
) -> bytes:
    """Return one unit as installed in a complete current composition."""
    data = bytearray(blobs[unit.key])
    if unit.key == "cruise_feedback_engine":
        offset = layout.feedback.phase_counts_address - unit.span.start
        data[offset : offset + 2] = layout.feedback.counts_bytes()
    return bytes(data)


def _validate_write_set(
    stock: bytes,
    composed: bytes,
    ranges: Sequence[layout_model.AddressRange],
) -> tuple[int, int]:
    permitted = set(chain.from_iterable(range(region.start, region.end) for region in ranges))
    changed = byte_diff.diff_offsets(stock, composed)
    outside = changed - permitted
    if outside:
        first = min(outside)
        raise ValueError(f"composed image changes undeclared byte at {first:#x}")
    return len(changed), len(permitted)


def _validate_instruction_placement(
    layout: layout_model.Layout,
    composed: bytes,
    blobs: Mapping[str, bytes],
) -> tuple[int, int]:
    parsed_by_unit = assembly_model.validate_assembly_sources(layout)
    assembly_model.validate_instruction_semantics(layout, parsed_by_unit, blobs)
    instruction_count = 0
    code_entries: set[int] = set()
    for unit in layout.assembly_units:
        parsed = parsed_by_unit[unit.key]
        instruction_addresses = {
            statement.address for statement in parsed.statements if statement.kind == "instruction"
        }
        for statement in parsed.statements:
            if statement.kind != "instruction":
                continue
            offset = statement.address - unit.span.start
            expected = blobs[unit.key][offset : offset + statement.size]
            actual = composed[statement.address : statement.address + statement.size]
            if actual != expected:
                raise ValueError(f"{unit.key}: instruction bytes differ at {statement.address:#x}")
            instruction_count += 1
        for key in unit.code_regions:
            entry = layout.code_region_by_key[key].entry
            if entry not in instruction_addresses:
                raise ValueError(
                    f"{unit.key}: code entry {key} at {entry:#x} is not an instruction"
                )
            code_entries.add(entry)
    if instruction_count != layout.assembled_instruction_count:
        raise ValueError(
            f"composed instruction count is {instruction_count}, expected "
            f"{layout.assembled_instruction_count}"
        )
    return instruction_count, len(code_entries)


def _validate_composed_contract(
    request: _ComposeRequest,
    composed: bytes,
) -> tuple[int, int, int, int]:
    layout = request.layout
    image = request.image
    if len(composed) != len(image.data):
        raise ValueError(f"composed image has {len(composed)} bytes, expected {len(image.data)}")
    expected = _build_expected(request)
    if composed != expected:
        first = next(
            offset
            for offset, (actual, wanted) in enumerate(zip(composed, expected, strict=True))
            if actual != wanted
        )
        raise ValueError(
            f"composed byte at {first:#x} is {composed[first]:#04x}, "
            f"expected {expected[first]:#04x}"
        )

    counts = layout.feedback.counts_bytes()
    start = layout.feedback.phase_counts_address
    if composed[start : start + 2] != counts:
        raise ValueError("composed feedback frame counts differ from layout")

    instruction_count, code_entry_count = _validate_instruction_placement(
        layout, composed, request.blobs
    )
    ranges = composition_write_ranges(layout)
    changed_bytes, permitted_write_bytes = _validate_write_set(image.data, composed, ranges)
    return (
        changed_bytes,
        permitted_write_bytes,
        instruction_count,
        code_entry_count,
    )


def compose(  # noqa: PLR0913, PLR0917
    layout: layout_model.Layout | None = None,
    image: romkit.Image | None = None,
    blobs: Mapping[str, BlobInput] | None = None,
    source_policy: str = "exact",
    stock_image: romkit.Image | None = None,
    cruise_free_config: bytes | bytearray | memoryview | None = None,
    eeprom_config: bytes | bytearray | memoryview | None = None,
) -> Composition:
    """Return a strictly validated in-memory composition."""
    layout = layout or layout_model.load_layout()
    validated_image = _validate_source(layout, image, source_policy, stock_image=stock_image)
    validated_blobs = _validated_blobs(layout, blobs or {})
    request = _ComposeRequest(
        layout=layout,
        image=validated_image,
        blobs=validated_blobs,
        source_policy=source_policy,
        stock_image=stock_image,
        cruise_free_config=cruise_free_config,
        eeprom_config=eeprom_config,
    )
    data = _build_expected(request)
    (
        changed_bytes,
        permitted_write_bytes,
        instruction_count,
        code_entry_count,
    ) = _validate_composed_contract(request, data)
    return Composition(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        changed_bytes=changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        instruction_count=instruction_count,
        code_entry_count=code_entry_count,
    )


def validate_composed(  # noqa: PLR0913, PLR0917
    layout: layout_model.Layout | None = None,
    image: romkit.Image | None = None,
    composed: bytes | bytearray | memoryview | None = None,
    blobs: Mapping[str, BlobInput] | None = None,
    source_policy: str = "exact",
    stock_image: romkit.Image | None = None,
    cruise_free_config: bytes | bytearray | memoryview | None = None,
    eeprom_config: bytes | bytearray | memoryview | None = None,
) -> Composition:
    """Validate caller-supplied bytes against the deterministic composition."""
    layout = layout or layout_model.load_layout()
    validated_image = _validate_source(layout, image, source_policy, stock_image=stock_image)
    validated_blobs = _validated_blobs(layout, blobs or {})
    if composed is None:
        raise ValueError("composed image bytes are required")
    composed_bytes = bytes(composed)
    request = _ComposeRequest(
        layout=layout,
        image=validated_image,
        blobs=validated_blobs,
        source_policy=source_policy,
        stock_image=stock_image,
        cruise_free_config=cruise_free_config,
        eeprom_config=eeprom_config,
    )
    (
        changed_bytes,
        permitted_write_bytes,
        instruction_count,
        code_entry_count,
    ) = _validate_composed_contract(request, composed_bytes)
    return Composition(
        data=composed_bytes,
        sha256=hashlib.sha256(composed_bytes).hexdigest(),
        changed_bytes=changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        instruction_count=instruction_count,
        code_entry_count=code_entry_count,
    )


def _blob_argument(text: str) -> tuple[str, Path]:
    key, separator, path = text.partition("=")
    if not separator or not key or not path:
        raise argparse.ArgumentTypeError("expected KEY=PATH")
    return key, Path(path)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--blob",
        action="append",
        type=_blob_argument,
        default=[],
        metavar="KEY=PATH",
        help="one SHA-locked Ghidra assembly blob",
    )
    args = parser.parse_args(argv)
    blobs: dict[str, Path] = {}
    for key, path in args.blob:
        if key in blobs:
            parser.error(f"duplicate blob for {key!r}")
        blobs[key] = path

    layout = layout_model.load_layout()
    result = compose(layout=layout, blobs=blobs)
    print(
        "status=PASS"
        f" rom={layout.rom}"
        f" units={len(layout.assembly_units)}"
        f" hooks={len(layout.hooks)}"
        f" families={len(layout.families)}"
    )
    print(
        f"in_memory_sha256={result.sha256}"
        f" changed_bytes={result.changed_bytes}"
        f" permitted_write_bytes={result.permitted_write_bytes}"
    )
    print(
        f"instruction_placements={result.instruction_count} code_entries={result.code_entry_count}"
    )
    print(
        "feedback_frame_counts="
        f"{layout.feedback.default_on_frames},"
        f"{layout.feedback.default_off_frames}"
        " flashable=false checksums_recalculated=false"
    )
    print("no ROM file was written")


if __name__ == "__main__":
    main()
