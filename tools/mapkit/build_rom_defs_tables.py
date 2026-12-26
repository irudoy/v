"""Table, axis, scaling, switch, DTC, and mirror serialization for JSON ROM definitions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from tools.mapkit import (
    calibrator_descriptions,
    definition_model,
)
from tools.mapkit import presentation as presentation_policy
from tools.mapkit.build_rom_defs_live import (
    _axis_byte_len,
    _live_table_meta,
    _table_byte_len,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

_DTC_SMALL_WORDS: frozenset[str] = frozenset(
    {"or", "and", "of", "to", "in", "on", "by", "for", "the", "at", "with", "from"}
)
_DTC_ACRONYMS: frozenset[str] = frozenset(
    {
        "O2",
        "EVAP",
        "NATS",
        "VTC",
        "CVTC",
        "VVEL",
        "ECU",
        "ECM",
        "TCM",
        "CAN",
        "ABS",
        "VDC",
        "ASCD",
        "DTC",
        "MIL",
        "MAF",
        "MAP",
        "TPS",
        "APP",
        "EGR",
        "HO2S",
        "A/F",
    }
)


@dataclass(frozen=True)
class NativeSwitchContext:
    rom_name: str
    default_endian: str
    strict_descriptions: bool
    lt_ctx: dict[str, Any] | None
    next_id: Callable[[int, str], str]


def _normalize_category(raw: str | None) -> str:
    if raw is None or not raw:
        return "General"
    parts = [part.strip() for part in str(raw).split(" / ") if part.strip()]
    return " / ".join(parts) if parts else "General"


def _default_scaling() -> dict[str, Any]:
    return {
        "units": "raw",
        "expression": "x",
        "to_raw": "x",
        "format": "0",
        "fine": None,
        "coarse": None,
    }


def _build_scaling(  # noqa: PLR0913, PLR0917
    units: str,
    expr: str,
    to_byte: str,
    conf: str | None,
    fmt: str = "0",
    fine: float | None = None,
    coarse: float | None = None,
) -> dict[str, Any]:
    shown_units = str(units)
    if conf is not None and conf and conf not in definition_model.ESTABLISHED_SCALE:
        shown_units += " [cand]"
    return {
        "units": shown_units,
        "expression": str(expr),
        "to_raw": str(to_byte),
        "format": str(fmt or "0"),
        "fine": float(fine) if fine is not None else None,
        "coarse": float(coarse) if coarse is not None else None,
    }


def _parse_static_values(values: Iterable[object]) -> list[float | str]:
    parsed: list[float | str] = []
    for item in values:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            parsed.append(float(item))
            continue
        text = str(item).strip()
        try:
            parsed.append(float(text))
        except ValueError:
            parsed.append(text)
    return parsed


def _resolve_static_axis_units(
    o: dict[str, Any],
    ovr: dict[str, Any],
    *,
    units_key: str = "static_axis_units",
) -> str | None:
    explicit = o.get(units_key)
    if isinstance(explicit, str) and explicit.strip():
        return str(explicit).strip()
    operand = o.get("static_axis_operand") if units_key == "static_axis_units" else None
    if isinstance(operand, str):
        binding = definition_model.channel_bindings(ovr).get(operand)
        if binding is not None and binding.units is not None and binding.units.strip():
            return str(binding.units).strip()
    return None


def _build_static_axis(
    values: Iterable[object],
    name: str,
    *,
    units: str | None = None,
    channel_key: str | None = None,
    strict_descriptions: bool = False,
) -> dict[str, Any]:
    parsed_values = _parse_static_values(values)
    scaling = _default_scaling()
    scaling["units"] = units.strip() if units is not None and units.strip() else "raw"
    return {
        "kind": "static",
        "name": str(name),
        "description": calibrator_descriptions.axis_description(
            str(name), strict=strict_descriptions
        ),
        "address": None,
        "storage_type": None,
        "endian": "big",
        "length": len(parsed_values),
        "scaling": scaling,
        "static_values": parsed_values,
        "logparam": None,
        "channel_key": channel_key,
    }


def _build_rom_axis(
    axis: dict[str, Any],
    ovr: dict[str, Any],
    *,
    strict_descriptions: bool = False,
) -> dict[str, Any]:
    axis_ovr = ovr.get("axis", {}).get(axis["addr"], {})
    name = axis_ovr.get("name") or definition_model.AXIS_NAMES[axis["kind"]]
    channel_key = definition_model.axis_channel(axis, ovr)
    if "read_only_values" in axis:
        return _build_static_axis(
            axis["read_only_values"],
            f"{name} ({axis['units']})",
            units=str(axis["units"]),
            channel_key=channel_key,
            strict_descriptions=strict_descriptions,
        )
    return {
        "kind": "rom",
        "name": str(name),
        "description": calibrator_descriptions.axis_description(
            str(name), strict=strict_descriptions
        ),
        "address": int(axis["addr"], 16),
        "storage_type": str(axis["storagetype"]),
        "endian": "big",
        "length": int(axis["len"]),
        "scaling": _build_scaling(
            axis["units"],
            axis["scale_expr"],
            axis["to_byte"],
            axis["scale_conf"],
            axis_ovr.get("format", "0"),
            axis_ovr.get("fine"),
            axis_ovr.get("coarse"),
        ),
        "static_values": None,
        "logparam": None,
        "channel_key": channel_key,
    }


def _build_2d_table_axes(
    m: dict[str, Any],
    o: dict[str, Any],
    ovr: dict[str, Any],
    axes: dict[str, Any],
    *,
    strict_descriptions: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if m["axis_x"] and m["axis_y"]:
        return (
            _build_rom_axis(axes[m["axis_y"][0]], ovr, strict_descriptions=strict_descriptions),
            _build_rom_axis(axes[m["axis_x"][0]], ovr, strict_descriptions=strict_descriptions),
        )
    if presentation_policy.row_labelled(m, o):
        return (
            _build_rom_axis(axes[m["axis_y"][0]], ovr, strict_descriptions=strict_descriptions),
            _build_static_axis(
                o["static_axis_y"],
                o.get("static_axis_y_name", "Y Axis"),
                units=_resolve_static_axis_units(o, ovr, units_key="static_axis_y_units"),
                strict_descriptions=strict_descriptions,
            ),
        )
    return (
        _build_static_axis(
            o["static_axis_x"],
            o.get("static_axis_x_name", "X Axis"),
            units=_resolve_static_axis_units(o, ovr, units_key="static_axis_x_units"),
            strict_descriptions=strict_descriptions,
        ),
        _build_static_axis(
            o["static_axis_y"],
            o.get("static_axis_y_name", "Y Axis"),
            units=_resolve_static_axis_units(o, ovr, units_key="static_axis_y_units"),
            strict_descriptions=strict_descriptions,
        ),
    )


def _build_1d_table_axes(
    m: dict[str, Any],
    o: dict[str, Any],
    ovr: dict[str, Any],
    axes: dict[str, Any],
    *,
    strict_descriptions: bool,
) -> tuple[dict[str, Any], None]:
    if m["axis_x"]:
        return (
            _build_rom_axis(axes[m["axis_x"][0]], ovr, strict_descriptions=strict_descriptions),
            None,
        )
    if m["steps"]:
        if "static_axis" in o:
            return (
                _build_static_axis(
                    o["static_axis"],
                    o.get("static_axis_name", "X Axis"),
                    units=_resolve_static_axis_units(o, ovr),
                    channel_key=definition_model.static_axis_channel(m, o, ovr),
                    strict_descriptions=strict_descriptions,
                ),
                None,
            )
        step = m["steps"][0]
        return (
            _build_static_axis(
                [i * step for i in range(m["width"])],
                f"Raw input (step {step})",
                strict_descriptions=strict_descriptions,
            ),
            None,
        )
    return (
        _build_static_axis(
            o["static_axis"],
            o.get("static_axis_name", "Selector"),
            units=_resolve_static_axis_units(o, ovr),
            strict_descriptions=strict_descriptions,
        ),
        None,
    )


def _build_table_axes(
    m: dict[str, Any],
    o: dict[str, Any],
    ovr: dict[str, Any],
    axes: dict[str, Any],
    *,
    strict_descriptions: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if definition_model.is_scalar_1d(m):
        return None, None
    if m["dims"] == 2:
        return _build_2d_table_axes(m, o, ovr, axes, strict_descriptions=strict_descriptions)
    return _build_1d_table_axes(m, o, ovr, axes, strict_descriptions=strict_descriptions)


def _table_shape(m: dict[str, Any]) -> tuple[str, int, int]:
    if definition_model.is_scalar_1d(m):
        return "1D", 1, 1
    if m["dims"] == 2:
        if m["family"] == "direct-row-major":
            return "3D", int(m["width"]), int(m["height"])
        return "3D", int(m["height"]), int(m["width"])
    return "2D", int(m["width"]), 1


def _normalize_mirror_addrs(primary: int, mirrors: Iterable[int] | None) -> list[int]:
    if not mirrors:
        return []
    return sorted({int(addr) for addr in mirrors if int(addr) != primary})


def _title_word(word: str, *, is_edge: bool) -> str:
    if not word or word.isdigit():
        return word
    upper = word.upper()
    if upper in _DTC_ACRONYMS or (len(word) == 1 and word.isalpha()):
        return upper
    if "/" in word:
        return "/".join(_title_word(part, is_edge=True) for part in word.split("/"))
    if "-" in word:
        return "-".join(_title_word(part, is_edge=True) for part in word.split("-"))
    low = word.lower()
    if not is_edge and low in _DTC_SMALL_WORDS:
        return low
    return word[0].upper() + word[1:].lower()


def _format_dtc_short_title(note: str, dtc_code: str) -> str:
    """Build a concise English title fragment from a DTC note without repeating the code."""
    cleaned = re.sub(
        rf"\s*\({re.escape(dtc_code)}\)\s*$",
        "",
        " ".join((note or "").split()).rstrip("."),
        flags=re.IGNORECASE,
    ).strip()
    if not cleaned:
        return ""
    tokens = cleaned.split()
    last_idx = len(tokens) - 1
    return " ".join(
        _title_word(tok, is_edge=(idx in {0, last_idx})) for idx, tok in enumerate(tokens)
    )


def _build_json_native_switches(
    raw_switches: Sequence[dict[str, Any]],
    *,
    ctx: NativeSwitchContext,
) -> list[dict[str, Any]]:
    """Serialize native non-DTC switches into JSON table entries."""
    entries: list[dict[str, Any]] = []
    for entry in raw_switches:
        name = str(entry["name"]).strip()
        address = int(str(entry["address"]), 0)
        elem_count = max(1, int(entry["size"]))
        states = [
            {
                "name": str(st["name"]),
                "data_hex": " ".join(str(st["data"]).upper().split()),
            }
            for st in entry["state"]
        ]
        desc = calibrator_descriptions.switch_description(
            name,
            target_rom=ctx.rom_name,
            fallback=str(entry.get("description") or ""),
            strict=ctx.strict_descriptions,
        )
        switch_entry: dict[str, Any] = {
            "id": ctx.next_id(address, name),
            "type": "Switch",
            "name": name,
            "category": _normalize_category(entry.get("category")),
            "description": desc,
            "address": address,
            "storage_type": str(entry["storage"]),
            "endian": str(entry.get("endian") or ctx.default_endian or "big"),
            "size_x": elem_count,
            "size_y": 1,
            "bit_mask": None,
            "scaling": None,
            "x_axis": None,
            "y_axis": None,
            "states": states,
            "bits": None,
        }
        if ctx.lt_ctx is not None:
            switch_entry["live_tuning"] = _live_table_meta("flash_only")
        entries.append(switch_entry)
    return entries


def _build_json_dtc_switches(
    records: Sequence[dict[str, Any]],
    *,
    lt_ctx: dict[str, Any] | None,
    next_id: Callable[[int, str], str],
) -> list[dict[str, Any]]:
    """Serialize code-level DTC records directly into atomic multi-segment switches."""
    entries: list[dict[str, Any]] = []
    used_dtc_titles: set[str] = set()
    for record_info in records:
        dtc_code = str(record_info["dtc"]).upper()
        rec_index = record_info["index"]
        record = record_info["record"]
        stock_attribute = record_info["stock_attribute"]
        disabled_attribute = record_info["disabled_attribute"]
        desc_addr = int(record_info["record_addr"])
        attr_addr = int(record_info["attribute_addr"])
        has_attribute_switch = stock_attribute != disabled_attribute

        short = _format_dtc_short_title(record_info["note"], dtc_code)
        title = f"DTC {dtc_code} - {short}" if short else f"DTC {dtc_code} [index {rec_index}]"
        if title in used_dtc_titles:
            title = f"{title} [index {rec_index}]"
        used_dtc_titles.add(title)

        common_description = (
            f"Internal DTC record {rec_index} ({record_info['group']}): {record_info['note']}. "
        )
        if has_attribute_switch:
            desc = " ".join(
                (
                    common_description
                    + "Atomically toggles both the DTC descriptor and attribute bytes. "
                    + "DTC suppression does not disable the physical monitor."
                ).split()
            )
            states: list[dict[str, Any]] = [
                {
                    "name": "Enabled (Stock)",
                    "segments": [
                        {
                            "address": desc_addr,
                            "data_hex": definition_model.hex_bytes(record),
                        },
                        {
                            "address": attr_addr,
                            "data_hex": definition_model.hex_bytes(stock_attribute),
                        },
                    ],
                },
                {
                    "name": "Disabled",
                    "segments": [
                        {
                            "address": desc_addr,
                            "data_hex": definition_model.hex_bytes(
                                bytes(definition_model.DTC_RECORD_SIZE)
                            ),
                        },
                        {
                            "address": attr_addr,
                            "data_hex": definition_model.hex_bytes(disabled_attribute),
                        },
                    ],
                },
            ]
            total_bytes = definition_model.DTC_RECORD_SIZE + len(stock_attribute)
        else:
            desc = " ".join(
                (
                    common_description
                    + "The associated attribute is already disabled in stock. "
                    + "DTC suppression does not disable the physical monitor."
                ).split()
            )
            states = [
                {
                    "name": "Enabled (Stock)",
                    "data_hex": definition_model.hex_bytes(record),
                },
                {
                    "name": "Disabled",
                    "data_hex": definition_model.hex_bytes(bytes(definition_model.DTC_RECORD_SIZE)),
                },
            ]
            total_bytes = definition_model.DTC_RECORD_SIZE

        switch_entry: dict[str, Any] = {
            "id": next_id(desc_addr, title),
            "type": "Switch",
            "name": title,
            "category": definition_model.DTC_CATEGORY,
            "description": desc,
            "address": desc_addr,
            "storage_type": "uint8",
            "endian": "big",
            "size_x": total_bytes,
            "size_y": 1,
            "bit_mask": None,
            "scaling": None,
            "x_axis": None,
            "y_axis": None,
            "states": states,
            "bits": None,
        }
        if lt_ctx is not None:
            switch_entry["live_tuning"] = _live_table_meta("flash_only")
        entries.append(switch_entry)
    return entries


def _mirror_match_key(name: str) -> tuple[str, str] | None:
    """Return ``(primary_lookup_name, merged_display_name)`` if ``name`` is a mirror copy."""
    if name.endswith(" - Validation Copy"):
        base = name[: -len(" - Validation Copy")]
        return f"{base} - Primary", base
    if name.endswith(", Second Copy [stored count]"):
        base = name[: -len(", Second Copy [stored count]")]
        return f"{base} [stored count]", f"{base} [stored count]"
    if name.endswith(", Second Copy"):
        base = name[: -len(", Second Copy")]
        return base, base
    return None


def _verify_mirror_bytes(
    rom_name: str,
    label: str,
    span: tuple[int, int, int],
    image_bytes: bytes | None,
) -> None:
    if image_bytes is None:
        return
    primary_addr, mirror_addr, byte_len = span
    p_slice = image_bytes[primary_addr : primary_addr + byte_len]
    m_slice = image_bytes[mirror_addr : mirror_addr + byte_len]
    if p_slice != m_slice:
        raise ValueError(
            f"{rom_name}: stock mirror mismatch for {label} "
            f"(primary 0x{primary_addr:05X} != mirror 0x{mirror_addr:05X}, {byte_len} bytes)"
        )


@dataclass(frozen=True)
class _MirrorContext:
    rom_name: str
    merged_name: str
    image_bytes: bytes | None


def _merge_mirror_axis(
    primary: dict[str, Any],
    mirror: dict[str, Any],
    axis_key: str,
    ctx: _MirrorContext,
) -> None:
    p_ax = primary.get(axis_key)
    m_ax = mirror.get(axis_key)
    if (
        p_ax is None
        or m_ax is None
        or p_ax.get("kind") != "rom"
        or m_ax.get("kind") != "rom"
        or p_ax.get("address") is None
        or m_ax.get("address") is None
        or p_ax["address"] == m_ax["address"]
    ):
        return
    if (
        p_ax["length"] != m_ax["length"]
        or p_ax["storage_type"] != m_ax["storage_type"]
        or p_ax["endian"] != m_ax["endian"]
    ):
        raise ValueError(
            f"{ctx.rom_name}: mirror {mirror['name']!r} {axis_key} differs from primary"
        )
    _verify_mirror_bytes(
        ctx.rom_name,
        f"{ctx.merged_name} {axis_key}",
        (p_ax["address"], m_ax["address"], _axis_byte_len(p_ax)),
        ctx.image_bytes,
    )
    ax_mirrors = _normalize_mirror_addrs(
        p_ax["address"],
        [*(p_ax.get("mirrors") or ()), m_ax["address"], *(m_ax.get("mirrors") or ())],
    )
    if ax_mirrors:
        p_ax["mirrors"] = ax_mirrors


def _merge_mirror_pair(
    primary: dict[str, Any],
    mirror: dict[str, Any],
    ctx: _MirrorContext,
) -> None:
    if (
        primary["type"] != mirror["type"]
        or primary["storage_type"] != mirror["storage_type"]
        or primary["endian"] != mirror["endian"]
        or primary["size_x"] != mirror["size_x"]
        or primary["size_y"] != mirror["size_y"]
        or primary["bit_mask"] != mirror["bit_mask"]
    ):
        raise ValueError(
            f"{ctx.rom_name}: mirror {mirror['name']!r} geometry/storage differs from "
            f"primary {primary['name']!r}"
        )
    _verify_mirror_bytes(
        ctx.rom_name,
        ctx.merged_name,
        (primary["address"], mirror["address"], _table_byte_len(primary)),
        ctx.image_bytes,
    )
    t_mirrors = _normalize_mirror_addrs(
        primary["address"],
        [*(primary.get("mirrors") or ()), mirror["address"], *(mirror.get("mirrors") or ())],
    )
    if t_mirrors:
        primary["mirrors"] = t_mirrors

    for axis_key in ("x_axis", "y_axis"):
        _merge_mirror_axis(primary, mirror, axis_key, ctx)


def _fold_mirrored_tables(
    tables: list[dict[str, Any]],
    *,
    rom_name: str,
    image_bytes: bytes | None = None,
) -> list[dict[str, Any]]:
    """Fold paired validation/second-copy entries into synchronized mirror lists."""
    by_name: dict[str, dict[str, Any]] = {t["name"]: t for t in tables}
    folded_mirror_ids: set[str] = set()
    renames: dict[int, str] = {}

    for mirror in tables:
        match = _mirror_match_key(mirror["name"])
        if match is None:
            continue
        primary_lookup, merged_name = match
        primary = by_name.get(primary_lookup)
        if primary is None or primary is mirror:
            continue
        _merge_mirror_pair(
            primary,
            mirror,
            _MirrorContext(rom_name=rom_name, merged_name=merged_name, image_bytes=image_bytes),
        )
        renames[id(primary)] = merged_name
        folded_mirror_ids.add(mirror["id"])

    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for table in tables:
        if table["id"] in folded_mirror_ids:
            continue
        if id(table) in renames:
            merged_name = renames[id(table)]
            table["name"] = merged_name
            base_id = f"0x{table['address']:05X}:{merged_name}"
            table_id = base_id
            suffix = 2
            while table_id in seen_ids:
                table_id = f"{base_id}#{suffix}"
                suffix += 1
            table["id"] = table_id
        seen_ids.add(table["id"])
        result.append(table)
    return result
