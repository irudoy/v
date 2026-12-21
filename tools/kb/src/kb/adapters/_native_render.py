"""TOML rendering helpers for `kb.adapters.native`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kb import repo, store
from kb.adapters._native_core import BINDINGS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# Keys of the entries and targets in the order of their files.
TABLE_ORDER = (
    "id",
    "address",
    "width",
    "height",
    "storagetype",
    "values_sha256",
    "pointer_bindings",
    "axis_x",
    "axis_y",
    "mask",
    "constant_content",
    "name",
    "category",
    "order",
    "format",
    "fine",
    "coarse",
    "units",
    "confidence",
    "scale_conf",
    "scale_expr",
    "to_byte",
    "static_axis_name",
    "static_axis",
    "static_axis_x_name",
    "static_axis_x",
    "static_axis_y_name",
    "static_axis_y",
    "semantics",
    "note",
)
AXIS_ORDER = (
    "id",
    "address",
    "length",
    "storagetype",
    "values_sha256",
    "pointer_bindings",
    "name",
    "kind",
    "format",
    "fine",
    "coarse",
    "units",
    "confidence",
    "scale_conf",
    "scale_expr",
    "to_byte",
    "note",
)
FUEL_CUT_ORDER = (
    "inherits",
    "stock_sha256",
    "function_address",
    "function_size",
    "function_sha256",
    "coordinator_address",
    "coordinator_pointer_site",
    "coordinator_predicate_ordinal",
    "predicate_call_site",
    "predicate_instruction_ordinal",
    "selector_address",
    "rpm_address",
    "state_address",
    "state_armed_address",
    "state_active_mask",
    "state_armed_mask",
    "delay_address",
    "delay_calibration_address",
    "delay_calibration_value",
    "axis_address",
    "axis_values",
    "caps_address",
    "caps_values",
    "curves_address",
    "curve_values",
    "pointer_bindings",
    "ram_pointer_bindings",
    "evidence",
)
ENTRY_ADDRESSES = frozenset({"address", "axis_x", "axis_y"})
# Elements per line of the curve values.
CURVE_ROW = 8


def render_tables(document: Mapping[str, object]) -> str:
    """The text of `defs/registries/vq37-native-tables.toml` from its document: the
    targets in document order, each with its tables, axes, and absent ids in
    document order, and the keys of an entry in the order of the file."""
    lines = [f"schema_version = {document['schema_version']}"]
    raw_targets = document["target"]
    targets_map = raw_targets if isinstance(raw_targets, dict) else {}
    for rom, target in targets_map.items():
        if not isinstance(target, dict):
            continue
        if "inherits" in target:
            _known(target, ("inherits", "stock_sha256", "values_sha256"), f"target.{rom}")
            lines += [
                "",
                f"[target.{rom}]",
                f"inherits = {_string(str(target['inherits']))}",
                f"stock_sha256 = {_string(str(target['stock_sha256']))}",
            ]
            raw_hashes = target.get("values_sha256")
            if isinstance(raw_hashes, dict) and raw_hashes:
                lines += ["", f"[target.{rom}.values_sha256]"]
                lines += [f"{key} = {_string(str(digest))}" for key, digest in raw_hashes.items()]
            continue
        lines += ["", f"[target.{rom}]", f"stock_sha256 = {_string(str(target['stock_sha256']))}"]
        for name, order in (("table", TABLE_ORDER), ("axis", AXIS_ORDER)):
            raw_entries = target.get(name, ())
            if not isinstance(raw_entries, (list, tuple)):
                continue
            for entry in raw_entries:
                if not isinstance(entry, dict):
                    continue
                _known(entry, order, f"target.{rom}.{name}")
                lines += ["", f"[[target.{rom}.{name}]]"]
                lines += [
                    f"{key} = {_entry_value(key, entry[key])}" for key in order if key in entry
                ]
        raw_absent = target.get("absent")
        if isinstance(raw_absent, dict) and raw_absent:
            lines += ["", f"[target.{rom}.absent]"]
            lines += [f"{key} = {_string(str(text))}" for key, text in raw_absent.items()]
    return "\n".join(lines) + "\n"


def render_fuel_cut(document: Mapping[str, object]) -> str:
    """The text of `defs/registries/vq37-native-fuel-cut.toml` from its document."""
    lines = [f"schema_version = {document['schema_version']}"]
    raw_targets = document["target"]
    targets_map = raw_targets if isinstance(raw_targets, dict) else {}
    for rom, target in targets_map.items():
        if not isinstance(target, dict):
            continue
        _known(target, FUEL_CUT_ORDER, f"target.{rom}")
        lines += ["", f"[target.{rom}]"]
        for key in FUEL_CUT_ORDER:
            if key not in target:
                continue
            value = target[key]
            if key in BINDINGS and isinstance(value, list):
                lines.append(f"{key} = [")
                lines += [
                    f"  {{ site = {_address(item['site'])}, target = {_address(item['target'])} }},"
                    for item in value
                ]
                lines.append("]")
            elif key == "curve_values" and isinstance(value, list):
                lines.append(f"{key} = [")
                lines += [
                    "  " + ", ".join(str(item) for item in value[start : start + CURVE_ROW]) + ","
                    for start in range(0, len(value), CURVE_ROW)
                ]
                lines.append("]")
            elif key.endswith("_mask") and isinstance(value, int):
                lines.append(f"{key} = 0x{value:02X}")
            elif key.endswith(("_address", "_site")) and isinstance(value, int):
                lines.append(f"{key} = {_address(value)}")
            else:
                lines.append(f"{key} = {_plain(value)}")
    return "\n".join(lines) + "\n"


def _known(entry: Mapping[str, object], order: Iterable[str], subject: str) -> None:
    unknown = sorted(set(entry) - set(order))
    if unknown:
        raise repo.KbError(f"{subject}: no rendering of {', '.join(unknown)}", code=3)


def _address(value: int) -> str:
    return f"0x{value:08X}"


def _string(text: str) -> str:
    return f'"{store.escape(text)}"'


def _plain(value: object) -> str:
    """A string, a boolean, a number, or an array of them."""
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_plain(item) for item in value) + "]"
    if not isinstance(value, (int, float)):
        raise repo.KbError(f"no rendering of {value!r}", code=3)
    return repr(value)


def _entry_value(key: str, value: object) -> str:
    if key in ENTRY_ADDRESSES and isinstance(value, int):
        return _address(value)
    if key == "pointer_bindings" and isinstance(value, list):
        return "[" + ", ".join(_pointer(item) for item in value) + "]"
    return _plain(value)


def _pointer(item: Mapping[str, object]) -> str:
    site = item["site"]
    accessor = item["accessor"]
    if not isinstance(site, int) or not isinstance(accessor, int):
        raise repo.KbError(f"invalid pointer binding {item!r}", code=3)
    parts = [f"site = {_address(site)}", f"accessor = {_address(accessor)}"]
    offset = item.get("offset")
    if isinstance(offset, int) and offset:
        parts.append(f"offset = 0x{offset:X}")
    return "{ " + ", ".join(parts) + " }"
