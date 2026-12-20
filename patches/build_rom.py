#!/usr/bin/env python3
"""Build one complete production ROM with every supported firmware runtime.

The CLI detects the exact ROM identity from immutable image bytes by default or
accepts an explicit ``--rom`` selector. Exact-code families share their
canonical executable profile, while near-code and cross-generation targets use
explicit address layouts and independently assembled payloads. Each member
retains its own calibration, identity, capabilities, and checksum layout.

The default input is byte-identical to the registered stock image of the
selected ROM. ``--upgrade`` validates an existing image, extracts its calibration
and expressed runtime settings, and transfers them over a fresh stock build. The
Rolling Launch settings of a historical endpoint have no current form: such an
image upgrades with an explicit ``--profile`` or with
``--disable-launch-control``. The builder derives the Launch Control
efficiency table from the F table of the image it writes.
The separate ``extract_calibration.py`` and ``apply_calibration.py`` commands
expose those transfer stages for an explicit local workflow.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import hashlib
from itertools import chain
import json
from pathlib import Path
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import apply_map_switching
from patches import apply_launch_control
from patches import apply_can_telemetry
from patches import apply_rotational_idle
from patches import apply_live_tuning
from patches import byte_diff
from patches import can_telemetry
from patches import can_telemetry_compose
from patches import can_telemetry_layout
from patches import can_telemetry_profile
from patches import jk08a_checksums as canonical_checksums
from patches import jk08a_runtime_reservations
from patches import live_tuning
from patches import live_tuning_compose
from patches import live_tuning_layout
from patches import map_switching_compose
from patches import map_switching_cruise_free
from patches import map_switching_eeprom
from patches import map_switching_layout
from patches import launch_control
from patches import launch_control_compose
from patches import rom_checksums
from patches import rotational_idle
from patches import rotational_idle_compose
from patches import rotational_idle_layout
from patches import runtime_targets
from tools import rom_homology
from tools import rom_supersessions
from tools.hitachi_flasher import crypto as flasher_crypto


AUTO_ROM = "auto"
ROM_SERIES = "sh7058_7mfkavn86"
CANONICAL_ROM = "JK08A"
SUPPORTED_ROMS = runtime_targets.SUPPORTED_ROMS
PROFILE_SCHEMA_VERSION = 5
MANIFEST_SCHEMA_VERSION = 6
TOOL_NAME = "patches/build_rom.py"
DISABLED_PROFILE_NAME = "disabled"
RUNTIME_MAGIC_HEADERS = (
    b"MSCF",
    b"MSPE",
    b"LCCF",
    b"CTCF",
    b"RICF",
    b"LTCF",
    b"TEL3",
)

PROFILE_REQUIRED_ROOT_KEYS = frozenset(
    ("schema_version", "rom", "name", "launch_control")
)
PROFILE_OPTIONAL_ROOT_KEYS = frozenset(
    ("can_telemetry", "map_switching", "rotational_idle", "live_tuning")
)
MAP_SWITCHING_INTEGER_KEYS = (
    "cancel_hold_ticks",
    "age_limit_ticks",
    "app_min_valid",
    "app1_max_valid",
    "app2_max_valid",
    "app_diff_max",
    "app_release_max",
    "app_press_min",
    "menu_timeout_ticks",
    "debounce_ticks",
)
MAP_SWITCHING_EEPROM_KEYS = (
    "eeprom_persistence",
    "eeprom_write_delay_ticks",
    "eeprom_wip_timeout_ticks",
    "eeprom_max_retries",
)
MAP_SWITCHING_PROFILE_KEYS = frozenset((
    "ascd_enabled",
    "cruise_free_enabled",
    "tach_allowed",
    "mil_enabled",
    *MAP_SWITCHING_INTEGER_KEYS,
    *MAP_SWITCHING_EEPROM_KEYS,
))
LAUNCH_CONTROL_INTEGER_KEYS = (
    "coolant_min",
    "coolant_max",
    "speed_frame_age_limit",
    "stationary_max_speed",
    "rolling_min_speed",
    "rolling_max_speed",
    "min_rpm_native",
    "stationary_min_pedal",
    "rolling_min_pedal",
    "stationary_trim_band_native",
    "rpm_step_native",
    "live_rpm_min_native",
    "live_rpm_max_native",
    "target_speed_offset",
    "window_width",
    "window_top",
    "u_rate_limit",
    "integrator_limit",
    "abort_above",
    "abort_below",
    "stationary_timeout_ticks",
    "rolling_timeout_ticks",
    "rearm_ticks",
)
LAUNCH_CONTROL_SLOT_KEYS = (
    "stationary_rpm_native",
    "stationary_soft_width_native",
    "rolling_ki",
    "stationary_trim",
    "rolling_trim",
    "floor_command",
)
LAUNCH_CONTROL_PROFILE_KEYS = frozenset((
    "stationary_enabled_maps",
    "rolling_enabled_maps",
    *LAUNCH_CONTROL_INTEGER_KEYS,
    *LAUNCH_CONTROL_SLOT_KEYS,
))
TRIM_TABLE_ADDRESS = launch_control_compose.TRIM_TABLE_ADDRESS
TRIM_AXIS_ADDRESS = launch_control_compose.TRIM_AXIS_ADDRESS
TRIM_POINTS = launch_control_compose.TRIM_POINTS
TELEMETRY_PROFILE_KEYS = frozenset(
    ("enabled", "can_id", "tick_divisor")
)
ROTATIONAL_IDLE_INTEGER_KEYS = (
    "q_max",
    "kp_q8",
    "ki_q8",
)
ROTATIONAL_IDLE_SLOT_KEYS = (
    "target_rpm_native",
    "air_add_native",
    "fixed_ign_cmd",
)
ROTATIONAL_IDLE_PROFILE_KEYS = frozenset((
    "enabled_maps",
    *ROTATIONAL_IDLE_INTEGER_KEYS,
    *ROTATIONAL_IDLE_SLOT_KEYS,
))
LIVE_TUNING_PROFILE_KEYS = frozenset((
    "build_fingerprint",
    "session_key",
))


class BuildError(ValueError):
    """Raised when ROM selection, composition, or artifact checks fail."""


@dataclass(frozen=True)
class SeriesContext:
    key: str
    canonical_rom: str
    members: tuple[str, ...]
    images: dict[str, rom_homology.Image]


def _default_live_tuning_for_scope(rom):
    """Return the canonical default Live Tuning config for ``rom`` or family."""
    key = str(rom).strip()
    if (
        key.upper() in runtime_targets.SH7059_1ME3B_ROMS
        or key.lower() == runtime_targets.SH7059_1ME3B_FAMILY
    ):
        return live_tuning.default_1me3b_config()
    return live_tuning.default_jk08a_config()


def _make_live_tuning_for_scope(rom, *, build_fingerprint, session_key):
    """Build a Live Tuning config matching ``rom`` or family with overrides."""
    key = str(rom).strip()
    if (
        key.upper() in runtime_targets.SH7059_1ME3B_ROMS
        or key.lower() == runtime_targets.SH7059_1ME3B_FAMILY
    ):
        return live_tuning.default_1me3b_config(
            build_fingerprint=build_fingerprint,
            session_key=session_key,
        )
    return live_tuning.default_jk08a_config(
        build_fingerprint=build_fingerprint,
        session_key=session_key,
    )


@dataclass(frozen=True)
class Profile:
    name: str
    rom: str
    calibration: launch_control.Calibration
    telemetry: can_telemetry.Configuration
    source: str
    sha256: str | None
    map_switching: map_switching_cruise_free.CruiseFreeConfig = (
        map_switching_cruise_free.CruiseFreeConfig()
    )
    map_switching_eeprom: map_switching_eeprom.EepromPersistenceConfig = (
        map_switching_eeprom.EepromPersistenceConfig()
    )
    map_switching_explicit: bool = False
    map_switching_eeprom_explicit: bool = False
    rotational_idle: rotational_idle.Calibration = rotational_idle.Calibration()
    rotational_idle_explicit: bool = False
    live_tuning: live_tuning.LiveTuningConfig | None = None
    live_tuning_explicit: bool = False

    def __post_init__(self):
        if self.live_tuning is None:
            object.__setattr__(
                self, "live_tuning", _default_live_tuning_for_scope(self.rom)
            )


@dataclass(frozen=True)
class BuildResult:
    data: bytes
    rom: str
    series: str
    detection: str
    profile: Profile
    configuration: bytes
    telemetry_configuration: bytes
    telemetry_mailbox_record: bytes
    source_sha256: str
    map_stage_sha256: str
    rolling_stage_sha256: str
    output_sha256: str
    output_md5: str
    source_checksums: rom_checksums.ChecksumValues
    output_checksums: rom_checksums.ChecksumValues
    changed_bytes: int
    permitted_write_bytes: int
    checksum_changed_bytes: int
    map_instruction_count: int
    rolling_instruction_count: int
    rolling_code_entry_count: int
    telemetry_instruction_count: int
    telemetry_code_entry_count: int
    diagnostic_count: int
    calibration_transfer: dict | None = None
    rolling_efficiency: bytes = b""
    retained_checksum_calculations: tuple[tuple[str, int], ...] = ()
    map_switching_configuration: bytes = b""
    map_switching_eeprom_configuration: bytes = b""
    telemetry_stage_sha256: str = ""
    rotational_idle_configuration: bytes = b""
    rotational_idle_instruction_count: int = 0
    rotational_idle_code_entry_count: int = 0
    rotational_idle_diagnostic_count: int = 0
    rotational_idle_stage_sha256: str = ""
    live_tuning_configuration: bytes = b""
    live_tuning_instruction_count: int = 0
    live_tuning_code_entry_count: int = 0
    supersession: dict | None = None


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def md5(data):
    return hashlib.md5(data).hexdigest()


@lru_cache(maxsize=None)
def _series_context(rom=CANONICAL_ROM):
    """Load and validate the registered runtime family for one exact ROM."""
    try:
        images = rom_homology.load_images()
        _settings, families, relationships = rom_homology.load_homology()
        rom_homology.validate_families(images, families)
        rom_homology.validate_relationships(families, relationships)
    except rom_homology.HomologyError as error:
        raise BuildError(f"ROM family registry is invalid: {error}") from error

    rom = str(rom).upper()
    family_key = next(
        (
            key for key, row in families.items()
            if rom in row.get("members", ())
        ),
        None,
    )
    family = families.get(family_key)
    if not isinstance(family, dict):
        raise BuildError(f"ROM family registry has no runtime family for {rom}")
    members = tuple(family.get("members", ()))
    expected = {
        runtime_targets.EXACT_FAMILY: {
            "kind": "exact-code",
            "canonical": CANONICAL_ROM,
            "mcu": "SH7058",
            "flash_size": 0x100000,
            "same_address_inheritance": True,
            "members": runtime_targets.EXACT_ROMS,
        },
        runtime_targets.RELOCATED_8MFK_FAMILY: {
            "kind": "near-code",
            "canonical": "JK00D",
            "mcu": "SH7058",
            "flash_size": 0x100000,
            "same_address_inheritance": False,
            "members": runtime_targets.RELOCATED_8MFK_ROMS,
        },
        runtime_targets.SH7059_1ND_FAMILY: {
            "kind": "exact-code",
            "canonical": "1ND0A",
            "mcu": "SH7059",
            "flash_size": 0x180000,
            "same_address_inheritance": True,
            "members": runtime_targets.SH7059_1ND_ROMS,
        },
        runtime_targets.SH7059_1ME3B_FAMILY: {
            "kind": "distinct-code",
            "canonical": "1ME3B",
            "mcu": "SH7059",
            "flash_size": 0x180000,
            "same_address_inheritance": False,
            "members": runtime_targets.SH7059_1ME3B_ROMS,
        },
        runtime_targets.SH7059_1EK7A_FAMILY: {
            "kind": "distinct-code",
            "canonical": "1EK7A",
            "mcu": "SH7059",
            "flash_size": 0x180000,
            "same_address_inheritance": False,
            "members": runtime_targets.SH7059_1EK7A_ROMS,
        },
        runtime_targets.SH7058_JK78C_FAMILY: {
            "kind": "distinct-code",
            "canonical": "JK78C",
            "mcu": "SH7058",
            "flash_size": 0x100000,
            "same_address_inheritance": False,
            "members": runtime_targets.SH7058_JK78C_ROMS,
        },
    }.get(family_key)
    if expected is None or any((
        family.get("kind") != expected["kind"],
        family.get("canonical") != expected["canonical"],
        family.get("mcu") != expected["mcu"],
        family.get("flash_size") != expected["flash_size"],
        family.get("same_address_inheritance")
        is not expected["same_address_inheritance"],
        members != expected["members"],
    )):
        raise BuildError(
            "ROM family registry differs from the locked builder contract"
        )
    return SeriesContext(
        key=family_key,
        canonical_rom=expected["canonical"],
        members=members,
        images={rom: images[rom] for rom in members},
    )


def _require_exact_keys(table, expected, context):
    if not isinstance(table, dict):
        raise BuildError(f"{context}: expected a TOML table")
    actual = set(table)
    if actual != set(expected):
        missing = sorted(set(expected) - actual)
        extra = sorted(actual - set(expected))
        raise BuildError(
            f"{context}: fields differ; missing={missing}; extra={extra}"
        )


def efficiency_table(image):
    """Return the derived efficiency table E of ``image``: E[0] = 1000 and
    E[z] = (256 - F(z)) * 1000 // 256 for every applied trim z = 1..40."""
    try:
        return launch_control_compose.efficiency_table(image)
    except ValueError as error:
        raise BuildError(f"derived trim efficiency table is invalid: {error}") from error


