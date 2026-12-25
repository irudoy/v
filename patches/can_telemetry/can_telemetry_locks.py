"""Derive the byte locks of the canonical CAN telemetry layout from its payloads.

The layout locks every assembly unit by the SHA-256 of its fill-aware blob,
its instruction count and its data-byte count, and locks the default
composition by its SHA-256. Every value follows from the unit sources, the
assembled blobs and the Rolling Launch base, so an intentional source change
derives its locks instead of computing them by hand. Rendering rewrites only
these values in the layout text and keeps every other byte of the file.
"""

from __future__ import annotations

import hashlib
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import target_symbols  # noqa: E402
from patches.can_telemetry import can_telemetry_compose, can_telemetry_layout  # noqa: E402
from patches.map_switching import map_switching_assembly as common  # noqa: E402

ZERO_SHA256 = "0" * 64
COMPOSITION_FIELD = "expected_composition_sha256"
UNIT_FIELDS = ("expected_sha256", "instruction_count", "data_bytes")
SHA256_VALUE = r'"[0-9a-f]{64}"'
COUNT_VALUE = r"[0-9]+"
_FIELD_VALUES = {
    COMPOSITION_FIELD: SHA256_VALUE,
    "expected_sha256": SHA256_VALUE,
    "instruction_count": COUNT_VALUE,
    "data_bytes": COUNT_VALUE,
}
_TABLE_RE = re.compile(r"\s*(\[\[?)\s*([A-Za-z0-9_.]+)\s*\]\]?\s*(?:#.*)?")
_FIELD_RE = re.compile(r"(\s*([A-Za-z0-9_]+)\s*=\s*)(.*?)(\s*(?:#.*)?)")
_UNIT_KEY_RE = re.compile(r'\s*key\s*=\s*"([^"]+)"\s*(?:#.*)?')


class LockError(ValueError):
    """Raised when telemetry locks cannot be derived or rendered."""


@dataclass(frozen=True)
class UnitLock:
    key: str
    expected_sha256: str
    instruction_count: int
    data_bytes: int


@dataclass(frozen=True)
class Locks:
    units: tuple[UnitLock, ...]
    expected_composition_sha256: str

    @property
    def unit_by_key(self) -> dict[str, UnitLock]:
        return {item.key: item for item in self.units}


@dataclass
class _RenderCursor:
    table: str | None = None
    unit: str | None = None
    seen: dict[str | None, set[str]] = field(default_factory=dict)


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def locks_of(layout: can_telemetry_layout.Layout) -> Locks:
    """Return the locks that ``layout`` declares."""
    return Locks(
        units=tuple(
            UnitLock(
                key=unit.key,
                expected_sha256=unit.expected_sha256,
                instruction_count=unit.instruction_count,
                data_bytes=unit.data_bytes,
            )
            for unit in layout.assembly_units
        ),
        expected_composition_sha256=layout.expected_composition_sha256,
    )


def apply(layout: can_telemetry_layout.Layout, locks: Locks) -> can_telemetry_layout.Layout:
    """Return ``layout`` with every lock value taken from ``locks``."""
    by_key = locks.unit_by_key
    if set(by_key) != set(layout.assembly_unit_by_key) or len(by_key) != len(locks.units):
        raise LockError(
            f"lock units {sorted(by_key)} differ from the layout units "
            f"{sorted(layout.assembly_unit_by_key)}"
        )
    return replace(
        layout,
        assembly_units=tuple(
            replace(
                unit,
                expected_sha256=by_key[unit.key].expected_sha256,
                instruction_count=by_key[unit.key].instruction_count,
                data_bytes=by_key[unit.key].data_bytes,
            )
            for unit in layout.assembly_units
        ),
        expected_composition_sha256=locks.expected_composition_sha256,
    )


