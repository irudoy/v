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

from patches import rom_address_profiles, runtime_bindings  # noqa: E402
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
from patches.can_telemetry import (  # noqa: E402
    can_telemetry_assembly,
    can_telemetry_compose,
    can_telemetry_layout,
)
from patches.launch_control import (  # noqa: E402
    launch_control_assembly,
    launch_control_compose,
    launch_control_layout,
)
from patches.live_tuning import live_tuning_assembly, live_tuning_layout  # noqa: E402
from patches.map_switching import (  # noqa: E402
    apply_map_switching,
    map_switching_assembly,
    map_switching_compose,
    map_switching_layout,
)
from patches.rotational_idle import rotational_idle_assembly, rotational_idle_layout  # noqa: E402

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
    # A relocated target carries no Rolling Launch stage, and telemetry
    # composes on the map stage only when capabilities.can_telemetry is True.
    if profile.capabilities.can_telemetry:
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
    if rom == "1ME3B":
        lt_layout = live_tuning_layout.load_layout("1ME3B")
        lt_payloads = live_tuning_assembly.load_payloads(lt_layout)
    else:
        lt_layout = None
        lt_payloads = None
    return RuntimeTarget(
        rom=rom,
        family=profile.family,
        stock_image=romkit.Image(rom, str(stock.path), stock.data),
        checksum_layout=rom_checksums.layout_for_rom(rom, for_build=True),
        map_layout=map_layout,
        rolling_layout=None,
        telemetry_layout=telemetry_layout,
        map_payloads={} if map_payloads is None else map_payloads,
        rolling_payloads={},
        telemetry_payloads={} if telemetry_payloads is None else telemetry_payloads,
        live_tuning_layout=lt_layout,
        live_tuning_payloads=lt_payloads,
    )


@cache
def load_runtime_target(rom: str, payload_path: Path | str = DEFAULT_PAYLOADS) -> RuntimeTarget:
    rom = str(rom).upper()
    if rom in EXACT_ROMS:
        images = rom_homology.load_images()
        map_layout = map_switching_layout.load_layout()
        rolling_layout = launch_control_layout.load_layout()
        telemetry_layout = can_telemetry_layout.load_layout()
        ri_layout = rotational_idle_layout.load_layout()
        lt_layout = live_tuning_layout.load_layout()
        stock = images[rom]
        return RuntimeTarget(
            rom=rom,
            family=EXACT_FAMILY,
            stock_image=romkit.Image(rom, str(stock.path), stock.data),
            checksum_layout=rom_checksums.layout_for_rom(rom),
            map_layout=map_layout,
            rolling_layout=rolling_layout,
            telemetry_layout=telemetry_layout,
            map_payloads=apply_map_switching.load_payloads(map_layout),
            rolling_payloads=launch_control_assembly.load_payloads(rolling_layout),
            telemetry_payloads=can_telemetry_assembly.load_payloads(telemetry_layout),
            rotational_idle_layout=ri_layout,
            rotational_idle_payloads=rotational_idle_assembly.load_payloads(ri_layout),
            live_tuning_layout=lt_layout,
            live_tuning_payloads=live_tuning_assembly.load_payloads(lt_layout),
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
    map_switching_layout.validate_structure(target.map_layout)
    if target.rolling_layout is not None:
        launch_control_layout.validate_structure(target.rolling_layout)
    if target.telemetry_layout is not None:
        can_telemetry_layout.validate_structure(target.telemetry_layout)
    map_parsed = map_switching_assembly.validate_assembly_sources(target.map_layout)
    if target.rolling_layout is not None:
        launch_control_assembly.validate_assembly_sources(target.rolling_layout)
    telemetry_parsed = (
        can_telemetry_assembly.validate_assembly_sources(target.telemetry_layout)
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
    map_result = map_switching_compose.compose(
        layout=target.map_layout,
        image=target.stock_image,
        blobs=target.map_payloads,
    )
    rolling_result = (
        launch_control_compose.compose(
            layout=target.rolling_layout,
            base=map_result.data,
            blobs=target.rolling_payloads,
        )
        if target.rolling_layout is not None
        else None
    )
    telemetry_base = rolling_result.data if rolling_result is not None else map_result.data
    telemetry_base_sha256 = (
        rolling_result.sha256 if rolling_result is not None else map_result.sha256
    )
    telemetry_result = (
        can_telemetry_compose.compose(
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
            if target.rolling_layout is None
            else target.rolling_layout.assembled_instruction_count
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
