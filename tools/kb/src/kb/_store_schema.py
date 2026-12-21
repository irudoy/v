"""Schema definitions and lookup tables for `kb.store`."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kb import vocab

if TYPE_CHECKING:
    from collections.abc import Iterable

# Value specs: a plain value (a scalar, an array of scalars, or an inline
# table), an integer in hexadecimal, or a DID number in four hexadecimal
# digits.
PLAIN, HEX, DID = "plain", "hex", "did"
TEXT, INTEGER, BOOLEAN, STRINGS = "text", "integer", "boolean", "strings"


@dataclass(frozen=True)
class Table:
    """The schema of a table: its keys in canonical order with the spec of each
    value, and the keys that sort an array of the table."""

    keys: tuple[tuple[str, Any], ...] = ()
    sort: tuple[str, ...] = ()
    inline: bool = False

    def spec(self, key: str) -> Any:  # noqa: ANN401
        if type(self) is Table and type(key) is str:
            keys = self.keys
            lookup = self.__dict__.get("_lookup")
            if lookup is None or lookup[0] is not keys:
                index = _schema_index(keys)
                object.__setattr__(self, "_lookup", (keys, index))
            else:
                index = lookup[1]
            if index is not None:
                return index.get(key)
        for name, spec in self.keys:
            if name == key:
                return spec
        return None

    def order(self, keys: Iterable[str]) -> list[str]:
        known = [name for name, _ in self.keys if name in keys]
        if (
            type(self) is Table
            and isinstance(keys, (dict, list, tuple, set, frozenset))
            and len(keys) > 0
            and all(type(key) is str for key in keys)
        ):
            held = self.keys
            lookup = self.__dict__.get("_lookup")
            if lookup is None or lookup[0] is not held:
                index = _schema_index(held)
                object.__setattr__(self, "_lookup", (held, index))
            else:
                index = lookup[1]
            if index is not None:
                return known + sorted(key for key in keys if index.get(key) is None)
        return known + sorted(key for key in keys if self.spec(key) is None)


def _schema_index(keys: object) -> dict[str, Any] | None:
    """First specs of exact immutable grammar keys; other inputs keep scans."""
    if not isinstance(keys, tuple) or type(keys) is not tuple:
        return None
    if any(type(item) is not tuple or len(item) != 2 or type(item[0]) is not str for item in keys):
        return None
    index: dict[str, Any] = {}
    for name, spec in keys:
        if name not in index:
            index[name] = spec
    return index


_TABLE_SPEC, _TABLE_ORDER = Table.spec, Table.order
_PROGRAM_SHAPES = 64


def _table_program(table: Table, present: dict[str, Any]) -> tuple[tuple[str, Any], ...] | None:
    """Prepare schema lookups, retaining current values and nested specs."""
    if (
        type(table) is not Table
        or getattr(Table, "spec", None) is not _TABLE_SPEC
        or getattr(Table, "order", None) is not _TABLE_ORDER
        or "spec" in vars(table)
        or "order" in vars(table)
        or any(type(key) is not str for key in present)
    ):
        return None
    held = vars(table).get("_programs")
    if held is None or held[0] is not table.keys:
        index = _schema_index(table.keys)
        if index is None:
            return None
        held = (table.keys, index, OrderedDict())
        object.__setattr__(table, "_programs", held)
    index, programs = held[1:]
    if any(key not in index for key in present):
        return None
    shape = frozenset(present)
    if shape in programs:
        programs.move_to_end(shape)
        result: tuple[tuple[str, Any], ...] = programs[shape]
        return result
    program = tuple((key, table.spec(key)) for key in table.order(present))
    if any(
        spec is not None and type(spec) not in (str, Table, Array, Named) for _, spec in program
    ):
        return None
    while len(programs) >= _PROGRAM_SHAPES:
        programs.popitem(last=False)
    programs[shape] = program
    return program


@dataclass(frozen=True)
class Array:
    """An array of tables of one schema."""

    table: Table


@dataclass(frozen=True)
class Named:
    """A table whose keys are names and whose values are tables of one schema;
    the entries follow in alphabetical order."""

    table: Table


def _plain(*names: str) -> tuple[tuple[str, str], ...]:
    return tuple((name, PLAIN) for name in names)


def _text(*names: str) -> tuple[tuple[str, str], ...]:
    return tuple((name, TEXT) for name in names)


EVIDENCE = Table(_plain(*vocab.EVIDENCE_KEYS))
SCALE = ("unit", "scale", "to_raw", "scale_level")
INTERP = Table(
    (
        *_plain("access", "kernel"),
        ("offset", HEX),
        *_plain("cols", "rows", "step", "storage", "x_storage", "y_storage"),
    )
)
VIEW = Table(_plain(*vocab.VIEW_KEYS), sort=("name",))
EDITOR = Table((*_plain(*vocab.EDITOR_KEYS), ("view", Array(VIEW))))
CHANNEL = Table(_plain(*vocab.CHANNEL_KEYS))
CLAIM = Table(_plain("label", "id"), inline=True)
DIAGNOSTIC = Table(
    (
        *_plain("id", "kind", "label", "key"),
        ("claim", CLAIM),
        *_plain("applicability", "scope", "priority", "level", "note"),
        ("evidence", Array(EVIDENCE)),
    ),
    sort=("id",),
)
LEDGER_DEPENDENCY = Table(
    (
        *_plain("role", "to", "type", "end", "link_role", "relies", "supports", "offset_text"),
        ("offset", HEX),
    ),
    sort=("supports", "role", "to", "relies", "offset"),
)
LEDGER_OFFSET = Table(_plain("evidence", "text"), sort=("evidence",))
LEDGER = Table(
    (
        *_plain(
            "registry",
            "order",
            "binding",
            "fields",
            "notes",
            "storage_description",
            "identity",
            "contract",
            "scale",
            "title",
            "name",
        ),
        ("dependency", Array(LEDGER_DEPENDENCY)),
        ("offset", Array(LEDGER_OFFSET)),
    ),
    sort=("registry",),
)
BIT = Table(
    (*_plain("bit", "name", "offset", "summary", "level"), ("evidence", Array(EVIDENCE))),
    sort=("bit",),
)
CURATED = Table(_plain("order", "name", "title", "notes"))
SOURCE = Table(
    _plain("layout", "path", "sha256", "sections", "anchor", "role"), sort=("path", "anchor")
)
VALUE = Table(
    (*_plain("value", "name", "summary", "reachable", "level"), ("evidence", Array(EVIDENCE))),
    sort=("value",),
)
SYMBOL = Table(
    (
        *_plain(
            "layout",
            "address",
            "name",
            "level",
            "former",
            "images",
            "width",
            "signed",
            "storage",
            "cols",
            "rows",
            "points",
            "count",
            "quantity",
            *SCALE,
            "index",
            "attribute",
            "summary",
            "note",
        ),
        ("interp", INTERP),
        ("editor", EDITOR),
        ("curated", CURATED),
        ("bit", Array(BIT)),
        ("evidence", Array(EVIDENCE)),
    ),
    sort=("layout", "address"),
)
STATUS = Table(
    (
        *_plain("layout", "state", "method", "target", "count", "candidate", "l0", "note"),
        ("evidence", Array(EVIDENCE)),
    ),
    sort=("layout",),
)
LINK = Table(
    (
        *_plain("type", "to", "slot"),
        ("offset", HEX),
        *_plain(
            "via",
            "layouts",
            "relies",
            "supports",
            "reverse_relies",
            "reverse_supports",
            "role",
            "note",
        ),
        ("evidence", Array(EVIDENCE)),
    ),
    sort=("type", "to", "slot", "offset"),
)
ANALOG = Table(_plain("to", "note"), sort=("to",))

COMMON = ("retired", "title", "summary", "note", "level", "home", "role", "block", "former")
KIND_KEYS: dict[str, tuple[tuple[str, Any], ...]] = {
    "fn": (*_plain("contract", "contract_level"), ("interp", INTERP)),
    "ram": (*_plain("width", "signed", *SCALE), ("bit", Array(BIT)), ("value", Array(VALUE))),
    "reg": (*_plain("width", "signed", *SCALE), ("bit", Array(BIT)), ("value", Array(VALUE))),
    "tbl": _plain("access", "cols", "rows", "storage", *SCALE),
    "axis": _plain("quantity", "points", "storage", *SCALE),
    "const": _plain("width", "count", "storage"),
    "hook": _plain("width"),
    "did": (("number", DID), *_plain("width")),
    "dtc": _plain("code", "group", "disabled"),
}
FEATURE_TABLES: tuple[tuple[str, Any], ...] = (
    ("editor", EDITOR),
    ("channel", CHANNEL),
    ("diagnostic", Array(DIAGNOSTIC)),
    ("ledger", Array(LEDGER)),
    ("source", Array(SOURCE)),
)
ARRAYS: tuple[tuple[str, Any], ...] = (
    ("symbol", Array(SYMBOL)),
    ("status", Array(STATUS)),
    ("link", Array(LINK)),
    ("analog", Array(ANALOG)),
)

TARGET = Table(_plain("layout", "status", "note"), sort=("layout",))
CATALOG = Table((("order", INTEGER), *_text("source", "sha256", "original")), sort=("order",))
RESEARCH = Table(
    (
        *_text("state", "source_commit", "source_path", "source_sha256"),
        ("order", INTEGER),
        *_text("step_sha256", "original"),
    )
)
STEP = Table(
    (
        *_text("from", "to", "effect", "sign"),
        ("via", STRINGS),
        ("note", TEXT),
        ("specs", STRINGS),
        ("research", RESEARCH),
    )
)
DASHBOARD = Table(
    _plain(
        "label",
        "digits",
        "unit",
        "hexadecimal",
        "group",
        "panel",
        "panel_label",
        "order",
        "description",
    )
)
SUBBLOCK = Table((*_text("id", "title", "summary"), ("members", STRINGS)))
DESIGNED: dict[str, Table] = {
    "stage": Table((*_text("title", "lane"), ("order", INTEGER), *_text("summary"))),
    "block": Table(
        (
            *_text("title", "stage", "summary"),
            ("generic", BOOLEAN),
            ("specs", STRINGS),
            ("home", TEXT),
            ("order", INTEGER),
            ("subblock", Array(SUBBLOCK)),
        )
    ),
    "endpoint": Table(
        (
            *_text("title", "direction", "block", "peripheral", "summary"),
            ("registers", STRINGS),
            ("functions", STRINGS),
            ("specs", STRINGS),
            ("home", TEXT),
            ("layouts", STRINGS),
            ("order", INTEGER),
        )
    ),
    "chain": Table(
        (
            *_text("title", "summary", "quantity", "output"),
            ("specs", STRINGS),
            ("home", TEXT),
            ("layouts", STRINGS),
            ("order", INTEGER),
            ("step", Array(STEP)),
        )
    ),
    "signal": Table(_plain("title", "domain", "priority", "coverage", "basis", "observes", "note")),
    "field": Table(
        (
            *_plain("signal", "source", "origin", "width", "signed", "scale", "frame"),
            ("offset", HEX),
            ("dashboard", DASHBOARD),
        )
    ),
    "feature": Table(
        (
            *_plain(
                "title",
                "summary",
                "specs",
                "acceptance",
                "requires",
                "vendor",
                "requirements_state",
            ),
            ("catalog", Array(CATALOG)),
            ("target", Array(TARGET)),
        )
    ),
}
