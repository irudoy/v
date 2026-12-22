"""Stock-image anchor verification for relocated ROM address profiles."""

from __future__ import annotations

from typing import TYPE_CHECKING

from patches._rom_address_profiles_schema import AddressProfileError
from patches._rom_address_profiles_structure import _map_family_sources
from patches.map_switching import map_switching_layout

if TYPE_CHECKING:
    from patches._rom_address_profiles_schema import AddressProfile, EepromPersistenceProfile


def _read_u32(image: bytes, address: int, context: str) -> int:
    if address % 2 or address + 4 > len(image):
        raise AddressProfileError(f"{context}: invalid 32-bit stock address")
    return int.from_bytes(image[address : address + 4], "big")


def _branch_displacement(word: int) -> int | None:
    if word & 0xE000 == 0xA000:
        displacement = word & 0x0FFF
        return displacement - 0x1000 if displacement & 0x0800 else displacement
    if word & 0xF900 == 0x8900:
        displacement = word & 0x00FF
        return displacement - 0x0100 if displacement & 0x0080 else displacement
    return None


def _validate_unreferenced_routine(profile: AddressProfile, data: bytes) -> None:
    """Preserve the bounded scan attached to the legacy region identifier.

    The scan rejects aligned pointer values into the region and encoded
    direct branches to its entry. It establishes neither instruction
    boundaries nor absence of interior or computed control-flow entries.
    Lookup-literal coverage has no exemption based on this scan.
    """
    routine = profile.ignition_unreferenced_routine
    if routine is None:
        return
    occupied = data[: profile.free_rom.start]
    high = routine.start >> 16
    if (routine.end - 1) >> 16 != high:
        raise AddressProfileError(f"{profile.rom}: unreferenced routine crosses a 64 KiB boundary")
    prefix = high.to_bytes(2, "big")
    position = occupied.find(prefix)
    while position != -1:
        value = int.from_bytes(occupied[position : position + 4], "big")
        if position % 2 == 0 and routine.start <= value < routine.end:
            raise AddressProfileError(
                f"{profile.rom}: stock word at {position:#x} points into the "
                "unreferenced ignition routine"
            )
        position = occupied.find(prefix, position + 1)
    for address in range(max(0, routine.start - 0x1004), routine.end + 0x1000, 2):
        if routine.start <= address < routine.end:
            continue
        displacement = _branch_displacement(int.from_bytes(occupied[address : address + 2], "big"))
        if displacement is not None and address + 4 + displacement * 2 == routine.start:
            raise AddressProfileError(
                f"{profile.rom}: branch at {address:#x} enters the unreferenced ignition routine"
            )


def _validate_stock_hooks_and_dids(profile: AddressProfile, data: bytes) -> None:
    hooks = profile.map_hooks + profile.rolling_hooks + profile.can_hooks
    checked: dict[int, int] = {}
    for hook in hooks:
        actual = _read_u32(data, hook.address, f"{profile.rom}.{hook.key}")
        if actual != hook.stock:
            raise AddressProfileError(
                f"{profile.rom}.{hook.key}: stock is {actual:#010x}, expected {hook.stock:#010x}"
            )
        previous = checked.setdefault(hook.address, hook.stock)
        if previous != hook.stock:
            raise AddressProfileError(f"{profile.rom}: conflicting stock hook at {hook.address:#x}")

    for item in profile.rolling_diagnostics:
        actual = _read_u32(data, item.pointer_address, f"{profile.rom}.{item.key}")
        if actual != 0xFFFFFFFF:
            raise AddressProfileError(f"{profile.rom}.{item.key}: diagnostic pointer is occupied")


def _validate_stock_can_anchors(profile: AddressProfile, data: bytes) -> None:
    can = profile.can_symbol_by_key
    if not can:
        return
    for key in (
        "feedback_config_record",
        "mailbox_record",
        "occupied_mailbox_record",
    ):
        address = can[f"{key}_address"]
        expected = can[f"{key}_value"] if key == "feedback_config_record" else can[f"{key}_stock"]
        actual = _read_u32(data, address, f"{profile.rom}.{key}")
        if actual != expected:
            raise AddressProfileError(
                f"{profile.rom}.{key}: stock is {actual:#010x}, expected {expected:#010x}"
            )

    actual_payload_base = _read_u32(
        data,
        can["feedback_payload_base_literal"],
        f"{profile.rom}.feedback_payload_base",
    )
    if actual_payload_base != can["feedback_payload_base"]:
        raise AddressProfileError(
            f"{profile.rom}.feedback_payload_base: stock is "
            f"{actual_payload_base:#010x}, expected "
            f"{can['feedback_payload_base']:#010x}"
        )


def _validate_stock_cruise_free(profile: AddressProfile, data: bytes) -> None:
    if profile.cruise_free is None:
        return
    cf_span = profile.cruise_free.rom
    cf_bytes = data[cf_span.start : cf_span.end]
    if cf_bytes != bytes([0xFF]) * cf_span.size:
        first = next(i for i, v in enumerate(cf_bytes) if v != 0xFF)
        raise AddressProfileError(
            f"{profile.rom}: cruise_free ROM is occupied at {cf_span.start + first:#x}"
        )
    symbols = profile.map_symbol_by_key
    for key in (
        "rpm_fine_address",
        "rpm_coarse_address",
        "app1_address",
        "app2_address",
    ):
        if symbols[key] % 2:
            raise AddressProfileError(
                f"{profile.rom}.{key}: word-accessed RAM address "
                f"{symbols[key]:#x} is not 2-byte aligned"
            )


