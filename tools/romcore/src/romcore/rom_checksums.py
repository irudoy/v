"""Calculate and verify registered ROM checksum layouts."""

from __future__ import annotations

import re
import sys
import tomllib
from array import array
from dataclasses import dataclass, fields, replace
from functools import cache, reduce
from hashlib import sha256
from operator import xor
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Container, Iterator

DEFAULT_REGISTRY = Path(__file__).resolve().parents[4] / "patches" / "checksum-layouts.toml"
LAYOUT_FIELDS = frozenset(
    {
        "roms",
        "rom_size",
        "recalculation_order",
        "sum16",
        "runtime32",
        "evidence",
    }
)
SUM16_FIELDS = frozenset({"key", "field", "start", "end", "exclusions"})
RUNTIME32_FIELDS = frozenset({"key", "xor_field", "sum_field", "start", "end", "exclusions"})
VALUE_FIELDS = (
    "sum16_a",
    "sum16_b",
    "runtime_a_xor",
    "runtime_a_sum",
    "runtime_b_sum",
    "runtime_b_xor",
)


class ChecksumError(ValueError):
    """Raised when a checksum layout or ROM does not satisfy its contract."""


@dataclass(frozen=True)
class Sum16Domain:
    key: str
    field: int
    start: int
    end: int
    exclusions: frozenset[int]


@dataclass(frozen=True)
class Runtime32Domain:
    key: str
    xor_field: int
    sum_field: int
    start: int
    end: int
    exclusions: frozenset[int]


@dataclass(frozen=True)
class BuildStockPrefix:
    end: int
    sha256: str
    retained_sum16: str


@dataclass(frozen=True)
class ChecksumLayout:
    key: str
    roms: tuple[str, ...]
    rom_size: int
    sum16_domains: tuple[Sum16Domain, ...]
    runtime32_domains: tuple[Runtime32Domain, ...]
    recalculation_order: tuple[str, ...]
    evidence: str
    build_stock_prefix: BuildStockPrefix | None = None

    def _sum16(self, key: str) -> Sum16Domain:
        for domain in self.sum16_domains:
            if domain.key == key:
                return domain
        raise AttributeError(f"checksum layout {self.key} has no {key} domain")

    def _runtime32(self, key: str) -> Runtime32Domain:
        for domain in self.runtime32_domains:
            if domain.key == key:
                return domain
        raise AttributeError(f"checksum layout {self.key} has no {key} domain")

    @property
    def sum16_a_field(self) -> int:
        return self._sum16("sum16_a").field

    @property
    def sum16_a_start(self) -> int:
        return self._sum16("sum16_a").start

    @property
    def sum16_a_end(self) -> int:
        return self._sum16("sum16_a").end

    @property
    def sum16_b_field(self) -> int:
        return self._sum16("sum16_b").field

    @property
    def sum16_b_start(self) -> int:
        return self._sum16("sum16_b").start

    @property
    def sum16_b_end(self) -> int:
        return self._sum16("sum16_b").end

    @property
    def runtime_a_xor_field(self) -> int:
        return self._runtime32("runtime_a").xor_field

    @property
    def runtime_a_sum_field(self) -> int:
        return self._runtime32("runtime_a").sum_field

    @property
    def runtime_a_start(self) -> int:
        return self._runtime32("runtime_a").start

    @property
    def runtime_a_end(self) -> int:
        return self._runtime32("runtime_a").end

    @property
    def runtime_a_exclusions(self) -> frozenset[int]:
        return self._runtime32("runtime_a").exclusions

    @property
    def runtime_b_xor_field(self) -> int:
        return self._runtime32("runtime_b").xor_field

    @property
    def runtime_b_sum_field(self) -> int:
        return self._runtime32("runtime_b").sum_field

    @property
    def runtime_b_start(self) -> int:
        return self._runtime32("runtime_b").start

    @property
    def runtime_b_end(self) -> int:
        return self._runtime32("runtime_b").end

    @property
    def runtime_b_exclusions(self) -> frozenset[int]:
        return self._runtime32("runtime_b").exclusions

    @property
    def checksum_fields(self) -> tuple[tuple[str, int, int], ...]:
        return tuple((domain.key, domain.field, 2) for domain in self.sum16_domains) + tuple(
            field
            for domain in self.runtime32_domains
            for field in (
                (f"{domain.key}_sum", domain.sum_field, 4),
                (f"{domain.key}_xor", domain.xor_field, 4),
            )
        )

    @property
    def domains(self) -> tuple[Sum16Domain | Runtime32Domain, ...]:
        return self.sum16_domains + self.runtime32_domains


