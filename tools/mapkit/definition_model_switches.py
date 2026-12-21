"""Switch, bitwise-switch, and DTC manifest validation for ROM definitions."""

from __future__ import annotations

import csv
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
DEFS = ROOT / "defs"

SWITCH_FIELDS = (
    "name",
    "category",
    "address",
    "storage",
    "size",
    "endian",
)
SWITCH_REQUIRED_FIELDS = (
    "name",
    "category",
    "address",
    "storage",
    "size",
    "endian",
)
SWITCH_STORAGE_BYTES = {"uint8": 1, "uint16": 2, "uint32": 4}
BITWISE_SWITCH_FIELDS = (
    "name",
    "category",
    "address",
    "storage",
    "endian",
)
BITWISE_SWITCH_REQUIRED_FIELDS = BITWISE_SWITCH_FIELDS
BITWISE_SWITCH_STORAGE_BITS = {"uint8": 8, "uint16": 16, "uint32": 32}
DTC_FIELDS = (
    "index",
    "dtc",
    "record_addr",
    "attribute_addr",
    "stock_attribute",
    "disabled_attribute",
    "group",
    "confidence",
    "note",
)
DTC_RECORD_SIZE = 12
DTC_ATTRIBUTE_SIZE = 2
DTC_CATEGORY = "Diagnostics / DTC"


def hex_bytes(data: bytes | bytearray) -> str:
    """Format bytes for descriptions and switch state data."""
    return " ".join(f"{byte:02X}" for byte in data)


def _parse_dtc_row(
    row: Mapping[str, str],
    row_index: int,
    image: romkit.Image,
    manifest_name: str,
) -> dict[str, Any]:
    try:
        record_index = int(row["index"], 10)
        record_addr = int(row["record_addr"], 16)
        attribute_addr = int(row["attribute_addr"], 16)
        dtc_code = int(row["dtc"][1:], 16)
        stock_attribute = bytes.fromhex(row["stock_attribute"])
        disabled_attribute = bytes.fromhex(row["disabled_attribute"])
    except (TypeError, ValueError):
        sys.exit(f"{manifest_name}:{row_index}: invalid DTC, address, or attribute")
    if record_index < 0:
        sys.exit(f"{manifest_name}:{row_index}: DTC index must be non-negative")
    if len(stock_attribute) != DTC_ATTRIBUTE_SIZE:
        sys.exit(f"{manifest_name}:{row_index}: attribute must occupy two bytes")
    if len(disabled_attribute) != DTC_ATTRIBUTE_SIZE:
        sys.exit(f"{manifest_name}:{row_index}: disabled attribute must occupy two bytes")
    record = image.data[record_addr : record_addr + DTC_RECORD_SIZE]
    if len(record) != DTC_RECORD_SIZE:
        sys.exit(f"{manifest_name}:{row_index}: descriptor extends beyond ROM")
    if int.from_bytes(record[6:8], "big") != dtc_code:
        sys.exit(
            f"{manifest_name}:{row_index}: "
            f"descriptor at {record_addr:#x} does not contain {row['dtc']}"
        )
    actual_attribute = image.data[attribute_addr : attribute_addr + len(stock_attribute)]
    if actual_attribute != stock_attribute:
        sys.exit(
            f"{manifest_name}:{row_index}: attribute at {attribute_addr:#x} does not match stock"
        )
    note = row["note"].split(";", 1)[0].rstrip(".")
    return {
        "index": record_index,
        "dtc": row["dtc"],
        "record_addr": record_addr,
        "attribute_addr": attribute_addr,
        "record": record,
        "stock_attribute": stock_attribute,
        "disabled_attribute": disabled_attribute,
        "group": row["group"],
        "note": note,
    }


