"""ROM-neutral CAN Telemetry v3 wire-schema identity, control frames, and scales."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

PROTOCOL_VERSION = 3
SCHEMA_VERSION = 3
MAX_BASE_CAN_ID = 0x6F0
CONTROL_CAN_ID_OFFSET = 0x0F
CONTROL_CAN_ID_EXPRESSION = "base_can_id + 0x0F"
WATCH_FRAME_OFFSET = 9
WATCH_MAX_GROUPS = 4
WATCH_MAX_BYTES_PER_GROUP = 7
WATCH_MAX_SLOTS_PER_GROUP = 7
WATCH_ALLOWED_DIVIDERS = (1, 2, 4, 8)
WATCH_DIVIDER_TO_POW2 = {1: 0, 2: 1, 4: 2, 8: 3}
WATCH_ALLOWED_WIDTHS = (1, 2, 4)
WATCH_MAX_GENERATION = 63

OPCODE_START = 0x01
OPCODE_STOP = 0x02
OPCODE_AUTOSTART = 0x03
OPCODE_WATCH_CLEAR = 0x10
OPCODE_WATCH_SLOT = 0x11
OPCODE_WATCH_COMMIT = 0x12

CMD_ERR_NAMES = {
    0: "OK",
    1: "CRC",
    2: "OPCODE",
    3: "ARG",
    4: "SLOT",
    5: "COMMIT",
}

SCALE_TERM = re.compile(r"raw|\d+(?:\.\d+)?|[-+*/]")
RAW_WORD = re.compile(r"\braw\b")
CANDIDATE = "candidate "
NAMED_SCALES = (
    ("enumeration: ", "values", "value"),
    ("bits: ", "bits", "bit"),
)
NAMED_ENTRY = re.compile(r"(\d+) ([A-Z][A-Z0-9_]*)")
PACKED_SCALE = re.compile(r"field (\d+) through (\d+) ([^;]+); (bits: .+)")
PACKED_BITS = 32


def crc16_ccitt_false(data: bytes | bytearray | memoryview) -> int:
    value = 0xFFFF
    for byte in bytes(data):
        value ^= byte << 8
        for _ in range(8):
            value = ((value << 1) ^ 0x1021) & 0xFFFF if value & 0x8000 else (value << 1) & 0xFFFF
    return value


def canonical_schema(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the wire-layout identity document covered by ``schema_crc16``.

    Covers protocol_version, every core frame schedule entry (frame index,
    rate_div, phase), and every core field placement (frame, offset, width,
    signed). Field names, scales, and dashboard presentation stay outside.
    """
    frames = sorted(
        (
            {
                "frame": row["frame"],
                "rate_div": row["rate_div"],
                "phase": row["phase"],
            }
            for row in document["frames"]
        ),
        key=lambda row: row["frame"],
    )
    fields = sorted(
        (
            {
                "frame": field["frame"],
                "offset": field["offset"],
                "width": field["width"],
                "signed": field["signed"],
            }
            for field in document["fields"]
        ),
        key=lambda row: (row["frame"], row["offset"]),
    )
    return {
        "protocol_version": document["protocol_version"],
        "frames": frames,
        "fields": fields,
    }


def schema_crc16(document: Mapping[str, Any]) -> int:
    canonical = canonical_schema(document)
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return crc16_ccitt_false(encoded)


def build_control_payload(opcode: int, *args: int) -> bytes:
    """Encode one 8-byte unified v3 control frame with CRC-16/CCITT-FALSE."""
    if len(args) > 5:
        raise TypeError(f"build_control_payload accepts at most 5 argument bytes, got {len(args)}")
    padded = (*args, *(0,) * (5 - len(args)))
    body = bytes((opcode, *padded))
    return body + crc16_ccitt_false(body).to_bytes(2, "big")


def verify_control_payload(payload: bytes | bytearray | memoryview) -> bool:
    raw = bytes(payload)
    if len(raw) != 8:
        return False
    return crc16_ccitt_false(raw[:6]) == int.from_bytes(raw[6:], "big")


STATIC_CONTROL_PAYLOADS = {
    "start": build_control_payload(OPCODE_START),
    "stop": build_control_payload(OPCODE_STOP),
    "autostart_off": build_control_payload(OPCODE_AUTOSTART, 0),
    "autostart_on": build_control_payload(OPCODE_AUTOSTART, 1),
    "watch_clear": build_control_payload(OPCODE_WATCH_CLEAR),
}


