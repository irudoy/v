"""VQ HR deterministic telemetry event rules built on ``nulz.sdk``."""

from __future__ import annotations

import math
from typing import Protocol

from nulz.sdk import EventRecord, EventRule, EventRuleProvider  # ty: ignore[import-not-found]


class _TelemetryModel(Protocol):
    def value(self, key: str) -> object: ...


KNOCK_RETARD_THRESHOLD_DEG = 1e-4


class _VqKnockEventRule(EventRule):
    """Detect knock-retard engagement and release transitions."""

    rule_id = "nulz.vq.knock"
    event_kinds = ("Knock",)

    def __init__(self) -> None:
        self._active: bool | None = None

    def reset(self) -> None:
        self._active = None

    def observe(self, time_s: float, model: _TelemetryModel) -> tuple[EventRecord, ...]:
        knock_count = model.value("knock_count_latched")
        knock_timing = model.value("knock_timing_state")
        has_signal = (
            isinstance(knock_count, (int, float))
            and not isinstance(knock_count, bool)
            and math.isfinite(knock_count)
        ) or (
            isinstance(knock_timing, (int, float))
            and not isinstance(knock_timing, bool)
            and math.isfinite(knock_timing)
        )
        if not has_signal:
            return ()
        active = (
            isinstance(knock_count, (int, float))
            and not isinstance(knock_count, bool)
            and math.isfinite(knock_count)
            and knock_count > 0
        ) or (
            isinstance(knock_timing, (int, float))
            and not isinstance(knock_timing, bool)
            and math.isfinite(knock_timing)
            and knock_timing < -KNOCK_RETARD_THRESHOLD_DEG
        )
        if self._active is None:
            self._active = active
            return ()
        if active != self._active:
            self._active = active
            return (
                EventRecord(
                    time=time_s,
                    kind="Knock",
                    label="Knock retard begins" if active else "Knock retard ends",
                    source="auto",
                ),
            )
        return ()


class _VqSelectedMapEventRule(EventRule):
    """Detect ASCD map-switching slot changes."""

    rule_id = "nulz.vq.selected_map"
    event_kinds = ("MAP",)

    def __init__(self) -> None:
        self._selected_map: int | None = None

    def reset(self) -> None:
        self._selected_map = None

    def observe(self, time_s: float, model: _TelemetryModel) -> tuple[EventRecord, ...]:
        selected_map = getattr(model, "selected_map", None)
        if not isinstance(selected_map, int) or isinstance(selected_map, bool):
            val = model.value("selected_map")
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                selected_map = int(val)
            else:
                return ()
        if self._selected_map is None:
            self._selected_map = selected_map
            return ()
        if selected_map != self._selected_map:
            previous = self._selected_map
            self._selected_map = selected_map
            return (
                EventRecord(
                    time=time_s,
                    kind="MAP",
                    label=f"MAP {previous} to MAP {selected_map}",
                    source="auto",
                ),
            )
        return ()


class _VqLaunchControlEventRule(EventRule):
    """Detect Rolling Launch phase transitions."""

    rule_id = "nulz.vq.launch_control"
    event_kinds = ("Launch Control",)

    def __init__(self) -> None:
        self._phase: str | None = None

    def reset(self) -> None:
        self._phase = None

    def observe(self, time_s: float, model: _TelemetryModel) -> tuple[EventRecord, ...]:
        phase = model.value("rolling_launch_phase")
        if not isinstance(phase, str) or not phase:
            return ()
        normalized = phase.strip().upper()
        if self._phase is None:
            self._phase = normalized
            return ()
        if normalized != self._phase:
            self._phase = normalized
            return (
                EventRecord(
                    time=time_s,
                    kind="Launch Control",
                    label=f"Launch Control {normalized.lower()}",
                    source="auto",
                ),
            )
        return ()


class VqEventRuleProvider(EventRuleProvider):
    """VQ HR auto-event detector rules (Knock, MAP switch, Launch Control)."""

    provider_id = "nulz.vq.events"
    display_name = "VQ HR Auto-Event Rules"
    event_kinds = ("Knock", "MAP", "Launch Control")

    def create_rules(self) -> tuple[EventRule, ...]:
        return (
            _VqKnockEventRule(),
            _VqSelectedMapEventRule(),
            _VqLaunchControlEventRule(),
        )


__all__ = [
    "KNOCK_RETARD_THRESHOLD_DEG",
    "VqEventRuleProvider",
]
