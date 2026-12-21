"""Calibration, state dataclasses, and bit-replay logic for intake-CVTC audits."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from typing import Protocol

    class _TargetSample(Protocol):
        @property
        def run(self) -> int: ...

        @property
        def tick(self) -> int: ...

        @property
        def reference_a_raw(self) -> int: ...

    class _BandPoint(Protocol):
        @property
        def coolant_band(self) -> str: ...

    class _ClassifyPoint(Protocol):
        @property
        def coolant_selected_raw(self) -> int: ...

        @property
        def alternate_source_raw(self) -> int | None: ...


# Idle-source terms of FUN_000BD20A; each flag adds its offset while set.
IDLE_RPM_HOLD_ADDRESS = 0x8715  # ffff11b2 >= 112 holds the term
IDLE_RPM_SET_OFFSET_ADDRESS = 0x8716  # the clear term needs 112 + 8
IDLE_BFS_MIN_ADDRESS = 0x921E  # uint16, ffff1024 >= 0x1400
IDLE_COOLANT_MIN_ADDRESS = 0x871C  # coolant > 55, +3 while set
IDLE_COOLANT_MAX_ADDRESS = 0x871B  # coolant <= 100, -3 while set
IDLE_OIL_MIN_ADDRESS = 0x871A  # oil > 55, +3 while set
IDLE_OIL_MAX_ADDRESS = 0x8719  # oil <= 255, -3 while set
IDLE_OIL_OPTION_ADDRESS = 0x8616  # bit 0 set: the oil term applies
IDLE_IAT_OPTION_ADDRESS = 0x870F  # bit 0 set: the IAT term applies
IDLE_IAT_MAX_ADDRESS = 0x8717  # IAT < 100, -3 while set
IDLE_IAT_MIN_ADDRESS = 0x8718  # IAT >= 55, +3 while set
IDLE_SPEED_BYTE_MAX_ADDRESS = 0x871D  # ffff110e <= 2
IDLE_REARM_RELOAD_ADDRESS = 0x8713  # ffff2527 reload on a failing pass
IDLE_TEMPERATURE_OFFSET = 3
BATTERY_MIN_EXCLUSIVE_ADDRESS = 0x8E0A  # ffff1108 > 125
BATTERY_MAX_ADDRESS = 0x8E07  # ffff1108 <= 200

# Operating terms of FUN_000BD20A after the electrical enable sets r10.
CLOSED_THROTTLE_OPTION_ADDRESS = 0x8940  # bit 1 clear: CLSD THL POS clears r10
COOLANT_CEILING_ADDRESS = 0x8E00  # ffff24a9 bit 6: coolant <= 170, -3 while set
COOLANT_LATCHED_MIN_ADDRESS = 0x8E06  # ffff24a9 bit 0: coolant > 70, +3 while set
COOLANT_UNLATCHED_MIN_ADDRESS = 0x8E03  # ffff24a9 bit 3: coolant > 106, +3 while set
ENGINE_SPEED_MIN_ADDRESS = 0x8DE9  # ffff24a8 bit 4: ffff11b2 >= 72, +16 while set
ENGINE_SPEED_OFFSET = 16
# 0xFFFF5B2C bit 6 selects the coolant flag; immediates at 0xBD2B6 and 0xBD2C8.
LATCH_SET_COOLANT = 125
LATCH_CLEAR_COOLANT = 65

# FUN_000BDB66 and FUN_000BDC66 reload rise countdown 0xFFFF25EE from 0x12EFE
# while ROM8[0x8616] bit 0 is set and from 0x12F06 otherwise.
RISE_OPTION_ADDRESS = 0x8616
RISE_RELOAD_ADDRESS = 0x12EFE
RISE_RELOAD_ALTERNATE_ADDRESS = 0x12F06
RISE_RELOAD_POINTS = 8
RISE_MIN_STEPS = 3

SPEED_BYTE_DIVISOR = 20  # FUN_0003A254: km/h*10 word ffff115e / 20
STATE_FIELDS = (
    "app1_raw",
    "vehicle_speed_kmh",
    "oil_temperature_did_source_raw",
    "iat_raw",
    "battery_voltage_raw",
)
LATCH_STATES = ("set", "clear")
CLASSES = (
    "start_unresolved",
    "neutral_target_0x80",
    "neutral_target_active",
    "idle_exact",
    "idle_rise",
    "idle_other",
    "map_exact_active",
    "map_exact_0x80",
    "map_within_3",
    "map_target_0x80",
    "map_other",
)


@dataclass(frozen=True)
class StateCalibration:
    image_sha256: str
    idle_rpm_hold: int
    idle_rpm_set_offset: int
    idle_bfs_min: int
    idle_coolant_min: int
    idle_coolant_max: int
    idle_oil_min: int
    idle_oil_max: int
    idle_oil_enabled: bool
    idle_iat_enabled: bool
    idle_iat_min: int
    idle_iat_max: int
    idle_speed_byte_max: int
    idle_rearm_reload: int
    battery_min_exclusive: int
    battery_max: int
    closed_throttle_clears_operating: bool
    coolant_ceiling: int
    coolant_latched_min: int
    coolant_unlatched_min: int
    engine_speed_min: int
    rise_period: int


@dataclass(frozen=True)
class StateInput:
    run: int
    tick: int
    rpm_raw: int
    bfs_raw: int
    coolant_raw: int
    oil_raw: int
    iat_raw: int
    battery_raw: int
    app1_raw: int
    vehicle_speed_kmh: float


@dataclass(frozen=True)
class IntakeState:
    idle_bit: bool
    operating_bit: bool
    latch: bool
    failing_idle_terms: tuple[str, ...]
    failing_operating_terms: tuple[str, ...]


@dataclass(frozen=True)
class BandSpan:
    """Extent of the comparisons of one coolant band by their source snapshot."""

    band: str
    comparisons: int
    elapsed_range: tuple[float, float] | None
    coolant_raw_range: tuple[int, int] | None
    vehicle_speed_kmh_max: float | None


@dataclass(frozen=True)
class BandPartition:
    band: str
    comparisons: int
    classes: tuple[tuple[str, int], ...]
    predicted_neutral: int
    predicted_neutral_target_0x80: int
    map_active: int
    map_active_exact: int
    map_active_target_0x80: int
    map_cold_dependent: int
    map_cold_dependent_exact: int
    map_cold_dependent_main_exact: int
    map_cold_dependent_alternate_exact: int
    audit_neutralization: int
    audit_neutralization_predicted: int
    neutral_idle_blockers: tuple[tuple[str, int], ...]
    differ_from_alternate: tuple[tuple[str, int], ...]
    differ_from_both: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Discrimination:
    band: str
    comparisons: int
    selected: int
    selected_moving: int
    selected_pedal_applied: int
    selected_off_cell: int
    neutral: int
    alternate: int
    main: int
    other: int


@dataclass(frozen=True)
class LatchReplay:
    latch_initial: str
    first_idle_activation: int | None
    partitions: tuple[BandPartition, ...]


@dataclass(frozen=True)
class IntakeStateAudit:
    source: Path
    source_sha256: str
    calibration_image_source: Path
    calibration_image_sha256: str
    records: int
    bridge_records: int
    analyzed_snapshots: int
    runs: int
    first_rpm_raw: int
    app1_released_max: int
    rearm_snapshots: int
    calibration: StateCalibration
    bands: tuple[BandSpan, ...]
    discrimination: tuple[Discrimination, ...]
    replays: tuple[LatchReplay, ...]


def load_state_calibration(
    rom: str = "JK08A", calibration_image: Path | None = None
) -> StateCalibration:
    if calibration_image is None:
        image = romkit.load(rom)
    else:
        source = Path(calibration_image).resolve()
        image = romkit.Image(source.name, str(source), source.read_bytes())

    def u8(address: int) -> int:
        return image.values(address, 1, "uint8")[0]

    reload_address = (
        RISE_RELOAD_ADDRESS if u8(RISE_OPTION_ADDRESS) & 1 else RISE_RELOAD_ALTERNATE_ADDRESS
    )
    reload_cells = set(image.values(reload_address, RISE_RELOAD_POINTS, "uint8"))
    if len(reload_cells) != 1 or 0 in reload_cells:
        raise ValueError(
            f"rise reload table 0x{reload_address:X} is not one nonzero value; "
            "the rise rule needs a constant countdown period"
        )
    return StateCalibration(
        image_sha256=hashlib.sha256(image.data).hexdigest(),
        idle_rpm_hold=u8(IDLE_RPM_HOLD_ADDRESS),
        idle_rpm_set_offset=u8(IDLE_RPM_SET_OFFSET_ADDRESS),
        idle_bfs_min=image.values(IDLE_BFS_MIN_ADDRESS, 1, "uint16")[0],
        idle_coolant_min=u8(IDLE_COOLANT_MIN_ADDRESS),
        idle_coolant_max=u8(IDLE_COOLANT_MAX_ADDRESS),
        idle_oil_min=u8(IDLE_OIL_MIN_ADDRESS),
        idle_oil_max=u8(IDLE_OIL_MAX_ADDRESS),
        idle_oil_enabled=bool(u8(IDLE_OIL_OPTION_ADDRESS) & 1),
        idle_iat_enabled=bool(u8(IDLE_IAT_OPTION_ADDRESS) & 1),
        idle_iat_min=u8(IDLE_IAT_MIN_ADDRESS),
        idle_iat_max=u8(IDLE_IAT_MAX_ADDRESS),
        idle_speed_byte_max=u8(IDLE_SPEED_BYTE_MAX_ADDRESS),
        idle_rearm_reload=u8(IDLE_REARM_RELOAD_ADDRESS),
        battery_min_exclusive=u8(BATTERY_MIN_EXCLUSIVE_ADDRESS),
        battery_max=u8(BATTERY_MAX_ADDRESS),
        closed_throttle_clears_operating=(u8(CLOSED_THROTTLE_OPTION_ADDRESS) & 2) == 0,
        coolant_ceiling=u8(COOLANT_CEILING_ADDRESS),
        coolant_latched_min=u8(COOLANT_LATCHED_MIN_ADDRESS),
        coolant_unlatched_min=u8(COOLANT_UNLATCHED_MIN_ADDRESS),
        engine_speed_min=u8(ENGINE_SPEED_MIN_ADDRESS),
        rise_period=reload_cells.pop(),
    )


def speed_byte(vehicle_speed_kmh: float) -> int:
    """Return the coarse speed byte of a km/h value, as ffff115e / 20."""
    return min(0xFF, math.floor(vehicle_speed_kmh * 10) // SPEED_BYTE_DIVISOR)


@dataclass
class _ReplayFlags:
    idle_rpm: bool = False
    idle_cool_low: bool = False
    idle_cool_high: bool = False
    idle_oil_low: bool = False
    idle_oil_high: bool = False
    idle_iat_low: bool = False
    idle_iat_high: bool = False
    coolant_ceiling: bool = False
    coolant_latched: bool = False
    coolant_unlatched: bool = False
    engine_speed: bool = False
    activated: bool = False
    last_failure: int | None = None


def replay_states(
    inputs: list[StateInput],
    calibration: StateCalibration,
    *,
    app1_released_max: int,
    rearm_snapshots: int,
    latch_initial: bool,
) -> list[IntakeState]:
    """Replay 0xFFFF24A7 bit 1 and 0xFFFF246B bit 6 once per snapshot.

    Hysteresis flags start clear, and a producer restart clears them and the
    earlier-activation flag 0xFFFF248F bit 4. The latch keeps its state across
    a restart. After an earlier activation, bit 1 stays clear for
    rearm_snapshots ticks after the last failing pass.
    """
    cal = calibration
    states: list[IntakeState] = []
    latch = latch_initial
    previous: StateInput | None = None
    flags = _ReplayFlags()
    offset = IDLE_TEMPERATURE_OFFSET
    for sample in inputs:
        if previous is not None and sample.run != previous.run:
            flags = _ReplayFlags()
        previous = sample
        rpm = min(0xFF, sample.rpm_raw)
        coolant = sample.coolant_raw

        # Prologue flags: ffff24a9 bits 3, 6, and 0, ffff24a8 bit 4, latch.
        flags.coolant_unlatched = (
            coolant + (offset if flags.coolant_unlatched else 0) > cal.coolant_unlatched_min
        )
        flags.coolant_ceiling = (
            coolant - (offset if flags.coolant_ceiling else 0) <= cal.coolant_ceiling
        )
        flags.engine_speed = (
            rpm + (ENGINE_SPEED_OFFSET if flags.engine_speed else 0) >= cal.engine_speed_min
        )
        flags.coolant_latched = (
            coolant + (offset if flags.coolant_latched else 0) > cal.coolant_latched_min
        )
        if coolant >= LATCH_SET_COOLANT:
            latch = True
        if coolant < LATCH_CLEAR_COOLANT:
            latch = False

        # Idle-source terms.
        flags.idle_rpm = rpm >= cal.idle_rpm_hold + (
            0 if flags.idle_rpm else cal.idle_rpm_set_offset
        )
        flags.idle_cool_low = (
            coolant + (offset if flags.idle_cool_low else 0) > cal.idle_coolant_min
        )
        flags.idle_cool_high = (
            coolant - (offset if flags.idle_cool_high else 0) <= cal.idle_coolant_max
        )
        flags.idle_oil_low = (
            sample.oil_raw + (offset if flags.idle_oil_low else 0) > cal.idle_oil_min
        )
        flags.idle_oil_high = (
            sample.oil_raw - (offset if flags.idle_oil_high else 0) <= cal.idle_oil_max
        )
        flags.idle_iat_low = (
            sample.iat_raw + (offset if flags.idle_iat_low else 0) >= cal.idle_iat_min
        )
        flags.idle_iat_high = (
            sample.iat_raw - (offset if flags.idle_iat_high else 0) < cal.idle_iat_max
        )
        closed_throttle = sample.app1_raw <= app1_released_max
        battery = cal.battery_min_exclusive < sample.battery_raw <= cal.battery_max
        idle_terms = {
            "battery": battery,
            "rpm": flags.idle_rpm,
            "bfs": sample.bfs_raw >= cal.idle_bfs_min,
            "coolant": flags.idle_cool_low and flags.idle_cool_high,
            "oil": not cal.idle_oil_enabled or (flags.idle_oil_low and flags.idle_oil_high),
            "iat": not cal.idle_iat_enabled or (flags.idle_iat_low and flags.idle_iat_high),
            "closed_throttle": closed_throttle,
            "speed": speed_byte(sample.vehicle_speed_kmh) <= cal.idle_speed_byte_max,
        }
        failing_idle = tuple(name for name, value in idle_terms.items() if not value)
        if failing_idle:
            idle_bit = False
            flags.last_failure = sample.tick
        elif (
            flags.activated
            and flags.last_failure is not None
            and sample.tick - flags.last_failure <= rearm_snapshots
        ):
            idle_bit = False
            failing_idle = ("rearm_wait",)
        else:
            # The set path stores 0 to 0xFFFF2527 at 0xBD9CA.
            idle_bit = True
            flags.activated = True
            flags.last_failure = None

        operating_terms = {
            "battery": battery,
            "pedal_applied": not (closed_throttle and cal.closed_throttle_clears_operating),
            "coolant_ceiling": flags.coolant_ceiling,
            "coolant_latched" if latch else "coolant_unlatched": (
                flags.coolant_latched if latch else flags.coolant_unlatched
            ),
            "engine_speed": flags.engine_speed,
        }
        failing_operating = tuple(name for name, value in operating_terms.items() if not value)
        states.append(
            IntakeState(
                idle_bit=idle_bit,
                operating_bit=idle_bit or not failing_operating,
                latch=latch,
                failing_idle_terms=failing_idle,
                failing_operating_terms=failing_operating,
            )
        )
    return states


def rise_indices(samples: Sequence[_TargetSample], rise_period: int) -> set[int]:
    """Return the snapshots of every rise of one count per countdown period.

    A rise holds at least RISE_MIN_STEPS one-count steps of the target spaced
    exactly rise_period ticks apart; it covers its steps and the countdown
    period before the first step.
    """
    steps = [
        index
        for index in range(1, len(samples))
        if samples[index].run == samples[index - 1].run
        and samples[index].tick - samples[index - 1].tick == 1
        and samples[index].reference_a_raw == samples[index - 1].reference_a_raw + 1
    ]
    rises: list[list[int]] = []
    for index in steps:
        if (
            rises
            and samples[index].run == samples[rises[-1][-1]].run
            and samples[index].tick - samples[rises[-1][-1]].tick == rise_period
        ):
            rises[-1].append(index)
        else:
            rises.append([index])
    covered: set[int] = set()
    for rise in rises:
        if len(rise) < RISE_MIN_STEPS:
            continue
        first_tick = samples[rise[0]].tick - rise_period
        for index in range(rise[0], -1, -1):
            if samples[index].run != samples[rise[0]].run or samples[index].tick < first_tick:
                break
            covered.add(index)
        covered.update(range(rise[0], rise[-1] + 1))
    return covered


def comparison_indices(
    samples: Sequence[_TargetSample],
    bands: Collection[str],
    points: Sequence[_BandPoint],
) -> list[int]:
    return [
        index
        for index in range(1, len(samples))
        if samples[index].run == samples[index - 1].run
        and samples[index].tick - samples[index - 1].tick == 1
        and points[index - 1].coolant_band in bands
    ]


def start_unresolved(
    samples: Sequence[_TargetSample],
    states: Sequence[IntakeState],
    rises: Collection[int],
) -> set[int]:
    """Return the leading comparisons that the unobservable start terms decide.

    When the first snapshots of the first run already pass every observable
    idle-source term while the target stays 0x80 until the first rise, the
    start delay of FUN_000BD20A (0xFFFF19AA, 0xFFFF2528) is not in the
    recording, and those comparisons are left unresolved.
    """
    if not rises:
        return set()
    first_rise = min(rises)
    unresolved: set[int] = set()
    for index in range(1, first_rise):
        if (
            samples[index].run != samples[0].run
            or not states[index - 1].idle_bit
            or samples[index].reference_a_raw != 0x80
        ):
            return set()
        unresolved.add(index)
    return unresolved


def _classify_map_target(target: int, selected: int) -> str:
    if target == selected:
        return "map_exact_active" if selected != 0x80 else "map_exact_0x80"
    if target == 0x80:
        return "map_target_0x80"
    if abs(target - selected) <= 3:
        return "map_within_3"
    return "map_other"


def classify(  # noqa: PLR0913, PLR0917
    index: int,
    samples: Sequence[_TargetSample],
    points: Sequence[_ClassifyPoint],
    states: Sequence[IntakeState],
    rises: Collection[int],
    unresolved: Collection[int],
) -> str:
    target = samples[index].reference_a_raw
    point = points[index - 1]
    state = states[index - 1]
    if index in unresolved:
        return "start_unresolved"
    if not state.operating_bit:
        return "neutral_target_0x80" if target == 0x80 else "neutral_target_active"
    if state.idle_bit:
        if target == point.alternate_source_raw:
            return "idle_exact"
        return "idle_rise" if index in rises else "idle_other"
    return _classify_map_target(target, point.coolant_selected_raw)
