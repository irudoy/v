"""Address-profile and RomvizPatchExport object builders for romviz models."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from patches import registry, rom_address_profiles, runtime_targets
from tools.romviz import patch_layer
from tools.romviz.model_manifests import (
    ModelError,
    _display_path,
    _hex,
    _humanize,
    _meta,
    _object,
    _ObjectSpec,
    _PatchDetails,
    _PatchScope,
    _repo_path,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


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


def _emit_export_families(
    scope: _PatchScope,
    export: registry.RomvizPatchExport,
    *,
    projected: bool,
) -> None:
    for fam in export.families:
        width = fam.byte_length
        related = ({"label": "Canonical map", "address": fam.canonical_address},)
        for slot, copy_start in enumerate(fam.copies, 2):
            scope.add(
                "patch-map-copy",
                f"{fam.key}-map-{slot}",
                (copy_start, copy_start + width),
                f"{fam.name} - Map {slot}",
                _PatchDetails(
                    meta=_meta(
                        group=fam.group,
                        storage=fam.storage_type,
                        bytes=width,
                    ),
                    related=related,
                ),
            )
            if not projected:
                scope.objects.append(
                    _object(
                        _ObjectSpec(
                            object_id=f"custom-map:{scope.patch_id}:{fam.key}:map-{slot}",
                            layer="maps",
                            kind="custom-map",
                            start=copy_start,
                            end=copy_start + width,
                            label=f"{fam.name} - Map {slot}",
                            source=scope.source_name,
                            description=(
                                f"Custom map copy owned by the {scope.patch_label} composition."
                            ),
                            role=fam.group or scope.patch_label,
                            patch=scope.patch_id,
                            patch_status=scope.status,
                            tags=(
                                "map",
                                "custom",
                                scope.patch_id,
                                scope.status,
                                fam.group,
                            ),
                            meta=_meta(
                                dimensions=f"{fam.width}x{fam.height}",
                                storage=fam.storage_type,
                                bytes=width,
                            ),
                            related=related,
                        )
                    )
                )
        scope.add(
            "patch-pointer-table",
            fam.key,
            (fam.pointer_table, fam.pointer_table + export.slot_count * 4),
            f"{fam.name} pointer table",
            _PatchDetails(related=related),
        )


def _emit_export_hooks_anchors_dids(
    scope: _PatchScope,
    export: registry.RomvizPatchExport,
    rom_size: int,
) -> None:
    patch_label = scope.patch_label
    for hook in export.hooks:
        related: list[dict[str, Any]] = []
        if hook.replacement is not None and hook.replacement < rom_size:
            related.append({"label": "Replacement target", "address": hook.replacement})
        if hook.stock is not None and hook.stock < rom_size:
            related.append({"label": "Stock target/value", "address": hook.stock})
        scope.add(
            "patch-hook",
            hook.key,
            (hook.address, hook.address + hook.width),
            f"{patch_label}: {_humanize(hook.key)}",
            _PatchDetails(
                description=hook.purpose,
                meta=_meta(
                    width_bytes=hook.width,
                    stock=_hex(hook.stock) if hook.stock is not None else "",
                    replacement=_hex(hook.replacement) if hook.replacement is not None else "",
                ),
                related=related,
            ),
        )
    for anchor in export.anchors:
        scope.add(
            "patch-anchor",
            anchor.key,
            (anchor.address, anchor.address + anchor.width),
            f"{patch_label}: {_humanize(anchor.key)}",
            _PatchDetails(description=anchor.purpose),
        )
    for diag in export.diagnostics:
        scope.add(
            "patch-diagnostic-pointer",
            f"did-{diag.did:04x}",
            (diag.pointer_address, diag.pointer_address + 4),
            f"{patch_label}: DID 0x{diag.did:04X} {diag.name}",
            _PatchDetails(meta=_meta(target=_hex(diag.target, 8), value_width=diag.width)),
        )


def _emit_export_envelopes(
    scope: _PatchScope,
    export: registry.RomvizPatchExport,
    *,
    projected: bool,
) -> None:
    patch_label = scope.patch_label
    for span in export.claimed_ranges:
        if not span.key:
            continue
        if projected:
            if span.key.startswith("extension-"):
                scope.add(
                    "patch-claim",
                    span.key,
                    (span.start, span.end),
                    f"{patch_label} claimed ROM extension",
                )
        else:
            scope.add("patch-claim", span.key, (span.start, span.end), f"{patch_label} claimed ROM")
    if projected:
        return
    if export.free_rom is not None:
        scope.add(
            "erased-envelope",
            "free-rom",
            (export.free_rom.start, export.free_rom.end),
            f"{patch_label} verified erased envelope",
        )
    if export.reserved_rom is not None:
        scope.add(
            "patch-reserve",
            "reserved-rom",
            (export.reserved_rom.start, export.reserved_rom.end),
            f"{patch_label} future ROM reserve",
        )


def _emit_romviz_export_objects(
    scope: _PatchScope,
    export: registry.RomvizPatchExport,
    rom_size: int,
    *,
    projected: bool = False,
) -> None:
    """Emit Address Map objects for one registered feature from ``RomvizPatchExport``."""
    patch_label = scope.patch_label
    _emit_export_envelopes(scope, export, projected=projected)
    for region in export.code_regions:
        scope.add(
            "patch-code",
            region.key,
            (region.start, region.end),
            f"{patch_label}: {_humanize(region.key)}",
            _PatchDetails(
                meta=_meta(
                    entry=_hex(region.entry),
                    assembly=region.assembly,
                    instructions=region.instructions,
                    data_bytes=region.data_bytes,
                ),
            ),
        )
    for unit in export.data_units:
        scope.add(
            "patch-data",
            f"assembly-{unit.key}",
            (unit.start, unit.end),
            f"{patch_label}: {_humanize(unit.key)}",
            _PatchDetails(meta=_meta(assembly=unit.assembly, data_bytes=unit.data_bytes)),
        )
    for block in export.flash_blocks:
        kind, key = block.node_id_suffix.split(":", 1)
        scope.add(kind, key, (block.start, block.end), block.full_label)
    for site in export.site_hooks:
        details = _PatchDetails(meta=_meta(**site.meta)) if site.meta else None
        scope.add("patch-site", site.key, (site.start, site.end), site.full_label, details)
    _emit_export_families(scope, export, projected=projected)
    if not projected:
        _emit_export_hooks_anchors_dids(scope, export, rom_size)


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
        rom_key = profile.rom.upper()
        for desc in registry.FEATURES:
            if not desc.kb_profile or rom_key in desc.manifest_roms:
                continue
            layout = target.layout_for(desc.key)
            if layout is None:
                continue
            feature_scope = _PatchScope(
                patch_id=desc.slug,
                patch_label=desc.label,
                status=status,
                source_name=source_name,
                path=path,
                rom_size=rom_size,
                objects=objects,
                error_prefix=desc.slug,
            )
            _emit_romviz_export_objects(
                feature_scope, desc.export_romviz(layout), rom_size, projected=True
            )
    return objects
