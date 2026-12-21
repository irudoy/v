"""Entity files of `kb/` (tools/kb/SPEC.md, sections 4 and 7).

A meaning lives at `kb/<kind>/<name>.toml` and a designed entity at
`kb/<kind>/<slug>.toml`. `render` writes a document in the canonical form of
section 4.2: keys in the order of the schema of the kind, absent keys omitted,
short strings on one line, long strings wrapped within 78 columns, arrays that
do not fit on one line with one element per line, DID numbers and offsets in
hexadecimal, and arrays of tables sorted by the keys the schema names. Keys
outside the schema follow the known keys in alphabetical order. `canonical` is
the `canonical` check: every file equals the rendering of its parse.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import vocab
from kb._store_schema import (
    _PROGRAM_SHAPES,
    _TABLE_ORDER,
    _TABLE_SPEC,
    ANALOG,
    ARRAYS,
    BIT,
    BOOLEAN,
    CATALOG,
    CHANNEL,
    CLAIM,
    COMMON,
    CURATED,
    DASHBOARD,
    DESIGNED,
    DIAGNOSTIC,
    DID,
    EDITOR,
    EVIDENCE,
    FEATURE_TABLES,
    HEX,
    INTEGER,
    INTERP,
    KIND_KEYS,
    LEDGER,
    LEDGER_DEPENDENCY,
    LEDGER_OFFSET,
    LINK,
    PLAIN,
    RESEARCH,
    SCALE,
    SOURCE,
    STATUS,
    STEP,
    STRINGS,
    SUBBLOCK,
    SYMBOL,
    TARGET,
    TEXT,
    VALUE,
    VIEW,
    Array,
    Named,
    Table,
    _plain,
    _schema_index,
    _table_program,
    _text,
)
from kb.model import Issue, Model, Symbol

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "ANALOG",
    "ARRAYS",
    "BARE_KEY",
    "BIT",
    "BOOLEAN",
    "CATALOG",
    "CHANNEL",
    "CLAIM",
    "COMMON",
    "CURATED",
    "DASHBOARD",
    "DESIGNED",
    "DIAGNOSTIC",
    "DID",
    "EDITOR",
    "ESCAPABLE",
    "ESCAPES",
    "EVIDENCE",
    "FEATURE_TABLES",
    "HEX",
    "INDENT",
    "INTEGER",
    "INTERP",
    "KIND_KEYS",
    "LEDGER",
    "LEDGER_DEPENDENCY",
    "LEDGER_OFFSET",
    "LINK",
    "PLAIN",
    "RESEARCH",
    "SCALE",
    "SHORT",
    "SOURCE",
    "STATUS",
    "STEP",
    "STRINGS",
    "SUBBLOCK",
    "SYMBOL",
    "TARGET",
    "TEXT",
    "TREE",
    "VALUE",
    "VIEW",
    "WIDTH",
    "_PROGRAM_SHAPES",
    "_TABLE_ORDER",
    "_TABLE_SPEC",
    "Array",
    "Named",
    "Table",
    "_plain",
    "_schema_index",
    "_table_program",
    "_text",
    "canonical",
    "escape",
    "evidence_layouts",
    "files",
    "fmt",
    "link_layouts",
    "load",
    "owns",
    "path_of",
    "render",
    "render_batch",
    "schema",
    "string_lines",
    "write",
]

TREE = Path("kb")
WIDTH = 78
SHORT = 72
INDENT = "    "
BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}
ESCAPABLE = re.compile(r'[\x00-\x1f\x7f"\\]')


def schema(kind: str) -> Table:
    """The schema of the files of a kind."""
    if kind in DESIGNED:
        return Table((("retired", BOOLEAN), *DESIGNED[kind].keys), sort=DESIGNED[kind].sort)
    if kind not in KIND_KEYS:
        raise KeyError(kind)
    return Table(_plain(*COMMON) + KIND_KEYS[kind] + FEATURE_TABLES + ARRAYS)


_NATIVE_SCHEMA, _NATIVE_PLAIN = schema, _plain
_NATIVE_TABLE, _NATIVE_TABLE_INIT = Table, Table.__init__
_NATIVE_ARRAY, _NATIVE_NAMED, _NATIVE_INLINE = Array, Named, Table.inline
_RENDER_SCHEMAS: OrderedDict[str, tuple[tuple[Any, ...], Any, Any, Table]] = OrderedDict()


def _render_schema_fast_allowed(kind: str) -> bool:
    return (
        type(kind) is str
        and schema is _NATIVE_SCHEMA
        and _plain is _NATIVE_PLAIN
        and Table is _NATIVE_TABLE
        and Table.__init__ is _NATIVE_TABLE_INIT
        and Table.__getattribute__ is object.__getattribute__
        and Table.spec is _TABLE_SPEC
        and Table.order is _TABLE_ORDER
        and _table is _NATIVE_TABLE_RENDERER
    )


def _render_schema_sources(kind: str) -> tuple[Any, ...] | None:
    if kind in DESIGNED:
        declared = DESIGNED[kind]
        if type(declared) is not Table:
            return None
        return (declared.keys, declared.sort, BOOLEAN)
    if kind in KIND_KEYS:
        return (COMMON, KIND_KEYS[kind], FEATURE_TABLES, ARRAYS, PLAIN)
    return None


def _render_schema(kind: str) -> Table:
    """Prepare private grammar traversals while public schemas stay separate."""
    if not _render_schema_fast_allowed(kind):
        return schema(kind)
    sources = _render_schema_sources(kind)
    if sources is None:
        return schema(kind)
    held = _RENDER_SCHEMAS.get(kind)
    if held is not None:
        previous, keys, sort, table = held
        if (
            len(previous) == len(sources)
            and all(old is current for old, current in zip(previous, sources, strict=True))
            and table.keys is keys
            and table.sort is sort
            and table.inline is False
            and "spec" not in vars(table)
            and "order" not in vars(table)
        ):
            _RENDER_SCHEMAS.move_to_end(kind)
            return table
    if kind in DESIGNED:
        declared = DESIGNED[kind]
        if _schema_index(declared.keys) is None or type(declared.sort) is not tuple:
            return schema(kind)
    elif (
        type(COMMON) is not tuple
        or any(type(name) is not str for name in COMMON)
        or any(_schema_index(keys) is None for keys in sources[1:4])
    ):
        return schema(kind)
    table = schema(kind)
    while len(_RENDER_SCHEMAS) >= 32:
        _RENDER_SCHEMAS.popitem(last=False)
    _RENDER_SCHEMAS[kind] = sources, table.keys, table.sort, table
    return table


# Paths ---------------------------------------------------------------------


def path_of(kind: str, name: str) -> Path:
    return TREE / kind / f"{name}.toml"


def owns(model: Model, symbol: Symbol) -> bool:
    """Whether the files own a symbol: only files state it, or a file entry
    states its evidence. A file entry that only names the symbol of a registry
    joins its meaning, and the registry keeps the symbol's evidence."""
    tree = f"{TREE.as_posix()}/"
    return symbol.key in model.file_evidence or (
        bool(symbol.sources) and all(source.startswith(tree) for source in symbol.sources)
    )


