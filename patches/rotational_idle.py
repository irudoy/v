#!/usr/bin/env python3
"""Independent Python specification model for Rotational Idle (`RICF` v1).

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
SCHEMA_VERSION = 1
SENTINEL = 0xA55A
SLOT_COUNT = 5
SLOT_SIZE = 8
HEAD_SENTINEL_OFFSET = 32
SLOTS_OFFSET = 36
TAIL_SENTINEL_OFFSET = 76
CONFIG_SIZE = 80

FLAG_MIL_ENABLED = 0x01
FLAG_REQUIRE_PN = 0x02
FLAG_VALID_MASK = FLAG_MIL_ENABLED | FLAG_REQUIRE_PN

STATUS_ACTIVE_ACTUATING = 0x01
STATUS_OBSERVE_ONLY = 0x02
STATUS_PN_OK = 0x04
STATUS_STATIONARY_OK = 0x08
STATUS_BUTTON_HELD = 0x10
STATUS_ATTEMPT_FAILED = 0x20
STATUS_MISFIRE_OWNED = 0x40
STATUS_CONFIG_VALID = 0x80

MAX_AIR_CAP_NATIVE = 567
MIN_IGN_CMD = 75
MAX_IGN_CMD = 120
MAX_Q_LIMIT = 217
QUIET_EVENTS_THRESHOLD = 14

# Balanced cylinder-selection order alternating Bank 1 {0,2,4} and Bank 2 {1,3,5}
# in 360-degCA opposite pairs: [0, 3, 2, 5, 4, 1].
ORDER_MASKS = (0x01, 0x08, 0x04, 0x20, 0x10, 0x02)


class Mode(IntEnum):
    OFF = 0
    OBSERVE = 1
    ACTIVE = 2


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
    target_rpm_native: int = 96     # 1200 RPM (12.5 RPM/count)
    air_add_native: int = 180       # raw 0xFFFF122A counts
    fixed_ign_cmd: int = 100        # 110 - 100 = +10 deg BTDC
    q_max: int = 179                # ~70% max cut fraction
    slot_flags: int = 0
    reserved: int = 0

    def to_bytes(self) -> bytes:
        return struct.pack(
            ">HHBBBB",
            self.target_rpm_native,
            self.air_add_native,
            self.fixed_ign_cmd,
            self.q_max,
            self.slot_flags,
            self.reserved,
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "SlotConfig":
        if len(data) != SLOT_SIZE:
            raise ValueError(f"slot record must be {SLOT_SIZE} bytes")
        target_rpm, air_add, ign, q_max, sflags, res = struct.unpack(
            ">HHBBBB", data
        )
        return cls(
            target_rpm_native=target_rpm,
            air_add_native=air_add,
            fixed_ign_cmd=ign,
            q_max=q_max,
            slot_flags=sflags,
            reserved=res,
        )


DEFAULT_SLOTS = tuple(SlotConfig() for _ in range(SLOT_COUNT))


@dataclass(frozen=True)
class Calibration:
    mode: Mode = Mode.OBSERVE
    enabled_maps: int = 0x00
    flags: int = FLAG_MIL_ENABLED | FLAG_REQUIRE_PN
    hold_ticks: int = 50
    rearm_ticks: int = 100
    min_rpm_native: int = 40
    max_rpm_native: int = 240
    air_ramp_in_step: int = 4
    air_ramp_out_step: int = 6
    kp_q8: int = 32
    ki_q8: int = 8
    q_rate_limit: int = 8
    cooldown_ticks: int = 150
    mil_flash_ticks: int = 30
    air_cap_native: int = 500
    slots: tuple[SlotConfig, ...] = DEFAULT_SLOTS

    def is_valid(self) -> bool:
        if self.mode not in (Mode.OFF, Mode.OBSERVE, Mode.ACTIVE):
            return False
        if self.enabled_maps < 0 or (self.enabled_maps & ~0x1F) != 0:
            return False
        if self.flags < 0 or (self.flags & ~FLAG_VALID_MASK) != 0:
            return False
        if not (10 <= self.hold_ticks <= 500):
            return False
        if not (10 <= self.rearm_ticks <= 1000):
            return False
        if not (24 <= self.min_rpm_native <= 160):
            return False
        if not (self.min_rpm_native < self.max_rpm_native <= 400):
            return False
        if not (1 <= self.air_ramp_in_step <= 100):
            return False
        if not (1 <= self.air_ramp_out_step <= 100):
            return False
        if not (0 <= self.kp_q8 <= 1024):
            return False
        if not (0 <= self.ki_q8 <= 1024):
            return False
        if not (1 <= self.q_rate_limit <= 255):
            return False
        if not (20 <= self.cooldown_ticks <= 1000):
            return False
        if not (0 <= self.mil_flash_ticks <= 200):
            return False
        if not (0 <= self.air_cap_native <= MAX_AIR_CAP_NATIVE):
            return False
        if len(self.slots) != SLOT_COUNT:
            return False
        for slot in self.slots:
            if not (self.min_rpm_native <= slot.target_rpm_native <= self.max_rpm_native):
                return False
            if not (0 <= slot.air_add_native <= self.air_cap_native):
                return False
            if not (MIN_IGN_CMD <= slot.fixed_ign_cmd <= MAX_IGN_CMD):
                return False
            if not (0 <= slot.q_max <= MAX_Q_LIMIT):
                return False
            if slot.slot_flags != 0 or slot.reserved != 0:
                return False
        return True

    def to_bytes(self) -> bytes:
        if not self.is_valid():
            raise ValueError("Rotational Idle calibration is invalid")
        header = struct.pack(
            ">4sBBBBHHHHHHHHHHHHHH",
            MAGIC,
            SCHEMA_VERSION,
            int(self.mode),
            self.enabled_maps,
            self.flags,
            self.hold_ticks,
            self.rearm_ticks,
            self.min_rpm_native,
            self.max_rpm_native,
            self.air_ramp_in_step,
            self.air_ramp_out_step,
            self.kp_q8,
            self.ki_q8,
            self.q_rate_limit,
            self.cooldown_ticks,
            self.mil_flash_ticks,
            self.air_cap_native,
            SENTINEL,
            0,
        )
        assert len(header) == SLOTS_OFFSET
        slots_bytes = b"".join(slot.to_bytes() for slot in self.slots)
        result = header + slots_bytes + struct.pack(">HH", SENTINEL, 0)
        assert len(result) == CONFIG_SIZE
        return result

    @classmethod
    def from_bytes(cls, data: bytes) -> "Calibration":
        if len(data) != CONFIG_SIZE:
            raise ValueError(f"RICF record must be {CONFIG_SIZE} bytes")
        magic, schema, mode_raw, enabled_maps, flags = struct.unpack(
            ">4sBBBB", data[:8]
        )
        if magic != MAGIC or schema != SCHEMA_VERSION:
            raise ValueError("invalid RICF magic or schema_version")
        (
            hold_ticks,
            rearm_ticks,
            min_rpm,
            max_rpm,
            ramp_in,
            ramp_out,
            kp,
            ki,
            q_rate,
            cooldown,
            mil_flash,
            air_cap,
            head_sentinel,
            reserved_head,
        ) = struct.unpack(">HHHHHHHHHHHHHH", data[8:SLOTS_OFFSET])
        if head_sentinel != SENTINEL or reserved_head != 0:
            raise ValueError("invalid RICF header sentinel or reserved word")
        tail_sentinel, reserved_tail = struct.unpack(
            ">HH", data[TAIL_SENTINEL_OFFSET : TAIL_SENTINEL_OFFSET + 4]
        )
        if tail_sentinel != SENTINEL or reserved_tail != 0:
            raise ValueError("invalid RICF tail sentinel or reserved word")
        slots = tuple(
            SlotConfig.from_bytes(
                data[SLOTS_OFFSET + idx * SLOT_SIZE : SLOTS_OFFSET + (idx + 1) * SLOT_SIZE]
            )
            for idx in range(SLOT_COUNT)
        )
        try:
            mode = Mode(mode_raw)
        except ValueError as error:
            raise ValueError(f"invalid RICF mode {mode_raw}") from error
        result = cls(
            mode=mode,
            enabled_maps=enabled_maps,
            flags=flags,
            hold_ticks=hold_ticks,
            rearm_ticks=rearm_ticks,
            min_rpm_native=min_rpm,
            max_rpm_native=max_rpm,
            air_ramp_in_step=ramp_in,
            air_ramp_out_step=ramp_out,
            kp_q8=kp,
            ki_q8=ki,
            q_rate_limit=q_rate,
            cooldown_ticks=cooldown,
            mil_flash_ticks=mil_flash,
            air_cap_native=air_cap,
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
    if cal.mode == Mode.OFF:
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
    if (cal.flags & FLAG_REQUIRE_PN) and not inp.pn_ok:
        return AbortReason.NOT_PN
    if inp.rpm_native < cal.min_rpm_native:
        return AbortReason.RPM_LOW
    if inp.rpm_native > cal.max_rpm_native:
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
        if state.hold_counter >= cal.hold_ticks:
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
                    state.rearm_counter = cal.rearm_ticks
                    if cal.flags & FLAG_MIL_ENABLED:
                        state.mil_counter = cal.mil_flash_ticks
                    if cal.mode == Mode.ACTIVE:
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
            state.rearm_counter = cal.rearm_ticks
            if state.misfire_owned:
                state.misfire_release_req = 1
            if reason == AbortReason.USER_TOGGLE_OFF and (cal.flags & FLAG_MIL_ENABLED):
                state.mil_counter = cal.mil_flash_ticks
        else:
            state.active_slot = target_slot
            slot = cal.slots[state.active_slot]
            state.target_rpm_native = slot.target_rpm_native
            state.ri_ign_cmd = slot.fixed_ign_cmd

            # Ramp air_cmd smoothly toward slot.air_add_native.
            if state.ri_air_cmd < slot.air_add_native:
                state.ri_air_cmd = min(
                    slot.air_add_native,
                    state.ri_air_cmd + cal.air_ramp_in_step,
                )
            elif state.ri_air_cmd > slot.air_add_native:
                state.ri_air_cmd = max(
                    slot.air_add_native,
                    state.ri_air_cmd - cal.air_ramp_out_step,
                )

            # PI controller for cut fraction q in 0..slot.q_max.
            err = int(inp.rpm_native) - int(slot.target_rpm_native)
            state.rpm_error = _clamp(err, -32768, 32767)
            p_term = (err * cal.kp_q8) >> 4
            i_max = slot.q_max << 8
            cand_i = _clamp(state.integrator + err * cal.ki_q8, 0, i_max)
            q_unsat = p_term + (cand_i >> 8)
            q_target = _clamp(q_unsat, 0, slot.q_max)
            # Anti-windup: accept integrator update unless pushing further into saturation.
            if not ((q_unsat > slot.q_max and err > 0) or (q_unsat < 0 and err < 0)):
                state.integrator = cand_i

            # Rate-limit q_cmd toward q_target.
            if q_target > state.ri_q_cmd:
                state.ri_q_cmd = min(q_target, state.ri_q_cmd + cal.q_rate_limit)
            elif q_target < state.ri_q_cmd:
                state.ri_q_cmd = max(q_target, state.ri_q_cmd - cal.q_rate_limit)
            state.ri_q_cmd = _clamp(state.ri_q_cmd, 0, slot.q_max)

            if cal.mode == Mode.ACTIVE:
                state.ri_cut_enable = 1
                state.ri_air_active = 1 if state.ri_air_cmd > 0 else 0
                state.ri_ign_active = 1
                state.ri_suppress_trims = 1
            else:
                state.ri_cut_enable = 0
                state.ri_air_active = 0
                state.ri_ign_active = 0
                state.ri_suppress_trims = 0

    elif state.phase == Phase.RAMP_OUT:
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_ign_active = 0
        state.integrator = 0
        if state.ri_air_cmd > cal.air_ramp_out_step:
            state.ri_air_cmd -= cal.air_ramp_out_step
            state.ri_air_active = 1 if cal.mode == Mode.ACTIVE else 0
            state.ri_suppress_trims = 1 if cal.mode == Mode.ACTIVE else 0
        else:
            state.ri_air_cmd = 0
            state.ri_air_active = 0
            state.phase = Phase.COOLDOWN
            state.cooldown_counter = cal.cooldown_ticks if cal.mode == Mode.ACTIVE else 0
            state.ri_suppress_trims = 1 if (cal.mode == Mode.ACTIVE and state.cooldown_counter > 0) else 0

    elif state.phase == Phase.COOLDOWN:
        state.ri_cut_enable = 0
        state.ri_q_cmd = 0
        state.ri_air_cmd = 0
        state.ri_air_active = 0
        state.ri_ign_active = 0
        if state.cooldown_counter > 0:
            state.cooldown_counter -= 1
            state.ri_suppress_trims = 1 if cal.mode == Mode.ACTIVE else 0
        elif not state.misfire_owned:
            state.ri_suppress_trims = 0
            state.phase = Phase.IDLE
        else:
            state.ri_suppress_trims = 1 if cal.mode == Mode.ACTIVE else 0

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
    if state.phase == Phase.ACTIVE and cal.mode == Mode.ACTIVE:
        status |= STATUS_ACTIVE_ACTUATING
    if cal.mode == Mode.OBSERVE:
        status |= STATUS_OBSERVE_ONLY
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
