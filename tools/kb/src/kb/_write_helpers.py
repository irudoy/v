"""Constants, parsing, link/source joining, and ledger selection helpers for `kb.write`."""

from __future__ import annotations

import contextlib
import copy
import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import checks, match, repo, store, tokens, vocab
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from kb.model import Meaning, Model, Symbol

# The keys of each operation of a batch besides `cmd`, and those it requires.
COMMANDS: dict[str, tuple[str, ...]] = {
    "new": ("kind", "symbol", "slug", "name", "evidence", "level", "note"),
    "set": ("ref", "layout", "keys", "unset"),
    "bind": ("meaning", "symbol", "evidence", "from", "level", "note"),
    "absent": ("meaning", "layout", "evidence", "note"),
    "unresolved": ("meaning", "layout", "from", "method", "target", "count", "candidate", "note"),
    "link": ("meaning", "type", "to", "keys", "evidence"),
    "unlink": ("meaning", "type", "to", "keys"),
    "set-link": ("meaning", "type", "to", "selector", "keys", "unset"),
    "select": ("meaning", "registry", "order", "dependency"),
    "merge": ("meaning", "other", "evidence", "from"),
    "rename": ("meaning", "name"),
    "move": ("symbol", "to", "evidence", "from", "level", "note"),
    "retire": ("ref", "withdraw_ledger"),
    "rebase-reviews": ("layout", "from_l0", "reasons_reviewed"),
    "resolve-step": ("chain", "order", "note", "step_sha256"),
}
REQUIRED: dict[str, tuple[str, ...]] = {
    "new": ("kind",),
    "set": ("ref",),
    "bind": ("meaning", "symbol"),
    "absent": ("meaning", "layout", "evidence"),
    "unresolved": ("meaning", "layout"),
    "link": ("meaning", "type", "to"),
    "unlink": ("meaning", "type", "to"),
    "set-link": ("meaning", "type", "to"),
    "select": ("meaning", "registry", "order", "dependency"),
    "merge": ("meaning", "other"),
    "rename": ("meaning", "name"),
    "move": ("symbol", "to"),
    "retire": ("ref",),
    "rebase-reviews": ("layout", "from_l0"),
    "resolve-step": ("chain", "order", "note"),
}
SEARCH = ("method", "target", "count")
# The interpolation registries of the last batch that `registries` planned.
REGISTRIES = repo.STATE / "cache" / "registries.json"
# The keys of a link besides its type, target, and evidence, and those that
# choose among the links of one type and target.
LINK_KEYS: dict[str, Any] = {
    name: spec for name, spec in store.LINK.keys if name not in ("type", "to", "evidence")
}
LINK_CHOICE = ("slot", "offset")
LINK_VOCABULARY: dict[str, tuple[str, ...] | frozenset[str]] = {
    "relies": vocab.RELIES,
    "reverse_relies": vocab.RELIES,
    "supports": vocab.SUPPORTS,
    "reverse_supports": vocab.SUPPORTS,
}
# The keys of a link that hold arrays, and those whose values join those of the
# held link; the other keys agree with it.
LINK_LISTS = ("via", "layouts")
LINK_JOINED = (*LINK_LISTS, "supports", "reverse_supports")
# The keys that commands other than `set` write: the former names, symbols,
# statuses, links, and analogs of a meaning, and the place and the names of a
# symbol entry.
MEANING_OWNED = ("retired", "former", *(name for name, _ in store.ARRAYS))
# The keys of every feature target (tools/kb/SPEC.md, section 7.9); a target
# also takes the keys that a target of its feature states.
TARGET_KEYS = ("layout", "status", "note", "basis", "requires", "unsupported")
FEATURE_TARGET_KEYS: dict[str, tuple[str, ...]] = {
    "map_switching": ("cruise_free", "eeprom_persistence"),
    "can_telemetry": ("image_mailboxes",),
}
ENTRY_OWNED = ("layout", "address", "name", "former")
SYMBOL_KEYS: dict[str, Any] = {
    name: spec for name, spec in store.SYMBOL.keys if name not in ENTRY_OWNED
}
# The keys of a meaning file that a merge joins by their own rules; the other
# keys move into a file that lacks them.
JOINED = ("symbol", "status", "link", "analog", "former", "home", "source")
# A specification anchor that names a function by its address.
FUNCTION_ANCHOR = re.compile(r"FUN_(?P<address>[0-9A-Fa-f]{8})")
# The prose keys of a meaning, whose bare addresses refer to its home.
PROSE = ("title", "summary", "note")
# The keys of a symbol entry that a merge of two entries of one symbol joins.
ENTRY = ("layout", "address", "name", "former", "evidence")
# A reference in a string of an entity file: the whole string, or a `[[...]]`
# citation of prose.
REFERENCE = re.compile(
    r"(?P<name>[a-z][a-z0-9_-]*)(?P<rest>/(?P<kind>[a-z]+)"
    r"(?:/[0-9a-z]+(?:-[0-9a-f]{8})?)?)?"
)
CITATION = re.compile(r"\[\[(?P<ref>[^\[\]]+)\]\]")


