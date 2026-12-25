"""Validated storage model for registered map-switching runtime targets.

The manifest is the single source for slot addresses shared by the firmware
contract and definition projection. JK08A is the canonical layout image;
relocated targets carry explicit source, address, and payload bindings. This
module can materialize calibration copies in memory for tests. It never writes
a ROM image.
"""

from __future__ import annotations

import sys
import tomllib
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom as romkit  # noqa: E402

from patches.core import romviz_export as rv  # noqa: E402
from patches.map_switching import map_switching_cruise_free as cruise_free_model  # noqa: E402
from patches.map_switching import map_switching_eeprom as eeprom_model  # noqa: E402
from patches.map_switching._map_switching_layout_image import (  # noqa: E402
    _validate_source_image as _validate_source_image_impl,
)
from patches.map_switching._map_switching_layout_image import (  # noqa: E402
    erased_rom,
    validate_assembled_blob,
)
from patches.map_switching._map_switching_layout_image import (  # noqa: E402
    materialize_calibration_copies as _materialize_calibration_copies_impl,
)
from patches.map_switching._map_switching_layout_image import (  # noqa: E402
    validate_compatible_image as _validate_compatible_image_impl,
)
from patches.map_switching._map_switching_layout_image import (  # noqa: E402
    validate_image as _validate_image_impl,
)
from patches.map_switching._map_switching_layout_types import (  # noqa: E402
    COMPATIBLE_CALIBRATION_END,
    COMPATIBLE_CALIBRATION_START,
    COMPATIBLE_IDENTITY_END,
    COMPATIBLE_IDENTITY_START,
    COMPATIBLE_PROTECTED_RANGES,
    DEFAULT_MANIFEST,
    FUSED_IGNITION_VARIANTS,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_VARIANTS,
    STORAGE_BYTES,
    VQ37_VARIANTS,
    AddressRange,
    Anchor,
    AssemblyUnit,
    CodeRegion,
    CruiseFreeLayout,
    EepromPersistenceLayout,
    Family,
    FeedbackLayout,
    Hook,
    Layout,
    RamLayout,
    _require_keys,
    compatible_protected_ranges,
)
from patches.map_switching._map_switching_layout_validate import validate_structure  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "COMPATIBLE_CALIBRATION_END",
    "COMPATIBLE_CALIBRATION_START",
    "COMPATIBLE_IDENTITY_END",
    "COMPATIBLE_IDENTITY_START",
    "COMPATIBLE_PROTECTED_RANGES",
    "DEFAULT_MANIFEST",
    "FUSED_IGNITION_VARIANTS",
    "IGNITION_STATE_FAMILY_KEYS",
    "IGNITION_STATE_VARIANTS",
    "ROOT",
    "STORAGE_BYTES",
    "VQ37_VARIANTS",
    "AddressRange",
    "Anchor",
    "AssemblyUnit",
    "CodeRegion",
    "CruiseFreeLayout",
    "EepromPersistenceLayout",
    "Family",
    "FeedbackLayout",
    "Hook",
    "Layout",
    "RamLayout",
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


def _parse_ram_layout(ram_raw: Mapping[str, Any], context: str) -> RamLayout:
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
        context,
    )
    extension = None
    if "extension_start" in ram_raw or "extension_size" in ram_raw:
        _require_keys(ram_raw, ("extension_start", "extension_size"), context)
        extension = AddressRange(
            ram_raw["extension_start"],
            ram_raw["extension_start"] + ram_raw["extension_size"],
            "ram.extension",
        )
    return RamLayout(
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
            ram_raw["fuel_cut_shadow_start"] + ram_raw["fuel_cut_shadow_size"],
            "ram.fuel_cut_shadow",
        ),
        throttle_shadow=AddressRange(
            ram_raw["throttle_shadow_start"],
            ram_raw["throttle_shadow_start"] + ram_raw["throttle_shadow_size"],
            "ram.throttle_shadow",
        ),
        throttle_selected_offset=ram_raw["throttle_selected_offset"],
        stock_throttle_runtime=ram_raw["stock_throttle_runtime"],
        extension=extension,
    )


