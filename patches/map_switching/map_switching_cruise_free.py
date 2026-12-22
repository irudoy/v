"""Executable reference model for stationary-menu and cruise-free Map Switching.

Defines the 32-byte ROM configuration record (``MSCF`` v2), the stationary
vehicle-speed predicate over CAN 0x284, the three non-overlapping map
selection modes:

1. Stationary cruise menu (speed == 0, ASCD enabled):
   Hold CANCEL for ``cancel_hold_ticks`` (default 20 = 1.024 s) with the
   accelerator released -> enter menu showing the current map on the tachometer
   (1000..5000 RPM) and 1 MIL flash. RES/ACCEL (+1) and COAST/SET (-1) cycle
   through Maps 1..5 with wrap-around and reset the inactivity timer. A fresh
   CANCEL edge, the inactivity timeout (default 586 ticks = 30.00 s), or
   vehicle motion commits the selected map with 1 MIL flash and restores live
   RPM. Pressing the accelerator (or ASCD MAIN) aborts immediately without
   commit so Rolling Launch retains unconditional priority.
2. Moving cruise direct gesture (speed > 0, ASCD enabled):
   SET + 1..5 CANCEL taps -> release SET commits the map with N MIL flashes.
   Never overrides CRUISE/SET or tachometer frames.
3. Stationary RPM == 0 brake+APP stateful selector (cruise-free):
   Brake held + debounced full accelerator press (>75%) enters selection mode
   showing the current map on the tachometer + 1 MIL flash without incrementing.
   Each subsequent release (<25%) -> full press (>75%) cycles 1..5 -> 1 on the
   tachometer. Releasing the brake commits the selected map with 1 MIL flash
   and restores live RPM (0).

The SH-2E assembly units in ``patches/map_switching/map-switching-cruise-free.s``,
``patches/map_switching/map-switching-cruise-free-feedback.s``, and
``patches/map_switching/map-switching-cruise-free-menu.s`` must match this model on every
boundary and fail-closed path.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from patches.map_switching._map_switching_cruise_free_types import (
    BUTTON_CANCEL,
    BUTTON_INVALID,
    BUTTON_RELEASED,
    BUTTON_RES,
    BUTTON_SET,
    CONFIG_FORMAT,
    CONFIG_MAGIC,
    CONFIG_MAGIC_WORD,
    CONFIG_SENTINEL,
    CONFIG_SIZE,
    CONFIG_VERSION,
    DEFAULT_CONFIG,
    DEFAULT_CONFIG_BYTES,
    FLAG_ASCD_ENABLED,
    FLAG_CRUISE_FREE_ENABLED,
    FLAG_MIL_ENABLED,
    FLAG_TACH_ALLOWED,
    MIL_MASK,
    SLOT_COUNT,
    STATIONARY_OBSERVED_BIT,
    STATIONARY_VALID_BIT,
    TACH_WIRE_PER_SLOT,
    VALID_FLAGS_MASK,
    BlockReason,
    CruiseFreeConfig,
    CruiseFreeDecision,
    CruiseFreePhase,
    CruiseFreeState,
    MenuDecision,
    MenuPhase,
    StationaryState,
    TachMode,
    _clear_cf_transient,
    _clear_menu_transient,
    _config_valid,
    _stationary_live,
    _wipe_invalid_state,
    advance_stationary,
)

__all__ = [
    "BUTTON_CANCEL",
    "BUTTON_INVALID",
    "BUTTON_RELEASED",
    "BUTTON_RES",
    "BUTTON_SET",
    "CONFIG_FORMAT",
    "CONFIG_MAGIC",
    "CONFIG_MAGIC_WORD",
    "CONFIG_SENTINEL",
    "CONFIG_SIZE",
    "CONFIG_VERSION",
    "DEFAULT_CONFIG",
    "DEFAULT_CONFIG_BYTES",
    "FLAG_ASCD_ENABLED",
    "FLAG_CRUISE_FREE_ENABLED",
    "FLAG_MIL_ENABLED",
    "FLAG_TACH_ALLOWED",
    "MIL_MASK",
    "SLOT_COUNT",
    "STATIONARY_OBSERVED_BIT",
    "STATIONARY_VALID_BIT",
    "TACH_WIRE_PER_SLOT",
    "VALID_FLAGS_MASK",
    "BlockReason",
    "CruiseFreeConfig",
    "CruiseFreeDecision",
    "CruiseFreePhase",
    "CruiseFreeRuntime",
    "CruiseFreeState",
    "MenuDecision",
    "MenuPhase",
    "StationaryState",
    "TachMode",
    "advance_cruise_free",
    "advance_stationary",
    "advance_stationary_menu",
    "tach_wire_word",
]


@dataclass(frozen=True)
class CruiseFreeRuntime:
    """Unified CF RAM bank holding stationary, brake+APP, menu, and tach state."""

    stationary: StationaryState = field(default_factory=StationaryState)
    selector: CruiseFreeState = field(default_factory=CruiseFreeState)

    def _wipe_invalid_config(self, *, last_reason: BlockReason | None = None) -> CruiseFreeRuntime:
        return CruiseFreeRuntime(
            stationary=StationaryState(),
            selector=_wipe_invalid_state(self.selector, last_reason=last_reason),
        )

    def step_stationary(
        self,
        *,
        port_ready: bool,
        hcan1_ready: bool,
        new_frame: bool,
        raw_speed: int,
        config: CruiseFreeConfig | None,
    ) -> CruiseFreeRuntime:
        if not _config_valid(config):
            return self._wipe_invalid_config()
        next_stat = advance_stationary(
            self.stationary,
            port_ready=port_ready,
            hcan1_ready=hcan1_ready,
            new_frame=new_frame,
            raw_speed=raw_speed,
            config=config,
        )
        return CruiseFreeRuntime(stationary=next_stat, selector=self.selector)

    def step_menu(  # noqa: PLR0913
        self,
        *,
        active_index: int,
        current_code: int,
        previous_code: int,
        feedback_active: bool,
        port_ready: bool,
        hcan1_ready: bool,
        app1: int,
        app2: int,
        config: CruiseFreeConfig | None,
    ) -> tuple[CruiseFreeRuntime, MenuDecision]:
        if config is None or not config.is_valid():
            wiped = self._wipe_invalid_config()
            return wiped, MenuDecision(state=wiped.selector, route=0)
        dec = advance_stationary_menu(
            self.selector,
            active_index=active_index,
            current_code=current_code,
            previous_code=previous_code,
            feedback_active=feedback_active,
            stationary=self.stationary,
            port_ready=port_ready,
            hcan1_ready=hcan1_ready,
            app1=app1,
            app2=app2,
            config=config,
        )
        return (
            CruiseFreeRuntime(stationary=self.stationary, selector=dec.state),
            dec,
        )

    def step_selector(  # noqa: PLR0913
        self,
        *,
        active_index: int,
        port_ready: bool,
        hcan1_ready: bool,
        rpm_fine: int,
        rpm_coarse: int,
        brake_held: bool,
        app1: int,
        app2: int,
        config: CruiseFreeConfig | None,
    ) -> tuple[CruiseFreeRuntime, int | None]:
        dec = advance_cruise_free(
            self.selector,
            active_index=active_index,
            stationary=self.stationary,
            port_ready=port_ready,
            hcan1_ready=hcan1_ready,
            rpm_fine=rpm_fine,
            rpm_coarse=rpm_coarse,
            brake_held=brake_held,
            app1=app1,
            app2=app2,
            config=config,
        )
        return (
            CruiseFreeRuntime(stationary=dec.stationary, selector=dec.state),
            dec.commit_index,
        )

    def step_tach_wire(  # noqa: PLR0913
        self,
        *,
        port_ready: bool,
        hcan1_ready: bool,
        rpm_fine: int,
        rpm_coarse: int,
        app1: int = 151,
        app2: int = 151,
        config: CruiseFreeConfig | None,
    ) -> tuple[int | None, CruiseFreeRuntime]:
        if not _config_valid(config):
            return None, self._wipe_invalid_config()
        wire, next_sel = tach_wire_word(
            self.selector,
            stationary=self.stationary,
            port_ready=port_ready,
            hcan1_ready=hcan1_ready,
            rpm_fine=rpm_fine,
            rpm_coarse=rpm_coarse,
            app1=app1,
            app2=app2,
            config=config,
        )
        return wire, CruiseFreeRuntime(stationary=self.stationary, selector=next_sel)


@dataclass(frozen=True)
class _MenuContext:
    cur: int
    current_code: int
    previous_code: int
    feedback_active: bool
    stat_live: bool
    accel_pressed: bool
    config: CruiseFreeConfig


def _enter_stationary_menu(
    state: CruiseFreeState,
    cur: int,
    config: CruiseFreeConfig,
) -> MenuDecision:
    slot = cur + 1
    tach_on = bool(config.flags & FLAG_TACH_ALLOWED)
    entered = replace(
        state,
        menu_phase=MenuPhase.ACTIVE,
        menu_slot=slot,
        menu_timer=0,
        tach_mode=TachMode.STATIONARY_MENU if tach_on else TachMode.OFF,
        tach_slot=slot if tach_on else 0,
    )
    return MenuDecision(state=entered, route=1, mil_pulses=1)


def _step_menu_idle(state: CruiseFreeState, ctx: _MenuContext) -> MenuDecision:
    if not ctx.stat_live:
        return MenuDecision(state=state, route=0)
    if (
        ctx.feedback_active
        or ctx.accel_pressed
        or state.phase >= CruiseFreePhase.ACTIVE_PRESSED
        or ctx.current_code != BUTTON_CANCEL
    ):
        return MenuDecision(state=state, route=2)
    if ctx.config.cancel_hold_ticks <= 1:
        return _enter_stationary_menu(state, ctx.cur, ctx.config)
    holding = replace(
        state,
        menu_phase=MenuPhase.HOLDING_CANCEL,
        menu_slot=0,
        menu_timer=1,
    )
    return MenuDecision(state=holding, route=1)


def _step_menu_holding(state: CruiseFreeState, ctx: _MenuContext) -> MenuDecision:
    if ctx.accel_pressed:
        return MenuDecision(state=_clear_menu_transient(state, clear_tach=False), route=1)
    if not ctx.stat_live:
        return MenuDecision(state=_clear_menu_transient(state, clear_tach=False), route=0)
    if ctx.feedback_active or ctx.current_code != BUTTON_CANCEL:
        return MenuDecision(state=_clear_menu_transient(state, clear_tach=False), route=2)
    timer = (state.menu_timer + 1) & 0xFFFF
    if timer >= ctx.config.cancel_hold_ticks:
        return _enter_stationary_menu(state, ctx.cur, ctx.config)
    return MenuDecision(state=replace(state, menu_timer=timer), route=1)


def _commit_menu_slot(state: CruiseFreeState, slot: int) -> MenuDecision:
    committed = replace(
        _clear_menu_transient(state, clear_tach=True),
        active_source=3,
    )
    return MenuDecision(state=committed, route=1, commit_index=slot - 1, mil_pulses=1)


def _step_menu_active_edge(
    state: CruiseFreeState,
    slot: int,
    ctx: _MenuContext,
) -> MenuDecision | None:
    if ctx.current_code == ctx.previous_code:
        return None
    if ctx.current_code == BUTTON_CANCEL:
        return _commit_menu_slot(state, slot)
    if ctx.current_code not in (BUTTON_RES, BUTTON_SET):
        return None
    next_slot = (
        (1 if slot >= SLOT_COUNT else slot + 1)
        if ctx.current_code == BUTTON_RES
        else (SLOT_COUNT if slot <= 1 else slot - 1)
    )
    tach_on = bool(ctx.config.flags & FLAG_TACH_ALLOWED)
    updated = replace(
        state,
        menu_slot=next_slot,
        menu_timer=0,
        tach_mode=TachMode.STATIONARY_MENU if tach_on else TachMode.OFF,
        tach_slot=next_slot if tach_on else 0,
    )
    return MenuDecision(state=updated, route=1)


def _step_menu_active(state: CruiseFreeState, ctx: _MenuContext) -> MenuDecision:
    slot = state.menu_slot
    if not 1 <= slot <= SLOT_COUNT or ctx.accel_pressed or ctx.current_code == BUTTON_INVALID:
        return MenuDecision(state=_clear_menu_transient(state, clear_tach=True), route=1)
    if not ctx.stat_live:
        return _commit_menu_slot(state, slot)
    edge_decision = _step_menu_active_edge(state, slot, ctx)
    if edge_decision is not None:
        return edge_decision
    timer = (state.menu_timer + 1) & 0xFFFF
    if timer >= ctx.config.menu_timeout_ticks:
        return _commit_menu_slot(state, slot)
    tach_on = bool(ctx.config.flags & FLAG_TACH_ALLOWED)
    return MenuDecision(
        state=replace(
            state,
            menu_timer=timer,
            tach_mode=TachMode.STATIONARY_MENU if tach_on else TachMode.OFF,
            tach_slot=slot if tach_on else 0,
        ),
        route=1,
    )


def advance_stationary_menu(  # noqa: PLR0913
    state: CruiseFreeState,
    *,
    active_index: int,
    current_code: int,
    previous_code: int,
    feedback_active: bool,
    stationary: StationaryState,
    port_ready: bool,
    hcan1_ready: bool,
    app1: int,
    app2: int,
    config: CruiseFreeConfig,
) -> MenuDecision:
    """Evaluate one 51.2 ms tick of the stationary cruise menu (Mode 1)."""
    ctx = _MenuContext(
        cur=active_index if 0 <= active_index < SLOT_COUNT else 0,
        current_code=current_code,
        previous_code=previous_code,
        feedback_active=feedback_active,
        stat_live=_stationary_live(
            stationary,
            port_ready=port_ready,
            hcan1_ready=hcan1_ready,
            config=config,
        ),
        accel_pressed=app1 > config.app_release_max or app2 > config.app_release_max,
        config=config,
    )
    if state.menu_phase not in (MenuPhase.IDLE, MenuPhase.HOLDING_CANCEL, MenuPhase.ACTIVE):
        state = _clear_menu_transient(
            state, clear_tach=(state.tach_mode == TachMode.STATIONARY_MENU)
        )
    phase = MenuPhase(state.menu_phase)
    if phase == MenuPhase.IDLE:
        return _step_menu_idle(state, ctx)
    if phase == MenuPhase.HOLDING_CANCEL:
        return _step_menu_holding(state, ctx)
    return _step_menu_active(state, ctx)


def _reset_cf(
    state: CruiseFreeState,
    reason: BlockReason,
    stationary: StationaryState,
) -> CruiseFreeDecision:
    return CruiseFreeDecision(
        state=replace(
            _clear_cf_transient(state, clear_tach_if_mode2=True),
            last_reason=int(reason),
        ),
        commit_index=None,
        stationary=stationary,
    )


def _reset_cf_invalid_cfg(state: CruiseFreeState, reason: BlockReason) -> CruiseFreeDecision:
    return CruiseFreeDecision(
        state=_wipe_invalid_state(state, last_reason=reason),
        commit_index=None,
        stationary=StationaryState(),
    )


@dataclass(frozen=True)
class _CfInputs:
    active_index: int
    stationary: StationaryState
    port_ready: bool
    hcan1_ready: bool
    rpm_fine: int
    rpm_coarse: int
    brake_held: bool
    app1: int
    app2: int
    config: CruiseFreeConfig


def _handle_cf_brake_released(
    state: CruiseFreeState,
    stationary: StationaryState,
) -> CruiseFreeDecision:
    if (
        state.phase in (CruiseFreePhase.ACTIVE_PRESSED, CruiseFreePhase.ACTIVE_RELEASED)
        and 1 <= state.selected_slot <= SLOT_COUNT
    ):
        committed = replace(
            _clear_cf_transient(state, clear_tach_if_mode2=True),
            last_reason=BlockReason.NONE,
            active_source=2,
        )
        return CruiseFreeDecision(
            state=committed,
            commit_index=state.selected_slot - 1,
            mil_pulses=1,
            stationary=stationary,
        )
    return _reset_cf(state, BlockReason.BRAKE_RELEASED, stationary)


def _check_cf_interlocks(
    state: CruiseFreeState,
    inputs: _CfInputs,
) -> CruiseFreeDecision | None:
    cfg = inputs.config
    block_reason: BlockReason | None = None
    if not (cfg.flags & FLAG_CRUISE_FREE_ENABLED):
        block_reason = BlockReason.CONFIG_DISABLED_OR_INVALID
    elif inputs.rpm_fine != 0 or inputs.rpm_coarse != 0:
        block_reason = BlockReason.ENGINE_RUNNING
    elif not _stationary_live(
        inputs.stationary,
        port_ready=inputs.port_ready,
        hcan1_ready=inputs.hcan1_ready,
        config=cfg,
    ):
        block_reason = BlockReason.NOT_STATIONARY
    if block_reason is not None:
        return _reset_cf(state, block_reason, inputs.stationary)
    if not inputs.brake_held:
        return _handle_cf_brake_released(state, inputs.stationary)
    if not (
        cfg.app_min_valid <= inputs.app1 <= cfg.app1_max_valid
        and cfg.app_min_valid <= inputs.app2 <= cfg.app2_max_valid
        and abs(inputs.app1 - inputs.app2) <= cfg.app_diff_max
    ):
        return _reset_cf(state, BlockReason.PEDAL_IMPLAUSIBLE, inputs.stationary)
    return None


def _step_cf_wait_release(
    state: CruiseFreeState,
    phase: CruiseFreePhase,
    inputs: _CfInputs,
) -> CruiseFreeDecision:
    cfg = inputs.config
    if inputs.app1 <= cfg.app_release_max and inputs.app2 <= cfg.app_release_max:
        deb = state.debounce + 1
        if deb >= cfg.debounce_ticks:
            next_phase = (
                CruiseFreePhase.ARMED_ENTER
                if phase == CruiseFreePhase.IDLE_WAIT_RELEASE
                else CruiseFreePhase.ACTIVE_RELEASED
            )
            return CruiseFreeDecision(
                state=replace(state, phase=next_phase, debounce=0, last_reason=BlockReason.NONE),
                stationary=inputs.stationary,
            )
        return CruiseFreeDecision(
            state=replace(state, debounce=deb, last_reason=BlockReason.NONE),
            stationary=inputs.stationary,
        )
    return CruiseFreeDecision(
        state=replace(state, debounce=0, last_reason=BlockReason.NONE),
        stationary=inputs.stationary,
    )


def _step_cf_wait_press(
    state: CruiseFreeState,
    phase: CruiseFreePhase,
    inputs: _CfInputs,
) -> CruiseFreeDecision:
    cfg = inputs.config
    if not (inputs.app1 >= cfg.app_press_min and inputs.app2 >= cfg.app_press_min):
        return CruiseFreeDecision(
            state=replace(state, debounce=0, last_reason=BlockReason.NONE),
            stationary=inputs.stationary,
        )
    deb = state.debounce + 1
    if deb < cfg.debounce_ticks:
        return CruiseFreeDecision(
            state=replace(state, debounce=deb, last_reason=BlockReason.NONE),
            stationary=inputs.stationary,
        )
    tach_on = bool(cfg.flags & FLAG_TACH_ALLOWED)
    if phase == CruiseFreePhase.ARMED_ENTER:
        cur = inputs.active_index if 0 <= inputs.active_index < SLOT_COUNT else 0
        slot = cur + 1
        mil_pulses = 1
    else:
        slot = 1 if state.selected_slot >= SLOT_COUNT else state.selected_slot + 1
        mil_pulses = 0
    return CruiseFreeDecision(
        state=replace(
            state,
            phase=CruiseFreePhase.ACTIVE_PRESSED,
            debounce=0,
            selected_slot=slot,
            tach_mode=TachMode.BRAKE_APP_RPM0 if tach_on else TachMode.OFF,
            tach_slot=slot if tach_on else 0,
            last_reason=BlockReason.NONE,
        ),
        mil_pulses=mil_pulses,
        stationary=inputs.stationary,
    )


def advance_cruise_free(  # noqa: PLR0913
    state: CruiseFreeState,
    *,
    active_index: int,
    stationary: StationaryState,
    port_ready: bool,
    hcan1_ready: bool,
    rpm_fine: int,
    rpm_coarse: int,
    brake_held: bool,
    app1: int,
    app2: int,
    config: CruiseFreeConfig | None,
) -> CruiseFreeDecision:
    """Evaluate one Mode 3 stateful RPM==0 brake+APP selector step."""
    if config is None or not config.is_valid():
        return _reset_cf_invalid_cfg(state, BlockReason.CONFIG_DISABLED_OR_INVALID)
    inputs = _CfInputs(
        active_index=active_index,
        stationary=stationary,
        port_ready=port_ready,
        hcan1_ready=hcan1_ready,
        rpm_fine=rpm_fine,
        rpm_coarse=rpm_coarse,
        brake_held=brake_held,
        app1=app1,
        app2=app2,
        config=config,
    )
    interlock = _check_cf_interlocks(state, inputs)
    if interlock is not None:
        return interlock
    try:
        phase = CruiseFreePhase(state.phase)
    except ValueError:
        return CruiseFreeDecision(
            state=replace(
                _clear_cf_transient(state, clear_tach_if_mode2=True),
                last_reason=BlockReason.NONE,
            ),
            stationary=stationary,
        )
    if (
        phase in (CruiseFreePhase.ACTIVE_PRESSED, CruiseFreePhase.ACTIVE_RELEASED)
        and not 1 <= state.selected_slot <= SLOT_COUNT
    ):
        return CruiseFreeDecision(
            state=replace(
                _clear_cf_transient(state, clear_tach_if_mode2=True),
                last_reason=BlockReason.NONE,
            ),
            stationary=stationary,
        )
    if phase in (CruiseFreePhase.IDLE_WAIT_RELEASE, CruiseFreePhase.ACTIVE_PRESSED):
        return _step_cf_wait_release(state, phase, inputs)
    return _step_cf_wait_press(state, phase, inputs)


def tach_wire_word(  # noqa: PLR0913
    state: CruiseFreeState,
    *,
    stationary: StationaryState,
    port_ready: bool,
    hcan1_ready: bool,
    rpm_fine: int,
    rpm_coarse: int,
    app1: int = 151,
    app2: int = 151,
    config: CruiseFreeConfig | None,
) -> tuple[int | None, CruiseFreeState]:
    """Compute optional stationary tachometer wire value (wire / 8 RPM).

    Returns ``(None, new_state)`` when stock 0x180/0x1F9 bytes must remain
    untouched, or ``(slot * 0x1F40, state)`` while the mode interlock holds.
    """
    if config is None or not config.is_valid():
        return None, _wipe_invalid_state(state)

    clear_tach = replace(state, tach_mode=TachMode.OFF, tach_slot=0)
    if (
        not (config.flags & FLAG_TACH_ALLOWED)
        or state.tach_mode == TachMode.OFF
        or not 1 <= state.tach_slot <= SLOT_COUNT
    ):
        return None, clear_tach

    stat_live = _stationary_live(
        stationary,
        port_ready=port_ready,
        hcan1_ready=hcan1_ready,
        config=config,
    )
    if state.tach_mode == TachMode.STATIONARY_MENU:
        if app1 > config.app_release_max or app2 > config.app_release_max:
            return None, _clear_menu_transient(state, clear_tach=True)
        # Clear tach immediately so live RPM returns <=10.24 ms; keep
        # menu_phase/menu_slot intact so selector_host commits on next tick.
        return (state.tach_slot * TACH_WIRE_PER_SLOT, state) if stat_live else (None, clear_tach)

    if (
        state.tach_mode == TachMode.BRAKE_APP_RPM0
        and rpm_fine == 0
        and rpm_coarse == 0
        and stat_live
    ):
        return state.tach_slot * TACH_WIRE_PER_SLOT, state

    return None, clear_tach
