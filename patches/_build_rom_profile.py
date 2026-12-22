"""Strict TOML profile loading, validation, and rendering for build_rom."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from patches._build_rom_types import (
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
    ROTATIONAL_IDLE_INTEGER_KEYS,
    ROTATIONAL_IDLE_PROFILE_KEYS,
    ROTATIONAL_IDLE_SLOT_KEYS,
    TELEMETRY_PROFILE_KEYS,
    BuildError,
    Profile,
    _make_live_tuning_for_scope,
    _parse_enabled_maps,
    _require_exact_keys,
    _require_integer,
    _slot_values,
    default_live_tuning_for_scope,
    sha256,
)
from patches.can_telemetry import can_telemetry
from patches.launch_control import launch_control
from patches.live_tuning import live_tuning
from patches.map_switching import map_switching_cruise_free, map_switching_eeprom
from patches.rotational_idle import rotational_idle


def load_profile(path: Path | str) -> Profile:
    """Load one strict local TOML profile for the unified builder."""
    path = Path(path)
    try:
        raw_bytes = path.read_bytes()
    except OSError as error:
        raise BuildError(f"{path}: cannot load profile: {error}") from error
    return parse_profile(raw_bytes, path)


def _int_field(values: dict[str, object], defaults: launch_control.Calibration, key: str) -> int:
    return _require_integer(values.get(key, getattr(defaults, key)), key)


def _parse_launch_control_section(
    values: object,
    path: Path | str,
) -> launch_control.Calibration:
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
        launch_control.Slot(**{key: slot_values[key][index] for key in LAUNCH_CONTROL_SLOT_KEYS})
        for index in range(launch_control.SLOT_COUNT)
    )
    calibration = launch_control.Calibration(
        stationary_enable_mask=stat_mask,
        rolling_enable_mask=roll_mask,
        slots=slots,
        coolant_min=_int_field(values, defaults, "coolant_min"),
        coolant_max=_int_field(values, defaults, "coolant_max"),
        speed_frame_age_limit=_int_field(values, defaults, "speed_frame_age_limit"),
        stationary_max_speed=_int_field(values, defaults, "stationary_max_speed"),
        rolling_min_speed=_int_field(values, defaults, "rolling_min_speed"),
        rolling_max_speed=_int_field(values, defaults, "rolling_max_speed"),
        min_rpm_native=_int_field(values, defaults, "min_rpm_native"),
        stationary_min_pedal=_int_field(values, defaults, "stationary_min_pedal"),
        rolling_min_pedal=_int_field(values, defaults, "rolling_min_pedal"),
        stationary_trim_band_native=_int_field(values, defaults, "stationary_trim_band_native"),
        rpm_step_native=_int_field(values, defaults, "rpm_step_native"),
        live_rpm_min_native=_int_field(values, defaults, "live_rpm_min_native"),
        live_rpm_max_native=_int_field(values, defaults, "live_rpm_max_native"),
        target_speed_offset=_int_field(values, defaults, "target_speed_offset"),
        window_width=_int_field(values, defaults, "window_width"),
        window_top=_int_field(values, defaults, "window_top"),
        u_rate_limit=_int_field(values, defaults, "u_rate_limit"),
        integrator_limit=_int_field(values, defaults, "integrator_limit"),
        abort_above=_int_field(values, defaults, "abort_above"),
        abort_below=_int_field(values, defaults, "abort_below"),
        stationary_timeout_ticks=_int_field(values, defaults, "stationary_timeout_ticks"),
        rolling_timeout_ticks=_int_field(values, defaults, "rolling_timeout_ticks"),
        rearm_ticks=_int_field(values, defaults, "rearm_ticks"),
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
    return calibration


def _parse_telemetry_section(
    telemetry_values: object,
    path: Path | str,
) -> can_telemetry.Configuration:
    if telemetry_values is None:
        return can_telemetry.default_configuration()
    table = _require_exact_keys(
        telemetry_values,
        TELEMETRY_PROFILE_KEYS,
        f"{path} [can_telemetry]",
    )
    enabled = table["enabled"]
    if not isinstance(enabled, bool):
        raise BuildError(f"{path}: can_telemetry.enabled must be a boolean")
    telemetry = can_telemetry.Configuration(
        enabled=enabled,
        can_id=_require_integer(table["can_id"], "can_telemetry.can_id"),
        tick_divisor=_require_integer(
            table["tick_divisor"],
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
        raise BuildError(f"{path}: CAN telemetry configuration round trip differs")
    return telemetry


def _require_bool(values: dict[str, object], key: str, path: Path | str, *, default: bool) -> bool:
    raw = values.get(key, default)
    if not isinstance(raw, bool):
        raise BuildError(f"{path}: map_switching.{key} must be a boolean")
    return raw


def _parse_map_switching_section(
    values: object,
    path: Path | str,
) -> tuple[
    map_switching_cruise_free.CruiseFreeConfig,
    map_switching_eeprom.EepromPersistenceConfig,
    bool,
    bool,
]:
    if values is None:
        return (
            map_switching_cruise_free.CruiseFreeConfig(),
            map_switching_eeprom.EepromPersistenceConfig(),
            False,
            False,
        )
    if not isinstance(values, dict):
        raise BuildError(f"{path} [map_switching]: expected a TOML table")
    extra_ms = sorted(set(values) - MAP_SWITCHING_PROFILE_KEYS)
    if extra_ms:
        raise BuildError(f"{path} [map_switching]: unsupported fields {extra_ms}")
    eeprom_explicit = bool(set(values) & set(MAP_SWITCHING_EEPROM_KEYS))
    ms_explicit = bool(set(values) - set(MAP_SWITCHING_EEPROM_KEYS))
    default_cf = map_switching_cruise_free.CruiseFreeConfig()
    default_ee = map_switching_eeprom.EepromPersistenceConfig()
    ascd_enabled = _require_bool(values, "ascd_enabled", path, default=True)
    cruise_free_enabled = _require_bool(values, "cruise_free_enabled", path, default=True)
    tach_allowed = _require_bool(values, "tach_allowed", path, default=True)
    mil_enabled = _require_bool(values, "mil_enabled", path, default=True)
    flags = (
        (map_switching_cruise_free.FLAG_ASCD_ENABLED if ascd_enabled else 0)
        | (map_switching_cruise_free.FLAG_CRUISE_FREE_ENABLED if cruise_free_enabled else 0)
        | (map_switching_cruise_free.FLAG_TACH_ALLOWED if tach_allowed else 0)
        | (map_switching_cruise_free.FLAG_MIL_ENABLED if mil_enabled else 0)
    )
    int_kwargs = {
        key: _require_integer(
            values.get(key, getattr(default_cf, key)),
            f"map_switching.{key}",
        )
        for key in MAP_SWITCHING_INTEGER_KEYS
    }
    map_switching_cfg = map_switching_cruise_free.CruiseFreeConfig(flags=flags, **int_kwargs)
    if not map_switching_cfg.is_valid():
        raise BuildError(f"{path}: map_switching configuration is invalid")
    try:
        decoded_ms = map_switching_cruise_free.CruiseFreeConfig.from_bytes(
            map_switching_cfg.to_bytes()
        )
    except ValueError as error:
        raise BuildError(f"{path}: {error}") from error
    if decoded_ms != map_switching_cfg:
        raise BuildError(f"{path}: map_switching configuration round trip differs")

    ee_enabled = _require_bool(values, "eeprom_persistence", path, default=True)
    map_switching_ee_cfg = map_switching_eeprom.EepromPersistenceConfig(
        flags=(map_switching_eeprom.EEPROM_FLAG_ENABLED if ee_enabled else 0),
        write_delay_ticks=_require_integer(
            values.get("eeprom_write_delay_ticks", default_ee.write_delay_ticks),
            "map_switching.eeprom_write_delay_ticks",
        ),
        wip_timeout_ticks=_require_integer(
            values.get("eeprom_wip_timeout_ticks", default_ee.wip_timeout_ticks),
            "map_switching.eeprom_wip_timeout_ticks",
        ),
        max_retries_per_slot=_require_integer(
            values.get("eeprom_max_retries", default_ee.max_retries_per_slot),
            "map_switching.eeprom_max_retries",
        ),
    )
    if not map_switching_ee_cfg.is_valid():
        raise BuildError(f"{path}: map_switching EEPROM persistence configuration is invalid")
    try:
        decoded_ee = map_switching_eeprom.EepromPersistenceConfig.from_bytes(
            map_switching_ee_cfg.to_bytes()
        )
    except ValueError as error:
        raise BuildError(f"{path}: {error}") from error
    if decoded_ee != map_switching_ee_cfg:
        raise BuildError(
            f"{path}: map_switching EEPROM persistence configuration round trip differs"
        )
    return map_switching_cfg, map_switching_ee_cfg, ms_explicit, eeprom_explicit


def _parse_rotational_idle_section(
    ri_values: object,
    path: Path | str,
) -> tuple[rotational_idle.Calibration, bool]:
    if ri_values is None:
        return rotational_idle.Calibration(), False
    if not isinstance(ri_values, dict):
        raise BuildError(f"{path} [rotational_idle]: expected a TOML table")
    extra_ri = sorted(set(ri_values) - ROTATIONAL_IDLE_PROFILE_KEYS)
    if extra_ri:
        raise BuildError(f"{path} [rotational_idle]: unsupported fields {extra_ri}")
    default_ri = rotational_idle.Calibration()
    ri_enable_mask = _parse_enabled_maps(
        ri_values.get("enabled_maps", []), "rotational_idle.enabled_maps", path
    )
    default_slot = rotational_idle.SlotConfig()
    ri_slot_values: dict[str, tuple[int, ...]] = {}
    for key in ROTATIONAL_IDLE_SLOT_KEYS:
        if key in ri_values:
            ri_slot_values[key] = _slot_values(ri_values, key, f"{path} [rotational_idle]")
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
        decoded_ri = rotational_idle.Calibration.from_bytes(ri_cfg.to_bytes())
    except ValueError as error:
        raise BuildError(f"{path}: {error}") from error
    if decoded_ri != ri_cfg:
        raise BuildError(f"{path}: Rotational Idle configuration round trip differs")
    return ri_cfg, True


def _parse_live_tuning_section(
    lt_values: object,
    rom: str,
    path: Path | str,
) -> tuple[live_tuning.LiveTuningConfig, bool]:
    default_lt = default_live_tuning_for_scope(rom)
    if lt_values is None:
        return default_lt, False
    if not isinstance(lt_values, dict):
        raise BuildError(f"{path} [live_tuning]: expected a TOML table")
    extra_lt = sorted(set(lt_values) - LIVE_TUNING_PROFILE_KEYS)
    if extra_lt:
        raise BuildError(f"{path} [live_tuning]: unsupported fields {extra_lt}")
    build_fingerprint = _require_integer(
        lt_values.get("build_fingerprint", default_lt.build_fingerprint),
        "live_tuning.build_fingerprint",
    )
    session_key = (
        _require_integer(lt_values["session_key"], "live_tuning.session_key")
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
        raise BuildError(f"{path}: Live Tuning configuration round trip differs")
    return lt_cfg, True


def parse_profile(raw_bytes: bytes, path: Path | str) -> Profile:
    """Parse the bytes of one strict local TOML profile named by ``path``."""
    try:
        raw = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError) as error:
        raise BuildError(f"{path}: cannot load profile: {error}") from error

    if not isinstance(raw, dict):
        raise BuildError(f"{path}: expected a TOML table")
    missing = sorted(PROFILE_REQUIRED_ROOT_KEYS - set(raw))
    extra = sorted(set(raw) - PROFILE_REQUIRED_ROOT_KEYS - PROFILE_OPTIONAL_ROOT_KEYS)
    if missing or extra:
        raise BuildError(f"{path}: fields differ; missing={missing}; extra={extra}")
    if type(raw["schema_version"]) is not int or raw["schema_version"] != PROFILE_SCHEMA_VERSION:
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

    calibration = _parse_launch_control_section(raw["launch_control"], path)
    telemetry = _parse_telemetry_section(raw.get("can_telemetry"), path)
    (
        map_switching_cfg,
        map_switching_ee_cfg,
        map_switching_explicit,
        map_switching_eeprom_explicit,
    ) = _parse_map_switching_section(raw.get("map_switching"), path)
    ri_cfg, ri_explicit = _parse_rotational_idle_section(raw.get("rotational_idle"), path)
    lt_cfg, lt_explicit = _parse_live_tuning_section(raw.get("live_tuning"), rom, path)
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


def profile_text(  # noqa: PLR0913
    name: str,
    rom: str,
    calibration: launch_control.Calibration,
    telemetry: can_telemetry.Configuration | None = None,
    *,
    map_switching: map_switching_cruise_free.CruiseFreeConfig | None = None,
    map_switching_eeprom_cfg: map_switching_eeprom.EepromPersistenceConfig | None = None,
    rotational_idle_cfg: rotational_idle.Calibration | None = None,
    live_tuning_cfg: live_tuning.LiveTuningConfig | None = None,
) -> str:
    """Return a strict local TOML profile; ``telemetry=None`` omits the
    optional CAN telemetry table."""
    stat_maps = [
        slot
        for slot in range(1, launch_control.SLOT_COUNT + 1)
        if calibration.stationary_enable_mask & (1 << (slot - 1))
    ]
    roll_maps = [
        slot
        for slot in range(1, launch_control.SLOT_COUNT + 1)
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
    lines += [f"{key} = {getattr(calibration, key)}" for key in LAUNCH_CONTROL_INTEGER_KEYS]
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
    ee_custom = map_switching_eeprom_cfg is not None and map_switching_eeprom_cfg != default_ee
    if cf_custom or ee_custom:
        cf_eff = map_switching if map_switching is not None else default_cf
        ee_eff = map_switching_eeprom_cfg if map_switching_eeprom_cfg is not None else default_ee
        ascd_en = bool(cf_eff.flags & map_switching_cruise_free.FLAG_ASCD_ENABLED)
        cf_en = bool(cf_eff.flags & map_switching_cruise_free.FLAG_CRUISE_FREE_ENABLED)
        tach_en = bool(cf_eff.flags & map_switching_cruise_free.FLAG_TACH_ALLOWED)
        mil_en = bool(cf_eff.flags & map_switching_cruise_free.FLAG_MIL_ENABLED)
        lines += [
            "",
            "[map_switching]",
            f"ascd_enabled = {str(ascd_en).lower()}",
            f"cruise_free_enabled = {str(cf_en).lower()}",
            f"tach_allowed = {str(tach_en).lower()}",
            f"mil_enabled = {str(mil_en).lower()}",
        ]
        lines += [f"{key} = {getattr(cf_eff, key)}" for key in MAP_SWITCHING_INTEGER_KEYS]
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
            slot
            for slot in range(1, rotational_idle.SLOT_COUNT + 1)
            if rotational_idle_cfg.enabled_maps & (1 << (slot - 1))
        ]
        lines += [
            "",
            "[rotational_idle]",
            f"enabled_maps = {json.dumps(ri_enabled)}",
        ]
        lines += [
            f"{key} = {getattr(rotational_idle_cfg, key)}" for key in ROTATIONAL_IDLE_INTEGER_KEYS
        ]
        for key in ROTATIONAL_IDLE_SLOT_KEYS:
            items = [getattr(slot, key) for slot in rotational_idle_cfg.slots]
            value = items[0] if len(set(items)) == 1 else json.dumps(items)
            lines.append(f"{key} = {value}")
    default_lt = default_live_tuning_for_scope(rom)
    if live_tuning_cfg is not None and live_tuning_cfg != default_lt:
        lines += [
            "",
            "[live_tuning]",
            f"build_fingerprint = 0x{live_tuning_cfg.build_fingerprint:08X}",
            f"session_key = 0x{live_tuning_cfg.session_key:08X}",
        ]
    return "\n".join(lines) + "\n"