def parse_evidence(text: str) -> dict[str, Any]:
    """An evidence item from a TOML inline table, with or without its braces."""
    body = text.strip()
    if not body.startswith("{"):
        body = "{" + body + "}"
    try:
        item = tomllib.loads(f"item = {body}")["item"]
    except tomllib.TOMLDecodeError as error:
        raise KbError(f"evidence {text!r} is no TOML inline table: {error}", code=2) from None
    return dict(item) if isinstance(item, dict) else item


def parse_assignments(texts: Iterable[str]) -> tuple[dict[str, Any], list[str]]:
    """(keys, unset) of `<key>=<value>` arguments: a value is a TOML value or
    else a string, an empty value unsets its key, and a dotted key names a key
    of a table."""
    keys: dict[str, Any] = {}
    unset: list[str] = []
    for text in texts:
        name, sign, raw_value = text.partition("=")
        parts = name.strip().split(".")
        if not sign or not all(store.BARE_KEY.fullmatch(part) for part in parts):
            raise KbError(f"{text!r} is not <key>=<value> with a bare or dotted key", code=2)
        if not raw_value:
            unset.append(".".join(parts))
            continue
        value: Any = raw_value
        with contextlib.suppress(tomllib.TOMLDecodeError):
            value = tomllib.loads(f"value = {raw_value}")["value"]
        table: Any = keys
        for part in parts[:-1]:
            table = table.setdefault(part, {})
            if not isinstance(table, dict):
                raise KbError(
                    f"{text!r} names a key of {part}, which another argument sets", code=2
                )
        if parts[-1] in table:
            raise KbError(f"{text!r} sets {'.'.join(parts)} again", code=2)
        table[parts[-1]] = value
    return keys, unset


def read_batch(path: Path) -> list[dict[str, Any]]:
    """The operations of a batch file: an array of `[[op]]` tables."""
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise KbError(f"no batch {path}: {error.strerror}", code=2) from None
    except tomllib.TOMLDecodeError as error:
        raise KbError(f"{path} is no TOML: {error}", code=2) from None
    ops = document.get("op")
    unknown = sorted(set(document) - {"op"})
    if not isinstance(ops, list) or not ops or unknown:
        raise KbError(f"{path}: a batch holds only [[op]] tables", code=2)
    return ops


