"""Historical Rolling Launch configuration decoding and footprint matching."""

from __future__ import annotations

import struct
from itertools import pairwise
from typing import TYPE_CHECKING

from patches._runtime_endpoints_catalog import (
    HISTORICAL_MODE_NAMES,
    HISTORICAL_ROLLING_DIDS,
    EndpointError,
    _byte_order,
    _historical_rolling_offsets,
    historical_endpoint,
    read_integer,
    sha256,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from patches._runtime_endpoints_catalog import RollingEndpointSignature
    from patches._runtime_targets_types import RuntimeTarget
    from patches.can_telemetry import can_telemetry_layout
    from patches.launch_control import launch_control_layout
    from patches.map_switching import map_switching_layout

HISTORICAL_SCHEMA_FORMATS = {
    1: ">H8B6H5sBHH",
    2: ">H8B6H5sBHH",
    3: ">H8B3H2B2H5sBHH",
}
# The 40-byte head of the schema 4 and 5 records. The word at +0x16 holds the
# integral gain of schema 4 and a reserved zero of schema 5, whose five
# 6-byte map slots and end marker follow the head.
SPEED_HOLD_HEAD_FORMAT = ">H6B4HhBB3H2B3H2B2H"
SPEED_HOLD_HEAD_FIELDS = (
    "magic",
    "schema_version",
    "mode",
    "enable_mask",
    "options",
    "coolant_min",
    "coolant_max",
    "min_speed",
    "max_speed",
    "min_rpm_native",
    "min_pedal",
    "target_speed_offset",
    "window_width",
    "window_top",
    "u_rate_limit",
    "gain_word",
    "integrator_limit",
    "abort_above",
    "abort_below",
    "rpm_ceiling_offset_native",
    "run_timeout_ticks",
    "rearm_ticks",
    "speed_frame_age_limit",
    "rpm_ceiling_hysteresis_native",
    "magic_inverse",
    "end_marker",
)
SPEED_HOLD_SLOT_FORMAT = "hBBH"
SPEED_HOLD_SLOT_FIELDS = (
    "integral_gain",
    "max_trim",
    "floor_command",
    "trim_efficiency",
)
SPEED_HOLD_SLOT_COUNT = 5
SPEED_HOLD_SCHEMA_FORMATS = {
    4: SPEED_HOLD_HEAD_FORMAT,
    5: SPEED_HOLD_HEAD_FORMAT + SPEED_HOLD_SLOT_FORMAT * SPEED_HOLD_SLOT_COUNT + "H",
}
# Mode names and limits of the schema 4 and 5 records.
SPEED_HOLD_MODE_NAMES = ("observe", "hold")
SPEED_HOLD_TRIM_MAX = 40
SPEED_HOLD_U_ONE = 1000
SPEED_HOLD_FRAME_AGE_LIMIT_MAX = 254

HISTORICAL_RL_MAGIC = 0x524C
HISTORICAL_RL_MAGIC_INVERSE = 0xADB3
HISTORICAL_RL_END_MARKER = 0xA55A
HISTORICAL_RL_SLOT_COUNT = 5


def _speed_hold_fields(
    configuration: bytes | bytearray | memoryview,
    schema_version: int,
) -> tuple[dict[str, int], tuple[dict[str, int], ...]] | None:
    """Return the named values of a schema 4 or 5 record, or None when its
    size or format differs."""
    try:
        values = struct.unpack(SPEED_HOLD_SCHEMA_FORMATS[schema_version], bytes(configuration))
    except (TypeError, struct.error):
        return None
    head_len = len(SPEED_HOLD_HEAD_FIELDS)
    head = {
        name: int(value)
        for name, value in zip(SPEED_HOLD_HEAD_FIELDS, values[:head_len], strict=True)
    }
    if schema_version == 4:
        return head, ()
    slot_size = len(SPEED_HOLD_SLOT_FIELDS)
    slots = tuple(
        {
            name: int(value)
            for name, value in zip(
                SPEED_HOLD_SLOT_FIELDS, values[start : start + slot_size], strict=True
            )
        }
        for start in range(
            head_len,
            head_len + slot_size * SPEED_HOLD_SLOT_COUNT,
            slot_size,
        )
    )
    head["slot_end_marker"] = int(values[-1])
    return head, slots


def _speed_hold_record_is_valid(
    configuration: bytes | bytearray | memoryview,
    schema_version: int,
) -> bool:
    parsed = _speed_hold_fields(configuration, schema_version)
    if parsed is None:
        return False
    head, slots = parsed
    gain_word = 0 <= head["gain_word"] <= 0x7FFF if schema_version == 4 else head["gain_word"] == 0
    common = all(
        (
            head["magic"] == HISTORICAL_RL_MAGIC,
            head["schema_version"] == schema_version,
            0 <= head["mode"] < len(SPEED_HOLD_MODE_NAMES),
            0 <= head["enable_mask"] <= 0x1F,
            head["options"] == 0,
            0 <= head["coolant_min"] <= head["coolant_max"] <= 0xFF,
            head["min_speed"] == 0
            or head["max_speed"] == 0
            or head["min_speed"] <= head["max_speed"],
            0 < head["min_rpm_native"] <= 0xFFFF,
            0 < head["abort_above"] <= 0xFF,
            0 < head["abort_below"] <= 0xFF,
            -head["abort_above"] < head["target_speed_offset"] < head["abort_below"],
            0 < head["window_width"] <= 0xFF,
            0 < head["u_rate_limit"] <= SPEED_HOLD_U_ONE,
            gain_word,
            0 <= head["integrator_limit"] <= SPEED_HOLD_U_ONE,
            0 < head["rpm_ceiling_offset_native"] <= 0xFFFF,
            0 < head["run_timeout_ticks"] <= 0x7FFF,
            0 < head["rearm_ticks"] <= 0x7FFF,
            0 < head["speed_frame_age_limit"] <= SPEED_HOLD_FRAME_AGE_LIMIT_MAX,
            0
            < head["rpm_ceiling_hysteresis_native"]
            <= min(0xFF, head["rpm_ceiling_offset_native"]),
            head["magic_inverse"] == HISTORICAL_RL_MAGIC_INVERSE,
            head["end_marker"] == HISTORICAL_RL_END_MARKER,
        )
    )
    if schema_version == 4:
        return common
    return (
        common
        and head["slot_end_marker"] == HISTORICAL_RL_END_MARKER
        and all(
            0 <= slot["integral_gain"] <= 0x7FFF
            and 0 <= slot["max_trim"] <= SPEED_HOLD_TRIM_MAX
            and 0 < slot["trim_efficiency"] <= SPEED_HOLD_U_ONE
            and (slot["max_trim"] != 0 or slot["trim_efficiency"] == SPEED_HOLD_U_ONE)
            for slot in slots
        )
    )


def historical_configuration_fields(
    configuration: bytes | bytearray | memoryview,
    schema_version: int,
) -> dict[str, object]:
    """Return the named settings of a valid historical Rolling Launch record,
    which the current profile schema cannot express."""
    if not historical_configuration_is_valid(configuration, schema_version):
        raise EndpointError(f"no valid schema {schema_version} Rolling Launch record")
    if schema_version in SPEED_HOLD_SCHEMA_FORMATS:
        parsed = _speed_hold_fields(configuration, schema_version)
        if parsed is None:
            raise EndpointError(f"no valid schema {schema_version} Rolling Launch record")
        head, slots = parsed
        fields: dict[str, object] = {
            name: value
            for name, value in head.items()
            if name
            not in (
                "magic",
                "schema_version",
                "magic_inverse",
                "end_marker",
                "slot_end_marker",
                "options",
                "gain_word",
            )
        }
        fields["mode"] = SPEED_HOLD_MODE_NAMES[head["mode"]]
        if schema_version == 4:
            fields["integral_gain"] = head["gain_word"]
        else:
            fields["slots"] = slots
        return fields
    values = struct.unpack(HISTORICAL_SCHEMA_FORMATS[schema_version], bytes(configuration))
    fields = {
        "mode": HISTORICAL_MODE_NAMES[values[2]],
        "enable_mask": values[3],
        "coolant_min": values[5],
        "coolant_max": values[6],
        "min_speed": values[7],
    }
    if schema_version == 3:
        fields.update(
            {
                "retard_ramp_native": values[8],
                "min_rpm_native": values[9],
                "min_pedal": values[10],
                "rpm_offset_native": values[11],
                "min_hysteresis_native": values[12],
                "max_hysteresis_native": values[13],
                "run_timeout_ticks": values[14],
                "rearm_ticks": values[15],
                "target_commands": tuple(values[16]),
                "hysteresis_ratio_tenths": values[17],
            }
        )
        return fields
    fields.update(
        {
            ("speed_padding" if schema_version == 1 else "retard_ramp_native"): values[8],
            "min_rpm_native": values[9],
            "min_pedal": values[10],
            "rpm_offset_native": values[11],
            "hysteresis_native": values[12],
            "run_timeout_ticks": values[13],
            "rearm_ticks": values[14],
            "target_commands": tuple(values[15]),
        }
    )
    return fields


def historical_configuration_is_valid(
    configuration: bytes | bytearray | memoryview,
    schema_version: int,
) -> bool:
    """Check a historical record against the contract of its schema."""
    if schema_version in SPEED_HOLD_SCHEMA_FORMATS:
        return _speed_hold_record_is_valid(configuration, schema_version)
    if schema_version not in HISTORICAL_SCHEMA_FORMATS:
        raise EndpointError("internal historical Rolling Launch schema is unsupported")
    try:
        values = struct.unpack(HISTORICAL_SCHEMA_FORMATS[schema_version], bytes(configuration))
        options = int(values[4])
    except (TypeError, ValueError, struct.error):
        return False
    common = all(
        (
            values[0] == HISTORICAL_RL_MAGIC,
            values[1] == schema_version,
            0 <= values[2] < len(HISTORICAL_MODE_NAMES),
            0 <= values[3] <= 0x1F,
            options == 0,
            0 <= values[5] <= values[6] <= 0xFF,
            0 < values[9] <= 0xFFFF,
            values[-2] == HISTORICAL_RL_MAGIC_INVERSE,
            values[-1] == HISTORICAL_RL_END_MARKER,
        )
    )
    if schema_version == 3:
        return all(
            (
                common,
                0 < values[8] <= 0xFF,
                0 < values[11] <= 0xFFFF,
                0 < values[12] <= values[13] <= 0xFF,
                values[13] < values[11],
                values[8] <= values[11],
                0 < values[14] <= 0x7FFF,
                0 < values[15] <= 0x7FFF,
                len(values[16]) == HISTORICAL_RL_SLOT_COUNT,
                all(110 <= value <= 117 for value in values[16]),
                0 < values[17] <= 0xFF,
            )
        )
    common = all(
        (
            common,
            0 < values[11] <= 0xFFFF,
            0 < values[12] < values[9],
            0 < values[13] <= 0x7FFF,
            0 < values[14] <= 0x7FFF,
            len(values[15]) == HISTORICAL_RL_SLOT_COUNT,
            all(110 <= value <= 117 for value in values[15]),
            values[16] == 0,
        )
    )
    if schema_version == 1:
        return bool(common and 0 < values[7] <= 0xFF and values[8] == 0)
    return all(
        (
            common,
            0 <= values[7] <= 0xFF,
            0 < values[8] <= 0xFF,
            values[12] < values[8] <= values[11],
        )
    )


def configuration_record(
    source: bytes | bytearray | memoryview,
    layout: launch_control_layout.Layout,
    state: str,
) -> bytes:
    """Return the Rolling Launch record of an endpoint state: the current
    record, or the record in the span of a historical endpoint."""
    span = layout.configuration if state == "current" else historical_endpoint(state).record
    return bytes(source[span.start : span.end])


def require_valid_signature(endpoint: RollingEndpointSignature) -> None:
    """Check that a signature names each unit, hook and DID of its own
    addresses once, with lowercase SHA-256 text, and that its writes do not
    overlap."""
    spans = {key for key, _start, _end in endpoint.addresses.unit_spans}
    words = {key for key, _address, _width in endpoint.addresses.hook_words}
    unit_keys = [key for key, _digest in endpoint.unit_sha256]
    hook_keys = [key for key, _value in endpoint.hook_values]
    published = (
        HISTORICAL_ROLLING_DIDS if endpoint.published_dids is None else endpoint.published_dids
    )
    valid = all(
        (
            endpoint.roms,
            len(set(unit_keys)) == len(unit_keys),
            len(set(hook_keys)) == len(hook_keys),
            set(unit_keys) <= spans,
            set(hook_keys) <= words,
            set(published) <= {did for did, _pointer, _target in endpoint.addresses.did_slots},
            all(
                len(digest) == 64 and all(character in "0123456789abcdef" for character in digest)
                for _key, digest in endpoint.unit_sha256
            ),
            any(
                schema == endpoint.configuration_schema_version
                for schema, _start, _size in endpoint.addresses.record_spans
            ),
        )
    )
    if valid:
        ranges = endpoint.write_ranges()
        valid = not any(left.overlaps(right) for left, right in pairwise(ranges))
    if not valid:
        raise EndpointError(
            f"internal historical Rolling Launch endpoint {endpoint.key!r} is invalid"
        )


def _layout_stock_bytes(
    layout: launch_control_layout.Layout,
    *,
    include_hooks: bool = True,
) -> dict[int, int]:
    """Return the stock byte of every offset that the layout writes: erased
    claimed ROM and records, the stock hook words and DID slots, and the stock
    words that the layout restores."""
    order = _byte_order(layout.byte_order)
    stock: dict[int, int] = {}
    for span in (
        *layout.claimed_rom_ranges,
        layout.configuration,
        *layout.retired_configuration_spans,
    ):
        stock.update((offset, 0xFF) for offset in range(span.start, span.end))
    if include_hooks:
        for hook in layout.hooks:
            stock.update(
                zip(
                    range(hook.address, hook.address + hook.width),
                    hook.stock.to_bytes(hook.width, order),
                    strict=True,
                )
            )
    for item in layout.diagnostics:
        stock.update(
            zip(
                range(item.pointer_address, item.pointer_address + 4),
                item.stock.to_bytes(4, order),
                strict=True,
            )
        )
    for item in layout.restored_words:
        stock.update(
            zip(
                range(item.address, item.address + item.width),
                item.value.to_bytes(item.width, order),
                strict=True,
            )
        )
    return stock


def _hook_matches_stock(
    source: bytes | bytearray | memoryview,
    hook: map_switching_layout.Hook,
    byte_order: str,
    alternate_stock_hooks: Mapping[int, int] | None,
) -> bool:
    actual = read_integer(source, hook.address, hook.width, byte_order)
    if actual == hook.stock:
        return True
    if alternate_stock_hooks is not None:
        return actual == alternate_stock_hooks.get(hook.address)
    return False


def _matches_historical(
    source: bytes | bytearray | memoryview,
    layout: launch_control_layout.Layout,
    endpoint: RollingEndpointSignature,
    *,
    alternate_stock_hooks: Mapping[int, int] | None = None,
) -> bool:
    """Return whether ``source`` holds exactly the endpoint: its units, hooks,
    DIDs and a valid record at its own addresses, and stock bytes at every
    other offset that the current layout writes."""
    require_valid_signature(endpoint)
    byte_order = endpoint.addresses.byte_order
    footprint = endpoint.write_offsets()
    record = endpoint.record
    return all(
        (
            all(sha256(source[unit.start : unit.end]) == unit.sha256 for unit in endpoint.units),
            all(
                read_integer(source, hook.address, hook.width, byte_order) == hook.value
                for hook in endpoint.hooks
            ),
            all(
                read_integer(source, item.pointer_address, 4, byte_order) == item.target
                for item in endpoint.dids
            ),
            historical_configuration_is_valid(
                source[record.start : record.end],
                endpoint.configuration_schema_version,
            ),
            all(
                source[offset] == value
                for offset, value in _layout_stock_bytes(layout, include_hooks=False).items()
                if offset not in footprint
            ),
            all(
                _hook_matches_stock(source, hook, layout.byte_order, alternate_stock_hooks)
                for hook in layout.hooks
                if all(
                    offset not in footprint
                    for offset in range(hook.address, hook.address + hook.width)
                )
            ),
        )
    )


def _current_write_offsets(layout: launch_control_layout.Layout) -> set[int]:
    """Return the offsets that the current runtime composes: its units,
    records, efficiency table, hook words, DID slots and restored words."""
    spans = [(unit.span.start, unit.span.end) for unit in layout.assembly_units]
    spans += [
        (span.start, span.end)
        for span in (
            layout.configuration,
            layout.efficiency,
            *layout.retired_configuration_spans,
            *layout.erased_rom_ranges,
        )
    ]
    spans += [(hook.address, hook.address + hook.width) for hook in layout.hooks]
    spans += [(item.address, item.address + item.width) for item in layout.restored_words]
    spans += [(item.pointer_address, item.pointer_address + 4) for item in layout.diagnostics]
    return {offset for start, end in spans for offset in range(start, end)}


def _telemetry_layout_offsets(layout: can_telemetry_layout.Layout) -> set[int]:
    """Return the offsets that the current CAN telemetry layout writes or
    keeps erased."""
    spans = [(unit.span.start, unit.span.end) for unit in layout.assembly_units]
    spans += [(span.start, span.end) for span in (layout.configuration, layout.reserved_rom)]
    spans.append((layout.mailbox_record_address, layout.mailbox_record_address + 4))
    spans += [(hook.address, hook.address + hook.width) for hook in layout.hooks]
    return {offset for start, end in spans for offset in range(start, end)}


def _require_stock_outside_history(
    source: bytes | bytearray | memoryview,
    target: RuntimeTarget,
    state: str,
    context: str,
) -> None:
    """Refuse the bytes of another registered Rolling Launch or CAN telemetry
    endpoint that lie outside the offsets that the classified states
    verified: for each layer the current composition, or the current layout
    and the endpoint's own writes."""
    layout = target.rolling_layout
    if layout is None:
        return
    if state == "current":
        covered = _current_write_offsets(layout)
    else:
        covered = set(_layout_stock_bytes(layout))
        if state != "absent":
            covered |= historical_endpoint(state).write_offsets()
    if target.telemetry_layout is not None:
        covered |= _telemetry_layout_offsets(target.telemetry_layout)
    # Below the Rolling Launch layer a hook word that Map Switching shares
    # holds the Map Switching replacement; every other byte is stock.
    below = bytearray(target.stock_image.data)
    map_layout = target.map_layout
    map_order = _byte_order(map_layout.byte_order)
    for hook in map_layout.hooks:
        below[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
            hook.width, map_order
        )
    if any(
        source[offset] != below[offset]
        for offset in _historical_rolling_offsets(target.rom) - covered
    ):
        raise EndpointError(f"{context}: partial or unknown Rolling Launch state")