def control_frame(
    document: Mapping[str, Any],
    base_can_id: int,
    command: str,
) -> tuple[int, bytes]:
    """Return ``(control_can_id, payload)`` for one named static v3 control command."""
    if type(base_can_id) is not int or not 1 <= base_can_id <= MAX_BASE_CAN_ID:
        raise ValueError(f"base CAN ID must be in 0x001..0x{MAX_BASE_CAN_ID:03X}")
    control = document.get("control") if isinstance(document, dict) else None
    if control is None or not isinstance(control, dict):
        raise ValueError("telemetry schema has no control contract")
    raw_maximum = control.get("maximum_base_can_id")
    if raw_maximum is None or not isinstance(raw_maximum, str):
        raise ValueError("telemetry control maximum base CAN ID is invalid")
    try:
        maximum = int(raw_maximum, 0)
    except ValueError as error:
        raise ValueError("telemetry control maximum base CAN ID is invalid") from error
    commands = control.get("commands")
    if (
        control.get("format") != "standard_11_bit_classical_can"
        or control.get("dlc") != 8
        or control.get("can_id") != CONTROL_CAN_ID_EXPRESSION
        or not 1 <= maximum <= MAX_BASE_CAN_ID
        or not isinstance(commands, dict)
    ):
        raise ValueError("telemetry control transport contract differs")
    if base_can_id > maximum:
        raise ValueError(f"base CAN ID must be in 0x001..0x{maximum:03X} for control")
    encoded = commands.get(command)
    if encoded is None or not isinstance(encoded, str):
        raise ValueError(f"telemetry control command {command!r} is undefined")
    try:
        payload = bytes.fromhex(encoded)
    except ValueError as error:
        raise ValueError(f"telemetry control command {command!r} is not hexadecimal") from error
    if not verify_control_payload(payload):
        raise ValueError(f"telemetry control command {command!r} has an invalid payload")
    return base_can_id + CONTROL_CAN_ID_OFFSET, payload


@dataclass(frozen=True)
class WatchSlotSpec:
    """One RAM parameter packed into a Dynamic Watch sub-group."""

    name: str
    address: int
    width: int
    signed: bool
    scale: str = "raw count"
    label: str = ""
    unit: str = ""
    digits: int = 0
    group: str = "Watch"
    description: str = ""


def _validate_watch_slot(slot: WatchSlotSpec) -> None:
    if slot.width not in WATCH_ALLOWED_WIDTHS:
        raise ValueError(f"{slot.name}: invalid watch slot width {slot.width}")
    if slot.address % slot.width:
        raise ValueError(
            f"{slot.name}: address 0x{slot.address:08X} is not aligned to {slot.width}"
        )
    if not 0xFF000000 <= slot.address <= 0xFFFFFFFF:
        raise ValueError(f"{slot.name}: address 0x{slot.address:08X} is outside 0xFFxxxxxx")


def _place_watch_slot(
    slot: WatchSlotSpec,
    groups: list[list[WatchSlotSpec]],
    used: list[int],
) -> None:
    for index, current in enumerate(groups):
        if (
            used[index] + slot.width <= WATCH_MAX_BYTES_PER_GROUP
            and len(current) < WATCH_MAX_SLOTS_PER_GROUP
        ):
            current.append(slot)
            used[index] += slot.width
            return
    if len(groups) >= WATCH_MAX_GROUPS:
        raise ValueError("selected watch slots exceed 4 sub-groups x 7 bytes (28 bytes max)")
    groups.append([slot])
    used.append(slot.width)


def pack_watch_slots(slots: Iterable[WatchSlotSpec]) -> tuple[tuple[WatchSlotSpec, ...], ...]:
    """Pack up to 28 bytes of ``WatchSlotSpec`` items into 1..4 groups of <= 7 bytes.

    Uses first-fit decreasing by width to minimize the number of sub-groups
    (maximizing per-parameter refresh rate) while keeping deterministic order.
    """
    items = tuple(slots)
    if not items:
        raise ValueError("at least one watch slot is required")
    seen: set[str] = set()
    for slot in items:
        _validate_watch_slot(slot)
        if slot.name in seen:
            raise ValueError(f"duplicate watch slot name {slot.name!r}")
        seen.add(slot.name)

    ordered = sorted(items, key=lambda item: (-item.width, item.name))
    groups: list[list[WatchSlotSpec]] = []
    used: list[int] = []
    for slot in ordered:
        _place_watch_slot(slot, groups, used)
    return tuple(tuple(group) for group in groups)


