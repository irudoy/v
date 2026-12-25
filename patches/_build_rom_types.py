"""Core types, constants, series registry, and preservation helpers for build_rom."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import cache
from itertools import chain
from typing import TYPE_CHECKING

from romcore import rom_checksums, rom_homology

from patches import byte_diff, jk08a_runtime_reservations, runtime_targets
from patches import jk08a_checksums as canonical_checksums
from patches.can_telemetry import can_telemetry, can_telemetry_compose
from patches.launch_control import launch_control, launch_control_compose
from patches.live_tuning import live_tuning, live_tuning_compose
from patches.map_switching import map_switching_compose, map_switching_layout
from patches.map_switching.map_switching_cruise_free import CruiseFreeConfig
from patches.map_switching.map_switching_eeprom import EepromPersistenceConfig
from patches.rotational_idle import rotational_idle_compose
from patches.rotational_idle.rotational_idle import Calibration as RotationalIdleCalibration

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from patches.can_telemetry import can_telemetry_layout
    from patches.launch_control import launch_control_layout
    from patches.live_tuning import live_tuning_layout
    from patches.live_tuning.live_tuning import LiveTuningConfig
    from patches.rotational_idle import rotational_idle_layout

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

PROFILE_REQUIRED_ROOT_KEYS = frozenset(("schema_version", "rom", "name", "launch_control"))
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
MAP_SWITCHING_PROFILE_KEYS = frozenset(
    (
        "ascd_enabled",
        "cruise_free_enabled",
        "tach_allowed",
        "mil_enabled",
        *MAP_SWITCHING_INTEGER_KEYS,
        *MAP_SWITCHING_EEPROM_KEYS,
    )
)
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
LAUNCH_CONTROL_PROFILE_KEYS = frozenset(
    (
        "stationary_enabled_maps",
        "rolling_enabled_maps",
        *LAUNCH_CONTROL_INTEGER_KEYS,
        *LAUNCH_CONTROL_SLOT_KEYS,
    )
)
TRIM_TABLE_ADDRESS = launch_control_compose.TRIM_TABLE_ADDRESS
TRIM_AXIS_ADDRESS = launch_control_compose.TRIM_AXIS_ADDRESS
TRIM_POINTS = launch_control_compose.TRIM_POINTS
TELEMETRY_PROFILE_KEYS = frozenset(("enabled", "can_id", "tick_divisor"))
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
ROTATIONAL_IDLE_PROFILE_KEYS = frozenset(
    (
        "enabled_maps",
        *ROTATIONAL_IDLE_INTEGER_KEYS,
        *ROTATIONAL_IDLE_SLOT_KEYS,
    )
)
LIVE_TUNING_PROFILE_KEYS = frozenset(
    (
        "build_fingerprint",
        "session_key",
    )
)


class BuildError(ValueError):
    """Raised when ROM selection, composition, or artifact checks fail."""


@dataclass(frozen=True)
class SeriesContext:
    key: str
    canonical_rom: str
    members: tuple[str, ...]
    images: dict[str, rom_homology.Image]


def default_live_tuning_for_scope(rom: str) -> LiveTuningConfig:
    """Return the canonical default Live Tuning config for ``rom`` or family."""
    key = str(rom).strip()
    if (
        key.upper() in runtime_targets.SH7059_1ME3B_ROMS
        or key.lower() == runtime_targets.SH7059_1ME3B_FAMILY
    ):
        return live_tuning.default_1me3b_config()
    return live_tuning.default_jk08a_config()


_default_live_tuning_for_scope = default_live_tuning_for_scope


def _make_live_tuning_for_scope(
    rom: str,
    *,
    build_fingerprint: int,
    session_key: int | None,
) -> LiveTuningConfig:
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
    map_switching: CruiseFreeConfig = field(default_factory=CruiseFreeConfig)
    map_switching_eeprom: EepromPersistenceConfig = field(default_factory=EepromPersistenceConfig)
    map_switching_explicit: bool = False
    map_switching_eeprom_explicit: bool = False
    rotational_idle: RotationalIdleCalibration = field(default_factory=RotationalIdleCalibration)
    rotational_idle_explicit: bool = False
    live_tuning: LiveTuningConfig | None = None
    live_tuning_explicit: bool = False

    def __post_init__(self) -> None:
        if self.live_tuning is None:
            object.__setattr__(self, "live_tuning", default_live_tuning_for_scope(self.rom))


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
    calibration_transfer: dict[str, object] | None = None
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
    supersession: dict[str, object] | None = None


@dataclass(frozen=True)
class _ExpectedFamily:
    kind: str
    canonical: str
    mcu: str
    flash_size: int
    same_address_inheritance: bool
    members: tuple[str, ...]


_EXPECTED_FAMILIES: dict[str, _ExpectedFamily] = {
    runtime_targets.EXACT_FAMILY: _ExpectedFamily(
        kind="exact-code",
        canonical=CANONICAL_ROM,
        mcu="SH7058",
        flash_size=0x100000,
        same_address_inheritance=True,
        members=runtime_targets.EXACT_ROMS,
    ),
    runtime_targets.RELOCATED_8MFK_FAMILY: _ExpectedFamily(
        kind="near-code",
        canonical="JK00D",
        mcu="SH7058",
        flash_size=0x100000,
        same_address_inheritance=False,
        members=runtime_targets.RELOCATED_8MFK_ROMS,
    ),
    runtime_targets.SH7059_1ND_FAMILY: _ExpectedFamily(
        kind="exact-code",
        canonical="1ND0A",
        mcu="SH7059",
        flash_size=0x180000,
        same_address_inheritance=True,
        members=runtime_targets.SH7059_1ND_ROMS,
    ),
    runtime_targets.SH7059_1ME3B_FAMILY: _ExpectedFamily(
        kind="distinct-code",
        canonical="1ME3B",
        mcu="SH7059",
        flash_size=0x180000,
        same_address_inheritance=False,
        members=runtime_targets.SH7059_1ME3B_ROMS,
    ),
    runtime_targets.SH7059_1EK7A_FAMILY: _ExpectedFamily(
        kind="distinct-code",
        canonical="1EK7A",
        mcu="SH7059",
        flash_size=0x180000,
        same_address_inheritance=False,
        members=runtime_targets.SH7059_1EK7A_ROMS,
    ),
    runtime_targets.SH7058_JK78C_FAMILY: _ExpectedFamily(
        kind="distinct-code",
        canonical="JK78C",
        mcu="SH7058",
        flash_size=0x100000,
        same_address_inheritance=False,
        members=runtime_targets.SH7058_JK78C_ROMS,
    ),
}


def sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(data).hexdigest()


def md5(data: bytes | bytearray) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _family_members(row: dict[str, object]) -> tuple[str, ...]:
    raw = row.get("members", ())
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(item for item in raw if isinstance(item, str))


@cache
def _series_context(rom: str = CANONICAL_ROM) -> SeriesContext:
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
        (key for key, row in families.items() if rom in _family_members(row)),
        None,
    )
    if family_key is None:
        raise BuildError(f"ROM family registry has no runtime family for {rom}")
    family = families.get(family_key)
    if not isinstance(family, dict):
        raise BuildError(f"ROM family registry has no runtime family for {rom}")
    members = _family_members(family)
    expected = _EXPECTED_FAMILIES.get(family_key)
    if expected is None or any(
        (
            family.get("kind") != expected.kind,
            family.get("canonical") != expected.canonical,
            family.get("mcu") != expected.mcu,
            family.get("flash_size") != expected.flash_size,
            family.get("same_address_inheritance") is not expected.same_address_inheritance,
            members != expected.members,
        )
    ):
        raise BuildError("ROM family registry differs from the locked builder contract")
    return SeriesContext(
        key=family_key,
        canonical_rom=expected.canonical,
        members=members,
        images={member: images[member] for member in members},
    )


def _require_exact_keys(
    table: object,
    expected: Iterable[str],
    context: str,
) -> dict[str, object]:
    if not isinstance(table, dict):
        raise BuildError(f"{context}: expected a TOML table")
    actual = set(table)
    expected_set = set(expected)
    if actual != expected_set:
        missing = sorted(expected_set - actual)
        extra = sorted(actual - expected_set)
        raise BuildError(f"{context}: fields differ; missing={missing}; extra={extra}")
    result: dict[str, object] = {key: value for key, value in table.items() if isinstance(key, str)}
    return result


def efficiency_table(image: bytes | bytearray) -> launch_control.EfficiencyTable:
    """Return the derived efficiency table E of ``image``: E[0] = 1000 and
    E[z] = (256 - F(z)) * 1000 // 256 for every applied trim z = 1..40."""
    try:
        return launch_control_compose.efficiency_table(image)
    except ValueError as error:
        raise BuildError(f"derived trim efficiency table is invalid: {error}") from error


