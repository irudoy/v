"""TOML parsing helpers for relocated ROM address profiles."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches._rom_address_profiles_schema import (
    CAN_COMPLETION_VARIANTS,
    CAN_HOOK_KEYS,
    CAN_SYMBOL_KEYS_BY_VARIANT,
    CAPABILITY_KEYS,
    CRUISE_FREE_PROFILE_KEYS,
    EEPROM_PERSISTENCE_PROFILE_KEYS,
    EVIDENCE_KEYS,
    EXTRA_STORAGE_KEYS,
    IGNITION_STATE_ADAPTER_BYTES,
    IGNITION_STATE_FAMILY_BYTES,
    IGNITION_STATE_FAMILY_KEYS,
    IGNITION_STATE_FAMILY_STORAGE_KEYS,
    IGNITION_STATE_MAP_VARIANTS,
    IGNITION_STATE_STORAGE_KEYS,
    MAP_FAMILY_KEYS_BY_VARIANT,
    MAP_HOOK_KEYS_BY_VARIANT,
    MAP_SYMBOL_KEYS_BY_VARIANT,
    PROFILE_BASE_FIELDS,
    ROLLING_DIAGNOSTIC_KEYS,
    ROLLING_HOOK_KEYS_BY_VARIANT,
    ROLLING_SYMBOL_KEYS_BY_VARIANT,
    UNREFERENCED_ROUTINE_KEYS,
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
from patches._rom_address_profiles_structure import _validate_structure
from patches.can_telemetry import can_telemetry_profile

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


def _require_table(row: object, expected: Iterable[str], context: str) -> dict[str, object]:
    if not isinstance(row, dict):
        raise AddressProfileError(f"{context}: expected a TOML table")
    expected_set = set(expected)
    actual = set(row)
    if actual != expected_set:
        raise AddressProfileError(
            f"{context}: fields differ; missing={sorted(expected_set - actual)}; "
            f"extra={sorted(actual - expected_set)}"
        )
    result: dict[str, object] = {}
    for key, value in row.items():
        if not isinstance(key, str):
            raise AddressProfileError(f"{context}: expected string keys")
        result[key] = value
    return result


def _uint(value: object, context: str, *, maximum: int = 0xFFFFFFFF) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise AddressProfileError(f"{context}: expected an integer in 0x0..{maximum:x}")
    return value


def _sint(
    value: object,
    context: str,
    *,
    minimum: int = -0xFFFFFFFF,
    maximum: int = 0xFFFFFFFF,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise AddressProfileError(f"{context}: expected an integer in {minimum}..{maximum}")
    return value


def _capabilities(row: object, context: str) -> Capabilities:
    table = _require_table(row, CAPABILITY_KEYS, context)
    if any(type(value) is not bool for value in table.values()):
        raise AddressProfileError(f"{context}: capability values must be booleans")
    result = Capabilities(
        map_switching=bool(table["map_switching"]),
        rolling_launch=bool(table["rolling_launch"]),
        can_telemetry=bool(table["can_telemetry"]),
    )
    if not result.map_switching and result.rolling_launch:
        raise AddressProfileError(f"{context}: Rolling Launch requires Map Switching")
    if not result.map_switching and not result.can_telemetry:
        raise AddressProfileError(f"{context}: profile enables no runtime component")
    return result


def _address_table(
    row: object, expected: Iterable[str], context: str
) -> tuple[tuple[str, int], ...]:
    table = _require_table(row, expected, context)
    return tuple((key, _uint(table[key], f"{context}.{key}")) for key in sorted(expected))


def _hooks(
    row: object, expected: Iterable[str], context: str, *, chained: bool
) -> tuple[HookBinding, ...]:
    table = _require_table(row, expected, context)
    bindings: list[HookBinding] = []
    length = 4 if chained else 3
    for key in sorted(expected):
        raw_values = table[key]
        if not isinstance(raw_values, list) or len(raw_values) != length:
            raise AddressProfileError(f"{context}.{key}: expected {length} integers")
        values = tuple(
            _uint(value, f"{context}.{key}[{index}]") for index, value in enumerate(raw_values)
        )
        if chained:
            address, stock, base, replacement = values
        else:
            address, stock, replacement = values
            base = stock
        if address % 4:
            raise AddressProfileError(f"{context}.{key}: hook is not aligned")
        bindings.append(HookBinding(key, address, stock, base, replacement))
    addresses = [item.address for item in bindings]
    if len(addresses) != len(set(addresses)):
        duplicates = sorted(address for address in set(addresses) if addresses.count(address) > 1)
        raise AddressProfileError(f"{context}: duplicate hook addresses {duplicates}")
    return tuple(bindings)


def _diagnostics(row: object, context: str) -> tuple[DiagnosticBinding, ...]:
    table = _require_table(row, ROLLING_DIAGNOSTIC_KEYS, context)
    result: list[DiagnosticBinding] = []
    for key in sorted(ROLLING_DIAGNOSTIC_KEYS):
        values = table[key]
        if not isinstance(values, list) or len(values) != 4:
            raise AddressProfileError(f"{context}.{key}: expected DID, pointer, target, and width")
        did, pointer, target, width = (
            _uint(value, f"{context}.{key}[{index}]") for index, value in enumerate(values)
        )
        if width != 2 or pointer % 4 or not 0x1000 <= did <= 0xFFFF:
            raise AddressProfileError(f"{context}.{key}: invalid DID binding")
        result.append(DiagnosticBinding(key, did, pointer, target, width))
    if len({item.did for item in result}) != len(result):
        raise AddressProfileError(f"{context}: duplicate DIDs")
    if len({item.pointer_address for item in result}) != len(result):
        raise AddressProfileError(f"{context}: duplicate pointer addresses")
    return tuple(result)


def _extra_storage(row: object, context: str) -> ExtraCvtcStorage:
    table = _require_table(row, EXTRA_STORAGE_KEYS, context)
    copies = table["copies"]
    if not isinstance(copies, list) or len(copies) != 4 or len(set(copies)) != len(copies):
        raise AddressProfileError(f"{context}.copies: expected four addresses")
    result = ExtraCvtcStorage(
        adapter=AddressRange(
            _uint(table["adapter_start"], f"{context}.adapter_start"),
            _uint(table["adapter_end"], f"{context}.adapter_end"),
        ),
        pointer_table=_uint(table["pointer_table"], f"{context}.pointer_table"),
        copies=tuple(
            _uint(value, f"{context}.copies[{index}]") for index, value in enumerate(copies)
        ),
    )
    if result.adapter.size != 0x40 or result.pointer_table % 4:
        raise AddressProfileError(f"{context}: invalid adapter or pointer table")
    if any(address % 0x100 for address in result.copies):
        raise AddressProfileError(f"{context}: copies must be 256-byte aligned")
    return result


def _unreferenced_routine(row: object, context: str) -> AddressRange:
    table = _require_table(row, UNREFERENCED_ROUTINE_KEYS, context)
    result = AddressRange(
        _uint(table["start"], f"{context}.start"),
        _uint(table["end"], f"{context}.end"),
    )
    if result.size <= 0 or result.start % 2 or result.end % 2:
        raise AddressProfileError(f"{context}: invalid routine range")
    return result


def _ignition_state_storage(row: object, context: str) -> IgnitionStateStorage:
    table = _require_table(row, IGNITION_STATE_STORAGE_KEYS, context)
    families: list[FamilyStorage] = []
    for key in IGNITION_STATE_FAMILY_KEYS:
        family_context = f"{context}.{key}"
        family_row = _require_table(table[key], IGNITION_STATE_FAMILY_STORAGE_KEYS, family_context)
        copies = family_row["copies"]
        if not isinstance(copies, list) or len(copies) != 4 or len(set(copies)) != len(copies):
            raise AddressProfileError(f"{family_context}.copies: expected four addresses")
        families.append(
            FamilyStorage(
                key=key,
                pointer_table=_uint(family_row["pointer_table"], f"{family_context}.pointer_table"),
                copies=tuple(
                    _uint(value, f"{family_context}.copies[{index}]")
                    for index, value in enumerate(copies)
                ),
            )
        )
    result = IgnitionStateStorage(
        adapter=AddressRange(
            _uint(table["adapter_start"], f"{context}.adapter_start"),
            _uint(table["adapter_end"], f"{context}.adapter_end"),
        ),
        families=tuple(families),
    )
    if result.adapter.size != IGNITION_STATE_ADAPTER_BYTES:
        raise AddressProfileError(f"{context}: invalid adapter range")
    for item in result.families:
        if item.pointer_table % 4:
            raise AddressProfileError(
                f"{context}.{item.key}: pointer table is not four-byte aligned"
            )
        if any(address % IGNITION_STATE_FAMILY_BYTES for address in item.copies):
            raise AddressProfileError(f"{context}.{item.key}: copies must be 64-byte aligned")
    return result


def _telemetry_source_keys() -> frozenset[str]:
    manifest = can_telemetry_profile.load_manifest()
    return frozenset(field.name for field in manifest.fields if field.kind == "ecu_ram")


def _cruise_free_profile(row: object, context: str) -> CruiseFreeProfile:
    table = _require_table(row, CRUISE_FREE_PROFILE_KEYS, context)
    result = CruiseFreeProfile(
        rom=AddressRange(
            _uint(table["rom_start"], f"{context}.rom_start"),
            _uint(table["rom_end"], f"{context}.rom_end"),
        ),
        ram=AddressRange(
            _uint(table["ram_start"], f"{context}.ram_start"),
            _uint(table["ram_end"], f"{context}.ram_end"),
        ),
        startup_wrapper=AddressRange(
            _uint(
                table["startup_wrapper_start"],
                f"{context}.startup_wrapper_start",
            ),
            _uint(
                table["startup_wrapper_end"],
                f"{context}.startup_wrapper_end",
            ),
        ),
        brake_mask=_uint(table["brake_mask"], f"{context}.brake_mask", maximum=0xFF),
        port_ready_mask=_uint(table["port_ready_mask"], f"{context}.port_ready_mask", maximum=0xFF),
        hcan1_init_mask=_uint(table["hcan1_init_mask"], f"{context}.hcan1_init_mask", maximum=0xFF),
        rx_new_frame_mask=_uint(
            table["rx_new_frame_mask"], f"{context}.rx_new_frame_mask", maximum=0xFF
        ),
        mil_mask=_uint(table["mil_mask"], f"{context}.mil_mask", maximum=0xFF),
    )
    if result.rom.size < 0x800 or result.rom.start % 0x100:
        raise AddressProfileError(f"{context}: invalid cruise_free ROM claim")
    if result.ram.size != 32 or result.ram.start % 4:
        raise AddressProfileError(f"{context}: invalid cruise_free RAM claim")
    if result.rx_new_frame_mask != 0x08:
        raise AddressProfileError(
            f"{context}.rx_new_frame_mask: expected 0x08 for stationary RX wrapper"
        )
    if (
        not result.rom.contains(result.startup_wrapper)
        or result.startup_wrapper.start != result.rom.start + 0x5C0
        or result.startup_wrapper.size < 0x100
        or result.startup_wrapper.start % 4
    ):
        raise AddressProfileError(f"{context}: invalid startup_wrapper slot inside cruise_free ROM")
    return result


def _eeprom_persistence_profile(row: object, context: str) -> EepromPersistenceProfile:
    table = _require_table(row, EEPROM_PERSISTENCE_PROFILE_KEYS, context)
    shared = table["startup_shared_pointer"]
    if type(shared) is not bool:
        raise AddressProfileError(f"{context}.startup_shared_pointer: expected a boolean")
    result = EepromPersistenceProfile(
        rom=AddressRange(
            _uint(table["rom_start"], f"{context}.rom_start"),
            _uint(table["rom_end"], f"{context}.rom_end"),
        ),
        ram=AddressRange(
            _uint(table["ram_start"], f"{context}.ram_start"),
            _uint(table["ram_end"], f"{context}.ram_end"),
        ),
        page_a_address=_uint(table["page_a_address"], f"{context}.page_a_address", maximum=0xFFFF),
        page_b_address=_uint(table["page_b_address"], f"{context}.page_b_address", maximum=0xFFFF),
        pcdr_cs_mask=_uint(table["pcdr_cs_mask"], f"{context}.pcdr_cs_mask", maximum=0xFFFF),
        pldr_ig_mask=_uint(table["pldr_ig_mask"], f"{context}.pldr_ig_mask", maximum=0xFFFF),
        ig_on_mask=_uint(table["ig_on_mask"], f"{context}.ig_on_mask", maximum=0xFF),
        start_mask=_uint(table["start_mask"], f"{context}.start_mask", maximum=0xFF),
        shutdown_req_mask=_uint(
            table["shutdown_req_mask"], f"{context}.shutdown_req_mask", maximum=0xFF
        ),
        vbat_min_raw=_uint(table["vbat_min_raw"], f"{context}.vbat_min_raw", maximum=0xFF),
        startup_cold_return_pc=_uint(
            table["startup_cold_return_pc"], f"{context}.startup_cold_return_pc"
        ),
        startup_warm_return_pc=_uint(
            table["startup_warm_return_pc"], f"{context}.startup_warm_return_pc"
        ),
        startup_shared_pointer=shared,
        acquire_entry_word=_uint(
            table["acquire_entry_word"],
            f"{context}.acquire_entry_word",
            maximum=0xFFFF,
        ),
        release_entry_word=_uint(
            table["release_entry_word"],
            f"{context}.release_entry_word",
            maximum=0xFFFF,
        ),
    )
    if result.pcdr_cs_mask != 0x0010:
        raise AddressProfileError(f"{context}.pcdr_cs_mask: expected 0x0010 (PC4)")
    if not 0 < result.pldr_ig_mask <= 0xFF:
        raise AddressProfileError(f"{context}.pldr_ig_mask: must fit 8-bit tst immediate")
    if result.startup_cold_return_pc == result.startup_warm_return_pc:
        raise AddressProfileError(
            f"{context}: startup_cold_return_pc must differ from startup_warm_return_pc"
        )
    if result.rom.size < 0x800 or result.rom.start % 0x40:
        raise AddressProfileError(f"{context}: invalid eeprom_persistence ROM claim")
    if result.ram.size != 64 or result.ram.start % 4:
        raise AddressProfileError(f"{context}: invalid eeprom_persistence RAM claim")
    return result


def _profile_fields(
    capabilities: Capabilities,
    map_variant: str,
    telemetry_unavailable: tuple[str, ...],
    row: Mapping[str, object] | None = None,
) -> frozenset[str]:
    expected = set(PROFILE_BASE_FIELDS)
    if capabilities.map_switching:
        expected.update(
            {
                "map_families",
                "map_hooks",
                "map_symbols",
                "cruise_free",
                "eeprom_persistence",
            }
        )
    if capabilities.rolling_launch:
        expected.update({"rolling_hooks", "rolling_diagnostics", "rolling_symbols"})
    if capabilities.map_switching or capabilities.can_telemetry:
        expected.add("can_symbols")
    if capabilities.can_telemetry or (row is not None and "can_hooks" in row):
        expected.add("can_hooks")
    if capabilities.can_telemetry or (row is not None and "telemetry_sources" in row):
        expected.add("telemetry_sources")
    if map_variant == "dual-cvtc":
        expected.add("extra_cvtc_storage")
    if map_variant in IGNITION_STATE_MAP_VARIANTS:
        expected.add("ignition_state_storage")
    if map_variant == "sh7059-1me3b":
        expected.add("ignition_unreferenced_routine")
    if telemetry_unavailable or (row is not None and "telemetry_zero_source" in row):
        expected.add("telemetry_zero_source")
    return frozenset(expected)


def _telemetry_unavailable(value: object, expected: Iterable[str], context: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or any(not isinstance(item, str) or not item for item in value)
        or len(value) != len(set(value))
    ):
        raise AddressProfileError(f"{context}: expected a list of unique telemetry field names")
    unknown = set(value) - set(expected)
    if unknown:
        raise AddressProfileError(f"{context}: unknown telemetry fields {sorted(unknown)}")
    return tuple(sorted(value))


def _nonempty_text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AddressProfileError(f"{context}: expected nonempty text")
    return value


def _parse_profile(rom: str, row: object, context: str) -> AddressProfile:
    if not isinstance(row, dict):
        raise AddressProfileError(f"{context}: expected a TOML table")
    missing = PROFILE_BASE_FIELDS - set(row)
    if missing:
        raise AddressProfileError(f"{context}: fields differ; missing={sorted(missing)}; extra=[]")
    capabilities = _capabilities(row["capabilities"], f"{context}.capabilities")
    telemetry_keys = _telemetry_source_keys()
    unavailable = _telemetry_unavailable(
        row["telemetry_unavailable"],
        telemetry_keys,
        f"{context}.telemetry_unavailable",
    )
    map_variant = row["map_variant"]
    if not isinstance(map_variant, str) or map_variant not in MAP_FAMILY_KEYS_BY_VARIANT:
        raise AddressProfileError(f"{context}.map_variant: unsupported value {map_variant!r}")
    completion_variant = row["telemetry_completion_variant"]
    if not isinstance(completion_variant, str) or completion_variant not in CAN_COMPLETION_VARIANTS:
        raise AddressProfileError(
            f"{context}.telemetry_completion_variant: unsupported value {completion_variant!r}"
        )
    table = _require_table(
        row,
        _profile_fields(capabilities, map_variant, unavailable, row),
        context,
    )
    scalar_ints = {
        key: _uint(table[key], f"{context}.{key}")
        for key in (
            "rom_size",
            "free_rom_start",
            "free_rom_end",
            "injected_rom_start",
            "injected_rom_end",
            "free_ram_start",
            "free_ram_end",
            "injected_ram_start",
            "injected_ram_end",
        )
    }
    scalar_ints["rom_delta"] = _sint(table["rom_delta"], f"{context}.rom_delta")
    scalar_ints["ram_delta"] = _sint(table["ram_delta"], f"{context}.ram_delta")
    family = _nonempty_text(table["family"], f"{context}.family")
    layout_source = _nonempty_text(table["layout_source"], f"{context}.layout_source")
    _nonempty_text(map_variant, f"{context}.map_variant")
    _nonempty_text(completion_variant, f"{context}.telemetry_completion_variant")

    evidence_keys = EVIDENCE_KEYS if capabilities.rolling_launch else EVIDENCE_KEYS - {"rolling"}
    evidence_table = _require_table(table["evidence"], evidence_keys, f"{context}.evidence")
    evidence = tuple(
        (key, _nonempty_text(evidence_table[key], f"{context}.evidence.{key}"))
        for key in sorted(evidence_table)
    )

    profile = AddressProfile(
        rom=rom,
        family=family,
        layout_source=layout_source,
        rom_size=scalar_ints["rom_size"],
        rom_delta=scalar_ints["rom_delta"],
        ram_delta=scalar_ints["ram_delta"],
        free_rom=AddressRange(scalar_ints["free_rom_start"], scalar_ints["free_rom_end"]),
        injected_rom=AddressRange(
            scalar_ints["injected_rom_start"],
            scalar_ints["injected_rom_end"],
        ),
        free_ram=AddressRange(scalar_ints["free_ram_start"], scalar_ints["free_ram_end"]),
        injected_ram=AddressRange(
            scalar_ints["injected_ram_start"],
            scalar_ints["injected_ram_end"],
        ),
        map_variant=map_variant,
        telemetry_completion_variant=completion_variant,
        capabilities=capabilities,
        map_families=(
            _address_table(
                table["map_families"],
                MAP_FAMILY_KEYS_BY_VARIANT[map_variant],
                f"{context}.map_families",
            )
            if capabilities.map_switching
            else ()
        ),
        map_hooks=(
            _hooks(
                table["map_hooks"],
                MAP_HOOK_KEYS_BY_VARIANT[map_variant],
                f"{context}.map_hooks",
                chained=False,
            )
            if capabilities.map_switching
            else ()
        ),
        map_symbols=(
            _address_table(
                table["map_symbols"],
                MAP_SYMBOL_KEYS_BY_VARIANT[map_variant],
                f"{context}.map_symbols",
            )
            if capabilities.map_switching
            else ()
        ),
        rolling_hooks=(
            _hooks(
                table["rolling_hooks"],
                ROLLING_HOOK_KEYS_BY_VARIANT[map_variant],
                f"{context}.rolling_hooks",
                chained=True,
            )
            if capabilities.rolling_launch
            else ()
        ),
        rolling_diagnostics=(
            _diagnostics(
                table["rolling_diagnostics"],
                f"{context}.rolling_diagnostics",
            )
            if capabilities.rolling_launch
            else ()
        ),
        rolling_symbols=(
            _address_table(
                table["rolling_symbols"],
                ROLLING_SYMBOL_KEYS_BY_VARIANT[map_variant],
                f"{context}.rolling_symbols",
            )
            if capabilities.rolling_launch
            else ()
        ),
        can_hooks=(
            _hooks(
                table["can_hooks"],
                CAN_HOOK_KEYS,
                f"{context}.can_hooks",
                chained=True,
            )
            if "can_hooks" in table
            else ()
        ),
        can_symbols=(
            _address_table(
                table["can_symbols"],
                CAN_SYMBOL_KEYS_BY_VARIANT[map_variant],
                f"{context}.can_symbols",
            )
            if capabilities.map_switching or capabilities.can_telemetry
            else ()
        ),
        telemetry_sources=(
            _address_table(
                table["telemetry_sources"],
                telemetry_keys - set(unavailable),
                f"{context}.telemetry_sources",
            )
            if "telemetry_sources" in table
            else ()
        ),
        telemetry_unavailable=unavailable,
        telemetry_zero_source=(
            _uint(
                table["telemetry_zero_source"],
                f"{context}.telemetry_zero_source",
            )
            if "telemetry_zero_source" in table
            else None
        ),
        extra_cvtc_storage=(
            _extra_storage(
                table["extra_cvtc_storage"],
                f"{context}.extra_cvtc_storage",
            )
            if map_variant == "dual-cvtc"
            else None
        ),
        ignition_state_storage=(
            _ignition_state_storage(
                table["ignition_state_storage"],
                f"{context}.ignition_state_storage",
            )
            if map_variant in IGNITION_STATE_MAP_VARIANTS
            else None
        ),
        evidence=evidence,
        ignition_unreferenced_routine=(
            _unreferenced_routine(
                table["ignition_unreferenced_routine"],
                f"{context}.ignition_unreferenced_routine",
            )
            if map_variant == "sh7059-1me3b"
            else None
        ),
        cruise_free=(
            _cruise_free_profile(
                table["cruise_free"],
                f"{context}.cruise_free",
            )
            if capabilities.map_switching
            else None
        ),
        eeprom_persistence=(
            _eeprom_persistence_profile(
                table["eeprom_persistence"],
                f"{context}.eeprom_persistence",
            )
            if capabilities.map_switching
            else None
        ),
    )
    _validate_structure(profile)
    return profile