def _parse_cruise_free_layout(cf_raw: Mapping[str, Any], context: str) -> CruiseFreeLayout:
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
        context,
    )
    try:
        default_cfg = bytes.fromhex("".join(cf_raw["default_configuration"].split()))
    except (AttributeError, ValueError) as error:
        raise ValueError("cruise_free.default_configuration is not hexadecimal") from error
    return CruiseFreeLayout(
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


def _parse_eeprom_layout(ee_raw: Mapping[str, Any], context: str) -> EepromPersistenceLayout:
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
        context,
    )
    try:
        default_ee_cfg = bytes.fromhex("".join(ee_raw["default_configuration"].split()))
    except (AttributeError, ValueError) as error:
        raise ValueError("eeprom_persistence.default_configuration is not hexadecimal") from error
    return EepromPersistenceLayout(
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
        telemetry_status_address=ee_raw.get("telemetry_status_address", 0xFFFF5E07),
    )


def _parse_feedback_layout(feedback_raw: Mapping[str, Any], context: str) -> FeedbackLayout:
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
        context,
    )
    return FeedbackLayout(**feedback_raw)


def _parse_code_regions(raw_regions: Iterable[Mapping[str, Any]]) -> tuple[CodeRegion, ...]:
    code_regions = []
    for item in raw_regions:
        _require_keys(item, ("key", "start", "end", "entry"), "code_region")
        code_regions.append(
            CodeRegion(
                key=item["key"],
                span=AddressRange(item["start"], item["end"], item["key"]),
                entry=item["entry"],
            )
        )
    return tuple(code_regions)


def _parse_assembly_units(raw_units: Iterable[Mapping[str, Any]]) -> tuple[AssemblyUnit, ...]:
    assembly_units = []
    for item in raw_units:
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
    return tuple(assembly_units)


def _parse_anchors(raw_anchors: Iterable[Mapping[str, Any]]) -> tuple[Anchor, ...]:
    anchors = []
    for item in raw_anchors:
        _require_keys(item, ("key", "address", "width", "value", "purpose"), "anchor")
        anchors.append(Anchor(**item))
    return tuple(anchors)


def _parse_hooks(raw_hooks: Iterable[Mapping[str, Any]]) -> tuple[Hook, ...]:
    hooks = []
    for item in raw_hooks:
        _require_keys(item, ("key", "address", "width", "stock", "replacement", "purpose"), "hook")
        hooks.append(Hook(**item))
    return tuple(hooks)


def _parse_families(raw_families: Iterable[Mapping[str, Any]]) -> tuple[Family, ...]:
    families = []
    for item in raw_families:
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
            raise ValueError(f"{item['key']}: unsupported storage_type {item['storage_type']!r}")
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
                stock_container_start=item.get("stock_container_start", canonical),
                stock_container_size=item.get("stock_container_size", byte_length),
                selected_offset=item.get("selected_offset", 0),
                shadow_start=item.get("shadow_start"),
                runtime_shadow_address=item.get("runtime_shadow_address"),
            )
        )
    return tuple(families)


def load_layout(path: str | Path = DEFAULT_MANIFEST) -> Layout:
    """Load a manifest without reading or modifying a ROM image."""
    path = Path(path)
    st = path.stat()
    return _load_layout_cached(path.resolve(), st.st_mtime_ns, st.st_size)


