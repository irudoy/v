"""Multi-layout CAN 0x2C / 0x23 RAM watch catalog across 9 verified SH7058/SH7059 layouts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nulz_telemetry import (
    BitmaskCodec,
    ChannelDef,
    DynamicBinding,
    DynamicSignalCatalog,
    DynamicSignalDef,
    DynamicWatchPreset,
    EnumCodec,
    LinearCodec,
    PackedCodec,
    ValueCodec,
)

from .protocols_ncs_dids import NISSAN_NCS_STANDARD_DIDS

SH7058_RAM_WINDOW: tuple[int, int] = (0xFFFF0000, 0xFFFFBFFF)
SH7059_RAM_WINDOW: tuple[int, int] = (0xFFFE8000, 0xFFFFBFFF)
SH705X_ONCHIP_RAM_MAX = 0xFFFFBFFF
_DISPLAY_UNITS: dict[str, str] = {"percent": "%", "ratio": "", "count": "cnt"}
_LAYOUT_ROM_IDS: dict[str, tuple[str, ...]] = {
    "7mfk": ("JK08A", "JK00A", "JK03A", "JK03B"),
}


@dataclass(frozen=True)
class WatchLayoutProfile:
    """MCU RAM window and ROM identity mapping for one CAN 0x2C watch layout."""

    layout: str
    canonical_rom: str
    rom_ids: tuple[str, ...]
    mcu: str
    engine: str
    ram_window: tuple[int, int]


NCS_WATCH_LAYOUT_PROFILES: dict[str, WatchLayoutProfile] = {
    "7mfk": WatchLayoutProfile(
        "7mfk", "JK08A", ("JK08A", "JK00A", "JK03A", "JK03B"), "SH7058", "VQ25HR", SH7058_RAM_WINDOW
    ),
    "jk00c": WatchLayoutProfile(
        "jk00c", "JK00C", ("JK00C",), "SH7058", "VQ35HR", SH7058_RAM_WINDOW
    ),
    "jk00d": WatchLayoutProfile(
        "jk00d", "JK00D", ("JK00D",), "SH7058", "VQ35HR", SH7058_RAM_WINDOW
    ),
    "jk71b": WatchLayoutProfile(
        "jk71b", "JK71B", ("JK71B",), "SH7058", "VQ37VHR", SH7058_RAM_WINDOW
    ),
    "jk75c": WatchLayoutProfile(
        "jk75c", "JK75C", ("JK75C",), "SH7058", "VQ37VHR", SH7058_RAM_WINDOW
    ),
    "jk78c": WatchLayoutProfile(
        "jk78c", "JK78C", ("JK78C",), "SH7058", "VQ37VHR", SH7058_RAM_WINDOW
    ),
    "1nd": WatchLayoutProfile(
        "1nd", "1ND0A", ("1ND0A", "1ND3B", "JU66B"), "SH7059", "VQ37VHR", SH7059_RAM_WINDOW
    ),
    "1me3b": WatchLayoutProfile(
        "1me3b", "1ME3B", ("1ME3B",), "SH7059", "VQ37VHR", SH7059_RAM_WINDOW
    ),
    "1ek7a": WatchLayoutProfile(
        "1ek7a", "1EK7A", ("1EK7A",), "SH7059", "VQ37VHR", SH7059_RAM_WINDOW
    ),
}

_LAYOUT_ORDER: tuple[str, ...] = (
    "7mfk",
    "jk00c",
    "jk00d",
    "jk71b",
    "jk75c",
    "jk78c",
    "1nd",
    "1me3b",
    "1ek7a",
)

# Silicon-verified SID 0x22 backing RAM addresses across the 9 layouts in _LAYOUT_ORDER.
# Metadata (label, group, unit, digits, width, signed, scale, offset) comes from protocols_ncs_dids.
_RAM_ADDR_TABLE = """
rpm|FFFF11F4,FFFF1206,FFFF1206,FFFF11E0,FFFF11E0,FFFF11E0,FFFE81EE,FFFE81D6,FFFE81FC
coolant|FFFF1079,FFFF107F,FFFF107F,FFFF106F,FFFF106F,FFFF106F,FFFE8079,FFFE8079,FFFE809D
vss|FFFF118E,FFFF119A,FFFF119A,FFFF117C,FFFF117C,FFFF117C,FFFE8184,FFFE816C,FFFE8192
battery_voltage|FFFF1188,FFFF1193,FFFF1193,FFFF1174,FFFF1174,FFFF1174,FFFE817C,FFFE8164,FFFE818A
iat|FFFF2837,FFFF28D6,FFFF28EA,FFFF26E2,FFFF26FA,FFFF278A,FFFE98AA,FFFE9928,FFFE9972
ignition_timing|FFFF2022,FFFF11F5,FFFF11F5,FFFF11CF,FFFF11CF,FFFF11CF,FFFE81DD,FFFE81C3,FFFE81E7
stft_b1|FFFF22DC,FFFF2350,FFFF2358,FFFF2194,FFFF21A4,FFFF2238,FFFE92E0,FFFE92AC,FFFE92A8
stft_b2|FFFF22DE,FFFF2352,FFFF235A,FFFF2196,FFFF21A6,FFFF223A,FFFE92E2,FFFE92AE,FFFE92AA
ltft_b1|FFFF2302,FFFF2376,FFFF237E,FFFF21B6,FFFF21C6,FFFF225A,FFFE9302,FFFE92CC,FFFE92C8
ltft_b2|FFFF2304,FFFF2378,FFFF2380,FFFF21B8,FFFF21C8,FFFF225C,FFFE9304,FFFE92CE,FFFE92CA
exhaust_cvtc_b1|FFFF231E,FFFF2392,FFFF239A,FFFF226A,FFFF227A,FFFF230C,FFFE93C3,FFFE9393,FFFE9397
exhaust_cvtc_b2|FFFF231F,FFFF2393,FFFF239B,FFFF226B,FFFF227B,FFFF230D,FFFE93C4,FFFE9394,FFFE9398
exhaust_cvtc_target|FFFF2321,FFFF2395,FFFF239D,FFFF2270,FFFF2280,FFFF2312,FFFE93CA,FFFE939A,FFFE939E
maf_total|FFFF3852,FFFF396E,FFFF3982,FFFF39D2,FFFF39FA,FFFF3A9A,FFFEAD0A,FFFEAE4E,FFFEB186
exhaust_vtc_duty_b1|FFFF1AAC,FFFF1B04,FFFF1B0C,FFFF19E4,FFFF19F4,FFFF1A88,FFFE8B10,FFFE8AA4,FFFE8AAC
exhaust_vtc_duty_b2|FFFF1AAE,FFFF1B06,FFFF1B0E,FFFF19E6,FFFF19F6,FFFF1A8A,FFFE8B12,FFFE8AA6,FFFE8AAE
maf_voltage_b1|FFFF101C,FFFF1024,FFFF1024,FFFF1024,FFFF1024,FFFF1024,FFFE8024,FFFE8024,FFFE8028
maf_voltage_b2|FFFF101E,FFFF1026,FFFF1026,FFFF1026,FFFF1026,FFFF1026,FFFE8026,FFFE8026,FFFE802A
inj_pulse_b1|FFFF233C,FFFF23B0,FFFF23B8,FFFF21E8,FFFF21F8,FFFF228A,FFFE933A,FFFE930A,FFFE9306
inj_pulse_b2|FFFF233E,FFFF23B2,FFFF23BA,FFFF21EA,FFFF21FA,FFFF228C,FFFE933C,FFFE930C,FFFE9308
bfs|FFFF1026,FFFF102E,FFFF102E,FFFF102E,FFFF102E,FFFF102E,FFFE802E,FFFE802E,FFFE8032
app_voltage_1|FFFF27A2,FFFF283A,FFFF284E,FFFF2652,FFFF2666,FFFF26F6,FFFE980A,FFFE9834,FFFE9870
app_voltage_2|FFFF27A6,FFFF283E,FFFF2852,FFFF2656,FFFF266A,FFFF26FA,FFFE980E,FFFE9838,FFFE9874
tps_1_voltage_b1|FFFF285A,FFFF28F8,FFFF290C,FFFF2702,FFFF271A,FFFF27AA,FFFE98CA,FFFE9948,FFFE9994
tps_2_voltage_b1|FFFF2862,FFFF2900,FFFF2914,FFFF270A,FFFF2722,FFFF27B2,FFFE98D2,FFFE9950,FFFE999C
tps_1_voltage_b2|FFFF285C,FFFF28FA,FFFF290E,FFFF2704,FFFF271C,FFFF27AC,FFFE98CC,FFFE994A,FFFE9996
tps_2_voltage_b2|FFFF2864,FFFF2902,FFFF2916,FFFF270C,FFFF2724,FFFF27B4,FFFE98D4,FFFE9952,FFFE999E
afr_sensor_voltage_b1|FFFF2780,FFFF2818,FFFF282C,FFFF2634,FFFF2648,FFFF26D8,FFFE97E6,FFFE9810,FFFE984A
afr_sensor_voltage_b2|FFFF2782,FFFF281A,FFFF282E,FFFF2636,FFFF264A,FFFF26DA,FFFE97E8,FFFE9812,FFFE984C
ho2s2_voltage_b1|FFFF118C,FFFF1196,FFFF1196,FFFF1178,FFFF1178,FFFF1178,FFFE8180,FFFE8168,FFFE818E
ho2s2_voltage_b2|FFFF118D,FFFF1197,FFFF1197,FFFF1179,FFFF1179,FFFF1179,FFFE8181,FFFE8169,FFFE818F
oil_temp|FFFF2876,FFFF2914,FFFF2928,FFFF1171,FFFF1171,FFFF1171,FFFE8179,FFFE8161,FFFE8187
fuel_temp|FFFF1074,FFFF107B,FFFF107B,FFFF106B,FFFF106B,FFFF106B,FFFE8075,FFFE8075,FFFE8099
calculated_load|FFFF40E6,FFFF4262,FFFF4276,FFFF4350,FFFF4378,FFFF4420,FFFEB716,FFFEB86C,FFFEBBEC
intake_vtc_duty_b1|FFFF23B4,FFFF2430,FFFF2438,FFFF2266,FFFF2276,FFFF2308,FFFE93BF,FFFE938F,FFFE9393
intake_vtc_duty_b2|FFFF23B5,FFFF2431,FFFF2439,FFFF2267,FFFF2277,FFFF2309,FFFE93C0,FFFE9390,FFFE9394
afr_heater_duty_b1|FFFF3A2A,FFFF3B46,FFFF3B5A,FFFF3BC4,FFFF3BEC,FFFF3C8C,FFFEAEFC,FFFEB040,FFFEB37C
afr_heater_duty_b2|FFFF3A2B,FFFF3B47,FFFF3B5B,FFFF3BC5,FFFF3BED,FFFF3C8D,FFFEAEFD,FFFEB041,FFFEB37D
fan_duty|FFFF2366,FFFF23DB,FFFF23E3,FFFF2213,FFFF2223,FFFF22B5,FFFE9365,FFFE9335,FFFE9331
alt_duty|FFFF2332,FFFF23A6,FFFF23AE,FFFF21E0,FFFF21F0,FFFF2284,FFFE9332,FFFE9301,FFFE92FD
ac_evap_temp|FFFF1F1B,FFFF1F87,FFFF1F8F,FFFF1DCF,FFFF1DDF,FFFF1E73,FFFE8F0B,FFFE8EB3,FFFE8EAF
ac_evap_target_temp|FFFF1FA6,FFFF2016,FFFF201E,FFFF1E58,FFFF1E68,FFFF1EFC,FFFE8F94,FFFE8F48,FFFE8F44
ac_pressure_voltage|FFFF1006,FFFF100E,FFFF100E,FFFF100E,FFFF100E,FFFF100E,FFFE800E,FFFE800E,FFFE800E
vss_hires|FFFF1152,FFFF115E,FFFF115E,FFFF113E,FFFF113E,FFFF113E,FFFE8146,FFFE8134,FFFE8158
mil_distance|FFFF5604,FFFF5684,FFFF5698,FFFF5A4C,FFFF5A88,FFFF5B98,FFFECF94,FFFED090,FFFED5E8
evap_purge_duty|FFFF235A,FFFF23CE,FFFF23D6,FFFF2206,FFFF2216,FFFF22A8,FFFE9358,FFFE9328,FFFE9324
battery_current_voltage|FFFF1128,FFFF1134,FFFF1134,FFFF1112,FFFF1112,FFFF1112,FFFE8118,FFFE810C,FFFE8130
intake_cvtc_b1_hr|FFFF23B6,FFFF2432,FFFF243A,FFFF2268,FFFF2278,FFFF230A,FFFE93C1,FFFE9391,FFFE9395
intake_cvtc_b2_hr|FFFF23B7,FFFF2433,FFFF243B,FFFF2269,FFFF2279,FFFF230B,FFFE93C2,FFFE9392,FFFE9396
intake_cvtc_b1_vhr|,,,FFFF226C,FFFF227C,FFFF230E,FFFE93C6,FFFE9396,FFFE939A
intake_cvtc_b2_vhr|,,,FFFF226E,FFFF227E,FFFF2310,FFFE93C8,FFFE9398,FFFE939C
vvel_pos_voltage_b1|,,,FFFF41F4,FFFF421C,FFFF42C0,FFFEB598,FFFEB6E8,FFFEBA4A
vvel_pos_voltage_b2|,,,FFFF41F6,FFFF421E,FFFF42C2,FFFEB59A,FFFEB6EA,FFFEBA4C
vvel_timing_b1|,,,FFFF26CA,FFFF26DE,FFFF276E,FFFE988E,FFFE990C,FFFE9956
vvel_timing_b2|,,,FFFF26CC,FFFF26E0,FFFF2770,FFFE9890,FFFE990E,FFFE9958
vvel_learn_voltage_b1|,,,FFFF4230,FFFF4258,FFFF42FC,FFFEB5DE,FFFEB722,FFFEBA9A
vvel_learn_voltage_b2|,,,FFFF4234,FFFF425C,FFFF4300,FFFEB5E2,FFFEB726,FFFEBA9E
map_sensor_voltage|FFFF16D2,FFFF171C,FFFF1720,FFFF1652,FFFF1662,FFFF16E0,FFFE8732,FFFEB8AA,FFFEBC2E
baro_sensor_voltage|FFFF4544,FFFF4710,FFFF4724,FFFF47CC,FFFF4804,FFFF48BC,FFFEBC54,FFFEBDCC,FFFEC190
brake_booster_pressure_voltage|FFFF3638,FFFF3730,FFFF3744,FFFF3794,FFFF37BC,FFFF385C,FFFEB5C4,FFFEB708,FFFEBA76
ascd_vss|FFFF3544,FFFF364C,FFFF3660,FFFF36A4,FFFF36CC,FFFF376C,FFFEA99C,FFFEAAC4,FFFEADE0
ascd_set_speed|FFFF3554,FFFF365C,FFFF3670,FFFF36B4,FFFF36DC,FFFF377C,FFFEA9AC,FFFEAAD4,FFFEADF0
asl_target_speed|,,,,,,FFFEA660,FFFEA746,FFFEA9F6
fuel_level_voltage|FFFF981C,FFFF982C,FFFF982C,FFFF9858,FFFF9858,FFFF9750,FFFEEA30,FFFEEA60,FFFEE958
evap_pressure_voltage|FFFF1144,FFFF1150,FFFF1150,FFFF1130,FFFF1130,FFFF1130,FFFE8138,FFFE8128,FFFE814C
battery_temp_voltage|,,,,,,FFFE811C,FFFE8110,FFFE8134
etc_stuck_count_b1|,,,,,,,,FFFED6A6
etc_stuck_count_b2|,,,,,,,,FFFED6A7
ws_ign_timing_offset|FFFF564C,FFFF56C4,FFFF56D8,FFFF5A98,FFFF5AD4,FFFF5BE4,FFFECFE8,FFFED0E8,FFFED670
ws_idle_rpm_offset|FFFF5690,FFFF57E6,FFFF57FA,FFFF5BBA,FFFF5BF6,FFFF5D06,FFFED10A,FFFED214,FFFED7D0
af_adj_b1|FFFF45A0,FFFF4774,FFFF4788,FFFF4816,FFFF4852,FFFF490A,FFFEBCA2,FFFEBDFA,FFFEC1DA
af_adj_b2|FFFF45A2,FFFF4776,FFFF478A,FFFF4818,FFFF4854,FFFF490C,FFFEBCA4,FFFEBDFC,FFFEC1DC
""".strip()


def _parse_ram_addr_table() -> dict[str, tuple[int | None, ...]]:
    out: dict[str, tuple[int | None, ...]] = {}
    for line in _RAM_ADDR_TABLE.splitlines():
        key, raw_addrs = line.split("|", 1)
        out[key] = tuple(int(tok, 16) if tok else None for tok in raw_addrs.split(","))
    return out


_RAM_ADDRS_BY_KEY: dict[str, tuple[int | None, ...]] = _parse_ram_addr_table()


def _rom_matches(rom_val: str, rom_ids: tuple[str, ...]) -> bool:
    rv = rom_val.strip().lower()
    if not rv:
        return False
    tail = rv.rsplit("-", 1)[-1]
    for raw_allowed in rom_ids:
        allowed = raw_allowed.lower()
        if allowed in (rv, tail):
            return True
        if len(allowed) >= 4 and tail.endswith(allowed) and len(tail) <= len(allowed) + 2:
            return True
    return False


def resolve_ncs_watch_layout(ecu_identity: Mapping[str, Any] | None) -> WatchLayoutProfile | None:
    """Resolve ``ecu_identity`` (layout/ecu_family/rom_id/cal_id) to one of 9 watch layouts."""
    if ecu_identity is None or not ecu_identity:
        return None
    layout_val = (
        str(ecu_identity.get("layout") or ecu_identity.get("ecu_family") or "").strip().lower()
    )
    rom_val = str(ecu_identity.get("rom_id") or ecu_identity.get("cal_id") or "").strip()
    if layout_val:
        prof = NCS_WATCH_LAYOUT_PROFILES.get(layout_val)
        if prof is None:
            return None
        if rom_val and not _rom_matches(rom_val, prof.rom_ids):
            return None
        return prof
    if rom_val:
        for prof in NCS_WATCH_LAYOUT_PROFILES.values():
            if _rom_matches(rom_val, prof.rom_ids):
                return prof
    return None


def build_ncs_layout_watch_catalog(layout: str) -> DynamicSignalCatalog | None:
    """Build a ``DynamicSignalCatalog`` for one of the 9 silicon-verified watch layouts."""
    prof = NCS_WATCH_LAYOUT_PROFILES.get(layout.strip().lower())
    if prof is None:
        return None
    lay_idx = _LAYOUT_ORDER.index(prof.layout)
    lo, hi = prof.ram_window
    sigs: list[DynamicSignalDef] = []
    for spec in NISSAN_NCS_STANDARD_DIDS:
        addrs = _RAM_ADDRS_BY_KEY.get(spec.key)
        if addrs is None:
            continue
        addr = addrs[lay_idx]
        if addr is None or addr < lo or (addr + spec.length - 1) > hi:
            continue
        grp = spec.group.removeprefix("Nissan NCS / ")
        codec = (
            LinearCodec(factor=-1.0, offset=110.0)
            if spec.did == 0x110A
            else LinearCodec(factor=spec.scale, offset=spec.offset)
        )
        ch = ChannelDef(
            key=spec.key,
            label=spec.label,
            unit=spec.unit,
            group=grp,
            digits=spec.digits,
            kind="numeric",
        )
        sigs.append(
            DynamicSignalDef(
                channel=ch,
                codec=codec,
                binding=DynamicBinding(
                    kind="ram",
                    address=addr,
                    width=spec.length,
                    signed=spec.signed,
                    byte_order="big",
                ),
                read_safety="safe",
                origin="ecu_ram_sid22",
            )
        )
    return DynamicSignalCatalog(
        catalog_id=f"vq.ncs.{prof.layout}",
        ecu_families=(prof.layout,),
        rom_ids=prof.rom_ids,
        signals=tuple(sigs),
        presets=(),
    )


def parse_ram_window(
    raw_catalog: Mapping[str, Any] | None,
    *,
    default: tuple[int, int] = SH7058_RAM_WINDOW,
) -> tuple[int, int]:
    """Return inclusive ``(lo, hi)`` on-chip RAM bounds from a watch catalog."""
    if not isinstance(raw_catalog, Mapping):
        return default
    rw = raw_catalog.get("ram_window")
    if not isinstance(rw, Mapping):
        return default
    raw_start = rw.get("start")
    raw_end = rw.get("end")
    if raw_start is None or raw_end is None:
        return default
    start = int(raw_start, 0) if isinstance(raw_start, str) else int(raw_start)
    end_excl = int(raw_end, 0) if isinstance(raw_end, str) else int(raw_end)
    hi = min(end_excl - 1, SH705X_ONCHIP_RAM_MAX)
    if start < 0xFFFE0000 or hi < start:
        return default
    return (start, hi)


def catalog_matches_ecu(
    catalog: DynamicSignalCatalog,
    ecu_identity: Mapping[str, Any] | None,
) -> bool:
    """Return True when ``ecu_identity`` matches ``catalog`` families and ROM IDs."""
    if ecu_identity is None or not ecu_identity:
        return True
    layout_val = (
        str(ecu_identity.get("layout") or ecu_identity.get("ecu_family") or "").strip().lower()
    )
    rom_val = str(ecu_identity.get("rom_id") or ecu_identity.get("cal_id") or "").strip().lower()
    if not layout_val and not rom_val:
        return True
    allowed_fams = {f.lower() for f in catalog.ecu_families}
    if layout_val and layout_val not in allowed_fams:
        return False
    return not (rom_val and catalog.rom_ids and not _rom_matches(rom_val, catalog.rom_ids))


def _codec_from_watch_entry(entry: Mapping[str, Any]) -> ValueCodec:
    if "field" in entry and "bits" in entry:
        packed = entry["field"]
        sub_codec: ValueCodec
        if "values" in packed:
            sub_codec = EnumCodec(
                values=tuple((int(it["value"]), str(it["name"])) for it in packed["values"]),
                default="0x{raw:02X}",
            )
        else:
            conv = packed.get("conversion") or {}
            sub_codec = LinearCodec(
                factor=float(conv.get("factor", 1.0)),
                offset=float(conv.get("offset", 0.0)),
            )
        return PackedCodec(
            low=int(packed["low"]),
            high=int(packed["high"]),
            field_codec=sub_codec,
            bits=tuple((int(it["bit"]), str(it["name"])) for it in entry["bits"]),
        )
    if "values" in entry:
        return EnumCodec(
            values=tuple((int(it["value"]), str(it["name"])) for it in entry["values"]),
            default="0x{raw:02X}",
        )
    if "bits" in entry:
        return BitmaskCodec(
            bits=tuple((int(it["bit"]), str(it["name"])) for it in entry["bits"]),
            zero_label="NONE",
            separator=" | ",
        )
    conv = entry.get("conversion")
    if isinstance(conv, Mapping):
        return LinearCodec(
            factor=float(conv.get("factor", 1.0)),
            offset=float(conv.get("offset", 0.0)),
        )
    return LinearCodec(factor=1.0, offset=0.0)


def load_vq_watch_catalog(raw_catalog: Mapping[str, Any]) -> DynamicSignalCatalog:
    """Convert ``can-telemetry-watch-catalog.json`` into a ``DynamicSignalCatalog``."""
    layout = str(raw_catalog.get("layout") or "7mfk").strip()
    signals: list[DynamicSignalDef] = []
    signal_keys_present: set[str] = set()
    for item in raw_catalog.get("parameters", ()):
        if not isinstance(item, Mapping) or "name" not in item or "address" not in item:
            continue
        key = str(item["name"]).strip()
        raw_addr = item["address"]
        addr = int(raw_addr, 0) if isinstance(raw_addr, str) else int(raw_addr)
        width = int(item.get("width", 1))
        signed = bool(item.get("signed", False))
        codec = _codec_from_watch_entry(item)
        raw_unit = str(item.get("unit") or "")
        unit = _DISPLAY_UNITS.get(raw_unit, raw_unit)
        kind = codec.kind if codec.kind in ("enum", "bitmask", "packed") else "numeric"
        ch = ChannelDef(
            key=key,
            label=str(item.get("label") or key),
            unit=unit,
            group=str(item.get("group") or "Watch"),
            digits=int(item.get("digits", 0)),
            kind=kind,  # type: ignore[arg-type]
            description=str(item.get("description") or ""),
        )
        binding = DynamicBinding(
            kind="ram",
            address=addr,
            width=width,
            signed=signed,
            byte_order="big",
        )
        safety = "candidate" if bool(item.get("candidate", False)) else "safe"
        signals.append(
            DynamicSignalDef(
                channel=ch,
                codec=codec,
                binding=binding,
                read_safety=safety,
                origin=str(item.get("origin") or "ecu_ram"),
            )
        )
        signal_keys_present.add(key)

    presets: list[DynamicWatchPreset] = []
    for raw_preset in raw_catalog.get("presets", ()):
        if not isinstance(raw_preset, Mapping):
            continue
        pid = str(raw_preset.get("id") or "").strip()
        raw_slots = raw_preset.get("slots") or ()
        slots = tuple(
            str(s).strip()
            for s in raw_slots
            if str(s).strip() and str(s).strip() in signal_keys_present
        )
        if not pid or not slots:
            continue
        presets.append(
            DynamicWatchPreset(
                preset_id=pid,
                name=str(raw_preset.get("label") or pid).strip(),
                signal_keys=slots,
                description=str(raw_preset.get("description") or "").strip(),
                default_divider=int(raw_preset.get("divider", 1)),
            )
        )

    return DynamicSignalCatalog(
        catalog_id=f"vq.{layout}",
        ecu_families=(layout,),
        rom_ids=_LAYOUT_ROM_IDS.get(layout.lower(), ()),
        signals=tuple(signals),
        presets=tuple(presets),
    )


__all__ = [
    "NCS_WATCH_LAYOUT_PROFILES",
    "SH7058_RAM_WINDOW",
    "SH7059_RAM_WINDOW",
    "WatchLayoutProfile",
    "build_ncs_layout_watch_catalog",
    "catalog_matches_ecu",
    "load_vq_watch_catalog",
    "parse_ram_window",
    "resolve_ncs_watch_layout",
]