def evidence_layouts(link: Mapping[str, Any]) -> set[str]:
    """The layouts of the evidence locations of a stored link."""
    return {
        item["at"].split(":", 1)[0]
        for item in link.get("evidence", ())
        if isinstance(item, dict) and isinstance(item.get("at"), str) and ":" in item["at"]
    }


def link_layouts(link: Mapping[str, Any]) -> set[str]:
    """The layouts that a stored link states: those of its evidence locations
    and those of its `layouts`."""
    layouts = link.get("layouts")
    extra: set[str] = (
        {layout for layout in layouts if isinstance(layout, str)}
        if isinstance(layouts, list)
        else set()
    )
    return evidence_layouts(link) | extra


def files(
    root: Path,
    overlay: Mapping[Any, str | None] | None = None,
) -> list[tuple[str, str, Path]]:
    """[(kind, name, repository path)] of every entity file, by kind and name.
    `overlay` maps repository paths to the text that replaces a file, or to
    None for a file that a change removes."""
    found: set[tuple[str, str, Path]] = set()
    for kind in vocab.KINDS:
        directory = root / TREE / kind
        if directory.is_dir():
            found.update(
                (kind, path.stem, path.relative_to(root)) for path in directory.glob("*.toml")
            )
    for raw_path, text in (overlay or {}).items():
        path = Path(raw_path)
        entry = (path.parent.name, path.stem, path)
        if text is None:
            found.discard(entry)
        elif (
            path.parent.parent == TREE
            and path.parent.name in vocab.KINDS
            and path.suffix == ".toml"
        ):
            found.add(entry)
    return sorted(found, key=lambda entry: (vocab.KINDS.index(entry[0]), entry[1]))


