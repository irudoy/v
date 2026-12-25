"""Load and verify exact stock-address profiles for relocated runtimes.

The registry has no implicit ROM selection. A caller must request one exact
ROM label, and every stock hook is verified against that ROM image before the
profile can participate in composition.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_homology  # noqa: E402

from patches._rom_address_profiles_parse import (  # noqa: E402
    _address_table,
    _parse_profile,
    _require_table,
)
from patches._rom_address_profiles_schema import (  # noqa: E402
    CAN_COMPLETION_VARIANTS,
    CAN_HOOK_KEYS,
    CAN_SYMBOL_KEYS_BY_VARIANT,
    CAN_SYMBOL_KEYS_COMMON,
    CAPABILITY_KEYS,
    CRUISE_FREE_PROFILE_KEYS,
    DEFAULT_REGISTRY,
    DUAL_CVTC_MAP_FAMILY_KEYS,
    DUAL_CVTC_MAP_HOOK_KEYS,
    DUAL_CVTC_MAP_SYMBOL_KEYS,
    EEPROM_PERSISTENCE_PROFILE_KEYS,
    EVIDENCE_KEYS,
    EXTRA_CVTC_ADAPTER_CANONICAL,
    EXTRA_STORAGE_KEYS,
    GATED_IGNITION_MAP_VARIANTS,
    IGNITION_STATE_ADAPTER_BYTES,
    IGNITION_STATE_ADAPTER_CANONICAL,
    IGNITION_STATE_FAMILY_BYTES,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_FAMILY_STORAGE_KEYS,
    IGNITION_STATE_MAP_VARIANTS,
    IGNITION_STATE_STORAGE_KEYS,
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
    AddressProfile,
    AddressProfileError,
    AddressRange,
    Capabilities,
    CruiseFreeProfile,
    DiagnosticBinding,
    EepromPersistenceProfile,
    ExtraCvtcStorage,
    FamilyStorage,
    HookBinding,
    IgnitionStateStorage,
)
from patches._rom_address_profiles_stock import validate_stock_profile  # noqa: E402
from patches._rom_address_profiles_structure import _validate_structure  # noqa: E402
from patches.can_telemetry import can_telemetry_layout, can_telemetry_profile  # noqa: E402
from patches.map_switching import map_switching_layout  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "CAN_COMPLETION_VARIANTS",
    "CAN_HOOK_KEYS",
    "CAN_SYMBOL_KEYS_BY_VARIANT",
    "CAN_SYMBOL_KEYS_COMMON",
    "CAPABILITY_KEYS",
    "CRUISE_FREE_PROFILE_KEYS",
    "DEFAULT_REGISTRY",
    "DUAL_CVTC_MAP_FAMILY_KEYS",
    "DUAL_CVTC_MAP_HOOK_KEYS",
    "DUAL_CVTC_MAP_SYMBOL_KEYS",
    "EEPROM_PERSISTENCE_PROFILE_KEYS",
    "EVIDENCE_KEYS",
    "EXTRA_CVTC_ADAPTER_CANONICAL",
    "EXTRA_STORAGE_KEYS",
    "GATED_IGNITION_MAP_VARIANTS",
    "IGNITION_STATE_ADAPTER_BYTES",
    "IGNITION_STATE_ADAPTER_CANONICAL",
    "IGNITION_STATE_FAMILY_BYTES",
    "IGNITION_STATE_FAMILY_KEYS",
    "IGNITION_STATE_FAMILY_STORAGE_KEYS",
    "IGNITION_STATE_MAP_VARIANTS",
    "IGNITION_STATE_STORAGE_KEYS",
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
    "AddressProfile",
    "AddressProfileError",
    "AddressRange",
    "Capabilities",
    "CruiseFreeProfile",
    "DiagnosticBinding",
    "EepromPersistenceProfile",
    "ExtraCvtcStorage",
    "FamilyStorage",
    "HookBinding",
    "IgnitionStateStorage",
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

_INHERITED_CAN_OVERRIDE_KEYS = frozenset(
    {
        "mailbox_data",
        "mailbox_index",
        "mailbox_mask",
        "mailbox_record_address",
    }
)


@cache
def load_registry(path: Path | str = DEFAULT_REGISTRY) -> dict[str, AddressProfile]:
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


def _apply_inheritance(
    rom: str,
    row: dict[str, object],
    base_profile: AddressProfile,
    context: str,
) -> AddressProfile:
    if "can_symbols" not in row:
        return replace(base_profile, rom=rom)
    overrides = dict(
        _address_table(
            row["can_symbols"],
            _INHERITED_CAN_OVERRIDE_KEYS,
            f"{context}.can_symbols",
        )
    )
    merged_can = tuple((key, overrides.get(key, value)) for key, value in base_profile.can_symbols)
    profile = replace(base_profile, rom=rom, can_symbols=merged_can)
    _validate_structure(profile)
    return profile


def parse_registry(document: object, source: str) -> dict[str, AddressProfile]:
    """Parse an explicit current projection without using the file-load cache."""
    root = _require_table(document, {"schema_version", "profile"}, source)
    if root["schema_version"] != 2:
        raise AddressProfileError(f"{source}: unsupported schema_version")
    rows = root["profile"]
    if not isinstance(rows, dict) or not rows:
        raise AddressProfileError(f"{source}: no exact profiles")
    profiles: dict[str, AddressProfile] = {}

    def resolve(rom: str, stack: tuple[str, ...] = ()) -> AddressProfile:
        if rom in profiles:
            return profiles[rom]
        if rom not in rows:
            raise AddressProfileError(f"{source}: inherited profile {rom!r} does not exist")
        if rom in stack:
            chain = " -> ".join((*stack, rom))
            raise AddressProfileError(f"{source}: profile inheritance cycle {chain}")
        row = rows[rom]
        context = f"{source} [profile.{rom}]"
        if isinstance(row, dict) and "inherits" in row and set(row) <= {"inherits", "can_symbols"}:
            base_rom = row["inherits"]
            if not isinstance(base_rom, str) or not base_rom:
                raise AddressProfileError(f"{context}.inherits: expected a ROM label")
            profile = _apply_inheritance(rom, row, resolve(base_rom, (*stack, rom)), context)
        else:
            profile = _parse_profile(rom, row, context)
        profiles[rom] = profile
        return profile

    for rom in rows:
        resolve(rom)
    return profiles


def profile_for_rom(rom: str, path: Path | str = DEFAULT_REGISTRY) -> AddressProfile:
    """Return one explicitly selected profile or reject the ROM label."""
    if not isinstance(rom, str) or not rom:
        raise AddressProfileError("an exact ROM label is required")
    profiles = load_registry(Path(path))
    try:
        return profiles[rom.upper()]
    except KeyError as error:
        raise AddressProfileError(f"no runtime address profile is registered for {rom}") from error


def validate_all_stock_profiles(path: Path | str = DEFAULT_REGISTRY) -> dict[str, AddressProfile]:
    """Verify the registry, ROM identities, family membership, and anchors."""
    profiles = load_registry(Path(path))
    images = rom_homology.load_images()
    _settings, families, _relationships = rom_homology.load_homology()
    rom_homology.validate_families(images, families)
    family_by_rom: dict[str, str] = {}
    for key, row in families.items():
        members = row["members"]
        if isinstance(members, (list, tuple)):
            for rom_name in members:
                if isinstance(rom_name, str):
                    family_by_rom[rom_name] = key
    for rom, profile in profiles.items():
        if rom not in images:
            raise AddressProfileError(f"{rom}: stock image is not registered")
        if family_by_rom.get(rom) != profile.family:
            raise AddressProfileError(
                f"{rom}: profile family {profile.family} differs from homology"
            )
        validate_stock_profile(profile, images[rom].data)
    return profiles


def main(argv: Sequence[str] | None = None) -> int:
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
