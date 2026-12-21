#!/usr/bin/env python3
"""Load and verify exact stock-address profiles for relocated runtimes.

The registry has no implicit ROM selection. A caller must request one exact
ROM label, and every stock hook is verified against that ROM image before the
profile can participate in composition.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import can_telemetry_layout
from patches import can_telemetry_profile
from patches import map_switching_layout
from patches._rom_address_profiles_parse import (
    _address_table,
    _capabilities,
    _cruise_free_profile,
    _diagnostics,
    _eeprom_persistence_profile,
    _extra_storage,
    _hooks,
    _ignition_state_storage,
    _parse_profile,
    _profile_fields,
    _require_table,
    _sint,
    _telemetry_source_keys,
    _telemetry_unavailable,
    _uint,
    _unreferenced_routine,
)
from patches._rom_address_profiles_schema import (
    AddressProfile,
    AddressProfileError,
    AddressRange,
    CAN_COMPLETION_VARIANTS,
    CAN_HOOK_KEYS,
    CAN_SYMBOL_KEYS_BY_VARIANT,
    CAN_SYMBOL_KEYS_COMMON,
    CAPABILITY_KEYS,
    CRUISE_FREE_PROFILE_KEYS,
    Capabilities,
    CruiseFreeProfile,
    DEFAULT_REGISTRY,
    DUAL_CVTC_MAP_FAMILY_KEYS,
    DUAL_CVTC_MAP_HOOK_KEYS,
    DUAL_CVTC_MAP_SYMBOL_KEYS,
    DiagnosticBinding,
    EEPROM_PERSISTENCE_PROFILE_KEYS,
    EVIDENCE_KEYS,
    EXTRA_CVTC_ADAPTER_CANONICAL,
    EXTRA_STORAGE_KEYS,
    EepromPersistenceProfile,
    ExtraCvtcStorage,
    FamilyStorage,
    GATED_IGNITION_MAP_VARIANTS,
    HookBinding,
    IGNITION_STATE_ADAPTER_BYTES,
    IGNITION_STATE_ADAPTER_CANONICAL,
    IGNITION_STATE_FAMILY_BYTES,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_FAMILY_STORAGE_KEYS,
    IGNITION_STATE_MAP_VARIANTS,
    IGNITION_STATE_STORAGE_KEYS,
    IgnitionStateStorage,
    MAP_FAMILY_KEYS_BY_VARIANT,
    MAP_HOOK_KEYS_BY_VARIANT,
    MAP_SYMBOL_KEYS_BY_VARIANT,
    PACKAGE3_MAP_HOOK_KEYS,
    PACKAGE3_MAP_SYMBOL_KEYS,
    PROFILE_BASE_FIELDS,
    ROLLING_DIAGNOSTIC_KEYS,
    ROLLING_HOOK_KEYS,
    ROLLING_HOOK_KEYS_BY_VARIANT,
    ROLLING_SYMBOL_KEYS,
    ROLLING_SYMBOL_KEYS_BY_VARIANT,
    SH7059_FAMILIES,
    UNREFERENCED_ROUTINE_KEYS,
    VQ37_1ND_MAP_FAMILY_KEYS,
    VQ37_1ND_MAP_HOOK_KEYS,
    VQ37_COMMON_MAP_HOOK_KEYS,
    VQ37_FUSED_MAP_HOOK_KEYS,
    VQ37_FUSED_MAP_SYMBOL_KEYS,
    VQ37_JK78_MAP_HOOK_KEYS,
    VQ37_MAP_FAMILY_KEYS,
    VQ37_MAP_SYMBOL_KEYS,
    VQ37_MAP_VARIANTS,
    VQ37_ROLLING_HOOK_KEYS,
    VQ37_ROLLING_SYMBOL_KEYS,
)
from patches._rom_address_profiles_stock import (
    _read_u32,
    _validate_unreferenced_routine,
    validate_stock_profile,
)
from patches._rom_address_profiles_structure import (
    _map_family_sources,
    _rebased,
    _validate_can_bindings,
    _validate_extra_storage,
    _validate_ignition_state_storage,
    _validate_map_bindings,
    _validate_structure,
)
from tools import rom_homology

__all__ = [
    "AddressProfile",
    "AddressProfileError",
    "AddressRange",
    "CAN_COMPLETION_VARIANTS",
    "CAN_HOOK_KEYS",
    "CAN_SYMBOL_KEYS_BY_VARIANT",
    "CAN_SYMBOL_KEYS_COMMON",
    "CAPABILITY_KEYS",
    "CRUISE_FREE_PROFILE_KEYS",
    "Capabilities",
    "CruiseFreeProfile",
    "DEFAULT_REGISTRY",
    "DUAL_CVTC_MAP_FAMILY_KEYS",
    "DUAL_CVTC_MAP_HOOK_KEYS",
    "DUAL_CVTC_MAP_SYMBOL_KEYS",
    "DiagnosticBinding",
    "EEPROM_PERSISTENCE_PROFILE_KEYS",
    "EVIDENCE_KEYS",
    "EXTRA_CVTC_ADAPTER_CANONICAL",
    "EXTRA_STORAGE_KEYS",
    "EepromPersistenceProfile",
    "ExtraCvtcStorage",
    "FamilyStorage",
    "GATED_IGNITION_MAP_VARIANTS",
    "HookBinding",
    "IGNITION_STATE_ADAPTER_BYTES",
    "IGNITION_STATE_ADAPTER_CANONICAL",
    "IGNITION_STATE_FAMILY_BYTES",
    "IGNITION_STATE_FAMILY_KEYS",
    "IGNITION_STATE_FAMILY_STORAGE_KEYS",
    "IGNITION_STATE_MAP_VARIANTS",
    "IGNITION_STATE_STORAGE_KEYS",
    "IgnitionStateStorage",
    "MAP_FAMILY_KEYS_BY_VARIANT",
    "MAP_HOOK_KEYS_BY_VARIANT",
    "MAP_SYMBOL_KEYS_BY_VARIANT",
    "PACKAGE3_MAP_HOOK_KEYS",
    "PACKAGE3_MAP_SYMBOL_KEYS",
    "PROFILE_BASE_FIELDS",
    "ROLLING_DIAGNOSTIC_KEYS",
    "ROLLING_HOOK_KEYS",
    "ROLLING_HOOK_KEYS_BY_VARIANT",
    "ROLLING_SYMBOL_KEYS",
    "ROLLING_SYMBOL_KEYS_BY_VARIANT",
    "ROOT",
    "SH7059_FAMILIES",
    "UNREFERENCED_ROUTINE_KEYS",
    "VQ37_1ND_MAP_FAMILY_KEYS",
    "VQ37_1ND_MAP_HOOK_KEYS",
    "VQ37_COMMON_MAP_HOOK_KEYS",
    "VQ37_FUSED_MAP_HOOK_KEYS",
    "VQ37_FUSED_MAP_SYMBOL_KEYS",
    "VQ37_JK78_MAP_HOOK_KEYS",
    "VQ37_MAP_FAMILY_KEYS",
    "VQ37_MAP_SYMBOL_KEYS",
    "VQ37_MAP_VARIANTS",
    "VQ37_ROLLING_HOOK_KEYS",
    "VQ37_ROLLING_SYMBOL_KEYS",
    "can_telemetry_layout",
    "can_telemetry_profile",
    "load_registry",
    "main",
    "map_switching_layout",
    "parse_registry",
    "profile_for_rom",
    "rom_homology",
    "validate_all_stock_profiles",
    "validate_stock_profile",
]


@lru_cache(maxsize=None)
def load_registry(path=DEFAULT_REGISTRY):
    """Load all exact profiles without selecting a default ROM."""
    path = Path(path)
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise AddressProfileError(
            f"address profile registry cannot be loaded: {path}: {error}"
        ) from error
    return parse_registry(document, str(path))


def parse_registry(document, source):
    """Parse an explicit current projection without using the file-load cache."""
    _require_table(document, {"schema_version", "profile"}, source)
    if document["schema_version"] != 2:
        raise AddressProfileError(f"{source}: unsupported schema_version")
    rows = document["profile"]
    if not isinstance(rows, dict) or not rows:
        raise AddressProfileError(f"{source}: no exact profiles")
    profiles = {}

    def resolve(rom, stack=()):
        if rom in profiles:
            return profiles[rom]
        if rom not in rows:
            raise AddressProfileError(
                f"{source}: inherited profile {rom!r} does not exist"
            )
        if rom in stack:
            chain = " -> ".join((*stack, rom))
            raise AddressProfileError(f"{source}: profile inheritance cycle {chain}")
        row = rows[rom]
        context = f"{source} [profile.{rom}]"
        if isinstance(row, dict) and "inherits" in row and set(row) <= {"inherits", "can_symbols"}:
            base_rom = row["inherits"]
            if not isinstance(base_rom, str) or not base_rom:
                raise AddressProfileError(
                    f"{context}.inherits: expected a ROM label"
                )
            base_profile = resolve(base_rom, (*stack, rom))
            if "can_symbols" in row:
                override_keys = frozenset({
                    "mailbox_data",
                    "mailbox_index",
                    "mailbox_mask",
                    "mailbox_record_address",
                })
                overrides = dict(
                    _address_table(
                        row["can_symbols"],
                        override_keys,
                        f"{context}.can_symbols",
                    )
                )
                merged_can = tuple(
                    (key, overrides.get(key, value))
                    for key, value in base_profile.can_symbols
                )
                profile = replace(base_profile, rom=rom, can_symbols=merged_can)
                _validate_structure(profile)
            else:
                profile = replace(base_profile, rom=rom)
        else:
            profile = _parse_profile(rom, row, context)
        profiles[rom] = profile
        return profile

    for rom in rows:
        resolve(rom)
    return profiles


def profile_for_rom(rom, path=DEFAULT_REGISTRY):
    """Return one explicitly selected profile or reject the ROM label."""
    if not isinstance(rom, str) or not rom:
        raise AddressProfileError("an exact ROM label is required")
    profiles = load_registry(Path(path))
    try:
        return profiles[rom.upper()]
    except KeyError as error:
        raise AddressProfileError(
            f"no runtime address profile is registered for {rom}"
        ) from error


def validate_all_stock_profiles(path=DEFAULT_REGISTRY):
    """Verify the registry, ROM identities, family membership, and anchors."""
    profiles = load_registry(Path(path))
    images = rom_homology.load_images()
    _settings, families, _relationships = rom_homology.load_homology()
    rom_homology.validate_families(images, families)
    family_by_rom = {
        rom: key
        for key, row in families.items()
        for rom in row["members"]
    }
    for rom, profile in profiles.items():
        if rom not in images:
            raise AddressProfileError(f"{rom}: stock image is not registered")
        if family_by_rom.get(rom) != profile.family:
            raise AddressProfileError(
                f"{rom}: profile family {profile.family} differs from homology"
            )
        validate_stock_profile(profile, images[rom].data)
    return profiles


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify all profiles")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    args = parser.parse_args(argv)
    if not args.check:
        parser.error("--check is required")
    try:
        profiles = validate_all_stock_profiles(args.registry)
    except (AddressProfileError, ValueError) as error:
        print(f"status=FAIL reason={error}", file=sys.stderr)
        return 1
    telemetry_count = sum(len(item.telemetry_sources) for item in profiles.values())
    hook_count = sum(
        len(item.map_hooks) + len(item.rolling_hooks) + len(item.can_hooks)
        for item in profiles.values()
    )
    print(
        f"status=PASS profiles={len(profiles)} hooks={hook_count} "
        f"telemetry_sources={telemetry_count}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
