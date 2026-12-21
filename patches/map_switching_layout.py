#!/usr/bin/env python3
"""Validated storage model for registered map-switching runtime targets.

The manifest is the single source for slot addresses shared by the firmware
contract and definition projection. JK08A is the canonical layout image;
relocated targets carry explicit source, address, and payload bindings. This
module can materialize calibration copies in memory for tests. It never writes
a ROM image.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import map_switching_cruise_free as cruise_free_model
from patches import map_switching_eeprom as eeprom_model
from patches._map_switching_layout_image import (
    _validate_image_contract,
    _validate_source_image as _validate_source_image_impl,
    erased_rom,
    materialize_calibration_copies as _materialize_calibration_copies_impl,
    validate_assembled_blob,
    validate_compatible_image as _validate_compatible_image_impl,
    validate_image as _validate_image_impl,
)
from patches._map_switching_layout_types import (
    AddressRange,
    Anchor,
    AssemblyUnit,
    COMPATIBLE_CALIBRATION_END,
    COMPATIBLE_CALIBRATION_START,
    COMPATIBLE_IDENTITY_END,
    COMPATIBLE_IDENTITY_START,
    COMPATIBLE_PROTECTED_RANGES,
    CodeRegion,
    CruiseFreeLayout,
    DEFAULT_MANIFEST,
    EepromPersistenceLayout,
    FUSED_IGNITION_VARIANTS,
    Family,
    FeedbackLayout,
    Hook,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_VARIANTS,
    Layout,
    RamLayout,
    STORAGE_BYTES,
    VQ37_VARIANTS,
    _require_keys,
    _unique,
    compatible_protected_ranges,
)
from patches._map_switching_layout_validate import validate_structure
from tools.mapkit import rom as romkit

__all__ = [
    "AddressRange",
    "Anchor",
    "AssemblyUnit",
    "COMPATIBLE_CALIBRATION_END",
    "COMPATIBLE_CALIBRATION_START",
    "COMPATIBLE_IDENTITY_END",
    "COMPATIBLE_IDENTITY_START",
    "COMPATIBLE_PROTECTED_RANGES",
    "CodeRegion",
    "CruiseFreeLayout",
    "DEFAULT_MANIFEST",
    "EepromPersistenceLayout",
    "FUSED_IGNITION_VARIANTS",
    "Family",
    "FeedbackLayout",
    "Hook",
    "IGNITION_STATE_FAMILY_KEYS",
    "IGNITION_STATE_VARIANTS",
    "Layout",
    "ROOT",
    "RamLayout",
    "STORAGE_BYTES",
    "VQ37_VARIANTS",
    "compatible_protected_ranges",
    "cruise_free_model",
    "eeprom_model",
    "erased_rom",
    "load_layout",
    "main",
    "materialize_calibration_copies",
    "romkit",
    "validate_assembled_blob",
    "validate_compatible_image",
    "validate_image",
    "validate_structure",
]


def load_layout(path=DEFAULT_MANIFEST):
    """Load a manifest without reading or modifying a ROM image."""
    path = Path(path)
    st = path.stat()
    return _load_layout_cached(path.resolve(), st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=None)
def _load_layout_cached(path, _mtime_ns, _size):
    with path.open("rb") as source:
        raw = tomllib.load(source)
    _require_keys(
        raw,
        (
            "schema_version",
            "rom",
            "source_sha256",
            "slot_count",
            "byte_order",
            "free_rom_start",
            "free_rom_end",
            "claimed_rom_start",
            "claimed_rom_end",
            "ram",
            "feedback",
            "code_region",
            "assembly_unit",
            "anchor",
            "hook",
            "family",
        ),
        path.name,
    )

    ram_raw = raw["ram"]
    _require_keys(
        ram_raw,
        (
            "reservation_start",
            "reservation_end",
            "selector_start",
            "selector_size",
            "fuel_cut_shadow_start",
            "fuel_cut_shadow_size",
            "throttle_shadow_start",
            "throttle_shadow_size",
            "throttle_selected_offset",
            "stock_throttle_runtime",
        ),
        f"{path.name} [ram]",
    )
    extension = None
    if "extension_start" in ram_raw or "extension_size" in ram_raw:
        _require_keys(
            ram_raw,
            ("extension_start", "extension_size"),
            f"{path.name} [ram]",
        )
        extension = AddressRange(
            ram_raw["extension_start"],
            ram_raw["extension_start"] + ram_raw["extension_size"],
            "ram.extension",
        )
    ram = RamLayout(
        reservation=AddressRange(
            ram_raw["reservation_start"],
            ram_raw["reservation_end"],
            "ram.reservation",
        ),
        selector=AddressRange(
            ram_raw["selector_start"],
            ram_raw["selector_start"] + ram_raw["selector_size"],
            "ram.selector",
        ),
        fuel_cut_shadow=AddressRange(
            ram_raw["fuel_cut_shadow_start"],
            ram_raw["fuel_cut_shadow_start"]
            + ram_raw["fuel_cut_shadow_size"],
            "ram.fuel_cut_shadow",
        ),
        throttle_shadow=AddressRange(
            ram_raw["throttle_shadow_start"],
            ram_raw["throttle_shadow_start"]
            + ram_raw["throttle_shadow_size"],
            "ram.throttle_shadow",
        ),
        throttle_selected_offset=ram_raw["throttle_selected_offset"],
        stock_throttle_runtime=ram_raw["stock_throttle_runtime"],
        extension=extension,
    )

    claimed_rom_extensions = []
    for index, item in enumerate(raw.get("claimed_rom_extension", ())):
        _require_keys(item, ("start", "end"), "claimed_rom_extension")
        claimed_rom_extensions.append(
            AddressRange(
                item["start"],
                item["end"],
                f"claimed_rom_extension[{index}]",
            )
        )

    cruise_free = None
    if "cruise_free" in raw:
        cf_raw = raw["cruise_free"]
        _require_keys(
            cf_raw,
            (
                "config_address",
                "config_size",
                "default_configuration",
                "ram_start",
                "ram_size",
                "rpm_fine_address",
                "rpm_coarse_address",
                "brake_address",
                "brake_mask",
                "app1_address",
                "app2_address",
                "port_state_address",
                "port_ready_mask",
                "hcan1_state_address",
                "hcan1_init_mask",
                "rx_state_address",
                "rx_new_frame_mask",
                "rx_raw_speed_address",
                "mil_byte_address",
                "mil_mask",
                "tach_180_payload_address",
                "tach_1f9_payload_address",
            ),
            f"{path.name} [cruise_free]",
        )
        try:
            default_cfg = bytes.fromhex(
                "".join(cf_raw["default_configuration"].split())
            )
        except (AttributeError, ValueError) as error:
            raise ValueError(
                "cruise_free.default_configuration is not hexadecimal"
            ) from error
        cruise_free = CruiseFreeLayout(
            config=AddressRange(
                cf_raw["config_address"],
                cf_raw["config_address"] + cf_raw["config_size"],
                "cruise_free.configuration",
            ),
            default_configuration=default_cfg,
            ram=AddressRange(
                cf_raw["ram_start"],
                cf_raw["ram_start"] + cf_raw["ram_size"],
                "cruise_free.ram",
            ),
            rpm_fine_address=cf_raw["rpm_fine_address"],
            rpm_coarse_address=cf_raw["rpm_coarse_address"],
            brake_address=cf_raw["brake_address"],
            brake_mask=cf_raw["brake_mask"],
            app1_address=cf_raw["app1_address"],
            app2_address=cf_raw["app2_address"],
            port_state_address=cf_raw["port_state_address"],
            port_ready_mask=cf_raw["port_ready_mask"],
            hcan1_state_address=cf_raw["hcan1_state_address"],
            hcan1_init_mask=cf_raw["hcan1_init_mask"],
            rx_state_address=cf_raw["rx_state_address"],
            rx_new_frame_mask=cf_raw["rx_new_frame_mask"],
            rx_raw_speed_address=cf_raw["rx_raw_speed_address"],
            mil_byte_address=cf_raw["mil_byte_address"],
            mil_mask=cf_raw["mil_mask"],
            tach_180_payload_address=cf_raw["tach_180_payload_address"],
            tach_1f9_payload_address=cf_raw["tach_1f9_payload_address"],
        )

    eeprom_persistence = None
    if "eeprom_persistence" in raw:
        ee_raw = raw["eeprom_persistence"]
        _require_keys(
            ee_raw,
            (
                "config_address",
                "config_size",
                "default_configuration",
                "ram_start",
                "ram_size",
                "page_a_address",
                "page_b_address",
                "sci2_base_address",
                "pcdr_address",
                "pcdr_cs_mask",
                "pldr_address",
                "pldr_ig_mask",
                "stock_sci2_acquire",
                "stock_sci2_release",
                "stock_busy_address",
                "port_state_address",
                "shutdown_req_address",
                "shutdown_state_address",
                "reinit_mode_address",
                "vbat_address",
                "vbat_min_raw",
            ),
            f"{path.name} [eeprom_persistence]",
        )
        try:
            default_ee_cfg = bytes.fromhex(
                "".join(ee_raw["default_configuration"].split())
            )
        except (AttributeError, ValueError) as error:
            raise ValueError(
                "eeprom_persistence.default_configuration is not hexadecimal"
            ) from error
        eeprom_persistence = EepromPersistenceLayout(
            config=AddressRange(
                ee_raw["config_address"],
                ee_raw["config_address"] + ee_raw["config_size"],
                "eeprom_persistence.configuration",
            ),
            default_configuration=default_ee_cfg,
            ram=AddressRange(
                ee_raw["ram_start"],
                ee_raw["ram_start"] + ee_raw["ram_size"],
                "eeprom_persistence.ram",
            ),
            page_a_address=ee_raw["page_a_address"],
            page_b_address=ee_raw["page_b_address"],
            sci2_base_address=ee_raw["sci2_base_address"],
            pcdr_address=ee_raw["pcdr_address"],
            pcdr_cs_mask=ee_raw["pcdr_cs_mask"],
            pldr_address=ee_raw["pldr_address"],
            pldr_ig_mask=ee_raw["pldr_ig_mask"],
            stock_sci2_acquire=ee_raw["stock_sci2_acquire"],
            stock_sci2_release=ee_raw["stock_sci2_release"],
            stock_busy_address=ee_raw["stock_busy_address"],
            port_state_address=ee_raw["port_state_address"],
            shutdown_req_address=ee_raw["shutdown_req_address"],
            shutdown_state_address=ee_raw["shutdown_state_address"],
            reinit_mode_address=ee_raw["reinit_mode_address"],
            vbat_address=ee_raw["vbat_address"],
            vbat_min_raw=ee_raw["vbat_min_raw"],
            telemetry_status_address=ee_raw.get(
                "telemetry_status_address", 0xFFFF5E07
            ),
        )

    feedback_raw = raw["feedback"]
    _require_keys(
        feedback_raw,
        (
            "can_channel",
            "mailbox_index",
            "config_record_address",
            "config_record",
            "frame_id",
            "dlc",
            "serializer",
            "dispatch_literal",
            "serializer_payload_base_literal",
            "serializer_payload_base",
            "payload_offset",
            "payload_start",
            "status_byte_index",
            "status_byte_address",
            "status_mask",
            "lamp_on_value",
            "lamp_off_value",
            "phase_counts_address",
            "payload_on_frames",
            "payload_off_frames",
            "default_on_frames",
            "default_off_frames",
            "encoding_evidence",
        ),
        f"{path.name} [feedback]",
    )
    feedback = FeedbackLayout(**feedback_raw)

    code_regions = []
    for item in raw["code_region"]:
        _require_keys(item, ("key", "start", "end", "entry"), "code_region")
        code_regions.append(
            CodeRegion(
                key=item["key"],
                span=AddressRange(item["start"], item["end"], item["key"]),
                entry=item["entry"],
            )
        )

    assembly_units = []
    for item in raw["assembly_unit"]:
        _require_keys(
            item,
            (
                "key",
                "source",
                "start",
                "end",
                "fill",
                "language",
                "expected_sha256",
                "instruction_count",
                "data_bytes",
                "code_regions",
            ),
            "assembly_unit",
        )
        assembly_units.append(
            AssemblyUnit(
                key=item["key"],
                source=item["source"],
                span=AddressRange(
                    item["start"],
                    item["end"],
                    f"assembly.{item['key']}",
                ),
                fill=item["fill"],
                language=item["language"],
                expected_sha256=item["expected_sha256"],
                instruction_count=item["instruction_count"],
                data_bytes=item["data_bytes"],
                code_regions=tuple(item["code_regions"]),
            )
        )

    anchors = []
    for item in raw["anchor"]:
        _require_keys(
            item,
            ("key", "address", "width", "value", "purpose"),
            "anchor",
        )
        anchors.append(Anchor(**item))

    hooks = []
    for item in raw["hook"]:
        _require_keys(
            item,
            ("key", "address", "width", "stock", "replacement", "purpose"),
            "hook",
        )
        hooks.append(Hook(**item))

    families = []
    for item in raw["family"]:
        _require_keys(
            item,
            (
                "key",
                "group",
                "name",
                "canonical_address",
                "width",
                "height",
                "storage_type",
                "access_kind",
                "copy_alignment",
                "copies",
                "pointer_table",
            ),
            "family",
        )
        canonical = item["canonical_address"]
        element_size = STORAGE_BYTES.get(item["storage_type"])
        if element_size is None:
            raise ValueError(
                f"{item['key']}: unsupported storage_type "
                f"{item['storage_type']!r}"
            )
        byte_length = item["width"] * item["height"] * element_size
        families.append(
            Family(
                key=item["key"],
                group=item["group"],
                name=item["name"],
                canonical_address=canonical,
                width=item["width"],
                height=item["height"],
                storage_type=item["storage_type"],
                access_kind=item["access_kind"],
                adapter=item.get("adapter"),
                copy_alignment=item["copy_alignment"],
                copies=tuple(item["copies"]),
                pointer_table=item["pointer_table"],
                stock_container_start=item.get(
                    "stock_container_start", canonical
                ),
                stock_container_size=item.get(
                    "stock_container_size", byte_length
                ),
                selected_offset=item.get("selected_offset", 0),
                shadow_start=item.get("shadow_start"),
                runtime_shadow_address=item.get("runtime_shadow_address"),
            )
        )

    layout = Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        source_sha256=raw["source_sha256"],
        slot_count=raw["slot_count"],
        byte_order=raw["byte_order"],
        free_rom=AddressRange(
            raw["free_rom_start"], raw["free_rom_end"], "free_rom"
        ),
        claimed_rom=AddressRange(
            raw["claimed_rom_start"],
            raw["claimed_rom_end"],
            "claimed_rom",
        ),
        ram=ram,
        feedback=feedback,
        code_regions=tuple(code_regions),
        assembly_units=tuple(assembly_units),
        anchors=tuple(anchors),
        hooks=tuple(hooks),
        families=tuple(families),
        claimed_rom_extensions=tuple(claimed_rom_extensions),
        cruise_free=cruise_free,
        eeprom_persistence=eeprom_persistence,
    )
    validate_structure(layout)
    return layout


def validate_image(layout=None, image=None):
    """Validate the layout against the exact stock image and return the image."""
    return _validate_image_impl(
        layout, image, load_default_layout=load_layout
    )


def validate_compatible_image(layout=None, image=None, stock_image=None):
    """Validate a calibrated target image against its stock baseline."""
    return _validate_compatible_image_impl(
        layout, image, stock_image, load_default_layout=load_layout
    )


def _validate_source_image(layout, image, source_policy, stock_image=None):
    return _validate_source_image_impl(
        layout,
        image,
        source_policy,
        stock_image=stock_image,
        load_default_layout=load_layout,
    )


def materialize_calibration_copies(
    layout=None, image=None, source_policy="exact", stock_image=None
):
    """Return an in-memory image with identical slot copies and pointer tables."""
    return _materialize_calibration_copies_impl(
        layout,
        image,
        source_policy=source_policy,
        stock_image=stock_image,
        load_default_layout=load_layout,
    )


def main():
    layout = load_layout()
    validate_image(layout)
    reserved = layout.reserved_rom_ranges()
    used = sum(region.size for region in reserved)
    print(
        f"{DEFAULT_MANIFEST.relative_to(ROOT)}: "
        f"{len(layout.families)} families, {layout.slot_count} slots, "
        f"{len(layout.hooks)} verified hooks"
    )
    print(
        f"claimed ROM [{layout.claimed_rom.start:#x}, "
        f"{layout.claimed_rom.end:#x}): {layout.claimed_rom.size} bytes, "
        f"{used} bytes allocated"
    )
    print(
        f"RAM [{layout.ram.reservation.start:#x}, "
        f"{layout.ram.reservation.end:#x}): "
        f"{layout.ram.reservation.size} bytes reserved"
    )
    assembly_status = (
        "pending: "
        + ", ".join(sorted(layout.unassembled_region_keys))
        if layout.unassembled_region_keys
        else "complete"
    )
    print(
        f"assembly: {len(layout.assembly_units)} units, "
        f"{layout.assembled_instruction_count} instructions, "
        f"{layout.assembled_data_bytes} data bytes; {assembly_status}"
    )


if __name__ == "__main__":
    main()
