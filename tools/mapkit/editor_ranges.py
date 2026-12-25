"""Bind editor writes and immutable axis labels to exact ROM storage."""

from __future__ import annotations

import ast
import math
import operator
from functools import cache
from typing import TYPE_CHECKING, Any

from romcore import rom_checksums

from patches import calibration_ranges, runtime_targets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from romcore import rom as romkit

STORAGE_BYTES = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
}

_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_scale_node(node: ast.AST, x_value: float) -> float:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise TypeError(f"unsupported constant in axis expression: {node.value!r}")
        return float(node.value) if isinstance(node.value, float) else node.value
    if isinstance(node, ast.Name) and node.id == "x":
        return x_value
    if isinstance(node, ast.UnaryOp):
        unary_fn = _UNARY_OPS.get(type(node.op))
        if unary_fn is None:
            raise ValueError(f"unsupported unary operator: {type(node.op).__name__}")
        return unary_fn(_eval_scale_node(node.operand, x_value))
    if isinstance(node, ast.BinOp):
        binary_fn = _BINARY_OPS.get(type(node.op))
        if binary_fn is None:
            raise ValueError(f"unsupported binary operator: {type(node.op).__name__}")
        return binary_fn(
            _eval_scale_node(node.left, x_value),
            _eval_scale_node(node.right, x_value),
        )
    raise ValueError(f"unsupported syntax in axis expression: {type(node).__name__}")


def _eval_scale_expression(expression: str, x_value: float) -> float:
    parsed = ast.parse(expression, mode="eval")
    return _eval_scale_node(parsed.body, x_value)


@cache
def writable_ranges(rom: str) -> tuple[tuple[int, int], ...]:
    """Return calibration storage and the records transferred in a profile."""
    if rom not in runtime_targets.SUPPORTED_ROMS:
        checksum_layout = rom_checksums.layout_for_rom(rom)
        return tuple(
            (int(item.start), int(item.end))
            for item in calibration_ranges.stock_window(checksum_layout)
        )
    target = runtime_targets.load_runtime_target(rom)
    records = []
    if target.launch_control_layout is not None:
        records.append(target.launch_control_layout.configuration)
    if target.rotational_idle_layout is not None:
        records.append(target.rotational_idle_layout.configuration)
    return tuple(
        (int(item.start), int(item.end))
        for item in (*calibration_ranges.load(rom).ranges, *records)
    )


def contains(ranges: Sequence[tuple[int, int]], address: int, size: int) -> bool:
    return size > 0 and any(start <= address and address + size <= end for start, end in ranges)


def axis_labels(image: romkit.Image, axis: Mapping[str, Any]) -> list[str]:
    """Convert exact stock points through the validated axis expression."""
    expression = str(axis.get("scale_expr") or "x")
    labels: list[str] = []
    for raw in image.values(axis["addr"], axis["len"], axis["storagetype"]):
        value = _eval_scale_expression(expression, raw)
        if not math.isfinite(value):
            raise ValueError(f"{image.rom}: invalid axis label at {axis['addr']}")
        labels.append(format(value, ".15g"))
    return labels


def bind_axes(
    rom: str,
    image: romkit.Image,
    axes: Mapping[str, dict[str, Any]],
    addresses: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """Keep protected ROM axes as stock labels without writable addresses."""
    ranges = writable_ranges(rom)
    result = dict(axes)
    for address in addresses:
        axis = axes[address]
        size = axis["len"] * STORAGE_BYTES[axis["storagetype"]]
        if not contains(ranges, int(address, 16), size):
            result[address] = dict(axis, read_only_values=axis_labels(image, axis))
    return result


def _require_range(
    rom: str,
    ranges: Sequence[tuple[int, int]],
    address: int,
    size: int,
    name: str,
) -> None:
    if not contains(ranges, address, size):
        raise ValueError(
            f"{rom}: editable {name} at {address:#x} ({size} bytes) "
            "is outside builder calibration, profile, or stock calibration ranges"
        )


def _require_switch_coverage(
    rom: str,
    ranges: Sequence[tuple[int, int]],
    table: Mapping[str, Any],
) -> None:
    address = table.get("address")
    states = table.get("states") or ()
    if states and any(state.get("segments") for state in states):
        for state in states:
            for seg_idx, seg in enumerate(state.get("segments") or ()):
                seg_size = len(bytes.fromhex(seg["data_hex"]))
                _require_range(
                    rom,
                    ranges,
                    seg["address"],
                    seg_size,
                    f"JSON {table.get('name')} segment #{seg_idx}",
                )
        return
    if address is not None:
        size = max(len(bytes.fromhex(state["data_hex"])) for state in states)
        _require_range(rom, ranges, address, size, f"JSON {table.get('name')}")
        for mirror_addr in table.get("mirrors", ()):
            _require_range(rom, ranges, mirror_addr, size, f"JSON {table.get('name')} mirror")


def _require_axis_coverage(
    rom: str,
    ranges: Sequence[tuple[int, int]],
    table: Mapping[str, Any],
) -> None:
    for axis_key in ("x_axis", "y_axis"):
        axis = table.get(axis_key)
        if not axis or axis.get("kind") != "rom" or axis.get("address") is None:
            continue
        axis_size = STORAGE_BYTES[axis["storage_type"]] * int(axis["length"])
        _require_range(
            rom,
            ranges,
            axis["address"],
            axis_size,
            f"JSON {table.get('name')} {axis_key}",
        )
        for mirror_addr in axis.get("mirrors", ()):
            _require_range(
                rom,
                ranges,
                mirror_addr,
                axis_size,
                f"JSON {table.get('name')} {axis_key} mirror",
            )


def require_json_coverage(
    rom: str,
    rom_entry: Mapping[str, Any],
    ranges: Sequence[tuple[int, int]] | None = None,
) -> None:
    """Check every complete writable extent in a primary JSON ROM definition."""
    resolved_ranges = writable_ranges(rom) if ranges is None else ranges
    for table in rom_entry.get("tables", ()):
        address = table.get("address")
        if table.get("type") == "Switch":
            _require_switch_coverage(rom, resolved_ranges, table)
        elif address is not None:
            size = (
                STORAGE_BYTES[table["storage_type"]]
                * int(table.get("size_x", 1))
                * int(table.get("size_y", 1))
            )
            _require_range(rom, resolved_ranges, address, size, f"JSON {table.get('name')}")
            for mirror_addr in table.get("mirrors", ()):
                _require_range(
                    rom,
                    resolved_ranges,
                    mirror_addr,
                    size,
                    f"JSON {table.get('name')} mirror",
                )
        _require_axis_coverage(rom, resolved_ranges, table)
