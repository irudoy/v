"""Project and validate production runtime layouts for registered ROMs.

The canonical SH-2E sources and layouts remain in JK08A coordinates. Exact
8MFK address profiles provide every nonuniform stock binding, while this module
applies the audited uniform injected-ROM and injected-RAM relocations. The
JK08A values of the key tables of the feature targets, the hook keys of each
target, and the MAIN switch bit of the ASCD flag byte, the active cut bit of
the RPM fuel-cut state, and the high-detonation bit of the knock surface state
of each layout come from the generated numeric runtime bindings. Target
machine-code payloads are tracked separately and are accepted only when their
digests match both the projected layout and independently assembled sources.
"""

from __future__ import annotations

import argparse
import sys
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom as romkit  # noqa: E402
from romcore import rom_checksums, rom_homology  # noqa: E402

from patches import (  # noqa: E402
    can_telemetry,
    launch_control,
    live_tuning,
    map_switching,
    registry,
    rom_address_profiles,
    rotational_idle,
    runtime_bindings,
)
from patches._runtime_targets_project_map import _project_map  # noqa: E402
from patches._runtime_targets_render import (  # noqa: E402
    _address_mapping,
    can_dynamic_window_overrides,
    render_target_text,
    resolve_patch_source,
)
from patches._runtime_targets_types import (  # noqa: E402
    ASCD_STATE,
    BANK_PAGE_BYTES,
    BIT_MOVE_REACH,
    CAN_DYNAMIC_WINDOW_START,
    CANONICAL_ASCD_MAIN_MASK,
    DEFAULT_PAYLOADS,
    EXACT_FAMILY,
    EXACT_ROMS,
    FIXED_PAGE_LOOP_END,
    IGNITION_STATE_ADAPTER_SOURCE,
    IGNITION_STATE_FAMILY_NAMES,
    IGNITION_STATE_TEMPLATE_LAYOUT,
    IGNITION_STATE_TEMPLATE_LOOKUP,
    INTAKE_CVTC_TARGET_NAME,
    NUMBER_RE,
    RELOCATED_8MFK_FAMILY,
    RELOCATED_8MFK_ROMS,
    RELOCATED_ROMS,
    SH7058_JK78C_FAMILY,
    SH7058_JK78C_ROMS,
    SH7059_1EK7A_FAMILY,
    SH7059_1EK7A_ROMS,
    SH7059_1ME3B_FAMILY,
    SH7059_1ME3B_ROMS,
    SH7059_1ND_FAMILY,
    SH7059_1ND_ROMS,
    SH7059_CAN_DYNAMIC_WINDOW_START,
    SUPPORTED_ROMS,
    VQ37_MAP_VARIANTS,
    VQ37_RUNTIME_ROMS,
    ZERO_SHA256,
    BitMove,
    PayloadLocks,
    RuntimeTarget,
    RuntimeTargetError,
    _sha256,
    ascd_main_mask,
    bit_moves,
    canonical_symbols,
    field_bits,
    ignition_state_template,
    load_payload_locks,
    map_hook_keys,
)
from patches._runtime_targets_validate import (  # noqa: E402
    _aligned_literal_sites,
    _project_can,
    _validate_ignition_state_pool,
    _validate_projected_bindings,
    _validate_state_dispatch_coordinator,
    _validate_vq37_ignition_halves,
)
from patches.can_telemetry import can_telemetry_assembly  # noqa: E402
from patches.map_switching import map_switching_assembly  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "ASCD_STATE",
    "BANK_PAGE_BYTES",
    "BIT_MOVE_REACH",
    "CANONICAL_ASCD_MAIN_MASK",
    "CAN_DYNAMIC_WINDOW_START",
    "DEFAULT_PAYLOADS",
    "EXACT_FAMILY",
    "EXACT_ROMS",
    "FIXED_PAGE_LOOP_END",
    "IGNITION_STATE_ADAPTER_SOURCE",
    "IGNITION_STATE_FAMILY_NAMES",
    "IGNITION_STATE_TEMPLATE_LAYOUT",
    "IGNITION_STATE_TEMPLATE_LOOKUP",
    "INTAKE_CVTC_TARGET_NAME",
    "NUMBER_RE",
    "RELOCATED_8MFK_FAMILY",
    "RELOCATED_8MFK_ROMS",
    "RELOCATED_ROMS",
    "ROOT",
    "SH7058_JK78C_FAMILY",
    "SH7058_JK78C_ROMS",
    "SH7059_1EK7A_FAMILY",
    "SH7059_1EK7A_ROMS",
    "SH7059_1ME3B_FAMILY",
    "SH7059_1ME3B_ROMS",
    "SH7059_1ND_FAMILY",
    "SH7059_1ND_ROMS",
    "SH7059_CAN_DYNAMIC_WINDOW_START",
    "SUPPORTED_ROMS",
    "VQ37_MAP_VARIANTS",
    "VQ37_RUNTIME_ROMS",
    "ZERO_SHA256",
    "BitMove",
    "PayloadLocks",
    "RuntimeTarget",
    "RuntimeTargetError",
    "_aligned_literal_sites",
    "_validate_ignition_state_pool",
    "_validate_state_dispatch_coordinator",
    "_validate_vq37_ignition_halves",
    "ascd_main_mask",
    "bit_moves",
    "can_dynamic_window_overrides",
    "canonical_symbols",
    "field_bits",
    "ignition_state_template",
    "load_payload_locks",
    "load_runtime_target",
    "main",
    "map_hook_keys",
    "project_relocated_target",
    "render_target_text",
    "resolve_patch_source",
    "runtime_bindings",
    "validate_all_relocated_targets",
    "validate_relocated_target",
]


