"""LCCF v1 types, constants, configuration codec, and pure math helpers."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import IntEnum, IntFlag
from itertools import pairwise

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
if struct.calcsize(CONFIG_HEAD_FORMAT) != SLOT_OFFSET:
    raise RuntimeError("CONFIG_HEAD_FORMAT size mismatch")
if struct.calcsize(SLOT_FORMAT) != SLOT_SIZE:
    raise RuntimeError("SLOT_FORMAT size mismatch")
if CONFIG_SIZE != 110:
    raise RuntimeError("CONFIG_SIZE mismatch")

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


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_tuple(value: object) -> bool:
    return isinstance(value, tuple)


def _empty_flags() -> Flag:
    return Flag(0)


def _empty_adjust_flags() -> AdjustFlag:
    return AdjustFlag(0)


def trim_efficiency(value: int) -> int:
    if not _integer(value, 0, 255):
        raise ValueError("F value lies outside one byte")
    return (256 - value) * U_ONE // 256


def cut_fraction(torque_fraction: int, efficiency: int) -> int:
    if not _integer(torque_fraction, 0, U_ONE) or not _integer(efficiency, 1, U_ONE):
        raise ValueError("invalid torque fraction or efficiency")
    return U_ONE - min(U_ONE, U_ONE * torque_fraction // efficiency)


@dataclass(frozen=True)
class EfficiencyTable:
    """Derived efficiency E[0..40] from stock spark-efficiency table F."""

    values: tuple[int, ...] = (U_ONE,) * 41

    def is_valid(self) -> bool:
        return (
            _is_tuple(self.values)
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
    def from_bytes(cls, data: bytes) -> EfficiencyTable:
        if len(data) != EFFICIENCY_TABLE_SIZE:
            raise ValueError("efficiency table must contain 82 bytes")
        result = cls(struct.unpack(">41H", data))
        if not result.is_valid():
            raise ValueError("invalid efficiency table")
        return result

    @classmethod
    def from_curve(
        cls, axis: tuple[int, ...] | list[int], values: tuple[int, ...] | list[int]
    ) -> EfficiencyTable:
        if (
            len(axis) != 16
            or len(values) != 16
            or any(not _integer(x, 0, 255) for x in (*axis, *values))
            or axis[0] != 0
            or axis[-1] < TRIM_MAX
            or any(a >= b for a, b in pairwise(axis))
        ):
            raise ValueError("trim efficiency axis must increase from 0 through 40")
        result = [U_ONE]
        for trim in range(1, TRIM_MAX + 1):
            for i, (low, high) in enumerate(pairwise(axis)):
                if low <= trim <= high:
                    value = values[i] + (values[i + 1] - values[i]) * (trim - low) // (high - low)
                    result.append(trim_efficiency(value))
                    break
        return cls(tuple(result))


@dataclass(frozen=True)
class Slot:
    stationary_rpm_native: int = 320  # 4000 RPM (12.5 RPM/count)
    stationary_soft_width_native: int = 20  # 250 RPM soft zone (0 = hard two-step)
    rolling_ki: int = 4
    stationary_trim: int = 20
    rolling_trim: int = 20
    floor_command: int = 120  # 110 - 120 = -10 deg BTDC
    reserved_09: int = 0
    reserved_0a: int = 0

    def is_valid(
        self, min_rpm_native: int, live_rpm_min_native: int, live_rpm_max_native: int
    ) -> bool:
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
    stationary_max_speed: int = 50  # 5.0 km/h (0.1 km/h units)
    rolling_min_speed: int = 200  # 20.0 km/h
    rolling_max_speed: int = 1200  # 120.0 km/h (0 disables upper bound)
    min_rpm_native: int = 40  # 500 RPM (above 0 so MSCF v2 RPM==0 stays disjoint)
    stationary_min_pedal: int = 100  # ~45% pedal on 0xFFFF2672 (45..170)
    rolling_min_pedal: int = 1
    stationary_trim_band_native: int = 32  # 400 RPM approach band (0 = immediate)
    rpm_step_native: int = 8  # 100 RPM per RES/SET edge (0 = disabled)
    live_rpm_min_native: int = 144  # 1800 RPM
    live_rpm_max_native: int = 440  # 5500 RPM
    target_speed_offset: int = 0
    window_width: int = 40
    window_top: int = 20
    u_rate_limit: int = 20
    integrator_limit: int = 500
    abort_above: int = 150
    abort_below: int = 100
    stationary_timeout_ticks: int = 488  # ~5.0 s (AT converter thermal protection)
    rolling_timeout_ticks: int = 781  # ~8.0 s
    rearm_ticks: int = 98  # ~1.0 s
    magic: bytes = CONFIG_MAGIC
    schema_version: int = CONFIG_SCHEMA_VERSION
    head_sentinel: int = CONFIG_SENTINEL
    slots: tuple[Slot, ...] = DEFAULT_SLOTS
    tail_sentinel: int = CONFIG_SENTINEL

    def slot(self, index: int) -> Slot:
        return self.slots[index]

    def stationary_enabled_for(self, index: int) -> bool:
        return _integer(index, 0, SLOT_COUNT - 1) and bool(
            self.stationary_enable_mask & (1 << index)
        )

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
        ordered = (
            self.coolant_min <= self.coolant_max
            and self.rolling_min_speed >= self.stationary_max_speed
            and (not self.rolling_max_speed or self.rolling_max_speed >= self.rolling_min_speed)
            and (self.min_rpm_native < self.live_rpm_min_native <= self.live_rpm_max_native)
            and (-self.abort_above < self.target_speed_offset < self.abort_below)
        )
        if not ordered or not _is_tuple(self.slots) or len(self.slots) != SLOT_COUNT:
            return False
        return all(
            isinstance(slot, Slot)
            and slot.is_valid(
                self.min_rpm_native, self.live_rpm_min_native, self.live_rpm_max_native
            )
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
    def from_bytes(cls, data: bytes) -> Calibration:
        if len(data) != CONFIG_SIZE:
            raise ValueError(f"LCCF configuration is {len(data)} bytes, expected {CONFIG_SIZE}")
        (
            magic,
            schema_version,
            stationary_enable_mask,
            rolling_enable_mask,
            coolant_min,
            coolant_max,
            speed_frame_age_limit,
            stationary_max_speed,
            rolling_min_speed,
            rolling_max_speed,
            min_rpm_native,
            stationary_min_pedal,
            rolling_min_pedal,
            stationary_trim_band_native,
            rpm_step_native,
            live_rpm_min_native,
            live_rpm_max_native,
            target_speed_offset,
            window_width,
            window_top,
            u_rate_limit,
            integrator_limit,
            abort_above,
            abort_below,
            stationary_timeout_ticks,
            rolling_timeout_ticks,
            rearm_ticks,
            head_sentinel,
        ) = struct.unpack_from(CONFIG_HEAD_FORMAT, data, 0)
        slots = tuple(
            Slot(*struct.unpack_from(SLOT_FORMAT, data, SLOT_OFFSET + i * SLOT_SIZE))
            for i in range(SLOT_COUNT)
        )
        (tail_sentinel,) = struct.unpack_from(">H", data, SLOT_OFFSET + SLOT_COUNT * SLOT_SIZE)
        return cls(
            stationary_enable_mask=stationary_enable_mask,
            rolling_enable_mask=rolling_enable_mask,
            coolant_min=coolant_min,
            coolant_max=coolant_max,
            speed_frame_age_limit=speed_frame_age_limit,
            stationary_max_speed=stationary_max_speed,
            rolling_min_speed=rolling_min_speed,
            rolling_max_speed=rolling_max_speed,
            min_rpm_native=min_rpm_native,
            stationary_min_pedal=stationary_min_pedal,
            rolling_min_pedal=rolling_min_pedal,
            stationary_trim_band_native=stationary_trim_band_native,
            rpm_step_native=rpm_step_native,
            live_rpm_min_native=live_rpm_min_native,
            live_rpm_max_native=live_rpm_max_native,
            target_speed_offset=target_speed_offset,
            window_width=window_width,
            window_top=window_top,
            u_rate_limit=u_rate_limit,
            integrator_limit=integrator_limit,
            abort_above=abort_above,
            abort_below=abort_below,
            stationary_timeout_ticks=stationary_timeout_ticks,
            rolling_timeout_ticks=rolling_timeout_ticks,
            rearm_ticks=rearm_ticks,
            magic=magic,
            schema_version=schema_version,
            head_sentinel=head_sentinel,
            slots=slots,
            tail_sentinel=tail_sentinel,
        )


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
    flags: Flag = field(default_factory=_empty_flags)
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
    adjust_status: AdjustFlag = field(default_factory=_empty_adjust_flags)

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
