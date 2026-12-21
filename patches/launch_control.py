#!/usr/bin/env python3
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

from dataclasses import dataclass, replace
from enum import IntEnum, IntFlag
import struct

CONFIG_MAGIC = b"LCCF"
CONFIG_SCHEMA_VERSION = 1
CONFIG_SENTINEL = 0xA55A
SLOT_COUNT = 5
SLOT_OFFSET = 0x30
SLOT_SIZE = 12
CONFIG_HEAD_FORMAT = ">4s6B10HhBBHHBB4H"
SLOT_FORMAT = ">3H4BH"
CONFIG_FORMAT = CONFIG_HEAD_FORMAT + SLOT_FORMAT[1:] * SLOT_COUNT + "H"
CONFIG_SIZE = struct.calcsize(CONFIG_FORMAT)
assert struct.calcsize(CONFIG_HEAD_FORMAT) == SLOT_OFFSET
assert struct.calcsize(SLOT_FORMAT) == SLOT_SIZE
assert CONFIG_SIZE == 110

TRIM_MAX = 40
FLOOR_COMMAND_MAX = 120
EFFICIENCY_TABLE_SIZE = 82
LIVE_RPM_MAX_CAP = 655  # 8187.5 RPM -> 655 * 100 = 65500 <= 0xFFFF CAN wire
TACH_DISPLAY_TICKS = 195  # ~2.0 s at 10.24 ms scheduler tick
TACH_WIRE_MULTIPLIER = 100  # 12.5 RPM/count * 8 wire/RPM = 100 exact

ENGINE_STATE_SIZE = 28
BASE_STATE_SIZE = 44
EXTENSION_STATE_SIZE = 32
LIVE_ADJUST_STATE_SIZE = 32

U_ONE = 1000
INTEGRATOR_SHIFT = 4
SPEED_FRAME_AGE_LIMIT_MAX = 254

BUTTON_RELEASED = 0x20
BUTTON_CANCEL = 0x02
BUTTON_SET = 0x08
BUTTON_RES = 0x10
MAIN_PRESSED_MASK = 0x80
HCAN1_INITIALIZED_MASK = 0x01
PL4_READY_MASK = 0x80

ASCD_FEEDBACK_MASK = 0x70
ASCD_FEEDBACK_OFF = 0x00
ASCD_FEEDBACK_CRUISE = 0x50
ASCD_FEEDBACK_CRUISE_SET = 0x40

SPARK_CYLINDER_COUNT = 6
SPARK_CUT_ONE = 6 * U_ONE
SPARK_CYLINDER_OFFSETS = (250, 2250, 4250, 1250, 3250, 5250)
MISFIRE_MARKER = 1
MISFIRE_CALIBRATION_ADDRESS = 0x00008C2E
MISFIRE_RELEASE_EVENTS = 14
QUIET_EVENTS_MAX = 255


class Phase(IntEnum):
    IDLE = 0
    ACTIVE = 1
    COOLDOWN = 2


class Branch(IntEnum):
    NONE = 0
    STATIONARY = 1
    ROLLING = 2


class Flag(IntFlag):
    CONFIG_VALID = 1 << 0
    MAP_ENABLED = 1 << 1
    SELECTOR_IDLE = 1 << 2
    FEEDBACK_IDLE = 1 << 3
    MAIN_RELEASED = 1 << 4
    TRIGGER_HELD = 1 << 5
    SPEED_OK = 1 << 6
    RPM_OK = 1 << 7
    PEDAL_OK = 1 << 8
    COOLANT_OK = 1 << 9
    SPEED_FRAME_OK = 1 << 10
    TIMER_OK = 1 << 11
    ACTIVE = 1 << 12
    BRAKE_HELD = 1 << 13
    HOLD = 1 << 14


ACTIVE_OUTPUT_FLAGS = Flag.ACTIVE | Flag.HOLD
VALID_FLAGS = (1 << 15) - 1


class AdjustFlag(IntFlag):
    PERMITTED = 1 << 0
    TACH_ACTIVE = 1 << 1
    BRAKE_PRESSED = 1 << 2
    STATIONARY_LIVE = 1 << 3
    ACCEL_PRESSED = 1 << 4
    CLAMPED_MIN = 1 << 5
    CLAMPED_MAX = 1 << 6


class AbortReason(IntEnum):
    NONE = 0
    CONFIG_INVALID = 1
    MAP_INDEX_INVALID = 2
    MAP_DISABLED = 3
    SELECTOR_BUSY = 4
    FEEDBACK_BUSY = 5
    MAIN_PRESSED = 6
    BUTTON_RELEASED = 7
    BUTTON_INVALID = 8
    SPEED_LOW = 9
    RPM_LOW = 10
    PEDAL_LOW = 11
    COOLANT_OUTSIDE = 12
    SPEED_FRAME_STALE = 13
    TIMEOUT = 14
    MAP_REQUEST = 15
    STATE_CORRUPT = 16
    MAP_CHANGED = 17
    BRAKE_RELEASED = 18
    SPEED_HIGH = 19
    SPEED_ABOVE_WINDOW = 20
    SPEED_BELOW_WINDOW = 21
    SPEED_VALUE_INVALID = 22
    SPEED_SOURCE_NOT_READY = 23
    RPM_INPUT_INVALID = 24
    CANCEL_CAPTURE_INVALID = 25
    MENU_OPEN = 26


