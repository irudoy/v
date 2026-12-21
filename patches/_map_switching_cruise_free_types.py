"""Types, configuration codec, and stationary predicate for cruise-free Map Switching."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import IntEnum
import struct


CONFIG_MAGIC = b"MSCF"
CONFIG_MAGIC_WORD = int.from_bytes(CONFIG_MAGIC, "big")
CONFIG_VERSION = 2
CONFIG_SENTINEL = 0xA55A5AA5
CONFIG_SIZE = 32
# Exact 32-byte big-endian layout (MSCF v2):
#   +0x00: 4s  magic ("MSCF")
#   +0x04: B   version (2)
#   +0x05: B   flags (bit0=ascd, bit1=cruise_free, bit2=tach_allowed, bit3=mil_enabled)
#   +0x06: B   cancel_hold_ticks (20 -> 1.024 s at 51.2 ms selector tick)
#   +0x07: B   age_limit_ticks (3 -> 30.72 ms at 10.24 ms HCAN1 RX tick)
#   +0x08: H   app_min_valid (60)
#   +0x0A: H   app1_max_valid (964)
#   +0x0C: H   app2_max_valid (1000)
#   +0x0E: H   app_diff_max (60)
#   +0x10: H   app_release_max (260)
#   +0x12: H   app_press_min (700)
#   +0x14: H   menu_timeout_ticks (586 -> 30.0032 s at 51.2 ms selector tick)
#   +0x16: B   debounce_ticks (2)
#   +0x17: B   reserved1 (0)
#   +0x18: I   reserved2 (0)
#   +0x1C: I   sentinel (0xA55A5AA5)
CONFIG_FORMAT = struct.Struct(">4sBBBBHHHHHHHBBII")
assert CONFIG_FORMAT.size == CONFIG_SIZE

FLAG_ASCD_ENABLED = 0x01
FLAG_CRUISE_FREE_ENABLED = 0x02
FLAG_TACH_ALLOWED = 0x04
FLAG_MIL_ENABLED = 0x08
VALID_FLAGS_MASK = (
    FLAG_ASCD_ENABLED
    | FLAG_CRUISE_FREE_ENABLED
    | FLAG_TACH_ALLOWED
    | FLAG_MIL_ENABLED
)

MIL_MASK = 0x20
TACH_WIRE_PER_SLOT = 0x1F40  # 8000 wire counts = 1000 RPM at wire / 8 RPM
SLOT_COUNT = 5

STATIONARY_OBSERVED_BIT = 0x01
STATIONARY_VALID_BIT = 0x02

BUTTON_INVALID = 0x00
BUTTON_CANCEL = 0x02
BUTTON_SET = 0x08
BUTTON_RES = 0x10
BUTTON_RELEASED = 0x20


class CruiseFreePhase(IntEnum):
    IDLE_WAIT_RELEASE = 0
    ARMED_ENTER = 1
    ACTIVE_PRESSED = 2
    ACTIVE_RELEASED = 3


class MenuPhase(IntEnum):
    IDLE = 0
    HOLDING_CANCEL = 1
    ACTIVE = 2


class TachMode(IntEnum):
    OFF = 0
    STATIONARY_MENU = 1
    BRAKE_APP_RPM0 = 2


class BlockReason(IntEnum):
    NONE = 0
    CONFIG_DISABLED_OR_INVALID = 1
    ENGINE_RUNNING = 2
    NOT_STATIONARY = 3
    BRAKE_RELEASED = 4
    PEDAL_IMPLAUSIBLE = 5
    ARBITRATION_BLOCKED = 6


@dataclass(frozen=True)
class CruiseFreeConfig:
    flags: int = VALID_FLAGS_MASK
    cancel_hold_ticks: int = 20
    age_limit_ticks: int = 3
    app_min_valid: int = 60
    app1_max_valid: int = 964
    app2_max_valid: int = 1000
    app_diff_max: int = 60
    app_release_max: int = 260
    app_press_min: int = 700
    menu_timeout_ticks: int = 586
    debounce_ticks: int = 2

    def validate(self):
        if self.flags & ~VALID_FLAGS_MASK:
            raise ValueError(f"unsupported cruise-free flags {self.flags:#x}")
        if not 1 <= self.cancel_hold_ticks <= 255:
            raise ValueError("cancel_hold_ticks must lie in 1..255")
        if not 1 <= self.age_limit_ticks <= 254:
            raise ValueError("age_limit_ticks must lie in 1..254")
        if not 0 <= self.app_min_valid <= self.app1_max_valid <= 0xFFFF:
            raise ValueError("invalid app1 valid range")
        if not 0 <= self.app_min_valid <= self.app2_max_valid <= 0xFFFF:
            raise ValueError("invalid app2 valid range")
        if not 0 <= self.app_diff_max <= 0xFFFF:
            raise ValueError("invalid app_diff_max")
        if not (
            self.app_min_valid
            <= self.app_release_max
            < self.app_press_min
            <= min(self.app1_max_valid, self.app2_max_valid)
        ):
            raise ValueError(
                "app_release_max < app_press_min must lie within valid APP bounds"
            )
        if not 1 <= self.menu_timeout_ticks <= 0xFFFF:
            raise ValueError("menu_timeout_ticks must lie in 1..65535")
        if not 1 <= self.debounce_ticks <= 255:
            raise ValueError("debounce_ticks must lie in 1..255")

    def is_valid(self) -> bool:
        try:
            self.validate()
        except ValueError:
            return False
        return True

    def to_bytes(self) -> bytes:
        self.validate()
        return CONFIG_FORMAT.pack(
            CONFIG_MAGIC,
            CONFIG_VERSION,
            self.flags,
            self.cancel_hold_ticks,
            self.age_limit_ticks,
            self.app_min_valid,
            self.app1_max_valid,
            self.app2_max_valid,
            self.app_diff_max,
            self.app_release_max,
            self.app_press_min,
            self.menu_timeout_ticks,
            self.debounce_ticks,
            0,
            0,
            CONFIG_SENTINEL,
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> CruiseFreeConfig:
        if len(data) != CONFIG_SIZE:
            raise ValueError(
                f"cruise-free configuration must be {CONFIG_SIZE} bytes"
            )
        (
            magic,
            version,
            flags,
            cancel_hold_ticks,
            age_limit_ticks,
            app_min_valid,
            app1_max_valid,
            app2_max_valid,
            app_diff_max,
            app_release_max,
            app_press_min,
            menu_timeout_ticks,
            debounce_ticks,
            reserved1,
            reserved2,
            sentinel,
        ) = CONFIG_FORMAT.unpack(data)
        if magic != CONFIG_MAGIC:
            raise ValueError(f"bad cruise-free magic {magic!r}")
        if version != CONFIG_VERSION:
            raise ValueError(f"unsupported cruise-free version {version}")
        if reserved1 != 0 or reserved2 != 0:
            raise ValueError("nonzero reserved cruise-free config field")
        if sentinel != CONFIG_SENTINEL:
            raise ValueError(f"bad cruise-free sentinel {sentinel:#x}")
        cfg = cls(
            flags=flags,
            cancel_hold_ticks=cancel_hold_ticks,
            age_limit_ticks=age_limit_ticks,
            app_min_valid=app_min_valid,
            app1_max_valid=app1_max_valid,
            app2_max_valid=app2_max_valid,
            app_diff_max=app_diff_max,
            app_release_max=app_release_max,
            app_press_min=app_press_min,
            menu_timeout_ticks=menu_timeout_ticks,
            debounce_ticks=debounce_ticks,
        )
        cfg.validate()
        return cfg

    @classmethod
    def try_from_bytes(cls, data: bytes) -> CruiseFreeConfig | None:
        try:
            return cls.from_bytes(data)
        except ValueError:
            return None


DEFAULT_CONFIG = CruiseFreeConfig()
DEFAULT_CONFIG_BYTES = DEFAULT_CONFIG.to_bytes()


@dataclass(frozen=True)
class StationaryState:
    flags: int = 0
    age: int = 0xFF
    last_raw_speed: int = 0xFFFF

    @property
    def observed(self) -> bool:
        return bool(self.flags & STATIONARY_OBSERVED_BIT)

    @property
    def valid(self) -> bool:
        return (self.flags & (STATIONARY_OBSERVED_BIT | STATIONARY_VALID_BIT)) == (
            STATIONARY_OBSERVED_BIT | STATIONARY_VALID_BIT
        )


def _config_valid(config: CruiseFreeConfig | None) -> bool:
    return config is not None and config.is_valid()


def _stationary_live(
    stationary: StationaryState,
    *,
    port_ready: bool,
    hcan1_ready: bool,
    config: CruiseFreeConfig,
) -> bool:
    return (
        port_ready
        and hcan1_ready
        and stationary.valid
        and stationary.last_raw_speed == 0
        and stationary.age <= config.age_limit_ticks
    )


def advance_stationary(
    state: StationaryState,
    *,
    port_ready: bool,
    hcan1_ready: bool,
    new_frame: bool,
    raw_speed: int,
    config: CruiseFreeConfig | None,
) -> StationaryState:
    """Update stationary contract state once per 10.24 ms HCAN1 RX dispatch."""
    if not _config_valid(config) or not (port_ready and hcan1_ready):
        return StationaryState(flags=0, age=0xFF, last_raw_speed=0xFFFF)

    assert config is not None
    if new_frame:
        raw = raw_speed & 0xFFFF
        if raw == 0:
            return StationaryState(
                flags=STATIONARY_OBSERVED_BIT | STATIONARY_VALID_BIT,
                age=0,
                last_raw_speed=0,
            )
        return StationaryState(
            flags=STATIONARY_OBSERVED_BIT,
            age=0,
            last_raw_speed=raw,
        )

    age = min(0xFF, state.age + 1)
    observed = bool(state.flags & STATIONARY_OBSERVED_BIT)
    if (
        observed
        and state.last_raw_speed == 0
        and age <= config.age_limit_ticks
    ):
        return StationaryState(
            flags=STATIONARY_OBSERVED_BIT | STATIONARY_VALID_BIT,
            age=age,
            last_raw_speed=0,
        )
    return StationaryState(
        flags=STATIONARY_OBSERVED_BIT if observed else 0,
        age=age,
        last_raw_speed=state.last_raw_speed,
    )


@dataclass(frozen=True)
class CruiseFreeState:
    phase: int = CruiseFreePhase.IDLE_WAIT_RELEASE
    debounce: int = 0
    tach_mode: int = TachMode.OFF
    tach_slot: int = 0
    last_reason: int = BlockReason.NONE
    active_source: int = 0
    menu_phase: int = MenuPhase.IDLE
    menu_slot: int = 0
    menu_timer: int = 0
    selected_slot: int = 0


@dataclass(frozen=True)
class CruiseFreeDecision:
    state: CruiseFreeState
    commit_index: int | None = None
    mil_pulses: int = 0
    stationary: StationaryState = StationaryState()


@dataclass(frozen=True)
class MenuDecision:
    state: CruiseFreeState
    route: int  # 0 = moving ASCD, 1 = menu owned tick, 2 = stationary idle
    commit_index: int | None = None
    mil_pulses: int = 0


def _clear_cf_transient(
    state: CruiseFreeState, *, clear_tach_if_mode2: bool = True
) -> CruiseFreeState:
    tach_mode = state.tach_mode
    tach_slot = state.tach_slot
    if clear_tach_if_mode2 and tach_mode == TachMode.BRAKE_APP_RPM0:
        tach_mode = TachMode.OFF
        tach_slot = 0
    return replace(
        state,
        phase=CruiseFreePhase.IDLE_WAIT_RELEASE,
        debounce=0,
        selected_slot=0,
        tach_mode=tach_mode,
        tach_slot=tach_slot,
    )


def _clear_menu_transient(
    state: CruiseFreeState, *, clear_tach: bool = True
) -> CruiseFreeState:
    tach_mode = TachMode.OFF if clear_tach else state.tach_mode
    tach_slot = 0 if clear_tach else state.tach_slot
    return replace(
        state,
        menu_phase=MenuPhase.IDLE,
        menu_slot=0,
        menu_timer=0,
        tach_mode=tach_mode,
        tach_slot=tach_slot,
    )


def _wipe_invalid_state(
    state: CruiseFreeState, *, last_reason: BlockReason | None = None
) -> CruiseFreeState:
    return CruiseFreeState(
        phase=CruiseFreePhase.IDLE_WAIT_RELEASE,
        debounce=0,
        tach_mode=TachMode.OFF,
        tach_slot=0,
        last_reason=(
            int(last_reason) if last_reason is not None else state.last_reason
        ),
        active_source=state.active_source,
        menu_phase=MenuPhase.IDLE,
        menu_slot=0,
        menu_timer=0,
        selected_slot=0,
    )