@dataclass(frozen=True)
class ChecksumValues:
    sum16_a: int | None = None
    sum16_b: int | None = None
    runtime_a_xor: int | None = None
    runtime_a_sum: int | None = None
    runtime_b_sum: int | None = None
    runtime_b_xor: int | None = None
    extra: tuple[tuple[str, int], ...] = ()

    def items(self) -> tuple[tuple[str, int], ...]:
        standard: list[tuple[str, int]] = []
        for field in fields(self):
            if field.name == "extra":
                continue
            value = getattr(self, field.name)
            if isinstance(value, int):
                standard.append((field.name, value))
        return tuple(standard) + self.extra

    def __getattr__(self, name: str) -> int:
        for key, value in self.extra:
            if key == name:
                return value
        raise AttributeError(name)


@dataclass(frozen=True)
class ChecksumVerification:
    stored: ChecksumValues
    calculated: ChecksumValues
    retained: tuple[str, ...] = ()

    @property
    def mismatches(self) -> tuple[str, ...]:
        return tuple(
            name
            for name, value in self.stored.items()
            if name not in self.retained and value != getattr(self.calculated, name)
        )

    @property
    def valid(self) -> bool:
        return not self.mismatches


def _require_int(row: dict[str, object], key: str, context: str) -> int:
    value = row[key]
    if not isinstance(value, int) or type(value) is not int or value < 0:
        raise ChecksumError(f"{context}.{key} must be a nonnegative integer")
    return value


def _validate_range(start: int, end: int, alignment: int, limit: int, context: str) -> None:
    if start >= end or start % alignment or end % alignment or end > limit:
        raise ChecksumError(
            f"{context} must be a nonempty {alignment}-byte-aligned range inside 0x0..{limit:#x}"
        )


def _validate_key(value: object, context: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or not value[0].isalpha()
        or not value.replace("_", "").isalnum()
        or value.lower() != value
    ):
        raise ChecksumError(f"{context}.key must be a lowercase identifier")
    return value


def _parse_exclusions(
    row: dict[str, object],
    start: int,
    end: int,
    alignment: int,
    context: str,
) -> frozenset[int]:
    raw = row["exclusions"]
    if (
        not isinstance(raw, list)
        or len(raw) != len(set(raw))
        or any(type(value) is not int for value in raw)
    ):
        raise ChecksumError(f"{context}.exclusions must be a unique integer array")
    values = [value for value in raw if isinstance(value, int)]
    if any(value % alignment or not start <= value < end for value in values):
        raise ChecksumError(f"{context}.exclusions contains an unaligned or out-of-range value")
    return frozenset(values)


def _parse_domain_rows(
    raw: object,
    expected_fields: frozenset[str],
    context: str,
) -> Iterator[tuple[dict[str, object], str]]:
    if not isinstance(raw, list) or not raw:
        raise ChecksumError(f"{context} must be a nonempty array of tables")
    for index, row in enumerate(raw, 1):
        row_context = f"{context}[{index}]"
        if not isinstance(row, dict) or set(row) != expected_fields:
            actual = set(row) if isinstance(row, dict) else set()
            raise ChecksumError(
                f"{row_context}: fields differ; "
                f"missing={sorted(expected_fields - actual)}; "
                f"extra={sorted(actual - expected_fields)}"
            )
        typed_row: dict[str, object] = {
            key: value for key, value in row.items() if isinstance(key, str)
        }
        yield typed_row, row_context


def _parse_sum16_domains(
    raw_rows: object,
    rom_size: int,
    context: str,
) -> tuple[Sum16Domain, ...]:
    sum16_domains: list[Sum16Domain] = []
    for domain_row, domain_context in _parse_domain_rows(
        raw_rows, SUM16_FIELDS, f"{context}.sum16"
    ):
        domain_key = _validate_key(domain_row["key"], domain_context)
        field = _require_int(domain_row, "field", domain_context)
        start = _require_int(domain_row, "start", domain_context)
        end = _require_int(domain_row, "end", domain_context)
        _validate_range(start, end, 2, rom_size, domain_context)
        if field % 2 or field + 2 > rom_size:
            raise ChecksumError(f"{domain_context}.field is not an in-image u16")
        sum16_domains.append(
            Sum16Domain(
                key=domain_key,
                field=field,
                start=start,
                end=end,
                exclusions=_parse_exclusions(domain_row, start, end, 2, domain_context),
            )
        )
    return tuple(sum16_domains)


