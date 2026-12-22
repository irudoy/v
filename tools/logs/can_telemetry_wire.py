"""Wire-schema loading, Dynamic Watch sidecars, and tick-continuity helpers."""

from __future__ import annotations

import enum
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.logs import can_telemetry_schema

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHEMA = ROOT / "patches" / "can_telemetry" / "can-telemetry-schema.json"
DEFAULT_WATCH_CATALOG = ROOT / "patches" / "can_telemetry" / "can-telemetry-watch-catalog.json"
TICK_SECONDS = 0.01024
RESTART_GAP_SECONDS = 0.5
PRODUCER_RUN_TICK_MAX = 0x10
QUEUE_TOLERANCE_SECONDS = 1.0
STREAM_GAP_SECONDS = 0.1
STREAM_FLOOR_SECONDS = 1.0
DASHBOARD_KEYS = frozenset(
    {
        "label",
        "digits",
        "unit",
        "hexadecimal",
        "group",
        "description",
    }
)
DISPLAY_UNITS = {"percent": "%", "ratio": "", "count": "cnt"}


class TickStep(enum.Enum):
    """The relation of one tick's seq8 to the previous accepted tick."""

    FORWARD = "forward"
    RESTART = "restart"
    STALE = "stale"


def tick_step(
    previous_seq8: int,
    seq8: int,
    elapsed: float | None = None,
    *,
    modulus: int = 256,
) -> TickStep:
    """Classify ``seq8`` (0..modulus-1) against the previous accepted tick.

    ``elapsed`` is the receive time in seconds since that tick, or None when
    the input carries no receive times.
    """
    mask = modulus - 1
    half = modulus >> 1
    restart_window = PRODUCER_RUN_TICK_MAX if modulus <= 256 else 0x100
    delta = (seq8 - previous_seq8) & mask
    valid_elapsed = (
        elapsed if elapsed is not None and math.isfinite(elapsed) and elapsed >= 0 else None
    )
    if delta == 0:
        return (
            TickStep.RESTART
            if valid_elapsed is not None and valid_elapsed > RESTART_GAP_SECONDS
            else TickStep.STALE
        )
    if delta >= half:
        if (
            valid_elapsed is not None and valid_elapsed > RESTART_GAP_SECONDS
        ) or seq8 <= restart_window:
            return TickStep.RESTART
        return TickStep.STALE
    if (
        valid_elapsed is not None
        and delta > (valid_elapsed + QUEUE_TOLERANCE_SECONDS) / TICK_SECONDS + 1
    ):
        return TickStep.RESTART
    return TickStep.FORWARD


def receive_gap(previous_time: float | None, time: float | None) -> float | None:
    """The receive time between two snapshots, or None without both times."""
    if previous_time is None or time is None:
        return None
    try:
        gap = float(time) - float(previous_time)
    except (TypeError, ValueError):
        return None
    return gap if math.isfinite(gap) else None


def stream_pauses(
    ticks: Sequence[int],
    times: Sequence[float],
    tick_seconds: float,
) -> list[float]:
    """Return the recorded pause time that precedes each snapshot."""
    count = len(times)
    lag = [time - tick * tick_seconds for tick, time in zip(ticks, times, strict=True)]
    candidates = [
        index for index in range(1, count) if times[index] - times[index - 1] > STREAM_GAP_SECONDS
    ]
    pauses = [0.0] * count
    stream_start = 0
    for position, start in enumerate(candidates):
        end = candidates[position + 1] if position + 1 < len(candidates) else count
        first = start - 1
        while (
            first > stream_start
            and (ticks[start - 1] - ticks[first - 1]) * tick_seconds <= STREAM_FLOOR_SECONDS
        ):
            first -= 1
        span = times[start] - times[start - 1] + STREAM_FLOOR_SECONDS
        last = start + 1
        while last < end and (ticks[last] - ticks[start]) * tick_seconds <= span:
            last += 1
        rise = min(lag[start:last]) - min(lag[first:start])
        if rise > STREAM_GAP_SECONDS:
            pauses[start] = rise
            stream_start = start
    return pauses


class DecodeError(ValueError):
    """Raised when a telemetry schema or frame is invalid."""


