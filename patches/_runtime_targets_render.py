"""Address mapping, source binding, and telemetry-table rendering for runtime targets."""

from __future__ import annotations

from pathlib import Path

from patches import can_telemetry_layout
from patches import can_telemetry_profile
from patches import map_switching_assembly
from patches import map_switching_layout
from patches import rom_address_profiles
from patches import runtime_bindings
from patches import target_symbols
from patches._runtime_targets_types import (
    BANK_PAGE_BYTES,
    BIT_MOVE_REACH,
    CAN_DYNAMIC_WINDOW_START,
    FIXED_PAGE_LOOP_END,
    NUMBER_RE,
    RuntimeTargetError,
    SH7059_CAN_DYNAMIC_WINDOW_START,
    VQ37_MAP_VARIANTS,
    ZERO_SHA256,
    _binding,
    _sha256,
    bit_moves,
    canonical_symbols,
    map_hook_keys,
)


def _add_mapping(mapping, source, target, context):
    previous = mapping.setdefault(source, target)
    if previous != target:
        raise RuntimeTargetError(
            f"{context}: {source:#010x} maps to both "
            f"{previous:#010x} and {target:#010x}"
        )


def _canonical_telemetry_fields():
    return tuple(can_telemetry_profile.load_manifest().fields)


def _address_mapping(profile):
    mapping = {}
    canonical_map = map_switching_layout.load_layout()
    canonical_can = can_telemetry_layout.load_layout()

    family_targets = profile.map_family_by_key
    if profile.map_variant == "dual-cvtc":
        family_keys = {
            family.key: (
                "intake_cvtc_target"
                if family.key == "exhaust_cvtc_target"
                else family.key
            )
            for family in canonical_map.families
        }
    else:
        family_keys = {
            "over_run_fuel_hold": "over_run_fuel_hold",
            "over_run_fuel_cut": "over_run_fuel_cut",
            "over_run_fuel_restore": "over_run_fuel_restore",
            "over_run_fuel_intermediate_restore": (
                "over_run_fuel_intermediate_restore"
            ),
            "high_octane_timing_state": "ignition_surface_hot",
            "high_detonation_timing_state": "ignition_surface_cold",
            "cold_idle_ignition_timing": "cold_idle_ignition_timing",
            "idle_ignition_timing": "idle_ignition_timing_default",
            "fuel_compensation_main": "fuel_compensation_main_default",
            "rev_limit_throttle_cut": "rev_limit_throttle_cut",
        }
    for family in canonical_map.families:
        target_key = family_keys.get(family.key)
        if target_key is None:
            continue
        _add_mapping(
            mapping,
            family.canonical_address,
            family_targets[target_key],
            f"{profile.rom}.map_families",
        )
    if profile.map_variant in VQ37_MAP_VARIANTS:
        _add_mapping(
            mapping,
            canonical_map.family_by_key[
                "exhaust_cvtc_target"
            ].canonical_address,
            family_targets["fuel_compensation_main_alternate"],
            f"{profile.rom}.fuel_compensation_main_alternate",
        )
        _add_mapping(
            mapping,
            canonical_map.family_by_key[
                "rev_limit_fuel_cut"
            ].canonical_address,
            family_targets["idle_ignition_timing_alternate"],
            f"{profile.rom}.idle_ignition_timing_alternate",
        )
    if "rev_limit_fuel_cut" in family_targets:
        _add_mapping(
            mapping,
            canonical_map.family_by_key[
                "rev_limit_fuel_cut"
            ].canonical_address
            + 8,
            family_targets["rev_limit_fuel_cut"] + 8,
            f"{profile.rom}.rev_limit_fuel_cut_tail",
        )

    map_hooks = profile.map_hook_by_key
    hook_keys = map_hook_keys(profile.rom)
    for hook in canonical_map.hooks:
        target_key = hook_keys.get(hook.address)
        if target_key is None:
            continue
        target = map_hooks[target_key]
        _add_mapping(mapping, hook.address, target.address, profile.rom)
        _add_mapping(mapping, hook.stock, target.stock, profile.rom)

    map_symbols = profile.map_symbol_by_key
    for key, source in canonical_symbols("map_switching").items():
        if key in map_symbols:
            _add_mapping(mapping, source, map_symbols[key], profile.rom)
    _add_mapping(
        mapping,
        canonical_map.feedback.payload_start,
        profile.can_symbol_by_key["feedback_payload_base"]
        + profile.can_symbol_by_key["feedback_payload_offset"],
        profile.rom,
    )
    _add_mapping(
        mapping,
        canonical_map.ram.reservation.start - 0x10,
        profile.injected_ram.start - 0x10,
        profile.rom,
    )

    if profile.capabilities.can_telemetry:
        can_hooks = profile.can_hook_by_key
        for hook in canonical_can.hooks:
            target = can_hooks[hook.key]
            _add_mapping(mapping, hook.address, target.address, profile.rom)
            _add_mapping(mapping, hook.stock, target.base, profile.rom)
        can_symbols = profile.can_symbol_by_key
        for key, source in canonical_symbols("can_telemetry").items():
            if key in can_symbols and key not in {"mailbox_index", "mailbox_mask"}:
                _add_mapping(mapping, source, can_symbols[key], profile.rom)

    target_sources = profile.telemetry_source_by_name
    for field_item in _canonical_telemetry_fields():
        if field_item.kind != "ecu_ram":
            continue
        target = target_sources.get(
            field_item.name, profile.telemetry_zero_source
        )
        if target is None:
            raise RuntimeTargetError(
                f"{profile.rom}: telemetry field {field_item.name} has no source"
            )
        for index in range(field_item.width):
            _add_mapping(
                mapping, field_item.source + index, target + index, profile.rom
            )
    return mapping


