"""Read generated numeric runtime bindings without loading the knowledge model."""

from __future__ import annotations

import tomllib
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Mapping

DEFAULT_BINDINGS = Path(__file__).with_name("runtime-bindings.toml")
CANONICAL = "7mfk"


class RuntimeBindingsError(ValueError):
    """A runtime binding projection is absent or malformed."""


class LayoutBindings(TypedDict):
    ascd_main_bit: int
    field_bits: dict[str, int]
    fuel_cut_active_bit: NotRequired[int]
    fuel_cut_address: NotRequired[int]
    fuel_inhibit_mask: NotRequired[int]


class RuntimeBindingsDocument(TypedDict):
    schema_version: int
    canonical_layout: str
    images: dict[str, str]
    canonical_symbols: dict[str, dict[str, int]]
    map_hook_keys: dict[str, dict[str, str]]
    ignition_state_template: dict[str, list[int]]
    layouts: dict[str, LayoutBindings]


def _integer(value: object, context: str, maximum: int = 0xFFFFFFFF) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise RuntimeBindingsError(f"{context}: expected an integer in 0..{maximum}")
    return value


def _table(value: object, context: str) -> dict[str, object]:
    if not isinstance(value, dict) or not value:
        raise RuntimeBindingsError(f"{context}: expected a nonempty table")
    result: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise RuntimeBindingsError(f"{context}: expected string keys")
        result[key] = item
    return result


def _parse_layout_entry(name: str, raw_row: object) -> LayoutBindings:
    required = {"ascd_main_bit", "field_bits"}
    fuel_cut = {"fuel_cut_active_bit", "fuel_cut_address"}
    row = _table(raw_row, f"layouts.{name}")
    extra = set(row) - required
    if (
        not required <= set(row)
        or extra - fuel_cut - {"fuel_inhibit_mask"}
        or (extra and not fuel_cut <= extra)
    ):
        raise RuntimeBindingsError(f"layouts.{name}: runtime fields differ")
    ints = {
        key: _integer(value, f"layouts.{name}.{key}", 7 if key.endswith("_bit") else 0xFFFFFFFF)
        for key, value in row.items()
        if key != "field_bits"
    }
    raw_field_bits = row["field_bits"]
    if not isinstance(raw_field_bits, dict):
        raise RuntimeBindingsError(f"layouts.{name}.field_bits: expected a table")
    field_bits = {
        str(field): _integer(value, f"layouts.{name}.field_bits.{field}", 7)
        for field, value in raw_field_bits.items()
    }
    entry: LayoutBindings = {
        "ascd_main_bit": ints["ascd_main_bit"],
        "field_bits": field_bits,
    }
    if "fuel_cut_active_bit" in ints:
        entry["fuel_cut_active_bit"] = ints["fuel_cut_active_bit"]
    if "fuel_cut_address" in ints:
        entry["fuel_cut_address"] = ints["fuel_cut_address"]
    if "fuel_inhibit_mask" in ints:
        entry["fuel_inhibit_mask"] = ints["fuel_inhibit_mask"]
    return entry


def _validate_layouts(raw_layouts: object) -> dict[str, LayoutBindings]:
    layouts_table = _table(raw_layouts, "layouts")
    if CANONICAL not in layouts_table:
        raise RuntimeBindingsError("layouts: canonical layout is absent")
    parsed = {name: _parse_layout_entry(name, raw_row) for name, raw_row in layouts_table.items()}
    canonical_fields = set(_table(parsed[CANONICAL]["field_bits"], "layouts.7mfk.field_bits"))
    for name, entry in parsed.items():
        if not set(entry["field_bits"]) <= canonical_fields:
            raise RuntimeBindingsError(f"layouts.{name}.field_bits: a field lacks its wire bit")
    return parsed


def _validate_images(raw_images: object, layouts: Mapping[str, LayoutBindings]) -> dict[str, str]:
    images: dict[str, str] = {}
    for image, layout_id in _table(raw_images, "images").items():
        if not isinstance(image, str) or not isinstance(layout_id, str) or layout_id not in layouts:
            raise RuntimeBindingsError(f"images.{image}: unknown layout")
        images[image] = layout_id
    return images


def _validate_canonical_symbols(raw_symbols: object) -> dict[str, dict[str, int]]:
    symbols_by_feature = _table(raw_symbols, "canonical_symbols")
    if set(symbols_by_feature) != {"map_switching", "rolling_launch", "can_telemetry"}:
        raise RuntimeBindingsError("canonical_symbols: feature coverage differs")
    return {
        feature: {
            key: _integer(value, f"canonical_symbols.{feature}.{key}")
            for key, value in _table(symbols, f"canonical_symbols.{feature}").items()
        }
        for feature, symbols in symbols_by_feature.items()
    }


