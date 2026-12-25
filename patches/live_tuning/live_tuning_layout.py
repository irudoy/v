"""Validated ROM, RAM, hook, and reserve model for exact JK08A Live Tuning (`LTCF` v1)."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches.core import layout as common  # noqa: E402
from patches.core import romviz_export as rv  # noqa: E402
from patches.live_tuning import live_tuning  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable

normalize_rom = live_tuning.normalize_rom
_normalize_rom = normalize_rom

DEFAULT_MANIFEST = Path(__file__).with_name("live-tuning-layout.toml")
ME3B_MANIFEST = Path(__file__).with_name("live-tuning-1me3b-layout.toml")
MANIFEST_BY_ROM = {
    "JK08A": DEFAULT_MANIFEST,
    "JK00A": DEFAULT_MANIFEST,
    "JK03A": DEFAULT_MANIFEST,
    "JK03B": DEFAULT_MANIFEST,
    "1ME3B": ME3B_MANIFEST,
}
PLACEHOLDER_SHA256 = "0" * 64
EXPECTED_CONFIG_SIZE = 128
EXPECTED_SCALAR_TABLE_SIZE = 128
EXPECTED_CONTROL_STATE_SIZE = 64
EXPECTED_SCALAR_SHADOW_SIZE = 64
EXPECTED_REDIRECT_TABLE_SIZE = 128
EXPECTED_REDIRECT_META_SIZE = 64
EXPECTED_STAGING_SIZE = 64
EXPECTED_POOL_SIZE = 3008
EXPECTED_1ME3B_POOL_SIZE = 16384
EXPECTED_ACTIVE_RAM_SIZE = (
    EXPECTED_CONTROL_STATE_SIZE
    + EXPECTED_SCALAR_SHADOW_SIZE
    + EXPECTED_REDIRECT_TABLE_SIZE
    + EXPECTED_REDIRECT_META_SIZE
    + EXPECTED_STAGING_SIZE
    + EXPECTED_POOL_SIZE
)
EXPECTED_1ME3B_ACTIVE_RAM_SIZE = (
    EXPECTED_CONTROL_STATE_SIZE
    + EXPECTED_SCALAR_SHADOW_SIZE
    + EXPECTED_REDIRECT_TABLE_SIZE
    + EXPECTED_REDIRECT_META_SIZE
    + EXPECTED_STAGING_SIZE
    + EXPECTED_1ME3B_POOL_SIZE
)
EXPECTED_FUTURE_RAM_SIZE = 64


@dataclass(frozen=True)
class StandaloneCanConfig:
    base_can_id: int
    rx_mailbox_index: int
    rx_mailbox_record_address: int
    tx_mailbox_index: int
    tx_mailbox_record_address: int
    mailbox_table_start: int
    mailbox_record_count: int
    hardcoded_diag_ids: tuple[int, ...]

    @property
    def response_can_id(self) -> int:
        return self.base_can_id + 0x0E

    @property
    def control_can_id(self) -> int:
        return self.base_can_id + 0x0F


@dataclass(frozen=True)
class RamLayout:
    proven_free: common.AddressRange
    active: common.AddressRange
    future: common.AddressRange
    control_state: common.AddressRange
    scalar_shadow: common.AddressRange
    redirect_table: common.AddressRange
    redirect_meta: common.AddressRange
    staging: common.AddressRange
    pool: common.AddressRange

    @property
    def subregions(self) -> tuple[common.AddressRange, ...]:
        return (
            self.control_state,
            self.scalar_shadow,
            self.redirect_table,
            self.redirect_meta,
            self.staging,
            self.pool,
        )


@dataclass(frozen=True)
class Layout:
    schema_version: int
    rom: str
    byte_order: str
    payloads_ready: bool
    source_sha256: str
    base_composition_sha256: str
    expected_composition_sha256: str
    free_rom: common.AddressRange
    owned_rom: common.AddressRange
    reserved_rom: common.AddressRange
    configuration: common.AddressRange
    scalar_table: common.AddressRange
    ram: RamLayout
    code_regions: tuple[common.CodeRegion, ...]
    assembly_units: tuple[common.AssemblyUnit, ...]
    hooks: tuple[common.Hook, ...]
    standalone_can: bool = False
    can: StandaloneCanConfig | None = None

    @property
    def claimed_rom_ranges(self) -> tuple[common.AddressRange, ...]:
        return tuple(
            sorted(
                [unit.span for unit in self.assembly_units]
                + [self.configuration, self.scalar_table],
                key=lambda item: (item.start, item.end, item.key),
            )
        )

    @property
    def write_ranges(self) -> tuple[common.AddressRange, ...]:
        ranges = list(self.claimed_rom_ranges)
        ranges.extend(
            common.AddressRange(hook.address, hook.address + hook.width, f"hook.{hook.key}")
            for hook in self.hooks
        )
        ranges.sort(key=lambda item: (item.start, item.end, item.key))
        return tuple(ranges)

    @property
    def code_region_by_key(self) -> dict[str, common.CodeRegion]:
        return {item.key: item for item in self.code_regions}

    @property
    def assembly_unit_by_key(self) -> dict[str, common.AssemblyUnit]:
        return {item.key: item for item in self.assembly_units}

    @property
    def hook_by_key(self) -> dict[str, common.Hook]:
        return {item.key: item for item in self.hooks}

    @property
    def assembled_instruction_count(self) -> int:
        return sum(item.instruction_count for item in self.assembly_units)

    @property
    def assembled_data_bytes(self) -> int:
        return sum(item.data_bytes for item in self.assembly_units)

    @property
    def source_text_by_unit(self) -> dict[str, str]:
        return {}


def _require_keys(
    table: object,
    expected: Iterable[str],
    context: str,
    *,
    optional: Iterable[str] = (),
) -> None:
    if not isinstance(table, dict):
        raise ValueError(f"{context}: expected table")  # noqa: TRY004
    actual = set(table)
    required = set(expected)
    allowed = required | set(optional)
    if not (required <= actual <= allowed):
        raise ValueError(
            f"{context}: fields differ; "
            f"missing={sorted(required - actual)}; "
            f"extra={sorted(actual - allowed)}"
        )


def _require_sha256(value: object, context: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ValueError(f"{context}: expected 64-char lowercase hex SHA-256")
    return value


def load_layout(path: str | Path = DEFAULT_MANIFEST) -> Layout:
    if isinstance(path, str) and path.upper() in MANIFEST_BY_ROM:
        candidate = Path(path)
        if not candidate.exists():
            path = MANIFEST_BY_ROM[path.upper()]
    resolved_path = Path(path)
    st = resolved_path.stat()
    return _load_layout_cached(resolved_path.resolve(), st.st_mtime_ns, st.st_size)


@cache
def _load_layout_cached(path: Path, _mtime_ns: int, _size: int) -> Layout:
    with path.open("rb") as source:
        raw = tomllib.load(source)
    _require_keys(
        raw,
        (
            "schema_version",
            "rom",
            "byte_order",
            "payloads_ready",
            "source_sha256",
            "base_composition_sha256",
            "expected_composition_sha256",
            "free_rom_start",
            "free_rom_end",
            "owned_rom_start",
            "owned_rom_end",
            "reserved_rom_start",
            "reserved_rom_end",
            "configuration_address",
            "configuration_size",
            "scalar_table_address",
            "scalar_table_size",
            "ram",
            "code_region",
            "assembly_unit",
            "hook",
        ),
        path.name,
        optional=("standalone_can", "can"),
    )
    if type(raw["payloads_ready"]) is not bool:
        raise ValueError(f"{path.name}: payloads_ready must be a boolean")
    standalone_can = raw.get("standalone_can", False)
    if type(standalone_can) is not bool:
        raise ValueError(f"{path.name}: standalone_can must be a boolean")
    can_cfg = None
    if "can" in raw:
        can_raw = raw["can"]
        _require_keys(
            can_raw,
            (
                "base_can_id",
                "rx_mailbox_index",
                "rx_mailbox_record_address",
                "tx_mailbox_index",
                "tx_mailbox_record_address",
                "mailbox_table_start",
                "mailbox_record_count",
                "hardcoded_diag_ids",
            ),
            f"{path.name} [can]",
        )
        diag_ids = can_raw["hardcoded_diag_ids"]
        if not isinstance(diag_ids, list) or any(type(v) is not int for v in diag_ids):
            raise ValueError(f"{path.name} [can]: hardcoded_diag_ids must be an integer list")
        can_cfg = StandaloneCanConfig(
            base_can_id=can_raw["base_can_id"],
            rx_mailbox_index=can_raw["rx_mailbox_index"],
            rx_mailbox_record_address=can_raw["rx_mailbox_record_address"],
            tx_mailbox_index=can_raw["tx_mailbox_index"],
            tx_mailbox_record_address=can_raw["tx_mailbox_record_address"],
            mailbox_table_start=can_raw["mailbox_table_start"],
            mailbox_record_count=can_raw["mailbox_record_count"],
            hardcoded_diag_ids=tuple(diag_ids),
        )
    ram_raw = raw["ram"]
    _require_keys(
        ram_raw,
        (
            "proven_free_start",
            "proven_free_end",
            "active_start",
            "active_end",
            "future_start",
            "future_end",
            "control_state_start",
            "control_state_size",
            "scalar_shadow_start",
            "scalar_shadow_size",
            "redirect_table_start",
            "redirect_table_size",
            "redirect_meta_start",
            "redirect_meta_size",
            "staging_start",
            "staging_size",
            "pool_start",
            "pool_size",
        ),
        f"{path.name} [ram]",
    )
    ram = RamLayout(
        proven_free=common.AddressRange(
            ram_raw["proven_free_start"],
            ram_raw["proven_free_end"],
            "ram.proven_free",
        ),
        active=common.AddressRange(
            ram_raw["active_start"],
            ram_raw["active_end"],
            "ram.active",
        ),
        future=common.AddressRange(
            ram_raw["future_start"],
            ram_raw["future_end"],
            "ram.future",
        ),
        control_state=common.AddressRange(
            ram_raw["control_state_start"],
            ram_raw["control_state_start"] + ram_raw["control_state_size"],
            "ram.control_state",
        ),
        scalar_shadow=common.AddressRange(
            ram_raw["scalar_shadow_start"],
            ram_raw["scalar_shadow_start"] + ram_raw["scalar_shadow_size"],
            "ram.scalar_shadow",
        ),
        redirect_table=common.AddressRange(
            ram_raw["redirect_table_start"],
            ram_raw["redirect_table_start"] + ram_raw["redirect_table_size"],
            "ram.redirect_table",
        ),
        redirect_meta=common.AddressRange(
            ram_raw["redirect_meta_start"],
            ram_raw["redirect_meta_start"] + ram_raw["redirect_meta_size"],
            "ram.redirect_meta",
        ),
        staging=common.AddressRange(
            ram_raw["staging_start"],
            ram_raw["staging_start"] + ram_raw["staging_size"],
            "ram.staging",
        ),
        pool=common.AddressRange(
            ram_raw["pool_start"],
            ram_raw["pool_start"] + ram_raw["pool_size"],
            "ram.pool",
        ),
    )

    code_regions = []
    for index, row in enumerate(raw["code_region"]):
        _require_keys(row, ("key", "start", "end", "entry"), f"code_region[{index}]")
        code_regions.append(
            common.CodeRegion(
                key=row["key"],
                span=common.AddressRange(row["start"], row["end"], f"code.{row['key']}"),
                entry=row["entry"],
            )
        )

    assembly_units = []
    for index, row in enumerate(raw["assembly_unit"]):
        _require_keys(
            row,
            (
                "key",
                "source",
                "start",
                "end",
                "fill",
                "language",
                "expected_sha256",
                "instruction_count",
                "data_bytes",
                "code_regions",
            ),
            f"assembly_unit[{index}]",
        )
        assembly_units.append(
            common.AssemblyUnit(
                key=row["key"],
                source=row["source"],
                span=common.AddressRange(row["start"], row["end"], f"assembly.{row['key']}"),
                fill=row["fill"],
                language=row["language"],
                expected_sha256=_require_sha256(
                    row["expected_sha256"], f"assembly_unit[{index}].expected_sha256"
                ),
                instruction_count=row["instruction_count"],
                data_bytes=row["data_bytes"],
                code_regions=tuple(row["code_regions"]),
            )
        )

    hooks = []
    for index, row in enumerate(raw["hook"]):
        _require_keys(
            row,
            ("key", "address", "width", "stock", "replacement", "purpose"),
            f"hook[{index}]",
        )
        hooks.append(
            common.Hook(
                key=row["key"],
                address=row["address"],
                width=row["width"],
                stock=row["stock"],
                replacement=row["replacement"],
                purpose=row["purpose"],
            )
        )

    layout = Layout(
        schema_version=raw["schema_version"],
        rom=raw["rom"],
        byte_order=raw["byte_order"],
        payloads_ready=raw["payloads_ready"],
        source_sha256=_require_sha256(raw["source_sha256"], "source_sha256"),
        base_composition_sha256=_require_sha256(
            raw["base_composition_sha256"], "base_composition_sha256"
        ),
        expected_composition_sha256=_require_sha256(
            raw["expected_composition_sha256"], "expected_composition_sha256"
        ),
        free_rom=common.AddressRange(raw["free_rom_start"], raw["free_rom_end"], "free_rom"),
        owned_rom=common.AddressRange(raw["owned_rom_start"], raw["owned_rom_end"], "owned_rom"),
        reserved_rom=common.AddressRange(
            raw["reserved_rom_start"], raw["reserved_rom_end"], "reserved_rom"
        ),
        configuration=common.AddressRange(
            raw["configuration_address"],
            raw["configuration_address"] + raw["configuration_size"],
            "configuration",
        ),
        scalar_table=common.AddressRange(
            raw["scalar_table_address"],
            raw["scalar_table_address"] + raw["scalar_table_size"],
            "scalar_table",
        ),
        ram=ram,
        code_regions=tuple(code_regions),
        assembly_units=tuple(assembly_units),
        hooks=tuple(hooks),
        standalone_can=standalone_can,
        can=can_cfg,
    )
    validate_structure(layout)
    return layout


def _validate_standalone_can_config(can_cfg: StandaloneCanConfig) -> None:
    if not (1 <= can_cfg.base_can_id <= 0x7F0):
        raise ValueError(f"standalone_can base_can_id out of range: {can_cfg.base_can_id:#x}")
    if can_cfg.response_can_id >= 0x700 or can_cfg.control_can_id >= 0x700:
        raise ValueError(
            f"standalone_can IDs ({can_cfg.response_can_id:#x}, "
            f"{can_cfg.control_can_id:#x}) must be below 0x700"
        )
    if (
        can_cfg.response_can_id in can_cfg.hardcoded_diag_ids
        or can_cfg.control_can_id in can_cfg.hardcoded_diag_ids
    ):
        raise ValueError("standalone_can IDs conflict with hardcoded diagnostic IDs")
    if can_cfg.rx_mailbox_index == can_cfg.tx_mailbox_index:
        raise ValueError("standalone_can RX and TX mailbox indices must differ")
    max_mailbox_index = min(31, can_cfg.mailbox_record_count)
    if not (1 <= can_cfg.rx_mailbox_index <= max_mailbox_index):
        raise ValueError("standalone_can rx_mailbox_index out of range (must be 1..31)")
    if not (1 <= can_cfg.tx_mailbox_index <= max_mailbox_index):
        raise ValueError("standalone_can tx_mailbox_index out of range (must be 1..31)")
    if can_cfg.rx_mailbox_record_address != (
        can_cfg.mailbox_table_start + (can_cfg.rx_mailbox_index - 1) * 4
    ):
        raise ValueError("standalone_can rx_mailbox_record_address mismatch")
    if can_cfg.tx_mailbox_record_address != (
        can_cfg.mailbox_table_start + (can_cfg.tx_mailbox_index - 1) * 4
    ):
        raise ValueError("standalone_can tx_mailbox_record_address mismatch")


def _validate_rom_bounds(layout: Layout) -> None:
    if layout.source_sha256 == PLACEHOLDER_SHA256:
        raise ValueError("source_sha256 cannot be placeholder")
    if layout.base_composition_sha256 == PLACEHOLDER_SHA256:
        raise ValueError("base_composition_sha256 cannot be placeholder")
    if layout.payloads_ready and layout.expected_composition_sha256 == PLACEHOLDER_SHA256:
        raise ValueError("expected_composition_sha256 must be locked when payloads_ready=True")
    if not layout.free_rom.contains(layout.owned_rom):
        raise ValueError("owned_rom lies outside free_rom")
    for span, label in (
        (layout.reserved_rom, "reserved_rom"),
        (layout.configuration, "configuration"),
        (layout.scalar_table, "scalar_table"),
    ):
        if not layout.owned_rom.contains(span):
            raise ValueError(f"{label} lies outside owned_rom")
    if layout.configuration.size != EXPECTED_CONFIG_SIZE:
        raise ValueError(
            f"configuration size {layout.configuration.size} != {EXPECTED_CONFIG_SIZE}"
        )
    if layout.scalar_table.size != EXPECTED_SCALAR_TABLE_SIZE:
        raise ValueError(
            f"scalar_table size {layout.scalar_table.size} != {EXPECTED_SCALAR_TABLE_SIZE}"
        )
    if (
        layout.configuration.start % 4 != 0
        or layout.scalar_table.start % 4 != 0
        or layout.reserved_rom.start % 4 != 0
        or layout.reserved_rom.end % 4 != 0
    ):
        raise ValueError("ROM configuration, scalar_table, and reserved_rom must be 4-byte aligned")


def _validate_ram_subregions(ram: RamLayout, expected_pool_size: int) -> None:
    expected_subregion_sizes = (
        (ram.control_state, EXPECTED_CONTROL_STATE_SIZE),
        (ram.scalar_shadow, EXPECTED_SCALAR_SHADOW_SIZE),
        (ram.redirect_table, EXPECTED_REDIRECT_TABLE_SIZE),
        (ram.redirect_meta, EXPECTED_REDIRECT_META_SIZE),
        (ram.staging, EXPECTED_STAGING_SIZE),
        (ram.pool, expected_pool_size),
    )
    for span, expected_size in expected_subregion_sizes:
        if span.size != expected_size:
            raise ValueError(f"{span.key} size {span.size} != {expected_size}")
        if span.start % 4 != 0 or span.end % 4 != 0:
            raise ValueError(f"{span.key} must be 4-byte aligned")
        if not ram.active.contains(span):
            raise ValueError(f"{span.key} lies outside active RAM")
    ordered_subregions = sorted(ram.subregions, key=lambda item: (item.start, item.end))
    for left, right in pairwise(ordered_subregions):
        if left.overlaps(right):
            raise ValueError(f"RAM subregions overlap: {left.key} and {right.key}")
        if left.end != right.start:
            raise ValueError(f"gap between RAM subregions {left.key} and {right.key}")
    if (
        ordered_subregions[0].start != ram.active.start
        or ordered_subregions[-1].end != ram.active.end
    ):
        raise ValueError("RAM subregions must partition active RAM exactly")


def _validate_ram_layout(
    layout: Layout,
    expected_active_ram_size: int,
    expected_pool_size: int,
) -> None:
    ram = layout.ram
    if not ram.proven_free.contains(ram.active):
        raise ValueError("active RAM lies outside proven_free")
    if not ram.proven_free.contains(ram.future):
        raise ValueError("future RAM lies outside proven_free")
    if ram.active.overlaps(ram.future):
        raise ValueError("active RAM overlaps future RAM")
    if ram.active.size != expected_active_ram_size:
        raise ValueError(f"active RAM size {ram.active.size} != {expected_active_ram_size}")
    if ram.future.size != EXPECTED_FUTURE_RAM_SIZE:
        raise ValueError(f"future RAM size {ram.future.size} != {EXPECTED_FUTURE_RAM_SIZE}")
    _validate_ram_subregions(ram, expected_pool_size)


def _validate_code_regions(layout: Layout) -> dict[str, common.CodeRegion]:
    region_by_key: dict[str, common.CodeRegion] = {}
    for region in layout.code_regions:
        if region.key in region_by_key:
            raise ValueError(f"duplicate code region key {region.key!r}")
        if region.span.start % 4 != 0 or region.span.end % 4 != 0:
            raise ValueError(f"code region {region.key} must be 4-byte aligned")
        if not (region.span.start <= region.entry < region.span.end) or region.entry % 2 != 0:
            raise ValueError(f"code region {region.key} has invalid entry {region.entry:#x}")
        region_by_key[region.key] = region
    return region_by_key


def _validate_unit_regions(
    unit: common.AssemblyUnit,
    region_by_key: dict[str, common.CodeRegion],
    covered_regions: set[str],
) -> None:
    unit_region_spans = []
    for key in unit.code_regions:
        region = region_by_key.get(key)
        if region is None:
            raise ValueError(f"assembly unit {unit.key} names unknown region {key}")
        if key in covered_regions:
            raise ValueError(f"code region {key} is claimed by multiple assembly units")
        if not unit.span.contains(region.span):
            raise ValueError(f"code region {key} lies outside unit {unit.key}")
        covered_regions.add(key)
        unit_region_spans.append(region.span)
    unit_region_spans.sort(key=lambda item: (item.start, item.end))
    for left, right in pairwise(unit_region_spans):
        if left.overlaps(right):
            raise ValueError(f"code regions overlap inside {unit.key}: {left.key} and {right.key}")


def _validate_unit_metadata(unit: common.AssemblyUnit, layout: Layout) -> None:
    if unit.span.start % 4 != 0 or unit.span.end % 4 != 0:
        raise ValueError(f"assembly unit {unit.key} must be 4-byte aligned")
    if not layout.owned_rom.contains(unit.span):
        raise ValueError(f"assembly unit {unit.key} lies outside owned_rom")
    if unit.fill != 0xFF or unit.language != "SuperH:BE:32:SH-2A":
        raise ValueError(f"assembly unit {unit.key} has unsupported fill or language")
    if layout.payloads_ready:
        if unit.expected_sha256 == PLACEHOLDER_SHA256:
            raise ValueError(f"assembly unit {unit.key} missing expected_sha256")
        if unit.instruction_count <= 0:
            raise ValueError(f"assembly unit {unit.key} must have instruction_count > 0")
    elif unit.instruction_count < 0 or unit.data_bytes < 0:
        raise ValueError(f"assembly unit {unit.key} has negative counts")


def _validate_assembly_units(
    layout: Layout,
    region_by_key: dict[str, common.CodeRegion],
) -> None:
    covered_regions: set[str] = set()
    unit_keys: set[str] = set()
    rom_spans = [layout.configuration, layout.scalar_table, layout.reserved_rom]
    for unit in layout.assembly_units:
        if unit.key in unit_keys:
            raise ValueError(f"duplicate assembly unit key {unit.key!r}")
        unit_keys.add(unit.key)
        _validate_unit_metadata(unit, layout)
        rom_spans.append(unit.span)
        _validate_unit_regions(unit, region_by_key, covered_regions)
    if covered_regions != set(region_by_key):
        raise ValueError("code regions do not match assembly unit coverage")

    rom_spans.sort(key=lambda item: (item.start, item.end))
    for left, right in pairwise(rom_spans):
        if left.overlaps(right):
            raise ValueError(f"ROM spans overlap: {left.key} and {right.key}")


def _validate_hook_target(
    hook: common.Hook,
    layout: Layout,
    valid_entries: set[int],
    valid_scalar_pairs: set[tuple[int | None, int]],
) -> None:
    in_scalar_shadow = (
        layout.ram.scalar_shadow.start <= hook.replacement < layout.ram.scalar_shadow.end
    )
    if in_scalar_shadow:
        if (hook.stock, hook.replacement) not in valid_scalar_pairs:
            raise ValueError(
                f"hook {hook.key}: scalar shadow target "
                f"({hook.stock:#x} -> {hook.replacement:#x}) does not match "
                "any static direct scalar descriptor"
            )
    elif hook.replacement not in valid_entries:
        raise ValueError(
            f"hook {hook.key}: replacement {hook.replacement:#x} targets neither a code entry "
            "nor scalar_shadow"
        )


def _validate_hooks(layout: Layout) -> None:
    valid_entries = {region.entry for region in layout.code_regions}
    valid_scalar_pairs: set[tuple[int | None, int]] = {
        (spec.rom_addr, layout.ram.scalar_shadow.start + spec.shadow_off)
        for spec in live_tuning.static_scalars_for_rom(layout.rom)
    }
    hook_keys: set[str] = set()
    hook_addrs: set[int] = set()
    for hook in layout.hooks:
        if hook.key in hook_keys:
            raise ValueError(f"duplicate hook key {hook.key!r}")
        hook_keys.add(hook.key)
        if hook.width != 4 or hook.address % 4 != 0:
            raise ValueError(f"hook {hook.key}: expected 4-byte aligned 4-byte hook")
        if hook.address in hook_addrs:
            raise ValueError(f"duplicate hook address {hook.address:#x} ({hook.key})")
        hook_addrs.add(hook.address)
        if hook.stock == hook.replacement:
            raise ValueError(
                f"hook {hook.key}: stock and replacement must differ ({hook.stock:#x})"
            )
        hook_span = common.AddressRange(hook.address, hook.address + hook.width, f"hook.{hook.key}")
        if layout.owned_rom.overlaps(hook_span):
            raise ValueError(f"hook {hook.key} overlaps owned_rom")
        if not hook.purpose.strip():
            raise ValueError(f"hook {hook.key}: purpose must be non-empty")
        _validate_hook_target(hook, layout, valid_entries, valid_scalar_pairs)


def validate_structure(layout: Layout) -> None:
    if layout.schema_version != 1 or layout.byte_order != "big":
        raise ValueError("unsupported Live Tuning layout schema or endianness")
    if layout.rom not in ("JK08A", "1ME3B"):
        raise ValueError(f"unsupported Live Tuning ROM {layout.rom!r}")
    if layout.rom == "JK08A":
        if layout.standalone_can or layout.can is not None:
            raise ValueError("JK08A Live Tuning layout must not enable standalone_can")
        expected_pool_size = EXPECTED_POOL_SIZE
        expected_active_ram_size = EXPECTED_ACTIVE_RAM_SIZE
    else:
        if not layout.standalone_can or layout.can is None:
            raise ValueError(f"{layout.rom} Live Tuning layout requires standalone_can and [can]")
        _validate_standalone_can_config(layout.can)
        expected_pool_size = EXPECTED_1ME3B_POOL_SIZE
        expected_active_ram_size = EXPECTED_1ME3B_ACTIVE_RAM_SIZE

    _validate_rom_bounds(layout)
    _validate_ram_layout(layout, expected_active_ram_size, expected_pool_size)
    region_by_key = _validate_code_regions(layout)
    _validate_assembly_units(layout, region_by_key)
    _validate_hooks(layout)


def validate_assembled_blob(
    unit: common.AssemblyUnit,
    blob: bytes,
    *,
    payloads_ready: bool = True,
) -> bytes:
    return common.validate_assembled_blob(unit, blob, payloads_ready=payloads_ready)


def export_romviz(layout: Layout, label: str = "Live Tuning") -> rv.RomvizPatchExport:
    """Project this Live Tuning layout into a read-only ``romviz`` export DTO."""
    code_regions, data_units = rv.export_code_and_data(layout)
    claimed = (rv.RomvizSpan(layout.owned_rom.start, layout.owned_rom.end, "owned"),)
    flash_blocks = (
        rv.RomvizFlashBlock(
            node_id_suffix="patch-configuration:configuration",
            label=f"{label} configuration",
            full_label=f"{label} configuration",
            start=layout.configuration.start,
            end=layout.configuration.end,
            description=f"Flash configuration record for {label}.",
            is_container=True,
        ),
        rv.RomvizFlashBlock(
            node_id_suffix="patch-data:scalar-table",
            label=f"{label} scalar table",
            full_label=f"{label} scalar table",
            start=layout.scalar_table.start,
            end=layout.scalar_table.end,
            description=f"Direct scalar descriptor table for {label}.",
            is_container=True,
        ),
    )
    ram_blocks = (
        rv.RomvizRamBlock(
            key="active",
            label="Active RAM",
            start=layout.ram.active.start,
            end=layout.ram.active.end,
            description=f"Dedicated active runtime RAM allocation for {label}.",
        ),
    )
    return rv.RomvizPatchExport(
        feature_key="live_tuning",
        slot_count=5,
        claimed_ranges=claimed,
        code_regions=code_regions,
        data_units=data_units,
        flash_blocks=flash_blocks,
        ram_blocks=ram_blocks,
        site_hooks=(),
        families=(),
        hooks=rv.export_hooks(layout),
        diagnostics=(),
        free_rom=rv.RomvizSpan(layout.free_rom.start, layout.free_rom.end),
        reserved_rom=rv.RomvizSpan(layout.reserved_rom.start, layout.reserved_rom.end),
    )
