"""Independent LCCF v1 reference model of the spark-only Launch Control runtime.

Launch Control unifies two user-facing branches over a single dwell-start veto
ignition actuator and shared P030 misfire-monitor gating:

- Stationary Launch (speed < stationary_max_speed, any gear including P/N):
  activated by simultaneous brake + accelerator pedal, released immediately on
  brake release, with approach-band ignition retard and live RAM RPM target
  adjustment via brake + RES/SET with stationary tachometer feedback.
- Rolling Launch (speed >= rolling_min_speed):
  activated by steering-wheel CANCEL with ASCD MAIN off, holding captured CAN
  0x284 vehicle speed via a windowed PI controller with non-positive integrator
  clamping (I <= 0) and stock-F-compensated spark cut.
"""

from __future__ import annotations

from dataclasses import replace

from patches.launch_control._launch_control_state import (
    BASE_ACCUMULATOR_FIELDS,
    BASE_COUNTER_FIELDS,
    BASE_PRIVATE_FIELDS,
    BASE_STATE_FIELDS,
    EXTENSION_EVENT_FIELD_NAMES,
    EXTENSION_FIELDS,
    EXTENSION_VIEW_FIELDS,
    LIVE_ADJUST_FIELDS,
    LIVE_ADJUST_OFFSET_FIELDS,
    STATE_FIELDS,
    _sample,
    _state_is_structurally_valid,
    _step_live_adjust,
    apply_dashboard_feedback,
    apply_tachometer_override,
    decode_state,
    effective_stationary_target_rpm,
    encode_state,
    evaluate_gates,
    spark_event,
    speed_source_ready,
    speed_value_valid,
)
from patches.launch_control._launch_control_types import (
    ACTIVE_OUTPUT_FLAGS,
    ASCD_FEEDBACK_CRUISE,
    ASCD_FEEDBACK_CRUISE_SET,
    ASCD_FEEDBACK_MASK,
    ASCD_FEEDBACK_OFF,
    BASE_STATE_SIZE,
    BUTTON_CANCEL,
    BUTTON_RELEASED,
    BUTTON_RES,
    BUTTON_SET,
    CONFIG_FORMAT,
    CONFIG_HEAD_FORMAT,
    CONFIG_MAGIC,
    CONFIG_SCHEMA_VERSION,
    CONFIG_SENTINEL,
    CONFIG_SIZE,
    DEFAULT_SLOTS,
    EFFICIENCY_TABLE_SIZE,
    ENGINE_STATE_SIZE,
    EXTENSION_STATE_SIZE,
    FLOOR_COMMAND_MAX,
    HCAN1_INITIALIZED_MASK,
    INTEGRATOR_SHIFT,
    LIVE_ADJUST_STATE_SIZE,
    LIVE_RPM_MAX_CAP,
    MAIN_PRESSED_MASK,
    MISFIRE_CALIBRATION_ADDRESS,
    MISFIRE_MARKER,
    MISFIRE_RELEASE_EVENTS,
    PL4_READY_MASK,
    QUIET_EVENTS_MAX,
    SLOT_COUNT,
    SLOT_FORMAT,
    SLOT_OFFSET,
    SLOT_SIZE,
    SPARK_CUT_ONE,
    SPARK_CYLINDER_COUNT,
    SPARK_CYLINDER_OFFSETS,
    SPEED_FRAME_AGE_LIMIT_MAX,
    TACH_DISPLAY_TICKS,
    TACH_WIRE_MULTIPLIER,
    TRIM_MAX,
    U_ONE,
    VALID_FLAGS,
    AbortReason,
    AdjustFlag,
    Branch,
    Calibration,
    EfficiencyTable,
    Flag,
    Inputs,
    LimiterAction,
    Phase,
    RuntimeState,
    Slot,
    SparkCutState,
    SparkEvent,
    SparkResult,
    StepResult,
    _clamp,
    _integer,
    cut_fraction,
    trim_efficiency,
)

