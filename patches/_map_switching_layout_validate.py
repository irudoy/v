"""Structural manifest validation for map-switching runtime targets."""

from __future__ import annotations

from pathlib import Path

from patches._map_switching_layout_image import _validate_extensions_and_regions
from patches._map_switching_layout_types import (
    AddressRange,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_VARIANTS,
    VQ37_VARIANTS,
    _unique,
)


def validate_structure(layout):
    """Validate all manifest invariants that do not require image bytes."""
    if layout.schema_version != 2:
        raise ValueError(
            f"unsupported map-switching layout schema {layout.schema_version}"
        )
    if (
        (layout.variant == "single-cvtc" and layout.rom != "JK08A")
        or (
            layout.variant == "dual-cvtc"
            and layout.rom not in {"JK00C", "JK00D"}
        )
        or (
            layout.variant == "sh7059-1nd"
            and layout.rom not in {"1ND0A", "1ND3B", "JU66B"}
        )
        or (
            layout.variant == "sh7059-1me3b"
            and layout.rom != "1ME3B"
        )
        or (
            layout.variant == "sh7059-1ek7a"
            and layout.rom != "1EK7A"
        )
        or (
            layout.variant == "sh7058-jk78"
            and layout.rom != "JK78C"
        )
        or layout.variant not in {
            "single-cvtc", "dual-cvtc", *VQ37_VARIANTS
        }
    ):
        raise ValueError(
            f"unsupported map-switching target {layout.rom!r} "
            f"variant={layout.variant!r}"
        )
    if layout.byte_order != "big":
        raise ValueError("map-switching layouts must use big-endian words")
    if layout.slot_count != 5:
        raise ValueError("the pilot contract requires exactly five slots")
    if len(layout.source_sha256) != 64:
        raise ValueError("source_sha256 must contain 64 hexadecimal digits")
    try:
        bytes.fromhex(layout.source_sha256)
    except ValueError as error:
        raise ValueError("source_sha256 is not hexadecimal") from error
    for span in layout.claimed_rom_ranges:
        if not any(free.contains(span) for free in layout.free_rom_ranges):
            raise ValueError("claimed ROM range is outside the audited free region")
    ordered_claimed = sorted(
        layout.claimed_rom_ranges, key=lambda item: (item.start, item.end)
    )
    for left, right in zip(ordered_claimed, ordered_claimed[1:]):
        if left.overlaps(right):
            raise ValueError(
                f"claimed ROM ranges overlap: {left.key} and {right.key}"
            )
    required_family_keys = {
        "over_run_fuel_hold",
        "over_run_fuel_cut",
        "over_run_fuel_restore",
        "over_run_fuel_intermediate_restore",
        "high_octane_timing_state",
        "high_detonation_timing_state",
        "cold_idle_ignition_timing",
        "idle_ignition_timing",
        "exhaust_cvtc_target",
        "fuel_compensation_main",
        "rev_limit_fuel_cut",
        "rev_limit_throttle_cut",
    }
    if layout.variant == "dual-cvtc":
        required_family_keys.remove("exhaust_cvtc_target")
        required_family_keys.update({
            "intake_cvtc_target",
            "exhaust_cvtc_target",
        })
    elif layout.variant in VQ37_VARIANTS:
        required_family_keys = {
            "over_run_fuel_hold",
            "over_run_fuel_cut",
            "over_run_fuel_restore",
            "over_run_fuel_intermediate_restore",
            "ignition_surface_hot",
            "ignition_surface_cold",
            "cold_idle_ignition_timing",
            "idle_ignition_timing_default",
            "idle_ignition_timing_alternate",
            "fuel_compensation_main_default",
            "fuel_compensation_main_alternate",
            "rev_limit_fuel_cut_caps",
            "rev_limit_fuel_cut_curves",
            "rev_limit_throttle_cut",
        }
        if layout.variant in IGNITION_STATE_VARIANTS:
            required_family_keys.update(IGNITION_STATE_FAMILY_KEYS)
    if len(layout.families) != len(required_family_keys):
        raise ValueError(
            "the production family count differs from the target variant"
        )
    actual_family_keys = {family.key for family in layout.families}
    if actual_family_keys != required_family_keys:
        raise ValueError(
            "pilot family set differs: "
            + ", ".join(sorted(actual_family_keys ^ required_family_keys))
        )

    _unique(layout.code_regions, lambda item: item.key, "code_region keys")
    _unique(layout.assembly_units, lambda item: item.key, "assembly_unit keys")
    _unique(
        layout.assembly_units,
        lambda item: item.source,
        "assembly_unit sources",
    )
    _unique(layout.anchors, lambda item: item.key, "anchor keys")
    _unique(layout.anchors, lambda item: item.address, "anchor addresses")
    _unique(layout.hooks, lambda item: item.key, "hook keys")
    _unique(layout.hooks, lambda item: item.address, "hook addresses")
    startup_anchor = layout.anchor_by_key.get("startup_clear_start_stock")
    if layout.variant in VQ37_VARIANTS:
        allowed_vq37_anchors = (
            {"stock_sci2_acquire_entry", "stock_sci2_release_entry"}
            if layout.eeprom_persistence is not None
            else set()
        )
        unexpected = set(layout.anchor_by_key) - allowed_vq37_anchors
        if unexpected:
            raise ValueError(
                "VQ37 target must not inherit canonical anchors: "
                + ", ".join(sorted(unexpected))
            )
    elif (
        startup_anchor is None
        or startup_anchor.address != 0x000029CC
        or startup_anchor.width != 4
        or startup_anchor.value != 0xFFFF7000
    ):
        raise ValueError(
            "startup fallback clear must remain a stock read-only anchor"
        )
    _unique(layout.families, lambda item: item.key, "family keys")
    _unique(
        layout.families,
        lambda item: item.canonical_address,
        "family canonical addresses",
    )

    code = layout.code_region_by_key
    for region in layout.code_regions:
        if not layout.claimed_contains(region.span):
            raise ValueError(f"{region.key}: code region is outside claimed ROM")
        if not region.span.start <= region.entry < region.span.end:
            raise ValueError(f"{region.key}: entry is outside its code region")

    owned_code_regions = set()
    assembly_spans = []
    for unit in layout.assembly_units:
        if not layout.claimed_contains(unit.span):
            raise ValueError(
                f"{unit.key}: assembly unit is outside claimed ROM"
            )
        if (
            not unit.source
            or Path(unit.source).name != unit.source
            or not unit.source.endswith(".s")
        ):
            raise ValueError(
                f"{unit.key}: assembly source must be one local .s filename"
            )
        if not 0 <= unit.fill <= 0xFF:
            raise ValueError(f"{unit.key}: assembly fill is not a byte")
        if unit.language != "SuperH:BE:32:SH-2A":
            raise ValueError(
                f"{unit.key}: unsupported assembly language {unit.language!r}"
            )
        if len(unit.expected_sha256) != 64:
            raise ValueError(
                f"{unit.key}: assembly SHA-256 must contain 64 digits"
            )
        try:
            bytes.fromhex(unit.expected_sha256)
        except ValueError as error:
            raise ValueError(
                f"{unit.key}: assembly SHA-256 is not hexadecimal"
            ) from error
        if unit.instruction_count <= 0 or unit.data_bytes < 0:
            raise ValueError(
                f"{unit.key}: invalid assembly instruction/data counts"
            )
        if not unit.code_regions:
            raise ValueError(f"{unit.key}: assembly unit owns no code regions")
        unit_regions = []
        for key in unit.code_regions:
            if key not in code:
                raise ValueError(
                    f"{unit.key}: unknown assembled code region {key!r}"
                )
            if key in owned_code_regions:
                raise ValueError(
                    f"{key}: code region has multiple assembly owners"
                )
            owned_code_regions.add(key)
            unit_regions.append(code[key].span)
        unit_regions.sort(key=lambda item: (item.start, item.end))
        if (
            unit_regions[0].start != unit.span.start
            or unit_regions[-1].end != unit.span.end
        ):
            raise ValueError(
                f"{unit.key}: assembly span differs from owned code regions"
            )
        for left, right in zip(unit_regions, unit_regions[1:]):
            if left.end != right.start:
                raise ValueError(
                    f"{unit.key}: owned code regions are not contiguous"
                )
        assembly_spans.append(
            AddressRange(unit.span.start, unit.span.end, unit.key)
        )
    assembly_spans.sort(key=lambda item: (item.start, item.end))
    for left, right in zip(assembly_spans, assembly_spans[1:]):
        if left.overlaps(right):
            raise ValueError(
                f"assembly units overlap: {left.key} and {right.key}"
            )

    for family in layout.families:
        if family.width <= 0 or family.height <= 0:
            raise ValueError(f"{family.key}: map geometry must be positive")
        if family.copy_alignment <= 0:
            raise ValueError(f"{family.key}: copy_alignment must be positive")
        if family.byte_length % family.element_size:
            raise ValueError(f"{family.key}: map byte length is not integral")
        if len(family.copies) != layout.slot_count - 1:
            raise ValueError(
                f"{family.key}: expected {layout.slot_count - 1} copies"
            )
        for address in family.copies:
            if address % family.copy_alignment:
                raise ValueError(
                    f"{family.key}: copy {address:#x} violates "
                    f"{family.copy_alignment}-byte alignment"
                )
        if family.pointer_table % 4:
            raise ValueError(
                f"{family.key}: pointer table is not four-byte aligned"
            )
        if family.access_kind not in {"adapter", "ram_shadow"}:
            raise ValueError(
                f"{family.key}: unsupported access_kind "
                f"{family.access_kind!r}"
            )
        if family.access_kind == "adapter":
            if family.adapter not in code:
                raise ValueError(
                    f"{family.key}: unknown adapter {family.adapter!r}"
                )
            if family.shadow_start is not None:
                raise ValueError(
                    f"{family.key}: adapter family must not declare a shadow"
                )
        else:
            if family.adapter is not None:
                raise ValueError(
                    f"{family.key}: RAM-shadow family must not use an adapter"
                )
            if family.shadow_start is None:
                raise ValueError(
                    f"{family.key}: RAM-shadow family has no shadow_start"
                )
            if family.stock_container_size < family.byte_length:
                raise ValueError(
                    f"{family.key}: stock container is smaller than the map"
                )
            if not (
                0
                <= family.selected_offset
                <= family.stock_container_size - family.byte_length
            ):
                raise ValueError(
                    f"{family.key}: selected bytes fall outside the container"
                )

    ranges = sorted(
        layout.reserved_rom_ranges(), key=lambda item: (item.start, item.end)
    )
    for region in ranges:
        if not layout.claimed_contains(region):
            raise ValueError(
                f"{region.key}: [{region.start:#x}, {region.end:#x}) "
                "is outside claimed ROM"
            )
    for left, right in zip(ranges, ranges[1:]):
        if left.overlaps(right):
            raise ValueError(
                f"ROM allocations overlap: {left.key} and {right.key}"
            )

    ram_regions = (
        layout.ram.selector,
        layout.ram.fuel_cut_shadow,
        layout.ram.throttle_shadow,
    )
    for region in ram_regions:
        if not layout.ram.reservation.contains(region):
            raise ValueError(f"{region.key}: outside RAM reservation")
    if layout.ram.extension is not None and layout.ram.reservation.overlaps(
        layout.ram.extension
    ):
        raise ValueError("ram.extension overlaps ram.reservation")
    for index, left in enumerate(ram_regions):
        for right in ram_regions[index + 1 :]:
            if left.overlaps(right):
                raise ValueError(
                    f"RAM allocations overlap: {left.key} and {right.key}"
                )

    throttle = layout.family_by_key["rev_limit_throttle_cut"]
    if layout.variant not in VQ37_VARIANTS:
        fuel_cut = layout.family_by_key["rev_limit_fuel_cut"]
        if (
            fuel_cut.shadow_start != layout.ram.fuel_cut_shadow.start
            or fuel_cut.stock_container_size != layout.ram.fuel_cut_shadow.size
        ):
            raise ValueError(
                "fuel-cut family and RAM shadow declarations differ"
            )
    else:
        fuel_caps = layout.family_by_key["rev_limit_fuel_cut_caps"]
        fuel_curves = layout.family_by_key["rev_limit_fuel_cut_curves"]
        if (
            fuel_caps.shadow_start != layout.ram.fuel_cut_shadow.start
            or fuel_caps.stock_container_size != fuel_caps.byte_length
            or fuel_curves.shadow_start
            != fuel_caps.shadow_start + fuel_caps.byte_length
            or fuel_curves.stock_container_size != fuel_curves.byte_length
            or fuel_curves.shadow_start + fuel_curves.byte_length
            != layout.ram.fuel_cut_shadow.end
        ):
            raise ValueError(
                "VQ37 fuel-cut families do not tile the RAM shadow"
            )
    throttle_differs = (
        throttle.shadow_start != layout.ram.throttle_shadow.start
        or throttle.selected_offset != layout.ram.throttle_selected_offset
    )
    if layout.variant in VQ37_VARIANTS:
        throttle_differs = throttle_differs or (
            throttle.stock_container_size != throttle.byte_length
            or throttle.runtime_shadow_address is not None
            or layout.ram.stock_throttle_runtime != 0
        )
    else:
        throttle_differs = throttle_differs or (
            throttle.stock_container_size != layout.ram.throttle_shadow.size
            or throttle.runtime_shadow_address
            != layout.ram.stock_throttle_runtime
        )
    if throttle_differs:
        raise ValueError("throttle family and RAM shadow declarations differ")

    feedback = layout.feedback
    config_type = (feedback.config_record >> 24) & 0xFF
    config_dlc = (feedback.config_record >> 16) & 0xFF
    config_control = feedback.config_record & 0xFFFF
    config_frame_id = config_control >> 5
    if (
        feedback.can_channel != 1
        or feedback.mailbox_index != 3
        or config_type not in {3, 0xA3}
    ):
        raise ValueError(
            "feedback must use the validated HCAN1 transmit mailbox 3"
        )
    if config_dlc != feedback.dlc or feedback.dlc != 8:
        raise ValueError("feedback CAN configuration must have DLC 8")
    if (
        config_frame_id != feedback.frame_id
        or feedback.frame_id != 0x551
    ):
        raise ValueError("feedback CAN configuration must encode frame 0x551")
    if feedback.payload_start != (
        feedback.serializer_payload_base + feedback.payload_offset
    ):
        raise ValueError(
            "feedback payload start differs from the serializer base and offset"
        )
    if not 0 <= feedback.status_byte_index < feedback.dlc:
        raise ValueError("feedback status byte lies outside the CAN payload")
    if feedback.status_byte_address != (
        feedback.payload_start + feedback.status_byte_index
    ):
        raise ValueError(
            "feedback status address differs from its payload byte index"
        )
    if not 0 < feedback.status_mask <= 0xFF:
        raise ValueError("feedback status mask must select at least one bit")
    if (
        feedback.lamp_on_value & ~feedback.status_mask
        or feedback.lamp_off_value & ~feedback.status_mask
        or feedback.lamp_on_value == feedback.lamp_off_value
    ):
        raise ValueError(
            "feedback lamp values must be distinct values inside the mask"
        )
    if not feedback.encoding_evidence:
        raise ValueError("feedback encoding evidence must be declared")
    for label, on_frames, off_frames in (
        (
            "payload",
            feedback.payload_on_frames,
            feedback.payload_off_frames,
        ),
        (
            "default",
            feedback.default_on_frames,
            feedback.default_off_frames,
        ),
    ):
        if not (
            0 <= on_frames <= 0xFF
            and 0 <= off_frames <= 0xFF
        ):
            raise ValueError(
                f"feedback {label} frame counts must fit in uint8"
            )
        if (on_frames == 0) != (off_frames == 0):
            raise ValueError(
                f"feedback {label} frame counts must both be zero or "
                "both be nonzero"
            )

    for anchor in layout.anchors:
        if anchor.width not in {1, 2, 4}:
            raise ValueError(
                f"{anchor.key}: unsupported anchor width {anchor.width}"
            )
        limit = 1 << (anchor.width * 8)
        if not 0 <= anchor.value < limit:
            raise ValueError(
                f"{anchor.key}: value exceeds anchor width"
            )
        if not anchor.purpose:
            raise ValueError(f"{anchor.key}: anchor purpose is empty")

    code_entries = {region.entry for region in layout.code_regions}
    for hook in layout.hooks:
        if hook.width not in {1, 2, 4}:
            raise ValueError(f"{hook.key}: unsupported hook width {hook.width}")
        limit = 1 << (hook.width * 8)
        if not 0 <= hook.stock < limit:
            raise ValueError(f"{hook.key}: stock value exceeds hook width")
        if not 0 <= hook.replacement < limit:
            raise ValueError(
                f"{hook.key}: replacement value exceeds hook width"
            )
        in_reserved_ram = (
            layout.ram.reservation.start
            <= hook.replacement
            < layout.ram.reservation.end
        )
        if hook.replacement not in code_entries and not in_reserved_ram:
            raise ValueError(
                f"{hook.key}: replacement is neither a code entry nor "
                "reserved RAM"
            )

    _validate_extensions_and_regions(layout, code)