def _project_value(value, profile, mapping):
    if value in mapping:
        return mapping[value]
    if 0x000D2108 <= value < 0x000D6000:
        return value + profile.rom_delta
    if 0xFFFF5D00 <= value < 0xFFFF6000:
        return value + profile.ram_delta
    return value


def _render_harness_text(source, profile, mapping, overrides=None):
    """Rewrite canonical hex constants inside C test harness templates only.

    Shared SH-2E ``.s`` assembly sources use per-target ``.equ`` symbol headers
    from ``patches/target_symbols.py`` and are never regex-rewritten here.
    """
    overrides = overrides or {}

    def replace_number(match):
        value = int(match.group(0), 16)
        projected = overrides.get(
            value, _project_value(value, profile, mapping)
        )
        width = len(match.group(0)) - 2
        return f"0x{projected:0{width}X}"

    rendered = []
    for raw_line in source.splitlines():
        code, marker, comment = raw_line.partition("//")
        code = NUMBER_RE.sub(replace_number, code)
        rendered.append(code + (marker + comment if marker else ""))
    return "\n".join(rendered) + "\n"


def can_dynamic_window_overrides(profile):
    """Bind the dynamic telemetry window to the on-chip RAM of a layout."""
    if profile.family in rom_address_profiles.SH7059_FAMILIES:
        return {CAN_DYNAMIC_WINDOW_START: SH7059_CAN_DYNAMIC_WINDOW_START}
    return {}


def render_target_text(rom, source, overrides=None):
    """Render numeric target bindings in C test harness source text."""
    profile = rom_address_profiles.profile_for_rom(str(rom).upper())
    return _render_harness_text(
        source, profile, _address_mapping(profile), overrides
    )


def _read_source(name):
    return (Path(__file__).parent / name).read_text(encoding="utf-8")


def _bind_target_source(rom, source_name, *, equ_header=None):
    """Combine a target's ``.equ`` symbol header with a symbolic ``.s`` template."""
    header = (
        target_symbols.render_equ_header(rom)
        if equ_header is None
        else equ_header
    )
    return header + "\n" + _read_source(source_name)


def _replace_source_once(source, old, new, context):
    if source.count(old) != 1:
        raise RuntimeTargetError(f"{context}: canonical source differs")
    return source.replace(old, new)