def counted(layout: can_telemetry_layout.Layout) -> can_telemetry_layout.Layout:
    """Return ``layout`` with the instruction and data-byte counts of each
    unit taken from its source, before any source validator compares them."""
    source_dir = can_telemetry_layout.DEFAULT_MANIFEST.parent
    source_texts = layout.source_text_by_unit
    units = []
    rom_symbols = target_symbols.symbols_for_rom(layout.rom)
    for unit in layout.assembly_units:
        source_path = source_dir / unit.source
        source = source_texts.get(unit.key)
        if source is None:
            source = source_path.read_text(encoding="utf-8")
        parsed = common.parse_source_text(
            source, source_path, unit.span.start, unit.span.end, symbols=rom_symbols
        )
        units.append(
            replace(
                unit,
                instruction_count=parsed.instruction_count,
                data_bytes=parsed.data_bytes,
            )
        )
    return replace(layout, assembly_units=tuple(units))


def derive(
    layout: can_telemetry_layout.Layout,
    parsed_by_unit: Mapping[str, common.ParsedSource],
    blobs: Mapping[str, bytes | bytearray | memoryview],
    base: bytes | bytearray | memoryview | None = None,
) -> Locks:
    """Derive the locks of independently assembled ``blobs``.

    ``parsed_by_unit`` holds the validated unit sources. The composition lock
    is the SHA-256 of the default composition over ``base``, which defaults to
    the tracked Rolling Launch composition.
    """
    expected = set(layout.assembly_unit_by_key)
    for name, values in (("blob", blobs), ("parsed source", parsed_by_unit)):
        if set(values) != expected:
            raise LockError(
                f"{name} set differs; missing={sorted(expected - set(values))}; "
                f"extra={sorted(set(values) - expected)}"
            )
    units = []
    for unit in layout.assembly_units:
        blob = bytes(blobs[unit.key])
        if len(blob) != unit.span.size:
            raise LockError(f"{unit.key}: blob has {len(blob)} bytes, expected {unit.span.size}")
        parsed = parsed_by_unit[unit.key]
        units.append(
            UnitLock(
                key=unit.key,
                expected_sha256=sha256(blob),
                instruction_count=parsed.instruction_count,
                data_bytes=parsed.data_bytes,
            )
        )
    unit_locked = apply(layout, Locks(tuple(units), ZERO_SHA256))
    # A zero composition lock leaves the default composition unchecked, so
    # compose validates the sources, instructions and write set alone.
    composition = can_telemetry_compose.compose(layout=unit_locked, base=base, blobs=blobs)
    return Locks(tuple(units), composition.sha256)


def changes(
    layout: can_telemetry_layout.Layout,
    locks: Locks,
) -> tuple[tuple[str, str | int, str | int], ...]:
    """Return ``(field, declared, derived)`` for each lock that differs."""
    result: list[tuple[str, str | int, str | int]] = []
    declared = locks_of(layout)
    for unit in declared.units:
        derived = locks.unit_by_key[unit.key]
        for field_name in UNIT_FIELDS:
            before = getattr(unit, field_name)
            after = getattr(derived, field_name)
            if before != after:
                result.append((f"{unit.key}.{field_name}", before, after))
    if declared.expected_composition_sha256 != locks.expected_composition_sha256:
        result.append(
            (
                COMPOSITION_FIELD,
                declared.expected_composition_sha256,
                locks.expected_composition_sha256,
            )
        )
    return tuple(result)


def _encoded(field_name: str, value: str | int) -> str:
    return f'"{value}"' if _FIELD_VALUES[field_name] == SHA256_VALUE else str(value)


def _rewrite(line: str, field_name: str, value: str | int, context: str) -> str:
    match = _FIELD_RE.fullmatch(line)
    if match is None or not re.fullmatch(_FIELD_VALUES[field_name], match.group(3)):
        raise LockError(f"{context}: {field_name} is not a literal lock value")
    return f"{match.group(1)}{_encoded(field_name, value)}{match.group(4)}"


