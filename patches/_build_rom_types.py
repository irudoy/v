"""Core types, constants, series registry, and preservation helpers for build_rom."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
from itertools import chain

from patches import byte_diff
from patches import can_telemetry
from patches import can_telemetry_compose
from patches import jk08a_checksums as canonical_checksums
from patches import jk08a_runtime_reservations
from patches import launch_control
from patches import launch_control_compose
from patches import live_tuning
from patches import live_tuning_compose
from patches import map_switching_compose
from patches import map_switching_cruise_free
from patches import map_switching_eeprom
from patches import map_switching_layout
from patches import rom_checksums
from patches import rotational_idle
from patches import rotational_idle_compose
from patches import runtime_targets
from tools import rom_homology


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