def write_efficiency_table(
    data: bytearray,
    layout: launch_control_layout.Layout,
    image: bytes | bytearray | None = None,
) -> frozenset[int]:
    """Write E derived from F of ``image`` (default ``data``) into the
    efficiency span of ``layout`` and return the written offsets."""
    span = layout.efficiency
    data[span.start : span.end] = efficiency_table(data if image is None else image).to_bytes()
    return frozenset(range(span.start, span.end))


def _slot_values(
    values: dict[str, object],
    key: str,
    path: Path | str,
    default: int = 0,
) -> tuple[int, ...]:
    value = values.get(key, default)
    if isinstance(value, list):
        if len(value) != launch_control.SLOT_COUNT:
            raise BuildError(f"{path}: {key} must hold {launch_control.SLOT_COUNT} values")
        return tuple(_require_integer(item, key) for item in value)
    return (_require_integer(value, key),) * launch_control.SLOT_COUNT


def _parse_enabled_maps(raw_list: object, field_name: str, path: Path | str) -> int:
    if not isinstance(raw_list, list) or any(type(item) is not int for item in raw_list):
        raise BuildError(f"{path}: {field_name} must be an integer array")
    items = [item for item in raw_list if isinstance(item, int)]
    if len(items) != len(set(items)):
        raise BuildError(f"{path}: {field_name} contains duplicates")
    if any(item < 1 or item > launch_control.SLOT_COUNT for item in items):
        raise BuildError(f"{path}: {field_name} values must be in 1..5")
    return sum(1 << (item - 1) for item in items)


