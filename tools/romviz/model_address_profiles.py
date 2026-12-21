"""Address-profile patch object builder for romviz models."""

from __future__ import annotations

from patches import rom_address_profiles
from patches import runtime_targets
from tools.romviz import patch_layer
from tools.romviz.model_manifests import (
    ModelError,
    _display_path,
    _hex,
    _humanize,
    _meta,
    _object,
    _repo_path,
)


def _address_profile_objects(spec, rom_size):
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
    objects = []

    def add(kind, key, start, end, label, *, description="", meta=(), related=()):
        if not (0 <= start < end <= rom_size):
            raise ModelError(f"{path}: {kind}.{key} is outside ROM")
        objects.append(
            _object(
                object_id=f"patch:{patch_id}:{kind}:{key}",
                layer="patches",
                kind=kind,
                start=start,
                end=end,
                label=label,
                source=source_name,
                description=description,
                role=patch_label,
                patch=patch_id,
                patch_status=status,
                tags=("patch", patch_id, status, kind),
                meta=meta,
                related=related,
            )
        )

    add(
        "erased-envelope",
        "free-rom",
        profile.free_rom.start,
        profile.free_rom.end,
        f"{patch_label} verified erased envelope",
        description=dict(profile.evidence).get("free_rom", ""),
    )
    add(
        "patch-claim",
        "injected-rom",
        profile.injected_rom.start,
        profile.injected_rom.end,
        f"{patch_label} {'composed' if composed else 'candidate'} allocation",
        description=(
            "Exact target allocation emitted by the current production builder."
            if composed
            else "Exact target allocation registered for future unified composition; "
            "the current production builder does not emit this target."
        ),
    )
    for group, hooks in (
        ("map", profile.map_hooks),
        ("rolling", profile.rolling_hooks),
        ("can", profile.can_hooks),
    ):
        for hook in hooks:
            related = []
            if hook.stock < rom_size:
                related.append({"label": "Stock target/value", "address": hook.stock})
            if hook.replacement < rom_size:
                related.append({"label": "Replacement target", "address": hook.replacement})
            add(
                "patch-hook",
                f"{group}-{hook.key}",
                hook.address,
                hook.address + 4,
                f"{patch_label}: {_humanize(hook.key)}",
                meta=_meta(
                    stock=_hex(hook.stock, 8),
                    base=_hex(hook.base, 8),
                    replacement=_hex(hook.replacement, 8),
                ),
                related=related,
            )
    for binding in profile.rolling_diagnostics:
        add(
            "patch-diagnostic-pointer",
            f"did-{binding.did:04x}",
            binding.pointer_address,
            binding.pointer_address + 4,
            f"{patch_label}: DID 0x{binding.did:04X} {_humanize(binding.key)}",
            meta=_meta(
                target=_hex(binding.target, 8),
                value_width=binding.width,
            ),
        )

    if (
        profile.rom in runtime_targets.RELOCATED_ROMS
        and path.resolve() == rom_address_profiles.DEFAULT_REGISTRY.resolve()
    ):
        target = patch_layer.projected_relocated_target(profile.rom)

        def add_sub(
            sub_patch_id,
            sub_patch_label,
            kind,
            key,
            start,
            end,
            label,
            *,
            description="",
            meta=(),
            related=(),
        ):
            if not (0 <= start < end <= rom_size):
                raise ModelError(f"{path}: {sub_patch_id}:{kind}.{key} is outside ROM")
            objects.append(
                _object(
                    object_id=f"patch:{sub_patch_id}:{kind}:{key}",
                    layer="patches",
                    kind=kind,
                    start=start,
                    end=end,
                    label=label,
                    source=source_name,
                    description=description,
                    role=sub_patch_label,
                    patch=sub_patch_id,
                    patch_status=status,
                    tags=("patch", sub_patch_id, status, kind),
                    meta=meta,
                    related=related,
                )
            )

        map_layout = target.map_layout
        for index, span in enumerate(map_layout.claimed_rom_extensions, 1):
            add_sub(
                "map-switching",
                "Map switching",
                "patch-claim",
                f"extension-{index}",
                span.start,
                span.end,
                "Map switching claimed ROM extension",
            )
        ms_unit_by_region = {
            region_key: unit
            for unit in map_layout.assembly_units
            for region_key in unit.code_regions
        }
        for region in map_layout.code_regions:
            unit = ms_unit_by_region.get(region.key)
            add_sub(
                "map-switching",
                "Map switching",
                "patch-code",
                region.key,
                region.span.start,
                region.span.end,
                f"Map switching: {_humanize(region.key)}",
                meta=_meta(
                    entry=_hex(region.entry),
                    assembly=unit.source if unit else "",
                    instructions=unit.instruction_count if unit else "",
                    data_bytes=unit.data_bytes if unit else "",
                ),
            )
        for unit in map_layout.assembly_units:
            if unit.code_regions:
                continue
            add_sub(
                "map-switching",
                "Map switching",
                "patch-data",
                f"assembly-{unit.key}",
                unit.span.start,
                unit.span.end,
                f"Map switching: {_humanize(unit.key)}",
                meta=_meta(assembly=unit.source, data_bytes=unit.data_bytes),
            )
        for sub_key, sub_label, sub_obj in (
            ("cruise_free", "Cruise-free configuration", map_layout.cruise_free),
            (
                "eeprom_persistence",
                "EEPROM persistence configuration",
                map_layout.eeprom_persistence,
            ),
        ):
            if sub_obj is None:
                continue
            add_sub(
                "map-switching",
                "Map switching",
                "patch-configuration",
                sub_key,
                sub_obj.config.start,
                sub_obj.config.end,
                f"Map switching: {sub_label}",
            )
        fb = map_layout.feedback
        add_sub(
            "map-switching",
            "Map switching",
            "patch-data",
            "feedback-phase-counts",
            fb.phase_counts_address,
            fb.phase_counts_address + 2,
            "Map switching feedback timing",
        )
        add_sub(
            "map-switching",
            "Map switching",
            "patch-site",
            "feedback-config-record",
            fb.config_record_address,
            fb.config_record_address + 4,
            "Map switching CAN mailbox record",
        )
        slot_count = map_layout.slot_count
        for fam in map_layout.families:
            width = fam.byte_length
            related = ({"label": "Canonical map", "address": fam.canonical_address},)
            add_sub(
                "map-switching",
                "Map switching",
                "patch-pointer-table",
                fam.key,
                fam.pointer_table,
                fam.pointer_table + slot_count * 4,
                f"{fam.name} pointer table",
                related=related,
            )
            for slot, copy_start in enumerate(fam.copies, 2):
                add_sub(
                    "map-switching",
                    "Map switching",
                    "patch-map-copy",
                    f"{fam.key}-map-{slot}",
                    copy_start,
                    copy_start + width,
                    f"{fam.name} - Map {slot}",
                    meta=_meta(group=fam.group, storage=fam.storage_type, bytes=width),
                    related=related,
                )

        telemetry_layout = target.telemetry_layout
        if telemetry_layout is not None:
            can_unit_by_region = {
                region_key: unit
                for unit in telemetry_layout.assembly_units
                for region_key in unit.code_regions
            }
            for region in telemetry_layout.code_regions:
                unit = can_unit_by_region.get(region.key)
                add_sub(
                    "can-telemetry",
                    "CAN telemetry",
                    "patch-code",
                    region.key,
                    region.span.start,
                    region.span.end,
                    f"CAN telemetry: {_humanize(region.key)}",
                    meta=_meta(
                        entry=_hex(region.entry),
                        assembly=unit.source if unit else "",
                        instructions=unit.instruction_count if unit else "",
                        data_bytes=unit.data_bytes if unit else "",
                    ),
                )
            for unit in telemetry_layout.assembly_units:
                if unit.code_regions:
                    continue
                add_sub(
                    "can-telemetry",
                    "CAN telemetry",
                    "patch-data",
                    f"assembly-{unit.key}",
                    unit.span.start,
                    unit.span.end,
                    f"CAN telemetry: {_humanize(unit.key)}",
                    meta=_meta(assembly=unit.source, data_bytes=unit.data_bytes),
                )
            add_sub(
                "can-telemetry",
                "CAN telemetry",
                "patch-configuration",
                "configuration",
                telemetry_layout.configuration.start,
                telemetry_layout.configuration.end,
                "CAN telemetry configuration",
            )
            add_sub(
                "can-telemetry",
                "CAN telemetry",
                "patch-site",
                "mailbox-record",
                telemetry_layout.mailbox_record_address,
                telemetry_layout.mailbox_record_address + 4,
                "CAN telemetry mailbox record",
                meta=_meta(stock=_hex(telemetry_layout.mailbox_record_stock)),
            )
    return objects