def load(
    root: Path,
    path: Path | str,
    overlay: Mapping[Path, str | None] | None = None,
) -> dict[str, Any]:
    rel = Path(path)
    if overlay is not None and rel in overlay:
        text = overlay[rel]
        if text is None:
            raise FileNotFoundError(f"{rel.as_posix()} leaves the store")
        return tomllib.loads(text)
    return tomllib.loads((root / rel).read_text(encoding="utf-8"))


def write(root: Path, changes: Mapping[Any, str | None]) -> None:
    """Publish supported source texts, or removals, with an exact-file journal.

    A caller's publication keeps the journal through subsequent graph sync.
    A standalone write completes its file phase before removing its journal.
    """
    from kb import publication  # noqa: PLC0415

    with publication.transaction(root, changes) as change:
        if change is not None:
            change.write(changes)


# Rendering -----------------------------------------------------------------


def render(kind: str, document: Mapping[str, Any]) -> str:
    """The canonical text of an entity file of a kind."""
    lines: list[str] = []
    _table(lines, (), document, _render_schema(kind), None)
    return "\n".join(lines) + "\n"


def render_batch(operations: list[dict[str, Any]]) -> str:
    """A primary writer batch without executing or promoting its operations."""
    lines: list[str] = []
    keys = Table((("step", Array(STEP)),))
    operation = Table((*_text("cmd", "ref"), ("keys", keys)))
    table = Table((("op", Array(operation)),))
    _table(lines, (), {"op": operations}, table, None)
    return "\n".join(lines) + "\n"


def _empty(value: object) -> bool:
    if type(value) in (str, list, dict, tuple):
        return not value
    if type(value) in (bool, int, float):
        return False
    return value is None or value in ("", [], {}, ())


def _infer(value: object) -> Any:  # noqa: ANN401
    """The spec of a value outside the schema."""
    if isinstance(value, dict):
        if value and all(isinstance(entry, dict) for entry in value.values()):
            return Named(Table())
        return Table()
    if isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value):
        return Array(Table())
    return PLAIN


def _is_table(spec: object) -> bool:
    return isinstance(spec, (Array, Named)) or (isinstance(spec, Table) and not spec.inline)


_NATIVE_IS_TABLE = _is_table


def _partition(
    order: list[str],
    specs: Mapping[str, Any],
) -> tuple[list[str], list[str]] | None:
    ns = globals()
    if (
        ns["_is_table"] is not _NATIVE_IS_TABLE
        or ns["Table"] is not _NATIVE_TABLE
        or ns["Array"] is not _NATIVE_ARRAY
        or ns["Named"] is not _NATIVE_NAMED
        or getattr(Table, "inline", None) is not _NATIVE_INLINE
        or getattr(Table, "__getattribute__", None) is not object.__getattribute__
    ):
        return None
    plain: list[str] = []
    nested: list[str] = []
    for key in order:
        spec = specs[key]
        kind = type(spec)
        if kind is Table:
            if type(spec.inline) is not bool:
                return None
            is_table = not spec.inline
        elif kind in (Array, Named):
            is_table = True
        elif kind is str or spec is None:
            is_table = False
        else:
            return None
        (nested if is_table else plain).append(key)
    return plain, nested


def _nested_table(
    lines: list[str],
    path: tuple[str, ...],
    key: str,
    spec: Any,  # noqa: ANN401
    value: Any,  # noqa: ANN401
) -> None:
    inner = (*path, key)
    if isinstance(spec, Array):
        for item in _sorted(value, spec.table.sort):
            _table(lines, inner, item, spec.table, f"[[{_dotted(inner)}]]")
    elif isinstance(spec, Named):
        for name in sorted(value):
            entry = value[name]
            if _empty(entry):
                continue
            _table(lines, (*inner, name), entry, spec.table, f"[{_dotted((*inner, name))}]")
    else:
        _table(lines, inner, value, spec, f"[{_dotted(inner)}]")