class LimiterAction(IntEnum):
    NONE = 0
    RESTORE_MAP_1 = 1


def _clamp(value: int, low: int, high: int) -> int:
    return min(high, max(low, value))


def _integer(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def trim_efficiency(value: int) -> int:
    if not _integer(value, 0, 255):
        raise ValueError("F value lies outside one byte")
    return (256 - value) * U_ONE // 256


@dataclass(frozen=True)
class EfficiencyTable:
    """Derived efficiency E[0..40] from stock spark-efficiency table F."""

    values: tuple[int, ...] = (U_ONE,) * 41

    def is_valid(self) -> bool:
        return (
            isinstance(self.values, tuple)
            and len(self.values) == 41
            and self.values[0] == U_ONE
            and all(_integer(value, 1, U_ONE) for value in self.values)
        )

    def at(self, applied_trim: int) -> int:
        if not self.is_valid() or not _integer(applied_trim, 0, TRIM_MAX):
            raise ValueError("invalid efficiency table or applied trim")
        return self.values[applied_trim]

    def to_bytes(self) -> bytes:
        if not self.is_valid():
            raise ValueError("invalid efficiency table")
        return struct.pack(">41H", *self.values)

    @classmethod
    def from_bytes(cls, data: bytes) -> "EfficiencyTable":
        if len(data) != EFFICIENCY_TABLE_SIZE:
            raise ValueError("efficiency table must contain 82 bytes")
        result = cls(struct.unpack(">41H", data))
        if not result.is_valid():
            raise ValueError("invalid efficiency table")
        return result

    @classmethod
    def from_curve(cls, axis: tuple[int, ...] | list[int], values: tuple[int, ...] | list[int]) -> "EfficiencyTable":
        if (
            len(axis) != 16
            or len(values) != 16
            or any(not _integer(x, 0, 255) for x in (*axis, *values))
            or axis[0] != 0
            or axis[-1] < TRIM_MAX
            or any(a >= b for a, b in zip(axis, axis[1:]))
        ):
            raise ValueError("trim efficiency axis must increase from 0 through 40")
        result = [U_ONE]
        for trim in range(1, TRIM_MAX + 1):
            for i, (low, high) in enumerate(zip(axis, axis[1:])):
                if low <= trim <= high:
                    value = values[i] + (values[i + 1] - values[i]) * (trim - low) // (high - low)
                    result.append(trim_efficiency(value))
                    break
        return cls(tuple(result))


@dataclass(frozen=True)
class Slot:
    stationary_rpm_native: int = 320        # 4000 RPM (12.5 RPM/count)
    stationary_soft_width_native: int = 20  # 250 RPM soft zone (0 = hard two-step)
    rolling_ki: int = 4
    stationary_trim: int = 20
    rolling_trim: int = 20
    floor_command: int = 120                # 110 - 120 = -10 deg BTDC
    reserved_09: int = 0
    reserved_0a: int = 0

    def is_valid(self, min_rpm_native: int, live_rpm_min_native: int, live_rpm_max_native: int) -> bool:
        return (
            _integer(self.stationary_rpm_native, live_rpm_min_native, live_rpm_max_native)
            and _integer(self.stationary_soft_width_native, 0, 32767)
            and self.stationary_soft_width_native < live_rpm_min_native - min_rpm_native
            and _integer(self.rolling_ki, 0, 32767)
            and _integer(self.stationary_trim, 0, TRIM_MAX)
            and _integer(self.rolling_trim, 0, TRIM_MAX)
            and _integer(self.floor_command, 0, FLOOR_COMMAND_MAX)
            and _integer(self.reserved_09, 0, 0)
            and _integer(self.reserved_0a, 0, 0)
        )


DEFAULT_SLOTS = tuple(Slot() for _ in range(SLOT_COUNT))


@dataclass(frozen=True)
class Calibration:
    stationary_enable_mask: int = 0x00
    rolling_enable_mask: int = 0x00
    coolant_min: int = 0
    coolant_max: int = 255
    speed_frame_age_limit: int = 10
    stationary_max_speed: int = 50          # 5.0 km/h (0.1 km/h units)
    rolling_min_speed: int = 200            # 20.0 km/h
    rolling_max_speed: int = 1200           # 120.0 km/h (0 disables upper bound)
    min_rpm_native: int = 40                # 500 RPM (above 0 so MSCF v2 RPM==0 stays disjoint)
    stationary_min_pedal: int = 100         # ~45% pedal on 0xFFFF2672 (45..170)
    rolling_min_pedal: int = 1
    stationary_trim_band_native: int = 32   # 400 RPM approach band (0 = immediate)
    rpm_step_native: int = 8                # 100 RPM per RES/SET edge (0 = disabled)
    live_rpm_min_native: int = 144          # 1800 RPM
    live_rpm_max_native: int = 440          # 5500 RPM
    target_speed_offset: int = 0
    window_width: int = 40
    window_top: int = 20
    u_rate_limit: int = 20
    integrator_limit: int = 500
    abort_above: int = 150
    abort_below: int = 100
    stationary_timeout_ticks: int = 488     # ~5.0 s (AT converter thermal protection)
    rolling_timeout_ticks: int = 781        # ~8.0 s
    rearm_ticks: int = 98                   # ~1.0 s
    magic: bytes = CONFIG_MAGIC
    schema_version: int = CONFIG_SCHEMA_VERSION
    head_sentinel: int = CONFIG_SENTINEL
    slots: tuple[Slot, ...] = DEFAULT_SLOTS
    tail_sentinel: int = CONFIG_SENTINEL

    def slot(self, index: int) -> Slot:
        return self.slots[index]

    def stationary_enabled_for(self, index: int) -> bool:
        return _integer(index, 0, SLOT_COUNT - 1) and bool(self.stationary_enable_mask & (1 << index))

    def rolling_enabled_for(self, index: int) -> bool:
        return _integer(index, 0, SLOT_COUNT - 1) and bool(self.rolling_enable_mask & (1 << index))

    def is_valid(self) -> bool:
        if self.magic != CONFIG_MAGIC:
            return False
        ranges = (
            (self.schema_version, CONFIG_SCHEMA_VERSION, CONFIG_SCHEMA_VERSION),
            (self.stationary_enable_mask, 0, 31),
            (self.rolling_enable_mask, 0, 31),
            (self.coolant_min, 0, 255),
            (self.coolant_max, 0, 255),
            (self.speed_frame_age_limit, 1, SPEED_FRAME_AGE_LIMIT_MAX),
            (self.stationary_max_speed, 1, 65535),
            (self.rolling_min_speed, 1, 65535),
            (self.rolling_max_speed, 0, 65535),
            (self.min_rpm_native, 1, LIVE_RPM_MAX_CAP - 1),
            (self.stationary_min_pedal, 1, 65535),
            (self.rolling_min_pedal, 0, 65535),
            (self.stationary_trim_band_native, 0, 32767),
            (self.rpm_step_native, 0, 32767),
            (self.live_rpm_min_native, 1, LIVE_RPM_MAX_CAP),
            (self.live_rpm_max_native, 1, LIVE_RPM_MAX_CAP),
            (self.target_speed_offset, -32768, 32767),
            (self.window_width, 1, 255),
            (self.window_top, 0, 255),
            (self.u_rate_limit, 1, U_ONE),
            (self.integrator_limit, 0, U_ONE),
            (self.abort_above, 1, 255),
            (self.abort_below, 1, 255),
            (self.stationary_timeout_ticks, 1, 32767),
            (self.rolling_timeout_ticks, 1, 32767),
            (self.rearm_ticks, 1, 32767),
            (self.head_sentinel, CONFIG_SENTINEL, CONFIG_SENTINEL),
            (self.tail_sentinel, CONFIG_SENTINEL, CONFIG_SENTINEL),
        )
        if not all(_integer(val, low, high) for val, low, high in ranges):
            return False
        if self.coolant_min > self.coolant_max:
            return False
        if self.rolling_min_speed < self.stationary_max_speed:
            return False
        if self.rolling_max_speed and self.rolling_max_speed < self.rolling_min_speed:
            return False
        if not (self.min_rpm_native < self.live_rpm_min_native <= self.live_rpm_max_native):
            return False
        if not (-self.abort_above < self.target_speed_offset < self.abort_below):
            return False
        if not isinstance(self.slots, tuple) or len(self.slots) != SLOT_COUNT:
            return False
        return all(
            isinstance(slot, Slot)
            and slot.is_valid(self.min_rpm_native, self.live_rpm_min_native, self.live_rpm_max_native)
            for slot in self.slots
        )

    def to_bytes(self) -> bytes:
        return struct.pack(
            CONFIG_FORMAT,
            self.magic,
            self.schema_version,
            self.stationary_enable_mask,
            self.rolling_enable_mask,
            self.coolant_min,
            self.coolant_max,
            self.speed_frame_age_limit,
            self.stationary_max_speed,
            self.rolling_min_speed,
            self.rolling_max_speed,
            self.min_rpm_native,
            self.stationary_min_pedal,
            self.rolling_min_pedal,
            self.stationary_trim_band_native,
            self.rpm_step_native,
            self.live_rpm_min_native,
            self.live_rpm_max_native,
            self.target_speed_offset,
            self.window_width,
            self.window_top,
            self.u_rate_limit,
            self.integrator_limit,
            self.abort_above,
            self.abort_below,
            self.stationary_timeout_ticks,
            self.rolling_timeout_ticks,
            self.rearm_ticks,
            self.head_sentinel,
            *(
                value
                for slot in self.slots
                for value in (
                    slot.stationary_rpm_native,
                    slot.stationary_soft_width_native,
                    slot.rolling_ki,
                    slot.stationary_trim,
                    slot.rolling_trim,
                    slot.floor_command,
                    slot.reserved_09,
                    slot.reserved_0a,
                )
            ),
            self.tail_sentinel,
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "Calibration":
        if len(data) != CONFIG_SIZE:
            raise ValueError(f"LCCF configuration is {len(data)} bytes, expected {CONFIG_SIZE}")
        v = struct.unpack(CONFIG_FORMAT, data)
        head_names = (
            "magic",
            "schema_version",
            "stationary_enable_mask",
            "rolling_enable_mask",
            "coolant_min",
            "coolant_max",
            "speed_frame_age_limit",
            "stationary_max_speed",
            "rolling_min_speed",
            "rolling_max_speed",
            "min_rpm_native",
            "stationary_min_pedal",
            "rolling_min_pedal",
            "stationary_trim_band_native",
            "rpm_step_native",
            "live_rpm_min_native",
            "live_rpm_max_native",
            "target_speed_offset",
            "window_width",
            "window_top",
            "u_rate_limit",
            "integrator_limit",
            "abort_above",
            "abort_below",
            "stationary_timeout_ticks",
            "rolling_timeout_ticks",
            "rearm_ticks",
            "head_sentinel",
        )
        head_count = len(head_names)
        slots = tuple(Slot(*v[head_count + 8 * i : head_count + 8 * (i + 1)]) for i in range(SLOT_COUNT))
        return cls(**dict(zip(head_names, v[:head_count])), slots=slots, tail_sentinel=v[-1])


@dataclass(frozen=True)
class Inputs:
    active_index: int = 0
    selector_phase: int = 0
    selection_count: int = 0
    selector_elapsed: int = 0
    feedback_pulses: int = 0
    feedback_phase: int = 0
    feedback_ticks: int = 0
    feedback_reserved: int = 0
    menu_open: bool = False
    ascd_status: int = 0
    button: int = BUTTON_RELEASED
    brake_pressed: bool = False
    stationary_live: bool = False
    accel_pressed: bool = False
    speed: int = 0
    speed_frame_age: int = 0
    hcan1_state: int = 0
    port_input_state: int = 0
    speed_wire_word: int = 0xFFFF
    rpm_native: int = 0
    pedal: int = 0
    coolant: int = 0


@dataclass(frozen=True)
class RuntimeState:
    phase: Phase = Phase.IDLE
    abort_reason: AbortReason = AbortReason.NONE
    flags: Flag = Flag(0)
    active_index_snapshot: int = 0
    branch: Branch = Branch.NONE
    run_ticks: int = 0
    rearm_ticks: int = 0
    captured_rpm_native: int = 0
    target_speed: int = 0
    torque_fraction: int = 0
    speed_error: int = 0
    integrator: int = 0
    target_rpm_native: int = 0
    torque_command: int = 0
    rpm_error_native: int = 0
    cut_fraction: int = 0
    active_max_trim: int = 0
    # Extension diagnostics (0xFFFF6100..0xFFFF611F)
    input_status: int = 0
    control_error: int = 0
    rpm_sample_native: int = 0
    speed_sample: int = 0
    stock_command: int = 0
    effective_command: int = 0
    applied_trim: int = 0
    actuation_ready: bool = False
    applied_efficiency: int = U_ONE
    accepted_button: int = 0
    speed_age: int = 0
    law_output: int = 0
    cancel_speed_capture: int = 0
    selected_target: int = 0
    # Live stationary RPM adjustment state (0xFFFF6120..0xFFFF613F)
    live_rpm_offsets: tuple[int, ...] = (0,) * SLOT_COUNT
    tach_display_timer: int = 0
    tach_display_rpm_native: int = 0
    prev_adjust_button: int = BUTTON_RELEASED
    adjust_status: AdjustFlag = AdjustFlag(0)

    @property
    def wire_mode_trim(self) -> int:
        return (
            self.applied_trim
            | (int(self.branch == Branch.ROLLING) << 6)
            | (int(self.actuation_ready) << 7)
        )

    @property
    def wire_efficiency(self) -> int:
        return (
            self.applied_efficiency
            | (int(self.branch == Branch.ROLLING) << 14)
            | (int(self.actuation_ready) << 15)
        )

    @property
    def wire_status(self) -> int:
        return (
            int(self.branch)
            | ((self.input_status & 7) << 2)
            | (int(self.accepted_button == BUTTON_CANCEL) << 5)
            | (int(self.accepted_button == BUTTON_RELEASED) << 6)
            | (int(self.actuation_ready) << 7)
        )


@dataclass(frozen=True)
class StepResult:
    state: RuntimeState
    limiter_action: LimiterAction = LimiterAction.NONE
    limiter_index: int = 0
    reset_event_instrumentation: bool = False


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


def _step_live_adjust(state: RuntimeState, inputs: Inputs, calibration: Calibration) -> RuntimeState:
    """Service stationary brake + RES/SET live RPM adjustment and tach timer."""
    valid = calibration.is_valid()
    index_valid = _integer(inputs.active_index, 0, SLOT_COUNT - 1)
    selector_idle = not any((inputs.selector_phase, inputs.selection_count, inputs.selector_elapsed))
    main_off = not bool(inputs.ascd_status & MAIN_PRESSED_MASK)

    timer = state.tach_display_timer
    tach_rpm = state.tach_display_rpm_native
    if state.phase != Phase.IDLE or not inputs.stationary_live or inputs.accel_pressed:
        timer = 0
        tach_rpm = 0
    elif timer > 0:
        timer -= 1
        if timer == 0:
            tach_rpm = 0

    permitted = (
        valid
        and calibration.rpm_step_native > 0
        and index_valid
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

    offsets = list(state.live_rpm_offsets)
    adj_flags = AdjustFlag(0)
    if inputs.brake_pressed:
        adj_flags |= AdjustFlag.BRAKE_PRESSED
    if inputs.stationary_live:
        adj_flags |= AdjustFlag.STATIONARY_LIVE
    if inputs.accel_pressed:
        adj_flags |= AdjustFlag.ACCEL_PRESSED

    if permitted:
        adj_flags |= AdjustFlag.PERMITTED
        slot_idx = inputs.active_index
        base_rpm = calibration.slot(slot_idx).stationary_rpm_native
        current = effective_stationary_target_rpm(slot_idx, calibration, state.live_rpm_offsets)
        new_target: int | None = None
        if inputs.button == BUTTON_RES and state.prev_adjust_button != BUTTON_RES:
            new_target = min(calibration.live_rpm_max_native, current + calibration.rpm_step_native)
            if new_target == calibration.live_rpm_max_native:
                adj_flags |= AdjustFlag.CLAMPED_MAX
        elif inputs.button == BUTTON_SET and state.prev_adjust_button != BUTTON_SET:
            new_target = max(calibration.live_rpm_min_native, current - calibration.rpm_step_native)
            if new_target == calibration.live_rpm_min_native:
                adj_flags |= AdjustFlag.CLAMPED_MIN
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


def evaluate_gates(
    inputs: Inputs,
    calibration: Calibration,
    branch: Branch,
    *,
    target_speed: int | None = None,
    capture_valid: bool = True,
) -> tuple[Flag, AbortReason]:
    """Publish all satisfied gates and preserve the first failure by priority."""
    flags, reason = Flag(0), AbortReason.NONE

    def gate(condition: bool, flag: Flag, failure: AbortReason) -> None:
        nonlocal flags, reason
        if condition:
            flags |= flag
        elif reason == AbortReason.NONE:
            reason = failure

    valid = calibration.is_valid()
    index_valid = _integer(inputs.active_index, 0, SLOT_COUNT - 1)
    if inputs.brake_pressed:
        flags |= Flag.BRAKE_HELD

    gate(valid, Flag.CONFIG_VALID, AbortReason.CONFIG_INVALID)
    gate(index_valid, Flag(0), AbortReason.MAP_INDEX_INVALID)
    if branch == Branch.STATIONARY:
        enabled = valid and index_valid and calibration.stationary_enabled_for(inputs.active_index)
    elif branch == Branch.ROLLING:
        enabled = valid and index_valid and calibration.rolling_enabled_for(inputs.active_index)
    else:
        enabled = False
    gate(enabled, Flag.MAP_ENABLED, AbortReason.MAP_DISABLED)
    gate(
        not any((inputs.selector_phase, inputs.selection_count, inputs.selector_elapsed)),
        Flag.SELECTOR_IDLE,
        AbortReason.SELECTOR_BUSY,
    )
    gate(not inputs.menu_open, Flag(0), AbortReason.MENU_OPEN)
    gate(
        not any((inputs.feedback_pulses, inputs.feedback_phase, inputs.feedback_ticks, inputs.feedback_reserved)),
        Flag.FEEDBACK_IDLE,
        AbortReason.FEEDBACK_BUSY,
    )

    if branch == Branch.STATIONARY:
        if not (inputs.ascd_status & MAIN_PRESSED_MASK):
            flags |= Flag.MAIN_RELEASED
        stationary_pedal_ok = valid and _integer(inputs.pedal, calibration.stationary_min_pedal, 65535)
        if inputs.brake_pressed and stationary_pedal_ok:
            flags |= Flag.TRIGGER_HELD
        gate(inputs.brake_pressed, Flag(0), AbortReason.BRAKE_RELEASED)
    else:
        gate(not (inputs.ascd_status & MAIN_PRESSED_MASK), Flag.MAIN_RELEASED, AbortReason.MAIN_PRESSED)
        gate(inputs.button == BUTTON_CANCEL, Flag.TRIGGER_HELD, AbortReason.BUTTON_INVALID)

    gate(speed_source_ready(inputs), Flag(0), AbortReason.SPEED_SOURCE_NOT_READY)
    gate(speed_value_valid(inputs), Flag(0), AbortReason.SPEED_VALUE_INVALID)
    gate(
        valid and _integer(inputs.speed_frame_age, 0, calibration.speed_frame_age_limit),
        Flag(0),
        AbortReason.SPEED_FRAME_STALE,
    )
    if branch == Branch.ROLLING:
        gate(capture_valid, Flag(0), AbortReason.CANCEL_CAPTURE_INVALID)
    if valid and _speed_usable(inputs, calibration):
        flags |= Flag.SPEED_FRAME_OK

    if branch == Branch.STATIONARY:
        gate(valid and inputs.speed < calibration.stationary_max_speed, Flag.SPEED_OK, AbortReason.SPEED_HIGH)
    else:
        low = valid and inputs.speed >= calibration.rolling_min_speed
        high = valid and (not calibration.rolling_max_speed or inputs.speed <= calibration.rolling_max_speed)
        if target_speed is None:
            gate(low, Flag(0), AbortReason.SPEED_LOW)
            gate(high, Flag(0), AbortReason.SPEED_HIGH)
        else:
            error = inputs.speed - target_speed
            high = valid and error <= calibration.abort_above
            low = valid and error >= -calibration.abort_below
            gate(high, Flag(0), AbortReason.SPEED_ABOVE_WINDOW)
            gate(low, Flag(0), AbortReason.SPEED_BELOW_WINDOW)
        if low and high:
            flags |= Flag.SPEED_OK

    gate(_integer(inputs.rpm_native, 0, 32767), Flag(0), AbortReason.RPM_INPUT_INVALID)
    gate(
        valid and _integer(inputs.rpm_native, calibration.min_rpm_native, 32767),
        Flag.RPM_OK,
        AbortReason.RPM_LOW,
    )
    min_pedal = calibration.stationary_min_pedal if branch == Branch.STATIONARY else calibration.rolling_min_pedal
    gate(valid and _integer(inputs.pedal, min_pedal, 65535), Flag.PEDAL_OK, AbortReason.PEDAL_LOW)
    gate(
        valid and _integer(inputs.coolant, calibration.coolant_min, calibration.coolant_max),
        Flag.COOLANT_OK,
        AbortReason.COOLANT_OUTSIDE,
    )
    gate(valid, Flag.TIMER_OK, AbortReason.CONFIG_INVALID)
    return flags, reason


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


def cut_fraction(torque_fraction: int, efficiency: int) -> int:
    if not _integer(torque_fraction, 0, U_ONE) or not _integer(efficiency, 1, U_ONE):
        raise ValueError("invalid torque fraction or efficiency")
    return U_ONE - min(U_ONE, U_ONE * torque_fraction // efficiency)


def actuation(
    branch: Branch, law_output: int, applied_trim: int, table: EfficiencyTable, ready: bool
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
    state: RuntimeState, stock_command: int, calibration: Calibration, apc_fallback: bool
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
        cut_fraction=actuation(state.branch, state.law_output, state.applied_trim, table, ready),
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
    command = ignition_command(state, stock_command, calibration, apc_fallback)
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


def _state_is_structurally_valid(state: RuntimeState) -> bool:
    try:
        phase = Phase(state.phase)
        branch = Branch(state.branch)
        AbortReason(state.abort_reason)
    except (TypeError, ValueError):
        return False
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
    if (
        not _integer(state.active_index_snapshot, 0, SLOT_COUNT - 1)
        or not all(_integer(x, 0, 65535) for x in words)
        or not all(
            _integer(x, -32768, 32767)
            for x in (state.speed_error, state.rpm_error_native, state.integrator, state.control_error)
        )
        or not all(
            _integer(x, 0, U_ONE)
            for x in (state.torque_fraction, state.torque_command, state.cut_fraction, state.law_output)
        )
        or not _integer(state.applied_trim, 0, TRIM_MAX)
        or not _integer(state.active_max_trim, 0, TRIM_MAX)
        or not _integer(state.applied_efficiency, 1, U_ONE)
        or not all(
            _integer(x, 0, 255)
            for x in (state.stock_command, state.effective_command, state.accepted_button, state.speed_age)
        )
        or not _integer(state.input_status, 0, 31)
        or not isinstance(state.actuation_ready, bool)
        or not _integer(state.flags, 0, 65535)
        or (int(state.flags) & ~VALID_FLAGS)
        or not isinstance(state.live_rpm_offsets, tuple)
        or len(state.live_rpm_offsets) != SLOT_COUNT
        or not all(_integer(x, -32768, 32767) for x in state.live_rpm_offsets)
        or not _integer(state.tach_display_timer, 0, TACH_DISPLAY_TICKS)
        or not _integer(state.tach_display_rpm_native, 0, LIVE_RPM_MAX_CAP)
        or not _integer(state.prev_adjust_button, 0, 255)
        or not _integer(state.adjust_status, 0, 255)
    ):
        return False
    if state.effective_command - state.stock_command != state.applied_trim:
        return False
    if not state.actuation_ready and state.cut_fraction != 0:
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
                (state.target_speed, state.torque_fraction, state.speed_error, state.integrator, state.torque_command)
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


def engine_step(
    state: RuntimeState, inputs: Inputs, calibration: Calibration, table: EfficiencyTable
) -> StepResult:
    """Advance Launch Control by one 10.24 ms scheduler tick."""
    if not _state_is_structurally_valid(state):
        return StepResult(
            RuntimeState(phase=Phase.COOLDOWN, abort_reason=AbortReason.STATE_CORRUPT),
            LimiterAction.RESTORE_MAP_1,
            0,
            True,
        )
    state = _sample(state, inputs, calibration)
    state = _step_live_adjust(state, inputs, calibration)

    if state.phase == Phase.COOLDOWN:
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

    branch = state.branch
    target_speed = state.target_speed
    if state.phase == Phase.IDLE:
        branch = Branch.NONE
        if calibration.is_valid():
            branch = Branch.STATIONARY if inputs.speed < calibration.stationary_max_speed else Branch.ROLLING
            target_speed = _clamp(state.cancel_speed_capture + calibration.target_speed_offset, 0, 65535)
            if branch == Branch.ROLLING and target_speed < calibration.rolling_min_speed:
                state = replace(state, input_status=state.input_status & ~16)
        else:
            target_speed = 0

    flags, reason = evaluate_gates(
        inputs,
        calibration,
        branch,
        target_speed=target_speed if state.phase == Phase.ACTIVE and branch == Branch.ROLLING else None,
        capture_valid=bool(state.input_status & 16),
    )
    if not table.is_valid():
        flags &= ~Flag.CONFIG_VALID
        reason = AbortReason.CONFIG_INVALID

    if state.phase == Phase.IDLE:
        state = replace(state, flags=flags, abort_reason=reason)
        if reason == AbortReason.NONE and branch == Branch.ROLLING:
            error = inputs.speed - target_speed
            if error > calibration.abort_above:
                reason = AbortReason.SPEED_ABOVE_WINDOW
            elif error < -calibration.abort_below:
                reason = AbortReason.SPEED_BELOW_WINDOW
            if reason != AbortReason.NONE:
                state = replace(state, abort_reason=reason, flags=flags & ~Flag.SPEED_OK)
        if reason != AbortReason.NONE:
            return StepResult(state)
        slot = calibration.slot(inputs.active_index)
        if branch == Branch.STATIONARY:
            target_rpm = effective_stationary_target_rpm(
                inputs.active_index, calibration, state.live_rpm_offsets
            )
            init_error = inputs.rpm_native - target_rpm
            init_trim = stationary_approach_trim(
                init_error, slot.stationary_trim, calibration.stationary_trim_band_native
            )
            active = replace(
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
        else:
            active = replace(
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
        return StepResult(_publish_active(active, flags, inputs, calibration, table))

    if inputs.active_index != state.active_index_snapshot:
        return _abort_active(state, flags, AbortReason.MAP_CHANGED)
    if reason != AbortReason.NONE:
        if state.branch == Branch.STATIONARY:
            if not inputs.brake_pressed:
                reason = AbortReason.BRAKE_RELEASED
        else:
            if inputs.button == BUTTON_SET:
                reason = AbortReason.MAP_REQUEST
            elif inputs.button == BUTTON_RELEASED:
                reason = AbortReason.BUTTON_RELEASED
        return _abort_active(state, flags, reason)

    timeout = (
        calibration.stationary_timeout_ticks
        if state.branch == Branch.STATIONARY
        else calibration.rolling_timeout_ticks
    )
    ticks = state.run_ticks + 1
    if ticks >= timeout:
        return _abort_active(state, flags & ~Flag.TIMER_OK, AbortReason.TIMEOUT)
    return StepResult(
        _publish_active(
            replace(state, run_ticks=ticks, abort_reason=AbortReason.NONE),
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


def apply_dashboard_feedback(
    state: RuntimeState, serialized_status: int, *, map_feedback_active: bool = False
) -> int:
    if not _integer(serialized_status, 0, 255):
        raise ValueError("serialized ASCD status must fit in one byte")
    if map_feedback_active:
        return serialized_status
    if state.phase == Phase.ACTIVE:
        value = ASCD_FEEDBACK_CRUISE_SET
    elif state.phase == Phase.COOLDOWN:
        value = ASCD_FEEDBACK_OFF
    elif state.phase == Phase.IDLE and state.abort_reason != AbortReason.NONE and (state.flags & Flag.TRIGGER_HELD):
        value = ASCD_FEEDBACK_CRUISE
    else:
        return serialized_status
    return (serialized_status & ~ASCD_FEEDBACK_MASK) | value


@dataclass(frozen=True)
class SparkEvent:
    armed: bool = True
    eligible: bool = True
    cylinder: int = 1
    misfire_latch: int = 0


@dataclass(frozen=True)
class SparkCutState:
    quiet_events: int = 0
    cut_count: int = 0
    accumulators: tuple[int, ...] = (0,) * SPARK_CYLINDER_COUNT
    consumed_q_sum: int = 0
    eligible_event_counter: int = 0
    reset_phase: int = 0


@dataclass(frozen=True)
class SparkResult:
    state: SparkCutState
    cut_requested: bool
    misfire_latch: int


def spark_event(runtime: RuntimeState, cut: SparkCutState, event: SparkEvent) -> SparkResult:
    """Select one dwell-start veto via 6-cylinder Bresenham accumulators."""
    if not event.armed:
        return SparkResult(cut, False, event.misfire_latch)
    active = runtime.phase == Phase.ACTIVE and runtime.branch != Branch.NONE
    quiet = 0 if active else min(cut.quiet_events + 1, QUIET_EVENTS_MAX)
    latch = event.misfire_latch
    if active and latch == 0:
        latch = MISFIRE_MARKER
    elif runtime.phase == Phase.IDLE and latch == MISFIRE_MARKER and quiet >= MISFIRE_RELEASE_EVENTS:
        latch = 0
    cache = int(runtime.phase) + 1 if not active and runtime.phase in tuple(Phase) else 0
    cut = replace(cut, quiet_events=quiet, reset_phase=cache)
    reset = replace(cut, accumulators=SPARK_CYLINDER_OFFSETS)
    if not active or not _integer(runtime.cut_fraction, 0, U_ONE):
        return SparkResult(reset, False, latch)
    if not event.eligible or not _integer(event.cylinder, 1, SPARK_CYLINDER_COUNT):
        return SparkResult(cut, False, latch)
    index = event.cylinder - 1
    if not _integer(cut.accumulators[index], 0, SPARK_CUT_ONE - 1):
        return SparkResult(reset, False, latch)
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


def _pack_fields(buffer: bytearray, fields: tuple[tuple[str, int, str], ...], values: dict[str, int]) -> None:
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

    _pack_fields(base, BASE_STATE_FIELDS, {n: int(getattr(runtime, n)) for n, _, _ in BASE_STATE_FIELDS})
    _pack_fields(
        base, BASE_COUNTER_FIELDS, {"quiet_events": spark.quiet_events, "cut_counter": spark.cut_count}
    )
    if len(spark.accumulators) != SPARK_CYLINDER_COUNT:
        raise ValueError("actuator state must contain six accumulators")
    _pack_fields(
        base,
        BASE_ACCUMULATOR_FIELDS,
        {n: v for (n, _, _), v in zip(BASE_ACCUMULATOR_FIELDS, spark.accumulators)},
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
        {n: v for (n, _, _), v in zip(LIVE_ADJUST_OFFSET_FIELDS, runtime.live_rpm_offsets)},
    )
    _pack_fields(
        live_adjust,
        LIVE_ADJUST_FIELDS,
        {n: int(getattr(runtime, n)) for n, _, _ in LIVE_ADJUST_FIELDS},
    )
    return bytes(base), bytes(extension), bytes(live_adjust)


def decode_state(base: bytes, extension: bytes, live_adjust: bytes) -> tuple[RuntimeState, SparkCutState]:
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
    values = {**base_vals, **ext_vals}
    values["phase"] = Phase(values["phase"])
    values["abort_reason"] = AbortReason(values["abort_reason"])
    values["flags"] = Flag(values["flags"])
    values["branch"] = Branch(values["branch"])
    values["actuation_ready"] = bool(values["actuation_ready"])

    offsets_map = _unpack_fields(live_adjust, LIVE_ADJUST_OFFSET_FIELDS)
    adj_vals = _unpack_fields(live_adjust, LIVE_ADJUST_FIELDS)
    values["live_rpm_offsets"] = tuple(offsets_map[n] for n, _, _ in LIVE_ADJUST_OFFSET_FIELDS)
    values["tach_display_timer"] = adj_vals["tach_display_timer"]
    values["tach_display_rpm_native"] = adj_vals["tach_display_rpm_native"]
    values["prev_adjust_button"] = adj_vals["prev_adjust_button"]
    values["adjust_status"] = AdjustFlag(adj_vals["adjust_status"])

    runtime = RuntimeState(**values)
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