def write_efficiency_table(data, layout, image=None):
    """Write E derived from F of ``image`` (default ``data``) into the
    efficiency span of ``layout`` and return the written offsets."""
    span = layout.efficiency
    data[span.start : span.end] = efficiency_table(
        data if image is None else image
    ).to_bytes()
    return frozenset(range(span.start, span.end))


def _slot_values(values, key, path, default=0):
    value = values.get(key, default)
    if isinstance(value, list):
        if len(value) != launch_control.SLOT_COUNT:
            raise BuildError(
                f"{path}: {key} must hold {launch_control.SLOT_COUNT} values"
            )
        return tuple(_require_integer(item, key) for item in value)
    return (_require_integer(value, key),) * launch_control.SLOT_COUNT


def _parse_enabled_maps(raw_list, field_name, path):
    if not isinstance(raw_list, list) or any(type(item) is not int for item in raw_list):
        raise BuildError(f"{path}: {field_name} must be an integer array")
    if len(raw_list) != len(set(raw_list)):
        raise BuildError(f"{path}: {field_name} contains duplicates")
    if any(item < 1 or item > launch_control.SLOT_COUNT for item in raw_list):
        raise BuildError(f"{path}: {field_name} values must be in 1..5")
    return sum(1 << (item - 1) for item in raw_list)