def _table(
    lines: list[str],
    path: tuple[str, ...],
    document: Mapping[str, Any],
    table: Table,
    header: str | None,
) -> None:
    present = {key: value for key, value in document.items() if not _empty(value)}
    program = _table_program(table, present)
    if program is None:
        order = table.order(present)
        specs = {key: table.spec(key) or _infer(present[key]) for key in order}
    else:
        order = [key for key, _ in program]
        specs = {key: spec or _infer(present[key]) for key, spec in program}
    partition = _partition(order, specs)
    if partition is None:
        plain = [key for key in order if not _is_table(specs[key])]
        nested = [key for key in order if _is_table(specs[key])]
    else:
        plain, nested = partition
    if header is not None and (plain or header.startswith("[[")):
        if lines:
            lines.append("")
        lines.append(header)
    for key in plain:
        lines.extend(_assignment(key, present[key], specs[key]))
    for key in nested:
        _nested_table(lines, path, key, specs[key], present[key])


_NATIVE_TABLE_RENDERER = _table


def _sorted(items: Iterable[Mapping[str, Any]], keys: tuple[str, ...]) -> list[Mapping[str, Any]]:
    if not keys:
        return list(items)

    def order(item: Mapping[str, Any]) -> tuple[tuple[int, str, Any], ...]:
        return tuple(
            (0, type(item[key]).__name__, item[key]) if key in item else (1, "", 0) for key in keys
        )

    return sorted(items, key=order)


def _dotted(parts: Iterable[str]) -> str:
    return ".".join(_key(part) for part in parts)


def _key(name: str) -> str:
    if type(name) is str and len(name) <= 128 and BARE_KEY is _NATIVE_BARE_KEY:
        return name if _bare_key(name) else f'"{escape(name)}"'
    return name if BARE_KEY.fullmatch(name) else f'"{escape(name)}"'


_NATIVE_BARE_KEY = BARE_KEY


@lru_cache(maxsize=512)
def _bare_key(name: str) -> bool:
    return _NATIVE_BARE_KEY.fullmatch(name) is not None


