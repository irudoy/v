"""Schema-derived logparam channel bindings for ROM definition projections.

Maps logger parameter IDs (such as ``X_VQ_Engine_Speed`` and
``X_VQ_Engine_Load``) to their dashboard engineering keys and underlying
custom-telemetry field names without depending on any external UDP feed.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from tools.logs import can_telemetry


@dataclass(frozen=True)
class LogParamChannel:
    """One logparam binding linking a logger ID to a dashboard metric and telemetry field."""

    logger_id: str
    source: str
    field: str | None = None


STOCK_LOGPARAM_CHANNELS: tuple[LogParamChannel, ...] = (
    LogParamChannel("X_VQ_Engine_Speed", "stock_rpm", None),
    LogParamChannel("X_VQ_Coolant_Temperature", "coolant_551_c", None),
    LogParamChannel("X_VQ_Accelerator_Pedal", "app_180_pct", None),
)


def logparam_channels(schema=None) -> tuple[LogParamChannel, ...]:
    """Return stock CAN bus and telemetry-schema logparam bindings in profile order."""
    if schema is None:
        schema = can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA)
    bound: list[LogParamChannel] = []
    for field in can_telemetry.schema_fields(schema):
        feed = field.get("dashboard", {}).get("feed")
        if feed is None:
            continue
        logger_id = "X_" + str(feed["name"]).replace(" ", "_")
        bound.append(
            LogParamChannel(
                logger_id=logger_id,
                source=can_telemetry.engineering_key(field["name"]),
                field=field["name"],
            )
        )
    return STOCK_LOGPARAM_CHANNELS + tuple(bound)


@lru_cache(maxsize=None)
def default_logparam_channels() -> tuple[LogParamChannel, ...]:
    """Return the logparam bindings of the bundled v3 telemetry schema."""
    return logparam_channels(can_telemetry.load_schema(can_telemetry.DEFAULT_SCHEMA))


def published_fields(channels=None) -> dict[str, str]:
    """Return telemetry field names keyed by logger ID (excluding stock CAN channels)."""
    channels = default_logparam_channels() if channels is None else channels
    return {
        channel.logger_id: channel.field
        for channel in channels
        if channel.field is not None
    }