def _require_integer(value: object, context: str) -> int:
    if not isinstance(value, int) or type(value) is not int:
        raise BuildError(f"{context}: expected an integer")
    return value


def builtin_profile(rom: str = ROM_SERIES) -> Profile:
    """Return the built-in profile with Launch Control disabled on all maps."""
    return Profile(
        name=DISABLED_PROFILE_NAME,
        rom=rom,
        calibration=launch_control.Calibration(),
        telemetry=can_telemetry.default_configuration(),
        source="builtin",
        sha256=None,
    )


def _range_offsets(ranges: Iterable[map_switching_layout.AddressRange]) -> set[int]:
    return set(chain.from_iterable(range(item.start, item.end) for item in ranges))


def _component_ranges(
    map_layout: map_switching_layout.Layout,
    launch_layout: launch_control_layout.Layout | None,
    telemetry_layout: can_telemetry_layout.Layout | None = None,
    ri_layout: rotational_idle_layout.Layout | None = None,
    lt_layout: live_tuning_layout.Layout | None = None,
) -> tuple[map_switching_layout.AddressRange, ...]:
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
        + (() if ri_layout is None else rotational_idle_compose.composition_write_ranges(ri_layout))
        + (() if lt_layout is None else live_tuning_compose.composition_write_ranges(lt_layout))
    )


def _component_offsets(  # noqa: PLR0913
    map_layout: map_switching_layout.Layout,
    launch_layout: launch_control_layout.Layout | None,
    telemetry_layout: can_telemetry_layout.Layout | None = None,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
    *,
    ri_layout: rotational_idle_layout.Layout | None = None,
    lt_layout: live_tuning_layout.Layout | None = None,
) -> set[int]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    result = _range_offsets(
        _component_ranges(map_layout, launch_layout, telemetry_layout, ri_layout, lt_layout)
    )
    overlap = result & set(rom_checksums.checksum_byte_offsets(checksum_layout))
    if overlap:
        raise BuildError(f"component write set overlaps checksum field at {min(overlap):#x}")
    return result


def _require_stock(
    source: bytes,
    source_name: str,
    target: runtime_targets.RuntimeTarget,
) -> rom_checksums.ChecksumVerification:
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
        return rom_checksums.require_valid(source, target.checksum_layout, source_name)
    except rom_checksums.ChecksumError as error:
        raise BuildError(str(error)) from error


def _probe_rom(source: bytes, rom: str, images: dict[str, rom_homology.Image]) -> bool:
    stock = images[rom].data
    if len(source) != len(stock):
        return False
    start = map_switching_layout.COMPATIBLE_IDENTITY_START
    end = map_switching_layout.COMPATIBLE_IDENTITY_END
    return source[start:end] == stock[start:end]


def _rom_probes() -> dict[str, Callable[[bytes], bool]]:
    """Return the immutable-byte probe registry."""
    _series_context(CANONICAL_ROM)
    _series_context("JK00D")
    _series_context("1ND0A")
    images = rom_homology.load_images()
    return {
        rom: (lambda source, rom=rom: _probe_rom(source, rom, images)) for rom in SUPPORTED_ROMS
    }


def select_rom(source: bytes | bytearray, selector: str = AUTO_ROM) -> tuple[str, str]:
    """Return ``(ROM, detection mode)`` after immutable-byte selection."""
    source = bytes(source)
    requested = str(selector).strip()
    probes = _rom_probes()
    if tuple(probes) != SUPPORTED_ROMS:
        raise BuildError("internal ROM probe registry differs from support list")
    if requested.lower() == AUTO_ROM:
        try:
            matches = [rom for rom, probe in probes.items() if probe(source)]
        except (OSError, ValueError) as error:
            raise BuildError(f"ROM series detection failed: {error}") from error
        if not matches:
            raise BuildError(
                "ROM identity could not be detected from immutable image bytes; "
                f"supported ROMs: {', '.join(SUPPORTED_ROMS)}"
            )
        if len(matches) != 1:
            raise BuildError(f"ROM series detection is ambiguous: {', '.join(matches)}")
        return matches[0], AUTO_ROM

    selected = requested.upper()
    if selected not in SUPPORTED_ROMS:
        raise BuildError(
            f"unsupported ROM selector {selector!r}; supported ROMs: {', '.join(SUPPORTED_ROMS)}"
        )
    return selected, "explicit"


def _validate_preservation(
    source: bytes,
    output: bytes,
    component_offsets: set[int] | frozenset[int],
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> tuple[int, int, int]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    checksum_offsets = set(rom_checksums.checksum_byte_offsets(checksum_layout))
    permitted = component_offsets | checksum_offsets
    changed = byte_diff.diff_offsets(source, output)
    outside = changed - permitted
    if outside:
        raise BuildError(f"final image changes undeclared input byte at {min(outside):#x}")
    return len(changed), len(permitted), len(changed & checksum_offsets)