def _parse_runtime32_domains(
    raw_rows: object,
    rom_size: int,
    context: str,
) -> tuple[Runtime32Domain, ...]:
    runtime32_domains: list[Runtime32Domain] = []
    for domain_row, domain_context in _parse_domain_rows(
        raw_rows, RUNTIME32_FIELDS, f"{context}.runtime32"
    ):
        domain_key = _validate_key(domain_row["key"], domain_context)
        start = _require_int(domain_row, "start", domain_context)
        end = _require_int(domain_row, "end", domain_context)
        _validate_range(start, end, 4, rom_size, domain_context)
        xor_field = _require_int(domain_row, "xor_field", domain_context)
        sum_field = _require_int(domain_row, "sum_field", domain_context)
        for name, field in (("xor_field", xor_field), ("sum_field", sum_field)):
            if field % 4 or field + 4 > rom_size:
                raise ChecksumError(f"{domain_context}.{name} is not an in-image u32")
        runtime32_domains.append(
            Runtime32Domain(
                key=domain_key,
                xor_field=xor_field,
                sum_field=sum_field,
                start=start,
                end=end,
                exclusions=_parse_exclusions(domain_row, start, end, 4, domain_context),
            )
        )
    return tuple(runtime32_domains)


def _validate_domain_exclusions(
    sum16_domains: tuple[Sum16Domain, ...],
    runtime32_domains: tuple[Runtime32Domain, ...],
    order: tuple[str, ...],
    context: str,
) -> tuple[tuple[str, str, int, int], ...]:
    checksum_fields = tuple(
        (domain.key, domain.key, domain.field, 2) for domain in sum16_domains
    ) + tuple(
        field
        for domain in runtime32_domains
        for field in (
            (domain.key, f"{domain.key}_xor", domain.xor_field, 4),
            (domain.key, f"{domain.key}_sum", domain.sum_field, 4),
        )
    )
    occupied: set[int] = set()
    for _domain_key, field_name, field, width in checksum_fields:
        field_bytes = set(range(field, field + width))
        if occupied & field_bytes:
            raise ChecksumError(f"{context}: checksum field {field_name} overlaps")
        occupied.update(field_bytes)
    order_index = {domain_key: index for index, domain_key in enumerate(order)}
    for domain in sum16_domains:
        required = {
            offset
            for field_domain, _name, field, width in checksum_fields
            if (field_domain == domain.key or order_index[field_domain] > order_index[domain.key])
            for offset in range(field, field + width, 2)
            if domain.start <= offset < domain.end
        }
        if not required <= domain.exclusions:
            missing = ", ".join(hex(value) for value in sorted(required - domain.exclusions))
            raise ChecksumError(
                f"{context}.{domain.key}.exclusions misses stored fields: {missing}"
            )
    for domain in runtime32_domains:
        required = {
            field & ~3
            for field_domain, _name, field, width in checksum_fields
            if (
                domain.start <= field
                and field + width <= domain.end
                and (
                    field_domain == domain.key
                    or order_index[field_domain] > order_index[domain.key]
                )
            )
        }
        if not required <= domain.exclusions:
            missing = ", ".join(hex(value) for value in sorted(required - domain.exclusions))
            raise ChecksumError(
                f"{context}.{domain.key}.exclusions misses stored field words: {missing}"
            )
    return checksum_fields


def _parse_build_stock_prefix(
    raw: object,
    rom_size: int,
    sum16_domains: tuple[Sum16Domain, ...],
    checksum_fields: tuple[tuple[str, str, int, int], ...],
    context: str,
) -> BuildStockPrefix:
    prefix_context = f"{context}.build_stock_prefix"
    if not isinstance(raw, dict) or set(raw) != {"end", "sha256", "retained_sum16"}:
        raise ChecksumError(f"{prefix_context}: expected end, sha256 and retained_sum16")
    end = _require_int(raw, "end", prefix_context)
    _validate_range(0, end, 2, rom_size, prefix_context)
    digest = raw["sha256"]
    if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
        raise ChecksumError(f"{prefix_context}.sha256 must be a lowercase SHA-256")
    retained = raw["retained_sum16"]
    if not isinstance(retained, str) or not any(
        domain.key == retained and domain.end <= end and domain.field + 2 <= end
        for domain in sum16_domains
    ):
        raise ChecksumError(f"{prefix_context}.retained_sum16 must lie entirely in the prefix")
    if any(field < end < field + width for _, _, field, width in checksum_fields):
        raise ChecksumError(f"{prefix_context}.end bisects a checksum field")
    return BuildStockPrefix(end, digest, retained)