def dtc_records(
    rom: str,
    image: romkit.Image | None = None,
    manifest_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Load and validate code-level DTC records against the exact stock ROM."""
    path = DEFS / "registries" / f"{rom}.dtc.csv" if manifest_path is None else Path(manifest_path)
    if not path.exists():
        return []
    loaded_image = romkit.load(rom) if image is None else image
    with path.open(newline="", encoding="utf-8") as source:
        csv_reader = csv.DictReader(source)
        missing = [field for field in DTC_FIELDS if field not in (csv_reader.fieldnames or [])]
        if missing:
            sys.exit(f"{path.name}: missing fields " + ", ".join(missing))
        rows = list(csv_reader)

    return [
        _parse_dtc_row(row, row_index, loaded_image, path.name)
        for row_index, row in enumerate(rows, 2)
        if row["confidence"] == "code"
    ]


def stock_state_first(
    switches: Sequence[dict[str, Any]],
    image: romkit.Image,
) -> list[dict[str, Any]]:
    """Put first in each switch the state that holds the stock bytes of the image.

    The first state represents the stock baseline of the image. A switch whose
    stock bytes match no state, such as a control in erased runtime space, keeps
    its order.
    """
    ordered: list[dict[str, Any]] = []
    for entry in switches:
        try:
            states = entry["state"]
            address = int(str(entry["address"]), 16)
            data = [bytes.fromhex(" ".join(str(state["data"]).split())) for state in states]
        except (KeyError, TypeError, ValueError):
            ordered.append(entry)
            continue
        stock = [
            index
            for index, raw in enumerate(data)
            if raw and image.data[address : address + len(raw)] == raw
        ]
        if len(stock) == 1 and stock[0] != 0:
            reordered = dict(entry)
            reordered["state"] = [states[stock[0]]] + [
                state for index, state in enumerate(states) if index != stock[0]
            ]
            ordered.append(reordered)
        else:
            ordered.append(entry)
    return ordered


def _validate_switch_state(
    state: object,
    index: int,
    state_index: int,
    expected_bytes: int,
) -> None:
    if not isinstance(state, dict):
        sys.exit(f"switch #{index}, state #{state_index} must be a TOML table")
    unknown_state = sorted(set(state) - {"name", "data"})
    if unknown_state:
        sys.exit(
            f"switch #{index}, state #{state_index} contains unknown fields "
            + ", ".join(unknown_state)
        )
    missing_state = [k for k in ("name", "data") if k not in state]
    if missing_state:
        sys.exit(
            f"switch #{index}, state #{state_index} is missing fields " + ", ".join(missing_state)
        )
    tokens = str(state["data"]).split()
    try:
        raw = bytes.fromhex(" ".join(tokens)) if all(len(token) == 2 for token in tokens) else b""
    except ValueError:
        raw = b""
    if len(tokens) != expected_bytes or len(raw) != expected_bytes:
        sys.exit(
            f"switch #{index}, state #{state_index}: data must contain "
            f"{expected_bytes} hexadecimal bytes"
        )


def validate_switch(entry: object, index: int) -> None:
    """Validate one switch entry from overrides."""
    if not isinstance(entry, dict):
        sys.exit(f"switch #{index} must be a TOML table")
    unknown = sorted(set(entry) - set(SWITCH_FIELDS) - {"description", "state"})
    if unknown:
        sys.exit(f"switch #{index} contains unknown fields {', '.join(unknown)}")
    missing = [k for k in SWITCH_REQUIRED_FIELDS if k not in entry]
    if missing:
        sys.exit(f"switch #{index} is missing fields {', '.join(missing)}")
    if isinstance(entry["size"], bool):
        sys.exit(f"switch #{index}: size must be an integer")
    try:
        element_count = int(entry["size"])
    except (TypeError, ValueError):
        sys.exit(f"switch #{index}: size must be an integer")
    element_size = SWITCH_STORAGE_BYTES.get(entry["storage"])
    if element_count <= 0 or element_size is None:
        sys.exit(f"switch #{index}: invalid size or storage")
    expected_bytes = element_count * element_size
    states = entry.get("state", [])
    if not isinstance(states, list) or len(states) < 2:
        sys.exit(f"switch #{index}: state must be an array with at least two states")
    for state_index, state in enumerate(states, 1):
        _validate_switch_state(state, index, state_index, expected_bytes)


def _parse_bitwise_bit(
    bit: object,
    index: int,
    bit_index: int,
    storage: str,
    storage_bits: int,
) -> tuple[str, int]:
    if not isinstance(bit, dict):
        sys.exit(f"bitwise_switch #{index}, bit #{bit_index} must be a table")
    unknown_bit = sorted(set(bit) - {"name", "position"})
    if unknown_bit:
        sys.exit(
            f"bitwise_switch #{index}, bit #{bit_index} contains unknown fields "
            + ", ".join(unknown_bit)
        )
    missing_bit = [key for key in ("name", "position") if key not in bit]
    if missing_bit:
        sys.exit(
            f"bitwise_switch #{index}, bit #{bit_index} is missing fields " + ", ".join(missing_bit)
        )
    name = str(bit["name"]).strip()
    try:
        position = int(bit["position"])
    except (TypeError, ValueError):
        sys.exit(f"bitwise_switch #{index}, bit #{bit_index}: position must be an integer")
    if not name:
        sys.exit(f"bitwise_switch #{index}, bit #{bit_index}: name is empty")
    if position < 0 or position >= storage_bits:
        sys.exit(
            f"bitwise_switch #{index}, bit #{bit_index}: position {position} is outside {storage}"
        )
    return name, position


def _normalize_bitwise_bits(
    entry: Mapping[str, Any],
    index: int,
    storage_bits: int,
) -> list[dict[str, Any]]:
    bits = entry.get("bit", [])
    if isinstance(bits, dict):
        bits = [bits]
    if not isinstance(bits, list) or not bits:
        sys.exit(f"bitwise_switch #{index}: bit must be a non-empty array")
    normalized_bits: list[dict[str, Any]] = []
    names: set[str] = set()
    positions: set[int] = set()
    for bit_index, bit in enumerate(bits, 1):
        name, position = _parse_bitwise_bit(bit, index, bit_index, entry["storage"], storage_bits)
        if name in names:
            sys.exit(f"bitwise_switch #{index}: duplicate bit name {name}")
        if position in positions:
            sys.exit(f"bitwise_switch #{index}: duplicate bit position {position}")
        names.add(name)
        positions.add(position)
        normalized_bits.append({"name": name, "position": position})
    return normalized_bits


def _parse_bitwise_entry(entry: object, index: int) -> dict[str, Any]:
    if not isinstance(entry, dict):
        sys.exit(f"bitwise_switch #{index} must be a TOML table")
    unknown = sorted(set(entry) - set(BITWISE_SWITCH_FIELDS) - {"description", "bit"})
    if unknown:
        sys.exit(f"bitwise_switch #{index} contains unknown fields " + ", ".join(unknown))
    missing = [key for key in BITWISE_SWITCH_REQUIRED_FIELDS if key not in entry]
    if missing:
        sys.exit(f"bitwise_switch #{index} is missing fields " + ", ".join(missing))
    storage_bits = BITWISE_SWITCH_STORAGE_BITS.get(entry["storage"])
    if storage_bits is None:
        sys.exit(f"bitwise_switch #{index}: unsupported storage {entry['storage']}")
    try:
        address = int(str(entry["address"]), 0)
    except ValueError:
        sys.exit(f"bitwise_switch #{index}: address must be hexadecimal")
    if address < 0:
        sys.exit(f"bitwise_switch #{index}: address is negative")

    normalized_entry = dict(entry)
    normalized_entry["address"] = f"0x{address:X}"
    normalized_entry["bit"] = _normalize_bitwise_bits(entry, index, storage_bits)
    return normalized_entry


def bitwise_switches(overrides: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Validate and normalize bitwise switches."""
    entries = overrides.get("bitwise_switch", [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        sys.exit("bitwise_switch must be a table or an array of tables")
    return [_parse_bitwise_entry(entry, index) for index, entry in enumerate(entries, 1)]
