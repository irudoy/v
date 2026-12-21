"""Document I/O, home tracking, and argument validation methods for `kb.write.Change`."""

from __future__ import annotations

import difflib
import random
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import names, refs, repo, store, vocab
from kb._write_helpers import PROSE
from kb.model import MEANING_REF
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from kb.model import Meaning, Model, Symbol, SymbolKey


if TYPE_CHECKING:

    class _ChangeBase:
        """Type-checking base describing shared `Change` state and cross-mixin methods."""

        model: Model
        _resolve: Callable[[str], tuple[Meaning, Symbol | None]]
        root: Path
        documents: dict[Path, dict[str, Any]]
        removed: set[Path]
        rows: dict[tuple[str, str, int], Any]
        rows_changed: bool
        lines: list[str]
        review_text: str | None
        model_resolvable: bool
        renamed: dict[str, str]
        rehomed: dict[str, str]
        rewrites: list[tuple[frozenset[str], str, str]]
        joined: dict[str, str]
        moved: dict[Path, Path]
        dropped: set[SymbolKey]
        created: set[SymbolKey]
        started: set[tuple[str, str]]
        new_meanings: dict[str, Meaning]
        bound_meanings: dict[str, Meaning]
        resolved_steps: set[tuple[str, int]]
        expected: list[Callable[[Model], str | None]]
        _taken: Any
        _domain: Any
        _store_paths: set[Path] | None
        _store_ref_index: dict[str, set[Path]] | None

        def resolve(self, text: str) -> tuple[Meaning, Symbol | None]: ...
        def _symbols(self, meaning: Meaning) -> dict[str, Symbol]: ...
        def _pending_symbol(self, key: SymbolKey) -> Symbol | None: ...
        def texts(self) -> dict[Path, str | None]: ...
        def document(self, meaning: Meaning) -> tuple[Path, dict[str, Any]]: ...
        def _held(self, meaning: Meaning) -> dict[str, Any] | None: ...
        def _fresh(self, path: Path) -> None: ...
        def _gate(self, meaning: Meaning) -> None: ...
        def _path(self, meaning: Meaning) -> Path | None: ...
        def _file_of(self, text: str) -> tuple[Meaning, Symbol | None, Path | None]: ...
        def _open(self, path: Path) -> dict[str, Any]: ...
        def _remove(self, path: Path) -> None: ...
        def designed(self, kind: str, slug: str) -> tuple[Path, dict[str, Any]]: ...
        def adopt(self, meaning: Meaning, symbol: Symbol) -> dict[str, Any]: ...
        def _status(self, meaning: Meaning, status: dict[str, Any]) -> None: ...

        @staticmethod
        def _keep_home(
            meaning: Meaning,
            layouts: Iterable[str],
            document: dict[str, Any],
        ) -> None: ...

        @staticmethod
        def _take_home(
            meaning: Meaning,
            other: Meaning,
            document: dict[str, Any],
            source: Mapping[str, Any],
        ) -> None: ...

        def _follow_home(self, meaning: Meaning) -> None: ...
        def _layout(self, text: object) -> str: ...
        def _location(self, text: object) -> tuple[str, int]: ...
        def _free(self, meaning: Meaning, layout: str, *, replace: bool = False) -> None: ...
        def _source(self, meaning: Meaning, named: Symbol | None, layout: str | None) -> Symbol: ...

        @staticmethod
        def _grammar(text: str) -> bool: ...

        def _semantic(self, name: object, kind: str, own: Meaning | None = None) -> None: ...

        @staticmethod
        def _names(meaning: Meaning, symbols: Mapping[str, Symbol] | None = None) -> set[str]: ...

        @staticmethod
        def _ref(symbol: Symbol) -> str: ...

        def _draw(self, key: SymbolKey) -> str: ...
        def _entry(
            self, meaning: Meaning, document: dict[str, Any], symbol: Symbol
        ) -> dict[str, Any]: ...
        def _found(self, source: Symbol, key: SymbolKey) -> list[dict[str, Any]]: ...
        def _release(
            self, meaning: Meaning, symbol: Symbol
        ) -> tuple[str | None, list[str], dict[str, Any]]: ...
        def _rename(
            self,
            others: set[str],
            kind: str,
            target: str,
            own: Path,
            *,
            keep_self_links: bool = False,
        ) -> int: ...
        def _relocate(self, moves: Mapping[str, str]) -> int: ...
        def _rewritten(self, value: Any) -> Any: ...  # noqa: ANN401
        def _final_key(self, key: str) -> str: ...
        def _final_path(self, path: Path) -> Path: ...

        @staticmethod
        def _renames(count: int) -> str: ...
