"""Shared ROM/RAM range, manifest, and payload-lock primitives for firmware patches."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeGuard, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

_T = TypeVar("_T")

ROOT = Path(__file__).resolve().parents[2]
ByteOrder = Literal["big", "little"]
STORAGE_BYTES: dict[str, int] = {"uint8": 1, "uint16": 2, "uint32": 4}
PLACEHOLDER_SHA256 = "0" * 64


@dataclass(frozen=True, order=True)
class AddressRange:
    start: int
    end: int
    key: str = ""

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError(
                f"{self.key or 'range'}: invalid half-open range [{self.start:#x}, {self.end:#x})"
            )

    @property
    def size(self) -> int:
        return self.end - self.start

    def contains(self, other: AddressRange) -> bool:
        return self.start <= other.start and other.end <= self.end

    def overlaps(self, other: AddressRange) -> bool:
        return self.start < other.end and other.start < self.end


@dataclass(frozen=True)
class CodeRegion:
    key: str
    span: AddressRange
    entry: int


@dataclass(frozen=True)
class AssemblyUnit:
    key: str
    source: str
    span: AddressRange
    fill: int
    language: str
    expected_sha256: str
    instruction_count: int
    data_bytes: int
    code_regions: tuple[str, ...]


@dataclass(frozen=True)
class Hook:
    key: str
    address: int
    width: int
    stock: int
    replacement: int
    purpose: str


@dataclass(frozen=True)
class Anchor:
    key: str
    address: int
    width: int
    value: int
    purpose: str


class AssemblyLayoutLike(Protocol):
    @property
    def assembly_units(self) -> tuple[AssemblyUnit, ...]: ...

    @property
    def assembly_unit_by_key(self) -> dict[str, AssemblyUnit]: ...


def byte_order(value: str) -> ByteOrder:
    if value == "big":
        return "big"
    if value == "little":
        return "little"
    raise ValueError(f"unsupported byte order {value!r}")


def read_integer(
    data: bytes | bytearray | memoryview,
    address: int,
    width: int,
    order: str = "big",
) -> int:
    return int.from_bytes(data[address : address + width], byte_order(order))


def require_keys(
    table: Mapping[str, Any],
    keys: Iterable[str],
    context: str,
) -> None:
    missing = [key for key in keys if key not in table]
    if missing:
        raise ValueError(f"{context}: missing fields {', '.join(missing)}")


@dataclass(frozen=True)
class PayloadPolicy:
    """Validation and serialization options for tracked ``*-payloads.toml`` bundles."""

    schema_version: int = 1
    allow_payloads_ready_flag: bool = False
    payloads_ready: bool = True
    allow_placeholder: bool = False


def _is_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_str(value: object) -> TypeGuard[str]:
    return isinstance(value, str)


def require_exact_keys(
    table: object,
    expected: Iterable[str],
    context: str,
    *,
    optional: Iterable[str] = (),
) -> dict[str, Any]:
    if not _is_dict(table):
        raise ValueError(f"{context}: expected table")
    actual = set(table)
    required = set(expected)
    allowed = required | set(optional)
    if not (required <= actual <= allowed):
        raise ValueError(
            f"{context}: fields differ; "
            f"missing={sorted(required - actual)}; "
            f"extra={sorted(str(key) for key in actual - allowed)}"
        )
    result: dict[str, Any] = {}
    for key, value in table.items():
        if not _is_str(key):
            raise ValueError(f"{context}: expected string keys")
        result[key] = value
    return result


def require_sha256(value: object, context: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ValueError(f"{context}: expected 64-char lowercase hex SHA-256")
    return value


def unique(items: Iterable[_T], key: Callable[[_T], Any], context: str) -> None:
    seen: set[Any] = set()
    for item in items:
        value = key(item)
        if value in seen:
            raise ValueError(f"{context}: duplicate value {value}")
        seen.add(value)


def resolve_unit_source(manifest_dir: Path, unit: AssemblyUnit | str) -> Path:
    """Resolve an assembly ``.s`` source directly inside its feature manifest directory."""
    filename = unit.source if isinstance(unit, AssemblyUnit) else unit
    return manifest_dir / filename


def validate_assembled_blob(
    unit: AssemblyUnit,
    blob: bytes | bytearray | memoryview | str | Path,
    *,
    payloads_ready: bool = True,
    allow_placeholder: bool = False,
) -> bytes:
    """Validate one raw assembled unit payload against its manifest span and SHA-256."""
    raw = Path(blob).read_bytes() if isinstance(blob, (str, Path)) else bytes(blob)
    if len(raw) != unit.span.size:
        raise ValueError(f"{unit.key}: blob has {len(raw)} bytes, expected {unit.span.size}")
    digest = hashlib.sha256(raw).hexdigest()
    if unit.expected_sha256 == PLACEHOLDER_SHA256:
        if allow_placeholder or not payloads_ready:
            return raw
        raise ValueError(f"{unit.key}: expected_sha256 is unset while payloads_ready=True")
    if digest != unit.expected_sha256:
        raise ValueError(f"{unit.key}: blob SHA-256 is {digest}, expected {unit.expected_sha256}")
    return raw


def load_toml_payloads(
    layout: AssemblyLayoutLike,
    path: str | Path,
    *,
    policy: PayloadPolicy | None = None,
) -> dict[str, bytes]:
    """Read and SHA-validate a feature's tracked ``*-payloads.toml`` bundle."""
    resolved_policy = PayloadPolicy() if policy is None else policy
    resolved = Path(path)
    with resolved.open("rb") as source:
        document = tomllib.load(source)
    optional = ("payloads_ready",) if resolved_policy.allow_payloads_ready_flag else ()
    raw = require_exact_keys(
        document,
        ("schema_version", "units"),
        str(resolved),
        optional=optional,
    )
    if raw["schema_version"] != resolved_policy.schema_version:
        raise ValueError(f"{resolved}: unsupported payload schema {raw['schema_version']!r}")
    if resolved_policy.allow_payloads_ready_flag:
        doc_ready = raw.get("payloads_ready", True)
        if type(doc_ready) is not bool:
            raise ValueError(f"{resolved}: payloads_ready must be a boolean")
        if resolved_policy.payloads_ready and not doc_ready:
            raise ValueError(
                f"{resolved}: payloads_ready=False while layout requires locked payloads"
            )
    units_raw = raw["units"]
    if not _is_dict(units_raw):
        raise ValueError(f"{resolved}: missing [units] table")
    expected = set(layout.assembly_unit_by_key)
    actual = set(units_raw)
    if actual != expected:
        raise ValueError(
            f"{resolved}: payload set differs; "
            f"missing={sorted(expected - actual)}; "
            f"extra={sorted(str(key) for key in actual - expected)}"
        )
    result: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        text = units_raw[unit.key]
        if not _is_str(text):
            raise ValueError(f"{resolved}: {unit.key} payload is not text")
        try:
            blob = bytes.fromhex("".join(text.split()))
        except ValueError as error:
            raise ValueError(f"{resolved}: {unit.key} payload is not hexadecimal") from error
        result[unit.key] = validate_assembled_blob(
            unit,
            blob,
            payloads_ready=resolved_policy.payloads_ready,
            allow_placeholder=resolved_policy.allow_placeholder,
        )
    return result