__all__ = [
    "ACTIVE_OUTPUT_FLAGS",
    "ASCD_FEEDBACK_CRUISE",
    "ASCD_FEEDBACK_CRUISE_SET",
    "ASCD_FEEDBACK_MASK",
    "ASCD_FEEDBACK_OFF",
    "BASE_ACCUMULATOR_FIELDS",
    "BASE_COUNTER_FIELDS",
    "BASE_PRIVATE_FIELDS",
    "BASE_STATE_FIELDS",
    "BASE_STATE_SIZE",
    "BUTTON_CANCEL",
    "BUTTON_RELEASED",
    "BUTTON_RES",
    "BUTTON_SET",
    "CONFIG_FORMAT",
    "CONFIG_HEAD_FORMAT",
    "CONFIG_MAGIC",
    "CONFIG_SCHEMA_VERSION",
    "CONFIG_SENTINEL",
    "CONFIG_SIZE",
    "DEFAULT_SLOTS",
    "EFFICIENCY_TABLE_SIZE",
    "ENGINE_STATE_SIZE",
    "EXTENSION_EVENT_FIELD_NAMES",
    "EXTENSION_FIELDS",
    "EXTENSION_STATE_SIZE",
    "EXTENSION_VIEW_FIELDS",
    "FLOOR_COMMAND_MAX",
    "HCAN1_INITIALIZED_MASK",
    "INTEGRATOR_SHIFT",
    "LIVE_ADJUST_FIELDS",
    "LIVE_ADJUST_OFFSET_FIELDS",
    "LIVE_ADJUST_STATE_SIZE",
    "LIVE_RPM_MAX_CAP",
    "MAIN_PRESSED_MASK",
    "MISFIRE_CALIBRATION_ADDRESS",
    "MISFIRE_MARKER",
    "MISFIRE_RELEASE_EVENTS",
    "PL4_READY_MASK",
    "QUIET_EVENTS_MAX",
    "SLOT_COUNT",
    "SLOT_FORMAT",
    "SLOT_OFFSET",
    "SLOT_SIZE",
    "SPARK_CUT_ONE",
    "SPARK_CYLINDER_COUNT",
    "SPARK_CYLINDER_OFFSETS",
    "SPEED_FRAME_AGE_LIMIT_MAX",
    "STATE_FIELDS",
    "TACH_DISPLAY_TICKS",
    "TACH_WIRE_MULTIPLIER",
    "TRIM_MAX",
    "U_ONE",
    "VALID_FLAGS",
    "AbortReason",
    "AdjustFlag",
    "Branch",
    "Calibration",
    "EfficiencyTable",
    "Flag",
    "Inputs",
    "LimiterAction",
    "Phase",
    "RuntimeState",
    "Slot",
    "SparkCutState",
    "SparkEvent",
    "SparkResult",
    "StepResult",
    "actuation",
    "apply_dashboard_feedback",
    "apply_tachometer_override",
    "cut_fraction",
    "decode_state",
    "effective_stationary_target_rpm",
    "encode_state",
    "engine_step",
    "evaluate_gates",
    "ignition_command",
    "ignition_step",
    "proportional_fraction",
    "rpm_fraction",
    "spark_event",
    "speed_source_ready",
    "speed_value_valid",
    "stationary_approach_trim",
    "step",
    "trim_efficiency",
    "update_integrator",
]


