"""Address-profile patch object builder for romviz models."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from patches import rom_address_profiles, runtime_targets
from tools.romviz import patch_layer
from tools.romviz.model_manifests import (
    ModelError,
    _display_path,
    _hex,
    _humanize,
    _meta,
    _PatchDetails,
    _PatchScope,
    _repo_path,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from patches.can_telemetry import can_telemetry_layout
    from patches.map_switching import map_switching_layout


def _add_profile_hooks_and_dids(
    scope: _PatchScope, profile: rom_address_profiles.AddressProfile, rom_size: int
) -> None:
    patch_label = scope.patch_label
    for group, hooks in (
        ("map", profile.map_hooks),
        ("rolling", profile.rolling_hooks),
        ("can", profile.can_hooks),
    ):
        for hook in hooks:
            related: list[dict[str, Any]] = []
            if hook.stock < rom_size:
                related.append({"label": "Stock target/value", "address": hook.stock})
            if hook.replacement < rom_size:
                related.append({"label": "Replacement target", "address": hook.replacement})
            scope.add(
                "patch-hook",
                f"{group}-{hook.key}",
                (hook.address, hook.address + 4),
                f"{patch_label}: {_humanize(hook.key)}",
                _PatchDetails(
                    meta=_meta(
                        stock=_hex(hook.stock, 8),
                        base=_hex(hook.base, 8),
                        replacement=_hex(hook.replacement, 8),
                    ),
                    related=related,
                ),
            )
    for binding in profile.rolling_diagnostics:
        scope.add(
            "patch-diagnostic-pointer",
            f"did-{binding.did:04x}",
            (binding.pointer_address, binding.pointer_address + 4),
            f"{patch_label}: DID 0x{binding.did:04X} {_humanize(binding.key)}",
            _PatchDetails(
                meta=_meta(
                    target=_hex(binding.target, 8),
                    value_width=binding.width,
                ),
            ),
        )


def _add_relocated_assembly_objects(
    scope: _PatchScope,
    layout: map_switching_layout.Layout | can_telemetry_layout.Layout,
) -> None:
    label = scope.patch_label
    unit_by_region = {
        region_key: unit for unit in layout.assembly_units for region_key in unit.code_regions
    }
    for region in layout.code_regions:
        unit = unit_by_region.get(region.key)
        scope.add(
            "patch-code",
            region.key,
            (region.span.start, region.span.end),
            f"{label}: {_humanize(region.key)}",
            _PatchDetails(
                meta=_meta(
                    entry=_hex(region.entry),
                    assembly=unit.source if unit is not None else "",
                    instructions=unit.instruction_count if unit is not None else "",
                    data_bytes=unit.data_bytes if unit is not None else "",
                ),
            ),
        )
    for unit in layout.assembly_units:
        if unit.code_regions:
            continue
        scope.add(
            "patch-data",
            f"assembly-{unit.key}",
            (unit.span.start, unit.span.end),
            f"{label}: {_humanize(unit.key)}",
            _PatchDetails(meta=_meta(assembly=unit.source, data_bytes=unit.data_bytes)),
        )


def _add_relocated_map_objects(scope: _PatchScope, map_layout: map_switching_layout.Layout) -> None:
    for index, span in enumerate(map_layout.claimed_rom_extensions, 1):
        scope.add(
            "patch-claim",
            f"extension-{index}",
            (span.start, span.end),
            "Map switching claimed ROM extension",
        )
    _add_relocated_assembly_objects(scope, map_layout)
    for sub_key, sub_label, sub_obj in (
        ("cruise_free", "Cruise-free configuration", map_layout.cruise_free),
        ("eeprom_persistence", "EEPROM persistence configuration", map_layout.eeprom_persistence),
    ):
        if sub_obj is None:
            continue
        scope.add(
            "patch-configuration",
            sub_key,
            (sub_obj.config.start, sub_obj.config.end),
            f"Map switching: {sub_label}",
        )
    fb = map_layout.feedback
    scope.add(
        "patch-data",
        "feedback-phase-counts",
        (fb.phase_counts_address, fb.phase_counts_address + 2),
        "Map switching feedback timing",
    )
    scope.add(
        "patch-site",
        "feedback-config-record",
        (fb.config_record_address, fb.config_record_address + 4),
        "Map switching CAN mailbox record",
    )
    slot_count = map_layout.slot_count
    for fam in map_layout.families:
        width = fam.byte_length
        related = ({"label": "Canonical map", "address": fam.canonical_address},)
        scope.add(
            "patch-pointer-table",
            fam.key,
            (fam.pointer_table, fam.pointer_table + slot_count * 4),
            f"{fam.name} pointer table",
            _PatchDetails(related=related),
        )
        for slot, copy_start in enumerate(fam.copies, 2):
            scope.add(
                "patch-map-copy",
                f"{fam.key}-map-{slot}",
                (copy_start, copy_start + width),
                f"{fam.name} - Map {slot}",
                _PatchDetails(
                    meta=_meta(group=fam.group, storage=fam.storage_type, bytes=width),
                    related=related,
                ),
            )


def _add_relocated_telemetry_objects(
    scope: _PatchScope,
    telemetry_layout: can_telemetry_layout.Layout,
) -> None:
    _add_relocated_assembly_objects(scope, telemetry_layout)
    scope.add(
        "patch-configuration",
        "configuration",
        (telemetry_layout.configuration.start, telemetry_layout.configuration.end),
        "CAN telemetry configuration",
    )
    scope.add(
        "patch-site",
        "mailbox-record",
        (telemetry_layout.mailbox_record_address, telemetry_layout.mailbox_record_address + 4),
        "CAN telemetry mailbox record",
        _PatchDetails(meta=_meta(stock=_hex(telemetry_layout.mailbox_record_stock))),
    )


def _address_profile_objects(spec: Mapping[str, Any], rom_size: int) -> list[dict[str, Any]]:
    path = _repo_path(spec.get("path", rom_address_profiles.DEFAULT_REGISTRY))
    try:
        profile = rom_address_profiles.profile_for_rom(spec["target_rom"], path)
    except rom_address_profiles.AddressProfileError as error:
        raise ModelError(str(error)) from error
    if profile.rom_size != rom_size:
        raise ModelError(
            f"{path}: address profile for {profile.rom} has size "
            f"{profile.rom_size:#x}, expected {rom_size:#x}"
        )
    patch_id = spec["id"]
    patch_label = spec["label"]
    status = spec["status"]
    composed = status == "composed"
    source_name = f"{_display_path(path)} [profile.{profile.rom}]"
    objects: list[dict[str, Any]] = []
    scope = _PatchScope(
        patch_id=patch_id,
        patch_label=patch_label,
        status=status,
        source_name=source_name,
        path=path,
        rom_size=rom_size,
        objects=objects,
    )

    scope.add(
        "erased-envelope",
        "free-rom",
        (profile.free_rom.start, profile.free_rom.end),
        f"{patch_label} verified erased envelope",
        _PatchDetails(description=dict(profile.evidence).get("free_rom", "")),
    )
    scope.add(
        "patch-claim",
        "injected-rom",
        (profile.injected_rom.start, profile.injected_rom.end),
        f"{patch_label} {'composed' if composed else 'candidate'} allocation",
        _PatchDetails(
            description=(
                "Exact target allocation emitted by the current production builder."
                if composed
                else "Exact target allocation registered for future unified composition; "
                "the current production builder does not emit this target."
            ),
        ),
    )
    _add_profile_hooks_and_dids(scope, profile, rom_size)

    if (
        profile.rom in runtime_targets.RELOCATED_ROMS
        and path.resolve() == rom_address_profiles.DEFAULT_REGISTRY.resolve()
    ):
        target = patch_layer.projected_relocated_target(profile.rom)
        map_scope = _PatchScope(
            patch_id="map-switching",
            patch_label="Map switching",
            status=status,
            source_name=source_name,
            path=path,
            rom_size=rom_size,
            objects=objects,
            error_prefix="map-switching",
        )
        _add_relocated_map_objects(map_scope, target.map_layout)
        if target.telemetry_layout is not None:
            telemetry_scope = _PatchScope(
                patch_id="can-telemetry",
                patch_label="CAN telemetry",
                status=status,
                source_name=source_name,
                path=path,
                rom_size=rom_size,
                objects=objects,
                error_prefix="can-telemetry",
            )
            _add_relocated_telemetry_objects(telemetry_scope, target.telemetry_layout)
    return objects