def _validate_map_hook_keys(
    raw_hooks: object, layouts: Mapping[str, LayoutBindings]
) -> dict[str, dict[str, str]]:
    hooks_table = _table(raw_hooks, "map_hook_keys")
    if set(hooks_table) != set(layouts):
        raise RuntimeBindingsError("map_hook_keys: layout coverage differs")
    parsed: dict[str, dict[str, str]] = {}
    for layout_id, hooks in hooks_table.items():
        if not isinstance(hooks, dict):
            raise RuntimeBindingsError(f"map_hook_keys.{layout_id}: expected a table")
        layout_hooks: dict[str, str] = {}
        for address, key in hooks.items():
            if (
                not isinstance(address, str)
                or len(address) != 8
                or any(char not in "0123456789abcdef" for char in address)
                or not isinstance(key, str)
                or not key
            ):
                raise RuntimeBindingsError(f"map_hook_keys.{layout_id}: invalid hook binding")
            layout_hooks[address] = key
        parsed[layout_id] = layout_hooks
    return parsed


def _validate_ignition_state_template(raw_template: object) -> dict[str, list[int]]:
    parsed: dict[str, list[int]] = {}
    for key, pair in _table(raw_template, "ignition_state_template").items():
        if not isinstance(pair, list) or len(pair) != 2:
            raise RuntimeBindingsError(
                f"ignition_state_template.{key}: expected table and pointer addresses"
            )
        parsed[key] = [_integer(value, f"ignition_state_template.{key}") for value in pair]
    return parsed


@cache
def load(path: Path | str = DEFAULT_BINDINGS) -> RuntimeBindingsDocument:
    """Load and validate one complete machine projection."""
    try:
        with Path(path).open("rb") as source:
            found = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise RuntimeBindingsError(f"runtime bindings cannot be loaded: {path}: {error}") from error
    expected = {
        "schema_version",
        "canonical_layout",
        "images",
        "canonical_symbols",
        "map_hook_keys",
        "ignition_state_template",
        "layouts",
    }
    if (
        set(found) != expected
        or type(found.get("schema_version")) is not int
        or found["schema_version"] != 1
    ):
        raise RuntimeBindingsError(f"{path}: unsupported runtime binding schema")
    if found["canonical_layout"] != CANONICAL:
        raise RuntimeBindingsError(f"{path}: canonical layout differs from {CANONICAL}")
    layouts = _validate_layouts(found["layouts"])
    return {
        "schema_version": 1,
        "canonical_layout": CANONICAL,
        "images": _validate_images(found["images"], layouts),
        "canonical_symbols": _validate_canonical_symbols(found["canonical_symbols"]),
        "map_hook_keys": _validate_map_hook_keys(found["map_hook_keys"], layouts),
        "ignition_state_template": _validate_ignition_state_template(
            found["ignition_state_template"]
        ),
        "layouts": layouts,
    }


def layout_of(image: str) -> str:
    try:
        return load()["images"][image]
    except KeyError as error:
        raise RuntimeBindingsError(f"image {image}: no runtime layout") from error


def layout(layout_id: str) -> LayoutBindings:
    try:
        source = load()["layouts"][layout_id]
    except KeyError as error:
        raise RuntimeBindingsError(f"layout {layout_id}: no runtime bindings") from error
    row: LayoutBindings = {
        "ascd_main_bit": source["ascd_main_bit"],
        "field_bits": dict(source["field_bits"]),
    }
    if "fuel_cut_active_bit" in source:
        row["fuel_cut_active_bit"] = source["fuel_cut_active_bit"]
    if "fuel_cut_address" in source:
        row["fuel_cut_address"] = source["fuel_cut_address"]
    if "fuel_inhibit_mask" in source:
        row["fuel_inhibit_mask"] = source["fuel_inhibit_mask"]
    return row


def canonical_symbols(feature: str) -> dict[str, int]:
    try:
        return dict(load()["canonical_symbols"][feature])
    except KeyError as error:
        raise RuntimeBindingsError(f"feature {feature}: no canonical runtime symbols") from error


def map_hook_keys(image: str) -> dict[int, str]:
    return {
        int(address, 16): key for address, key in load()["map_hook_keys"][layout_of(image)].items()
    }


def ignition_state_template() -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    for key, pair in load()["ignition_state_template"].items():
        result[key] = (pair[0], pair[1])
    return result
