"""Build silicon-validated native OEM ``group_enable`` ``BitwiseSwitch`` DTC tables.

Replaces legacy descriptor+attribute DTC switches across all 34 layouts with safe
per-byte ``BitwiseSwitch`` controls directly over each layout's factory
``group_enable`` enable bitmap (``defs/diagnostics/dtc-group-enable-policy.toml``)
using clean English titles from ``defs/diagnostics/vq-dtc-catalog.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from romcore import rom as romkit

from tools.mapkit import build_rom_defs_sharding, definition_model_switches, dtc_projection

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "defs" / "diagnostics" / "dtc-group-enable-policy.toml"
CATALOG_PATH = ROOT / "defs" / "diagnostics" / "vq-dtc-catalog.json"


class DtcGroupEnableError(ValueError):
    """Raised when a layout policy or ROM DTC table violates safety invariants."""


@dataclass(frozen=True)
class HardBlockRule:
    byte_offset: int
    bit: int
    code: str
    category: str
    reason: str


@dataclass(frozen=True)
class WarnRule:
    byte_offset: int
    bit: int
    code: str
    scope: str
    tag: str
    reason: str


@dataclass(frozen=True)
class ExcludeRule:
    byte_offset: int
    bit: int
    code: str
    master_byte_offset: int | None
    master_bit: int | None
    master_code: str | None
    reason: str


@dataclass(frozen=True)
class ExtraExcludeRule:
    byte_offset: int
    bit: int
    code: str
    reason: str


@dataclass(frozen=True)
class LayoutDtcPolicy:
    layout: str
    rom: str
    mcu: str
    descriptor_start: int
    descriptor_count: int
    pointer_start: int
    group_enable_start: int
    group_enable_length: int
    has_cat_c2_vvel_ltft: bool
    has_unlisted_0x26_bit7: bool
    extra_excluded_bits: Mapping[tuple[int, int], ExtraExcludeRule]


@dataclass(frozen=True)
class DtcGroupEnablePolicy:
    hard_blocks: Mapping[tuple[int, int], HardBlockRule]
    warns: Mapping[tuple[int, int], WarnRule]
    excludes: Mapping[tuple[int, int], ExcludeRule]
    layouts: Mapping[str, LayoutDtcPolicy]


@cache
def load_ecm_dtc_titles(catalog_path: Path = CATALOG_PATH) -> Mapping[str, str]:
    """Load the 306/306 ECM DTC code -> English title table from the single-source JSON."""
    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise DtcGroupEnableError(f"{catalog_path}: unsupported DTC catalog schema")
    ecm = (raw.get("targets") or {}).get("nissan.vq.ecm")
    if not isinstance(ecm, dict) or not ecm:
        raise DtcGroupEnableError(f"{catalog_path}: missing targets['nissan.vq.ecm']")
    return {str(code).strip().upper(): str(title).strip() for code, title in ecm.items()}


def _parse_hard_blocks(
    raw_items: Sequence[Mapping[str, Any]],
) -> dict[tuple[int, int], HardBlockRule]:
    out: dict[tuple[int, int], HardBlockRule] = {}
    for item in raw_items:
        coord = (int(item["byte_offset"]), int(item["bit"]))
        if coord in out:
            raise DtcGroupEnableError(f"duplicate hard_block rule for {coord}")
        out[coord] = HardBlockRule(
            byte_offset=coord[0],
            bit=coord[1],
            code=str(item["code"]).strip().upper(),
            category=str(item["category"]).strip(),
            reason=str(item["reason"]).strip(),
        )
    return out


def _parse_warns(raw_items: Sequence[Mapping[str, Any]]) -> dict[tuple[int, int], WarnRule]:
    out: dict[tuple[int, int], WarnRule] = {}
    for item in raw_items:
        coord = (int(item["byte_offset"]), int(item["bit"]))
        if coord in out:
            raise DtcGroupEnableError(f"duplicate warn rule for {coord}")
        out[coord] = WarnRule(
            byte_offset=coord[0],
            bit=coord[1],
            code=str(item["code"]).strip().upper(),
            scope=str(item["scope"]).strip(),
            tag=str(item["tag"]).strip(),
            reason=str(item["reason"]).strip(),
        )
    return out


def _parse_excludes(raw_items: Sequence[Mapping[str, Any]]) -> dict[tuple[int, int], ExcludeRule]:
    out: dict[tuple[int, int], ExcludeRule] = {}
    for item in raw_items:
        coord = (int(item["byte_offset"]), int(item["bit"]))
        if coord in out:
            raise DtcGroupEnableError(f"duplicate exclude_untested rule for {coord}")
        mbo = item.get("master_byte_offset")
        mbit = item.get("master_bit")
        mcode = item.get("master_code")
        out[coord] = ExcludeRule(
            byte_offset=coord[0],
            bit=coord[1],
            code=str(item["code"]).strip().upper(),
            master_byte_offset=int(mbo) if mbo is not None else None,
            master_bit=int(mbit) if mbit is not None else None,
            master_code=str(mcode).strip().upper() if mcode is not None else None,
            reason=str(item["reason"]).strip(),
        )
    return out


def _parse_extra_excludes(
    layout_id: str,
    raw_items: Sequence[Any],
) -> dict[tuple[int, int], ExtraExcludeRule]:
    out: dict[tuple[int, int], ExtraExcludeRule] = {}
    for item in raw_items:
        if not isinstance(item, dict):
            raise DtcGroupEnableError(
                f"{layout_id}: extra_excluded_bits entry must be an inline table with "
                "byte_offset, bit, code, and reason"
            )
        coord = (int(item["byte_offset"]), int(item["bit"]))
        if coord in out:
            raise DtcGroupEnableError(
                f"{layout_id}: duplicate extra_excluded_bits rule for {coord}"
            )
        code = str(item["code"]).strip().upper()
        reason = str(item["reason"]).strip()
        if not code or not reason:
            raise DtcGroupEnableError(
                f"{layout_id}: extra_excluded_bits {coord} requires non-empty code and reason"
            )
        out[coord] = ExtraExcludeRule(
            byte_offset=coord[0],
            bit=coord[1],
            code=code,
            reason=reason,
        )
    return out


@cache
def load_policy(policy_path: Path = POLICY_PATH) -> DtcGroupEnablePolicy:
    """Load and validate the 34-layout ``dtc-group-enable-policy.toml`` specification."""
    raw = tomllib.loads(policy_path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != 1:
        raise DtcGroupEnableError(f"{policy_path}: unsupported schema_version")
    hard_blocks = _parse_hard_blocks(raw.get("hard_block") or ())
    warns = _parse_warns(raw.get("warn") or ())
    excludes = _parse_excludes(raw.get("exclude_untested") or ())
    raw_layouts = raw.get("layout") or {}
    if not isinstance(raw_layouts, dict) or not raw_layouts:
        raise DtcGroupEnableError(f"{policy_path}: missing [layout.*] entries")

    layouts: dict[str, LayoutDtcPolicy] = {}
    for layout_id, entry in sorted(raw_layouts.items()):
        extra = _parse_extra_excludes(str(layout_id), entry.get("extra_excluded_bits", ()))
        layouts[str(layout_id)] = LayoutDtcPolicy(
            layout=str(layout_id),
            rom=str(entry["rom"]).strip(),
            mcu=str(entry["mcu"]).strip(),
            descriptor_start=int(entry["descriptor_start"]),
            descriptor_count=int(entry["descriptor_count"]),
            pointer_start=int(entry["pointer_start"]),
            group_enable_start=int(entry["group_enable_start"]),
            group_enable_length=int(entry["group_enable_length"]),
            has_cat_c2_vvel_ltft=bool(entry["has_cat_c2_vvel_ltft"]),
            has_unlisted_0x26_bit7=bool(entry["has_unlisted_0x26_bit7"]),
            extra_excluded_bits=extra,
        )
    return DtcGroupEnablePolicy(
        hard_blocks=hard_blocks,
        warns=warns,
        excludes=excludes,
        layouts=layouts,
    )


def _warn_applies(rule: WarnRule, layout_policy: LayoutDtcPolicy) -> bool:
    if rule.scope == "all":
        return True
    if rule.scope == "cat_c2_vvel_ltft":
        return layout_policy.has_cat_c2_vvel_ltft
    if rule.scope == "unlisted_0x26_bit7":
        return layout_policy.has_unlisted_0x26_bit7
    raise DtcGroupEnableError(f"unknown warn scope {rule.scope!r}")


def _extract_layout_descriptors(
    rom: str,
    data: bytes | bytearray,
    lp: LayoutDtcPolicy,
) -> list[tuple[int, int, int, str]]:
    """Validate ROM descriptor geometry and return ``[(index, byte_offset, bit, code)]``."""
    tables = dtc_projection.locate_tables(data)
    if (tables.start, tables.count, tables.pointer_base) != (
        lp.descriptor_start,
        lp.descriptor_count,
        lp.pointer_start,
    ):
        raise DtcGroupEnableError(
            f"{rom} ({lp.layout}): descriptor geometry "
            f"({tables.start:#x}, {tables.count}, {tables.pointer_base:#x}) != policy "
            f"({lp.descriptor_start:#x}, {lp.descriptor_count}, {lp.pointer_start:#x})"
        )
    if lp.group_enable_start + lp.group_enable_length > len(data):
        raise DtcGroupEnableError(f"{rom} ({lp.layout}): group_enable exceeds image size")

    seen: set[tuple[int, int]] = set()
    rows: list[tuple[int, int, int, str]] = []
    for index in range(tables.count):
        rec = tables.record(data, index)
        byte_off, bit = rec[0], rec[1]
        if byte_off >= lp.group_enable_length or bit >= 8:
            raise DtcGroupEnableError(
                f"{rom}[{index}]: coord (+0x{byte_off:02X}.{bit}) outside group_enable"
            )
        if (byte_off, bit) in seen:
            raise DtcGroupEnableError(
                f"{rom}[{index}]: duplicate descriptor coord (+0x{byte_off:02X}.{bit})"
            )
        seen.add((byte_off, bit))
        rows.append((index, byte_off, bit, dtc_projection.dtc_code(rec)))
    return rows


def _master_notes_by_coord(
    policy: DtcGroupEnablePolicy,
    present_coords: set[tuple[int, int]],
) -> dict[tuple[int, int], list[str]]:
    grouped: dict[tuple[int, int], list[str]] = {}
    for coord, rule in policy.excludes.items():
        if coord not in present_coords:
            continue
        if rule.master_byte_offset is None or rule.master_bit is None:
            continue
        key = (rule.master_byte_offset, rule.master_bit)
        grouped.setdefault(key, []).append(
            f"{rule.code} (group 0x{rule.byte_offset:02X} bit {rule.bit})"
        )
    return grouped


def _build_byte_description(
    byte_off: int,
    *,
    master_notes: Sequence[str],
    warn_reasons: Sequence[str],
    excluded_reasons: Sequence[str],
) -> str:
    lead = (
        f"OEM DTC monitor enable group 0x{byte_off:02X}. "
        "Clearing a bit disables the corresponding diagnostic monitor and DTC "
        "through the factory enable bitmap without producing phantom P0000 records. "
        "Unlisted bits in this byte are preserved untouched."
    )
    parts = [lead, *master_notes, *excluded_reasons, *warn_reasons]
    return " ".join(parts)


def _exclusion_note_for_descriptor(  # noqa: PLR0913
    rom: str,
    index: int,
    coord: tuple[int, int],
    code: str,
    *,
    pol: DtcGroupEnablePolicy,
    lp: LayoutDtcPolicy,
    hard_block_codes: set[str],
    seen_extra: set[tuple[int, int]],
) -> tuple[bool, str | None]:
    """Return ``(excluded, optional_note)`` for one descriptor under policy rules."""
    _byte_off, bit = coord
    if coord in pol.hard_blocks:
        hb = pol.hard_blocks[coord]
        if hb.code != code:
            raise DtcGroupEnableError(
                f"{rom}[{index}]: hard_block {coord} expected {hb.code}, found {code}"
            )
        return True, f"EXCLUDED ({hb.code} bit {bit}): {hb.reason}"
    if code in hard_block_codes:
        raise DtcGroupEnableError(
            f"{rom}[{index}]: hard-blocked DTC {code} moved to unexpected coord {coord}"
        )
    if coord in pol.excludes:
        ex = pol.excludes[coord]
        if ex.code != code:
            raise DtcGroupEnableError(
                f"{rom}[{index}]: exclude {coord} expected {ex.code}, found {code}"
            )
        return True, None
    extra = lp.extra_excluded_bits.get(coord)
    if extra is not None:
        if extra.code != code:
            raise DtcGroupEnableError(
                f"{rom}[{index}]: extra_excluded_bits {coord} expected {extra.code}, found {code}"
            )
        seen_extra.add(coord)
        return True, f"EXCLUDED ({extra.code} bit {bit}): {extra.reason}"
    return False, None


def _partition_descriptors_by_byte(
    rom: str,
    descriptors: Sequence[tuple[int, int, int, str]],
    pol: DtcGroupEnablePolicy,
    lp: LayoutDtcPolicy,
    ecm_titles: Mapping[str, str],
) -> tuple[dict[int, list[tuple[int, int, str]]], dict[int, list[str]]]:
    by_byte: dict[int, list[tuple[int, int, str]]] = {}
    excluded_by_byte: dict[int, list[str]] = {}
    hard_block_codes = {rule.code for rule in pol.hard_blocks.values()}
    seen_extra: set[tuple[int, int]] = set()
    for index, byte_off, bit, code in descriptors:
        if code not in ecm_titles:
            raise DtcGroupEnableError(f"{rom}[{index}]: {code} missing from vq-dtc-catalog.json")
        excluded, note = _exclusion_note_for_descriptor(
            rom,
            index,
            (byte_off, bit),
            code,
            pol=pol,
            lp=lp,
            hard_block_codes=hard_block_codes,
            seen_extra=seen_extra,
        )
        if excluded:
            if note is not None:
                excluded_by_byte.setdefault(byte_off, []).append(note)
            continue
        by_byte.setdefault(byte_off, []).append((index, bit, code))
    missing_extra = sorted(set(lp.extra_excluded_bits) - seen_extra)
    if missing_extra:
        raise DtcGroupEnableError(
            f"{rom} ({lp.layout}): extra_excluded_bits coords absent from ROM: {missing_extra}"
        )
    return by_byte, excluded_by_byte


def _build_byte_switch(  # noqa: PLR0913
    rom: str,
    byte_off: int,
    raw_items: Sequence[tuple[int, int, str]],
    *,
    lp: LayoutDtcPolicy,
    pol: DtcGroupEnablePolicy,
    ecm_titles: Mapping[str, str],
    master_notes_map: Mapping[tuple[int, int], Sequence[str]],
    excluded_reasons: Sequence[str],
) -> dict[str, Any]:
    items = sorted(raw_items, key=lambda item: item[1])
    address = lp.group_enable_start + byte_off
    code_counts: dict[str, int] = {}
    for _idx, _bit, code in items:
        code_counts[code] = code_counts.get(code, 0) + 1

    bits: list[dict[str, Any]] = []
    warn_reasons: list[str] = []
    master_notes: list[str] = []
    seen_reasons: set[str] = set()
    for idx, bit, code in items:
        coord = (byte_off, bit)
        title = ecm_titles[code]
        label = f"{code} - {title} [idx {idx}]" if code_counts[code] > 1 else f"{code} - {title}"
        warn = pol.warns.get(coord)
        if warn is not None and _warn_applies(warn, lp):
            if warn.code != code:
                raise DtcGroupEnableError(
                    f"{rom}[{idx}]: warn {coord} expected {warn.code}, found {code}"
                )
            label = f"{label} [{warn.tag}]"
            if warn.reason not in seen_reasons:
                seen_reasons.add(warn.reason)
                warn_reasons.append(f"WARNING: {warn.reason}")
        controlled = master_notes_map.get(coord)
        if controlled is not None:
            master_notes.append(
                f"Master bit {code} (bit {bit}) also controls untested slot(s): "
                f"{', '.join(sorted(controlled))}."
            )
        bits.append({"name": label, "position": bit})

    unique_codes = sorted({code for _idx, _bit, code in items})
    name = f"DTC Monitor Enable +0x{byte_off:02X} ({', '.join(unique_codes)})"
    description = _build_byte_description(
        byte_off,
        master_notes=master_notes,
        warn_reasons=warn_reasons,
        excluded_reasons=excluded_reasons,
    )
    return {
        "name": name,
        "category": definition_model_switches.DTC_CATEGORY,
        "address": f"0x{address:X}",
        "storage": "uint8",
        "endian": "big",
        "description": description,
        "bit": bits,
    }


def build_dtc_bitwise_switches(
    rom: str,
    image: romkit.Image,
    *,
    layout_id: str | None = None,
    policy: DtcGroupEnablePolicy | None = None,
    titles: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build pure native OEM ``group_enable`` ``BitwiseSwitch`` definitions for ``rom``."""
    pol = load_policy() if policy is None else policy
    ecm_titles = load_ecm_dtc_titles() if titles is None else titles
    resolved_layout = (
        layout_id
        if layout_id is not None
        else build_rom_defs_sharding.load_rom_layout_map().get(rom)
    )
    if resolved_layout is None or resolved_layout not in pol.layouts:
        raise DtcGroupEnableError(f"{rom}: layout {resolved_layout!r} missing from DTC policy")
    lp = pol.layouts[resolved_layout]
    descriptors = _extract_layout_descriptors(rom, image.data, lp)
    present_coords = {(byte_off, bit) for _idx, byte_off, bit, _code in descriptors}
    master_notes_map = _master_notes_by_coord(pol, present_coords)
    by_byte, excluded_by_byte = _partition_descriptors_by_byte(
        rom, descriptors, pol, lp, ecm_titles
    )
    return [
        _build_byte_switch(
            rom,
            byte_off,
            by_byte[byte_off],
            lp=lp,
            pol=pol,
            ecm_titles=ecm_titles,
            master_notes_map=master_notes_map,
            excluded_reasons=excluded_by_byte.get(byte_off, ()),
        )
        for byte_off in sorted(by_byte)
    ]


