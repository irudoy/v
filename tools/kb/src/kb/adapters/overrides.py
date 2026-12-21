"""The JK08A presentation layer of the editor definitions (tools/kb/SPEC.md,
section 7.8).

`tools/kb/projections.toml` registers the generated presentation registry.

- `[table.<address>]` and `[axis.<address>]` give `[editor]` of the `7mfk`
  `tbl` or `axis` symbol at the address, a key that the meaning lifts from
  its home symbol. `static_axis_operand` names the `ram` or `reg` meaning
  whose value the static axis labels.
- Each `[[masked_view]]` gives an entry of `[[editor.view]]` of the table at
  its `source`, with `units`, `expression`, and `to_byte` as `unit`, `scale`,
  and `to_raw`.
- `[channel.<address>]` gives `[channel]` of the `ram` or `reg` symbol at
  the address, with `units` as `unit`.
- An address without a symbol of its kind fails the `references` check, and a
  key outside the table of section 7.8 fails the `schema` check.
- `[presentation]` gives `default_emit` of the `definitions` feature, and each
  `[[switch]]` without its storage address an entry of its `switches`, under
  the slug that `SWITCH_NAMES` of `tools/mapkit/definition_projections.py`
  gives its name, with its position among the switches as `order`. The
  module is read with `ast`, not imported.
- The JK08A entry in `images` of the `definitions` target of `7mfk` takes the
  keys of a projection entry: `[rom.comment]` text as `note`, the storage
  address of each switch under `switch`, and `enabled` of `[map_switching]`
  and `[rolling_launch]` as `map_switching` and `rolling_launch`. A note is
  one paragraph. These keys replace those of the entity files, and the entry
  keeps the other keys of the files, as `basis`.

From stage 4 the file is a projection of the `[editor]` and `[channel]`
tables of the `7mfk` symbols and of `definitions` (`presentation`): the
sections of the feature and of the image, `[channel.<address>]` by address,
the switches by `order`, `[table.<address>]` by `order` of the editor and by
address with the masked views of each table after it, and `[axis.<address>]`
by address. `static_axis_operand` names the address of the `7mfk` symbol of
its meaning; a note, wrapped as the definition projections wrap theirs,
becomes the `text` of the ROM comment; and the file has no other comments
than its header.
"""

from __future__ import annotations

import ast
import textwrap
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo, store, vocab
from kb.model import SymbolKey
from kb.repo import KbError
from kb.values import hexed

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Builder, Entity, Model

OVERRIDES = Path("defs/JK08A.overrides.toml")
PROJECTIONS = Path("tools/mapkit/definition_projections.py")
ROM = "JK08A"
CANONICAL = "7mfk"
FEATURE = "definitions"
KINDS = {"table": "tbl", "axis": "axis"}
FEATURES = ("map_switching", "rolling_launch")
DOCUMENT_KEYS = frozenset(
    {*KINDS, *FEATURES, "presentation", "masked_view", "channel", "rom", "switch"}
)
PRESENTATION_KEYS = frozenset({"default_emit"})
FEATURE_KEYS = frozenset({"enabled"})
# Registry spellings of keys of section 7.8.
VIEW_NAMES = {"units": "unit", "expression": "scale", "to_byte": "to_raw"}
CHANNEL_NAMES = {"units": "unit"}
OPERAND = "static_axis_operand"
DATA_KINDS = ("ram", "reg")
SWITCH_KEYS = frozenset(
    {"name", "category", "address", "storage", "size", "endian", "description", "state"}
)
SWITCH_ADDRESS = "address"


def _as_dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items()}


def _as_dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [{str(k): v for k, v in item.items()} for item in value if isinstance(item, dict)]


def inputs(root: Path) -> list[str]:
    _ = root
    return [OVERRIDES.as_posix(), PROJECTIONS.as_posix()]