def _parse_layout(key: str, row: object, context: str) -> ChecksumLayout:
    actual = set(row) if isinstance(row, dict) else set()
    required = LAYOUT_FIELDS
    allowed = required | {"build_stock_prefix"}
    if not isinstance(row, dict) or not required <= actual <= allowed:
        raise ChecksumError(
            f"{context}: fields differ; "
            f"missing={sorted(required - actual)}; "
            f"extra={sorted(actual - allowed)}"
        )
    roms = row["roms"]
    if (
        not isinstance(roms, list)
        or not roms
        or len(set(roms)) != len(roms)
        or any(not isinstance(rom, str) or not rom for rom in roms)
    ):
        raise ChecksumError(f"{context}.roms must be a unique nonempty array")
    evidence = row["evidence"]
    if not isinstance(evidence, str) or not evidence.strip():
        raise ChecksumError(f"{context}.evidence must be nonempty text")
    rom_size = _require_int(row, "rom_size", context)
    if rom_size <= 0:
        raise ChecksumError(f"{context}.rom_size must be positive")

    sum16_domains = _parse_sum16_domains(row["sum16"], rom_size, context)
    runtime32_domains = _parse_runtime32_domains(row["runtime32"], rom_size, context)

    domains: tuple[Sum16Domain | Runtime32Domain, ...] = sum16_domains + runtime32_domains
    domain_keys = tuple(domain.key for domain in domains)
    if len(set(domain_keys)) != len(domain_keys):
        raise ChecksumError(f"{context}: checksum domain keys must be unique")
    raw_order = row["recalculation_order"]
    if (
        not isinstance(raw_order, list)
        or len(raw_order) != len(set(raw_order))
        or set(raw_order) != set(domain_keys)
    ):
        raise ChecksumError(f"{context}.recalculation_order must contain every domain key once")
    order = tuple(str(item) for item in raw_order)

    checksum_fields = _validate_domain_exclusions(sum16_domains, runtime32_domains, order, context)
    prefix = (
        _parse_build_stock_prefix(
            row["build_stock_prefix"], rom_size, sum16_domains, checksum_fields, context
        )
        if "build_stock_prefix" in row
        else None
    )

    return ChecksumLayout(
        key=key,
        roms=tuple(roms),
        rom_size=rom_size,
        sum16_domains=sum16_domains,
        runtime32_domains=runtime32_domains,
        recalculation_order=order,
        evidence=evidence,
        build_stock_prefix=prefix,
    )


@cache
def load_registry(
    path: Path | str = DEFAULT_REGISTRY,
) -> tuple[dict[str, ChecksumLayout], dict[str, ChecksumLayout]]:
    path = Path(path)
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ChecksumError(f"checksum registry cannot be loaded: {path}: {error}") from error
    if set(document) != {"schema_version", "layout"}:
        raise ChecksumError(f"{path}: expected only schema_version and layout")
    if document["schema_version"] != 2:
        raise ChecksumError(f"{path}: unsupported schema_version")
    raw_layouts = document["layout"]
    if not isinstance(raw_layouts, dict) or not raw_layouts:
        raise ChecksumError(f"{path}: no [layout.*] entries")
    layouts: dict[str, ChecksumLayout] = {}
    for key, row in raw_layouts.items():
        if isinstance(key, str):
            layouts[key] = _parse_layout(key, row, f"{path} [layout.{key}]")
    by_rom: dict[str, ChecksumLayout] = {}
    for layout in layouts.values():
        for rom in layout.roms:
            if rom in by_rom:
                raise ChecksumError(f"{path}: ROM {rom} belongs to two layouts")
            by_rom[rom] = layout
    return layouts, by_rom