def _render_field_line(
    body: str,
    number: int,
    cursor: _RenderCursor,
    locks: Locks,
    context: str,
) -> str:
    field_match = _FIELD_RE.fullmatch(body)
    name = field_match.group(2) if field_match else None
    if cursor.table is None and name == COMPOSITION_FIELD:
        if COMPOSITION_FIELD in cursor.seen.setdefault(None, set()):
            raise LockError(f"{context}:{number}: {name} is declared twice")
        cursor.seen[None].add(name)
        return _rewrite(body, name, locks.expected_composition_sha256, f"{context}:{number}")
    if cursor.table == "assembly_unit" and name in UNIT_FIELDS:
        if cursor.unit is None:
            raise LockError(f"{context}:{number}: {name} precedes the unit key")
        if name in cursor.seen[cursor.unit]:
            raise LockError(f"{context}:{number}: {cursor.unit}.{name} is declared twice")
        cursor.seen[cursor.unit].add(name)
        by_key = locks.unit_by_key
        return _rewrite(body, name, getattr(by_key[cursor.unit], name), f"{context}:{number}")
    return body


def _render_line(
    body: str,
    number: int,
    cursor: _RenderCursor,
    locks: Locks,
    context: str,
) -> str:
    header = _TABLE_RE.fullmatch(body)
    if header:
        cursor.table = header.group(2) if header.group(1) == "[[" else f"[{header.group(2)}]"
        cursor.unit = None
        return body
    if cursor.table == "assembly_unit":
        key = _UNIT_KEY_RE.fullmatch(body)
        if key:
            unit = key.group(1)
            if unit not in locks.unit_by_key:
                raise LockError(f"{context}:{number}: unit {unit!r} has no lock")
            if unit in cursor.seen:
                raise LockError(f"{context}:{number}: unit {unit!r} is declared twice")
            cursor.unit = unit
            cursor.seen[unit] = set()
            return body
    return _render_field_line(body, number, cursor, locks, context)


def _validate_seen_locks(
    seen: Mapping[str | None, set[str]],
    by_key: Mapping[str, UnitLock],
    context: str,
) -> None:
    if COMPOSITION_FIELD not in seen.get(None, ()):
        raise LockError(f"{context}: {COMPOSITION_FIELD} is not declared")
    missing_units = sorted(set(by_key) - set(seen) - {None})
    if missing_units:
        raise LockError(f"{context}: locked units {missing_units} are not declared")
    for key, fields_seen in seen.items():
        if key is not None and fields_seen != set(UNIT_FIELDS):
            raise LockError(
                f"{context}: unit {key!r} lacks {sorted(set(UNIT_FIELDS) - fields_seen)}"
            )


def render(text: str, locks: Locks, context: str = "can-telemetry-layout.toml") -> str:
    """Return the layout ``text`` with every lock value from ``locks``.

    Each lock field must occur exactly once in its table; every other byte of
    the text is kept.
    """
    cursor = _RenderCursor()
    output = []
    for number, raw in enumerate(text.splitlines(keepends=True), 1):
        body = raw.rstrip("\r\n")
        ending = raw[len(body) :]
        output.append(_render_line(body, number, cursor, locks, context) + ending)
    _validate_seen_locks(cursor.seen, locks.unit_by_key, context)
    rendered = "".join(output)
    _require_lock_fields_only(text, rendered, locks, context)
    return rendered


def _require_lock_fields_only(text: str, rendered: str, locks: Locks, context: str) -> None:
    """Require the parsed tables to differ in the lock values alone."""
    expected = tomllib.loads(text)
    expected[COMPOSITION_FIELD] = locks.expected_composition_sha256
    for item in expected["assembly_unit"]:
        lock = locks.unit_by_key[item["key"]]
        for field_name in UNIT_FIELDS:
            item[field_name] = getattr(lock, field_name)
    if tomllib.loads(rendered) != expected:
        raise LockError(f"{context}: rendering changes fields other than the locks")


def load_text(
    text: str,
    name: str = can_telemetry_layout.DEFAULT_MANIFEST.name,
) -> can_telemetry_layout.Layout:
    """Load and validate a layout from ``text``."""
    with tempfile.TemporaryDirectory(prefix="vq-telemetry-locks-") as directory:
        path = Path(directory) / name
        path.write_text(text, encoding="utf-8")
        return can_telemetry_layout.load_layout(path)