@cache
def _load_layout_cached(path: Path, _mtime_ns: int, _size: int) -> Layout:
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
    claimed_rom_extensions = []
    for index, item in enumerate(raw.get("claimed_rom_extension", ())):
        _require_keys(item, ("start", "end"), "claimed_rom_extension")
        claimed_rom_extensions.append(
            AddressRange(item["start"], item["end"], f"claimed_rom_extension[{index}]")
        )
    layout = Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        source_sha256=raw["source_sha256"],
        slot_count=raw["slot_count"],
        byte_order=raw["byte_order"],
        free_rom=AddressRange(raw["free_rom_start"], raw["free_rom_end"], "free_rom"),
        claimed_rom=AddressRange(raw["claimed_rom_start"], raw["claimed_rom_end"], "claimed_rom"),
        ram=_parse_ram_layout(raw["ram"], f"{path.name} [ram]"),
        feedback=_parse_feedback_layout(raw["feedback"], f"{path.name} [feedback]"),
        code_regions=_parse_code_regions(raw["code_region"]),
        assembly_units=_parse_assembly_units(raw["assembly_unit"]),
        anchors=_parse_anchors(raw["anchor"]),
        hooks=_parse_hooks(raw["hook"]),
        families=_parse_families(raw["family"]),
        claimed_rom_extensions=tuple(claimed_rom_extensions),
        cruise_free=(
            _parse_cruise_free_layout(raw["cruise_free"], f"{path.name} [cruise_free]")
            if "cruise_free" in raw
            else None
        ),
        eeprom_persistence=(
            _parse_eeprom_layout(raw["eeprom_persistence"], f"{path.name} [eeprom_persistence]")
            if "eeprom_persistence" in raw
            else None
        ),
    )
    validate_structure(layout)
    return layout


def validate_image(
    layout: Layout | None = None,
    image: romkit.Image | None = None,
) -> romkit.Image:
    """Validate the layout against the exact stock image and return the image."""
    return _validate_image_impl(layout, image, load_default_layout=load_layout)


def validate_compatible_image(
    layout: Layout | None = None,
    image: romkit.Image | None = None,
    stock_image: romkit.Image | None = None,
) -> romkit.Image:
    """Validate a calibrated target image against its stock baseline."""
    return _validate_compatible_image_impl(
        layout, image, stock_image, load_default_layout=load_layout
    )


def _validate_source_image(
    layout: Layout,
    image: romkit.Image | None,
    source_policy: str,
    stock_image: romkit.Image | None = None,
) -> romkit.Image:
    return _validate_source_image_impl(
        layout,
        image,
        source_policy,
        stock_image=stock_image,
        load_default_layout=load_layout,
    )


def materialize_calibration_copies(
    layout: Layout | None = None,
    image: romkit.Image | None = None,
    source_policy: str = "exact",
    stock_image: romkit.Image | None = None,
) -> bytes:
    """Return an in-memory image with identical slot copies and pointer tables."""
    return _materialize_calibration_copies_impl(
        layout,
        image,
        source_policy=source_policy,
        stock_image=stock_image,
        load_default_layout=load_layout,
    )


def main() -> None:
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
        "pending: " + ", ".join(sorted(layout.unassembled_region_keys))
        if layout.unassembled_region_keys
        else "complete"
    )
    print(
        f"assembly: {len(layout.assembly_units)} units, "
        f"{layout.assembled_instruction_count} instructions, "
        f"{layout.assembled_data_bytes} data bytes; {assembly_status}"
    )