def switch_names(root: Path) -> dict[str, str]:
    """{name: slug} of the switches that a projection may relocate."""

    def extract(path: Path) -> dict[str, str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "SWITCH_NAMES"
            ):
                evaluated = ast.literal_eval(node.value)
                if isinstance(evaluated, dict):
                    return {str(name): str(slug) for slug, name in evaluated.items()}
                return {}
        for node in tree.body:
            if (
                isinstance(node, ast.ImportFrom)
                and node.module is not None
                and node.module != ""
                and any(alias.name == "SWITCH_NAMES" for alias in node.names)
            ):
                target = root / (node.module.replace(".", "/") + ".py")
                if target.is_file() and target != path:
                    return extract(target)
        return {}

    return extract(root / PROJECTIONS)


def declare(b: Builder, root: Path) -> None:
    declare_overrides(
        b,
        tomllib.loads((root / OVERRIDES).read_text(encoding="utf-8")),
        switch_names(root),
        OVERRIDES.as_posix(),
    )


def declare_overrides(
    b: Builder,
    document: Mapping[str, object],
    names: Mapping[str, str],
    src: str,
) -> None:
    """The keys of `definitions`; the tables of meanings wait in the stash
    for `relate`, when every symbol is declared."""
    for name in sorted(set(document) - DOCUMENT_KEYS):
        b.issue("schema", src, name, "unknown key")
    presentation = _as_dict(document.get("presentation"))
    for name in sorted(set(presentation) - PRESENTATION_KEYS):
        b.issue("schema", src, f"presentation.{name}", "unknown key")
    switches: dict[str, dict[str, object]] = {}
    addresses: dict[str, object] = {}
    for index, item in enumerate(_as_dict_list(document.get("switch"))):
        subject = f"switch.{item.get('name', index)}"
        raw_name = item.get("name")
        slug = names.get(raw_name) if isinstance(raw_name, str) else None
        if slug is None:
            b.issue("schema", src, subject, f"no slug of SWITCH_NAMES in {PROJECTIONS}")
            continue
        for name in sorted(set(item) - SWITCH_KEYS):
            b.issue("schema", src, subject, f"unknown key {name}")
        switches[slug] = {
            "order": index + 1,
            **{
                name: value
                for name, value in item.items()
                if name in SWITCH_KEYS and name != SWITCH_ADDRESS
            },
        }
        addresses[slug] = hexed(_number(item.get(SWITCH_ADDRESS)))
    b.entity(
        "feature",
        FEATURE,
        src,
        props={"default_emit": presentation.get("default_emit"), "switches": switches},
    )
    rom = _as_dict(document.get("rom"))
    for name in sorted(set(rom) - {"comment"}):
        b.issue("schema", src, f"rom.{name}", "unknown key")
    comment = _as_dict(rom.get("comment"))
    for name in sorted(set(comment) - {"text"}):
        b.issue("schema", src, f"rom.comment.{name}", "unknown key")
    comment_text = comment.get("text", "")
    entry: dict[str, object] = {
        "note": _paragraph(comment_text if isinstance(comment_text, str) else str(comment_text)),
        "switch": addresses,
    }
    for feature in FEATURES:
        table = _as_dict(document.get(feature))
        for name in sorted(set(table) - FEATURE_KEYS):
            b.issue("schema", src, f"{feature}.{name}", "unknown key")
        entry[feature] = table.get("enabled")
    target = b.target(FEATURE, CANONICAL, src, status="supported")
    images = target.props.setdefault("images", {})
    images[ROM] = {
        **images.get(ROM, {}),
        **{name: value for name, value in entry.items() if value not in (None, "", [], {})},
    }
    b.stash[__name__] = (src, document)


def _number(value: object) -> object:
    return int(value, 16) if isinstance(value, str) else value


def _paragraph(text: str) -> str:
    return " ".join(text.split())


def _relate_editors(
    b: Builder,
    src: str,
    document: Mapping[str, object],
) -> dict[SymbolKey, dict[str, object]]:
    editors: dict[SymbolKey, dict[str, object]] = {}
    for section, kind in KINDS.items():
        for text, raw_item in _as_dict(document.get(section)).items():
            item = _as_dict(raw_item)
            subject = f"{section}.{text}"
            key = _symbol(b, src, subject, text, (kind,))
            if key is None:
                continue
            editor: dict[str, object] = {}
            for name, value in item.items():
                if name not in vocab.EDITOR_KEYS:
                    b.issue("schema", src, subject, f"unknown key {name}")
                    continue
                editor[name] = value
            if OPERAND in editor:
                editor[OPERAND] = _operand(b, src, subject, str(editor[OPERAND]))
            editors[key] = {name: value for name, value in editor.items() if value is not None}
    return editors