else:

    class _ChangeBase:
        """Runtime no-op base for `Change` mixins."""


class _ChangeDocsMixin(_ChangeBase):
    # Documents -------------------------------------------------------------

    def texts(self) -> dict[Path, str | None]:
        """{repository path: text, or None for a file that leaves the store} of
        the files that the change rewrites."""
        from kb import write  # noqa: PLC0415

        found: dict[Path, str | None] = {}
        for path, document in self.documents.items():
            text = write.store.render(path.parent.name, document)
            if self._current(path) != text:
                found[path] = text
        for path in self.removed:
            if self._current(path) is not None:
                found[path] = None
        if self.rows_changed:
            text = names.render(self.rows.values())
            if self._current(names.PATH) != text:
                found[names.PATH] = text
        if self.review_text is not None and self._current(repo.OWNER_CONFIG) != self.review_text:
            found[repo.OWNER_CONFIG] = self.review_text
        return dict(sorted(found.items(), key=lambda item: item[0].as_posix()))

    def diff(self, texts: Mapping[Path, str | None]) -> str:
        """The unified diff of `texts` against the working tree."""
        out: list[str] = []
        for path, text in texts.items():
            before = self._current(path) or ""
            out.extend(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    (text or "").splitlines(keepends=True),
                    f"a/{path.as_posix()}" if before else "/dev/null",
                    f"b/{path.as_posix()}" if text is not None else "/dev/null",
                )
            )
        return "".join(out)

    def _current(self, path: Path) -> str | None:
        """The text of a file in the base of the change: the overlay of its
        model, or else the working tree; None for no file."""
        if path in self.model.overlay:
            return self.model.overlay[path]
        target = self.root / path
        return target.read_text(encoding="utf-8") if target.exists() else None

    def document(self, meaning: Meaning) -> tuple[Path, dict[str, Any]]:
        """(path, document) of the file of a meaning; a meaning without one
        starts a file with the entry of its home symbol."""
        self._gate(meaning)
        path = self._path(meaning)
        if path is None:
            assert meaning.name is not None  # noqa: S101
            path = store.path_of(meaning.kind, meaning.name)
            if path not in self.documents and self._current(path) is not None:
                raise KbError(f"{path.as_posix()} holds another meaning than {meaning.key}", code=3)
        if path not in self.documents:
            if self._current(path) is not None:
                self._open(path)
            else:
                assert meaning.home_symbol is not None  # noqa: S101
                self.documents[path] = {"symbol": [self.adopt(meaning, meaning.home_symbol)]}
        return path, self.documents[path]

    def _held(self, meaning: Meaning) -> dict[str, Any] | None:
        """The document of the file of a meaning, or None when neither the
        change nor the working tree holds one."""
        path = self._path(meaning)
        if path is None:
            if meaning.name is None:
                return None
            path = store.path_of(meaning.kind, meaning.name)
        if path in self.documents or self._current(path) is not None:
            return self.document(meaning)[1]
        return None

    def _fresh(self, path: Path) -> None:
        """Refuse the path of a new file that the store or the change holds."""
        if path in self.removed:
            raise KbError(f"{path.as_posix()} leaves the store in this change", code=3)
        if path in self.documents or self._current(path) is not None:
            raise KbError(f"{path.as_posix()} exists", code=3)

    def _gate(self, meaning: Meaning) -> None:
        """Refuse a meaning that an earlier operation of the change renames or
        moves by a change of its home."""
        new = self.renamed.get(meaning.key)
        if new is not None:
            raise KbError(
                f"{meaning.key} takes the name {new} earlier in this change; a batch "
                "renames a meaning after its other operations",
                code=3,
            )
        new = self.joined.get(meaning.key)
        if new is not None:
            raise KbError(
                f"{meaning.key} joins {new} earlier in this change; a later operation names {new}",
                code=3,
            )
        new = self.rehomed.get(meaning.key)
        if new is not None:
            raise KbError(
                f"{meaning.key} moves to {new} by a change of its home earlier in this "
                "change; put the home change last in the batch",
                code=3,
            )

    def _path(self, meaning: Meaning) -> Path | None:
        """The file of a meaning: the file of its name, or else its only file."""
        if self.new_meanings.get(meaning.key) is meaning:
            assert meaning.name is not None  # noqa: S101
            return store.path_of(meaning.kind, meaning.name)
        held = self.model.files.get((meaning.kind, meaning.name or ""))
        if held is not None and held[0] is meaning:
            return Path(held[1])
        return next(
            (Path(src) for owner, src in self.model.files.values() if owner is meaning), None
        )

    def _file_of(self, text: str) -> tuple[Meaning, Symbol | None, Path | None]:
        """(meaning, symbol or None, path of its file or None) of a reference;
        `<name>/<kind>` of a meaning file names that file, so that the files of
        one meaning resolve apart."""
        found = MEANING_REF.fullmatch(str(text).strip())
        held = (
            self.model.files.get((found.group("kind"), found.group("name")))
            if found is not None
            else None
        )
        if held is not None and held[0] is not None:
            return held[0], None, Path(held[1])
        meaning, symbol = self.resolve(text)
        return meaning, symbol, self._path(meaning)

    def _open(self, path: Path) -> dict[str, Any]:
        """The document of an entity file of the change or the working tree."""
        from kb import write  # noqa: PLC0415

        if path in self.removed:
            raise KbError(f"{path.as_posix()} leaves the store in this change", code=3)
        if path not in self.documents:
            self.documents[path] = write.store.load(self.root, path, self.model.overlay)
        return self.documents[path]

    def _remove(self, path: Path) -> None:
        self.documents.pop(path, None)
        self.removed.add(path)

    def designed(self, kind: str, slug: str) -> tuple[Path, dict[str, Any]]:
        """(path, document) of the file of a designed entity; an entity without
        one starts an empty file."""
        from kb import write  # noqa: PLC0415

        path = store.path_of(kind, slug)
        if path not in self.documents:
            self.documents[path] = (
                {}
                if self._current(path) is None
                else write.store.load(self.root, path, self.model.overlay)
            )
        return path, self.documents[path]

    def adopt(self, meaning: Meaning, symbol: Symbol) -> dict[str, Any]:
        """The entry of a symbol that a registry states; its row of
        `kb/names.csv` moves into the entry."""
        entry: dict[str, Any] = {"layout": symbol.layout, "address": f"{symbol.address:08x}"}
        row = self.rows.pop((symbol.layout, symbol.kind, symbol.address), None)
        former = list(row.former) if row is not None else []
        if row is not None:
            self.rows_changed = True
        if not meaning.semantic:
            entry["name"] = (
                row.name if row is not None else symbol.generated or self._draw(symbol.key)
            )
        elif row is not None:
            former.insert(0, row.name)
        if former:
            entry["former"] = [
                f"{name}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}" for name in former
            ]
        return entry

    def _status(self, meaning: Meaning, status: dict[str, Any]) -> None:
        _, document = self.document(meaning)
        kept = [
            entry for entry in document.get("status", ()) if entry.get("layout") != status["layout"]
        ]
        document["status"] = [*kept, status]

    @staticmethod
    def _keep_home(
        meaning: Meaning,
        layouts: Iterable[str],
        document: dict[str, Any],
    ) -> None:
        """State the home of a meaning that symbols on `layouts` give more than
        one symbol: its current home, or the layout of its first symbol, unless
        that home is the 7mfk default."""
        if "home" in meaning.props or "home" in document:
            return
        held = [entry.get("layout") for entry in document.get("symbol", ())]
        home = meaning.home or next(iter(held), None)
        if home not in (None, "7mfk") and len(set(meaning.symbols) | set(held) | set(layouts)) > 1:
            document["home"] = home

    @staticmethod
    def _take_home(
        meaning: Meaning,
        other: Meaning,
        document: dict[str, Any],
        source: Mapping[str, Any],
    ) -> None:
        """Home follows the prose of a merge: a meaning that takes the prose of
        the file of `other` takes its stated home, and two stated homes that
        differ refuse the merge. An unnamed meaning keeps the home that its
        file name follows."""
        home = source.get("home")
        taken = [
            key
            for key in PROSE
            if key in source and document.get(key, meaning.props.get(key)) is None
        ]
        if home is None or not taken:
            return
        held = document.get("home", meaning.props.get("home"))
        if held is None and meaning.semantic:
            document["home"] = home
            return
        held = held or meaning.home
        if held != home:
            raise KbError(
                f"{meaning.key} takes the {', '.join(taken)} of {other.key}, whose "
                f"home is {home}, and keeps the home {held}; `kb set` states one "
                "home on both first",
                code=3,
            )

    def _follow_home(self, meaning: Meaning) -> None:
        """Move the file of an unnamed meaning to the generated name of its
        home symbol. The former file name stays the generated name of a symbol
        of the meaning, so its references keep naming the meaning."""
        path, document = self.document(meaning)
        names_map: dict[str, str | None] = {
            layout: symbol.generated for layout, symbol in meaning.symbols.items()
        }
        names_map.update(
            {
                str(entry.get("layout")): str(entry["name"])
                for entry in document.get("symbol", ())
                if entry.get("name")
            }
        )
        home = document.get("home") or (
            "7mfk" if "7mfk" in names_map else min(names_map, default=None)
        )
        name = names_map.get(home) if isinstance(home, str) else None
        target = store.path_of(meaning.kind, name) if name is not None and name else None
        if target is None or target == path:
            return
        self._fresh(target)
        self._remove(path)
        self.documents[target] = document
        self.rehomed[meaning.key] = f"{name}/{meaning.kind}"
        self.lines.append(
            f"move {path.as_posix()} to {target.as_posix()}: the home of {meaning.key} is {home}"
        )

    # Arguments -------------------------------------------------------------

    def _layout(self, text: object) -> str:
        return repo.layout(str(text), self.root, self.model.overlay).id

    def _location(self, text: object) -> tuple[str, int]:
        found = refs.LOCATION.fullmatch(str(text).strip())
        if not found:
            raise KbError(f"{text!r} is not <layout>:<address>", code=2)
        return self._layout(found.group("layout")), int(found.group("address"), 16)

    def _free(self, meaning: Meaning, layout: str, *, replace: bool = False) -> None:
        """Refuse a layout where the meaning has a symbol. With `replace`, a
        status replaces a symbol that its evidence does not ground."""
        symbol = self._symbols(meaning).get(layout)
        if symbol is None:
            return
        if not (replace and self._ungrounded(meaning, symbol)):
            raise KbError(
                f"{meaning.key} has {self._ref(symbol)} on {layout}; `kb move` "
                "corrects a wrong symbol",
                code=3,
            )
        self._gate(meaning)
        old = self._ref(symbol)
        self._release(meaning, symbol)
        self.dropped.add(symbol.key)

        def dropped(result: Model) -> str | None:
            found = result.meaning_of(symbol.key)
            if found is None:
                return None
            return (
                f"{meaning.key} on {layout}: the compiled model keeps {old} in {found.key}; "
                f"`kb raw {old}` shows the registry rows that state it"
            )

        self.expected.append(dropped)
        self.lines.append(f"drop {old}: its evidence grounds no level")

    def _ungrounded(self, meaning: Meaning, symbol: Symbol) -> bool:
        """Whether a symbol holds evidence and none of it grounds a level: every
        item is of a kind without a level (section 7.6), the symbol states no
        level besides `candidate`, it lies off the home of the meaning, and no
        source anchor states it: neither one of its layout nor one without a
        layout, which states the meaning on every layout."""
        if not symbol.evidence or symbol.layout == meaning.home:
            return False
        if symbol.props.get("level") not in (None, "candidate"):
            return False
        if any(
            vocab.EVIDENCE_KINDS.get(str(item.get("kind")), ((), "code"))[1] is not None
            for item in symbol.evidence
        ):
            return False
        document = self._held(meaning) or {}
        return not any(
            entry.get("layout") in (None, symbol.layout) for entry in document.get("source", ())
        )

    def _source(self, meaning: Meaning, named: Symbol | None, layout: str | None) -> Symbol:
        """The symbol that a search starts from: that of `from`, the symbol
        that the reference names, or the home symbol."""
        if layout is not None:
            symbol = self._symbols(meaning).get(self._layout(layout))
            if symbol is None:
                raise KbError(f"{meaning.key} has no symbol on {layout}", code=5)
            return symbol
        symbol = named or meaning.home_symbol
        if symbol is None:
            raise KbError(f"{meaning.key} has no symbol to search from", code=5)
        return symbol

    @staticmethod
    def _grammar(text: str) -> bool:
        """Whether a text is a semantic name or a slug (section 5.1)."""
        return bool(vocab.SEMANTIC_NAME.fullmatch(text)) and 3 <= len(text) <= 48

    def _semantic(self, name: object, kind: str, own: Meaning | None = None) -> None:
        """Refuse a semantic name of `kind` against its grammar, or one that
        another meaning holds: as its name, one of its other names, or the
        former name of one of its symbols (section 5.3)."""
        if not isinstance(name, str) or not self._grammar(name):
            raise KbError(
                f"{name!r} is no semantic name: 3 to 48 characters of [a-z][a-z0-9]*(_[a-z0-9]+)*",
                code=2,
            )
        for meaning in self.model.meanings:
            if meaning is own or meaning.kind != kind:
                continue
            if meaning.semantic and meaning.name == name:
                raise KbError(f"{name}/{kind} exists", code=3)
            for other, tier, src in meaning.other_names:
                if other == name:
                    raise KbError(f"{name} is a {tier} name of {meaning.key} in {src}", code=3)
        for key, (_, former, src) in sorted(self.model.file_names.items()):
            if key.kind == kind and name in former and self.model.meaning_of(key) is not own:
                raise KbError(
                    f"{name} is a former name of {self._ref(self.model.symbols[key])} in {src}",
                    code=3,
                )

    @staticmethod
    def _names(meaning: Meaning, symbols: Mapping[str, Symbol] | None = None) -> set[str]:
        """The names that references of files give a meaning: its name, the
        generated names of its symbols, and its other names."""
        symbols = meaning.symbols if symbols is None else symbols
        found: set[str] = set()
        if meaning.name is not None:
            found.add(meaning.name)
        for symbol in symbols.values():
            if symbol.generated is not None:
                found.add(symbol.generated)
        for name, _, _ in meaning.other_names:
            found.add(name)
        return found

    @staticmethod
    def _ref(symbol: Symbol) -> str:
        return f"{symbol.name or '?'}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}"

    def _draw(self, key: SymbolKey) -> str:
        if self._taken is None:
            self._taken = names.Taken(names.reserved(self.model, self.model.names))
            self._domain = names.domain_dictionary(self.model, self.root)
        attempts = self.model.config.get("names", {}).get("attempts", 1000)
        return names.draw(self._taken, self._domain, attempts, random.Random(key.key))  # noqa: S311