def _validate_stock_eeprom_cold_boot(
    profile: AddressProfile,
    ee: EepromPersistenceProfile,
    data: bytes,
) -> None:
    if ee.startup_cold_return_pc == ee.startup_warm_return_pc:
        raise AddressProfileError(
            f"{profile.rom}: startup_cold_return_pc must differ from startup_warm_return_pc"
        )
    cold_call = ee.startup_cold_return_pc - 4
    if cold_call < 0 or cold_call + 4 > len(data) or cold_call % 2:
        raise AddressProfileError(
            f"{profile.rom}: invalid startup_cold_return_pc {ee.startup_cold_return_pc:#x}"
        )
    bsr_word = int.from_bytes(data[cold_call : cold_call + 2], "big")
    slot_word = int.from_bytes(data[cold_call + 2 : cold_call + 4], "big")
    if (bsr_word & 0xF000) != 0xB000 or slot_word != 0x0009:
        raise AddressProfileError(
            f"{profile.rom}: startup_cold_return_pc - 4 ({cold_call:#x}) "
            "is not a BSR/NOP cold-boot callsite"
        )
    disp = bsr_word & 0x0FFF
    if disp & 0x0800:
        disp -= 0x1000
    tramp = cold_call + 4 + disp * 2
    if tramp < 0 or tramp + 6 > len(data):
        raise AddressProfileError(f"{profile.rom}: cold-boot trampoline {tramp:#x} is outside ROM")
    t0 = int.from_bytes(data[tramp : tramp + 2], "big")
    t1 = int.from_bytes(data[tramp + 2 : tramp + 4], "big")
    t2 = int.from_bytes(data[tramp + 4 : tramp + 6], "big")
    if (t0 & 0xFF00) != 0xD200 or t1 != 0x422B or t2 != 0x0009:
        raise AddressProfileError(
            f"{profile.rom}: cold-boot trampoline at {tramp:#x} "
            "is not mov.l @(disp,pc),r2; jmp @r2; nop"
        )
    pool_addr = (tramp & ~3) + 4 + (t0 & 0xFF) * 4
    startup_hook = profile.map_hook_by_key["startup_initializer"]
    if pool_addr != startup_hook.address:
        raise AddressProfileError(
            f"{profile.rom}: cold-boot trampoline pool {pool_addr:#x} "
            f"differs from startup_initializer hook {startup_hook.address:#x}"
        )


def _validate_stock_eeprom(profile: AddressProfile, data: bytes) -> None:
    ee = profile.eeprom_persistence
    if ee is None:
        return
    ee_span = ee.rom
    ee_bytes = data[ee_span.start : ee_span.end]
    if ee_bytes != bytes([0xFF]) * ee_span.size:
        first = next(i for i, v in enumerate(ee_bytes) if v != 0xFF)
        raise AddressProfileError(
            f"{profile.rom}: eeprom_persistence ROM is occupied at {ee_span.start + first:#x}"
        )
    symbols = profile.map_symbol_by_key
    for sym_key, expected_word in (
        ("stock_sci2_acquire", ee.acquire_entry_word),
        ("stock_sci2_release", ee.release_entry_word),
    ):
        addr = symbols[sym_key]
        actual_word = int.from_bytes(data[addr : addr + 2], "big")
        if actual_word != expected_word:
            raise AddressProfileError(
                f"{profile.rom}.{sym_key}: entry word is {actual_word:#06x}, "
                f"expected {expected_word:#06x}"
            )
    _validate_stock_eeprom_cold_boot(profile, ee, data)


def validate_stock_profile(
    profile: AddressProfile, image: bytes | bytearray | memoryview
) -> AddressProfile:
    """Bind a profile to its exact stock image and verify every stock anchor."""
    data = bytes(image)
    if len(data) != profile.rom_size:
        raise AddressProfileError(
            f"{profile.rom}: image has {len(data)} bytes, expected {profile.rom_size}"
        )
    free = data[profile.free_rom.start : profile.free_rom.end]
    if free != bytes([0xFF]) * profile.free_rom.size:
        first = next(index for index, value in enumerate(free) if value != 0xFF)
        raise AddressProfileError(
            f"{profile.rom}: audited free ROM is occupied at {profile.free_rom.start + first:#x}"
        )

    _validate_stock_hooks_and_dids(profile, data)
    _validate_stock_can_anchors(profile, data)

    canonical = map_switching_layout.load_layout().family_by_key
    for key, source_key in _map_family_sources(profile).items():
        address = profile.map_family_by_key[key]
        size = canonical[source_key].byte_length
        if data[address : address + size] == bytes([0xFF]) * size:
            raise AddressProfileError(f"{profile.rom}.{key}: stock map is erased")
    if profile.ignition_unreferenced_routine is not None:
        _validate_unreferenced_routine(profile, data)
    _validate_stock_cruise_free(profile, data)
    _validate_stock_eeprom(profile, data)
    return profile