def project_relocated_target(rom: str, locks: PayloadLocks | None = None) -> RuntimeTarget:
    rom = str(rom).upper()
    if rom not in RELOCATED_ROMS:
        raise RuntimeTargetError(f"no relocated runtime target for {rom}")
    profile = rom_address_profiles.profile_for_rom(rom)
    images = rom_homology.load_images()
    stock = images[rom]
    rom_address_profiles.validate_stock_profile(profile, stock.data)
    stock_sha256 = _sha256(stock.data)
    if locks is not None and locks.stock_sha256 != stock_sha256:
        raise RuntimeTargetError(f"{rom}: payload lock stock SHA-256 differs")
    _address_mapping(profile)
    map_payloads = None if locks is None else locks.map_payloads
    telemetry_payloads = None if locks is None else locks.telemetry_payloads
    map_layout = _project_map(profile, stock_sha256, map_payloads)
    # A relocated target carries no Launch Control stage, and telemetry
    # composes on the map stage only when capabilities.can_telemetry is True.
    if registry.feature("can_telemetry").supports_rom(rom, profile=profile):
        telemetry_layout = _project_can(
            profile,
            stock_sha256,
            payloads=telemetry_payloads,
            rolling_stage_sha256=ZERO_SHA256 if locks is None else locks.map_stage_sha256,
            telemetry_stage_sha256=ZERO_SHA256 if locks is None else locks.telemetry_stage_sha256,
        )
    else:
        telemetry_layout = None
        telemetry_payloads = {}
    lt_feature = registry.feature("live_tuning")
    lt_layout: live_tuning.Layout | None = None
    lt_payloads: dict[str, bytes] | None = None
    if lt_feature.supports_rom(rom, profile=profile):
        loaded_lt = lt_feature.load_layout(rom)
        if not isinstance(loaded_lt, live_tuning.Layout):
            raise RuntimeTargetError(f"{rom}: unexpected live_tuning layout type")
        lt_layout = loaded_lt
        lt_payloads = lt_feature.load_payloads(lt_layout)
    return RuntimeTarget(
        rom=rom,
        family=profile.family,
        stock_image=romkit.Image(rom, str(stock.path), stock.data),
        checksum_layout=rom_checksums.layout_for_rom(rom, for_build=True),
        map_layout=map_layout,
        launch_control_layout=None,
        telemetry_layout=telemetry_layout,
        map_payloads={} if map_payloads is None else map_payloads,
        launch_control_payloads={},
        telemetry_payloads={} if telemetry_payloads is None else telemetry_payloads,
        live_tuning_layout=lt_layout,
        live_tuning_payloads=lt_payloads,
    )


@cache
def load_runtime_target(rom: str, payload_path: Path | str = DEFAULT_PAYLOADS) -> RuntimeTarget:
    rom = str(rom).upper()
    if rom in EXACT_ROMS:
        images = rom_homology.load_images()
        layouts = {desc.key: desc.load_layout(rom) for desc in registry.FEATURES}
        payloads = {desc.key: desc.load_payloads(layouts[desc.key]) for desc in registry.FEATURES}
        map_layout = layouts["map_switching"]
        lc_layout = layouts["launch_control"]
        ct_layout = layouts["can_telemetry"]
        ri_layout = layouts["rotational_idle"]
        lt_layout = layouts["live_tuning"]
        if (
            not isinstance(map_layout, map_switching.Layout)
            or not isinstance(lc_layout, launch_control.Layout)
            or not isinstance(ct_layout, can_telemetry.Layout)
            or not isinstance(ri_layout, rotational_idle.Layout)
            or not isinstance(lt_layout, live_tuning.Layout)
        ):
            raise RuntimeTargetError(f"{rom}: unexpected layout type returned by feature registry")
        stock = images[rom]
        return RuntimeTarget(
            rom=rom,
            family=EXACT_FAMILY,
            stock_image=romkit.Image(rom, str(stock.path), stock.data),
            checksum_layout=rom_checksums.layout_for_rom(rom),
            map_layout=map_layout,
            launch_control_layout=lc_layout,
            telemetry_layout=ct_layout,
            map_payloads=payloads["map_switching"],
            launch_control_payloads=payloads["launch_control"],
            telemetry_payloads=payloads["can_telemetry"],
            rotational_idle_layout=ri_layout,
            rotational_idle_payloads=payloads["rotational_idle"],
            live_tuning_layout=lt_layout,
            live_tuning_payloads=payloads["live_tuning"],
        )
    if rom in RELOCATED_ROMS:
        locks = load_payload_locks(Path(payload_path))[rom]
        return project_relocated_target(rom, locks)
    raise RuntimeTargetError(
        f"unsupported runtime target {rom!r}; supported ROMs: {', '.join(SUPPORTED_ROMS)}"
    )