def _encode_watch_group(
    generation: int,
    grp_idx: int,
    group: Sequence[WatchSlotSpec],
) -> list[tuple[str, bytes]]:
    if not 1 <= len(group) <= WATCH_MAX_SLOTS_PER_GROUP:
        raise ValueError(f"watch group {grp_idx} must contain 1..{WATCH_MAX_SLOTS_PER_GROUP} slots")
    frames: list[tuple[str, bytes]] = []
    total_bytes = 0
    for slot_idx, slot in enumerate(group):
        _validate_watch_slot(slot)
        total_bytes += slot.width
        desc = (grp_idx << 6) | (slot_idx << 3) | slot.width
        addr24 = slot.address & 0xFFFFFF
        payload = build_control_payload(
            OPCODE_WATCH_SLOT,
            generation,
            desc,
            (addr24 >> 16) & 0xFF,
            (addr24 >> 8) & 0xFF,
            addr24 & 0xFF,
        )
        frames.append(("watch_slot", payload))
    if total_bytes > WATCH_MAX_BYTES_PER_GROUP:
        raise ValueError(
            f"watch group {grp_idx} uses {total_bytes} bytes, max {WATCH_MAX_BYTES_PER_GROUP}"
        )
    return frames


def watch_commands(
    base_can_id: int,
    generation: int,
    groups: Sequence[Sequence[WatchSlotSpec]],
    divider: int = 1,
) -> tuple[int, tuple[tuple[str, bytes], ...]]:
    """Encode ``WATCH_SLOT`` + ``WATCH_COMMIT`` control frames for a watch layout.

    Returns ``(control_can_id, tuple_of_(command_name, payload_bytes))``.
    """
    if type(base_can_id) is not int or not 1 <= base_can_id <= MAX_BASE_CAN_ID:
        raise ValueError(f"base CAN ID must be in 0x001..0x{MAX_BASE_CAN_ID:03X}")
    if type(generation) is not int or not 1 <= generation <= WATCH_MAX_GENERATION:
        raise ValueError(f"watch generation must be in 1..{WATCH_MAX_GENERATION}")
    if divider not in WATCH_DIVIDER_TO_POW2:
        raise ValueError(f"watch divider must be one of {WATCH_ALLOWED_DIVIDERS}")
    normalized_groups = tuple(tuple(group) for group in groups)
    if not 1 <= len(normalized_groups) <= WATCH_MAX_GROUPS:
        raise ValueError(f"watch groups count must be in 1..{WATCH_MAX_GROUPS}")

    frames: list[tuple[str, bytes]] = []
    counts = [0, 0, 0, 0]
    for grp_idx, group in enumerate(normalized_groups):
        frames.extend(_encode_watch_group(generation, grp_idx, group))
        counts[grp_idx] = len(group)

    div_pow2 = WATCH_DIVIDER_TO_POW2[divider]
    rate_grp = (div_pow2 << 4) | len(normalized_groups)
    n0_n1 = (counts[0] << 4) | counts[1]
    n2_n3 = (counts[2] << 4) | counts[3]
    commit = build_control_payload(OPCODE_WATCH_COMMIT, generation, rate_grp, n0_n1, n2_n3, 0)
    frames.append(("watch_commit", commit))
    return base_can_id + CONTROL_CAN_ID_OFFSET, tuple(frames)


def _packed_scale_terms(scale: str, packed: re.Match[str]) -> dict[str, Any]:
    low, high = int(packed[1]), int(packed[2])
    value = scale_terms(packed[3])
    bits = scale_terms(packed[4])["bits"]
    if not 0 <= low <= high < PACKED_BITS or not ("conversion" in value or "values" in value):
        raise ValueError(f"scale {scale!r}: the field states no value")
    if any(item["value"] >> (high - low + 1) for item in value.get("values", ())):
        raise ValueError(f"scale {scale!r}: a named value exceeds the field")
    if any(not 0 <= item["bit"] < PACKED_BITS or low <= item["bit"] <= high for item in bits):
        raise ValueError(f"scale {scale!r}: a named bit meets the field")
    return {"field": {"low": low, "high": high, **value}, "bits": bits}