def evidence_item(item: object) -> dict[str, Any]:
    """A copy of a stated evidence item; exit code 2 when it lacks a key of its
    kind or has a key outside section 7.6."""
    if not isinstance(item, dict):
        raise KbError("an evidence item is a table", code=2)
    unknown = sorted(set(item) - set(vocab.EVIDENCE_KEYS))
    if unknown:
        raise KbError(
            f"evidence takes no {', '.join(unknown)}; its keys are "
            f"{', '.join(vocab.EVIDENCE_KEYS)}",
            code=2,
        )
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in vocab.EVIDENCE_KINDS:
        raise KbError(
            f"evidence kind {kind!r}; the kinds are {', '.join(vocab.EVIDENCE_KINDS)}", code=2
        )
    required, _ = vocab.EVIDENCE_KINDS[kind]
    lacking = [key for key in required if item.get(key) in (None, "")]
    if lacking:
        raise KbError(f"{kind} evidence needs {', '.join(lacking)}", code=2)
    if item.get("supports", "identity") not in vocab.SUPPORTS:
        raise KbError(
            f"supports {item['supports']!r}; the values are {', '.join(vocab.SUPPORTS)}", code=2
        )
    return dict(item)


def summary(item: Mapping[str, Any]) -> str:
    """One line of an evidence item: its kind and keys, without prose."""
    parts = [str(item["kind"])]
    parts += [
        f"{key} {item[key]}"
        for key in vocab.EVIDENCE_KEYS
        if key not in ("kind", "supports", "note") and item.get(key) not in (None, "")
    ]
    return " ".join(parts)


def renamed(
    value: Any,  # noqa: ANN401
    others: set[str] | frozenset[str],
    kind: str,
    target: str,
    key: str | None = None,
) -> tuple[Any, int]:
    """(value, count): a value of an entity file with each reference to a name
    of `others` of `kind` naming `target` instead, and the count of the
    references it rewrites. A reference is a whole string `<name>/<kind>`
    with an optional layout and address, or a `[[...]]` citation of prose,
    where a bare generated name counts too; `former` records names and stays."""
    if key in ("former", "research"):
        return value, 0
    if isinstance(value, dict):
        found_dict: dict[str, Any] = {}
        count = 0
        for name, item in value.items():
            found_dict[name], added = renamed(item, others, kind, target, name)
            count += added
        return found_dict, count
    if isinstance(value, list):
        found_list: list[Any] = []
        count = 0
        for item in value:
            rewritten_item, added = renamed(item, others, kind, target, key)
            found_list.append(rewritten_item)
            count += added
        return found_list, count
    if not isinstance(value, str):
        return value, 0
    whole = REFERENCE.fullmatch(value)
    if whole and whole.group("name") in others and whole.group("kind") == kind:
        return target + str(whole.group("rest")), 1
    count = 0

    def cite(found: re.Match[str]) -> str:
        nonlocal count
        inner = REFERENCE.fullmatch(found.group("ref").strip())
        if (
            inner
            and inner.group("name") in others
            and (
                inner.group("kind") == kind
                or (
                    inner.group("kind") is None
                    and vocab.GENERATED_NAME.fullmatch(inner.group("name"))
                )
            )
        ):
            count += 1
            return f"[[{target}{inner.group('rest') or ''}]]"
        return str(found.group(0))

    return CITATION.sub(cite, value), count


def _referenced_names(value: Any, found: set[str], key: str | None = None) -> None:  # noqa: ANN401
    """Add every entity name that `renamed` or `relocated` can rewrite in
    `value` to `found`."""
    if key in ("former", "research"):
        return
    if isinstance(value, dict):
        for name, item in value.items():
            _referenced_names(item, found, name)
        return
    if isinstance(value, list):
        for item in value:
            _referenced_names(item, found, key)
        return
    if not isinstance(value, str):
        return
    whole = REFERENCE.fullmatch(value)
    if whole:
        found.add(str(whole.group("name")))
    for citation in CITATION.finditer(value):
        inner = REFERENCE.fullmatch(citation.group("ref").strip())
        if inner:
            found.add(str(inner.group("name")))