def layout_for_rom(
    rom: str,
    path: Path | str = DEFAULT_REGISTRY,
    *,
    for_build: bool = False,
) -> ChecksumLayout:
    """Return exact checksum geometry, optionally enforcing the build prefix."""
    _layouts, by_rom = load_registry(Path(path))
    try:
        layout = by_rom[rom]
    except KeyError as error:
        raise ChecksumError(f"no checksum layout is registered for {rom}") from error
    if not for_build and layout.build_stock_prefix is not None:
        return replace(layout, build_stock_prefix=None)
    return layout


def _validated_data(image: bytes | bytearray, layout: ChecksumLayout) -> bytes:
    data = bytes(image)
    if len(data) != layout.rom_size:
        raise ChecksumError(
            f"image has {len(data)} bytes, expected {layout.rom_size} for {layout.key}"
        )
    return data


def _require_stock_prefix(data: bytes | bytearray, layout: ChecksumLayout) -> None:
    prefix = layout.build_stock_prefix
    if prefix is not None and sha256(data[: prefix.end]).hexdigest() != prefix.sha256:
        raise ChecksumError(f"{layout.key}: bytes below {prefix.end:#x} differ from stock")


def _read_unsigned(data: bytes | bytearray | memoryview, offset: int, width: int) -> int:
    return int.from_bytes(data[offset : offset + width], "big")


def _write_unsigned(data: bytearray, offset: int, width: int, value: int) -> None:
    data[offset : offset + width] = value.to_bytes(width, "big")