def _relate_masked_views(
    b: Builder,
    src: str,
    document: Mapping[str, object],
    editors: dict[SymbolKey, dict[str, object]],
) -> None:
    for index, item in enumerate(_as_dict_list(document.get("masked_view"))):
        subject = f"masked_view.{item.get('name', index)}"
        source_text = item.get("source", "")
        key = _symbol(
            b, src, subject, source_text if isinstance(source_text, str) else "", ("tbl", "const")
        )
        if key is None:
            continue
        view: dict[str, object] = {}
        for raw_name, value in item.items():
            name = VIEW_NAMES.get(raw_name, raw_name)
            if name == "source":
                continue
            if name not in vocab.VIEW_KEYS:
                b.issue("schema", src, subject, f"unknown key {name}")
                continue
            view[name] = value
        existing = editors.setdefault(key, {}).setdefault("view", [])
        if isinstance(existing, list):
            existing.append(view)


def _relate_channels(b: Builder, src: str, document: Mapping[str, object]) -> None:
    for text, raw_item in _as_dict(document.get("channel")).items():
        item = _as_dict(raw_item)
        subject = f"channel.{text}"
        key = _symbol(b, src, subject, text, DATA_KINDS)
        if key is None:
            continue
        channel: dict[str, object] = {}
        for raw_name, value in item.items():
            name = CHANNEL_NAMES.get(raw_name, raw_name)
            if name not in vocab.CHANNEL_KEYS:
                b.issue("schema", src, subject, f"unknown key {name}")
                continue
            channel[name] = value
        b.keys(key, {"channel": channel}, src)


def relate(b: Builder, root: Path) -> None:
    _ = root
    src, document = b.stash.get(__name__, (OVERRIDES.as_posix(), {}))
    editors = _relate_editors(b, src, document)
    _relate_masked_views(b, src, document, editors)
    for key, editor in editors.items():
        b.keys(key, {"editor": editor}, src)
    _relate_channels(b, src, document)


def _symbol(
    b: Builder,
    src: str,
    subject: str,
    text: str,
    kinds: Sequence[str],
) -> SymbolKey | None:
    """The declared `7mfk` symbol of one of `kinds` at an address."""
    try:
        address = int(text, 16)
    except ValueError:
        b.issue("schema", src, subject, f"address {text!r}")
        return None
    present = {key.kind for key in b.at(CANONICAL, address)}
    kind = next((kind for kind in kinds if kind in present), None)
    if kind is None:
        b.issue(
            "references",
            src,
            subject,
            f"no {' or '.join(kinds)} symbol of {CANONICAL} at {address:08x}",
        )
        return None
    return b.symbol(CANONICAL, kind, address, src)


def _operand(b: Builder, src: str, subject: str, text: str) -> SymbolKey | None:
    key = b.resolve(CANONICAL, int(text, 16), DATA_KINDS, src)
    if key is None:
        b.issue(
            "references",
            src,
            subject,
            f"{OPERAND} {text} is no RAM or register address of {CANONICAL}",
        )
        return None
    return key


# Projection ----------------------------------------------------------------

HEADER = """\
# JK08A definition presentation layer: names, categories, ordering, editor steps,
# and the ROM comment block. Facts such as address, shape, element, axes,
# scaling, and confidence do not belong here. The graph carries them, and sources
# diverge precisely when one fact is declared twice.
#
# Read by tools/mapkit/definition_model.py for defs/rom-defs/. The merge
# key is the graph map or axis address: eight lowercase hexadecimal digits.
"""
# The file spellings of the keys of section 7.8.
VIEW_SPELLINGS = {name: spelling for spelling, name in VIEW_NAMES.items()}
CHANNEL_SPELLINGS = {name: spelling for spelling, name in CHANNEL_NAMES.items()}
# The keys of each table of the file: those of section 7.8 in its order, and
# the others in the order of the editor definitions.
TABLE_ORDER = vocab.EDITOR_KEYS
VIEW_ORDER = ("source", *(VIEW_SPELLINGS.get(name, name) for name in vocab.VIEW_KEYS))
CHANNEL_ORDER = tuple(CHANNEL_SPELLINGS.get(name, name) for name in vocab.CHANNEL_KEYS)
SWITCH_ORDER = ("name", "category", "address", "storage", "size", "endian", "description", "state")
STATE_ORDER = ("name", "data")
# An array whose line would be wider holds eight items on each line.
WIDTH = 80
ROW = 8
# The width of the lines of a note, that of the definition projections.
NOTE_WIDTH = 79
# The place of a table without an editor order.
LAST = 1 << 20


