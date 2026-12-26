"""Build silicon-validated factory configuration ``BitwiseSwitch`` controls across all 34 layouts.

Consumes ``defs/registries/factory-config-switches.toml`` and emits safe
shared-byte ``BitwiseSwitch`` definitions (OBD / Emissions Monitor bits 7/2/1,
LTFT-in-Open-Loop bit 1, Dual Knock Sensor bit 3) while enforcing fail-closed
guards against locked unsafe bits and multi-byte option families.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from romcore import rom as romkit

from tools.mapkit import build_rom_defs_sharding, calibrator_descriptions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "defs" / "registries" / "factory-config-switches.toml"

_REQUIRED_LAYOUT_FIELDS = (
    "developer_immobilizer",
    "cruise_control_switch",
    "obd_monitor_config",
    "ltft_in_ol_flags",
    "knock_sensor_config",
    "vehicle_global_feature_option_flags",
    "drivetrain_vdc_and_etc_option_flags",
    "can_body_and_electrical_option_flags",
)
_VALID_CRUISE_STOCK = frozenset({0x00, 0x2B, 0x3B, 0x49})
_VALID_OBD_STOCK = frozenset({0x28, 0x2A, 0xAE})
_VALID_LTFT_OL_STOCK = frozenset({0x33, 0x51, 0x53})
_VALID_KNOCK_CFG_STOCK = frozenset({0x82, 0x8A, 0xBA})
_VALID_AT_MT_STOCK = frozenset({0x18, 0x80})
_VALID_VDC_STOCK = frozenset({0x00, 0x23, 0x63})


class FactorySwitchError(ValueError):
    """Raised when ``factory-config-switches.toml`` fails stock or safety validation."""


@dataclass(frozen=True)
class BitSpec:
    position: int
    name: str


@dataclass(frozen=True)
class BitwiseControlSpec:
    slug: str
    name: str
    category: str
    field: str
    description: str
    locked_bits: frozenset[int]
    bits: tuple[BitSpec, ...]


@dataclass(frozen=True)
class LayoutFactorySwitches:
    layout: str
    rom: str
    mcu: str
    addresses: Mapping[str, int]


@dataclass(frozen=True)
class FactorySwitchRegistry:
    controls: tuple[BitwiseControlSpec, ...]
    layouts: Mapping[str, LayoutFactorySwitches]


def _parse_control(raw: Mapping[str, Any]) -> BitwiseControlSpec:
    slug = str(raw["slug"]).strip()
    name = str(raw["name"]).strip()
    category = str(raw["category"]).strip()
    field = str(raw["field"]).strip()
    description = str(raw["description"]).strip()
    if not (slug and name and category and field and description):
        raise FactorySwitchError(f"control {slug!r} has empty required text field")
    violations = calibrator_descriptions.find_hygiene_violations(description)
    if violations:
        raise FactorySwitchError(
            f"control {slug!r} description contains forbidden RE tokens: {violations}"
        )
    locked = frozenset(int(b) for b in raw.get("locked_bits", ()))
    raw_bits = raw.get("bits") or ()
    if not raw_bits:
        raise FactorySwitchError(f"control {slug!r} declares no bits")
    bits: list[BitSpec] = []
    seen_pos: set[int] = set()
    seen_names: set[str] = set()
    for item in raw_bits:
        pos = int(item["position"])
        bname = str(item["name"]).strip()
        if not 0 <= pos <= 7:
            raise FactorySwitchError(f"control {slug!r}: invalid bit position {pos}")
        if pos in locked:
            raise FactorySwitchError(f"control {slug!r}: bit {pos} is in locked_bits")
        if pos in seen_pos or bname in seen_names or not bname:
            raise FactorySwitchError(f"control {slug!r}: duplicate or empty bit {pos}/{bname!r}")
        seen_pos.add(pos)
        seen_names.add(bname)
        bits.append(BitSpec(position=pos, name=bname))
    return BitwiseControlSpec(
        slug=slug,
        name=name,
        category=category,
        field=field,
        description=description,
        locked_bits=locked,
        bits=tuple(bits),
    )


@cache
def load_registry(path: Path = REGISTRY_PATH) -> FactorySwitchRegistry:
    """Load and validate ``defs/registries/factory-config-switches.toml``."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != 1:
        raise FactorySwitchError(f"{path}: unsupported schema_version")
    controls = tuple(_parse_control(item) for item in raw.get("bitwise_control") or ())
    if not controls:
        raise FactorySwitchError(f"{path}: missing [[bitwise_control]] definitions")
    raw_layouts = raw.get("layout") or {}
    if not isinstance(raw_layouts, dict) or not raw_layouts:
        raise FactorySwitchError(f"{path}: missing [layout.*] entries")

    layouts: dict[str, LayoutFactorySwitches] = {}
    for lid, entry in sorted(raw_layouts.items()):
        rom = str(entry["rom"]).strip()
        mcu = str(entry["mcu"]).strip()
        addrs: dict[str, int] = {}
        for key, val in entry.items():
            if key in ("rom", "mcu"):
                continue
            if type(val) is not int or not 0x8200 <= val < 0x20000:
                raise FactorySwitchError(f"{lid}.{key}: invalid calibration address {val!r}")
            addrs[str(key)] = val
        missing = [f for f in _REQUIRED_LAYOUT_FIELDS if f not in addrs]
        if missing:
            raise FactorySwitchError(f"{lid}: missing required option-byte fields {missing}")
        layouts[str(lid)] = LayoutFactorySwitches(
            layout=str(lid), rom=rom, mcu=mcu, addresses=addrs
        )
    return FactorySwitchRegistry(controls=controls, layouts=layouts)