def _native_words(
    data: object,
    start: object,
    end: object,
    width: int,
    exclusions: object,
) -> array[int] | None:
    """Prepare current complete words without modifying the image.

    Zero is neutral for both checksum operations. Exclusions therefore
    require no per-word membership test after preparation. Other argument
    shapes retain the scalar reader's partial-range and input behavior.
    """
    if (
        not isinstance(data, (bytes, bytearray))
        or type(data) not in (bytes, bytearray)
        or not isinstance(start, int)
        or type(start) is not int
        or not isinstance(end, int)
        or type(end) is not int
        or not isinstance(exclusions, frozenset)
        or type(exclusions) is not frozenset
        or any(type(offset) is not int for offset in exclusions)
        or not 0 <= start <= end <= len(data)
        or (end - start) % width
    ):
        return None
    words = array("H" if width == 2 else "I")
    if words.itemsize != width:
        return None
    words.frombytes(memoryview(data)[start:end])
    if sys.byteorder != "big":
        words.byteswap()
    for offset in exclusions:
        if isinstance(offset, int) and start <= offset < end and (offset - start) % width == 0:
            words[(offset - start) // width] = 0
    return words


def _sum16(
    data: bytes | bytearray | memoryview,
    start: int,
    end: int,
    exclusions: Container[object] = frozenset(),
) -> int:
    words = _native_words(data, start, end, 2, exclusions)
    if words is not None:
        return sum(words) & 0xFFFF
    total = 0
    for offset in range(start, end, 2):
        if offset in exclusions:
            continue
        total = (total + _read_unsigned(data, offset, 2)) & 0xFFFF
    return total


def _runtime32(
    data: bytes | bytearray | memoryview,
    start: int,
    end: int,
    exclusions: Container[object] = frozenset(),
) -> tuple[int, int]:
    words = _native_words(data, start, end, 4, exclusions)
    if words is not None:
        return reduce(xor, words, 0), sum(words) & 0xFFFFFFFF
    xor_value = 0
    sum_value = 0
    for offset in range(start, end, 4):
        if offset in exclusions:
            continue
        value = _read_unsigned(data, offset, 4)
        xor_value ^= value
        sum_value = (sum_value + value) & 0xFFFFFFFF
    return xor_value, sum_value


def _checksum_values(values: dict[str, int]) -> ChecksumValues:
    standard = {key: values[key] for key in VALUE_FIELDS if key in values}
    extra = tuple((key, value) for key, value in values.items() if key not in VALUE_FIELDS)
    return ChecksumValues(**standard, extra=extra)


def stored_values(image: bytes | bytearray, layout: ChecksumLayout) -> ChecksumValues:
    """Read every stored checksum reference for one layout."""
    data = _validated_data(image, layout)
    values = {domain.key: _read_unsigned(data, domain.field, 2) for domain in layout.sum16_domains}
    for domain in layout.runtime32_domains:
        values[f"{domain.key}_xor"] = _read_unsigned(data, domain.xor_field, 4)
        values[f"{domain.key}_sum"] = _read_unsigned(data, domain.sum_field, 4)
    return _checksum_values(values)


def calculate_values(image: bytes | bytearray, layout: ChecksumLayout) -> ChecksumValues:
    """Calculate every reference from the currently stored image."""
    data = _validated_data(image, layout)
    values = {
        domain.key: _sum16(data, domain.start, domain.end, domain.exclusions)
        for domain in layout.sum16_domains
    }
    for domain in layout.runtime32_domains:
        xor_value, sum_value = _runtime32(data, domain.start, domain.end, domain.exclusions)
        values[f"{domain.key}_xor"] = xor_value
        values[f"{domain.key}_sum"] = sum_value
    return _checksum_values(values)


HITACHI_LOW_ROM_IMMUTABLE_END = 0x007000
HITACHI_LOW_ROM_PROTECTED_END = 0x008200


def is_unrewritable_vector_sum16(domain: Sum16Domain) -> bool:
    """Return True for SH7059 ``vector_sum16`` (field <0x7000, tail >0x7000).

    Factory 2FZ35YN21 low-ROM prefixes are never rewritten over CAN ``34 81/82``.
    Offline strict ``verify(image, layout(for_build=False))`` keeps reporting
    ``vector_sum16`` mathematically; editor/plugin flows without a pinned
    ``build_stock_prefix`` retain only domains matching this predicate while
    preserving strict ``boot_sum16`` verification.
    """
    return (
        domain.key == "vector_sum16"
        and domain.field < HITACHI_LOW_ROM_IMMUTABLE_END
        and domain.end > HITACHI_LOW_ROM_IMMUTABLE_END
    )


def verify(image: bytes | bytearray, layout: ChecksumLayout) -> ChecksumVerification:
    """Return stored and calculated values without mutating the image."""
    data = _validated_data(image, layout)
    _require_stock_prefix(data, layout)
    prefix = layout.build_stock_prefix
    return ChecksumVerification(
        stored=stored_values(data, layout),
        calculated=calculate_values(data, layout),
        retained=() if prefix is None else (prefix.retained_sum16,),
    )


def require_valid(
    image: bytes | bytearray,
    layout: ChecksumLayout,
    context: str = "ROM image",
) -> ChecksumVerification:
    """Return verification or raise with every mismatched field."""
    result = verify(image, layout)
    if result.valid:
        return result
    details = ", ".join(
        f"{name}=stored:{getattr(result.stored, name):#x}"
        f"/calculated:{getattr(result.calculated, name):#x}"
        for name in result.mismatches
    )
    raise ChecksumError(f"{context}: checksum mismatch: {details}")


def recalculate(image: bytes | bytearray, layout: ChecksumLayout) -> bytes:
    """Close checksums in dependency order and preserve any build stock prefix."""
    data = bytearray(_validated_data(image, layout))
    _require_stock_prefix(data, layout)
    prefix = layout.build_stock_prefix
    prefix_end = 0 if prefix is None else prefix.end
    sum16_by_key = {domain.key: domain for domain in layout.sum16_domains}
    runtime32_by_key = {domain.key: domain for domain in layout.runtime32_domains}
    for key in layout.recalculation_order:
        if key in sum16_by_key:
            domain = sum16_by_key[key]
            if domain.field < prefix_end:
                continue
            value = _sum16(data, domain.start, domain.end, domain.exclusions)
            _write_unsigned(data, domain.field, 2, value)
        else:
            rdomain = runtime32_by_key[key]
            xor_value, sum_value = _runtime32(data, rdomain.start, rdomain.end, rdomain.exclusions)
            if rdomain.sum_field >= prefix_end:
                _write_unsigned(data, rdomain.sum_field, 4, sum_value)
            if rdomain.xor_field >= prefix_end:
                _write_unsigned(data, rdomain.xor_field, 4, xor_value)

    result = bytes(data)
    require_valid(result, layout, f"recalculated {layout.key} image")
    return result


def checksum_byte_offsets(layout: ChecksumLayout) -> frozenset[int]:
    """Return the complete set of bytes owned by checksum references."""
    return frozenset(
        offset
        for _name, start, width in layout.checksum_fields
        for offset in range(start, start + width)
    )
