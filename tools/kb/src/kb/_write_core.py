"""Core `Change` state, resolution, and entity/status operations for `kb.write`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kb import match, refs, repo, store, vocab
from kb._write_helpers import (
    COMMANDS,
    ENTRY,
    REQUIRED,
    SEARCH,
    _candidate,
    evidence_item,
    summary,
)
from kb._write_ops import _ChangeOpsMixin
from kb.adapters import files as file_adapter
from kb.model import Meaning, Symbol, SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from kb.model import Model


class _ChangeCoreMixin(_ChangeOpsMixin):
    def __init__(
        self,
        model: Model,
        resolve: Callable[[str], tuple[Meaning, Symbol | None]],
        root: Path = repo.ROOT,
    ) -> None:
        self.model, self._resolve, self.root = model, resolve, root
        self.documents = {}
        self.removed = set()
        self.rows = {row.key: row for row in model.names}
        self.rows_changed = False
        self.lines = []
        self.review_text = None
        self.model_resolvable = False
        # {meaning key: new key} of the renames of the change, the symbols
        # and the (kind, slug) of the designed entities that `new` starts, and
        # the checks of the compiled result that the operations expect, each a
        # function of the result that returns a message when the result
        # contradicts it.
        self.renamed = {}
        # {meaning key: new key} of the unnamed meanings whose file a change of
        # `home` moves; their references stay.
        self.rehomed = {}
        # The reference rewrites of the renames and merges in their order
        # ((names, kind, target name)), {meaning key: survivor key} of the
        # merged meanings, and {removed file: file that takes its entries}.
        self.rewrites = []
        self.joined = {}
        self.moved = {}
        # The keys of the ungrounded symbols that a status of the change
        # replaces.
        self.dropped = set()
        self.created, self.started = set(), set()
        # Private objects for meanings created in the change. The source
        # model stays intact until the complete rendered change is checked.
        self.new_meanings = {}
        self.bound_meanings = {}
        self.resolved_steps = set()
        self.expected = []
        self._taken = self._domain = None
        self._store_paths = None
        self._store_ref_index = None

    def resolve(self, text: str) -> tuple[Meaning, Symbol | None]:
        """Resolve pending bindings and new meanings against their documents,
        retaining source object identities and refusing ambiguous references."""
        text = str(text).strip()
        pending = self._pending_references(text)
        full = refs.FULL.fullmatch(text)
        if full:
            key = SymbolKey(
                full.group("layout"), full.group("kind"), int(full.group("address"), 16)
            )
            symbol = self._pending_symbol(key)
            if symbol is not None and symbol.meaning is not None:
                return symbol.meaning, symbol
        if not pending:
            return self._resolve(text)
        try:
            existing = self._resolve(text)
        except KbError as error:
            if error.code != 5:
                raise
        else:
            # A named reference takes precedence over a bare hexadecimal
            # address, including when that address was created in the batch.
            if (
                refs.ADDRESS.fullmatch(text)
                and text in self._reference_names(existing[0])
                and not any(text in self._reference_names(meaning) for meaning, _ in pending)
            ):
                return existing
            if not any(
                meaning is existing[0]
                and (symbol.key if symbol is not None else None)
                == (existing[1].key if existing[1] is not None else None)
                for meaning, symbol in pending
            ):
                pending.append(existing)
        if len(pending) != 1:
            raise KbError(f"{text!r} names {len(pending)} entities", code=4)
        return pending[0]

    def _symbols(self, meaning: Meaning) -> dict[str, Symbol]:
        """Original symbols and pending bindings of a meaning. New symbols are
        reconstructed from their entries so later assignments remain visible;
        the source meaning and its original symbols stay unchanged."""
        new = self.new_meanings.get(meaning.key) is meaning
        symbols = (
            {}
            if new
            else {
                layout: symbol
                for layout, symbol in meaning.symbols.items()
                if symbol.key not in self.dropped
            }
        )
        path = self._path(meaning)
        document = self.documents.get(path, {}) if path is not None else {}
        for entry in document.get("symbol", ()):
            layout = entry["layout"]
            if not new and layout in symbols:
                continue
            key = SymbolKey(layout, meaning.kind, int(entry["address"], 16))
            symbols[layout] = Symbol(
                key,
                props={name: value for name, value in entry.items() if name not in ENTRY},
                evidence=entry.get("evidence", []),
                sources={path.as_posix()} if path is not None else set(),
                implicit=False,
                name=entry.get("name") or meaning.name,
                generated=entry.get("name"),
                former=tuple(entry.get("former", ())),
                meaning=meaning,
            )
        return symbols

    def _pending_symbol(self, key: SymbolKey) -> Symbol | None:
        """The held symbol at a location, including earlier batch bindings."""
        for meaning in (*self.new_meanings.values(), *self.bound_meanings.values()):
            symbol = self._symbols(meaning).get(key.layout)
            if symbol is not None and symbol.key == key:
                return symbol
        return self.model.symbols.get(key)

    def _pending_references(self, text: str) -> list[tuple[Meaning, Symbol | None]]:  # noqa: C901
        """Meaning and symbol references among the pending documents."""
        full = refs.FULL.fullmatch(text)
        location = refs.LOCATION.fullmatch(text)
        named = refs.NAMED.fullmatch(text)
        address = refs.ADDRESS.fullmatch(text)
        found: list[tuple[Meaning, Symbol | None]] = []
        addressed: list[tuple[Meaning, Symbol | None]] = []
        for meaning in (*self.new_meanings.values(), *self.bound_meanings.values()):
            path = self._path(meaning)
            if path is None or path not in self.documents:
                continue
            document = self.documents[path]
            symbols = self._symbols(meaning)
            if self.new_meanings.get(meaning.key) is meaning:
                meaning.props = {
                    key: value
                    for key, value in document.items()
                    if key not in {name for name, _ in store.ARRAYS}
                }
                meaning.symbols = symbols
            if full:
                found.extend(
                    (meaning, symbol)
                    for symbol in symbols.values()
                    if symbol.layout == full.group("layout")
                    and symbol.kind == full.group("kind")
                    and full.group("name")
                    in {symbol.name, *(former.partition("/")[0] for former in symbol.former)}
                )
                continue
            matched = location or address
            if matched is not None:
                addressed.extend(
                    (meaning, symbol)
                    for symbol in symbols.values()
                    if symbol.address == int(matched.group("address"), 16)
                    and (location is None or symbol.layout == location.group("layout"))
                )
            if named:
                name, second, third = named.group("name", "second", "third")
                kind = second if second in vocab.KINDS else None
                layout = third if kind else second
                aliases = self._reference_names(meaning, symbols)
                if name not in aliases or (kind is not None and kind != meaning.kind):
                    continue
                generated = [
                    symbol
                    for symbol in symbols.values()
                    if symbol.generated == name and name != meaning.name
                ]
                if generated:
                    found.extend((meaning, symbol) for symbol in generated)
                    continue
                if layout is None:
                    found.append((meaning, None))
                elif layout in symbols:
                    found.append((meaning, symbols[layout]))
        return found or addressed

    @staticmethod
    def _reference_names(
        meaning: Meaning,
        symbols: Mapping[str, Symbol] | None = None,
    ) -> set[str]:
        from kb import write  # noqa: PLC0415

        symbols = meaning.symbols if symbols is None else symbols
        return write.Change._names(meaning, symbols) | {  # noqa: SLF001
            former.partition("/")[0] for symbol in symbols.values() for former in symbol.former
        }

    # Operations ------------------------------------------------------------

    def _dispatch_op(self, op: object) -> None:
        if not isinstance(op, dict) or op.get("cmd") not in COMMANDS:
            cmd = op.get("cmd") if isinstance(op, dict) else None
            raise KbError(f"cmd {cmd!r}; the commands are {', '.join(COMMANDS)}", code=2)
        cmd = str(op["cmd"])
        unknown = sorted(set(op) - set(COMMANDS[cmd]) - {"cmd"})
        if unknown:
            raise KbError(
                f"{cmd} takes no {', '.join(unknown)}; its keys are {', '.join(COMMANDS[cmd])}",
                code=2,
            )
        lacking = [key for key in REQUIRED[cmd] if op.get(key) in (None, "", [])]
        if lacking:
            raise KbError(f"{cmd} needs {', '.join(lacking)}", code=2)
        getattr(self, cmd.replace("-", "_"))(op)

    def run(self, op: object, number: int | None = None) -> None:
        """Apply one operation; errors name its position in a batch."""
        try:
            self._dispatch_op(op)
        except KbError as error:
            if number is None:
                raise
            raise KbError(f"op {number}: {error}", code=error.code) from None

    def new(self, op: Mapping[str, Any]) -> None:
        kind = op["kind"]
        if kind not in vocab.KINDS:
            raise KbError(f"kind {kind!r}; the kinds are {', '.join(vocab.KINDS)}", code=2)
        if (op.get("symbol") is None) == (op.get("slug") is None):
            raise KbError("new takes a symbol <layout>:<address> or a slug", code=2)
        if op.get("slug") is not None:
            self._new_entity(kind, op)
        else:
            self._new_meaning(kind, op)

    def _new_meaning(self, kind: str, op: Mapping[str, Any]) -> None:
        """A meaning file with the symbol at a location that holds none, with
        the evidence of its identity on its layout: named by `name`, or else
        by the generated name of the symbol, which its row of `kb/names.csv`
        gives or a draw."""
        if kind not in vocab.MEANING_KINDS:
            raise KbError(
                f"a {kind} is a designed entity; `kb new {kind} <slug>` starts one", code=2
            )
        layout, address = self._location(op["symbol"])
        key = SymbolKey(layout, kind, address)
        if key in self.created:
            raise KbError(f"{key.location} starts a meaning earlier in this change", code=3)
        held = self._pending_symbol(key)
        if held is not None and held.meaning is not None:
            hint = (
                ""
                if held.meaning.semantic
                else (f"; `kb rename {held.meaning.key} <semantic-name>` names its meaning")
            )
            raise KbError(f"{key.location} is {self._ref(held)}{hint}", code=3)
        if not op.get("evidence"):
            raise KbError(
                "new needs the evidence of the identity of the symbol on its layout", code=2
            )
        evidence = [evidence_item(item) for item in op["evidence"]]
        level = op.get("level")
        if level is not None and level not in vocab.LEVELS:
            raise KbError(f"level {level!r}; the levels are {', '.join(vocab.LEVELS)}", code=2)
        row = self.rows.get((layout, kind, address))
        former = [row.name, *row.former] if row is not None else []
        entry: dict[str, Any] = {"layout": layout, "address": f"{address:08x}"}
        name = op.get("name")
        if name is not None:
            self._semantic(name, kind)
        else:
            name = former.pop(0) if former else self._draw(key)
            entry["name"] = name
        path = store.path_of(kind, str(name))
        self._fresh(path)
        if row is not None:
            del self.rows[(layout, kind, address)]
            self.rows_changed = True
        if former:
            entry["former"] = [f"{item}/{kind}/{layout}-{address:08x}" for item in former]
        entry.update({"level": level, "note": op.get("note"), "evidence": evidence})
        self.documents[path] = {"symbol": [entry]}
        self.created.add(key)
        meaning = Meaning(
            kind,
            str(name),
            semantic=op.get("name") is not None,
            sources={path.as_posix()},
            name_sources=(path.as_posix(),) if op.get("name") is not None else (),
        )
        self.new_meanings[meaning.key] = meaning
        self.lines.append(
            f"new {name}/{kind}/{layout}-{address:08x}: "
            f"{'; '.join(summary(item) for item in evidence)}"
        )

    def _new_entity(self, kind: str, op: Mapping[str, Any]) -> None:
        """An empty file of a designed entity of a kind that the store holds."""
        slug = op["slug"]
        if kind not in vocab.DESIGNED_KINDS:
            raise KbError(
                f"a {kind} meaning starts with a symbol: `kb new {kind} <layout>:<address>`", code=2
            )
        if op.get("name") is not None:
            raise KbError("a designed entity takes its slug as its name", code=2)
        stated = [key for key in ("evidence", "level", "note") if op.get(key)]
        if stated:
            raise KbError(f"a designed entity takes no {', '.join(stated)}", code=2)
        if not isinstance(slug, str) or not self._grammar(slug):
            raise KbError(
                f"{slug!r} is no slug: 3 to 48 characters of [a-z][a-z0-9]*(_[a-z0-9]+)*", code=2
            )
        if kind not in file_adapter.CONVERTED_KINDS:
            raise KbError(
                f"the store holds no {kind} entities before their conversion stage", code=3
            )
        if (kind, slug) in self.model.entities:
            raise KbError(f"{slug}/{kind} exists", code=3)
        path = store.path_of(kind, slug)
        self._fresh(path)
        self.documents[path] = {}
        self.started.add((kind, slug))
        self.lines.append(f"new {slug}/{kind}")

    def bind(self, op: Mapping[str, Any]) -> None:
        meaning, named = self.resolve(op["meaning"])
        layout, address = self._location(op["symbol"])
        self._free(meaning, layout)
        key = SymbolKey(layout, meaning.kind, address)
        held = self._pending_symbol(key)
        if held is not None and held.meaning is not None:
            raise KbError(
                f"{key.location} is {self._ref(held)}; `kb merge` joins two meanings", code=3
            )
        level = op.get("level")
        if level is not None and level not in vocab.LEVELS:
            raise KbError(f"level {level!r}; the levels are {', '.join(vocab.LEVELS)}", code=2)
        if op.get("evidence"):
            evidence = [evidence_item(item) for item in op["evidence"]]
        else:
            evidence = self._found(self._source(meaning, named, op.get("from")), key)
        _, document = self.document(meaning)
        name = meaning.name if meaning.semantic else self._draw(key)
        entry: dict[str, Any] = {"layout": layout, "address": f"{address:08x}"}
        if not meaning.semantic:
            entry["name"] = name
        self._keep_home(meaning, [layout], document)
        entry.update({"level": level, "note": op.get("note"), "evidence": evidence})
        document["symbol"] = [*document.get("symbol", ()), entry]
        document["status"] = [
            status for status in document.get("status", ()) if status.get("layout") != layout
        ]
        if self.new_meanings.get(meaning.key) is not meaning:
            self.bound_meanings[meaning.key] = meaning
        self.lines.append(
            f"bind {name}/{meaning.kind}/{layout}-{address:08x}: "
            f"{'; '.join(summary(item) for item in evidence)}"
        )

    def absent(self, op: Mapping[str, Any]) -> None:
        meaning, _ = self.resolve(op["meaning"])
        layout = self._layout(op["layout"])
        evidence = [evidence_item(item) for item in op["evidence"]]
        self._free(meaning, layout, replace=True)
        self._status(
            meaning,
            {"layout": layout, "state": "absent", "note": op.get("note"), "evidence": evidence},
        )
        self.lines.append(
            f"absent {meaning.key} on {layout}: {'; '.join(summary(item) for item in evidence)}"
        )

    def _resolve_unresolved_search(
        self,
        op: Mapping[str, Any],
        meaning: Meaning,
        named: Symbol | None,
        layout: str,
        candidate: str | None,
    ) -> tuple[str, str, int]:
        from kb import write  # noqa: PLC0415

        stated = [op.get(key) for key in SEARCH]
        if any(value is not None for value in stated):
            if any(value is None for value in stated):
                raise KbError("method, target, and count state a search together", code=2)
            method, target, raw_count = stated
            if not write.checks.search_target(str(target)):
                raise KbError(
                    f"target {target!r} is neither a location nor a reference; a stated "
                    "search names the <layout>:<address> or the symbol or meaning "
                    "reference that it looked for",
                    code=2,
                )
            assert raw_count is not None  # noqa: S101
            try:
                count = int(raw_count)
            except ValueError:
                raise KbError(f"count {raw_count!r} is no integer", code=2) from None
            if count == 1 and candidate is None:
                raise KbError(
                    "a search with one match states its candidate and, in the "
                    "note, why it cannot be bound",
                    code=2,
                )
            return str(method), str(target), count
        source = self._source(meaning, named, op.get("from"))
        found = match.search(self.model, source, layout)
        if found.count == 1:
            [address] = found.candidates
            if candidate is None:
                raise KbError(
                    f"the {found.method} search from {source.key.location} finds one "
                    f"candidate, {layout}:{address:08x}; `kb bind {meaning.key} "
                    f"{layout}:{address:08x}` records it",
                    code=3,
                )
            if candidate != f"{layout}:{address:08x}":
                raise KbError(
                    f"the {found.method} search from {source.key.location} finds "
                    f"{layout}:{address:08x}, not the candidate {candidate}",
                    code=3,
                )
        return found.method, found.target, found.count

    def unresolved(self, op: Mapping[str, Any]) -> None:
        meaning, named = self.resolve(op["meaning"])
        layout = self._layout(op["layout"])
        self._free(meaning, layout, replace=True)
        candidate = _candidate(op.get("candidate"), layout, op.get("note"))
        method, target, count = self._resolve_unresolved_search(
            op, meaning, named, layout, candidate
        )
        if candidate is not None and count != 1:
            raise KbError(f"a candidate is the one match of a search, which finds {count}", code=2)
        note = op.get("note")
        if note is None:
            # A repeat of the held search on a new L0 keeps the note of its status.
            _, document = self.document(meaning)
            held = next(
                (entry for entry in document.get("status", ()) if entry.get("layout") == layout), {}
            )
            if held.get("state") == "unresolved" and (
                held.get("method"),
                held.get("target"),
                held.get("count"),
            ) == (method, target, count):
                note = held.get("note")
        self._status(
            meaning,
            {
                "layout": layout,
                "state": "unresolved",
                "method": method,
                "target": target,
                "count": count,
                "candidate": candidate,
                "l0": match.search_digest(layout, self.root),
                "note": note,
            },
        )
        found_str = (
            f"candidate {candidate}" if candidate is not None and candidate else f"{count} matches"
        )
        self.lines.append(
            f"unresolved {meaning.key} on {layout}: {method} search of {target}, {found_str}"
        )
