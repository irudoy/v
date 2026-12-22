"""Image contract validation, extension checks, and copy materialization for map switching."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from patches.map_switching import map_switching_cruise_free as cruise_free_model
from patches.map_switching import map_switching_eeprom as eeprom_model
from patches.map_switching._map_switching_layout_types import (
    COMPATIBLE_CALIBRATION_END,
    COMPATIBLE_IDENTITY_END,
    COMPATIBLE_IDENTITY_START,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_VARIANTS,
    VQ37_VARIANTS,
    AddressRange,
    AssemblyUnit,
    CodeRegion,
    Layout,
    compatible_protected_ranges,
)
from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def _validate_anchor_overlap(layout: Layout) -> None:
    writable_ranges = list(layout.reserved_rom_ranges())
    writable_ranges.extend(
        AddressRange(
            hook.address,
            hook.address + hook.width,
            f"hook.{hook.key}",
        )
        for hook in layout.hooks
    )
    for anchor in layout.anchors:
        anchor_range = AddressRange(
            anchor.address,
            anchor.address + anchor.width,
            f"anchor.{anchor.key}",
        )
        for writable in writable_ranges:
            if anchor_range.overlaps(writable):
                raise ValueError(
                    f"{anchor.key}: read-only anchor overlaps writable range {writable.key}"
                )


def _validate_feedback_hooks(layout: Layout, code: Mapping[str, CodeRegion]) -> None:
    feedback = layout.feedback
    feedback_hook = next(
        (hook for hook in layout.hooks if hook.key == "cruise_feedback_serializer"),
        None,
    )
    feedback_region = code.get("cruise_feedback_wrapper")
    feedback_engine = code.get("cruise_feedback_engine")
    if (
        feedback_hook is None
        or feedback_region is None
        or feedback_engine is None
        or feedback_hook.address != feedback.dispatch_literal
        or feedback_hook.stock != feedback.serializer
        or feedback_hook.replacement != feedback_region.entry
    ):
        raise ValueError("feedback metadata, serializer hook, and wrapper entry differ")
    phase_counts = AddressRange(
        feedback.phase_counts_address,
        feedback.phase_counts_address + 2,
        "feedback_phase_counts",
    )
    if not feedback_engine.span.contains(phase_counts):
        raise ValueError("feedback phase-count configuration is outside the engine")


def _base_assembled_regions(layout: Layout) -> set[str]:
    regions = {
        "selector_host",
        "adapter_select_helper",
        "startup_wrapper",
        "overrun_adapter",
        "full_dfco_adapter",
        "ignition_adapter",
        "fuel_compensation_adapter",
        "cvtc_target_adapter",
        "idle_ignition_adapter",
        "limiter_commit",
        "cruise_feedback_wrapper",
        "cruise_feedback_engine",
    }
    if layout.variant == "dual-cvtc":
        regions.add("secondary_cvtc_target_adapter")
    elif layout.variant in VQ37_VARIANTS:
        regions.remove("cvtc_target_adapter")
        regions.add("idle_ignition_pool_2_adapter")
        if layout.variant in IGNITION_STATE_VARIANTS:
            regions.add("ignition_state_adapter")
    return regions


def _validate_cruise_free_extension(layout: Layout, code: Mapping[str, CodeRegion]) -> set[str]:
    cf = layout.cruise_free
    if cf is None:
        return set()
    if cf.config.size != cruise_free_model.CONFIG_SIZE:
        raise ValueError("cruise_free configuration size differs")
    if len(cf.default_configuration) != cf.config.size:
        raise ValueError("cruise_free default configuration length differs")
    decoded_cf = cruise_free_model.CruiseFreeConfig.from_bytes(cf.default_configuration)
    if not decoded_cf.is_valid() or (decoded_cf.to_bytes() != cf.default_configuration):
        raise ValueError("cruise_free default configuration is invalid")
    if layout.eeprom_persistence is None:
        if layout.ram.extension is None or (
            cf.ram.start != layout.ram.extension.start or cf.ram.end != layout.ram.extension.end
        ):
            raise ValueError("cruise_free RAM range differs from ram.extension")
    else:
        ee = layout.eeprom_persistence
        if layout.ram.extension is None or (
            cf.ram.overlaps(ee.ram)
            or cf.ram.start != layout.ram.extension.start
            or cf.ram.end != ee.ram.start
            or ee.ram.end != layout.ram.extension.end
        ):
            raise ValueError(
                "cruise_free and eeprom_persistence RAM ranges do not tile ram.extension"
            )
    hook_by_key = {hook.key: hook for hook in layout.hooks}
    for hook_key, region_key in (
        ("stationary_rx_dispatch", "stationary_rx_wrapper"),
        ("tach_180_serializer", "tach_180_wrapper"),
        ("tach_1f9_serializer", "tach_1f9_wrapper"),
    ):
        hook = hook_by_key.get(hook_key)
        region = code.get(region_key)
        if hook is None or region is None or hook.replacement != region.entry:
            raise ValueError(f"cruise_free hook {hook_key!r} and code region {region_key!r} differ")
    return {
        "cruise_free_startup_init",
        "stationary_rx_wrapper",
        "cruise_free_step",
        "cruise_free_ascd_enabled",
        "cruise_free_feedback_ext",
        "tach_180_wrapper",
        "tach_1f9_wrapper",
        "tach_override_apply",
        "cruise_free_menu",
    }


def _validate_eeprom_extension(layout: Layout, code: Mapping[str, CodeRegion]) -> set[str]:
    ee = layout.eeprom_persistence
    if ee is None:
        return set()
    if layout.cruise_free is None:
        raise ValueError("eeprom_persistence requires cruise_free layout")
    if ee.config.size != eeprom_model.EEPROM_CONFIG_SIZE:
        raise ValueError("eeprom_persistence configuration size differs")
    if len(ee.default_configuration) != ee.config.size:
        raise ValueError("eeprom_persistence default configuration length differs")
    decoded_ee = eeprom_model.EepromPersistenceConfig.from_bytes(ee.default_configuration)
    if (
        not decoded_ee.is_valid()
        or decoded_ee.to_bytes() != ee.default_configuration
        or decoded_ee != eeprom_model.EepromPersistenceConfig()
    ):
        raise ValueError("eeprom_persistence default configuration differs from model default")
    if ee.ram.size != 64:
        raise ValueError("eeprom_persistence RAM size must be 64 bytes")
    if (
        ee.page_a_address != eeprom_model.PAGE_A_ADDRESS
        or ee.page_b_address != eeprom_model.PAGE_B_ADDRESS
    ):
        raise ValueError("eeprom_persistence pages must match 0x0680 and 0x0700")
    hook_by_key = {hook.key: hook for hook in layout.hooks}
    ee_hook = hook_by_key.get("eeprom_periodic_task")
    ee_region = code.get("eeprom_task_wrapper")
    if ee_hook is None or ee_region is None or ee_hook.replacement != ee_region.entry:
        raise ValueError("eeprom_persistence hook and eeprom_task_wrapper entry differ")
    acq_anchor = layout.anchor_by_key.get("stock_sci2_acquire_entry")
    rel_anchor = layout.anchor_by_key.get("stock_sci2_release_entry")
    if (
        acq_anchor is None
        or rel_anchor is None
        or acq_anchor.address != ee.stock_sci2_acquire
        or rel_anchor.address != ee.stock_sci2_release
    ):
        raise ValueError("eeprom_persistence SCI2 acquire/release anchors differ")
    return {
        "eeprom_boot_restore",
        "eeprom_warm_sync",
        "eeprom_task_wrapper",
    }


def _validate_extensions_and_regions(layout: Layout, code: Mapping[str, CodeRegion]) -> None:
    _validate_anchor_overlap(layout)
    _validate_feedback_hooks(layout, code)

    adapter_count = sum(family.access_kind == "adapter" for family in layout.families)
    shadow_count = sum(family.access_kind == "ram_shadow" for family in layout.families)
    expected_access_split = {
        "single-cvtc": (10, 2),
        "dual-cvtc": (11, 2),
        "sh7059-1nd": (11 + len(IGNITION_STATE_FAMILY_KEYS), 3),
        "sh7059-1me3b": (11 + len(IGNITION_STATE_FAMILY_KEYS), 3),
        "sh7059-1ek7a": (11 + len(IGNITION_STATE_FAMILY_KEYS), 3),
        "sh7058-jk78": (11, 3),
    }[layout.variant]
    if (adapter_count, shadow_count) != expected_access_split:
        raise ValueError("production adapter and RAM-shadow split differs")

    expected_assembled_regions = _base_assembled_regions(layout)
    expected_assembled_regions.update(_validate_cruise_free_extension(layout, code))
    expected_assembled_regions.update(_validate_eeprom_extension(layout, code))
    if layout.assembled_region_keys != expected_assembled_regions:
        raise ValueError(
            "implemented assembly region set differs: "
            + ", ".join(sorted(layout.assembled_region_keys ^ expected_assembled_regions))
        )


def erased_rom(layout: Layout) -> AddressRange:
    """Return the region that every input image keeps erased."""
    return layout.free_rom if layout.variant == "sh7058-jk78" else layout.claimed_rom


def _validate_erased_regions(layout: Layout, data: bytes) -> None:
    if layout.free_rom.end > len(data):
        raise ValueError("audited free region extends beyond the ROM image")
    erased = erased_rom(layout)
    erased_bytes = data[erased.start : erased.end]
    if erased_bytes != bytes([0xFF]) * erased.size:
        first = next(index for index, value in enumerate(erased_bytes) if value != 0xFF)
        region = "free" if layout.variant == "sh7058-jk78" else "claimed"
        raise ValueError(f"{region} ROM is not erased at {erased.start + first:#x}")
    for extension in layout.claimed_rom_extensions:
        ext_bytes = data[extension.start : extension.end]
        if ext_bytes != bytes([0xFF]) * extension.size:
            first = next(index for index, value in enumerate(ext_bytes) if value != 0xFF)
            raise ValueError(f"claimed ROM extension is not erased at {extension.start + first:#x}")


def _validate_image_anchors_and_hooks(layout: Layout, data: bytes) -> None:
    for anchor in layout.anchors:
        actual = int.from_bytes(
            data[anchor.address : anchor.address + anchor.width],
            layout.byte_order,
        )
        if actual != anchor.value:
            raise ValueError(
                f"{anchor.key}: anchor at {anchor.address:#x} is "
                f"{actual:#x}, expected {anchor.value:#x}"
            )
    for hook in layout.hooks:
        actual = int.from_bytes(
            data[hook.address : hook.address + hook.width],
            layout.byte_order,
        )
        if actual != hook.stock:
            raise ValueError(
                f"{hook.key}: stock literal at {hook.address:#x} is "
                f"{actual:#x}, expected {hook.stock:#x}"
            )


def _validate_image_feedback(layout: Layout, data: bytes) -> None:
    feedback = layout.feedback
    config_record = int.from_bytes(
        data[feedback.config_record_address : feedback.config_record_address + 4],
        layout.byte_order,
    )
    if config_record != feedback.config_record:
        raise ValueError(
            "feedback CAN configuration at "
            f"{feedback.config_record_address:#x} is {config_record:#x}, "
            f"expected {feedback.config_record:#x}"
        )
    payload_base = int.from_bytes(
        data[
            feedback.serializer_payload_base_literal : feedback.serializer_payload_base_literal + 4
        ],
        layout.byte_order,
    )
    if payload_base != feedback.serializer_payload_base:
        raise ValueError(
            "feedback serializer payload base at "
            f"{feedback.serializer_payload_base_literal:#x} is "
            f"{payload_base:#x}, expected "
            f"{feedback.serializer_payload_base:#x}"
        )


def _validate_image_contract(layout: Layout, image: romkit.Image) -> romkit.Image:
    """Validate byte anchors shared by exact and compatible input images."""
    data = image.data
    _validate_erased_regions(layout, data)
    _validate_image_anchors_and_hooks(layout, data)
    _validate_image_feedback(layout, data)
    for family in layout.families:
        source_end = family.canonical_address + family.byte_length
        container_end = family.stock_container_start + family.stock_container_size
        if source_end > len(data) or container_end > len(data):
            raise ValueError(f"{family.key}: source extends beyond the ROM")
        if family.stock_container_start + family.selected_offset != family.canonical_address:
            raise ValueError(f"{family.key}: canonical map is not at selected container offset")
    return image


def _resolve_layout(
    layout: Layout | None,
    load_default_layout: Callable[[], Layout] | None,
) -> Layout:
    if layout is not None:
        return layout
    if load_default_layout is None:
        raise ValueError("layout is required when no default loader is supplied")
    return load_default_layout()


def _first_diff_offset(left: bytes, right: bytes) -> int:
    return next(
        offset
        for offset, (actual, expected) in enumerate(zip(left, right, strict=True))
        if actual != expected
    )


def validate_image(
    layout: Layout | None = None,
    image: romkit.Image | None = None,
    *,
    load_default_layout: Callable[[], Layout] | None = None,
) -> romkit.Image:
    """Validate the layout against the exact stock image and return the image."""
    resolved = _resolve_layout(layout, load_default_layout)
    image = image or romkit.load(resolved.rom)
    digest = hashlib.sha256(image.data).hexdigest()
    if digest != resolved.source_sha256:
        raise ValueError(
            f"{resolved.rom}: image sha256 is {digest}, layout declares {resolved.source_sha256}"
        )
    return _validate_image_contract(resolved, image)


def _validate_stock_baseline(
    layout: Layout,
    canonical_image: romkit.Image,
    stock_image: romkit.Image | None,
) -> romkit.Image:
    if stock_image is None:
        return canonical_image
    _validate_image_contract(layout, stock_image)
    if len(stock_image.data) != len(canonical_image.data):
        raise ValueError(
            f"{stock_image.rom}: stock image has {len(stock_image.data)} "
            f"bytes, expected {len(canonical_image.data)}"
        )
    for start, end in compatible_protected_ranges(len(stock_image.data)):
        if stock_image.data[start:end] != canonical_image.data[start:end]:
            relative = _first_diff_offset(
                stock_image.data[start:end],
                canonical_image.data[start:end],
            )
            raise ValueError(
                f"{stock_image.rom}: stock protected ROM differs from "
                f"canonical {layout.rom} at {start + relative:#x}"
            )
    return stock_image


def validate_compatible_image(
    layout: Layout | None = None,
    image: romkit.Image | None = None,
    stock_image: romkit.Image | None = None,
    *,
    load_default_layout: Callable[[], Layout] | None = None,
) -> romkit.Image:
    """Validate a calibrated target image against its stock baseline.

    Compatible inputs may differ only in the calibration/configuration
    partition. The vector prefix, complete upper partition, all patch anchors,
    the ROM identity, and the claimed erased region must still match the
    selected stock image. A supplied baseline must itself retain the protected
    ranges declared by the selected target layout. JK78C requires the complete
    audited free region to remain erased.
    """
    resolved = _resolve_layout(layout, load_default_layout)
    if image is None:
        raise ValueError("compatible input image is required")
    canonical_image = validate_image(resolved, romkit.load(resolved.rom))
    baseline_image = _validate_stock_baseline(resolved, canonical_image, stock_image)
    if len(image.data) != len(baseline_image.data):
        raise ValueError(
            f"{image.rom}: compatible image has {len(image.data)} bytes, "
            f"expected {len(baseline_image.data)}"
        )
    _validate_image_contract(resolved, image)

    identity = image.data[COMPATIBLE_IDENTITY_START:COMPATIBLE_IDENTITY_END]
    expected_identity = baseline_image.data[COMPATIBLE_IDENTITY_START:COMPATIBLE_IDENTITY_END]
    if identity != expected_identity:
        raise ValueError(
            f"{image.rom}: calibration identity at "
            f"{COMPATIBLE_IDENTITY_START:#x} differs from selected stock"
        )

    for start, end in compatible_protected_ranges(len(baseline_image.data)):
        candidate = image.data[start:end]
        baseline = baseline_image.data[start:end]
        if candidate != baseline:
            relative = _first_diff_offset(candidate, baseline)
            raise ValueError(
                f"{image.rom}: protected "
                f"{'upper ROM' if start >= COMPATIBLE_CALIBRATION_END else 'ROM'} "
                f"differs from selected stock at {start + relative:#x}"
            )
    return image


def _validate_source_image(
    layout: Layout,
    image: romkit.Image | None,
    source_policy: str,
    stock_image: romkit.Image | None = None,
    *,
    load_default_layout: Callable[[], Layout] | None = None,
) -> romkit.Image:
    if source_policy == "exact":
        return validate_image(layout, image, load_default_layout=load_default_layout)
    if source_policy == "compatible":
        return validate_compatible_image(
            layout, image, stock_image, load_default_layout=load_default_layout
        )
    raise ValueError(
        f"unsupported source policy {source_policy!r}; expected 'exact' or 'compatible'"
    )


def materialize_calibration_copies(
    layout: Layout | None = None,
    image: romkit.Image | None = None,
    source_policy: str = "exact",
    stock_image: romkit.Image | None = None,
    *,
    load_default_layout: Callable[[], Layout] | None = None,
) -> bytes:
    """Return an in-memory image with identical slot copies and pointer tables.

    Hook literals and injected code remain untouched. The result is suitable
    for unit tests and definition rendering only, not for flashing.
    """
    resolved = _resolve_layout(layout, load_default_layout)
    validated = _validate_source_image(
        resolved,
        image,
        source_policy,
        stock_image=stock_image,
        load_default_layout=load_default_layout,
    )
    data = bytearray(validated.data)
    for family in resolved.families:
        source = validated.data[
            family.canonical_address : family.canonical_address + family.byte_length
        ]
        for address in family.copies:
            data[address : address + family.byte_length] = source
        pointers = b"".join(
            address.to_bytes(4, resolved.byte_order) for address in family.all_slot_addresses
        )
        start = family.pointer_table
        data[start : start + len(pointers)] = pointers
    return bytes(data)


def validate_assembled_blob(
    unit: AssemblyUnit,
    blob: bytes | bytearray | memoryview | str | Path,
) -> bytes:
    """Validate one raw Ghidra assembly output against its manifest lock."""
    raw = Path(blob).read_bytes() if isinstance(blob, (str, Path)) else bytes(blob)
    if len(raw) != unit.span.size:
        raise ValueError(f"{unit.key}: blob has {len(raw)} bytes, expected {unit.span.size}")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != unit.expected_sha256:
        raise ValueError(f"{unit.key}: blob SHA-256 is {digest}, expected {unit.expected_sha256}")
    return raw