@dataclass(frozen=True)
class WatchSession:
    """Host-side manifest of an active Dynamic Watch configuration."""

    generation: int
    divider: int
    groups: tuple[tuple[can_telemetry_schema.WatchSlotSpec, ...], ...]

    @property
    def slots(self) -> tuple[can_telemetry_schema.WatchSlotSpec, ...]:
        return tuple(slot for group in self.groups for slot in group)

    def decode_frame(self, payload: bytes) -> tuple[int, int, dict[str, int]] | None:
        """Decode one 0x6F9 Dynamic Watch frame if its generation matches."""
        if len(payload) != 8:
            return None
        header = payload[0]
        gen = header & 0x3F
        sub_group = (header >> 6) & 0x03
        if gen != self.generation or sub_group >= len(self.groups):
            return None
        group = self.groups[sub_group]
        offset = 1
        values: dict[str, int] = {}
        for slot in group:
            end = offset + slot.width
            if end > 8:
                return None
            values[slot.name] = int.from_bytes(payload[offset:end], "big", signed=slot.signed)
            offset = end
        if any(payload[offset:8]):
            return None
        return gen, sub_group, values

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation": self.generation,
            "divider": self.divider,
            "groups": [
                [
                    {
                        "name": slot.name,
                        "address": f"0x{slot.address:08X}",
                        "width": slot.width,
                        "signed": slot.signed,
                        "scale": slot.scale,
                        "label": slot.label or slot.name,
                        "unit": slot.unit,
                        "digits": slot.digits,
                        "group": slot.group,
                        "description": slot.description,
                    }
                    for slot in group
                ]
                for group in self.groups
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WatchSession:
        groups = tuple(
            tuple(
                can_telemetry_schema.WatchSlotSpec(
                    name=row["name"],
                    address=int(row["address"], 0)
                    if isinstance(row["address"], str)
                    else int(row["address"]),
                    width=int(row["width"]),
                    signed=bool(row["signed"]),
                    scale=str(row.get("scale", "raw count")),
                    label=str(row.get("label", row["name"])),
                    unit=str(row.get("unit", "")),
                    digits=int(row.get("digits", 0)),
                    group=str(row.get("group", "Watch")),
                    description=str(row.get("description", "")),
                )
                for row in group
            )
            for group in data["groups"]
        )
        return cls(
            generation=int(data["generation"]),
            divider=int(data.get("divider", 1)),
            groups=groups,
        )


def watch_sidecar_path(path: Path) -> Path:
    """Return the companion ``.watch.json`` path for a TRC or MLG capture."""
    path = Path(path)
    return path.with_name(path.name + ".watch.json")


def save_watch_sidecar(path: Path, session: WatchSession) -> Path:
    """Persist ``session`` beside ``path`` and return the written sidecar path."""
    sidecar = watch_sidecar_path(path)
    sidecar.write_text(json.dumps(session.to_dict(), indent=2) + "\n", encoding="utf-8")
    return sidecar


def load_watch_sidecar(path: Path) -> WatchSession | None:
    """Load a companion ``.watch.json`` sidecar for ``path`` when present."""
    path = Path(path)
    for candidate in (watch_sidecar_path(path), path.with_suffix(".watch.json")):
        if candidate.is_file():
            return WatchSession.from_dict(json.loads(candidate.read_text(encoding="utf-8")))
    return None


@dataclass(frozen=True)
class Snapshot:
    seq8: int
    phase: int
    run: int
    unwrapped_tick: int
    fields: dict[str, int]
    schema_verified: bool
    timestamp: float | None
    watch_fields: dict[str, int]
    watch_generation: int | None = None
    watch_sub_group: int | None = None


_SCHEMA_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_CATALOG_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def load_schema(path: Path | str = DEFAULT_SCHEMA) -> dict[str, Any]:
    """Load and validate a v3 wire schema document."""
    path = Path(path)
    try:
        resolved = path.resolve()
        st = resolved.stat()
    except OSError as error:
        raise DecodeError(f"cannot load telemetry schema {path}: {error}") from error
    cache_key = (str(resolved), st.st_mtime_ns, st.st_size)
    cached = _SCHEMA_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DecodeError(f"cannot load telemetry schema {path}: {error}") from error
    parsed = parse_schema(raw)
    if len(_SCHEMA_CACHE) >= 32:
        _SCHEMA_CACHE.clear()
    _SCHEMA_CACHE[cache_key] = parsed
    return parsed


def load_watch_catalog(path: Path | str = DEFAULT_WATCH_CATALOG) -> dict[str, Any]:
    """Load the generated Dynamic Watch RAM parameter catalog."""
    path = Path(path)
    try:
        resolved = path.resolve()
        st = resolved.stat()
    except OSError as error:
        raise DecodeError(f"cannot load watch catalog {path}: {error}") from error
    cache_key = (str(resolved), st.st_mtime_ns, st.st_size)
    cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DecodeError(f"cannot load watch catalog {path}: {error}") from error
    if (
        not isinstance(raw, dict)
        or raw.get("schema_version") != can_telemetry_schema.SCHEMA_VERSION
        or raw.get("protocol_version") != can_telemetry_schema.PROTOCOL_VERSION
        or not isinstance(raw.get("parameters"), list)
    ):
        raise DecodeError(f"invalid watch catalog contract in {path}")
    if len(_CATALOG_CACHE) >= 16:
        _CATALOG_CACHE.clear()
    _CATALOG_CACHE[cache_key] = raw
    return raw


def _validate_schema_root(
    raw: object,
) -> tuple[dict[str, Any], int, list[Any], list[Any], dict[str, Any]]:
    if not isinstance(raw, dict):
        raise DecodeError("telemetry schema root must be an object")
    protocol_version = raw.get("protocol_version")
    frame = raw.get("frame")
    frames = raw.get("frames")
    fields = raw.get("fields")
    watch = raw.get("watch")
    raw_crc = raw.get("schema_crc16")
    if not isinstance(raw_crc, str):
        raise DecodeError("telemetry schema has an invalid schema_crc16")
    try:
        crc16 = int(raw_crc, 0)
    except ValueError as error:
        raise DecodeError("telemetry schema has an invalid schema_crc16") from error
    if (
        raw.get("schema_version") != can_telemetry_schema.SCHEMA_VERSION
        or protocol_version != can_telemetry_schema.PROTOCOL_VERSION
        or raw.get("byte_order") != "big"
        or not 0 <= crc16 <= 0xFFFF
        or not isinstance(frame, dict)
        or frame.get("format") != "standard_11_bit_classical_can"
        or frame.get("dlc") != 8
        or not isinstance(frames, list)
        or not frames
        or not isinstance(fields, list)
        or not fields
        or not isinstance(watch, dict)
    ):
        raise DecodeError("telemetry v3 schema transport contract differs")
    return raw, crc16, frames, fields, watch


def _parse_frames(frames: list[Any]) -> dict[int, dict[str, Any]]:
    frame_by_index: dict[int, dict[str, Any]] = {}
    for index, row in enumerate(frames):
        ctx = f"frames[{index}]"
        if (
            not isinstance(row, dict)
            or set(row) != {"frame", "name", "rate_div", "phase"}
            or type(row["frame"]) is not int
            or not 0 <= row["frame"] < len(frames)
            or not _text(row["name"])
            or row["rate_div"] not in (1, 2, 4, 8)
            or type(row["phase"]) is not int
            or not 0 <= row["phase"] < row["rate_div"]
        ):
            raise DecodeError(f"{ctx} has an invalid frame schedule")
        if row["frame"] in frame_by_index:
            raise DecodeError(f"{ctx} duplicates frame index {row['frame']}")
        frame_by_index[row["frame"]] = row
    if set(frame_by_index) != set(range(len(frames))):
        raise DecodeError("frames must be numbered contiguously from 0")
    return frame_by_index


def _parse_fields(
    fields: list[Any],
    frame_by_index: dict[int, dict[str, Any]],
) -> tuple[dict[int, list[dict[str, Any]]], dict[tuple[int, int], str], set[str]]:
    occupied: dict[tuple[int, int], str] = {}
    field_names: set[str] = set()
    by_frame: dict[int, list[dict[str, Any]]] = {idx: [] for idx in frame_by_index}
    for index, field in enumerate(fields):
        ctx = f"fields[{index}]"
        _validate_schema_field(field, ctx)
        frame_idx = field.get("frame")
        offset = field.get("offset")
        width = field["width"]
        if (
            type(frame_idx) is not int
            or frame_idx not in frame_by_index
            or type(offset) is not int
            or not 0 <= offset <= 7
            or offset + width > 8
        ):
            raise DecodeError(f"{ctx} has invalid frame placement")
        if field["name"] in field_names:
            raise DecodeError(f"duplicate field name {field['name']!r}")
        field_names.add(field["name"])
        for byte_offset in range(offset, offset + width):
            key = (frame_idx, byte_offset)
            if key in occupied:
                raise DecodeError(f"{ctx} overlaps {occupied[key]}")
            occupied[key] = field["name"]
        by_frame[frame_idx].append(field)

    for frame_idx in frame_by_index:
        missing = [offset for offset in range(8) if (frame_idx, offset) not in occupied]
        if missing:
            raise DecodeError(f"frame {frame_idx} lacks bytes {missing}")
    return by_frame, occupied, field_names


def _build_phase_frames(frame_by_index: dict[int, dict[str, Any]]) -> dict[int, tuple[int, ...]]:
    return {
        phase: tuple(
            idx
            for idx in sorted(frame_by_index)
            if phase % frame_by_index[idx]["rate_div"] == frame_by_index[idx]["phase"]
        )
        for phase in range(8)
    }


def parse_schema(raw: object) -> dict[str, Any]:
    """Validate a CAN Telemetry v3 schema document and attach derived lookup tables."""
    raw_dict, crc16, frames, fields, watch = _validate_schema_root(raw)
    frame_by_index = _parse_frames(frames)
    by_frame, occupied, field_names = _parse_fields(fields, frame_by_index)

    if "seq8" not in field_names or occupied.get((0, 0)) != "seq8":
        raise DecodeError("frame 0 byte 0 must carry seq8")
    health_frame = next((row["frame"] for row in frames if row["name"] == "health"), None)
    if health_frame is None:
        raise DecodeError("schema must define a health frame")
    health_names = {field["name"] for field in by_frame[health_frame]}
    if not {"protocol_version", "schema_crc16"} <= health_names:
        raise DecodeError("health frame lacks protocol_version or schema_crc16")

    if can_telemetry_schema.schema_crc16(raw_dict) != crc16:
        raise DecodeError("schema_crc16 does not match the canonical wire layout")
    _validate_presentation(fields, "schema")

    document = dict(raw_dict)
    document["_crc16"] = crc16
    document["_health_frame"] = health_frame
    document["_frame_by_index"] = frame_by_index
    document["_fields_by_frame"] = {
        idx: tuple(sorted(rows, key=lambda f: f["offset"])) for idx, rows in by_frame.items()
    }
    document["_phase_frames"] = _build_phase_frames(frame_by_index)
    document["_watch_offset"] = int(
        watch.get("frame_offset", can_telemetry_schema.WATCH_FRAME_OFFSET)
    )
    return document


def _validate_schema_field(field: object, context: str) -> None:
    if not isinstance(field, dict):
        raise DecodeError(f"{context} must be an object")
    name = field.get("name")
    width = field.get("width")
    signed = field.get("signed")
    scale = field.get("scale")
    if (
        not isinstance(name, str)
        or not name
        or type(width) is not int
        or not 1 <= width <= 4
        or type(signed) is not bool
        or not isinstance(scale, str)
        or not scale
    ):
        raise DecodeError(f"{context} has an invalid field contract")
    try:
        terms = can_telemetry_schema.scale_terms(scale)
    except ValueError as error:
        raise DecodeError(f"{context}: {error}") from error
    stated = {
        key: field[key]
        for key in ("conversion", "candidate", "unit", "values", "bits", "field")
        if key in field
    }
    if stated != terms:
        raise DecodeError(
            f"{context} differs from the conversion, unit, values, or bits of its scale"
        )
    dashboard = field.get("dashboard")
    if dashboard is not None:
        _validate_dashboard(dashboard, terms, f"{context}.dashboard")


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _number(value: object) -> bool:
    return type(value) in (int, float)


def _validate_dashboard(dashboard: object, terms: Mapping[str, Any], context: str) -> None:
    if not isinstance(dashboard, dict) or not set(dashboard) <= DASHBOARD_KEYS:
        raise DecodeError(f"{context} must be an object of presentation keys")
    optional_text = ("unit", "description")
    if (
        not _text(dashboard.get("label"))
        or not _text(dashboard.get("group"))
        or type(dashboard.get("digits")) is not int
        or not 0 <= dashboard["digits"] <= 9
        or any(key in dashboard and not _text(dashboard[key]) for key in optional_text)
        or type(dashboard.get("hexadecimal", False)) is not bool
    ):
        raise DecodeError(f"{context} has an invalid presentation")
    if ("unit" in terms or "unit" in terms.get("field", {})) and "unit" in dashboard:
        raise DecodeError(f"{context} states a unit that the scale states")


def _validate_presentation(fields: Sequence[Mapping[str, Any]], context: str) -> None:
    seen: set[str] = set()
    for field in fields:
        dashboard = field.get("dashboard")
        if dashboard is None:
            continue
        label = dashboard["label"]
        if label in seen:
            raise DecodeError(f"{context} repeats the presentation label {label!r}")
        seen.add(label)


def _decode_value(payload: bytes | bytearray | memoryview, field: Mapping[str, Any]) -> int:
    start = field["offset"]
    end = start + field["width"]
    if start < 0 or end > len(payload):
        raise DecodeError(f"field {field['name']} lies outside its frame")
    return int.from_bytes(payload[start:end], "big", signed=field["signed"])