def build_factory_bitwise_switches(
    rom: str,
    image: romkit.Image,
    *,
    layout_id: str | None = None,
    registry: FactorySwitchRegistry | None = None,
) -> list[dict[str, Any]]:
    """Build safe factory configuration ``BitwiseSwitch`` entries for ``rom``."""
    reg = load_registry() if registry is None else registry
    resolved_layout = (
        layout_id
        if layout_id is not None
        else build_rom_defs_sharding.load_rom_layout_map().get(rom)
    )
    if resolved_layout is None or resolved_layout not in reg.layouts:
        raise FactorySwitchError(f"{rom}: layout {resolved_layout!r} absent from factory registry")
    lp = reg.layouts[resolved_layout]
    data = image.data
    if data[lp.addresses["developer_immobilizer"]] != 0x01:
        raise FactorySwitchError(f"{rom}: developer_immobilizer stock byte != 0x01")
    if data[lp.addresses["cruise_control_switch"]] not in _VALID_CRUISE_STOCK:
        raise FactorySwitchError(
            f"{rom}: cruise_control_switch byte {data[lp.addresses['cruise_control_switch']]:#x} "
            "outside verified factory set"
        )
    if data[lp.addresses["obd_monitor_config"]] not in _VALID_OBD_STOCK:
        raise FactorySwitchError(
            f"{rom}: obd_monitor_config byte {data[lp.addresses['obd_monitor_config']]:#x} "
            "outside verified factory set"
        )
    if data[lp.addresses["ltft_in_ol_flags"]] not in _VALID_LTFT_OL_STOCK:
        raise FactorySwitchError(
            f"{rom}: ltft_in_ol_flags byte {data[lp.addresses['ltft_in_ol_flags']]:#x} "
            "outside verified factory set"
        )
    if data[lp.addresses["knock_sensor_config"]] not in _VALID_KNOCK_CFG_STOCK:
        raise FactorySwitchError(
            f"{rom}: knock_sensor_config byte {data[lp.addresses['knock_sensor_config']]:#x} "
            "outside verified factory set"
        )

    out: list[dict[str, Any]] = []
    for ctrl in reg.controls:
        addr = lp.addresses[ctrl.field]
        out.append(
            {
                "name": ctrl.name,
                "category": ctrl.category,
                "address": f"0x{addr:X}",
                "storage": "uint8",
                "endian": "big",
                "description": ctrl.description,
                "bit": [{"name": b.name, "position": b.position} for b in ctrl.bits],
            }
        )
    return out


def check_all_roms() -> tuple[int, int, int]:
    """Validate factory configuration switch addresses and stock bytes across all active ROMs."""
    reg = load_registry()
    rom_to_layout = build_rom_defs_sharding.load_rom_layout_map()
    active_roms = sorted(
        str(row["rom"])
        for row in romkit.registry()
        if bool(row.get("rom")) and ((row.get("stage") or "").strip() or "active") != "parked"
    )
    active_layouts = {rom_to_layout[rom] for rom in active_roms}
    if set(reg.layouts) != active_layouts:
        raise FactorySwitchError(
            f"factory switch layouts {sorted(reg.layouts)} != "
            f"active layouts {sorted(active_layouts)}"
        )

    for rom in active_roms:
        lid = rom_to_layout[rom]
        lp = reg.layouts[lid]
        img = romkit.load(rom)
        data = img.data
        if data[lp.addresses["vehicle_global_feature_option_flags"]] not in _VALID_AT_MT_STOCK:
            raise FactorySwitchError(
                f"{rom} ({lid}): AT/MT byte "
                f"{data[lp.addresses['vehicle_global_feature_option_flags']]:#x} unexpected"
            )
        if data[lp.addresses["drivetrain_vdc_and_etc_option_flags"]] not in _VALID_VDC_STOCK:
            raise FactorySwitchError(
                f"{rom} ({lid}): VDC/4WD byte "
                f"{data[lp.addresses['drivetrain_vdc_and_etc_option_flags']]:#x} unexpected"
            )
        switches = build_factory_bitwise_switches(rom, img, layout_id=lid, registry=reg)
        if len(switches) != len(reg.controls):
            raise FactorySwitchError(f"{rom}: unexpected switch count {len(switches)}")
    return len(reg.layouts), len(active_roms), len(reg.controls)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate 34-layout factory configuration switches across all active ROMs",
    )
    parser.parse_args(argv)
    try:
        layouts, roms, controls = check_all_roms()
    except (FactorySwitchError, OSError, ValueError) as error:
        print(f"factory switches: {error}", file=sys.stderr)
        return 1
    print(f"status=PASS layouts={layouts} active_roms={roms} bitwise_controls={controls}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