def relocated(
    value: Any,  # noqa: ANN401
    moves: Mapping[str, str],
    key: str | None = None,
) -> tuple[Any, int]:
    """(value, count): a value of an entity file with each reference of
    `moves` {old: new}, a whole string or a `[[...]]` citation, naming its new
    reference, and the count of the references it rewrites; `former` records
    references and stays."""
    if key in ("former", "research"):
        return value, 0
    if isinstance(value, dict):
        found_dict: dict[str, Any] = {}
        count = 0
        for name, item in value.items():
            found_dict[name], added = relocated(item, moves, name)
            count += added
        return found_dict, count
    if isinstance(value, list):
        found_list: list[Any] = []
        count = 0
        for item in value:
            rewritten_item, added = relocated(item, moves, key)
            found_list.append(rewritten_item)
            count += added
        return found_list, count
    if not isinstance(value, str):
        return value, 0
    if value in moves:
        return moves[value], 1
    count = 0

    def cite(found: re.Match[str]) -> str:
        nonlocal count
        new = moves.get(found.group("ref").strip())
        if new is None:
            return str(found.group(0))
        count += 1
        return f"[[{new}]]"

    return CITATION.sub(cite, value), count


def checked(spec: Any, name: str, value: Any) -> Any:  # noqa: ANN401, C901
    """A value of the key `name` by the spec of its schema: an array of tables
    holds tables of its schema, a table takes the keys of its schema and an
    evidence item those of section 7.6, a hexadecimal or DID key takes an
    integer, and a level key a level; exit code 2 otherwise."""
    if isinstance(spec, store.Array):
        if not isinstance(value, list):
            raise KbError(f"{name} is an array of tables", code=2)
        return [checked(spec.table, name, item) for item in value]
    if isinstance(spec, store.Table):
        if not isinstance(value, dict):
            raise KbError(f"{name} is a table", code=2)
        if spec is store.EVIDENCE:
            return evidence_item(value)
        known = [key for key, _ in spec.keys]
        unknown = sorted(set(value) - set(known))
        if unknown:
            raise KbError(
                f"{name} takes no {', '.join(unknown)}; its keys are {', '.join(known)}", code=2
            )
        return {key: checked(spec.spec(key), f"{name}.{key}", item) for key, item in value.items()}
    if spec == store.TEXT and not isinstance(value, str):
        raise KbError(f"{name} is a string", code=2)
    if spec == store.INTEGER and (isinstance(value, bool) or not isinstance(value, int)):
        raise KbError(f"{name} is an integer", code=2)
    if spec == store.BOOLEAN and not isinstance(value, bool):
        raise KbError(f"{name} is a boolean", code=2)
    if spec == store.STRINGS and (
        not isinstance(value, list) or any(not isinstance(item, str) for item in value)
    ):
        raise KbError(f"{name} is an array of strings", code=2)
    if spec in (store.HEX, store.DID) and (isinstance(value, bool) or not isinstance(value, int)):
        raise KbError(f"{name} is an integer", code=2)
    if name.rpartition(".")[2] in checks.LEVEL_KEYS and value not in vocab.LEVELS:
        raise KbError(f"{name} {value!r}; the levels are {', '.join(vocab.LEVELS)}", code=2)
    return value


def _merged(held: Any, value: Any) -> Any:  # noqa: ANN401
    """`value` over `held`: two tables join key by key, and another value
    replaces the held one."""
    if isinstance(held, dict) and isinstance(value, dict):
        return {**held, **{key: _merged(held.get(key), item) for key, item in value.items()}}
    return value


def _bare(keys: Mapping[str, Any], subject: str, prefix: str = "") -> None:
    """Refuse a key at any depth of `keys` that is no bare key; a quoted key
    of dotted bare parts names the nested key that it spells."""
    for name, value in keys.items():
        if not store.BARE_KEY.fullmatch(name):
            parts = name.split(".")
            nested = (
                f", and the nested key {prefix}{name} names a key of a table"
                if len(parts) > 1 and all(store.BARE_KEY.fullmatch(part) for part in parts)
                else ""
            )
            raise KbError(f'set writes no "{name}" of {subject}; a key is bare{nested}', code=2)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                _bare(item, subject, f"{prefix}{name}.")