def _move_field_bits(source, profile):
    """Move the bits of the one-bit fields that the layout of a ROM keeps in
    another bit than the canonical layout into their wire bits, after the
    fixed pages. The fixed page loop leaves r4 at the end of the fixed pages;
    the code that follows loads r0, r1 and T before it reads them."""
    context = "capture fixed page loop"
    moves = bit_moves(_binding(runtime_bindings.layout_of, profile.rom))
    if not moves:
        return _replace_source_once(
            source, FIXED_PAGE_LOOP_END, FIXED_PAGE_LOOP_END, context
        )
    manifest = can_telemetry_profile.load_manifest()
    if f"cmp/eq 0x{manifest.fixed_page_count:X},r0" not in FIXED_PAGE_LOOP_END:
        raise RuntimeTargetError(f"{context}: fixed page count differs")
    end = manifest.fixed_page_count * BANK_PAGE_BYTES
    reached = [move.byte for move in moves] + [
        move.configuration for move in moves if move.configuration is not None
    ]
    base = min(reached)
    if max(reached) - base > BIT_MOVE_REACH or not -128 <= base - end < 0:
        raise RuntimeTargetError(f"{context}: field is out of reach")
    lines = [
        "// Move the bits of the one-bit fields into their wire bits.",
        "mov r4,r1",
        f"add -0x{end - base:X},r1",
    ]
    for move in moves:
        offset = move.byte - base
        done = f"telemetry_bit_move_{move.field}_done"
        comment = (
            f"// Move bit {move.source} of {move.field} into wire bit "
            f"{move.wire}"
        )
        if move.configuration is not None:
            lines.extend((
                f"{comment} while the dynamic page carries its default row.",
                f"mov.b @(0x{move.configuration - base:X},r1),r0",
                "tst r0,r0",
                f"bf {done}",
            ))
        else:
            lines.append(f"{comment}.")
        distance = abs(move.source - move.wire)
        shift = "shlr" if move.source > move.wire else "shll"
        lines.extend((
            f"mov.b @(0x{offset:X},r1),r0",
            f"and 0x{1 << move.source:02X},r0",
            *[f"{shift}2 r0"] * (distance // 2),
            *[f"{shift} r0"] * (distance % 2),
            f"mov.b r0,@(0x{offset:X},r1)",
        ))
        if move.configuration is not None:
            lines.append(f"{done}:")
    return _replace_source_once(
        source,
        FIXED_PAGE_LOOP_END,
        FIXED_PAGE_LOOP_END + "\n".join(lines) + "\n",
        context,
    )


def _render_relocated_telemetry_tables(profile):
    """Generate the relocated 9x8 CAN telemetry source-pointer table directly."""
    manifest = can_telemetry_profile.load_manifest()
    delta = profile.rom_delta
    ram_delta = profile.ram_delta
    target_sources = profile.telemetry_source_by_name
    slot_addrs = {}
    for field_item in manifest.fields:
        if field_item.kind == "ecu_ram":
            base_addr = target_sources.get(
                field_item.name, profile.telemetry_zero_source
            )
            if base_addr is None:
                raise RuntimeTargetError(
                    f"{profile.rom}: telemetry field {field_item.name} has no source"
                )
        elif field_item.kind == "rom_configuration":
            base_addr = field_item.source + delta
        else:
            base_addr = field_item.source + ram_delta
        for index in range(field_item.width):
            slot_addrs[(field_item.frame, field_item.offset + index)] = (
                base_addr + index
            )
    lines = [
        f"// Relocated CAN Telemetry v3 source-pointer table for {profile.rom}.",
        f".org 0x{manifest.table_address + delta:08X}",
        "telemetry_frame_source_table:",
    ]
    for frame in manifest.frames:
        addrs = ", ".join(
            f"0x{slot_addrs[(frame.frame, off)]:08X}" for off in range(8)
        )
        lines.append(
            f"// Frame {frame.frame} (base+0x{frame.frame:X}, {frame.name}, "
            f"div={frame.rate_div}, phase={frame.phase})"
        )
        lines.append(f".long {addrs}")
    return "\n".join(lines) + "\n"


def _source_literals(source_texts, units):
    result = []
    for unit in units:
        parsed = map_switching_assembly.parse_source_text(
            source_texts[unit.key], unit.source,
            unit.span.start, unit.span.end,
        )
        literals = (
            {}
            if unit.key == "tables"
            else map_switching_assembly._long_literals(parsed)
        )
        result.append((unit.key, tuple(sorted(literals.items()))))
    return tuple(result)


def _projected_unit(unit, source, start, end, regions, payloads):
    parsed = map_switching_assembly.parse_source_text(
        source, unit.source, start, end
    )
    blob = None if payloads is None else payloads.get(unit.key)
    return map_switching_layout.AssemblyUnit(
        key=unit.key,
        source=unit.source,
        span=map_switching_layout.AddressRange(
            start, end, f"assembly.{unit.key}"
        ),
        fill=unit.fill,
        language=unit.language,
        expected_sha256=ZERO_SHA256 if blob is None else _sha256(blob),
        instruction_count=parsed.instruction_count,
        data_bytes=parsed.data_bytes,
        code_regions=tuple(regions),
    )


def _shift_range(item, delta):
    return map_switching_layout.AddressRange(
        item.start + delta, item.end + delta, item.key
    )