def check_all_roms() -> tuple[int, int, int]:
    """Validate ``group_enable`` DTC policy across all 34 layouts and all active ROMs."""
    pol = load_policy()
    titles = load_ecm_dtc_titles()
    rom_to_layout = build_rom_defs_sharding.load_rom_layout_map()
    active_roms = sorted(
        str(row["rom"])
        for row in romkit.registry()
        if bool(row.get("rom")) and ((row.get("stage") or "").strip() or "active") != "parked"
    )
    active_layouts = {rom_to_layout[rom] for rom in active_roms}
    if set(pol.layouts) != active_layouts:
        raise DtcGroupEnableError(
            f"policy layouts {sorted(pol.layouts)} != active layouts {sorted(active_layouts)}"
        )

    hard_block_codes = {rule.code for rule in pol.hard_blocks.values()}
    canonical_switches_by_layout: dict[str, list[dict[str, Any]]] = {}
    total_bits = 0
    for layout_id, lp in sorted(pol.layouts.items()):
        img = romkit.load(lp.rom)
        switches = build_dtc_bitwise_switches(
            lp.rom, img, layout_id=layout_id, policy=pol, titles=titles
        )
        for sw in switches:
            for bit in sw["bit"]:
                code = str(bit["name"]).split(" ", 1)[0]
                if code in hard_block_codes:
                    raise DtcGroupEnableError(
                        f"{lp.rom}: hard-blocked {code} leaked into {sw['name']}"
                    )
            names = [bit["name"] for bit in sw["bit"]]
            if len(names) != len(set(names)):
                raise DtcGroupEnableError(f"{lp.rom}: duplicate bit names in {sw['name']}")
            total_bits += len(names)
        canonical_switches_by_layout[layout_id] = switches

    for rom in active_roms:
        layout_id = rom_to_layout[rom]
        if rom == pol.layouts[layout_id].rom:
            continue
        img = romkit.load(rom)
        sib_switches = build_dtc_bitwise_switches(
            rom, img, layout_id=layout_id, policy=pol, titles=titles
        )
        if sib_switches != canonical_switches_by_layout[layout_id]:
            raise DtcGroupEnableError(
                f"{rom} ({layout_id}): exact-code sibling DTC BitwiseSwitch differs from canonical"
            )
    return len(pol.layouts), len(active_roms), total_bits


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate 34-layout group_enable policy across all active ROMs",
    )
    parser.parse_args(argv)
    try:
        layouts, roms, total_bits = check_all_roms()
    except (DtcGroupEnableError, dtc_projection.DtcProjectionError, OSError, ValueError) as error:
        print(f"dtc group_enable: {error}", file=sys.stderr)
        return 1
    print(
        f"status=PASS layouts={layouts} active_roms={roms} canonical_publishable_bits={total_bits}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
