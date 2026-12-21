"""Types, constants, binding accessors, and payload lock loader for runtime targets."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import tomllib

from patches import can_telemetry_layout
from patches import can_telemetry_profile
from patches import launch_control_layout
from patches import live_tuning_layout
from patches import map_switching_layout
from patches import rom_address_profiles
from patches import rom_checksums
from patches import rotational_idle_layout
from patches import runtime_bindings
from patches import target_symbols
from tools.mapkit import rom as romkit


DEFAULT_PAYLOADS = Path(__file__).with_name("runtime-target-payloads.toml")
EXACT_FAMILY = "sh7058_7mfkavn86"
RELOCATED_8MFK_FAMILY = "sh7058_8mfk"
SH7059_1ND_FAMILY = "sh7059_1nd"
SH7059_1ME3B_FAMILY = "sh7059_1me3b"
SH7059_1EK7A_FAMILY = "sh7059_1ek7a"
SH7058_JK78C_FAMILY = "sh7058_jk78c"
EXACT_ROMS = ("JK00A", "JK03A", "JK03B", "JK08A")
RELOCATED_8MFK_ROMS = ("JK00C", "JK00D")
SH7059_1ND_ROMS = ("1ND0A", "1ND3B", "JU66B")
SH7059_1ME3B_ROMS = ("1ME3B",)
SH7059_1EK7A_ROMS = ("1EK7A",)
SH7058_JK78C_ROMS = ("JK78C",)
VQ37_RUNTIME_ROMS = (
    SH7059_1ND_ROMS + SH7059_1ME3B_ROMS + SH7059_1EK7A_ROMS + SH7058_JK78C_ROMS
)
VQ37_MAP_VARIANTS = rom_address_profiles.VQ37_MAP_VARIANTS
RELOCATED_ROMS = RELOCATED_8MFK_ROMS + VQ37_RUNTIME_ROMS
SUPPORTED_ROMS = EXACT_ROMS + RELOCATED_ROMS
ZERO_SHA256 = "0" * 64

NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])0x[0-9A-Fa-f]+")

CAN_DYNAMIC_WINDOW_START = target_symbols.CAN_DYNAMIC_WINDOW_START
SH7059_CAN_DYNAMIC_WINDOW_START = target_symbols.SH7059_CAN_DYNAMIC_WINDOW_START

# The dual-CVTC layout reuses the canonical exhaust-target family
# allocation for the target intake-cam family and allocates separate
# storage for the target exhaust-cam family.
INTAKE_CVTC_TARGET_NAME = "Intake CVTC Target - Main"

# The SH7059 VQ37 layouts switch the four 8x8 state-code ignition surfaces
# through an adapter of their own. Its source names the stock lookup and each
# table base of the template layout and the canonical coordinate of each
# pointer table; the projection binds all of them from the address profile.
IGNITION_STATE_ADAPTER_SOURCE = "map-switching-ignition-state-adapter.s"
IGNITION_STATE_TEMPLATE_LAYOUT = "1nd"
IGNITION_STATE_TEMPLATE_LOOKUP = 0x000285B4
IGNITION_STATE_FAMILY_NAMES = {
    "ignition_surface_state_3": (
        "Ignition Timing Surface - VVEL State Code 3"
    ),
    "ignition_surface_state_4": (
        "Ignition Timing Surface - VVEL State Code 4"
    ),
    "ignition_surface_state_5": (
        "Ignition Timing Surface - VVEL State Code 5"
    ),
    "ignition_surface_state_6_7": (
        "Ignition Timing Surface - VVEL State Codes 6 and 7"
    ),
}

# The selector host aborts while the MAIN switch bit of the ASCD flag byte is
# set. Its canonical source tests the bit of the canonical layout, and each
# target tests the bit of its own layout.
ASCD_STATE = "ascd_state/ram"
CANONICAL_ASCD_MAIN_MASK = 0x80
# A one-bit telemetry field carries the bit of the canonical layout, which the
# hosts decode. The capture of a layout that keeps the bit elsewhere moves it
# into the wire bit of the bank byte once the fixed pages are copied, and
# clears the other bits of the byte. A field of the dynamic page moves only
# while the page carries its default row, whose configuration byte is 0; the
# bytes of an installed configuration stay as their slots read them.
# A bank page holds its header byte and seven source bytes.
BANK_PAGE_BYTES = 8
# The capture reaches every moved byte from one base register through the
# 4-bit displacement of mov.b.
BIT_MOVE_REACH = 15
FIXED_PAGE_LOOP_END = (
    "add 0x1,r6\nmov r6,r0\ncmp/eq 0x9,r0\nbf telemetry_build_page_loop\n"
)


class RuntimeTargetError(ValueError):
    """Raised when a target projection or payload lock is incomplete."""


def _binding(read, *args):
    """Read a generated binding without loading the knowledge model."""
    try:
        return read(*args)
    except runtime_bindings.RuntimeBindingsError as error:
        raise RuntimeTargetError(f"runtime bindings: {error}") from error


@lru_cache(maxsize=None)
def canonical_symbols(feature):
    """{key: value} of the JK08A target of a feature: symbol addresses,
    numbers, and record words."""
    return _binding(runtime_bindings.canonical_symbols, feature)


@lru_cache(maxsize=None)
def map_hook_keys(rom):
    """{JK08A hook word: key} of the map hooks of the layout of a ROM."""
    return _binding(runtime_bindings.map_hook_keys, rom)


@lru_cache(maxsize=None)
def ignition_state_template():
    """{family key: (table, pointer table)} that the ignition state adapter
    source names: the table base of each state-code family on the template
    layout and the pointer table of its storage there, less the ROM
    relocation of the layout."""
    return _binding(runtime_bindings.ignition_state_template)


@dataclass(frozen=True)
class PayloadLocks:
    rom: str
    stock_sha256: str
    map_stage_sha256: str
    rolling_stage_sha256: str
    telemetry_stage_sha256: str
    map_payloads: dict[str, bytes]
    rolling_payloads: dict[str, bytes]
    telemetry_payloads: dict[str, bytes]


@dataclass(frozen=True)
class RuntimeTarget:
    rom: str
    family: str
    stock_image: romkit.Image
    checksum_layout: rom_checksums.ChecksumLayout
    map_layout: map_switching_layout.Layout
    rolling_layout: launch_control_layout.Layout | None
    telemetry_layout: can_telemetry_layout.Layout | None
    map_payloads: dict[str, bytes]
    rolling_payloads: dict[str, bytes]
    telemetry_payloads: dict[str, bytes]
    rotational_idle_layout: rotational_idle_layout.Layout | None = None
    rotational_idle_payloads: dict[str, bytes] = field(default_factory=dict)
    live_tuning_layout: live_tuning_layout.Layout | None = None
    live_tuning_payloads: dict[str, bytes] | None = None


@dataclass(frozen=True)
class BitMove:
    """A move of the capture: the bank byte of a one-bit field, its source
    and wire bits, and the bank byte of the dynamic page configuration that
    must be 0 for the move, or None for a field of a fixed page."""

    field: str
    byte: int
    source: int
    wire: int
    configuration: int | None


def _sha256(data):
    return hashlib.sha256(bytes(data)).hexdigest()


def _require_sha256(value, context):
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise RuntimeTargetError(f"{context}: expected lowercase SHA-256")
    return value


def _decode_payloads(row, context, *, allow_empty=False):
    if not isinstance(row, dict) or (not row and not allow_empty):
        qualifier = "a table" if allow_empty else "a nonempty table"
        raise RuntimeTargetError(f"{context}: expected {qualifier}")
    result = {}
    for key, value in row.items():
        if not isinstance(value, str):
            raise RuntimeTargetError(f"{context}.{key}: expected hex text")
        try:
            result[key] = bytes.fromhex("".join(value.split()))
        except ValueError as error:
            raise RuntimeTargetError(
                f"{context}.{key}: invalid payload hex"
            ) from error
    return result


@lru_cache(maxsize=None)
def load_payload_locks(path=DEFAULT_PAYLOADS):
    path = Path(path)
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise RuntimeTargetError(
            f"target payload registry cannot be loaded: {path}: {error}"
        ) from error
    if set(document) != {"schema_version", "target"}:
        raise RuntimeTargetError(
            f"{path}: expected only schema_version and target"
        )
    if document["schema_version"] != 1:
        raise RuntimeTargetError(f"{path}: unsupported schema_version")
    rows = document["target"]
    if not isinstance(rows, dict) or set(rows) != set(RELOCATED_ROMS):
        raise RuntimeTargetError(
            f"{path}: target set differs from {RELOCATED_ROMS}"
        )
    result = {}
    expected = {
        "stock_sha256", "map_stage_sha256", "rolling_stage_sha256",
        "telemetry_stage_sha256", "map_units", "rolling_units",
        "telemetry_units",
    }
    for rom, row in rows.items():
        if not isinstance(row, dict) or set(row) != expected:
            actual = set(row) if isinstance(row, dict) else set()
            raise RuntimeTargetError(
                f"{path} [target.{rom}]: fields differ; "
                f"missing={sorted(expected - actual)}; "
                f"extra={sorted(actual - expected)}"
            )
        result[rom] = PayloadLocks(
            rom=rom,
            stock_sha256=_require_sha256(
                row["stock_sha256"], f"{rom}.stock_sha256"
            ),
            map_stage_sha256=_require_sha256(
                row["map_stage_sha256"], f"{rom}.map_stage_sha256"
            ),
            rolling_stage_sha256=_require_sha256(
                row["rolling_stage_sha256"],
                f"{rom}.rolling_stage_sha256",
            ),
            telemetry_stage_sha256=_require_sha256(
                row["telemetry_stage_sha256"],
                f"{rom}.telemetry_stage_sha256",
            ),
            map_payloads=_decode_payloads(
                row["map_units"], f"{rom}.map_units"
            ),
            rolling_payloads=_decode_payloads(
                row["rolling_units"],
                f"{rom}.rolling_units",
                allow_empty=True,
            ),
            telemetry_payloads=_decode_payloads(
                row["telemetry_units"],
                f"{rom}.telemetry_units",
                allow_empty=True,
            ),
        )
    return result


@lru_cache(maxsize=None)
def ascd_main_mask(layout):
    """The mask of the MAIN switch bit of the ASCD flag byte on a layout."""
    return 1 << _binding(runtime_bindings.layout, layout)["ascd_main_bit"]


@lru_cache(maxsize=None)
def field_bits(layout):
    """{field: (source bit, wire bit)} of the one-bit telemetry fields that a
    layout reads: the bit of the layout and the bit of the canonical layout,
    which the wire carries."""
    wire = _binding(
        runtime_bindings.layout, runtime_bindings.CANONICAL
    )["field_bits"]
    return {
        field: (bit, wire[field])
        for field, bit in _binding(
            runtime_bindings.layout, layout
        )["field_bits"].items()
    }


@lru_cache(maxsize=None)
def bit_moves(layout):
    """The moves of the capture of a layout in bank byte order: one for each
    one-bit field whose source bit differs from its wire bit."""
    manifest = can_telemetry_profile.load_manifest()
    fields = {item.name: item for item in manifest.fields}
    moves = []
    for name, (bit, wire) in field_bits(layout).items():
        if bit == wire:
            continue
        field_item = fields.get(name)
        if (
            field_item is None
            or field_item.page is None
            or field_item.page >= manifest.fixed_page_count
            or field_item.width != 1
            or field_item.kind != "ecu_ram"
        ):
            raise RuntimeTargetError(
                f"{name}: expected one fixed byte field of ECU RAM"
            )
        pages = {
            profile.dynamic
            for profile in manifest.profiles
            if profile.name in field_item.profiles and profile.dynamic is not None
            and profile.dynamic.page == field_item.page
        }
        if len(pages) > 1:
            raise RuntimeTargetError(f"{name}: dynamic pages differ")
        dynamic = next(iter(pages), None)
        moves.append(BitMove(
            name,
            field_item.page * BANK_PAGE_BYTES + field_item.offset,
            bit,
            wire,
            None if dynamic is None
            else dynamic.page * BANK_PAGE_BYTES
            + dynamic.configuration_offset,
        ))
    return tuple(sorted(moves, key=lambda move: move.byte))