def validate_relocated_target(target: RuntimeTarget, locks: PayloadLocks) -> RuntimeTarget:
    """Validate one projected target through all three raw compositions."""
    _validate_projected_bindings(target)
    map_feat = registry.feature("map_switching")
    lc_feat = registry.feature("launch_control")
    can_feat = registry.feature("can_telemetry")
    for feat in (map_feat, lc_feat, can_feat):
        layout = target.layout_for(feat.key)
        if layout is not None:
            feat.validate_structure(layout)
    map_parsed = map_feat.validate_assembly(target.map_layout)
    if target.launch_control_layout is not None:
        lc_feat.validate_assembly(target.launch_control_layout)
    telemetry_parsed = (
        can_feat.validate_assembly(target.telemetry_layout)
        if target.telemetry_layout is not None
        else None
    )
    map_switching_assembly.validate_instruction_semantics(
        target.map_layout, map_parsed, target.map_payloads
    )
    if target.telemetry_layout is not None and telemetry_parsed is not None:
        can_telemetry_assembly.validate_instruction_semantics(
            target.telemetry_layout,
            telemetry_parsed,
            target.telemetry_payloads,
        )
    map_result = map_feat.compose(
        layout=target.map_layout,
        image=target.stock_image,
        blobs=target.map_payloads,
    )
    launch_result = (
        lc_feat.compose(
            layout=target.launch_control_layout,
            base=map_result.data,
            blobs=target.launch_control_payloads,
        )
        if target.launch_control_layout is not None
        else None
    )
    telemetry_base = launch_result.data if launch_result is not None else map_result.data
    telemetry_base_sha256 = launch_result.sha256 if launch_result is not None else map_result.sha256
    telemetry_result = (
        can_feat.compose(
            layout=target.telemetry_layout,
            base=telemetry_base,
            blobs=target.telemetry_payloads,
        )
        if target.telemetry_layout is not None
        else None
    )
    actual = (
        map_result.sha256,
        telemetry_base_sha256,
        telemetry_result.sha256 if telemetry_result is not None else telemetry_base_sha256,
    )
    expected = (
        locks.map_stage_sha256,
        locks.rolling_stage_sha256,
        locks.telemetry_stage_sha256,
    )
    if actual != expected:
        raise RuntimeTargetError(
            f"{target.rom}: composition locks differ; actual={actual} expected={expected}"
        )
    return target


def validate_all_relocated_targets(
    path: Path | str = DEFAULT_PAYLOADS,
) -> dict[str, RuntimeTarget]:
    """Validate all registered relocated target layouts and payloads."""
    locks = load_payload_locks(Path(path))
    profiles = rom_address_profiles.validate_all_stock_profiles()
    if set(profiles) != set(RELOCATED_ROMS):
        raise RuntimeTargetError("relocated address-profile set differs")
    return {
        rom: validate_relocated_target(project_relocated_target(rom, locks[rom]), locks[rom])
        for rom in RELOCATED_ROMS
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--payloads", type=Path, default=DEFAULT_PAYLOADS)
    args = parser.parse_args(argv)
    if not args.check:
        parser.error("--check is required")
    try:
        targets = validate_all_relocated_targets(args.payloads)
    except (OSError, ValueError, RuntimeTargetError) as error:
        print(f"status=FAIL reason={error}", file=sys.stderr)
        return 1
    instructions = sum(
        target.map_layout.assembled_instruction_count
        + (
            0
            if target.launch_control_layout is None
            else target.launch_control_layout.assembled_instruction_count
        )
        + (
            0
            if target.telemetry_layout is None
            else target.telemetry_layout.assembled_instruction_count
        )
        for target in targets.values()
    )
    print(
        f"status=PASS targets={len(targets)} "
        f"map_families={sum(len(x.map_layout.families) for x in targets.values())} "
        f"instructions={instructions}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
