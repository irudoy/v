"""Per-layer endpoint coherence validators and layer strippers."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from patches import can_telemetry
from patches import jk08a_checksums as canonical_checksums
from patches import launch_control
from patches import live_tuning
from patches import live_tuning_assembly
from patches import live_tuning_compose
from patches import map_switching_assembly
from patches import map_switching_compose
from patches import map_switching_cruise_free
from patches import map_switching_eeprom
from patches import rom_checksums
from patches import rotational_idle
from patches._runtime_endpoints_catalog import (
    CRUISE_FREE_HOOK_KEYS,
    CRUISE_FREE_UNIT_KEYS,
    EEPROM_HOOK_KEYS,
    EEPROM_UNIT_KEYS,
    EndpointError,
    HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM,
    HISTORICAL_FEEDBACK_ENGINE_SHA256,
    HISTORICAL_FEEDBACK_FRAME_COUNTS,
    HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS,
    HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS,
    LEGACY_JK08A_MAP_UNITS_SHA256,
    LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256,
    LIVE_TUNING_LOWER_LAYER_HOOK_KEYS,
    LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS,
    _erased,
    _expected_pointer_table,
    historical_endpoints,
    read_integer,
    sha256,
)
from patches._runtime_endpoints_historical import (
    _matches_historical,
    configuration_record,
)


def require_coherent_rolling_endpoint(
    source, layout, payloads, context, rom, *, alternate_stock_hooks=None
):
    """Accept only an absent, current, or registered historical endpoint of
    the ROM."""
    expected_units = set(layout.assembly_unit_by_key)
    if set(payloads) != expected_units:
        raise EndpointError(
            "internal Rolling Launch payload set differs from the layout"
        )

    unit_bytes = {
        unit.key: source[unit.span.start : unit.span.end]
        for unit in layout.assembly_units
    }
    hook_values = {
        hook.key: read_integer(
            source, hook.address, hook.width, layout.byte_order
        )
        for hook in layout.hooks
    }
    did_values = {
        item.did: read_integer(
            source, item.pointer_address, 4, layout.byte_order
        )
        for item in layout.diagnostics
    }
    configuration = configuration_record(source, layout, "current")

    claimed_erased = all(
        source[span.start : span.end] == bytes([0xFF]) * span.size
        for span in layout.claimed_rom_ranges
    )
    hooks_stock = all(
        hook_values[hook.key] == hook.stock
        or (
            alternate_stock_hooks is not None
            and hook_values[hook.key] == alternate_stock_hooks.get(hook.address)
        )
        for hook in layout.hooks
    )
    dids_stock = all(
        did_values[item.did] == item.stock for item in layout.diagnostics
    )
    # The stock words that the removed fuel path replaced hold their stock
    # values in the absent and the current state alike.
    words_restored = all(
        read_integer(source, item.address, item.width, layout.byte_order)
        == item.value
        for item in layout.restored_words
    )
    if claimed_erased and hooks_stock and dids_stock and words_restored:
        return "absent"

    hooks_current = all(
        hook_values[hook.key] == hook.replacement for hook in layout.hooks
    )
    dids_current = all(
        did_values[item.did] == item.target for item in layout.diagnostics
    )
    if hooks_current and dids_current:
        # The current runtime keeps its retired records and removed code
        # erased.
        current_units = all(
            unit_bytes[unit.key] == payloads[unit.key]
            for unit in layout.assembly_units
        ) and all(
            _erased(source, span)
            for span in (
                *layout.retired_configuration_spans, *layout.erased_rom_ranges
            )
        ) and words_restored
        try:
            current_configuration = launch_control.Calibration.from_bytes(
                configuration
            ).is_valid()
            current_efficiency = launch_control.EfficiencyTable.from_bytes(
                source[layout.efficiency.start : layout.efficiency.end]
            ).is_valid()
        except (TypeError, ValueError):
            current_configuration = False
            current_efficiency = False
        if current_units and current_configuration and current_efficiency:
            return "current"

    for endpoint in historical_endpoints(rom):
        if _matches_historical(
            source, layout, endpoint, alternate_stock_hooks=alternate_stock_hooks
        ):
            return endpoint.key

    raise EndpointError(
        f"{context}: partial or unknown Rolling Launch state"
    )


def require_coherent_telemetry_endpoint(
    source, layout, payloads, context, launch_layout=None, rom=None
):
    """Accept an absent or current CAN telemetry endpoint."""
    if layout is None:
        return "absent"
    expected_units = set(layout.assembly_unit_by_key)
    if set(payloads) != expected_units:
        raise EndpointError(
            "internal CAN telemetry payload set differs from the layout"
        )

    erased_units = all(
        source[unit.span.start : unit.span.end]
        == bytes([0xFF]) * unit.span.size
        for unit in layout.assembly_units
    )
    current_units = all(
        source[unit.span.start : unit.span.end] == payloads[unit.key]
        for unit in layout.assembly_units
    )
    configuration = source[
        layout.configuration.start : layout.configuration.end
    ]
    configuration_erased = (
        configuration == bytes([0xFF]) * layout.configuration.size
    )
    reserve_erased = (
        source[layout.reserved_rom.start : layout.reserved_rom.end]
        == bytes([0xFF]) * layout.reserved_rom.size
    )
    hook_values = {
        hook.key: read_integer(
            source, hook.address, hook.width, layout.byte_order
        )
        for hook in layout.hooks
    }
    lower_hook_values = {}
    if launch_layout is not None:
        lower_hook_values = {
            hook.address: hook.stock for hook in launch_layout.hooks
        }

    def hook_is_lower(hook):
        allowed = {hook.stock}
        if hook.address in lower_hook_values:
            allowed.add(lower_hook_values[hook.address])
        return hook_values[hook.key] in allowed

    hooks_stock = all(hook_is_lower(hook) for hook in layout.hooks)
    hooks_current = all(
        hook_values[hook.key] == hook.replacement for hook in layout.hooks
    )
    record_start = layout.mailbox_record_address
    mailbox_record = source[record_start : record_start + 4]
    stock_mailbox_record = layout.mailbox_record_stock.to_bytes(
        4, layout.byte_order
    )
    if all((
        erased_units,
        configuration_erased,
        reserve_erased,
        hooks_stock,
        mailbox_record == stock_mailbox_record,
    )):
        return "absent"

    try:
        model = can_telemetry.Configuration.from_bytes(configuration)
        configuration_current = model.to_bytes() == configuration
    except (TypeError, ValueError):
        model = None
        configuration_current = False
    if all((
        current_units,
        configuration_current,
        reserve_erased,
        hooks_current,
        model is not None and mailbox_record == model.mailbox_record(),
    )):
        return "current"

    raise EndpointError(f"{context}: partial or unknown CAN telemetry state")


def strip_telemetry_endpoint(
    source, layout, state, checksum_layout=None
):
    """Restore the exact lower-layer bytes used by endpoint validation."""
    if state == "absent" or layout is None:
        return bytes(source)
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    if state != "current":
        raise EndpointError(f"unsupported CAN telemetry endpoint {state!r}")
    data = bytearray(source)
    for unit in layout.assembly_units:
        data[unit.span.start : unit.span.end] = (
            bytes([0xFF]) * unit.span.size
        )
    data[layout.configuration.start : layout.configuration.end] = (
        bytes([0xFF]) * layout.configuration.size
    )
    for hook in layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
            hook.width, layout.byte_order
        )
    start = layout.mailbox_record_address
    data[start : start + 4] = layout.mailbox_record_stock.to_bytes(
        4, layout.byte_order
    )
    return bytes(rom_checksums.recalculate(data, checksum_layout))


def require_complete_map_endpoint(
    source,
    map_layout,
    launch_layout,
    map_payloads,
    launch_payloads,
    context,
    rom,
):
    """Accept one current or pre-cruise-free map endpoint with an optional
    Rolling Launch layer."""
    legacy_pre_cf = False
    legacy_pre_eeprom = False
    if map_layout.cruise_free is not None:
        cf_span = map_layout.cruise_free.config
        if _erased(source, cf_span):
            legacy_pre_cf = True
        else:
            record = bytes(source[cf_span.start : cf_span.end])
            try:
                decoded = map_switching_cruise_free.CruiseFreeConfig.from_bytes(
                    record
                )
                valid_cfg = decoded.is_valid() and decoded.to_bytes() == record
            except (TypeError, ValueError):
                valid_cfg = False
            if not valid_cfg:
                raise EndpointError(
                    f"{context}: partial or unknown patch state; "
                    "cruise-free configuration record is invalid"
                )
    if map_layout.eeprom_persistence is not None:
        ee_span = map_layout.eeprom_persistence.config
        if _erased(source, ee_span):
            legacy_pre_eeprom = True
        else:
            if legacy_pre_cf:
                raise EndpointError(
                    f"{context}: partial or unknown patch state; "
                    "EEPROM persistence config without cruise-free config"
                )
            ee_record = bytes(source[ee_span.start : ee_span.end])
            try:
                decoded_ee = (
                    map_switching_eeprom.EepromPersistenceConfig.from_bytes(
                        ee_record
                    )
                )
                valid_ee = (
                    decoded_ee.is_valid() and decoded_ee.to_bytes() == ee_record
                )
            except (TypeError, ValueError):
                valid_ee = False
            if not valid_ee:
                raise EndpointError(
                    f"{context}: partial or unknown patch state; "
                    "EEPROM persistence configuration record is invalid"
                )

    historical_cf_pair = False
    if not legacy_pre_cf and map_layout.cruise_free is not None:
        allowed_pairs = HISTORICAL_CRUISE_FREE_PAIRS_BY_ROM.get(rom)
        if allowed_pairs:
            cf_sel = map_layout.assembly_unit_by_key["cruise_free_selector"]
            cf_fb = map_layout.assembly_unit_by_key["cruise_free_feedback"]
            pair = (
                sha256(source[cf_sel.span.start : cf_sel.span.end]),
                sha256(source[cf_fb.span.start : cf_fb.span.end]),
            )
            historical_cf_pair = pair in allowed_pairs

    for unit in map_layout.assembly_units:
        actual = source[unit.span.start : unit.span.end]
        if historical_cf_pair and unit.key in CRUISE_FREE_UNIT_KEYS:
            continue
        if legacy_pre_cf:
            if unit.key in CRUISE_FREE_UNIT_KEYS | EEPROM_UNIT_KEYS:
                if not _erased(source, unit.span):
                    raise EndpointError(
                        f"{context}: partial or unknown patch state; "
                        f"map unit {unit.key} differs"
                    )
                continue
            if unit.key in LEGACY_JK08A_MAP_UNITS_SHA256:
                if sha256(actual) in LEGACY_JK08A_MAP_UNITS_SHA256[unit.key]:
                    continue
                raise EndpointError(
                    f"{context}: partial or unknown patch state; "
                    f"map unit {unit.key} differs"
                )
        elif legacy_pre_eeprom:
            if unit.key in EEPROM_UNIT_KEYS:
                if not _erased(source, unit.span):
                    raise EndpointError(
                        f"{context}: partial or unknown patch state; "
                        f"map unit {unit.key} differs"
                    )
                continue
            if unit.key == "startup_wrapper":
                if sha256(actual) == LEGACY_PRE_EEPROM_STARTUP_WRAPPER_SHA256:
                    continue
                raise EndpointError(
                    f"{context}: partial or unknown patch state; "
                    f"map unit {unit.key} differs"
                )
        expected = map_switching_compose.endpoint_unit_bytes(
            map_layout, map_payloads, unit
        )
        if actual != expected and unit.key == "cruise_feedback_engine":
            offset = (
                map_layout.feedback.phase_counts_address - unit.span.start
            )
            historical = []
            for on_frames, off_frames in HISTORICAL_FEEDBACK_FRAME_COUNTS:
                candidate = bytearray(expected)
                candidate[offset : offset + 2] = bytes(
                    (on_frames, off_frames)
                )
                historical.append(bytes(candidate))
            if (
                actual in historical
                or (
                    map_layout.cruise_free is None
                    and sha256(actual) in HISTORICAL_FEEDBACK_ENGINE_SHA256
                )
            ):
                continue
        if actual != expected:
            raise EndpointError(
                f"{context}: partial or unknown patch state; "
                f"map unit {unit.key} differs"
            )

    # A Rolling Launch layer may own a map hook word: the current layer with
    # its replacement, or a registered historical endpoint with its value.
    rolling_hook_values = {}
    if launch_layout is not None:
        for hook in launch_layout.hooks:
            rolling_hook_values.setdefault(hook.address, set()).add(
                hook.replacement
            )
        for endpoint in historical_endpoints(rom):
            for hook in endpoint.hooks:
                rolling_hook_values.setdefault(hook.address, set()).add(
                    hook.value
                )
    for hook in map_layout.hooks:
        actual = read_integer(
            source, hook.address, hook.width, map_layout.byte_order
        )
        if (
            (legacy_pre_cf and hook.key in CRUISE_FREE_HOOK_KEYS | EEPROM_HOOK_KEYS)
            or (legacy_pre_eeprom and hook.key in EEPROM_HOOK_KEYS)
        ):
            if actual != hook.stock:
                raise EndpointError(
                    f"{context}: partial or unknown patch state; "
                    f"map hook {hook.key} is {actual:#x}"
                )
            continue
        allowed = {hook.replacement} | rolling_hook_values.get(
            hook.address, set()
        )
        if actual not in allowed:
            raise EndpointError(
                f"{context}: partial or unknown patch state; "
                f"map hook {hook.key} is {actual:#x}"
            )

    for family in map_layout.families:
        start = family.pointer_table
        expected = _expected_pointer_table(map_layout, family)
        actual = source[start : start + len(expected)]
        if actual != expected:
            raise EndpointError(
                f"{context}: partial or unknown patch state; "
                f"pointer table {family.key} differs"
            )

    if launch_layout is None:
        if launch_payloads:
            raise EndpointError(
                "disabled Rolling Launch has unexpected payloads"
            )
        return "current"
    alternate_stock_hooks = (
        {
            hook.address: hook.stock
            for hook in map_layout.hooks
            if hook.key in CRUISE_FREE_HOOK_KEYS
        }
        if legacy_pre_cf
        else None
    )
    return require_coherent_rolling_endpoint(
        source,
        launch_layout,
        launch_payloads,
        context,
        rom,
        alternate_stock_hooks=alternate_stock_hooks,
    )


def require_coherent_rotational_idle_endpoint(
    source, layout, payloads, context
):
    """Classify the optional Rotational Idle layer as 'absent', 'current', or a
    registered historical endpoint key."""
    erased_units = all(_erased(source, unit.span) for unit in layout.assembly_units)
    current_units = all(
        source[unit.span.start : unit.span.end] == payloads[unit.key]
        for unit in layout.assembly_units
    )
    configuration = source[layout.configuration.start : layout.configuration.end]
    configuration_erased = _erased(source, layout.configuration)
    reserve_erased = _erased(source, layout.reserved_rom)
    hook_values = {
        hook.key: read_integer(source, hook.address, hook.width, layout.byte_order)
        for hook in layout.hooks
    }
    hooks_none_replacement = all(
        hook_values[hook.key] != hook.replacement for hook in layout.hooks
    )
    hooks_current = all(
        hook_values[hook.key] == hook.replacement for hook in layout.hooks
    )
    did_values = {
        diag.did: read_integer(source, diag.pointer_address, 4, layout.byte_order)
        for diag in layout.diagnostics
    }
    dids_stock = all(
        did_values[diag.did] == diag.stock for diag in layout.diagnostics
    )
    dids_current = all(
        did_values[diag.did] == diag.target for diag in layout.diagnostics
    )
    if all((
        erased_units,
        configuration_erased,
        reserve_erased,
        hooks_none_replacement,
        dids_stock,
    )):
        return "absent"

    try:
        model = rotational_idle.Calibration.from_bytes(configuration)
        configuration_current = model.is_valid() and model.to_bytes() == configuration
    except (TypeError, ValueError):
        configuration_current = False
    if all((
        current_units,
        configuration_current,
        reserve_erased,
        hooks_current,
        dids_current,
    )):
        return "current"

    if all((configuration_current, reserve_erased, dids_current)):
        unit_digests = {
            unit.key: sha256(source[unit.span.start : unit.span.end])
            for unit in layout.assembly_units
        }
        for key, expected_digests in HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS.items():
            if unit_digests != expected_digests:
                continue
            stock_hooks = HISTORICAL_ROTATIONAL_IDLE_STOCK_HOOKS.get(key, frozenset())
            hooks_match = all(
                hook_values[hook.key]
                == (hook.stock if hook.key in stock_hooks else hook.replacement)
                for hook in layout.hooks
            )
            if hooks_match:
                return key

    raise EndpointError(f"{context}: partial or unknown Rotational Idle state")


def strip_rotational_idle_endpoint(
    source, layout, state, checksum_layout=None
):
    """Restore the exact lower-layer bytes below the Rotational Idle layer."""
    if state == "absent":
        return bytes(source)
    if state != "current" and state not in HISTORICAL_ROTATIONAL_IDLE_ENDPOINTS:
        raise EndpointError(f"unsupported Rotational Idle endpoint {state!r}")
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    data = bytearray(source)
    for unit in layout.assembly_units:
        data[unit.span.start : unit.span.end] = bytes([0xFF]) * unit.span.size
    data[layout.configuration.start : layout.configuration.end] = (
        bytes([0xFF]) * layout.configuration.size
    )
    for hook in layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
            hook.width, layout.byte_order
        )
    for diag in layout.diagnostics:
        data[diag.pointer_address : diag.pointer_address + 4] = diag.stock.to_bytes(
            4, layout.byte_order
        )
    return bytes(rom_checksums.recalculate(data, checksum_layout))


@lru_cache(maxsize=None)
def _parsed_live_tuning_wrappers(source_name, start, end):
    return map_switching_assembly.parse_source(
        Path(__file__).resolve().parent / source_name,
        start,
        end,
    )


def require_coherent_live_tuning_endpoint(
    source, lt_layout, lt_payloads, context="image"
):
    """Classify the optional Live Tuning layer as 'absent' or 'current'."""
    if lt_layout is None:
        return "absent"
    expected_units = set(lt_layout.assembly_unit_by_key)
    if lt_payloads is None or set(lt_payloads) != expected_units:
        raise EndpointError(
            "internal Live Tuning payload set differs from the layout"
        )

    owned_erased = _erased(source, lt_layout.owned_rom)
    hook_values = {
        hook.key: read_integer(
            source, hook.address, hook.width, lt_layout.byte_order
        )
        for hook in lt_layout.hooks
    }
    lower_layer_hook_keys = (
        LIVE_TUNING_STANDALONE_CAN_LOWER_LAYER_HOOK_KEYS
        if lt_layout.standalone_can
        else LIVE_TUNING_LOWER_LAYER_HOOK_KEYS
    )
    hooks_absent = all(
        hook_values[hook.key] != hook.replacement
        if hook.key in lower_layer_hook_keys
        else hook_values[hook.key] == hook.stock
        for hook in lt_layout.hooks
    )
    if owned_erased and hooks_absent:
        return "absent"

    current_units = all(
        source[unit.span.start : unit.span.end] == lt_payloads[unit.key]
        for unit in lt_layout.assembly_units
    )
    configuration = bytes(
        source[lt_layout.configuration.start : lt_layout.configuration.end]
    )
    scalar_table = bytes(
        source[lt_layout.scalar_table.start : lt_layout.scalar_table.end]
    )
    reserve_erased = _erased(source, lt_layout.reserved_rom)
    hooks_current = all(
        hook_values[hook.key] == hook.replacement for hook in lt_layout.hooks
    )
    try:
        model = live_tuning.decode_config(configuration)
        live_tuning.require_structural_config_for_rom(lt_layout.rom, model)
        configuration_current = (
            live_tuning.encode_config(model) == configuration
        )
    except (TypeError, ValueError):
        configuration_current = False
    scalar_table_current = scalar_table == live_tuning.encode_scalar_table(
        live_tuning.static_scalars_for_rom(lt_layout.rom)
    )
    if lt_layout.standalone_can:
        try:
            live_tuning_compose._validate_standalone_can_ids(source, lt_layout)
            wrappers_unit = lt_layout.assembly_unit_by_key["wrappers"]
            parsed_wrappers = _parsed_live_tuning_wrappers(
                wrappers_unit.source,
                wrappers_unit.span.start,
                wrappers_unit.span.end,
            )
            live_tuning_assembly.validate_standalone_can_literals(
                lt_layout,
                parsed_wrappers,
                bytes(source[wrappers_unit.span.start : wrappers_unit.span.end]),
            )
            standalone_can_current = True
        except (KeyError, ValueError):
            standalone_can_current = False
    else:
        standalone_can_current = True
    if all((
        current_units,
        configuration_current,
        scalar_table_current,
        reserve_erased,
        hooks_current,
        standalone_can_current,
    )):
        return "current"

    raise EndpointError(f"{context}: partial or unknown Live Tuning state")


def strip_live_tuning_endpoint(
    source, lt_layout, state, checksum_layout=None
):
    """Restore the exact lower-layer bytes below the Live Tuning layer."""
    if state == "absent" or lt_layout is None:
        return bytes(source)
    if state != "current":
        raise EndpointError(f"unsupported Live Tuning endpoint {state!r}")
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    data = bytearray(source)
    data[lt_layout.owned_rom.start : lt_layout.owned_rom.end] = (
        bytes([0xFF]) * lt_layout.owned_rom.size
    )
    for hook in lt_layout.hooks:
        data[hook.address : hook.address + hook.width] = hook.stock.to_bytes(
            hook.width, lt_layout.byte_order
        )
    return bytes(rom_checksums.recalculate(data, checksum_layout))