def escape(text: str) -> str:
    if type(text) is str and ESCAPABLE.search(text) is None:
        return text
    out: list[str] = []
    for char in text:
        if char in ESCAPES:
            out.append(ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return "".join(out)


def _assignment(key: str, value: object, spec: Any) -> list[str]:  # noqa: ANN401
    prefix = f"{_key(key)} = "
    if isinstance(value, str):
        return string_lines(value, prefix, "")
    if isinstance(value, list):
        return _array(prefix, value, spec)
    return [prefix + _scalar(value, spec)]


def _scalar(value: object, spec: Any) -> str:  # noqa: ANN401, PLR0911
    """One line for a value that is no string and no array of strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if spec == DID and value >= 0:
            return f"0x{value:04x}"
        if spec == HEX and value >= 0:
            return f"0x{value:x}"
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return f'"{escape(value)}"'
    if isinstance(value, dict):
        table = spec if isinstance(spec, Table) else Table()
        items = [
            f"{_key(key)} = {_scalar(value[key], table.spec(key))}"
            for key in table.order(value)
            if not _empty(value[key])
        ]
        return "{" + ", ".join(items) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_scalar(item, spec) for item in value) + "]"
    raise TypeError(f"no TOML form for {value!r}")


def _array(prefix: str, values: list[Any], spec: Any) -> list[str]:  # noqa: ANN401
    single = [
        None if isinstance(item, str) and len(item) > SHORT else _scalar(item, spec)
        for item in values
    ]
    if all(part is not None for part in single):
        rendered_parts = [part for part in single if part is not None]
        line = prefix + "[" + ", ".join(rendered_parts) + "]"
        if len(line) <= WIDTH:
            return [line]
    lines = [prefix + "["]
    for item, text in zip(values, single, strict=True):
        if isinstance(item, str):
            lines.extend(string_lines(item, INDENT, ","))
        else:
            lines.append(f"{INDENT}{text},")
    lines.append("]")
    return lines


def string_lines(text: str, prefix: str, suffix: str) -> list[str]:
    """A string as a basic string on one line when it has at most 72
    characters, and otherwise as a multiline basic string whose lines end in a
    space and a backslash, so that the value holds no newline."""
    escaped = escape(text)
    if len(text) <= SHORT:
        return [f'{prefix}"{escaped}"{suffix}']
    ns = globals()
    width = ns["WIDTH"]
    if (
        type(text) is str
        and type(escaped) is str
        and type(prefix) is str
        and type(suffix) is str
        and len(escaped) <= 1024
        and len(prefix) <= 64
        and len(suffix) <= 64
        and type(width) is int
        and 1 <= width <= 256
        and ns["_breaks"] is _NATIVE_BREAKS
        and ns["_wrap_lines"] is _NATIVE_WRAP_LINES
    ):
        return list(_string_program(escaped, prefix, suffix, width))
    return _wrap_lines(escaped, prefix, suffix, WIDTH)


@lru_cache(maxsize=2048)
def _string_program(escaped: str, prefix: str, suffix: str, width: int) -> tuple[str, ...]:
    return tuple(_wrap_lines(escaped, prefix, suffix, width))


def _wrap_lines(escaped: str, prefix: str, suffix: str, limit: int) -> list[str]:
    close = '"""' + suffix
    words = escaped.split(" ")
    lines: list[list[str]] = []
    current = [words[0]]
    current_width = len(words[0])
    for index in range(1, len(words)):
        word = words[index]
        width = current_width + 1 + len(word)
        if width + 2 > limit and _breaks(current[-1], word):
            lines.append(current)
            current = [word]
            current_width = len(word)
        else:
            current.append(word)
            current_width = width
    if len(" ".join(current)) + len(close) > limit:
        for cut in range(len(current) - 1, 0, -1):
            head, tail = current[:cut], current[cut:]
            if _breaks(head[-1], tail[0]) and len(" ".join(tail)) + len(close) <= limit:
                lines.append(head)
                current = tail
                break
    lines.append(current)
    body = [" ".join(line) + " \\" for line in lines[:-1]] + [" ".join(lines[-1]) + close]
    return [f'{prefix}"""', *body]


def _breaks(left: str, right: str) -> bool:
    """A line may end between two words that one space separates."""
    return bool(left) and bool(right)


_NATIVE_BREAKS, _NATIVE_WRAP_LINES = _breaks, _wrap_lines


# The canonical check --------------------------------------------------------


_DEFAULT_TOML_LOADS = tomllib.loads
_DEFAULT_RENDER = render
_CANONICAL_CACHE: dict[tuple[str, bytes], str | None] = {}
_CANONICAL_CACHE_MAX = 16384


def _canonical_error(kind: str, text: str) -> str | None:
    use_cache = (
        getattr(tomllib, "loads", None) is _DEFAULT_TOML_LOADS
        and globals().get("render") is _DEFAULT_RENDER
    )
    cache_key: tuple[str, bytes] | None = None
    if use_cache:
        cache_key = (kind, hashlib.sha256(text.encode("utf-8")).digest())
        if cache_key in _CANONICAL_CACHE:
            return _CANONICAL_CACHE[cache_key]
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        result: str | None = f"no TOML: {error}"
    else:
        result = (
            None
            if render(kind, document) == text
            else "differs from its canonical form; run `uv run kb fmt`"
        )
    if use_cache and cache_key is not None:
        if len(_CANONICAL_CACHE) >= _CANONICAL_CACHE_MAX:
            _CANONICAL_CACHE.clear()
        _CANONICAL_CACHE[cache_key] = result
    return result


def canonical(
    root: Path,
    overlay: Mapping[Any, str | None] | None = None,
) -> list[Issue]:
    """Issues of the files that differ from the canonical rendering of their
    parse, or that do not parse; `overlay` as in `files`."""
    issues: list[Issue] = []
    for kind, name, path in files(root, overlay):
        if overlay is not None and path in overlay:
            text = overlay[path]
            assert text is not None  # noqa: S101
        else:
            text = (root / path).read_text(encoding="utf-8")
        error = _canonical_error(kind, text)
        if error is not None:
            issues.append(Issue("canonical", path.as_posix(), f"{name}/{kind}", error))
    return issues


def fmt(root: Path, paths: Iterable[Path | str] | None = None) -> list[Path]:
    """Rewrite the files, or those of `paths`, in canonical form; returns the
    rewritten paths."""
    chosen = {Path(path) for path in paths} if paths is not None else None
    if chosen is not None and not chosen:
        chosen = None
    changes: dict[Path, str | None] = {}
    for kind, _, path in files(root):
        if chosen is not None and path not in chosen:
            continue
        text = (root / path).read_text(encoding="utf-8")
        rendered = render(kind, tomllib.loads(text))
        if rendered != text:
            changes[path] = rendered
    write(root, changes)
    return sorted(changes)