def _require_integer(value, context):
    if type(value) is not int:
        raise BuildError(f"{context}: expected an integer")
    return value


def builtin_profile(rom=ROM_SERIES):
    """Return the built-in profile with Launch Control disabled on all maps."""
    return Profile(
        name=DISABLED_PROFILE_NAME,
        rom=rom,
        calibration=launch_control.Calibration(),
        telemetry=can_telemetry.default_configuration(),
        source="builtin",
        sha256=None,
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


def _range_offsets(ranges):
    return set(chain.from_iterable(
        range(item.start, item.end) for item in ranges
    ))


def _component_ranges(
    map_layout, launch_layout, telemetry_layout=None, ri_layout=None,
    lt_layout=None,
):
    return (
        map_switching_compose.composition_write_ranges(map_layout)
        + (
            ()
            if launch_layout is None
            else launch_control_compose.composition_write_ranges(launch_layout)
        )
        + (
            ()
            if telemetry_layout is None
            else can_telemetry_compose.composition_write_ranges(telemetry_layout)
        )
        + (
            ()
            if ri_layout is None
            else rotational_idle_compose.composition_write_ranges(ri_layout)
        )
        + (
            ()
            if lt_layout is None
            else live_tuning_compose.composition_write_ranges(lt_layout)
        )
    )


def _component_offsets(
    map_layout, launch_layout, telemetry_layout=None,
    checksum_layout=None, ri_layout=None, lt_layout=None,
):
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    result = _range_offsets(
        _component_ranges(
            map_layout, launch_layout, telemetry_layout, ri_layout, lt_layout
        )
    )
    overlap = result & set(
        rom_checksums.checksum_byte_offsets(checksum_layout)
    )
    if overlap:
        raise BuildError(
            f"component write set overlaps checksum field at {min(overlap):#x}"
        )
    return result


def _require_stock(source, source_name, target):
    """Require the registered stock image of ``target`` and return the
    verification of its checksums."""
    if target.family == runtime_targets.EXACT_FAMILY:
        jk08a_runtime_reservations.load_ledger()
    if source != target.stock_image.data:
        raise BuildError(
            f"{source_name}: input is not the registered {target.rom} stock "
            f"image (SHA-256 {sha256(source)}); build from the stock image "
            "and move calibration with make rom-extract and make rom-calibrate"
        )
    try:
        return rom_checksums.require_valid(
            source, target.checksum_layout, source_name
        )
    except rom_checksums.ChecksumError as error:
        raise BuildError(str(error)) from error


def _probe_rom(source, rom, images):
    stock = images[rom].data
    if len(source) != len(stock):
        return False
    start = map_switching_layout.COMPATIBLE_IDENTITY_START
    end = map_switching_layout.COMPATIBLE_IDENTITY_END
    return source[start:end] == stock[start:end]


def _rom_probes():
    """Return the immutable-byte probe registry."""
    _series_context(CANONICAL_ROM)
    _series_context("JK00D")
    _series_context("1ND0A")
    images = rom_homology.load_images()
    return {
        rom: (
            lambda source, rom=rom: _probe_rom(source, rom, images)
        )
        for rom in SUPPORTED_ROMS
    }


def select_rom(source, selector=AUTO_ROM):
    """Return ``(ROM, detection mode)`` after immutable-byte selection."""
    source = bytes(source)
    requested = str(selector).strip()
    probes = _rom_probes()
    if tuple(probes) != SUPPORTED_ROMS:
        raise BuildError("internal ROM probe registry differs from support list")
    if requested.lower() == AUTO_ROM:
        try:
            matches = [
                rom for rom, probe in probes.items() if probe(source)
            ]
        except (OSError, ValueError) as error:
            raise BuildError(f"ROM series detection failed: {error}") from error
        if not matches:
            raise BuildError(
                "ROM identity could not be detected from immutable image bytes; "
                f"supported ROMs: {', '.join(SUPPORTED_ROMS)}"
            )
        if len(matches) != 1:
            raise BuildError(
                f"ROM series detection is ambiguous: {', '.join(matches)}"
            )
        return matches[0], AUTO_ROM

    selected = requested.upper()
    if selected not in SUPPORTED_ROMS:
        raise BuildError(
            f"unsupported ROM selector {selector!r}; supported ROMs: "
            f"{', '.join(SUPPORTED_ROMS)}"
        )
    return selected, "explicit"


def _validate_preservation(
    source, output, component_offsets, checksum_layout=None
):
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    checksum_offsets = set(
        rom_checksums.checksum_byte_offsets(checksum_layout)
    )
    permitted = component_offsets | checksum_offsets
    changed = byte_diff.diff_offsets(source, output)
    outside = changed - permitted
    if outside:
        raise BuildError(
            f"final image changes undeclared input byte at {min(outside):#x}"
        )
    return len(changed), len(permitted), len(changed & checksum_offsets)


def build_image(
    source,
    *,
    rom=AUTO_ROM,
    profile=None,
    source_name="<memory>",
):
    """Build and verify one complete ROM from its registered stock image
    without writing files."""
    source = bytes(source)
    selected_rom, detection = select_rom(source, rom)
    context = _series_context(selected_rom)
    try:
        target = runtime_targets.load_runtime_target(selected_rom)
    except runtime_targets.RuntimeTargetError as error:
        raise BuildError(str(error)) from error
    source_verification = _require_stock(source, source_name, target)
    if profile is None:
        profile = builtin_profile(context.key)
    if not isinstance(profile, Profile):
        raise BuildError("profile must be a build_rom.Profile")
    if profile.rom not in (selected_rom, context.key):
        raise BuildError(
            f"profile scope {profile.rom!r} does not match selected ROM "
            f"{selected_rom!r} or series {context.key!r}"
        )
    if (
        not isinstance(profile.telemetry, can_telemetry.Configuration)
        or not profile.telemetry.is_valid()
    ):
        raise BuildError("profile CAN telemetry configuration is invalid")
    if (
        target.rolling_layout is not None
        and not profile.calibration.is_valid()
    ):
        raise BuildError("Rolling Launch calibration is invalid")
    if target.rolling_layout is None and (
        profile.calibration.stationary_enable_mask != 0
        or profile.calibration.rolling_enable_mask != 0
    ):
        raise BuildError(
            f"{selected_rom}: Launch Control is unsupported; profile "
            "must leave stationary_enabled_maps and rolling_enabled_maps empty"
        )
    if (
        not isinstance(
            profile.map_switching, map_switching_cruise_free.CruiseFreeConfig
        )
        or not profile.map_switching.is_valid()
    ):
        raise BuildError("profile map_switching configuration is invalid")
    if (
        not isinstance(
            profile.map_switching_eeprom,
            map_switching_eeprom.EepromPersistenceConfig,
        )
        or not profile.map_switching_eeprom.is_valid()
    ):
        raise BuildError(
            "profile map_switching EEPROM persistence configuration is invalid"
        )
    map_layout = target.map_layout
    if (
        map_layout.cruise_free is None
        and profile.map_switching != map_switching_cruise_free.CruiseFreeConfig()
    ):
        raise BuildError(
            f"{selected_rom}: cruise-free map switching settings are not "
            "supported on this ROM"
        )
    if (
        map_layout.eeprom_persistence is None
        and profile.map_switching_eeprom
        != map_switching_eeprom.EepromPersistenceConfig()
    ):
        raise BuildError(
            f"{selected_rom}: EEPROM persistence settings are not "
            "supported on this ROM"
        )
    if (
        not isinstance(profile.rotational_idle, rotational_idle.Calibration)
        or not profile.rotational_idle.is_valid()
    ):
        raise BuildError("profile Rotational Idle configuration is invalid")
    if (
        target.rotational_idle_layout is None
        and profile.rotational_idle != rotational_idle.Calibration()
    ):
        raise BuildError(
            f"{selected_rom}: Rotational Idle settings are not "
            "supported on this ROM"
        )
    if not isinstance(profile.live_tuning, live_tuning.LiveTuningConfig):
        raise BuildError("profile Live Tuning configuration is invalid")
    if target.live_tuning_layout is None:
        if (
            profile.live_tuning_explicit
            or profile.live_tuning != _default_live_tuning_for_scope(selected_rom)
        ):
            raise BuildError(
                f"{selected_rom}: Live Tuning settings are not "
                "supported on this ROM"
            )
    else:
        try:
            live_tuning.require_structural_config_for_rom(
                selected_rom, profile.live_tuning
            )
        except ValueError as error:
            raise BuildError(
                f"profile Live Tuning configuration is invalid: {error}"
            ) from error
    cruise_free_bytes = (
        profile.map_switching.to_bytes()
        if map_layout.cruise_free is not None
        else None
    )
    eeprom_bytes = (
        profile.map_switching_eeprom.to_bytes()
        if map_layout.eeprom_persistence is not None
        else None
    )
    launch_layout = target.rolling_layout
    telemetry_layout = target.telemetry_layout
    ri_layout = target.rotational_idle_layout
    lt_layout = target.live_tuning_layout
    map_payloads = target.map_payloads
    launch_payloads = target.rolling_payloads
    telemetry_payloads = target.telemetry_payloads
    ri_payloads = target.rotational_idle_payloads
    lt_payloads = target.live_tuning_payloads
    checksum_layout = target.checksum_layout
    try:
        component_offsets = _component_offsets(
            map_layout,
            launch_layout,
            telemetry_layout,
            checksum_layout,
            ri_layout=ri_layout,
            lt_layout=lt_layout,
        )
        map_result = apply_map_switching.patch_image(
            source,
            layout=map_layout,
            blobs=map_payloads,
            source_name=f"{source_name} {selected_rom}",
            stock_image=target.stock_image,
            checksum_layout=checksum_layout,
            cruise_free_config=cruise_free_bytes,
            eeprom_config=eeprom_bytes,
        )
        map_stage = map_result.data

        launch_result = None
        efficiency = b""
        if launch_layout is not None:
            # A build starts from the stock image, whose F derives E; a
            # calibration transfer derives E again from the transferred F.
            efficiency = efficiency_table(source)
            launch_result = apply_launch_control.patch_image(
                map_stage,
                calibration=profile.calibration,
                efficiency=efficiency,
                map_layout=map_layout,
                rolling_layout=launch_layout,
                map_payloads=map_payloads,
                rolling_payloads=launch_payloads,
                source_name=f"{source_name} complete map stage",
                expected_source_sha256=sha256(map_stage),
                checksum_layout=checksum_layout,
            )
            rolling_stage = launch_result.data
        else:
            rolling_stage = map_stage
        telemetry_result = None
        if telemetry_layout is not None:
            telemetry_result = apply_can_telemetry.patch_image(
                rolling_stage,
                configuration=profile.telemetry,
                telemetry_layout=telemetry_layout,
                telemetry_payloads=telemetry_payloads,
                launch_layout=launch_layout,
                launch_payloads=launch_payloads,
                source_name=f"{source_name} complete lower runtime stage",
                expected_source_sha256=sha256(rolling_stage),
                checksum_layout=checksum_layout,
                require_rolling_endpoint=launch_layout is not None,
            )
            telemetry_stage = telemetry_result.data
        else:
            telemetry_stage = rolling_stage
        ri_result = None
        if ri_layout is not None:
            ri_result = apply_rotational_idle.patch_image(
                telemetry_stage,
                calibration=profile.rotational_idle,
                ri_layout=ri_layout,
                ri_payloads=ri_payloads,
                telemetry_layout=telemetry_layout,
                telemetry_payloads=telemetry_payloads,
                source_name=f"{source_name} complete CAN telemetry stage",
                expected_source_sha256=sha256(telemetry_stage),
                checksum_layout=checksum_layout,
            )
            rotational_idle_stage = ri_result.data
        else:
            rotational_idle_stage = telemetry_stage
        lt_result = None
        if lt_layout is not None:
            lt_result = apply_live_tuning.patch_image(
                rotational_idle_stage,
                configuration=profile.live_tuning,
                layout=lt_layout,
                blobs=lt_payloads,
                telemetry_layout=telemetry_layout,
                telemetry_payloads=telemetry_payloads,
                ri_layout=ri_layout,
                ri_payloads=ri_payloads,
                map_layout=map_layout,
                map_payloads=map_payloads,
                source_name=(
                    f"{source_name} complete Map Switching stage"
                    if lt_layout.standalone_can
                    else f"{source_name} complete Rotational Idle stage"
                ),
                expected_source_sha256=sha256(rotational_idle_stage),
                checksum_layout=checksum_layout,
            )
            final_data = lt_result.data
        else:
            final_data = rotational_idle_stage
        output_verification = rom_checksums.require_valid(
            final_data,
            checksum_layout,
            f"complete {selected_rom} output",
        )
    except (
        BuildError,
        ValueError,
        rom_checksums.ChecksumError,
        runtime_targets.RuntimeTargetError,
        apply_map_switching.PatchError,
        apply_launch_control.PatchError,
        apply_can_telemetry.PatchError,
        apply_rotational_idle.PatchError,
        apply_live_tuning.PatchError,
    ) as error:
        if isinstance(error, BuildError):
            raise
        raise BuildError(str(error)) from error

    changed, permitted, checksum_changed = _validate_preservation(
        source, final_data, component_offsets, checksum_layout
    )

    return BuildResult(
        data=final_data,
        rom=selected_rom,
        series=context.key,
        detection=detection,
        profile=profile,
        configuration=(
            b"" if launch_result is None else launch_result.configuration
        ),
        telemetry_configuration=(
            b"" if telemetry_result is None else telemetry_result.configuration
        ),
        telemetry_mailbox_record=(
            b"" if telemetry_result is None else telemetry_result.mailbox_record
        ),
        source_sha256=sha256(source),
        map_stage_sha256=sha256(map_stage),
        rolling_stage_sha256=sha256(rolling_stage),
        output_sha256=sha256(final_data),
        output_md5=md5(final_data),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        retained_checksum_calculations=tuple(
            (field, getattr(output_verification.calculated, field))
            for field in output_verification.retained
        ),
        changed_bytes=changed,
        permitted_write_bytes=permitted,
        checksum_changed_bytes=checksum_changed,
        map_instruction_count=map_layout.assembled_instruction_count,
        rolling_instruction_count=(
            0 if launch_result is None else launch_result.instruction_count
        ),
        rolling_code_entry_count=(
            0 if launch_result is None else launch_result.code_entry_count
        ),
        telemetry_instruction_count=(
            0 if telemetry_result is None else telemetry_result.instruction_count
        ),
        telemetry_code_entry_count=(
            0 if telemetry_result is None else telemetry_result.code_entry_count
        ),
        diagnostic_count=(
            0 if launch_result is None else launch_result.diagnostic_count
        ),
        rolling_efficiency=(
            b"" if launch_layout is None else efficiency.to_bytes()
        ),
        map_switching_configuration=cruise_free_bytes or b"",
        map_switching_eeprom_configuration=eeprom_bytes or b"",
        telemetry_stage_sha256=sha256(telemetry_stage),
        rotational_idle_configuration=(
            b"" if ri_result is None else ri_result.configuration
        ),
        rotational_idle_instruction_count=(
            0 if ri_result is None else ri_result.instruction_count
        ),
        rotational_idle_code_entry_count=(
            0 if ri_result is None else ri_result.code_entry_count
        ),
        rotational_idle_diagnostic_count=(
            0 if ri_result is None else ri_result.diagnostic_count
        ),
        rotational_idle_stage_sha256=sha256(rotational_idle_stage),
        live_tuning_configuration=(
            b"" if lt_result is None else lt_result.configuration
        ),
        live_tuning_instruction_count=(
            0 if lt_result is None else lt_result.instruction_count
        ),
        live_tuning_code_entry_count=(
            0 if lt_result is None else lt_result.code_entry_count
        ),
    )


def _scan_runtime_magics(data):
    """Return any known runtime configuration magic headers found at or above 0x8200."""
    body = data[rom_supersessions.LOW_ROM_END :]
    return tuple(
        magic.decode("ascii")
        for magic in RUNTIME_MAGIC_HEADERS
        if magic in body
    )


def build_superseded_image(
    source,
    *,
    rom=AUTO_ROM,
    profile=None,
    source_name="<memory>",
    discard_source_calibrations=False,
    supersessions=None,
):
    """Build a complete runtime image on declared target v3 and splice source v2 low-ROM."""
    source = bytes(source)
    try:
        registry = (
            rom_supersessions.load_registry()
            if supersessions is None
            else supersessions
        )
        rom_supersessions.check_single_hop_acyclic(
            registry, source_name=source_name
        )
        source_rom_id = rom_supersessions.extract_embedded_rom_id(source)
    except rom_supersessions.SupersessionError as error:
        raise BuildError(f"{source_name}: {error}") from error

    entry = registry.get(source_rom_id)
    if entry is None:
        raise BuildError(
            f"{source_name}: source ROM {source_rom_id!r} has no declared "
            "supersession entry in defs/rom-supersessions.toml"
        )

    requested = str(rom).strip()
    if requested.lower() == AUTO_ROM:
        target_rom = entry.target
        detection = "supersession-auto"
    else:
        selected_target = requested.upper()
        if selected_target != entry.target:
            raise BuildError(
                f"{source_name}: declared supersession for {source_rom_id} "
                f"targets {entry.target}, not {selected_target}"
            )
        target_rom = entry.target
        detection = "supersession-explicit"

    if target_rom not in SUPPORTED_ROMS:
        raise BuildError(
            f"{source_name}: supersession target {target_rom} is not a "
            f"runtime-supported builder target ({', '.join(SUPPORTED_ROMS)})"
        )

    try:
        key32, bl_sha = rom_supersessions.verify_source_image(
            entry, source, source_name=source_name
        )
        boot_ok, boot_stored, boot_calc = rom_supersessions.verify_boot_sum16(source)
    except rom_supersessions.SupersessionError as error:
        raise BuildError(str(error)) from error
    if not boot_ok:
        raise BuildError(
            f"{source_name}: source {source_rom_id} boot_sum16 mismatch "
            f"(stored={boot_stored:#06x}, calculated={boot_calc:#06x})"
        )
    if not flasher_crypto.has_valid_boot_header_flags(source):
        raise BuildError(
            f"{source_name}: source {source_rom_id} low-ROM boot header flags invalid "
            f"(0x8000=0x{source[0x8000]:02x}, 0x8080=0x{source[0x8080]:02x})"
        )

    found_magics = _scan_runtime_magics(source)
    if found_magics and not discard_source_calibrations:
        raise BuildError(
            f"{source_name}: source {source_rom_id} carries runtime magic headers "
            f"({', '.join(found_magics)}); pass --discard-source-calibrations to "
            f"explicitly discard source calibrations and build clean {target_rom} baseline"
        )

    try:
        registered_images = rom_homology.load_images(include_parked=True)
    except rom_homology.HomologyError as error:
        raise BuildError(f"ROM image registry is invalid: {error}") from error

    splice_offset = rom_supersessions.LOW_ROM_END
    if source_rom_id in registered_images:
        stock_v2 = registered_images[source_rom_id].data
        if (
            source[splice_offset:] != stock_v2[splice_offset:]
            and not discard_source_calibrations
        ):
            raise BuildError(
                f"{source_name}: source {source_rom_id} differs from registered stock "
                "above 0x8200; pass --discard-source-calibrations to explicitly "
                f"discard source calibrations and build clean {target_rom} baseline"
            )
    elif not discard_source_calibrations:
        raise BuildError(
            f"{source_name}: source {source_rom_id} is not registered in "
            "rom-images/roms.csv so calibrations cannot be verified as stock; "
            "pass --discard-source-calibrations to explicitly build on clean "
            f"{target_rom} stock baseline"
        )

    try:
        target = runtime_targets.load_runtime_target(target_rom)
    except runtime_targets.RuntimeTargetError as error:
        raise BuildError(str(error)) from error

    try:
        rom_supersessions.verify_source_image(
            entry,
            target.stock_image.data,
            source_name=f"{target_rom} stock target",
        )
    except rom_supersessions.SupersessionError as error:
        raise BuildError(str(error)) from error

    built_v3 = build_image(
        target.stock_image.data,
        rom=target_rom,
        profile=profile,
        source_name=f"{target_rom} stock",
    )

    spliced = source[:splice_offset] + built_v3.data[splice_offset:]
    if len(spliced) != len(built_v3.data) or len(spliced) != entry.flash_size:
        raise BuildError(
            f"{source_name}: spliced output size {len(spliced):#x} differs from "
            f"target size {len(built_v3.data):#x}"
        )
    if spliced[:splice_offset] != source[:splice_offset]:
        raise BuildError(
            f"{source_name}: spliced low-ROM [0x0000..0x8200) differs from source"
        )
    if spliced[splice_offset:] != built_v3.data[splice_offset:]:
        raise BuildError(
            f"{source_name}: spliced application [0x8200..end) differs from built {target_rom}"
        )

    verify_layout = target.checksum_layout
    if verify_layout.build_stock_prefix is not None:
        prefix = verify_layout.build_stock_prefix
        if prefix.end > splice_offset:
            raise BuildError(
                f"{source_name}: target {target_rom} build_stock_prefix.end "
                f"({prefix.end:#x}) exceeds low-ROM splice boundary ({splice_offset:#x})"
            )
        if prefix.retained_sum16 == "vector_sum16":
            vector_domain = next(
                (d for d in verify_layout.sum16_domains if d.key == "vector_sum16"),
                None,
            )
            if vector_domain is None:
                raise BuildError(
                    f"{source_name}: target {target_rom} layout lacks vector_sum16 domain"
                )
            off = vector_domain.field
            expected_word = target.stock_image.data[off : off + 2]
            actual_word = source[off : off + 2]
            if actual_word != expected_word:
                raise BuildError(
                    f"{source_name}: source {source_rom_id} retained vector_sum16 at "
                    f"{off:#x} (0x{int.from_bytes(actual_word, 'big'):04x}) differs from "
                    f"target {target_rom} (0x{int.from_bytes(expected_word, 'big'):04x})"
                )
        verify_layout = replace(
            verify_layout,
            build_stock_prefix=replace(
                prefix,
                sha256=sha256(source[: prefix.end]),
            ),
        )
    try:
        spliced_verification = rom_checksums.require_valid(
            spliced,
            verify_layout,
            f"spliced {source_rom_id}->{target_rom} output",
        )
    except rom_checksums.ChecksumError as error:
        raise BuildError(str(error)) from error

    source_checksums = rom_checksums.ChecksumValues(
        sum16_a=int.from_bytes(source[0x8200:0x8202], "big"),
        sum16_b=int.from_bytes(source[0x20000:0x20002], "big"),
        extra=(("boot_sum16", boot_stored),),
    )
    supersession_meta = {
        "source_rom_id": source_rom_id,
        "target_rom_id": target_rom,
        "source_sha256": sha256(source),
        "bootloader_sha256": bl_sha,
        "bootloader_range": (
            f"0x{rom_supersessions.BOOTLOADER_HASH_START:04x}"
            f"..0x{rom_supersessions.BOOTLOADER_HASH_END:04x}"
        ),
        "key32_5fe0": f"0x{key32:08x}",
        "bootloader_preserved": True,
        "required_write_mode": "full",
        "discard_source_calibrations": bool(discard_source_calibrations),
        "target_stock_sha256": built_v3.source_sha256,
        "target_built_sha256": built_v3.output_sha256,
        "trim_scope": entry.trim_scope,
        "tcm_pairing_note": entry.tcm_pairing_note,
    }

    return replace(
        built_v3,
        data=spliced,
        detection=detection,
        source_sha256=sha256(source),
        output_sha256=sha256(spliced),
        output_md5=md5(spliced),
        source_checksums=source_checksums,
        output_checksums=spliced_verification.stored,
        retained_checksum_calculations=tuple(
            (field, getattr(spliced_verification.calculated, field))
            for field in spliced_verification.retained
        ),
        supersession=supersession_meta,
    )


def upgrade_image(source, *, rom=AUTO_ROM, source_name="<memory>", profile=None):
    """Compose the current runtime while preserving an existing calibration.

    Without ``profile`` the input must carry Rolling Launch settings that the
    current profile schema expresses. A ``profile`` states the Rolling Launch
    settings explicitly, as the settings of a historical endpoint have no
    current form; the CAN telemetry settings always come from the input."""
    from patches import apply_calibration, extract_calibration, runtime_endpoints

    source = bytes(source)
    explicit = profile is not None
    try:
        extraction = extract_calibration.extract(source, rom=rom, source_name=source_name)
        selected = extraction.calibration.rom
        states = dict(extraction.calibration.source)
        if states["map_switching"] == extract_calibration.ABSENT:
            raise BuildError(
                "upgrade requires an existing runtime; build the stock image "
                "and apply its calibration instead"
            )
        if not explicit:
            if extraction.unexpressed or extraction.rolling is None:
                endpoint = states["rolling_launch"]
                raise BuildError(
                    f"Rolling Launch settings of endpoint {endpoint!r} have no "
                    f"profile schema {PROFILE_SCHEMA_VERSION} form; upgrade "
                    "with an explicit profile or with Rolling Launch disabled"
                )
            calibration = extraction.rolling
            name, scope, origin, digest = (
                "Preserved input settings", selected, source_name, None
            )
        else:
            if not isinstance(profile, Profile):
                raise BuildError("profile must be a build_rom.Profile")
            calibration = profile.calibration
            # The build refuses a profile of another ROM scope.
            name, scope, origin, digest = (
                profile.name, profile.rom, profile.source, profile.sha256
            )
        target = runtime_targets.load_runtime_target(selected)
        default_cf = map_switching_cruise_free.CruiseFreeConfig()
        default_ee = map_switching_eeprom.EepromPersistenceConfig()
        ms_cfg = (
            profile.map_switching
            if explicit
            and (
                profile.map_switching_explicit
                or profile.map_switching != default_cf
            )
            else extraction.map_switching or default_cf
        )
        ee_cfg = (
            profile.map_switching_eeprom
            if explicit
            and (
                profile.map_switching_eeprom_explicit
                or profile.map_switching_eeprom != default_ee
            )
            else extraction.map_switching_eeprom or default_ee
        )
        default_ri = rotational_idle.Calibration()
        ri_cfg = (
            profile.rotational_idle
            if explicit
            and (
                profile.rotational_idle_explicit
                or profile.rotational_idle != default_ri
            )
            else extraction.rotational_idle or default_ri
        )
        default_lt = _default_live_tuning_for_scope(selected)
        lt_overridden = explicit and (
            profile.live_tuning_explicit
            or profile.live_tuning != default_lt
        )
        lt_cfg = (
            profile.live_tuning
            if lt_overridden
            else extraction.live_tuning or default_lt
        )
        profile = Profile(name=name, rom=scope, calibration=calibration,
                          telemetry=extraction.telemetry or can_telemetry.default_configuration(),
                          source=origin, sha256=digest, map_switching=ms_cfg,
                          map_switching_eeprom=ee_cfg, rotational_idle=ri_cfg,
                          live_tuning=lt_cfg,
                          live_tuning_explicit=lt_overridden)
        fresh = build_image(target.stock_image.data, rom=selected, profile=profile,
                            source_name=f"{selected} stock")
        application = apply_calibration.apply(
            fresh.data, extraction.calibration, replace_settings=explicit
        )
        # calibration_file v1 pins [settings] to ("rolling_launch", "can_telemetry");
        # map_switching, EEPROM, rotational_idle, and live_tuning travel via Profile.
        if any(
            state != "matched"
            and not (explicit and component == "rolling_launch")
            for component, state in application.settings
        ):
            raise BuildError("upgrade settings do not match the extracted source")
        # The fresh build replaces a historical endpoint, whose writes may lie
        # outside the current component write sets.
        changed, permitted, checksum_changed = _validate_preservation(
            source, application.data,
            _component_offsets(target.map_layout, target.rolling_layout, target.telemetry_layout,
                               target.checksum_layout, ri_layout=target.rotational_idle_layout,
                               lt_layout=target.live_tuning_layout)
            | runtime_endpoints.historical_write_offsets(selected),
            target.checksum_layout)
        checksums = rom_checksums.require_valid(source, target.checksum_layout, source_name)
    except (ValueError, runtime_targets.RuntimeTargetError) as error:
        raise BuildError(str(error)) from error
    efficiency = fresh.rolling_efficiency
    if target.rolling_layout is not None:
        # The application derives E again from the transferred F table.
        span = target.rolling_layout.efficiency
        efficiency = bytes(application.data[span.start : span.end])
    return replace(fresh, data=application.data, source_sha256=sha256(source),
                   rolling_efficiency=efficiency,
                   source_checksums=checksums.stored,
                   output_sha256=sha256(application.data), output_md5=md5(application.data),
                   output_checksums=application.output_checksums,
                   changed_bytes=changed, permitted_write_bytes=permitted,
                   checksum_changed_bytes=checksum_changed,
                   calibration_transfer={
                       "source_runtime": dict(extraction.calibration.source[1:]),
                       "settings": dict(application.settings),
                       "elements": len(extraction.calibration.elements),
                       "fresh_build_sha256": fresh.output_sha256,
                   })


def default_output_path(source):
    try:
        return apply_map_switching.default_output_path(source, "complete")
    except apply_map_switching.PatchError as error:
        raise BuildError(str(error)) from error


def _checksum_dict(values):
    return {name: value for name, value in values.items()}


def _runtime_configuration_data(
    launch_data,
    telemetry_data,
    mailbox_record,
    efficiency=b"",
    ri_data=b"",
    lt_data=b"",
):
    launch = None
    if launch_data:
        calibration = launch_control.Calibration.from_bytes(launch_data)
        settings = asdict(calibration) if calibration.is_valid() else None
        if settings is not None and isinstance(settings.get("magic"), (bytes, bytearray)):
            settings["magic"] = settings["magic"].decode("ascii")
        launch = {
            "configuration_hex": launch_data.hex(),
            "efficiency_hex": efficiency.hex(),
            "settings": settings,
        }
    telemetry = None
    if telemetry_data:
        telemetry = {
            "configuration_hex": telemetry_data.hex(),
            "mailbox_record_hex": mailbox_record.hex(),
            "settings": asdict(can_telemetry.Configuration.from_bytes(telemetry_data)),
        }
    result = {"rolling_launch": launch, "can_telemetry": telemetry}
    if ri_data:
        ri_cal = rotational_idle.Calibration.from_bytes(ri_data)
        ri_settings = asdict(ri_cal) if ri_cal.is_valid() else None
        result["rotational_idle"] = {
            "configuration_hex": ri_data.hex(),
            "settings": ri_settings,
        }
    if lt_data:
        lt_cfg = live_tuning.decode_config(lt_data)
        result["live_tuning"] = {
            "build_fingerprint": lt_cfg.build_fingerprint,
            "pool_size": lt_cfg.pool_size,
            "max_slots": lt_cfg.max_slots,
            "scalar_count": lt_cfg.scalar_count,
            "cap_flags": lt_cfg.cap_flags,
        }
    return result


def manifest_data(result, input_path, output_path):
    """Return the deterministic JSON manifest payload for one output."""
    calibration = result.profile.calibration
    document = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "series": result.series,
        "rom": result.rom,
        "detection": result.detection,
        "input": {
            "path": str(Path(input_path).resolve()),
            "sha256": result.source_sha256,
            "checksums": _checksum_dict(result.source_checksums),
        },
        "profile": {
            "name": result.profile.name,
            "rom": result.profile.rom,
            "source": result.profile.source,
            "sha256": result.profile.sha256,
            "launch_control_supported": result.rolling_instruction_count > 0,
            "stationary_enabled_maps": [
                index + 1
                for index in range(launch_control.SLOT_COUNT)
                if calibration.stationary_enabled_for(index)
            ],
            "rolling_enabled_maps": [
                index + 1
                for index in range(launch_control.SLOT_COUNT)
                if calibration.rolling_enabled_for(index)
            ],
            "configuration_hex": result.configuration.hex(),
            "can_telemetry": {
                "supported": result.telemetry_instruction_count > 0,
                "enabled": result.profile.telemetry.enabled,
                "can_id": result.profile.telemetry.can_id,
                "schema_crc16": can_telemetry_profile.load_manifest().schema_crc16,
                "tick_divisor": result.profile.telemetry.tick_divisor,
                "configuration_hex": result.telemetry_configuration.hex(),
                "mailbox_record_hex": result.telemetry_mailbox_record.hex(),
            },
        },
        "stages": {
            "map_switching_sha256": result.map_stage_sha256,
            "rolling_launch_sha256": result.rolling_stage_sha256,
            "can_telemetry_sha256": (
                result.telemetry_stage_sha256 or result.output_sha256
            ),
            **(
                {
                    "rotational_idle_sha256": (
                        result.rotational_idle_stage_sha256
                        or result.output_sha256
                    )
                }
                if result.rotational_idle_instruction_count > 0
                else {}
            ),
            **(
                {"live_tuning_sha256": result.output_sha256}
                if result.live_tuning_instruction_count > 0
                else {}
            ),
        },
        "output": {
            "path": str(Path(output_path).resolve()),
            "sha256": result.output_sha256,
            "md5": result.output_md5,
            "checksums": _checksum_dict(result.output_checksums),
            "hardware_status": "UNTESTED",
            "configuration": _runtime_configuration_data(
                result.configuration,
                result.telemetry_configuration,
                result.telemetry_mailbox_record,
                result.rolling_efficiency,
                result.rotational_idle_configuration,
                result.live_tuning_configuration,
            ),
        },
        "audit": {
            "changed_bytes": result.changed_bytes,
            "permitted_write_bytes": result.permitted_write_bytes,
            "checksum_changed_bytes": result.checksum_changed_bytes,
            "map_instruction_count": result.map_instruction_count,
            "rolling_instruction_count": result.rolling_instruction_count,
            "rolling_code_entry_count": result.rolling_code_entry_count,
            "telemetry_instruction_count": (
                result.telemetry_instruction_count
            ),
            "telemetry_code_entry_count": (
                result.telemetry_code_entry_count
            ),
            "diagnostic_count": result.diagnostic_count,
            **(
                {
                    "rotational_idle_instruction_count": (
                        result.rotational_idle_instruction_count
                    ),
                    "rotational_idle_code_entry_count": (
                        result.rotational_idle_code_entry_count
                    ),
                    "rotational_idle_diagnostic_count": (
                        result.rotational_idle_diagnostic_count
                    ),
                }
                if result.rotational_idle_instruction_count > 0
                else {}
            ),
            **(
                {
                    "live_tuning_instruction_count": (
                        result.live_tuning_instruction_count
                    ),
                    "live_tuning_code_entry_count": (
                        result.live_tuning_code_entry_count
                    ),
                }
                if result.live_tuning_instruction_count > 0
                else {}
            ),
        },
    }
    if result.calibration_transfer is not None:
        document["calibration_transfer"] = result.calibration_transfer
        if result.live_tuning_instruction_count > 0:
            document["stages"]["live_tuning_sha256"] = result.calibration_transfer["fresh_build_sha256"]
        elif result.rotational_idle_instruction_count > 0:
            document["stages"]["rotational_idle_sha256"] = result.calibration_transfer["fresh_build_sha256"]
        else:
            document["stages"]["can_telemetry_sha256"] = result.calibration_transfer["fresh_build_sha256"]
        document["stages"]["calibration_sha256"] = result.output_sha256
    if result.supersession is not None:
        document["supersession"] = result.supersession
        if result.live_tuning_instruction_count > 0:
            document["stages"]["live_tuning_sha256"] = result.supersession["target_built_sha256"]
        elif result.rotational_idle_instruction_count > 0:
            document["stages"]["rotational_idle_sha256"] = result.supersession["target_built_sha256"]
        else:
            document["stages"]["can_telemetry_sha256"] = result.supersession["target_built_sha256"]
        document["stages"]["supersession_splice_sha256"] = result.output_sha256
    if result.retained_checksum_calculations:
        document["audit"]["retained_checksums"] = {
            field: {"stored": getattr(result.output_checksums, field),
                    "calculated": calculated}
            for field, calculated in result.retained_checksum_calculations
        }
    return document