def _collect_symbol_tables(
    model: Model,
) -> tuple[
    dict[str, dict[str, object]],
    list[tuple[int, int, dict[str, object], list[dict[str, object]]]],
    dict[str, dict[str, object]],
]:
    channels: dict[str, dict[str, object]] = {}
    tables: list[tuple[int, int, dict[str, object], list[dict[str, object]]]] = []
    axes: dict[str, dict[str, object]] = {}
    for key, symbol in sorted(model.symbols.items()):
        if key.layout != CANONICAL:
            continue
        channel = symbol.value("channel") if key.kind in DATA_KINDS else None
        if isinstance(channel, dict) and channel:
            channels[f"{key.address:08x}"] = {
                CHANNEL_SPELLINGS.get(str(name), str(name)): value
                for name, value in channel.items()
            }
        editor = symbol.value("editor")
        if not isinstance(editor, dict) or not editor:
            continue
        if key.kind not in KINDS.values():
            raise KbError(f"{key.key}: the file holds no editor of a {key.kind}", code=3)
        entry: dict[str, object] = {
            str(name): _address(model, key, value) if name == OPERAND else value
            for name, value in editor.items()
            if name != "view"
        }
        if key.kind == "axis":
            axes[f"{key.address:08x}"] = entry
        else:
            raw_order = entry.get("order", LAST)
            order_val = raw_order if isinstance(raw_order, int) else LAST
            views = _as_dict_list(editor.get("view"))
            tables.append((order_val, key.address, entry, views))
    return channels, tables, axes


def presentation_document(model: Model) -> dict[str, object]:
    """The document of the file from the `definitions` feature, its `7mfk`
    target, and the `[editor]` and `[channel]` tables of the `7mfk`
    symbols."""
    feature = model.entities.get(("feature", FEATURE))
    target = model.targets.get((FEATURE, CANONICAL))
    image = (target.props.get("images") or {}).get(ROM) if target is not None else None
    if feature is None or not isinstance(image, dict):
        raise KbError(
            f"the model holds no {FEATURE} feature with the {ROM} image of its {CANONICAL} target",
            code=3,
        )
    image_map: dict[str, object] = {str(k): v for k, v in image.items()}
    document: dict[str, object] = {
        "presentation": {"default_emit": feature.props.get("default_emit")}
    }
    for name in FEATURES:
        if name in image_map:
            document[name] = {"enabled": image_map[name]}
    channels, tables, axes = _collect_symbol_tables(model)
    document["channel"] = channels
    note = image_map.get("note")
    if isinstance(note, str) and note:
        document["rom"] = {"comment": {"text": _wrapped(note)}}
    document["switch"] = _switches(feature, image_map)
    table_map: dict[str, dict[str, object]] = {}
    masked_views: list[dict[str, object]] = []
    for _, address, entry, views in sorted(tables, key=lambda item: item[:2]):
        table_map[f"{address:08x}"] = entry
        masked_views += [
            {
                "source": f"{address:08x}",
                **{VIEW_SPELLINGS.get(name, name): value for name, value in view.items()},
            }
            for view in views
        ]
    document["table"] = table_map
    document["masked_view"] = masked_views
    document["axis"] = axes
    return document


def _address(model: Model, key: SymbolKey, operand: object) -> str:
    """The address of the `7mfk` symbol of the meaning of an operand."""
    meaning = model.meaning_of(operand) if isinstance(operand, SymbolKey) else None
    symbol = meaning.symbols.get(CANONICAL) if meaning is not None else None
    if symbol is None:
        raise KbError(
            f"{key.key}: {OPERAND} {operand} names no meaning with a {CANONICAL} symbol", code=3
        )
    return f"{symbol.address:08x}"