def export_romviz(layout: Layout, label: str = "Map switching") -> rv.RomvizPatchExport:
    """Project this Map Switching layout into a read-only ``romviz`` export DTO."""
    code_regions, data_units = rv.export_code_and_data(layout)
    claimed = (
        rv.RomvizSpan(layout.claimed_rom.start, layout.claimed_rom.end, "primary"),
        *(
            rv.RomvizSpan(span.start, span.end, f"extension-{index}")
            for index, span in enumerate(layout.claimed_rom_extensions, 1)
        ),
    )
    flash_blocks: list[rv.RomvizFlashBlock] = [
        rv.RomvizFlashBlock(
            node_id_suffix="patch-data:feedback-phase-counts",
            label=f"{label} feedback timing",
            full_label=f"{label} feedback timing",
            start=layout.feedback.phase_counts_address,
            end=layout.feedback.phase_counts_address + 2,
            description="Cruise lamp feedback on/off frame counts.",
            is_container=False,
        )
    ]
    ram_blocks: list[rv.RomvizRamBlock] = [
        rv.RomvizRamBlock(
            key="selector",
            label="Selector state",
            start=layout.ram.selector.start,
            end=layout.ram.selector.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="fuel_cut_shadow",
            label="Fuel-cut shadow",
            start=layout.ram.fuel_cut_shadow.start,
            end=layout.ram.fuel_cut_shadow.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
        rv.RomvizRamBlock(
            key="throttle_shadow",
            label="Throttle-limit shadow",
            start=layout.ram.throttle_shadow.start,
            end=layout.ram.throttle_shadow.end,
            description=f"Dedicated runtime RAM allocation for {label}.",
        ),
    ]
    if layout.ram.extension is not None:
        ram_blocks.append(
            rv.RomvizRamBlock(
                key="extension",
                label="Runtime extension",
                start=layout.ram.extension.start,
                end=layout.ram.extension.end,
                description=f"Dedicated runtime RAM allocation for {label}.",
            )
        )
    for sub_key, sub_label, ram_label, sub_obj in (
        ("cruise_free", "Cruise-free configuration", "Cruise free RAM", layout.cruise_free),
        (
            "eeprom_persistence",
            "EEPROM persistence configuration",
            "Eeprom persistence RAM",
            layout.eeprom_persistence,
        ),
    ):
        if sub_obj is None:
            continue
        flash_blocks.append(
            rv.RomvizFlashBlock(
                node_id_suffix=f"patch-configuration:{sub_key}",
                label=f"{label}: {sub_label}",
                full_label=f"{label}: {sub_label}",
                start=sub_obj.config.start,
                end=sub_obj.config.end,
                description=f"Flash configuration block for {sub_label.lower()}.",
                is_container=True,
            )
        )
        ram_blocks.append(
            rv.RomvizRamBlock(
                key=sub_key,
                label=ram_label,
                start=sub_obj.ram.start,
                end=sub_obj.ram.end,
                description=f"Dedicated RAM workspace for {sub_key.replace('_', ' ')}.",
            )
        )
    site_hooks = (
        rv.RomvizSiteHook(
            key="feedback-config-record",
            label="CAN mailbox record",
            full_label=f"{label} CAN mailbox record",
            start=layout.feedback.config_record_address,
            end=layout.feedback.config_record_address + 4,
            description="Patched CAN mailbox configuration record.",
            meta={},
        ),
    )
    families = tuple(
        rv.RomvizMapFamily(
            key=fam.key,
            name=fam.name,
            group=fam.group,
            canonical_address=fam.canonical_address,
            width=fam.width,
            height=fam.height,
            storage_type=fam.storage_type,
            byte_length=fam.byte_length,
            pointer_table=fam.pointer_table,
            copies=tuple(fam.copies),
            adapter=fam.adapter,
            shadow_start=fam.shadow_start,
            runtime_shadow_address=fam.runtime_shadow_address,
        )
        for fam in layout.families
    )
    return rv.RomvizPatchExport(
        feature_key="map_switching",
        slot_count=layout.slot_count,
        claimed_ranges=claimed,
        code_regions=code_regions,
        data_units=data_units,
        flash_blocks=tuple(flash_blocks),
        ram_blocks=tuple(ram_blocks),
        site_hooks=site_hooks,
        families=families,
        hooks=rv.export_hooks(layout),
        diagnostics=(),
        free_rom=rv.RomvizSpan(layout.free_rom.start, layout.free_rom.end),
        anchors=rv.export_anchors(layout),
    )


if __name__ == "__main__":
    main()