def _paths(keys: Mapping[str, Any], prefix: str = "") -> list[str]:
    """The dotted paths of the values that a table of keys writes."""
    found: list[str] = []
    for name, value in keys.items():
        path = f"{prefix}{name}"
        found += _paths(value, f"{path}.") if isinstance(value, dict) and value else [path]
    return found


def _unset(table: dict[str, Any], path: str, subject: str) -> None:
    """Remove the key of a dotted path from a table, and the tables that the
    removal empties; exit code 3 when the table lacks the key."""
    parts = path.split(".")
    tables = [table]
    for part in parts[:-1]:
        held = tables[-1].get(part)
        if not isinstance(held, dict):
            raise KbError(f"{subject} has no {path}", code=3)
        tables.append(held)
    if parts[-1] not in tables[-1]:
        raise KbError(f"{subject} has no {path}", code=3)
    del tables[-1][parts[-1]]
    for part, parent, held in zip(
        reversed(parts[:-1]), reversed(tables[:-1]), reversed(tables[1:]), strict=True
    ):
        if held:
            break
        del parent[part]


def _union(items: Iterable[Any], added: Iterable[Any]) -> list[Any]:
    base = list(items)
    return [*base, *(item for item in added if item not in base)]


def _listed(value: Any) -> list[Any]:  # noqa: ANN401
    return value if isinstance(value, list) else [value]


def _retains(
    link: Mapping[str, Any],
    stated: Mapping[str, Any],
    unset: Iterable[str],
) -> bool:
    """Whether a link of a result holds the entry that an operation stated:
    each scalar key agrees, each list keeps its items, and an unset key stays
    absent. A later join of the link may add list items."""
    if any(key in link for key in unset):
        return False
    for key, value in stated.items():
        if key not in link:
            return False
        if isinstance(value, list):
            held = _listed(link[key])
            if any(item not in held for item in value):
                return False
        elif link[key] != value:
            return False
    return True


def _contained(items: Iterable[Any], within: Iterable[Any]) -> bool:
    """Whether `within` holds every item of `items`, counted with repeats."""
    remaining = list(within)
    for item in items:
        if item not in remaining:
            return False
        remaining.remove(item)
    return True


def _link_key(link: Mapping[str, Any]) -> tuple[Any, Any, Any, Any]:
    return link.get("type"), link.get("to"), link.get("slot"), link.get("offset")


def _candidate(text: object, layout: str, note: object) -> str | None:
    """The canonical location of the one candidate of a search that cannot be
    bound, which the note explains, or None."""
    if text in (None, ""):
        return None
    place = match.location(text)
    if place is None or place[0] != layout:
        raise KbError(f"candidate {text!r} is no location on {layout}", code=2)
    if not note:
        raise KbError("a candidate states in the note why it cannot be bound", code=2)
    return f"{layout}:{place[1]:08x}"


def _widen(link: dict[str, Any]) -> None:
    """Extend the `layouts` of a link to the layouts of its evidence, so that
    the stored layouts are the layouts that the link states."""
    if "layouts" in link:
        held = _listed(link["layouts"])
        link["layouts"] = _union(held, sorted(store.evidence_layouts(link) - set(held)))


def joined_links(links: Iterable[Mapping[str, Any]], where: str = "a file") -> list[dict[str, Any]]:
    """Links with one entry for each type, target, slot, and offset whose
    other keys agree: the evidence of the entries joins in the order of its
    locations, their lists join, and the `layouts` of a joined link extend to
    its evidence layouts. Entries of one link with and without `layouts` are
    refused: their link would claim only the restricted union."""
    found: list[dict[str, Any]] = []
    for link in links:
        mixed = next(
            (
                held
                for held in found
                if _link_key(held) == _link_key(link) and ("layouts" in held) != ("layouts" in link)
            ),
            None,
        )
        if mixed is not None:
            restricted = mixed if "layouts" in mixed else link
            raise KbError(
                f"{where}: the {link.get('type')} link to {link.get('to')} joins an entry "
                f"without layouts and an entry with layouts = {restricted['layouts']!r}; "
                "a `kb set-link` before this operation gives both entries layouts or neither",
                code=3,
            )
        held = next(
            (
                held
                for held in found
                if _link_key(held) == _link_key(link)
                and all(
                    held[key] == value
                    for key, value in link.items()
                    if key in held and not isinstance(value, list)
                )
            ),
            None,
        )
        if held is None:
            found.append(dict(link))
            continue
        for key, value in link.items():
            if key not in held:
                held[key] = value
            elif isinstance(value, list):
                held[key] = _union(held[key], value)
        held["evidence"] = sorted(held.get("evidence", ()), key=lambda item: str(item.get("at")))
        _widen(held)
    return found