def artifact_contents(result, input_path, output_path):
    output_path = Path(output_path)
    sha_path = output_path.with_name(f"{output_path.name}.sha256")
    md5_path = output_path.with_name(f"{output_path.name}.md5")
    manifest_path = output_path.with_name(f"{output_path.name}.manifest.json")
    manifest = json.dumps(
        manifest_data(result, input_path, output_path),
        indent=2,
        sort_keys=True,
    ) + "\n"
    return {
        output_path: result.data,
        sha_path: (
            f"{result.output_sha256} *{output_path.name}\n".encode("ascii")
        ),
        md5_path: (
            f"{result.output_md5} *{output_path.name}\n".encode("ascii")
        ),
        manifest_path: manifest.encode("utf-8"),
    }


def write_artifacts(result, input_path, output_path):
    """Create all output artifacts exclusively or accept an identical set."""
    artifacts = artifact_contents(result, input_path, output_path)
    try:
        return apply_map_switching._publish_artifacts(
            artifacts, Path(output_path)
        )
    except apply_map_switching.PatchError as error:
        raise BuildError(str(error)) from error


def _format_checksums(values):
    return ",".join(f"{name}={value:#x}" for name, value in values.items())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="input ROM image")
    parser.add_argument(
        "--rom",
        default=AUTO_ROM,
        metavar="auto|ROM",
        help="exact ROM selector; defaults to immutable-byte detection",
    )
    parser.add_argument(
        "--profile",
        type=Path,
        help="strict local TOML calibration profile",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="output path; defaults to INPUT-complete.bin",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="build and verify in memory without writing artifacts",
    )
    parser.add_argument("--upgrade", action="store_true",
                        help="preserve calibration and runtime settings from a registered existing image; "
                             "--profile replaces its Rolling Launch settings")
    parser.add_argument("--disable-launch-control", action="store_true",
                        help="with --upgrade, build with Launch Control disabled on every map")
    parser.add_argument(
        "--allow-supersession",
        action="store_true",
        help=(
            "opt-in factory ROM supersession (v2 -> v3): validate a full source "
            "ECU backup against defs/rom-supersessions.toml, build on registered "
            "stock target v3, and splice source low-ROM [0x0000..0x8200)"
        ),
    )
    parser.add_argument(
        "--discard-source-calibrations",
        action="store_true",
        help=(
            "with --allow-supersession, explicitly discard source calibrations "
            "and build on the clean target stock baseline"
        ),
    )
    args = parser.parse_args(argv)
    if args.disable_launch_control and (not args.upgrade or args.profile):
        parser.error("--disable-launch-control takes --upgrade and no --profile")
    if args.discard_source_calibrations and not args.allow_supersession:
        parser.error("--discard-source-calibrations requires --allow-supersession")
    if args.allow_supersession and args.upgrade:
        parser.error("--allow-supersession cannot be combined with --upgrade")

    try:
        source = args.input.read_bytes()
        profile = load_profile(args.profile) if args.profile else None
        if args.disable_launch_control:
            selected, _detection = select_rom(source, args.rom)
            profile = builtin_profile(_series_context(selected).key)
        if args.allow_supersession:
            result = build_superseded_image(
                source,
                rom=args.rom,
                profile=profile,
                source_name=str(args.input),
                discard_source_calibrations=args.discard_source_calibrations,
            )
        elif args.upgrade:
            result = upgrade_image(source, rom=args.rom, source_name=str(args.input), profile=profile)
        else:
            result = build_image(source, rom=args.rom, profile=profile, source_name=str(args.input))
    except (OSError, BuildError) as error:
        parser.error(str(error))

    calibration = result.profile.calibration
    print(
        f"status=PASS series={result.series} rom={result.rom} "
        f"detection={result.detection}"
    )
    if result.supersession is not None:
        sup = result.supersession
        print(
            f"supersession={sup['source_rom_id']}->{sup['target_rom_id']} "
            f"bootloader_sha256={sup['bootloader_sha256']} "
            f"discard_source_calibrations={str(sup['discard_source_calibrations']).lower()}"
        )
    print(
        f"source={args.input} source_sha256={result.source_sha256} "
        f"source_checksums={_format_checksums(result.source_checksums)}"
    )
    print(
        f"profile={result.profile.name} "
        f"stationary_enable_mask={calibration.stationary_enable_mask:#04x} "
        f"rolling_enable_mask={calibration.rolling_enable_mask:#04x} "
        f"configuration={result.configuration.hex()}"
    )
    telemetry = result.profile.telemetry
    print(
        f"can_telemetry_enabled={str(telemetry.enabled).lower()} "
        f"can_id={telemetry.can_id:#05x} "
        f"schema_crc16={can_telemetry_profile.load_manifest().schema_crc16:#06x} "
        f"tick_divisor={telemetry.tick_divisor} "
        f"configuration={result.telemetry_configuration.hex()} "
        f"mailbox_record={result.telemetry_mailbox_record.hex()}"
    )
    print(
        f"map_stage_sha256={result.map_stage_sha256} "
        f"rolling_stage_sha256={result.rolling_stage_sha256}"
    )
    print(
        f"output_sha256={result.output_sha256} md5={result.output_md5} "
        f"output_checksums={_format_checksums(result.output_checksums)}"
    )
    for field, calculated in result.retained_checksum_calculations:
        stored = getattr(result.output_checksums, field)
        print(f"retained_checksum={field} stored={stored:#x} calculated={calculated:#x}")
    print(
        f"changed_bytes={result.changed_bytes} "
        f"permitted_write_bytes={result.permitted_write_bytes} "
        f"checksum_changed_bytes={result.checksum_changed_bytes}"
    )

    if args.verify_only:
        print("no ROM file was written")
        return 0

    try:
        output_path = args.output or default_output_path(args.input)
        if output_path.resolve() == args.input.resolve():
            parser.error("input and output paths must differ")
        created = write_artifacts(
            result, args.input, output_path
        )
    except (OSError, BuildError) as error:
        parser.error(str(error))
    state = "created" if created else "already_exact"
    print(f"output={output_path} status={state} artifacts=4")
    print(f"manifest={output_path.name}.manifest.json hardware_status=UNTESTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