def _named_scale_terms(scale: str, prefix: str, key: str, number: str) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for item in scale[len(prefix) :].split(", "):
        match = NAMED_ENTRY.fullmatch(item)
        if match is None:
            raise ValueError(f"scale {scale!r}: {item!r} is not <n> <NAME>")
        entries.append({number: int(match[1]), "name": match[2]})
    if len({item[number] for item in entries}) != len(entries) or len(
        {item["name"] for item in entries}
    ) != len(entries):
        raise ValueError(f"scale {scale!r} repeats a number or a name")
    return {key: sorted(entries, key=lambda item: item[number])}


def scale_terms(scale: str) -> dict[str, Any]:
    """Return what the scale string of a field states for a host."""
    packed = PACKED_SCALE.fullmatch(scale)
    if packed is not None:
        return _packed_scale_terms(scale, packed)
    for prefix, key, number in NAMED_SCALES:
        if scale.startswith(prefix):
            return _named_scale_terms(scale, prefix, key, number)
    if not RAW_WORD.search(scale):
        return {}
    head = scale.split(";", 1)[0]
    candidate = head.startswith(CANDIDATE)
    words = (head[len(CANDIDATE) :] if candidate else head).split()
    count = 0
    while count < len(words) and SCALE_TERM.fullmatch(words[count]):
        count += 1
    unit = words[count:]
    if len(unit) > 1:
        raise ValueError(f"scale {scale!r}: {' '.join(unit)!r} is no unit")
    factor, offset = _affine(words[:count], scale)
    terms: dict[str, Any] = {
        "conversion": {"factor": float(factor), "offset": float(offset)},
        "candidate": candidate,
    }
    if unit:
        terms["unit"] = unit[0]
    return terms


class _AffineParser:
    def __init__(self, tokens: Sequence[str], scale: str) -> None:
        self._tokens = tokens
        self._scale = scale
        self._position = 0

    def _fail(self, reason: str) -> None:
        raise ValueError(f"scale {self._scale!r}: {reason}")

    def _operand(self) -> tuple[Fraction, Fraction]:
        if self._position == len(self._tokens):
            self._fail("the arithmetic ends without a term")
        symbol = self._tokens[self._position]
        self._position += 1
        if symbol == "raw":
            return Fraction(1), Fraction(0)
        if symbol in ("+", "-", "*", "/"):
            self._fail(f"{symbol} stands where a term belongs")
        return Fraction(0), Fraction(symbol)

    def _product(self) -> tuple[Fraction, Fraction]:
        factor, offset = self._operand()
        while self._position < len(self._tokens) and self._tokens[self._position] in ("*", "/"):
            operator = self._tokens[self._position]
            self._position += 1
            other_factor, other_offset = self._operand()
            if operator == "*":
                if factor and other_factor:
                    self._fail("the arithmetic multiplies raw by raw")
                factor, offset = (
                    factor * other_offset + other_factor * offset,
                    offset * other_offset,
                )
            else:
                if other_factor or not other_offset:
                    self._fail("the arithmetic divides by raw or by zero")
                factor, offset = factor / other_offset, offset / other_offset
        return factor, offset

    def parse(self) -> tuple[Fraction, Fraction]:
        factor, offset = self._product()
        while self._position < len(self._tokens):
            operator = self._tokens[self._position]
            self._position += 1
            if operator not in ("+", "-"):
                self._fail(f"{operator} stands where an operator belongs")
            other_factor, other_offset = self._product()
            sign = 1 if operator == "+" else -1
            factor = factor + sign * other_factor
            offset = offset + sign * other_offset
        if self._tokens.count("raw") != 1 or not factor:
            self._fail("the arithmetic holds raw once")
        return factor, offset


def _affine(tokens: Sequence[str], scale: str) -> tuple[Fraction, Fraction]:
    """Return (factor, offset) of affine arithmetic in ``raw`` as fractions."""
    return _AffineParser(tokens, scale).parse()