def _addresses(document: Mapping[str, Any]) -> dict[str, int]:
    """{layout: address} of the symbol entries of an entity file."""
    return {
        entry["layout"]: int(entry["address"], 16)
        for entry in document.get("symbol", ())
        if "layout" in entry and "address" in entry
    }


def _source_text(entry: Mapping[str, Any]) -> str:
    return " ".join(f"{key}={entry[key]}" for key, _ in store.SOURCE.keys if key in entry)


def joined_sources(
    held: tuple[str, Sequence[dict[str, Any]], Mapping[str, int], set[str]],
    added: tuple[str, Sequence[dict[str, Any]], Mapping[str, int], set[str]],
    pair: str,
) -> list[dict[str, Any]]:
    """The `[[source]]` entries of two sides that a merge or a move joins
    (tools/kb/SPEC.md, section 7.8). A side is (label, entries, addresses,
    gained): its entries, the address of its symbol on each of its layouts,
    and the layouts that the join adds to its meaning. An entry equal to a
    held one appears once, and no entry changes. The join is refused when an
    anchor of one layout holds two specification digests, when an anchor that
    names a function names another address than the symbol that the other
    side brings to its layout, and when an entry without a layout would cover
    the added layouts."""
    sides = (held, added)
    for label, entries, _, gained in sides:
        for entry in entries:
            if "layout" not in entry and gained:
                raise KbError(
                    f"{pair}: {label} holds the source anchor {_source_text(entry)} without a "
                    f"layout, which would cover {', '.join(sorted(gained))}; the anchor states "
                    "its layout first",
                    code=3,
                )
    for entry in held[1]:
        for other in added[1]:
            if all(
                entry.get(key) == other.get(key) for key in ("layout", "path", "anchor")
            ) and entry.get("sha256") != other.get("sha256"):
                raise KbError(
                    f"{pair} disagree on the digest of a source anchor: {held[0]} holds "
                    f"{_source_text(entry)} and {added[0]} holds {_source_text(other)}; the "
                    "join keeps neither, and the stale binding is corrected first",
                    code=3,
                )
    for (label, entries, _, _), (other_label, _, addresses, _) in (sides, sides[::-1]):
        for entry in entries:
            found = FUNCTION_ANCHOR.fullmatch(str(entry.get("anchor", "")))
            entry_layout = entry.get("layout")
            address = addresses.get(entry_layout) if isinstance(entry_layout, str) else None
            if found and address is not None and int(found["address"], 16) != address:
                raise KbError(
                    f"{pair}: the source anchor {_source_text(entry)} of {label} names "
                    f"{entry['layout']}:{int(found['address'], 16):08x}, and {other_label} has "
                    f"{entry['layout']}:{address:08x}",
                    code=3,
                )
    return _union(list(held[1]), added[1])


