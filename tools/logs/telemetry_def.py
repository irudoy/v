"""Shared declarative TelemetryDef v1 loader for offline tools/logs consumers.

Loads ``defs/telemetry/vq-telemetry-def.json`` and decodes stock Nissan CAN
frames through ``nulz_telemetry``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import threading
from typing import Any

from nulz_telemetry import TelemetryDef, TelemetryFrameDecoder, load_telemetry_def

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TELEMETRY_DEF = ROOT / "defs" / "telemetry" / "vq-telemetry-def.json"

# Canonical stock-bus fields historically recorded as attributes by
# telemetry_model.py and telemetry_recording.py (excludes primary context keys
# rpm, stock_rpm, vehicle_speed_kmh, gear, tcm_gear, ascd_button, dashboard_state
# which telemetry_model manages with dedicated raw/enum accessors).
_PRIMARY_CONTEXT_KEYS = frozenset(
    {
        "rpm",
        "stock_rpm",
        "vehicle_speed_kmh",
        "coolant",
        "gear",
        "gear_raw",
        "tcm_gear",
        "ascd_button",
        "ascd_button_raw",
        "dashboard_state",
        "dashboard_state_raw",
        "tcm_shift_flag",
        "tcm_shift_raw",
    }
)


@dataclass(frozen=True)
class StockField:
    """Offline MLG recording descriptor for one stock-bus channel."""

    key: str
    label: str
    unit: str
    digits: int = 0
    category: str = "Vehicle bus"


@lru_cache(maxsize=4)
def load_vq_telemetry_def(path: Path = DEFAULT_TELEMETRY_DEF) -> TelemetryDef:
    return load_telemetry_def(path)


def _build_stock_fields(tdef: TelemetryDef) -> tuple[StockField, ...]:
    out: list[StockField] = []
    seen: set[str] = set()
    for frame in tdef.frames:
        if frame.group != "stock_bus":
            continue
        for sig in frame.signals:
            if sig.key in _PRIMARY_CONTEXT_KEYS or sig.key in seen:
                continue
            seen.add(sig.key)
            ch = sig.channel
            out.append(
                StockField(
                    key=sig.key,
                    label=ch.label,
                    unit=ch.unit,
                    digits=ch.digits,
                    category=ch.group,
                )
            )
    # Include stock-derived TCM channels (tcm_speed_ratio, tcm_shift_code).
    for drv in tdef.derived:
        if drv.key in ("tcm_speed_ratio", "tcm_shift_code") and drv.key not in seen:
            seen.add(drv.key)
            ch = drv.channel
            out.append(
                StockField(
                    key=drv.key,
                    label=ch.label,
                    unit=ch.unit,
                    digits=ch.digits,
                    category=ch.group,
                )
            )
    return tuple(out)


def _build_stock_ids(tdef: TelemetryDef) -> tuple[int, ...]:
    ids: list[int] = []
    for frame in tdef.frames:
        if frame.group == "stock_bus" and frame.can_id is not None:
            if frame.can_id not in ids:
                ids.append(frame.can_id)
    return tuple(ids)


_DEFAULT_DEF = load_vq_telemetry_def()
STOCK_FIELDS: tuple[StockField, ...] = _build_stock_fields(_DEFAULT_DEF)
STOCK_IDS: tuple[int, ...] = _build_stock_ids(_DEFAULT_DEF)
_STOCK_DECODER_TEMPLATE = TelemetryFrameDecoder(
    TelemetryDef(
        schema=_DEFAULT_DEF.schema,
        def_id="vq.stock_bus",
        display_name="VQ Stock Bus",
        frames=tuple(f for f in _DEFAULT_DEF.frames if f.group == "stock_bus"),
        derived=tuple(
            d for d in _DEFAULT_DEF.derived if d.key in ("tcm_speed_ratio", "tcm_shift_code")
        ),
    )
)


_STOCK_DECODER_LOCK = threading.Lock()


def decode_stock_frame(can_id: int, data: bytes) -> dict[str, Any]:
    """Decode one stock Nissan CAN frame via the shared declarative TelemetryDef."""
    with _STOCK_DECODER_LOCK:
        _STOCK_DECODER_TEMPLATE.reset()
        decoded = _STOCK_DECODER_TEMPLATE.decode_frame(can_id, data)
        out = dict(decoded) if decoded else {}
        if can_id == 0x176 and len(data) >= 4:
            out.setdefault("tcm_speed_ratio", None)
        elif can_id == 0x174 and len(data) >= 4:
            out.setdefault("tcm_status", None)
        return out


__all__ = [
    "DEFAULT_TELEMETRY_DEF",
    "STOCK_FIELDS",
    "STOCK_IDS",
    "StockField",
    "decode_stock_frame",
    "load_vq_telemetry_def",
]
