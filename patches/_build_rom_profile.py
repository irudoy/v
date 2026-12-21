"""Strict TOML profile loading, validation, and rendering for build_rom."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

from patches import can_telemetry
from patches import launch_control
from patches import live_tuning
from patches import map_switching_cruise_free
from patches import map_switching_eeprom
from patches import rotational_idle
from patches._build_rom_types import (
    BuildError,
    LAUNCH_CONTROL_INTEGER_KEYS,
    LAUNCH_CONTROL_PROFILE_KEYS,
    LAUNCH_CONTROL_SLOT_KEYS,
    LIVE_TUNING_PROFILE_KEYS,
    MAP_SWITCHING_EEPROM_KEYS,
    MAP_SWITCHING_INTEGER_KEYS,
    MAP_SWITCHING_PROFILE_KEYS,
    PROFILE_OPTIONAL_ROOT_KEYS,
    PROFILE_REQUIRED_ROOT_KEYS,
    PROFILE_SCHEMA_VERSION,
    Profile,
    ROTATIONAL_IDLE_INTEGER_KEYS,
    ROTATIONAL_IDLE_PROFILE_KEYS,
    ROTATIONAL_IDLE_SLOT_KEYS,
    TELEMETRY_PROFILE_KEYS,
    _default_live_tuning_for_scope,
    _make_live_tuning_for_scope,
    _parse_enabled_maps,
    _require_exact_keys,
    _require_integer,
    _slot_values,
    sha256,
)


def load_profile(path):
    """Load one strict local TOML profile for the unified builder."""
    path = Path(path)
    try:
        raw_bytes = path.read_bytes()
    except OSError as error:
        raise BuildError(f"{path}: cannot load profile: {error}") from error
    return parse_profile(raw_bytes, path)


def parse_profile(raw_bytes, path):
    """Parse the bytes of one strict local TOML profile named by ``path``."""
    try:
        raw = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError) as error:
        raise BuildError(f"{path}: cannot load profile: {error}") from error

    if not isinstance(raw, dict):
        raise BuildError(f"{path}: expected a TOML table")
    missing = sorted(PROFILE_REQUIRED_ROOT_KEYS - set(raw))
    extra = sorted(
        set(raw) - PROFILE_REQUIRED_ROOT_KEYS - PROFILE_OPTIONAL_ROOT_KEYS
    )
    if missing or extra:
        raise BuildError(
            f"{path}: fields differ; missing={missing}; extra={extra}"
        )
    if (
        type(raw["schema_version"]) is not int
        or raw["schema_version"] != PROFILE_SCHEMA_VERSION
    ):
        raise BuildError(
            f"{path}: unsupported profile schema "
            f"{raw['schema_version']!r}; schema {PROFILE_SCHEMA_VERSION} "
            "states the launch RPM, speed threshold and soft width of every "
            "map and has no automatic conversion"
        )
    rom = raw["rom"]
    if not isinstance(rom, str) or not rom.strip():
        raise BuildError(f"{path}: rom must be a non-empty string")
    rom = rom.strip()
    rom = rom.lower() if rom.lower().startswith("sh") else rom.upper()
    name = raw["name"]
    if not isinstance(name, str) or not name.strip():
        raise BuildError(f"{path}: name must be a non-empty string")

    values = raw["launch_control"]
    if not isinstance(values, dict):
        raise BuildError(f"{path}: [launch_control] must be a TOML table")
    defaults = launch_control.Calibration()
    default_slot = launch_control.Slot()
    extra = sorted(set(values) - LAUNCH_CONTROL_PROFILE_KEYS)
    if extra:
        raise BuildError(f"{path} [launch_control]: unexpected keys {extra}")
    stat_mask = _parse_enabled_maps(
        values.get("stationary_enabled_maps", []), "stationary_enabled_maps", path
    )
    roll_mask = _parse_enabled_maps(
        values.get("rolling_enabled_maps", []), "rolling_enabled_maps", path
    )
    slot_values = {
        key: _slot_values(values, key, path, getattr(default_slot, key))
        for key in LAUNCH_CONTROL_SLOT_KEYS
    }
    slots = tuple(
        launch_control.Slot(
            **{key: slot_values[key][index] for key in LAUNCH_CONTROL_SLOT_KEYS}
        )
        for index in range(launch_control.SLOT_COUNT)
    )
    calibration = launch_control.Calibration(
        stationary_enable_mask=stat_mask,
        rolling_enable_mask=roll_mask,
        slots=slots,
        **{
            key: _require_integer(values.get(key, getattr(defaults, key)), key)
            for key in LAUNCH_CONTROL_INTEGER_KEYS
        },
    )
    if not calibration.is_valid():
        invalid = [
            str(index + 1)
            for index, slot in enumerate(slots)
            if not slot.is_valid(
                calibration.min_rpm_native,
                calibration.live_rpm_min_native,
                calibration.live_rpm_max_native,
            )
        ]
        detail = f" in map {', '.join(invalid)}" if invalid else ""
        raise BuildError(f"{path}: Launch Control LCCF v1 calibration is invalid{detail}")
    configuration = calibration.to_bytes()
    if launch_control.Calibration.from_bytes(configuration) != calibration:
        raise BuildError(f"{path}: Launch Control calibration round trip differs")
    telemetry_values = raw.get("can_telemetry")
    if telemetry_values is None:
        telemetry = can_telemetry.default_configuration()
    else:
        _require_exact_keys(
            telemetry_values,
            TELEMETRY_PROFILE_KEYS,
            f"{path} [can_telemetry]",
        )
        enabled = telemetry_values["enabled"]
        if type(enabled) is not bool:
            raise BuildError(
                f"{path}: can_telemetry.enabled must be a boolean"
            )
        telemetry = can_telemetry.Configuration(
            enabled=enabled,
            can_id=_require_integer(
                telemetry_values["can_id"], "can_telemetry.can_id"
            ),
            tick_divisor=_require_integer(
                telemetry_values["tick_divisor"],
                "can_telemetry.tick_divisor",
            ),
        )
        if not telemetry.is_valid():
            raise BuildError(f"{path}: CAN telemetry configuration is invalid")
        try:
            encoded = telemetry.to_bytes()
            decoded = can_telemetry.Configuration.from_bytes(encoded)
        except ValueError as error:
            raise BuildError(f"{path}: {error}") from error
        if decoded != telemetry:
            raise BuildError(
                f"{path}: CAN telemetry configuration round trip differs"
            )
    map_switching_values = raw.get("map_switching")
    map_switching_explicit = False
    map_switching_eeprom_explicit = False
    if map_switching_values is None:
        map_switching_cfg = map_switching_cruise_free.CruiseFreeConfig()
        map_switching_ee_cfg = map_switching_eeprom.EepromPersistenceConfig()
    else:
        if not isinstance(map_switching_values, dict):
            raise BuildError(f"{path} [map_switching]: expected a TOML table")
        extra_ms = sorted(
            set(map_switching_values) - MAP_SWITCHING_PROFILE_KEYS
        )
        if extra_ms:
            raise BuildError(
                f"{path} [map_switching]: unsupported fields {extra_ms}"
            )
        map_switching_eeprom_explicit = bool(
            set(map_switching_values) & set(MAP_SWITCHING_EEPROM_KEYS)
        )
        map_switching_explicit = bool(
            set(map_switching_values) - set(MAP_SWITCHING_EEPROM_KEYS)
        )
        default_cf = map_switching_cruise_free.CruiseFreeConfig()
        default_ee = map_switching_eeprom.EepromPersistenceConfig()
        ascd_enabled = map_switching_values.get("ascd_enabled", True)
        cruise_free_enabled = map_switching_values.get(
            "cruise_free_enabled", True
        )
        if type(ascd_enabled) is not bool:
            raise BuildError(
                f"{path}: map_switching.ascd_enabled must be a boolean"
            )
        if type(cruise_free_enabled) is not bool:
            raise BuildError(
                f"{path}: map_switching.cruise_free_enabled must be a boolean"
            )
        tach_allowed = map_switching_values.get("tach_allowed", True)
        mil_enabled = map_switching_values.get("mil_enabled", True)
        if type(tach_allowed) is not bool:
            raise BuildError(
                f"{path}: map_switching.tach_allowed must be a boolean"
            )
        if type(mil_enabled) is not bool:
            raise BuildError(
                f"{path}: map_switching.mil_enabled must be a boolean"
            )
        flags = (
            (map_switching_cruise_free.FLAG_ASCD_ENABLED if ascd_enabled else 0)
            | (
                map_switching_cruise_free.FLAG_CRUISE_FREE_ENABLED
                if cruise_free_enabled
                else 0
            )
            | (
                map_switching_cruise_free.FLAG_TACH_ALLOWED
                if tach_allowed
                else 0
            )
            | (
                map_switching_cruise_free.FLAG_MIL_ENABLED
                if mil_enabled
                else 0
            )
        )
        int_kwargs = {
            key: _require_integer(
                map_switching_values.get(key, getattr(default_cf, key)),
                f"map_switching.{key}",
            )
            for key in MAP_SWITCHING_INTEGER_KEYS
        }
        map_switching_cfg = map_switching_cruise_free.CruiseFreeConfig(
            flags=flags,
            **int_kwargs,
        )
        if not map_switching_cfg.is_valid():
            raise BuildError(
                f"{path}: map_switching configuration is invalid"
            )
        try:
            encoded_ms = map_switching_cfg.to_bytes()
            decoded_ms = map_switching_cruise_free.CruiseFreeConfig.from_bytes(
                encoded_ms
            )
        except ValueError as error:
            raise BuildError(f"{path}: {error}") from error
        if decoded_ms != map_switching_cfg:
            raise BuildError(
                f"{path}: map_switching configuration round trip differs"
            )
        ee_enabled = map_switching_values.get("eeprom_persistence", True)
        if type(ee_enabled) is not bool:
            raise BuildError(
                f"{path}: map_switching.eeprom_persistence must be a boolean"
            )
        map_switching_ee_cfg = map_switching_eeprom.EepromPersistenceConfig(
            flags=(
                map_switching_eeprom.EEPROM_FLAG_ENABLED
                if ee_enabled
                else 0
            ),
            write_delay_ticks=_require_integer(
                map_switching_values.get(
                    "eeprom_write_delay_ticks", default_ee.write_delay_ticks
                ),
                "map_switching.eeprom_write_delay_ticks",
            ),
            wip_timeout_ticks=_require_integer(
                map_switching_values.get(
                    "eeprom_wip_timeout_ticks", default_ee.wip_timeout_ticks
                ),
                "map_switching.eeprom_wip_timeout_ticks",
            ),
            max_retries_per_slot=_require_integer(
                map_switching_values.get(
                    "eeprom_max_retries", default_ee.max_retries_per_slot
                ),
                "map_switching.eeprom_max_retries",
            ),
        )
        if not map_switching_ee_cfg.is_valid():
            raise BuildError(
                f"{path}: map_switching EEPROM persistence configuration is invalid"
            )
        try:
            encoded_ee = map_switching_ee_cfg.to_bytes()
            decoded_ee = (
                map_switching_eeprom.EepromPersistenceConfig.from_bytes(
                    encoded_ee
                )
            )
        except ValueError as error:
            raise BuildError(f"{path}: {error}") from error
        if decoded_ee != map_switching_ee_cfg:
            raise BuildError(
                f"{path}: map_switching EEPROM persistence configuration round trip differs"
            )
    ri_values = raw.get("rotational_idle")
    ri_explicit = False
    if ri_values is None:
        ri_cfg = rotational_idle.Calibration()
    else:
        if not isinstance(ri_values, dict):
            raise BuildError(f"{path} [rotational_idle]: expected a TOML table")
        extra_ri = sorted(set(ri_values) - ROTATIONAL_IDLE_PROFILE_KEYS)
        if extra_ri:
            raise BuildError(
                f"{path} [rotational_idle]: unsupported fields {extra_ri}"
            )
        ri_explicit = True
        default_ri = rotational_idle.Calibration()
        ri_enabled_maps = ri_values.get("enabled_maps", [])
        if not isinstance(ri_enabled_maps, list) or any(
            type(item) is not int for item in ri_enabled_maps
        ):
            raise BuildError(
                f"{path}: rotational_idle.enabled_maps must be an integer array"
            )
        if len(ri_enabled_maps) != len(set(ri_enabled_maps)):
            raise BuildError(
                f"{path}: rotational_idle.enabled_maps contains duplicates"
            )
        if any(
            item < 1 or item > rotational_idle.SLOT_COUNT
            for item in ri_enabled_maps
        ):
            raise BuildError(
                f"{path}: rotational_idle.enabled_maps values must be in 1..5"
            )
        ri_enable_mask = sum(1 << (item - 1) for item in ri_enabled_maps)
        default_slot = rotational_idle.SlotConfig()
        ri_slot_values = {}
        for key in ROTATIONAL_IDLE_SLOT_KEYS:
            if key in ri_values:
                ri_slot_values[key] = _slot_values(
                    ri_values, key, f"{path} [rotational_idle]"
                )
            else:
                ri_slot_values[key] = (getattr(default_slot, key),) * rotational_idle.SLOT_COUNT
        ri_slots = tuple(
            rotational_idle.SlotConfig(
                **{key: ri_slot_values[key][index] for key in ROTATIONAL_IDLE_SLOT_KEYS}
            )
            for index in range(rotational_idle.SLOT_COUNT)
        )
        ri_int_kwargs = {
            key: _require_integer(
                ri_values.get(key, getattr(default_ri, key)),
                f"rotational_idle.{key}",
            )
            for key in ROTATIONAL_IDLE_INTEGER_KEYS
        }
        ri_cfg = rotational_idle.Calibration(
            enabled_maps=ri_enable_mask,
            slots=ri_slots,
            **ri_int_kwargs,
        )
        if not ri_cfg.is_valid():
            raise BuildError(f"{path}: Rotational Idle configuration is invalid")
        try:
            encoded_ri = ri_cfg.to_bytes()
            decoded_ri = rotational_idle.Calibration.from_bytes(encoded_ri)
        except ValueError as error:
            raise BuildError(f"{path}: {error}") from error
        if decoded_ri != ri_cfg:
            raise BuildError(
                f"{path}: Rotational Idle configuration round trip differs"
            )
    lt_values = raw.get("live_tuning")
    lt_explicit = False
    default_lt = _default_live_tuning_for_scope(rom)
    if lt_values is None:
        lt_cfg = default_lt
    else:
        if not isinstance(lt_values, dict):
            raise BuildError(f"{path} [live_tuning]: expected a TOML table")
        extra_lt = sorted(set(lt_values) - LIVE_TUNING_PROFILE_KEYS)
        if extra_lt:
            raise BuildError(
                f"{path} [live_tuning]: unsupported fields {extra_lt}"
            )
        lt_explicit = True
        build_fingerprint = _require_integer(
            lt_values.get("build_fingerprint", default_lt.build_fingerprint),
            "live_tuning.build_fingerprint",
        )
        session_key = (
            _require_integer(
                lt_values["session_key"], "live_tuning.session_key"
            )
            if "session_key" in lt_values
            else None
        )
        try:
            lt_cfg = _make_live_tuning_for_scope(
                rom,
                build_fingerprint=build_fingerprint,
                session_key=session_key,
            )
            live_tuning.validate_config(lt_cfg)
            encoded_lt = live_tuning.encode_config(lt_cfg)
            decoded_lt = live_tuning.decode_config(encoded_lt)
        except ValueError as error:
            raise BuildError(f"{path}: {error}") from error
        if decoded_lt != lt_cfg:
            raise BuildError(
                f"{path}: Live Tuning configuration round trip differs"
            )
    return Profile(
        name=name.strip(),
        rom=rom,
        calibration=calibration,
        telemetry=telemetry,
        source=str(path),
        sha256=sha256(raw_bytes),
        map_switching=map_switching_cfg,
        map_switching_eeprom=map_switching_ee_cfg,
        map_switching_explicit=map_switching_explicit,
        map_switching_eeprom_explicit=map_switching_eeprom_explicit,
        rotational_idle=ri_cfg,
        rotational_idle_explicit=ri_explicit,
        live_tuning=lt_cfg,
        live_tuning_explicit=lt_explicit,
    )


def profile_text(
    name,
    rom,
    calibration,
    telemetry=None,
    map_switching=None,
    map_switching_eeprom_cfg=None,
    rotational_idle_cfg=None,
    live_tuning_cfg=None,
):
    """Return a strict local TOML profile; ``telemetry=None`` omits the
    optional CAN telemetry table."""
    stat_maps = [
        slot for slot in range(1, launch_control.SLOT_COUNT + 1)
        if calibration.stationary_enable_mask & (1 << (slot - 1))
    ]
    roll_maps = [
        slot for slot in range(1, launch_control.SLOT_COUNT + 1)
        if calibration.rolling_enable_mask & (1 << (slot - 1))
    ]
    lines = [
        f"schema_version = {PROFILE_SCHEMA_VERSION}",
        f"rom = {json.dumps(rom)}",
        f"name = {json.dumps(name)}",
        "",
        "[launch_control]",
        f"stationary_enabled_maps = {json.dumps(stat_maps)}",
        f"rolling_enabled_maps = {json.dumps(roll_maps)}",
    ]
    lines += [
        f"{key} = {getattr(calibration, key)}"
        for key in LAUNCH_CONTROL_INTEGER_KEYS
    ]
    for key in LAUNCH_CONTROL_SLOT_KEYS:
        items = [getattr(slot, key) for slot in calibration.slots]
        value = items[0] if len(set(items)) == 1 else json.dumps(items)
        lines.append(f"{key} = {value}")
    if telemetry is not None:
        lines += [
            "",
            "[can_telemetry]",
            f"enabled = {str(telemetry.enabled).lower()}",
            f"can_id = 0x{telemetry.can_id:03X}",
            f"tick_divisor = {telemetry.tick_divisor}",
        ]
    default_cf = map_switching_cruise_free.CruiseFreeConfig()
    default_ee = map_switching_eeprom.EepromPersistenceConfig()
    cf_custom = map_switching is not None and map_switching != default_cf
    ee_custom = (
        map_switching_eeprom_cfg is not None
        and map_switching_eeprom_cfg != default_ee
    )
    if cf_custom or ee_custom:
        cf_eff = map_switching if map_switching is not None else default_cf
        ee_eff = (
            map_switching_eeprom_cfg
            if map_switching_eeprom_cfg is not None
            else default_ee
        )
        ascd_en = bool(
            cf_eff.flags & map_switching_cruise_free.FLAG_ASCD_ENABLED
        )
        cf_en = bool(
            cf_eff.flags & map_switching_cruise_free.FLAG_CRUISE_FREE_ENABLED
        )
        tach_en = bool(
            cf_eff.flags & map_switching_cruise_free.FLAG_TACH_ALLOWED
        )
        mil_en = bool(
            cf_eff.flags & map_switching_cruise_free.FLAG_MIL_ENABLED
        )
        lines += [
            "",
            "[map_switching]",
            f"ascd_enabled = {str(ascd_en).lower()}",
            f"cruise_free_enabled = {str(cf_en).lower()}",
            f"tach_allowed = {str(tach_en).lower()}",
            f"mil_enabled = {str(mil_en).lower()}",
        ]
        lines += [
            f"{key} = {getattr(cf_eff, key)}"
            for key in MAP_SWITCHING_INTEGER_KEYS
        ]
        if ee_custom:
            lines += [
                f"eeprom_persistence = {str(ee_eff.enabled).lower()}",
                f"eeprom_write_delay_ticks = {ee_eff.write_delay_ticks}",
                f"eeprom_wip_timeout_ticks = {ee_eff.wip_timeout_ticks}",
                f"eeprom_max_retries = {ee_eff.max_retries_per_slot}",
            ]
    default_ri = rotational_idle.Calibration()
    if rotational_idle_cfg is not None and rotational_idle_cfg != default_ri:
        ri_enabled = [
            slot for slot in range(1, rotational_idle.SLOT_COUNT + 1)
            if rotational_idle_cfg.enabled_maps & (1 << (slot - 1))
        ]
        lines += [
            "",
            "[rotational_idle]",
            f"enabled_maps = {json.dumps(ri_enabled)}",
        ]
        lines += [
            f"{key} = {getattr(rotational_idle_cfg, key)}"
            for key in ROTATIONAL_IDLE_INTEGER_KEYS
        ]
        for key in ROTATIONAL_IDLE_SLOT_KEYS:
            items = [getattr(slot, key) for slot in rotational_idle_cfg.slots]
            value = items[0] if len(set(items)) == 1 else json.dumps(items)
            lines.append(f"{key} = {value}")
    default_lt = _default_live_tuning_for_scope(rom)
    if live_tuning_cfg is not None and live_tuning_cfg != default_lt:
        lines += [
            "",
            "[live_tuning]",
            f"build_fingerprint = 0x{live_tuning_cfg.build_fingerprint:08X}",
            f"session_key = 0x{live_tuning_cfg.session_key:08X}",
        ]
    return "\n".join(lines) + "\n"
