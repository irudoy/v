"""Launch Control state validation, gates, feedback/spark actuation, and RAM block codec."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field, replace

from patches.launch_control._launch_control_types import (
    ASCD_FEEDBACK_CRUISE,
    ASCD_FEEDBACK_CRUISE_SET,
    ASCD_FEEDBACK_MASK,
    ASCD_FEEDBACK_OFF,
    BASE_STATE_SIZE,
    BUTTON_CANCEL,
    BUTTON_RES,
    BUTTON_SET,
    EXTENSION_STATE_SIZE,
    HCAN1_INITIALIZED_MASK,
    LIVE_ADJUST_STATE_SIZE,
    LIVE_RPM_MAX_CAP,
    MAIN_PRESSED_MASK,
    MISFIRE_MARKER,
    MISFIRE_RELEASE_EVENTS,
    PL4_READY_MASK,
    QUIET_EVENTS_MAX,
    SLOT_COUNT,
    SPARK_CUT_ONE,
    SPARK_CYLINDER_COUNT,
    SPARK_CYLINDER_OFFSETS,
    TACH_DISPLAY_TICKS,
    TACH_WIRE_MULTIPLIER,
    TRIM_MAX,
    U_ONE,
    VALID_FLAGS,
    AbortReason,
    AdjustFlag,
    Branch,
    Calibration,
    Flag,
    Inputs,
    Phase,
    RuntimeState,
    SparkCutState,
    SparkEvent,
    SparkResult,
    _clamp,
    _empty_flags,
    _integer,
    _is_bool,
    _is_tuple,
    cut_fraction,
)


def speed_source_ready(inputs: Inputs) -> bool:
    return (
        _integer(inputs.hcan1_state, 0, 255)
        and _integer(inputs.port_input_state, 0, 255)
        and bool(inputs.hcan1_state & HCAN1_INITIALIZED_MASK)
        and bool(inputs.port_input_state & PL4_READY_MASK)
    )


def speed_value_valid(inputs: Inputs) -> bool:
    return _integer(inputs.speed_wire_word, 0, 0xFFFE) and _integer(inputs.speed, 0, 65535)


def _speed_usable(inputs: Inputs, calibration: Calibration) -> bool:
    return (
        speed_value_valid(inputs)
        and speed_source_ready(inputs)
        and _integer(inputs.speed_frame_age, 0, calibration.speed_frame_age_limit)
    )


def effective_stationary_target_rpm(
    slot_index: int, calibration: Calibration, live_rpm_offsets: tuple[int, ...]
) -> int:
    base = calibration.slot(slot_index).stationary_rpm_native
    offset = live_rpm_offsets[slot_index]
    return _clamp(base + offset, calibration.live_rpm_min_native, calibration.live_rpm_max_native)


def _sample(state: RuntimeState, inputs: Inputs, calibration: Calibration) -> RuntimeState:
    valid = calibration.is_valid()
    speed_valid = speed_value_valid(inputs)
    ready = speed_source_ready(inputs)
    age_ok = valid and _integer(inputs.speed_frame_age, 0, calibration.speed_frame_age_limit)
    captured = bool(state.input_status & 16)
    capture = state.cancel_speed_capture
    if inputs.button != BUTTON_CANCEL:
        captured, capture = False, 0
    elif state.phase == Phase.IDLE and state.accepted_button != BUTTON_CANCEL:
        captured = valid and speed_valid and ready and age_ok
        capture = inputs.speed if captured else 0
    status = (
        int(speed_valid)
        | (int(age_ok) << 1)
        | (int(ready) << 2)
        | (int(_integer(inputs.rpm_native, 0, 32767)) << 3)
        | (int(captured) << 4)
    )
    return replace(
        state,
        input_status=status,
        cancel_speed_capture=capture,
        accepted_button=inputs.button,
        speed_age=inputs.speed_frame_age,
        rpm_sample_native=inputs.rpm_native,
        speed_sample=inputs.speed,
    )


def _step_tach_display(state: RuntimeState, inputs: Inputs) -> tuple[int, int]:
    timer = state.tach_display_timer
    tach_rpm = state.tach_display_rpm_native
    if state.phase != Phase.IDLE or not inputs.stationary_live or inputs.accel_pressed:
        return 0, 0
    if timer > 0:
        timer -= 1
        if timer == 0:
            tach_rpm = 0
    return timer, tach_rpm


def _live_adjust_permitted(state: RuntimeState, inputs: Inputs, calibration: Calibration) -> bool:
    selector_idle = not any(
        (inputs.selector_phase, inputs.selection_count, inputs.selector_elapsed)
    )
    main_off = not bool(inputs.ascd_status & MAIN_PRESSED_MASK)
    return (
        calibration.is_valid()
        and calibration.rpm_step_native > 0
        and _integer(inputs.active_index, 0, SLOT_COUNT - 1)
        and calibration.stationary_enabled_for(inputs.active_index)
        and state.phase == Phase.IDLE
        and inputs.stationary_live
        and _integer(inputs.rpm_native, 1, 32767)
        and main_off
        and selector_idle
        and not inputs.menu_open
        and inputs.brake_pressed
        and not inputs.accel_pressed
    )


def _apply_live_rpm_step(
    state: RuntimeState,
    inputs: Inputs,
    calibration: Calibration,
    adj_flags: AdjustFlag,
) -> tuple[int | None, AdjustFlag]:
    current = effective_stationary_target_rpm(
        inputs.active_index, calibration, state.live_rpm_offsets
    )
    if inputs.button == BUTTON_RES and state.prev_adjust_button != BUTTON_RES:
        new_target = min(calibration.live_rpm_max_native, current + calibration.rpm_step_native)
        if new_target == calibration.live_rpm_max_native:
            adj_flags |= AdjustFlag.CLAMPED_MAX
        return new_target, adj_flags
    if inputs.button == BUTTON_SET and state.prev_adjust_button != BUTTON_SET:
        new_target = max(calibration.live_rpm_min_native, current - calibration.rpm_step_native)
        if new_target == calibration.live_rpm_min_native:
            adj_flags |= AdjustFlag.CLAMPED_MIN
        return new_target, adj_flags
    return None, adj_flags


def _step_live_adjust(
    state: RuntimeState, inputs: Inputs, calibration: Calibration
) -> RuntimeState:
    """Service stationary brake + RES/SET live RPM adjustment and tach timer."""
    timer, tach_rpm = _step_tach_display(state, inputs)
    offsets = list(state.live_rpm_offsets)
    adj_flags = AdjustFlag(0)
    if inputs.brake_pressed:
        adj_flags |= AdjustFlag.BRAKE_PRESSED
    if inputs.stationary_live:
        adj_flags |= AdjustFlag.STATIONARY_LIVE
    if inputs.accel_pressed:
        adj_flags |= AdjustFlag.ACCEL_PRESSED

    if _live_adjust_permitted(state, inputs, calibration):
        adj_flags |= AdjustFlag.PERMITTED
        slot_idx = inputs.active_index
        base_rpm = calibration.slot(slot_idx).stationary_rpm_native
        new_target, adj_flags = _apply_live_rpm_step(state, inputs, calibration, adj_flags)
        if new_target is not None:
            offsets[slot_idx] = new_target - base_rpm
            timer = TACH_DISPLAY_TICKS
            tach_rpm = new_target

    if timer > 0:
        adj_flags |= AdjustFlag.TACH_ACTIVE

    return replace(
        state,
        live_rpm_offsets=tuple(offsets),
        tach_display_timer=timer,
        tach_display_rpm_native=tach_rpm,
        prev_adjust_button=inputs.button,
        adjust_status=adj_flags,
    )


@dataclass
class _GateAccumulator:
    flags: Flag = field(default_factory=_empty_flags)
    reason: AbortReason = AbortReason.NONE

    def check(self, flag: Flag, failure: AbortReason, *, ok: bool) -> None:
        if ok:
            self.flags |= flag
        elif self.reason == AbortReason.NONE:
            self.reason = failure


def _evaluate_common_gates(
    acc: _GateAccumulator,
    inputs: Inputs,
    calibration: Calibration,
    branch: Branch,
    *,
    valid: bool,
) -> None:
    index_valid = _integer(inputs.active_index, 0, SLOT_COUNT - 1)
    if inputs.brake_pressed:
        acc.flags |= Flag.BRAKE_HELD

    acc.check(Flag.CONFIG_VALID, AbortReason.CONFIG_INVALID, ok=valid)
    acc.check(Flag(0), AbortReason.MAP_INDEX_INVALID, ok=index_valid)
    if branch == Branch.STATIONARY:
        enabled = valid and index_valid and calibration.stationary_enabled_for(inputs.active_index)
    elif branch == Branch.ROLLING:
        enabled = valid and index_valid and calibration.rolling_enabled_for(inputs.active_index)
    else:
        enabled = False
    acc.check(Flag.MAP_ENABLED, AbortReason.MAP_DISABLED, ok=enabled)
    acc.check(
        Flag.SELECTOR_IDLE,
        AbortReason.SELECTOR_BUSY,
        ok=not any((inputs.selector_phase, inputs.selection_count, inputs.selector_elapsed)),
    )
    acc.check(Flag(0), AbortReason.MENU_OPEN, ok=not inputs.menu_open)
    acc.check(
        Flag.FEEDBACK_IDLE,
        AbortReason.FEEDBACK_BUSY,
        ok=not any(
            (
                inputs.feedback_pulses,
                inputs.feedback_phase,
                inputs.feedback_ticks,
                inputs.feedback_reserved,
            )
        ),
    )


def _evaluate_trigger_gates(
    acc: _GateAccumulator,
    inputs: Inputs,
    calibration: Calibration,
    branch: Branch,
    *,
    valid: bool,
) -> None:
    if branch == Branch.STATIONARY:
        if not (inputs.ascd_status & MAIN_PRESSED_MASK):
            acc.flags |= Flag.MAIN_RELEASED
        stationary_pedal_ok = valid and _integer(
            inputs.pedal, calibration.stationary_min_pedal, 65535
        )
        if inputs.brake_pressed and stationary_pedal_ok:
            acc.flags |= Flag.TRIGGER_HELD
        acc.check(Flag(0), AbortReason.BRAKE_RELEASED, ok=inputs.brake_pressed)
        return
    acc.check(
        Flag.MAIN_RELEASED,
        AbortReason.MAIN_PRESSED,
        ok=not (inputs.ascd_status & MAIN_PRESSED_MASK),
    )
    acc.check(
        Flag.TRIGGER_HELD,
        AbortReason.BUTTON_INVALID,
        ok=inputs.button == BUTTON_CANCEL,
    )


def _evaluate_rolling_speed_window(
    acc: _GateAccumulator,
    inputs: Inputs,
    calibration: Calibration,
    target_speed: int | None,
    *,
    valid: bool,
) -> None:
    if target_speed is None:
        low = valid and inputs.speed >= calibration.rolling_min_speed
        high = valid and (
            not calibration.rolling_max_speed or inputs.speed <= calibration.rolling_max_speed
        )
        acc.check(Flag(0), AbortReason.SPEED_LOW, ok=low)
        acc.check(Flag(0), AbortReason.SPEED_HIGH, ok=high)
    else:
        error = inputs.speed - target_speed
        high = valid and error <= calibration.abort_above
        low = valid and error >= -calibration.abort_below
        acc.check(Flag(0), AbortReason.SPEED_ABOVE_WINDOW, ok=high)
        acc.check(Flag(0), AbortReason.SPEED_BELOW_WINDOW, ok=low)
    if low and high:
        acc.flags |= Flag.SPEED_OK


def evaluate_gates(
    inputs: Inputs,
    calibration: Calibration,
    branch: Branch,
    *,
    target_speed: int | None = None,
    capture_valid: bool = True,
) -> tuple[Flag, AbortReason]:
    """Publish all satisfied gates and preserve the first failure by priority."""
    acc = _GateAccumulator()
    valid = calibration.is_valid()
    _evaluate_common_gates(acc, inputs, calibration, branch, valid=valid)
    _evaluate_trigger_gates(acc, inputs, calibration, branch, valid=valid)

    acc.check(Flag(0), AbortReason.SPEED_SOURCE_NOT_READY, ok=speed_source_ready(inputs))
    acc.check(Flag(0), AbortReason.SPEED_VALUE_INVALID, ok=speed_value_valid(inputs))
    acc.check(
        Flag(0),
        AbortReason.SPEED_FRAME_STALE,
        ok=valid and _integer(inputs.speed_frame_age, 0, calibration.speed_frame_age_limit),
    )
    if branch == Branch.ROLLING:
        acc.check(Flag(0), AbortReason.CANCEL_CAPTURE_INVALID, ok=capture_valid)
    if valid and _speed_usable(inputs, calibration):
        acc.flags |= Flag.SPEED_FRAME_OK

    if branch == Branch.STATIONARY:
        acc.check(
            Flag.SPEED_OK,
            AbortReason.SPEED_HIGH,
            ok=valid and inputs.speed < calibration.stationary_max_speed,
        )
    else:
        _evaluate_rolling_speed_window(acc, inputs, calibration, target_speed, valid=valid)

    acc.check(Flag(0), AbortReason.RPM_INPUT_INVALID, ok=_integer(inputs.rpm_native, 0, 32767))
    acc.check(
        Flag.RPM_OK,
        AbortReason.RPM_LOW,
        ok=valid and _integer(inputs.rpm_native, calibration.min_rpm_native, 32767),
    )
    min_pedal = (
        calibration.stationary_min_pedal
        if branch == Branch.STATIONARY
        else calibration.rolling_min_pedal
    )
    acc.check(
        Flag.PEDAL_OK,
        AbortReason.PEDAL_LOW,
        ok=valid and _integer(inputs.pedal, min_pedal, 65535),
    )
    acc.check(
        Flag.COOLANT_OK,
        AbortReason.COOLANT_OUTSIDE,
        ok=valid and _integer(inputs.coolant, calibration.coolant_min, calibration.coolant_max),
    )
    acc.check(Flag.TIMER_OK, AbortReason.CONFIG_INVALID, ok=valid)
    return acc.flags, acc.reason


def apply_tachometer_override(
    state: RuntimeState,
    stock_rpm_wire: int,
    *,
    map_tach_active: bool = False,
    stationary_live: bool = False,
    accel_pressed: bool = False,
) -> int:
    """Return 0x180 / 0x1F9 wire RPM word (1/8 RPM/count) after MSCF v2 check."""
    if not _integer(stock_rpm_wire, 0, 0xFFFF):
        raise ValueError("stock RPM wire word must fit in uint16")
    if (
        not map_tach_active
        and state.phase == Phase.IDLE
        and state.tach_display_timer > 0
        and stationary_live
        and not accel_pressed
        and _integer(state.tach_display_rpm_native, 1, LIVE_RPM_MAX_CAP)
    ):
        return state.tach_display_rpm_native * TACH_WIRE_MULTIPLIER
    return stock_rpm_wire


def _state_fields_in_range(state: RuntimeState) -> bool:
    words = (
        state.run_ticks,
        state.rearm_ticks,
        state.captured_rpm_native,
        state.target_speed,
        state.target_rpm_native,
        state.rpm_sample_native,
        state.speed_sample,
        state.cancel_speed_capture,
        state.selected_target,
    )
    signed_words = (
        state.speed_error,
        state.rpm_error_native,
        state.integrator,
        state.control_error,
    )
    fractions = (
        state.torque_fraction,
        state.torque_command,
        state.cut_fraction,
        state.law_output,
    )
    byte_fields = (
        state.stock_command,
        state.effective_command,
        state.accepted_button,
        state.speed_age,
    )
    return (
        _integer(state.active_index_snapshot, 0, SLOT_COUNT - 1)
        and all(_integer(x, 0, 65535) for x in words)
        and all(_integer(x, -32768, 32767) for x in signed_words)
        and all(_integer(x, 0, U_ONE) for x in fractions)
        and _integer(state.applied_trim, 0, TRIM_MAX)
        and _integer(state.active_max_trim, 0, TRIM_MAX)
        and _integer(state.applied_efficiency, 1, U_ONE)
        and all(_integer(x, 0, 255) for x in byte_fields)
        and _integer(state.input_status, 0, 31)
        and _is_bool(state.actuation_ready)
        and _integer(state.flags, 0, 65535)
        and not (int(state.flags) & ~VALID_FLAGS)
        and _is_tuple(state.live_rpm_offsets)
        and len(state.live_rpm_offsets) == SLOT_COUNT
        and all(_integer(x, -32768, 32767) for x in state.live_rpm_offsets)
        and _integer(state.tach_display_timer, 0, TACH_DISPLAY_TICKS)
        and _integer(state.tach_display_rpm_native, 0, LIVE_RPM_MAX_CAP)
        and _integer(state.prev_adjust_button, 0, 255)
        and _integer(state.adjust_status, 0, 255)
        and state.effective_command - state.stock_command == state.applied_trim
        and (state.actuation_ready or state.cut_fraction == 0)
    )


def _active_state_is_valid(state: RuntimeState, branch: Branch) -> bool:
    if branch == Branch.NONE or state.rearm_ticks or state.run_ticks > 32767:
        return False
    if state.actuation_ready:
        expected = (
            U_ONE - state.law_output
            if branch == Branch.STATIONARY
            else cut_fraction(state.law_output, state.applied_efficiency)
        )
        if state.cut_fraction != expected:
            return False
    if branch == Branch.STATIONARY:
        return (
            1 <= state.target_rpm_native <= LIVE_RPM_MAX_CAP
            and state.selected_target == state.target_rpm_native
            and not any(
                (
                    state.target_speed,
                    state.torque_fraction,
                    state.speed_error,
                    state.integrator,
                    state.torque_command,
                )
            )
            and state.control_error == state.rpm_error_native
        )
    return (
        state.selected_target == state.target_speed
        and state.integrator <= 0
        and not any((state.target_rpm_native, state.rpm_error_native))
        and state.control_error == state.speed_error
        and state.law_output == state.torque_fraction
    )


def _state_is_structurally_valid(state: RuntimeState) -> bool:
    try:
        phase = Phase(state.phase)
        branch = Branch(state.branch)
        AbortReason(state.abort_reason)
    except (TypeError, ValueError):
        return False
    if not _state_fields_in_range(state):
        return False
    if phase == Phase.IDLE:
        return (
            branch == Branch.NONE
            and not state.run_ticks
            and not state.rearm_ticks
            and not state.actuation_ready
            and state.active_max_trim == 0
        )
    if phase == Phase.COOLDOWN:
        return state.rearm_ticks <= 32767 and not state.actuation_ready and state.cut_fraction == 0
    return _active_state_is_valid(state, branch)


def apply_dashboard_feedback(
    state: RuntimeState, serialized_status: int, *, map_feedback_active: bool = False
) -> int:
    if not _integer(serialized_status, 0, 255):
        raise ValueError("serialized ASCD status must fit in one byte")
    if map_feedback_active:
        return serialized_status
    phase = int(state.phase)
    if phase == Phase.ACTIVE:
        value = ASCD_FEEDBACK_CRUISE_SET
    elif phase == Phase.COOLDOWN:
        value = ASCD_FEEDBACK_OFF
    elif (
        phase == Phase.IDLE
        and state.abort_reason != AbortReason.NONE
        and (state.flags & Flag.TRIGGER_HELD)
    ):
        value = ASCD_FEEDBACK_CRUISE
    else:
        return serialized_status
    return (serialized_status & ~ASCD_FEEDBACK_MASK) | value


def spark_event(runtime: RuntimeState, cut: SparkCutState, event: SparkEvent) -> SparkResult:
    """Select one dwell-start veto via 6-cylinder Bresenham accumulators."""
    if not event.armed:
        return SparkResult(cut, cut_requested=False, misfire_latch=event.misfire_latch)
    active = runtime.phase == Phase.ACTIVE and runtime.branch != Branch.NONE
    quiet = 0 if active else min(cut.quiet_events + 1, QUIET_EVENTS_MAX)
    latch = event.misfire_latch
    if active and latch == 0:
        latch = MISFIRE_MARKER
    elif (
        runtime.phase == Phase.IDLE and latch == MISFIRE_MARKER and quiet >= MISFIRE_RELEASE_EVENTS
    ):
        latch = 0
    cache = int(runtime.phase) + 1 if not active and runtime.phase in tuple(Phase) else 0
    cut = replace(cut, quiet_events=quiet, reset_phase=cache)
    reset = replace(cut, accumulators=SPARK_CYLINDER_OFFSETS)
    if not active or not _integer(runtime.cut_fraction, 0, U_ONE):
        return SparkResult(reset, cut_requested=False, misfire_latch=latch)
    if not event.eligible or not _integer(event.cylinder, 1, SPARK_CYLINDER_COUNT):
        return SparkResult(cut, cut_requested=False, misfire_latch=latch)
    index = event.cylinder - 1
    if not _integer(cut.accumulators[index], 0, SPARK_CUT_ONE - 1):
        return SparkResult(reset, cut_requested=False, misfire_latch=latch)
    q = runtime.cut_fraction
    accumulator = cut.accumulators[index] + SPARK_CYLINDER_COUNT * q
    requested = accumulator >= SPARK_CUT_ONE
    if requested:
        accumulator -= SPARK_CUT_ONE
    accumulators = list(cut.accumulators)
    accumulators[index] = accumulator
    return SparkResult(
        replace(
            cut,
            cut_count=(cut.cut_count + requested) & 255,
            accumulators=tuple(accumulators),
            consumed_q_sum=(cut.consumed_q_sum + q) & 0xFFFFFFFF,
            eligible_event_counter=(cut.eligible_event_counter + 1) & 65535,
        ),
        requested,
        latch,
    )


# Binary RAM layout maps (0xFFFF5D40 / 0xFFFF6100 / 0xFFFF6120 on 7mfk).
BASE_STATE_FIELDS = (
    ("phase", 0x00, "B"),
    ("abort_reason", 0x01, "B"),
    ("flags", 0x02, "H"),
    ("active_index_snapshot", 0x04, "B"),
    ("branch", 0x05, "B"),
    ("run_ticks", 0x06, "H"),
    ("rearm_ticks", 0x08, "H"),
    ("captured_rpm_native", 0x0A, "H"),
    ("target_speed", 0x0C, "H"),
    ("torque_fraction", 0x0E, "H"),
    ("speed_error", 0x10, "h"),
    ("integrator", 0x12, "h"),
    ("target_rpm_native", 0x14, "H"),
    ("torque_command", 0x16, "H"),
    ("rpm_error_native", 0x18, "h"),
    ("cut_fraction", 0x1A, "H"),
    ("active_max_trim", 0x1E, "B"),
)
BASE_COUNTER_FIELDS = (
    ("quiet_events", 0x1C, "B"),
    ("cut_counter", 0x1D, "B"),
)
BASE_ACCUMULATOR_FIELDS = tuple(
    (f"accumulator_{index + 1}", 0x20 + 2 * index, "H") for index in range(SPARK_CYLINDER_COUNT)
)
BASE_PRIVATE_FIELDS = (("reset_phase", 0x1F, "B"),)

EXTENSION_FIELDS = (
    ("branch", 0x00, "B"),
    ("input_status", 0x01, "B"),
    ("control_error", 0x02, "h"),
    ("rpm_sample_native", 0x04, "H"),
    ("speed_sample", 0x06, "H"),
    ("stock_command", 0x08, "B"),
    ("effective_command", 0x09, "B"),
    ("applied_trim", 0x0A, "B"),
    ("actuation_ready", 0x0B, "B"),
    ("applied_efficiency", 0x0C, "H"),
    ("accepted_button", 0x14, "B"),
    ("speed_age", 0x15, "B"),
    ("law_output", 0x16, "H"),
    ("cancel_speed_capture", 0x1A, "H"),
    ("selected_target", 0x1C, "H"),
)
EXTENSION_VIEW_FIELDS = (
    ("wire_efficiency", 0x0E, "H"),
    ("consumed_q_sum", 0x10, "I"),
    ("eligible_event_counter", 0x18, "H"),
    ("wire_mode_trim", 0x1E, "B"),
    ("wire_status", 0x1F, "B"),
)
EXTENSION_EVENT_FIELD_NAMES = frozenset(("consumed_q_sum", "eligible_event_counter"))

LIVE_ADJUST_OFFSET_FIELDS = tuple(
    (f"live_rpm_offset_{index + 1}", 0x00 + 2 * index, "h") for index in range(SLOT_COUNT)
)
LIVE_ADJUST_FIELDS = (
    ("tach_display_timer", 0x0A, "H"),
    ("tach_display_rpm_native", 0x0C, "H"),
    ("prev_adjust_button", 0x0E, "B"),
    ("adjust_status", 0x0F, "B"),
)

STATE_FIELDS = {
    "base": BASE_STATE_FIELDS + BASE_COUNTER_FIELDS + BASE_ACCUMULATOR_FIELDS + BASE_PRIVATE_FIELDS,
    "extension": EXTENSION_FIELDS + EXTENSION_VIEW_FIELDS,
    "live_adjust": LIVE_ADJUST_OFFSET_FIELDS + LIVE_ADJUST_FIELDS,
}


def _pack_fields(
    buffer: bytearray, fields: tuple[tuple[str, int, str], ...], values: dict[str, int]
) -> None:
    for name, offset, fmt in fields:
        struct.pack_into(">" + fmt, buffer, offset, values[name])


def _unpack_fields(buffer: bytes, fields: tuple[tuple[str, int, str], ...]) -> dict[str, int]:
    return {name: struct.unpack_from(">" + fmt, buffer, offset)[0] for name, offset, fmt in fields}


def encode_state(runtime: RuntimeState, spark: SparkCutState) -> tuple[bytes, bytes, bytes]:
    """Encode exact 44-byte base, 32-byte extension, and 32-byte live-adjust RAM blocks."""
    if not _state_is_structurally_valid(runtime):
        raise ValueError("invalid Launch Control runtime state")
    if not _integer(spark.reset_phase, 0, 3):
        raise ValueError("invalid actuator reset phase")
    base = bytearray(BASE_STATE_SIZE)
    extension = bytearray(EXTENSION_STATE_SIZE)
    live_adjust = bytearray(LIVE_ADJUST_STATE_SIZE)

    _pack_fields(
        base, BASE_STATE_FIELDS, {n: int(getattr(runtime, n)) for n, _, _ in BASE_STATE_FIELDS}
    )
    _pack_fields(
        base,
        BASE_COUNTER_FIELDS,
        {"quiet_events": spark.quiet_events, "cut_counter": spark.cut_count},
    )
    if len(spark.accumulators) != SPARK_CYLINDER_COUNT:
        raise ValueError("actuator state must contain six accumulators")
    _pack_fields(
        base,
        BASE_ACCUMULATOR_FIELDS,
        {n: v for (n, _, _), v in zip(BASE_ACCUMULATOR_FIELDS, spark.accumulators, strict=True)},
    )
    _pack_fields(base, BASE_PRIVATE_FIELDS, {"reset_phase": spark.reset_phase})

    _pack_fields(
        extension,
        EXTENSION_FIELDS,
        {n: int(getattr(runtime, n)) for n, _, _ in EXTENSION_FIELDS},
    )
    _pack_fields(
        extension,
        EXTENSION_VIEW_FIELDS,
        {
            n: int(getattr(spark if n in EXTENSION_EVENT_FIELD_NAMES else runtime, n))
            for n, _, _ in EXTENSION_VIEW_FIELDS
        },
    )

    _pack_fields(
        live_adjust,
        LIVE_ADJUST_OFFSET_FIELDS,
        {
            n: v
            for (n, _, _), v in zip(
                LIVE_ADJUST_OFFSET_FIELDS, runtime.live_rpm_offsets, strict=True
            )
        },
    )
    _pack_fields(
        live_adjust,
        LIVE_ADJUST_FIELDS,
        {n: int(getattr(runtime, n)) for n, _, _ in LIVE_ADJUST_FIELDS},
    )
    return bytes(base), bytes(extension), bytes(live_adjust)


def decode_state(
    base: bytes, extension: bytes, live_adjust: bytes
) -> tuple[RuntimeState, SparkCutState]:
    if (
        len(base) != BASE_STATE_SIZE
        or len(extension) != EXTENSION_STATE_SIZE
        or len(live_adjust) != LIVE_ADJUST_STATE_SIZE
    ):
        raise ValueError("runtime records must contain 44, 32, and 32 bytes")
    if any(live_adjust[0x10:]):
        raise ValueError("reserved tail of live-adjust block must be zero")
    base_vals = _unpack_fields(base, BASE_STATE_FIELDS)
    ext_vals = _unpack_fields(extension, EXTENSION_FIELDS)
    if base_vals["branch"] != ext_vals["branch"]:
        raise ValueError("mismatched branch between base and extension records")
    if ext_vals["actuation_ready"] not in (0, 1):
        raise ValueError("invalid actuation-ready byte")
    offsets_map = _unpack_fields(live_adjust, LIVE_ADJUST_OFFSET_FIELDS)
    adj_vals = _unpack_fields(live_adjust, LIVE_ADJUST_FIELDS)
    runtime = RuntimeState(
        phase=Phase(base_vals["phase"]),
        abort_reason=AbortReason(base_vals["abort_reason"]),
        flags=Flag(base_vals["flags"]),
        active_index_snapshot=base_vals["active_index_snapshot"],
        branch=Branch(base_vals["branch"]),
        run_ticks=base_vals["run_ticks"],
        rearm_ticks=base_vals["rearm_ticks"],
        captured_rpm_native=base_vals["captured_rpm_native"],
        target_speed=base_vals["target_speed"],
        torque_fraction=base_vals["torque_fraction"],
        speed_error=base_vals["speed_error"],
        integrator=base_vals["integrator"],
        target_rpm_native=base_vals["target_rpm_native"],
        torque_command=base_vals["torque_command"],
        rpm_error_native=base_vals["rpm_error_native"],
        cut_fraction=base_vals["cut_fraction"],
        active_max_trim=base_vals["active_max_trim"],
        input_status=ext_vals["input_status"],
        control_error=ext_vals["control_error"],
        rpm_sample_native=ext_vals["rpm_sample_native"],
        speed_sample=ext_vals["speed_sample"],
        stock_command=ext_vals["stock_command"],
        effective_command=ext_vals["effective_command"],
        applied_trim=ext_vals["applied_trim"],
        actuation_ready=bool(ext_vals["actuation_ready"]),
        applied_efficiency=ext_vals["applied_efficiency"],
        accepted_button=ext_vals["accepted_button"],
        speed_age=ext_vals["speed_age"],
        law_output=ext_vals["law_output"],
        cancel_speed_capture=ext_vals["cancel_speed_capture"],
        selected_target=ext_vals["selected_target"],
        live_rpm_offsets=tuple(offsets_map[n] for n, _, _ in LIVE_ADJUST_OFFSET_FIELDS),
        tach_display_timer=adj_vals["tach_display_timer"],
        tach_display_rpm_native=adj_vals["tach_display_rpm_native"],
        prev_adjust_button=adj_vals["prev_adjust_button"],
        adjust_status=AdjustFlag(adj_vals["adjust_status"]),
    )
    counters = _unpack_fields(base, BASE_COUNTER_FIELDS)
    acc_map = _unpack_fields(base, BASE_ACCUMULATOR_FIELDS)
    private = _unpack_fields(base, BASE_PRIVATE_FIELDS)
    views = _unpack_fields(extension, EXTENSION_VIEW_FIELDS)
    if (
        private["reset_phase"] > 3
        or not _state_is_structurally_valid(runtime)
        or any(
            v != int(getattr(runtime, n))
            for n, v in views.items()
            if n not in EXTENSION_EVENT_FIELD_NAMES
        )
    ):
        raise ValueError("invalid Launch Control runtime record or derived wire view")
    spark = SparkCutState(
        quiet_events=counters["quiet_events"],
        cut_count=counters["cut_counter"],
        accumulators=tuple(acc_map[n] for n, _, _ in BASE_ACCUMULATOR_FIELDS),
        consumed_q_sum=views["consumed_q_sum"],
        eligible_event_counter=views["eligible_event_counter"],
        reset_phase=private["reset_phase"],
    )
    return runtime, spark
