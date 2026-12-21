"""Shared schema constants, binary readers, and census helpers for `kb.adapters.native`."""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from kb import derive, l0, match, repo, vocab

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from types import ModuleType

    from kb.model import Builder, SymbolKey


@dataclass(frozen=True)
class ReaderPending:
    key: SymbolKey
    accessor: int
    item: dict[str, object]
    src: str


@dataclass(frozen=True)
class AxisPending:
    key: SymbolKey
    slot: str
    address: int
    src: str


@dataclass(frozen=True)
class BindingPending:
    layout: str
    address: int
    kinds: tuple[str, ...]
    function: SymbolKey
    item: dict[str, str]
    src: str


PendingEntry = ReaderPending | AxisPending | BindingPending


def int_field(mapping: Mapping[str, object], key: str) -> int:
    value = mapping[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{key}: expected int, got {value!r}")
    return value


def str_field(mapping: Mapping[str, object], key: str) -> str:
    value = mapping[key]
    if not isinstance(value, str):
        raise TypeError(f"{key}: expected str, got {value!r}")
    return value


def stash_pending(b: Builder) -> list[PendingEntry]:
    held = b.stash.get(STASH_KEY)
    typed: list[PendingEntry] = (
        [item for item in held if isinstance(item, (ReaderPending, AxisPending, BindingPending))]
        if isinstance(held, list)
        else []
    )
    b.stash[STASH_KEY] = typed
    return typed


STASH_KEY = "kb.adapters.native"
NATIVE_TARGETS = Path("tools/mapkit/native_targets.py")
TABLES = Path("defs/registries/vq37-native-tables.toml")
FUEL_CUT = Path("defs/registries/vq37-native-fuel-cut.toml")
SCHEMA_VERSIONS = {TABLES: 4, FUEL_CUT: 1}
KINDS = {"table": "tbl", "axis": "axis"}
EDITOR = (
    "name",
    "category",
    "order",
    "format",
    "fine",
    "coarse",
    "mask",
    "constant_content",
    "static_axis",
    "static_axis_name",
    "static_axis_x",
    "static_axis_x_name",
    "static_axis_y",
    "static_axis_y_name",
)
# Symbol keys and the entry keys that state them.
GEOMETRY = {
    "tbl": (("cols", "width"), ("rows", "height")),
    "axis": (("points", "length"), ("quantity", "kind")),
}
KEYS = (
    ("unit", "units"),
    ("scale", "scale_expr"),
    ("to_raw", "to_byte"),
    ("scale_level", "scale_conf"),
    ("level", "confidence"),
    ("summary", "semantics"),
)
# The axis entries of the registry state no semantics; the meaning keeps its
# summary.
SYMBOL_KEYS = {"tbl": KEYS, "axis": tuple(pair for pair in KEYS if pair[0] != "summary")}
ENTRY_KEYS = frozenset(
    {
        "id",
        "address",
        "width",
        "height",
        "length",
        "kind",
        "storagetype",
        "values_sha256",
        "pointer_bindings",
        "axis_x",
        "axis_y",
        "note",
        *EDITOR,
        *(source for _, source in KEYS),
    }
)
TARGET_KEYS = frozenset({"stock_sha256", *KINDS, "absent"})
INHERITED_TABLE_KEYS = frozenset({"inherits", "stock_sha256", "values_sha256"})
FUEL_CUT_VALUE_KEYS = frozenset(
    {
        "delay_calibration_value",
        "axis_values",
        "caps_values",
        "curve_values",
    }
)
FUNCTION = re.compile(r"\bFUN_([0-9A-Fa-f]{8})\b")
# Fuel-cut keys that give symbols, with their kind; None takes the kind of the
# address space.
FUEL_CUT_SYMBOLS = (
    ("function_address", "fn"),
    ("coordinator_address", "fn"),
    ("selector_address", None),
    ("rpm_address", None),
    ("state_address", None),
    ("delay_address", None),
    ("delay_calibration_address", "tbl"),
    ("caps_address", "tbl"),
    ("curves_address", "tbl"),
    ("axis_address", "axis"),
)
BITS = (("state_armed_mask", "armed"), ("state_active_mask", "active"))
# Fuel-cut data with the key of its values and their storage.
FUEL_CUT_DATA = (
    ("axis_address", "axis_values", "uint16"),
    ("caps_address", "caps_values", "uint16"),
    ("curves_address", "curve_values", "uint16"),
    ("delay_calibration_address", "delay_calibration_value", "uint8"),
)
BINDINGS = {"pointer_bindings": ("tbl", "axis", "const"), "ram_pointer_bindings": ("ram", "reg")}
FUEL_CUT_KEYS = frozenset(
    {
        "inherits",
        "stock_sha256",
        "function_size",
        "function_sha256",
        "coordinator_pointer_site",
        "coordinator_predicate_ordinal",
        "predicate_call_site",
        "predicate_instruction_ordinal",
        "delay_calibration_value",
        "axis_values",
        "caps_values",
        "curve_values",
        "evidence",
        "state_armed_address",
        *(name for name, _ in FUEL_CUT_SYMBOLS),
        *(name for name, _ in BITS),
        *BINDINGS,
    }
)
# Operand columns of the accessor census.
OPERANDS = ("bt_r4", "bt_r5", "bt_r6", "df_r4", "df_r5", "df_r6", "df_r7")


def as_object(value: object) -> object:
    return value


@runtime_checkable
class ImageLike(Protocol):
    @property
    def path(self) -> Path: ...

    @property
    def sha256(self) -> str: ...


@dataclass(frozen=True)
class NativeTargetsFacade:
    """Typed wrapper around dynamically loaded `tools/mapkit/native_targets.py`."""

    module: ModuleType

    def _call(self, name: str, root: Path | None) -> object:
        func = self.module.__dict__[name]
        if not callable(func):
            raise TypeError(f"{name} is not callable on {self.module.__name__}")
        return func() if root is None else func(root)

    def fuel_cut_targets(self, root: Path | None = None) -> tuple[str, ...]:
        result = self._call("fuel_cut_targets", root)
        if not isinstance(result, (tuple, list)):
            raise TypeError("fuel_cut_targets returned non-sequence")
        return tuple(str(item) for item in result)

    def table_targets(self, root: Path | None = None) -> tuple[str, ...]:
        result = self._call("table_targets", root)
        if not isinstance(result, (tuple, list)):
            raise TypeError("table_targets returned non-sequence")
        return tuple(str(item) for item in result)

    def table_target_families(self, root: Path | None = None) -> tuple[frozenset[str], ...]:
        result = self._call("table_target_families", root)
        if not isinstance(result, (tuple, list)):
            raise TypeError("table_target_families returned non-sequence")
        families: list[frozenset[str]] = []
        for group in result:
            if not isinstance(group, (frozenset, set, tuple, list)):
                raise TypeError("table_target_families group is not iterable")
            families.append(frozenset(str(rom) for rom in group))
        return tuple(families)


@lru_cache(maxsize=8)
def load_native_targets_cached(path: Path, mtime_ns: int, size: int) -> NativeTargetsFacade:
    name = f"kb_native_targets_{hash((path, mtime_ns, size)) & 0xFFFFFFFF:08x}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return NativeTargetsFacade(module)


def native_targets(root: Path = repo.ROOT) -> NativeTargetsFacade:
    candidate = Path(root) / NATIVE_TARGETS
    if not candidate.is_file():
        candidate = repo.ROOT / NATIVE_TARGETS
    path = candidate.resolve()
    st = path.stat()
    return load_native_targets_cached(path, st.st_mtime_ns, st.st_size)


def inputs(_root: Path) -> list[str]:
    return [TABLES.as_posix(), FUEL_CUT.as_posix()]


def load_document(b: Builder, root: Path, path: Path) -> dict[str, object]:
    raw = tomllib.loads((root / path).read_text(encoding="utf-8"))
    document: dict[str, object] = {str(k): as_object(v) for k, v in raw.items()}
    version = document.get("schema_version")
    if version != SCHEMA_VERSIONS[path]:
        b.issue(
            "schema",
            path.as_posix(),
            "schema_version",
            f"schema_version {version!r}; the adapter reads {SCHEMA_VERSIONS[path]}",
        )
    return document


def format_location(layout: str, address: int) -> str:
    return f"{layout}:{address:08x}"


@lru_cache(maxsize=32)
def read_image(path: Path) -> bytes:
    return path.read_bytes()


def read_values(data: bytes | bytearray, address: int, storage: str, count: int) -> list[int]:
    """`count` unsigned big-endian elements of `storage` at an address."""
    width = match.STORAGE_BYTES[storage]
    return [
        int.from_bytes(data[address + width * index : address + width * (index + 1)], "big")
        for index in range(count)
    ]


def entry_digest(
    kind: str,
    entry: Mapping[str, object],
    image: ImageLike | None,
) -> str | None:
    """The digest of the image block of an entry, or None without the image or
    the geometry."""
    raw_storage = entry.get("storagetype")
    storage = vocab.storage(raw_storage if isinstance(raw_storage, str) else None)
    if kind == "axis":
        raw_count = entry.get("length")
        count = raw_count if isinstance(raw_count, int) else 0
    else:
        raw_w, raw_h = entry.get("width"), entry.get("height")
        width = raw_w if isinstance(raw_w, int) else 0
        height = raw_h if isinstance(raw_h, int) else 0
        count = width * height
    if image is None or storage not in match.STORAGE_BYTES or not count:
        return None
    raw_start = entry["address"]
    if not isinstance(raw_start, int):
        return None
    return hashlib.sha256(
        read_image(image.path)[raw_start : raw_start + count * match.STORAGE_BYTES[storage]]
    ).hexdigest()


@lru_cache(maxsize=16)
def census(
    layout: str,
    root: Path = repo.ROOT,
) -> tuple[tuple[int, int, frozenset[int]], ...]:
    """(callsite, accessor, operands) of every census call of a layout, by
    callsite."""
    base = root / repo.L0 / layout
    calls: list[tuple[int, int, frozenset[int]]] = []
    for kernel in l0.census(layout, root).kernels:
        calls.extend(
            (
                int(row["callsite"], 16),
                int(row["accessor"], 16),
                frozenset(int(row[column], 16) for column in OPERANDS if row[column]),
            )
            for row in derive.read_rows(base / l0.Census.file(kernel))
        )
    return tuple(sorted(calls))


def census_call(
    layout: str,
    root: Path,
    operands: frozenset[int] | set[int],
    accessor: int | None = None,
) -> dict[str, str] | None:
    """The `l0` identity item at the first census call of a layout that passes
    every address of `operands`, or, with `accessor`, that the accessor makes
    with one of them; None when no call does."""
    for site, caller, passed in census(layout, root):
        if (accessor is None and operands <= passed) or (caller == accessor and operands & passed):
            return {"kind": "l0", "supports": "identity", "at": format_location(layout, site)}
    return None


def iter_targets(
    b: Builder,
    src: str,
    document: Mapping[str, object],
    catalog: Mapping[str, repo.Image],
    known: frozenset[str],
) -> Iterator[tuple[str, str, dict[str, object]]]:
    """(ROM, layout, target) of each target in file order."""
    layout_of = {rom: layout.id for layout in b.layouts.values() for rom in layout.images}
    raw_targets = document.get("target", {})
    if not isinstance(raw_targets, dict):
        return
    for rom, target_raw in raw_targets.items():
        if not isinstance(rom, str) or not isinstance(target_raw, dict):
            continue
        target: dict[str, object] = {str(k): as_object(v) for k, v in target_raw.items()}
        subject = f"target.{rom}"
        layout = layout_of.get(rom)
        if layout is None:
            b.issue("schema", src, subject, "no layout holds the image")
            continue
        for key in sorted(set(target) - known):
            b.issue("schema", src, subject, f"unknown key {key}")
        image = catalog.get(rom)
        if image is None or target.get("stock_sha256") != image.sha256:
            b.issue("audit", src, subject, "stock_sha256 disagrees with the image catalog")
        yield rom, layout, target