def _selection_row(
    model: Model,
    key: str,
    registry: str,
    order: int,
) -> tuple[Meaning, Symbol, Path, dict[str, Any]]:
    """The unique owned row of an existing compatible symbol."""
    from kb import write  # noqa: PLC0415

    meaning = next((entry for entry in model.meanings if entry.key == key), None)
    symbol = meaning.symbols.get("7mfk") if meaning is not None else None
    if (
        meaning is None
        or symbol is None
        or symbol.kind not in write.ledger_projection.REGISTRY_KINDS[registry]
    ):
        raise KbError(f"{key}: ledger selection has no compatible 7mfk symbol", code=3)
    rows: list[tuple[Path, dict[str, Any], Any]] = []
    for kind, name, markers, src in model.stash.get("ledger_rows", ()):
        owner = model.files[kind, name][0]
        rows.extend(
            (Path(src), marker, owner)
            for marker in markers
            if marker.get("registry") == registry and marker.get("order") == order
        )
    if (
        len(rows) != 1
        or rows[0][2] is not meaning
        or isinstance(rows[0][1]["order"], bool)
        or not isinstance(rows[0][1]["order"], int)
    ):
        raise KbError(f"{key}: no unique owned ledger row {registry}/{order}", code=3)
    path, marker, _ = rows[0]
    return meaning, symbol, path, marker


def _selection(  # noqa: C901
    model: Model,
    key: str,
    registry: str,
    order: int,
    item: Mapping[str, Any],
) -> tuple[Path, dict[str, Any]]:
    """The unique owned row and native relation that a selector can select.

    Each candidate uses the ledger projector's direction and claim validator
    in isolation; merged registry claims cannot supply a native claim.
    """
    from kb import write  # noqa: PLC0415

    meaning, symbol, path, marker = _selection_row(model, key, registry, order)
    column = next(
        (column for column, supports in tokens.SUPPORTS.items() if supports == item["supports"]),
        None,
    )
    if registry == "diagnostic-bindings" or column not in write.ledger_projection.HEADERS[
        registry
    ].split(","):
        raise KbError(
            f"{key}: {registry} does not project a {item['supports']} dependency claim", code=3
        )
    write.ledger_projection.dependency(model, symbol, item)
    target = next(entry for entry in model.meanings if entry.key == item["to"])
    owner, other = (meaning, target) if item["end"] == "owner" else (target, meaning)
    isolated = copy.copy(model)
    isolated.self_links = []

    def matches(link: Any) -> bool:  # noqa: ANN401
        isolated.links = [link]
        try:
            write.ledger_projection.dependency(isolated, symbol, item)
        except KbError:
            return False
        else:
            return True

    candidates = [
        link
        for link in model.links
        if link.owner is owner
        and link.to is other
        and link.type == item["type"]
        and link.offset == (item.get("offset", 0) if item["type"] == "base" else item.get("offset"))
        and matches(link)
    ]
    if len(candidates) != 1:
        raise KbError(
            f"{key}: ledger dependency needs one relation, found {len(candidates)}", code=3
        )
    [relation] = candidates
    native: list[dict[str, Any]] = []
    for subject, src in model.files.values():
        if subject is not owner:
            continue
        document = write.store.load(model.root, src, model.overlay)
        for entry in document.get("link", ()):
            found = REFERENCE.fullmatch(str(entry.get("to")))
            if (
                entry.get("type") == relation.type
                and found is not None
                and found.group("kind") == other.kind
                and found.group("name") in write.Change._names(other)  # noqa: SLF001
                and entry.get("slot") == relation.slot
                and (entry.get("offset", 0) if relation.type == "base" else entry.get("offset"))
                == relation.offset
            ):
                native.append(entry)
    if len(native) != 1:
        raise KbError(
            f"{key}: ledger dependency needs one native relation, found {len(native)}", code=3
        )
    [entry] = native
    if "offset" in entry and (
        isinstance(entry["offset"], bool)
        or not isinstance(entry["offset"], int)
        or entry["offset"] < 0
    ):
        raise KbError(f"{key}: native relation has an invalid offset", code=3)
    owned = copy.copy(relation)
    owned.props = {
        name: value
        for name, value in entry.items()
        if name not in ("type", "to", "evidence", "role", "slot", "offset")
    }
    owned.roles = {entry["role"]} if "role" in entry else set()
    owned.stated = write.store.link_layouts(entry) or (
        {owner.home} if owner.home is not None else set()
    )
    if not matches(owned):
        raise KbError(f"{key}: native relation does not hold the selected claim", code=3)
    return path, marker