def render_toml_payloads(
    layout: AssemblyLayoutLike,
    blobs: Mapping[str, bytes | bytearray | memoryview],
    *,
    header_lines: Sequence[str],
    policy: PayloadPolicy | None = None,
) -> str:
    """Render deterministic TOML text for a feature's tracked ``*-payloads.toml`` bundle."""
    resolved_policy = PayloadPolicy() if policy is None else policy
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError(
            f"payload set differs; missing={sorted(expected - set(blobs))}; "
            f"extra={sorted(set(blobs) - expected)}"
        )
    lines = [*header_lines, f"schema_version = {resolved_policy.schema_version}"]
    if resolved_policy.allow_payloads_ready_flag and not resolved_policy.payloads_ready:
        lines.append("payloads_ready = false")
    lines.extend(("", "[units]"))
    for unit in layout.assembly_units:
        blob = validate_assembled_blob(
            unit,
            blobs[unit.key],
            payloads_ready=resolved_policy.payloads_ready,
            allow_placeholder=resolved_policy.allow_placeholder,
        )
        encoded = blob.hex()
        lines.append(f'{unit.key} = """')
        lines.extend(encoded[index : index + 64] for index in range(0, len(encoded), 64))
        lines.append('"""')
    return "\n".join(lines) + "\n"


def load_blob_overrides(
    layout: AssemblyLayoutLike,
    arguments: Iterable[tuple[str, str | Path]],
) -> dict[str, bytes]:
    overrides: dict[str, bytes] = {}
    for key, path in arguments:
        if key in overrides:
            raise ValueError(f"duplicate blob override for {key!r}")
        unit = layout.assembly_unit_by_key.get(key)
        if unit is None:
            raise ValueError(f"unknown assembly unit {key!r}")
        overrides[key] = validate_assembled_blob(unit, path)
    return overrides