def _wrapped(note: str) -> str:
    return textwrap.fill(note, NOTE_WIDTH, break_long_words=False, break_on_hyphens=False) + "\n"


def _switches(feature: Entity, image: Mapping[str, object]) -> list[dict[str, object]]:
    """The switches by `order`, each with the storage address of the image."""
    switches = _as_dict(feature.props.get("switches"))
    addresses = _as_dict(image.get("switch"))
    found: list[dict[str, object]] = []
    ordered_slugs = sorted(
        switches,
        key=lambda slug: (
            int(order_val)
            if isinstance((order_val := _as_dict(switches[slug]).get("order", LAST)), int)
            else LAST,
            slug,
        ),
    )
    for slug in ordered_slugs:
        if slug not in addresses:
            raise KbError(f"the {ROM} image names no address of the switch {slug}", code=3)
        switch_map = _as_dict(switches[slug])
        entry: dict[str, object] = {
            name: value for name, value in switch_map.items() if name != "order"
        }
        entry[SWITCH_ADDRESS] = f"0x{int(str(addresses[slug]), 16):05X}"
        found.append(entry)
    return found


def _scalar(value: object, subject: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return format(Decimal(repr(value)), "f")
    if isinstance(value, str):
        return f'"{store.escape(value)}"'
    raise KbError(f"{subject}: no presentation form of {value!r}", code=3)


def _inline(item: Mapping[str, object], subject: str) -> str:
    unknown = sorted(set(item) - set(STATE_ORDER))
    if unknown:
        raise KbError(f"{subject}: no presentation form of {unknown}", code=3)
    return (
        "{ "
        + ", ".join(f"{key} = {_scalar(item[key], subject)}" for key in STATE_ORDER if key in item)
        + " }"
    )


def _lines(key: str, value: object, subject: str) -> list[str]:
    """The lines of one key: a string with newlines as a multiline string, an
    array of tables with one inline table on each line, and an array of
    values on one line or with eight values on each line."""
    if isinstance(value, str) and "\n" in value:
        body = value.replace("\\", "\\\\").replace('"""', '""\\"')
        return [f'{key} = """\n{body}"""']
    if isinstance(value, list):
        if value and all(isinstance(item, dict) for item in value):
            return (
                [f"{key} = ["]
                + [
                    f"  {_inline({str(k): v for k, v in item.items()}, subject)},"
                    for item in value
                    if isinstance(item, dict)
                ]
                + ["]"]
            )
        items = [_scalar(item, subject) for item in value]
        line = f"{key} = [{', '.join(items)}]"
        if len(line) <= WIDTH:
            return [line]
        return (
            [f"{key} = ["]
            + [
                "  " + ", ".join(items[start : start + ROW]) + ","
                for start in range(0, len(items), ROW)
            ]
            + ["]"]
        )
    return [f"{key} = {_scalar(value, subject)}"]


def _block(header: str, item: Mapping[str, object], order: Sequence[str], subject: str) -> str:
    """The lines of one table of the file with the keys of `order`."""
    unknown = sorted(set(item) - set(order))
    if unknown:
        raise KbError(f"{subject}: no presentation form of {unknown}", code=3)
    return "\n".join(
        [header]
        + [line for key in order if key in item for line in _lines(key, item[key], subject)]
    )


def render_presentation(document: Mapping[str, object]) -> str:
    """The text of `defs/JK08A.overrides.toml` from its document."""
    blocks = [
        HEADER
        + "\n"
        + _block(
            "[presentation]",
            _as_dict(document.get("presentation")),
            tuple(PRESENTATION_KEYS),
            "presentation",
        )
    ]
    blocks += [
        _block(f"[{name}]", _as_dict(document[name]), tuple(FEATURE_KEYS), name)
        for name in FEATURES
        if name in document
    ]
    blocks += [
        _block(f"[channel.{address}]", _as_dict(item), CHANNEL_ORDER, f"channel.{address}")
        for address, item in _as_dict(document.get("channel")).items()
    ]
    rom = _as_dict(document.get("rom"))
    comment = rom.pop("comment", None)
    if comment is not None:
        blocks.append(_block("[rom.comment]", _as_dict(comment), ("text",), "rom.comment"))
    blocks += [
        _block("[[switch]]", item, SWITCH_ORDER, f"switch.{item.get('name')}")
        for item in _as_dict_list(document.get("switch"))
    ]
    views: dict[str, list[dict[str, object]]] = {}
    for item in _as_dict_list(document.get("masked_view")):
        views.setdefault(str(item.get("source", "")), []).append(item)
    for address, item in _as_dict(document.get("table")).items():
        blocks.append(_block(f"[table.{address}]", _as_dict(item), TABLE_ORDER, f"table.{address}"))
        blocks += [
            _block("[[masked_view]]", view, VIEW_ORDER, f"masked_view.{view.get('name')}")
            for view in views.pop(address, ())
        ]
    if views:
        raise KbError(f"masked views of no table: {', '.join(sorted(views))}", code=3)
    blocks += [
        _block(f"[axis.{address}]", _as_dict(item), TABLE_ORDER, f"axis.{address}")
        for address, item in _as_dict(document.get("axis")).items()
    ]
    return "\n\n".join(blocks) + "\n"


def dropped(
    text: str,
    rendered: str,
) -> tuple[list[tuple[int, str]], list[tuple[str, object, object]]]:
    """([(line, comment)] of the comments of `text` that `rendered` lacks,
    [(key, text before, text after)] of the notes that `rendered` wraps
    anew); a rendering that parses to another document than `text` beyond
    the wrapping of its notes refuses."""
    held, found = tomllib.loads(text), tomllib.loads(rendered)
    wrapped = [
        (key, before, after) for key, before, after in _notes(held, found) if before != after
    ]
    path = _differs(_plain(held), _plain(found), ())
    if path is not None:
        raise KbError(
            f"the projection of {OVERRIDES.as_posix()} differs from the file at "
            f"{'.'.join(map(str, path)) or 'its top'}",
            code=3,
        )
    kept = [line for line in rendered.splitlines() if line.startswith("#")]
    comments: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.startswith("#"):
            continue
        if line in kept:
            kept.remove(line)
        else:
            comments.append((number, line))
    return comments, wrapped


def _notes(
    held: Mapping[str, object],
    found: Mapping[str, object],
) -> list[tuple[str, object, object]]:
    """[(key, text of `held`, text of `found`)] of the notes of two documents."""
    return [
        (
            "rom.comment.text",
            _as_dict(_as_dict(held.get("rom")).get("comment")).get("text"),
            _as_dict(_as_dict(found.get("rom")).get("comment")).get("text"),
        )
    ]


def _plain(document: Mapping[str, object]) -> dict[str, object]:
    """A document with each note as one paragraph."""
    found: dict[str, object] = dict(document)
    rom = _as_dict(found.get("rom"))
    comment = _as_dict(rom.get("comment"))
    text = comment.get("text")
    if isinstance(text, str):
        found["rom"] = {**rom, "comment": {**comment, "text": _paragraph(text)}}
    return found


def _differs(
    held: object,
    found: object,
    path: tuple[object, ...],
) -> tuple[object, ...] | None:
    """The key path of the first value that differs, or None."""
    if isinstance(held, dict) and isinstance(found, dict):
        for key in [*held, *(key for key in found if key not in held)]:
            if key not in held or key not in found:
                return (*path, key)
            inner = _differs(held[key], found[key], (*path, key))
            if inner is not None:
                return inner
        return None
    if isinstance(held, list) and isinstance(found, list) and len(held) == len(found):
        for index, (left, right) in enumerate(zip(held, found, strict=True)):
            inner = _differs(left, right, (*path, index))
            if inner is not None:
                return inner
        return None
    return None if held == found and type(held) is type(found) else path


def presentation(root: Path = repo.ROOT) -> str:
    """The text of `defs/JK08A.overrides.toml` from the model."""
    from kb import compile as kb_compile  # noqa: PLC0415

    return render_presentation(presentation_document(kb_compile.cached(root)))