def proportional_fraction(error: int, calibration: Calibration) -> int:
    return _clamp((calibration.window_top - error) * U_ONE // calibration.window_width, 0, U_ONE)


def update_integrator(
    integrator: int, proportional: int, error: int, calibration: Calibration, gain: int
) -> int:
    """Non-positive PI integrator (I <= 0) prevents upward pre-throttle windup."""
    delta = -gain * error
    total = proportional + (integrator >> INTEGRATOR_SHIFT)
    if (total <= 0 and delta < 0) or (total >= U_ONE and delta > 0):
        delta = 0
    limit = calibration.integrator_limit << INTEGRATOR_SHIFT
    return _clamp(integrator + delta, -limit, 0)


def rpm_fraction(error: int, width: int) -> int:
    """Return firing permissions (0..1000); zero width is a hard two-step boundary."""
    if not _integer(error, -32768, 32767) or not _integer(width, 0, 32767):
        raise ValueError("invalid RPM error or soft width")
    if error >= 0:
        return 0
    if width == 0 or error <= -width:
        return U_ONE
    return -error * U_ONE // width


def stationary_approach_trim(error: int, slot_trim: int, approach_band_native: int) -> int:
    """Apply stationary retard only once RPM enters [Nt - band, inf)."""
    if approach_band_native == 0 or error >= -approach_band_native:
        return slot_trim
    return 0


def actuation(
    branch: Branch,
    law_output: int,
    applied_trim: int,
    table: EfficiencyTable,
    *,
    ready: bool,
) -> int:
    if not _integer(law_output, 0, U_ONE):
        raise ValueError("invalid controller output")
    efficiency = table.at(applied_trim)
    if not ready:
        return 0
    if branch == Branch.STATIONARY:
        return U_ONE - law_output
    if branch == Branch.ROLLING:
        return cut_fraction(law_output, efficiency)
    raise ValueError("invalid active branch")


def ignition_command(
    state: RuntimeState,
    stock_command: int,
    calibration: Calibration,
    *,
    apc_fallback: bool,
) -> int:
    stock_command &= 255
    if (
        state.phase != Phase.ACTIVE
        or state.branch == Branch.NONE
        or apc_fallback
        or not _integer(state.active_index_snapshot, 0, SLOT_COUNT - 1)
    ):
        return stock_command
    slot = calibration.slot(state.active_index_snapshot)
    return max(stock_command, min(stock_command + state.active_max_trim, slot.floor_command))


def _publish_actuation(state: RuntimeState, table: EfficiencyTable) -> RuntimeState:
    ready = state.actuation_ready and state.phase == Phase.ACTIVE and state.branch != Branch.NONE
    return replace(
        state,
        actuation_ready=ready,
        applied_efficiency=table.at(state.applied_trim),
        cut_fraction=actuation(
            state.branch, state.law_output, state.applied_trim, table, ready=ready
        ),
    )


def ignition_step(
    state: RuntimeState,
    stock_command: int,
    calibration: Calibration,
    table: EfficiencyTable,
    *,
    apc_fallback: bool = False,
) -> RuntimeState:
    """Publish one effective APC command for both schedulers and diagnostics."""
    if not _state_is_structurally_valid(state) or not (state.flags & Flag.CONFIG_VALID):
        return replace(
            state,
            stock_command=stock_command & 255,
            effective_command=stock_command & 255,
            applied_trim=0,
            applied_efficiency=U_ONE,
            actuation_ready=False,
            cut_fraction=0,
        )
    command = ignition_command(state, stock_command, calibration, apc_fallback=apc_fallback)
    ready = (
        state.phase == Phase.ACTIVE
        and state.branch != Branch.NONE
        and not apc_fallback
        and _integer(state.active_index_snapshot, 0, SLOT_COUNT - 1)
    )
    return _publish_actuation(
        replace(
            state,
            stock_command=stock_command & 255,
            effective_command=command,
            applied_trim=command - (stock_command & 255),
            actuation_ready=ready,
        ),
        table,
    )


def _publish_active(
    state: RuntimeState,
    flags: Flag,
    inputs: Inputs,
    calibration: Calibration,
    table: EfficiencyTable,
) -> RuntimeState:
    slot = calibration.slot(state.active_index_snapshot)
    if state.branch == Branch.STATIONARY:
        error = inputs.rpm_native - state.target_rpm_native
        max_trim = stationary_approach_trim(
            error, slot.stationary_trim, calibration.stationary_trim_band_native
        )
        state = replace(
            state,
            rpm_error_native=error,
            control_error=error,
            law_output=rpm_fraction(error, slot.stationary_soft_width_native),
            active_max_trim=max_trim,
            speed_error=0,
            integrator=0,
            torque_command=0,
            torque_fraction=0,
        )
    else:
        error = inputs.speed - state.target_speed
        proportional = proportional_fraction(error, calibration)
        integral = update_integrator(
            state.integrator, proportional, error, calibration, slot.rolling_ki
        )
        command = _clamp(proportional + (integral >> INTEGRATOR_SHIFT), 0, U_ONE)
        output = _clamp(
            command,
            state.torque_fraction - calibration.u_rate_limit,
            state.torque_fraction + calibration.u_rate_limit,
        )
        state = replace(
            state,
            speed_error=error,
            control_error=error,
            integrator=integral,
            torque_command=command,
            torque_fraction=output,
            law_output=output,
            active_max_trim=slot.rolling_trim,
        )
    flags |= Flag.ACTIVE | Flag.HOLD
    return _publish_actuation(replace(state, flags=flags), table)


def _abort_active(state: RuntimeState, flags: Flag, reason: AbortReason) -> StepResult:
    return StepResult(
        replace(
            state,
            phase=Phase.COOLDOWN,
            abort_reason=reason,
            flags=flags & ~ACTIVE_OUTPUT_FLAGS,
            rearm_ticks=0,
            actuation_ready=False,
            cut_fraction=0,
        )
    )


def _step_cooldown(
    state: RuntimeState, inputs: Inputs, calibration: Calibration, table: EfficiencyTable
) -> StepResult:
    if not calibration.is_valid() or not table.is_valid():
        return StepResult(
            replace(state, abort_reason=AbortReason.CONFIG_INVALID, flags=Flag(0), rearm_ticks=0)
        )
    if state.branch == Branch.STATIONARY:
        released = not inputs.brake_pressed or inputs.pedal < calibration.stationary_min_pedal
    elif state.branch == Branch.ROLLING:
        released = inputs.button == BUTTON_RELEASED
    else:
        released = inputs.button == BUTTON_RELEASED and not inputs.brake_pressed
    if not released:
        return StepResult(replace(state, rearm_ticks=0))
    ticks = state.rearm_ticks + 1
    if ticks < calibration.rearm_ticks:
        return StepResult(replace(state, rearm_ticks=ticks))
    return StepResult(
        replace(
            state,
            phase=Phase.IDLE,
            flags=Flag(0),
            branch=Branch.NONE,
            active_max_trim=0,
            run_ticks=0,
            rearm_ticks=0,
        )
    )


def _prepare_idle_branch(
    state: RuntimeState, inputs: Inputs, calibration: Calibration
) -> tuple[RuntimeState, Branch, int]:
    if not calibration.is_valid():
        return state, Branch.NONE, 0
    branch = (
        Branch.STATIONARY if inputs.speed < calibration.stationary_max_speed else Branch.ROLLING
    )
    target_speed = _clamp(state.cancel_speed_capture + calibration.target_speed_offset, 0, 65535)
    if branch == Branch.ROLLING and target_speed < calibration.rolling_min_speed:
        state = replace(state, input_status=state.input_status & ~16)
    return state, branch, target_speed


def _check_rolling_entry_window(
    state: RuntimeState,
    flags: Flag,
    target_speed: int,
    inputs: Inputs,
    calibration: Calibration,
) -> tuple[RuntimeState, AbortReason]:
    error = inputs.speed - target_speed
    reason = AbortReason.NONE
    if error > calibration.abort_above:
        reason = AbortReason.SPEED_ABOVE_WINDOW
    elif error < -calibration.abort_below:
        reason = AbortReason.SPEED_BELOW_WINDOW
    if reason != AbortReason.NONE:
        return replace(state, abort_reason=reason, flags=flags & ~Flag.SPEED_OK), reason
    return state, AbortReason.NONE


def _build_active_state(
    state: RuntimeState,
    branch: Branch,
    target_speed: int,
    inputs: Inputs,
    calibration: Calibration,
) -> RuntimeState:
    slot = calibration.slot(inputs.active_index)
    if branch == Branch.STATIONARY:
        target_rpm = effective_stationary_target_rpm(
            inputs.active_index, calibration, state.live_rpm_offsets
        )
        init_error = inputs.rpm_native - target_rpm
        init_trim = stationary_approach_trim(
            init_error, slot.stationary_trim, calibration.stationary_trim_band_native
        )
        return replace(
            state,
            phase=Phase.ACTIVE,
            active_index_snapshot=inputs.active_index,
            branch=Branch.STATIONARY,
            captured_rpm_native=inputs.rpm_native,
            target_speed=0,
            target_rpm_native=target_rpm,
            selected_target=target_rpm,
            torque_fraction=0,
            integrator=0,
            speed_error=0,
            rpm_error_native=0,
            torque_command=0,
            run_ticks=0,
            rearm_ticks=0,
            actuation_ready=False,
            cut_fraction=0,
            active_max_trim=init_trim,
            tach_display_timer=0,
            tach_display_rpm_native=0,
        )
    return replace(
        state,
        phase=Phase.ACTIVE,
        active_index_snapshot=inputs.active_index,
        branch=Branch.ROLLING,
        captured_rpm_native=inputs.rpm_native,
        target_speed=target_speed,
        target_rpm_native=0,
        selected_target=target_speed,
        torque_fraction=U_ONE,
        integrator=0,
        speed_error=0,
        rpm_error_native=0,
        torque_command=0,
        run_ticks=0,
        rearm_ticks=0,
        actuation_ready=False,
        cut_fraction=0,
        active_max_trim=slot.rolling_trim,
        tach_display_timer=0,
        tach_display_rpm_native=0,
    )


def _active_abort_reason(state: RuntimeState, inputs: Inputs, reason: AbortReason) -> AbortReason:
    if state.branch == Branch.STATIONARY:
        return AbortReason.BRAKE_RELEASED if not inputs.brake_pressed else reason
    if inputs.button == BUTTON_SET:
        return AbortReason.MAP_REQUEST
    if inputs.button == BUTTON_RELEASED:
        return AbortReason.BUTTON_RELEASED
    return reason


def _check_active_exit(
    state: RuntimeState,
    flags: Flag,
    reason: AbortReason,
    inputs: Inputs,
    calibration: Calibration,
) -> StepResult | None:
    if inputs.active_index != state.active_index_snapshot:
        return _abort_active(state, flags, AbortReason.MAP_CHANGED)
    if reason != AbortReason.NONE:
        return _abort_active(state, flags, _active_abort_reason(state, inputs, reason))
    timeout = (
        calibration.stationary_timeout_ticks
        if state.branch == Branch.STATIONARY
        else calibration.rolling_timeout_ticks
    )
    if state.run_ticks + 1 >= timeout:
        return _abort_active(state, flags & ~Flag.TIMER_OK, AbortReason.TIMEOUT)
    return None


def engine_step(
    state: RuntimeState, inputs: Inputs, calibration: Calibration, table: EfficiencyTable
) -> StepResult:
    """Advance Launch Control by one 10.24 ms scheduler tick."""
    if not _state_is_structurally_valid(state):
        return StepResult(
            RuntimeState(phase=Phase.COOLDOWN, abort_reason=AbortReason.STATE_CORRUPT),
            LimiterAction.RESTORE_MAP_1,
            0,
            reset_event_instrumentation=True,
        )
    state = _sample(state, inputs, calibration)
    state = _step_live_adjust(state, inputs, calibration)

    if state.phase == Phase.COOLDOWN:
        return _step_cooldown(state, inputs, calibration, table)

    branch = state.branch
    target_speed = state.target_speed
    if state.phase == Phase.IDLE:
        state, branch, target_speed = _prepare_idle_branch(state, inputs, calibration)

    flags, reason = evaluate_gates(
        inputs,
        calibration,
        branch,
        target_speed=target_speed
        if state.phase == Phase.ACTIVE and branch == Branch.ROLLING
        else None,
        capture_valid=bool(state.input_status & 16),
    )
    if not table.is_valid():
        flags &= ~Flag.CONFIG_VALID
        reason = AbortReason.CONFIG_INVALID

    if state.phase == Phase.IDLE:
        state = replace(state, flags=flags, abort_reason=reason)
        if reason == AbortReason.NONE and branch == Branch.ROLLING:
            state, reason = _check_rolling_entry_window(
                state, flags, target_speed, inputs, calibration
            )
        if reason != AbortReason.NONE:
            return StepResult(state)
        active = _build_active_state(state, branch, target_speed, inputs, calibration)
        return StepResult(_publish_active(active, flags, inputs, calibration, table))

    exit_result = _check_active_exit(state, flags, reason, inputs, calibration)
    if exit_result is not None:
        return exit_result
    return StepResult(
        _publish_active(
            replace(state, run_ticks=state.run_ticks + 1, abort_reason=AbortReason.NONE),
            flags,
            inputs,
            calibration,
            table,
        )
    )


def step(
    state: RuntimeState, inputs: Inputs, calibration: Calibration, table: EfficiencyTable
) -> StepResult:
    return engine_step(state, inputs, calibration, table)
