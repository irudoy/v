#!/usr/bin/env python3
"""Independent Python specification model for Rotational Idle (`RICF` v2).

This module mirrors the exact binary configuration format, dual-sentinel and
semantic-bounds validation, 6-cylinder rotated-cycle fuel-cut scheduler,
PI cut-fraction controller, and stationary safety state machine executed by
the SH-2E Rotational Idle runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
import struct


MAGIC = b"RICF"
SCHEMA_VERSION = 2
SENTINEL = 0xA55A
SLOT_COUNT = 5
SLOT_SIZE = 6
HEAD_SENTINEL_OFFSET = 12
SLOTS_OFFSET = 16
TAIL_SENTINEL_OFFSET = 46
CONFIG_SIZE = 48

# Fixed firmware policy constants (10.24 ms scheduler ticks unless noted).
HOLD_TICKS = 50            # ~0.51 s RESUME/ACCEL hold to toggle ON/OFF
REARM_TICKS = 100          # ~1.02 s delay before re-entering ACTIVE
COOLDOWN_TICKS = 150       # ~1.54 s trim-freeze flush after RAMP_OUT
MIL_FLASH_TICKS = 30       # ~0.31 s MIL confirmation pulse on toggle
MIN_RPM_NATIVE = 32        # 400 RPM (12.5 RPM/count)
MAX_RPM_NATIVE = 240       # 3000 RPM (12.5 RPM/count)
AIR_CAP_NATIVE = 500       # raw 0xFFFF122A ceiling (below stock 567 ETC cap)
AIR_RAMP_IN_STEP = 4       # raw counts per tick
AIR_RAMP_OUT_STEP = 6      # raw counts per tick
Q_RATE_LIMIT = 8           # 1/256 cut-fraction counts per tick

MIN_IGN_CMD = 75           # +35 deg BTDC (110 - raw)
MAX_IGN_CMD = 120          # -10 deg BTDC (110 - raw)
MAX_Q_LIMIT = 217          # ~84.8% (at least 1 fired cylinder per 6-event cycle)
DEFAULT_Q_MAX = 192        # 75.0% global default cut-fraction cap
QUIET_EVENTS_THRESHOLD = 14

STATUS_ACTIVE_ACTUATING = 0x01
STATUS_PN_OK = 0x04
STATUS_STATIONARY_OK = 0x08
STATUS_BUTTON_HELD = 0x10
STATUS_ATTEMPT_FAILED = 0x20
STATUS_MISFIRE_OWNED = 0x40
STATUS_CONFIG_VALID = 0x80

# Balanced cylinder-selection order alternating Bank 1 {0,2,4} and Bank 2 {1,3,5}
# in 360-degCA opposite pairs: [0, 3, 2, 5, 4, 1].
ORDER_MASKS = (0x01, 0x08, 0x04, 0x20, 0x10, 0x02)


class Phase(IntEnum):
    IDLE = 0
    ACTIVE = 1
    RAMP_OUT = 2
    COOLDOWN = 3


class AbortReason(IntEnum):
    NONE = 0
    CONFIG_INVALID = 1
    MODE_OFF = 2
    SLOT_DISABLED = 3
    ASCD_MAIN_ON = 4
    RL_NOT_IDLE = 5
    MENU_OPEN = 6
    NOT_STATIONARY = 7
    PEDAL_PRESSED = 8
    BRAKE_PRESSED = 9
    NOT_PN = 10
    RPM_LOW = 11
    RPM_HIGH = 12
    ECU_FAULT = 13
    USER_TOGGLE_OFF = 14
    REARM_ACTIVE = 15


@dataclass(frozen=True)
class SlotConfig:
    target_rpm_native: int = 56     # 700 RPM (12.5 RPM/count)
    air_add_native: int = 180       # raw 0xFFFF122A counts
    fixed_ign_cmd: int = 100        # 110 - 100 = +10 deg BTDC
    reserved: int = 0

    def to_bytes(self) -> bytes:
        return struct.pack(
            ">HHBB",
            self.target_rpm_native,
            self.air_add_native,
            self.fixed_ign_cmd,
            self.reserved,
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "SlotConfig":
        if len(data) != SLOT_SIZE:
            raise ValueError(f"slot record must be {SLOT_SIZE} bytes")
        target_rpm, air_add, ign, res = struct.unpack(">HHBB", data)
        return cls(
            target_rpm_native=target_rpm,
            air_add_native=air_add,
            fixed_ign_cmd=ign,
            reserved=res,
        )


DEFAULT_SLOTS = tuple(SlotConfig() for _ in range(SLOT_COUNT))


@dataclass(frozen=True)
class Calibration:
    enabled_maps: int = 0x00
    q_max: int = DEFAULT_Q_MAX
    kp_q8: int = 32
    ki_q8: int = 8
    slots: tuple[SlotConfig, ...] = DEFAULT_SLOTS

    def is_valid(self) -> bool:
        if self.enabled_maps < 0 or (self.enabled_maps & ~0x1F) != 0:
            return False
        if not (0 <= self.q_max <= MAX_Q_LIMIT):
            return False
        if not (0 <= self.kp_q8 <= 1024):
            return False
        if not (0 <= self.ki_q8 <= 1024):
            return False
        if len(self.slots) != SLOT_COUNT:
            return False
        for slot in self.slots:
            if not (MIN_RPM_NATIVE <= slot.target_rpm_native <= MAX_RPM_NATIVE):
                return False
            if not (0 <= slot.air_add_native <= AIR_CAP_NATIVE):
                return False
            if not (MIN_IGN_CMD <= slot.fixed_ign_cmd <= MAX_IGN_CMD):
                return False
            if slot.reserved != 0:
                return False
        return True

    def to_bytes(self) -> bytes:
        if not self.is_valid():
            raise ValueError("Rotational Idle calibration is invalid")
        header = struct.pack(
            ">4sBBBBHHHH",
            MAGIC,
            SCHEMA_VERSION,
            self.enabled_maps,
            self.q_max,
            0,
            self.kp_q8,
            self.ki_q8,
            SENTINEL,
            0,
        )
        assert len(header) == SLOTS_OFFSET
        slots_bytes = b"".join(slot.to_bytes() for slot in self.slots)
        result = header + slots_bytes + struct.pack(">H", SENTINEL)
        assert len(result) == CONFIG_SIZE
        return result

    @classmethod
    def from_bytes(cls, data: bytes) -> "Calibration":
        if len(data) != CONFIG_SIZE:
            raise ValueError(f"RICF record must be {CONFIG_SIZE} bytes")
        magic, schema, enabled_maps, q_max, reserved_byte = struct.unpack(
            ">4sBBBB", data[:8]
        )
        if magic != MAGIC or schema != SCHEMA_VERSION or reserved_byte != 0:
            raise ValueError("invalid RICF magic, schema_version, or reserved byte")
        kp, ki, head_sentinel, reserved_head = struct.unpack(
            ">HHHH", data[8:SLOTS_OFFSET]
        )
        if head_sentinel != SENTINEL or reserved_head != 0:
            raise ValueError("invalid RICF header sentinel or reserved word")
        (tail_sentinel,) = struct.unpack(
            ">H", data[TAIL_SENTINEL_OFFSET : TAIL_SENTINEL_OFFSET + 2]
        )
        if tail_sentinel != SENTINEL:
            raise ValueError("invalid RICF tail sentinel")
        slots = tuple(
            SlotConfig.from_bytes(
                data[SLOTS_OFFSET + idx * SLOT_SIZE : SLOTS_OFFSET + (idx + 1) * SLOT_SIZE]
            )
            for idx in range(SLOT_COUNT)
        )
        result = cls(
            enabled_maps=enabled_maps,
            q_max=q_max,
            kp_q8=kp,
            ki_q8=ki,
            slots=slots,
        )
        if not result.is_valid():
            raise ValueError("RICF record failed semantic bounds validation")
        return result


@dataclass
class RotatorState:
    rot_k: int = 0
    rot_offset: int = 0
    rot_acc: int = 0
    rot_mask: int = 0
    quiet_events: int = 0
    last_cut_cyl_mask: int = 0
    total_events: int = 0
    total_cuts: int = 0

    def step(self, cyl_mask: int, cut_enable: bool, q_cmd: int) -> bool:
        """Process one cylinder injection event. Returns True iff cut."""
        if cyl_mask == 0:
            return False
        self.total_events = (self.total_events + 1) & 0xFFFF
        if not cut_enable:
            if self.quiet_events < 255:
                self.quiet_events += 1
            return False
        if self.rot_k == 0:
            total = self.rot_acc + 6 * (q_cmd & 0xFF)
            n_cut = total >> 8
            if n_cut > 6:
                n_cut = 6
            self.rot_acc = total & 0xFF
            off = self.rot_offset if self.rot_offset < 6 else 0
            mask = 0
            for _ in range(n_cut):
                mask |= ORDER_MASKS[off]
                off = 0 if off >= 5 else off + 1
            self.rot_mask = mask
            self.rot_offset = off
        cut = bool((self.rot_mask >> self.rot_k) & 1)
        self.rot_k = 0 if self.rot_k >= 5 else self.rot_k + 1
        if cut:
            self.quiet_events = 0
            self.last_cut_cyl_mask = cyl_mask & 0xFF
            self.total_cuts = (self.total_cuts + 1) & 0xFFFF
            return True
        if self.quiet_events < 255:
            self.quiet_events += 1
        return False


@dataclass(frozen=True)
class TickInputs:
    current_map_slot: int         # 0..4 (0-based index from 0xFFFF5D00)
    ascd_main_on: bool
    rl_phase: int                 # 0 = IDLE
    menu_open: bool
    resume_accel_held: bool       # u8[0xFFFF2A85] == 0x10
    stationary_ok: bool
    pedal_pressed: bool
    brake_pressed: bool
    pn_ok: bool
    rpm_native: int               # u16[0xFFFF11F4]
    p0335_fault: bool


@dataclass
class RuntimeState:
    phase: Phase = Phase.IDLE
    abort_reason: AbortReason = AbortReason.NONE
    flags_status: int = 0
    active_slot: int = 0
    ri_cut_enable: int = 0
    ri_q_cmd: int = 0
    ri_air_active: int = 0
    ri_suppress_trims: int = 0
    ri_ign_active: int = 0
    ri_ign_cmd: int = 100
    ri_air_cmd: int = 0
    target_rpm_native: int = 0
    rpm_error: int = 0
    integrator: int = 0
    hold_counter: int = 0
    rearm_counter: int = 0
    cooldown_counter: int = 0
    mil_counter: int = 0
    btn_latched: int = 0
    attempt_failed: int = 0
    last_rpm_native: int = 0
    misfire_owned: int = 0
    misfire_release_req: int = 0


def _clamp(value: int, low: int, high: int) -> int:
    if value < low:
        return low
    if value > high:
        return high
    return value


def _check_gates(cal: Calibration, slot_idx: int, inp: TickInputs) -> AbortReason:
    if cal.enabled_maps == 0:
        return AbortReason.MODE_OFF
    if not (0 <= slot_idx < SLOT_COUNT) or not (cal.enabled_maps & (1 << slot_idx)):
        return AbortReason.SLOT_DISABLED
    if inp.ascd_main_on:
        return AbortReason.ASCD_MAIN_ON
    if inp.rl_phase != 0:
        return AbortReason.RL_NOT_IDLE
    if not inp.stationary_ok:
        return AbortReason.NOT_STATIONARY
    if inp.pedal_pressed:
        return AbortReason.PEDAL_PRESSED
    if inp.brake_pressed:
        return AbortReason.BRAKE_PRESSED
    if not inp.pn_ok:
        return AbortReason.NOT_PN
    if inp.rpm_native < MIN_RPM_NATIVE:
        return AbortReason.RPM_LOW
    if inp.rpm_native > MAX_RPM_NATIVE:
        return AbortReason.RPM_HIGH
    if inp.p0335_fault:
        return AbortReason.ECU_FAULT
    return AbortReason.NONE


def step_tick(
    cal: Calibration | None,
    state: RuntimeState,
    inp: TickInputs,
) -> None:
    """Advance Rotational Idle by one 10.24 ms scheduler tick."""
    state.last_rpm_native = inp.rpm_native & 0xFFFF
    if state.mil_counter > 0:
        state.mil_counter -= 1
    if state.rearm_counter > 0:
        state.rearm_counter -= 1

    # Invalid configuration forces immediate fail-closed exit.
    if cal is None or not cal.is_valid():
        state.phase = Phase.IDLE
        state.abort_reason = AbortReason.CONFIG_INVALID
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_air_active = 0
        state.ri_air_cmd = 0
        state.ri_ign_active = 0
        state.ri_suppress_trims = 0
        state.integrator = 0
        state.hold_counter = 0
        state.attempt_failed = 0
        if state.misfire_owned:
            state.misfire_release_req = 1
        state.flags_status = (
            (STATUS_PN_OK if inp.pn_ok else 0)
            | (STATUS_STATIONARY_OK if inp.stationary_ok else 0)
            | (STATUS_MISFIRE_OWNED if state.misfire_owned else 0)
        )
        return

    # Button handling: RESUME/ACCEL ignored while menu is open or MAIN is ON.
    btn_eligible = (
        inp.resume_accel_held
        and not inp.menu_open
        and not inp.ascd_main_on
        and inp.rl_phase == 0
    )
    if not inp.resume_accel_held:
        state.btn_latched = 0
        state.hold_counter = 0
        state.attempt_failed = 0

    toggle_event = False
    if btn_eligible and not state.btn_latched:
        if state.hold_counter < 0xFFFF:
            state.hold_counter += 1
        if state.hold_counter >= HOLD_TICKS:
            state.btn_latched = 1
            state.hold_counter = 0
            toggle_event = True
    elif not btn_eligible:
        state.hold_counter = 0

    slot_from_ms = inp.current_map_slot  # 0..4 (invalid if outside)

    if state.phase == Phase.IDLE:
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_air_active = 0
        state.ri_air_cmd = 0
        state.ri_ign_active = 0
        state.ri_suppress_trims = 0
        state.integrator = 0
        if toggle_event:
            if state.rearm_counter > 0:
                state.abort_reason = AbortReason.REARM_ACTIVE
                state.attempt_failed = 1
            else:
                reason = _check_gates(cal, slot_from_ms, inp)
                if reason == AbortReason.NONE:
                    state.phase = Phase.ACTIVE
                    state.abort_reason = AbortReason.NONE
                    state.active_slot = slot_from_ms
                    state.attempt_failed = 0
                    state.integrator = 0
                    state.ri_q_cmd = 0
                    state.ri_air_cmd = 0
                    state.rearm_counter = REARM_TICKS
                    state.mil_counter = MIL_FLASH_TICKS
                    state.misfire_owned = 1
                    state.misfire_release_req = 0
                else:
                    state.abort_reason = reason
                    state.attempt_failed = 1

    elif state.phase == Phase.ACTIVE:
        # Live slot change once Map Switching menu closes.
        target_slot = state.active_slot
        if not inp.menu_open and slot_from_ms != state.active_slot:
            target_slot = slot_from_ms

        reason = AbortReason.USER_TOGGLE_OFF if toggle_event else _check_gates(cal, target_slot, inp)
        if reason != AbortReason.NONE:
            state.phase = Phase.RAMP_OUT
            state.abort_reason = reason
            state.ri_cut_enable = 0
            state.ri_q_cmd = 0
            state.ri_ign_active = 0
            state.integrator = 0
            state.rearm_counter = REARM_TICKS
            if state.misfire_owned:
                state.misfire_release_req = 1
            if reason == AbortReason.USER_TOGGLE_OFF:
                state.mil_counter = MIL_FLASH_TICKS
        else:
            state.active_slot = target_slot
            slot = cal.slots[state.active_slot]
            state.target_rpm_native = slot.target_rpm_native
            state.ri_ign_cmd = slot.fixed_ign_cmd

            # Ramp air_cmd smoothly toward slot.air_add_native.
            if state.ri_air_cmd < slot.air_add_native:
                state.ri_air_cmd = min(
                    slot.air_add_native,
                    state.ri_air_cmd + AIR_RAMP_IN_STEP,
                )
            elif state.ri_air_cmd > slot.air_add_native:
                state.ri_air_cmd = max(
                    slot.air_add_native,
                    state.ri_air_cmd - AIR_RAMP_OUT_STEP,
                )

            # PI controller for cut fraction q in 0..cal.q_max.
            err = int(inp.rpm_native) - int(slot.target_rpm_native)
            state.rpm_error = _clamp(err, -32768, 32767)
            p_term = (err * cal.kp_q8) >> 4
            i_max = cal.q_max << 8
            cand_i = _clamp(state.integrator + err * cal.ki_q8, 0, i_max)
            q_unsat = p_term + (cand_i >> 8)
            q_target = _clamp(q_unsat, 0, cal.q_max)
            # Anti-windup: accept integrator update unless pushing further into saturation.
            if not ((q_unsat > cal.q_max and err > 0) or (q_unsat < 0 and err < 0)):
                state.integrator = cand_i

            # Rate-limit q_cmd toward q_target.
            if q_target > state.ri_q_cmd:
                state.ri_q_cmd = min(q_target, state.ri_q_cmd + Q_RATE_LIMIT)
            elif q_target < state.ri_q_cmd:
                state.ri_q_cmd = max(q_target, state.ri_q_cmd - Q_RATE_LIMIT)
            state.ri_q_cmd = _clamp(state.ri_q_cmd, 0, cal.q_max)

            state.ri_cut_enable = 1
            state.ri_air_active = 1 if state.ri_air_cmd > 0 else 0
            state.ri_ign_active = 1
            state.ri_suppress_trims = 1

    elif state.phase == Phase.RAMP_OUT:
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_ign_active = 0
        state.integrator = 0
        if state.ri_air_cmd > AIR_RAMP_OUT_STEP:
            state.ri_air_cmd -= AIR_RAMP_OUT_STEP
            state.ri_air_active = 1
            state.ri_suppress_trims = 1
        else:
            state.ri_air_cmd = 0
            state.ri_air_active = 0
            state.phase = Phase.COOLDOWN
            state.cooldown_counter = COOLDOWN_TICKS
            state.ri_suppress_trims = 1

    elif state.phase == Phase.COOLDOWN:
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_air_cmd = 0
        state.ri_air_active = 0
        state.ri_ign_active = 0
        if state.cooldown_counter > 0:
            state.cooldown_counter -= 1
            state.ri_suppress_trims = 1
        elif not state.misfire_owned:
            state.ri_suppress_trims = 0
            state.phase = Phase.IDLE
        else:
            state.ri_suppress_trims = 1

    else:
        # Corrupt phase fails closed immediately.
        state.phase = Phase.IDLE
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_air_cmd = 0
        state.ri_air_active = 0
        state.ri_ign_active = 0
        state.ri_suppress_trims = 0
        if state.misfire_owned:
            state.misfire_release_req = 1

    # Publish consolidated status flags byte.
    status = STATUS_CONFIG_VALID
    if state.phase == Phase.ACTIVE:
        status |= STATUS_ACTIVE_ACTUATING
    if inp.pn_ok:
        status |= STATUS_PN_OK
    if inp.stationary_ok:
        status |= STATUS_STATIONARY_OK
    if inp.resume_accel_held:
        status |= STATUS_BUTTON_HELD
    if state.attempt_failed:
        status |= STATUS_ATTEMPT_FAILED
    if state.misfire_owned:
        status |= STATUS_MISFIRE_OWNED
    state.flags_status = status
