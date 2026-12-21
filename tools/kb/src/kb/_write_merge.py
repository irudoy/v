"""Merge and reference-rewriting operations for `kb.write`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kb import match, vocab
from kb._write_helpers import (
    ENTRY,
    JOINED,
    REFERENCE,
    _addresses,
    _union,
    evidence_item,
    joined_links,
    joined_sources,
    renamed,
    summary,
)
from kb._write_move import _ChangeMoveMixin
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from kb.model import Meaning, Symbol, SymbolKey


class _ChangeMergeMixin(_ChangeMoveMixin):
    def merge(self, op: Mapping[str, Any]) -> None:
        meaning, named, path = self._file_of(op["meaning"])
        other, _, other_path = self._file_of(op["other"])
        if meaning.kind != other.kind:
            raise KbError(
                f"{op['meaning']} is a {meaning.kind} meaning and {op['other']} a {other.kind} one",
                code=2,
            )
        self._gate(meaning)
        self._gate(other)
        if meaning is other:
            self._merge_files(meaning, path, other_path, op)
        else:
            self._merge_meanings(meaning, named, other, other_path, op)

    def _merge_meanings(
        self,
        meaning: Meaning,
        named: Symbol | None,
        other: Meaning,
        other_path: Path | None,
        op: Mapping[str, Any],
    ) -> None:
        """Join the symbols and the file of `other` into `meaning`."""
        if other.semantic and not meaning.semantic:
            raise KbError(
                f"{other.key} has a semantic name and {meaning.key} a generated one; "
                f"`kb merge {other.key} {meaning.key}` keeps the semantic name",
                code=2,
            )
        path, document = self.document(meaning)
        source = self._open(other_path) if other_path is not None else {}
        # The symbols of `other` include those that an earlier merge of the
        # change brought into its pending file.
        symbols = self._symbols(other)
        held = set(meaning.symbols) | {entry.get("layout") for entry in document.get("symbol", ())}
        for layout, symbol in sorted(symbols.items()):
            if layout in held:
                current = meaning.symbols.get(layout)
                raise KbError(
                    f"{meaning.key} has {self._ref(current) if current else 'a symbol'} on "
                    f"{layout}, where {other.key} has {self._ref(symbol)}; `kb move` corrects a "
                    "wrong symbol",
                    code=3,
                )
        own = {layout: symbol.address for layout, symbol in self._symbols(meaning).items()}
        brought = {layout: symbol.address for layout, symbol in symbols.items()}
        sources = joined_sources(
            (meaning.key, document.get("source", []), own, set(brought) - set(own)),
            (other.key, source.get("source", []), brought, set(own) - set(brought)),
            f"{meaning.key} and {other.key}",
        )
        stated = [evidence_item(item) for item in op.get("evidence") or ()]
        several = len(symbols) > 1
        if several and any(
            (match.location(item.get("at")) or (None,))[0] not in symbols for item in stated
        ):
            raise KbError(
                f"{other.key} has {len(symbols)} symbols; each evidence item "
                "names the layout of one in `at`",
                code=2,
            )
        entries = {
            (entry.get("layout"), entry.get("address")): entry for entry in source.get("symbol", ())
        }
        moved: list[dict[str, Any]] = []
        joins: list[str] = []
        for layout, symbol in sorted(symbols.items()):
            items = [
                item
                for item in stated
                if not several
                or ((loc := match.location(item.get("at"))) is not None and loc[0] == layout)
            ]
            evidence = items or self._joining(meaning, named, op.get("from"), symbol)
            entry = entries.get((layout, f"{symbol.address:08x}"))
            merged_entry = self._entry_of(
                meaning,
                other,
                symbol,
                dict(entry) if entry is not None else self.adopt(meaning, symbol),
            )
            merged_entry["evidence"] = _union(merged_entry.get("evidence", []), evidence)
            moved.append(merged_entry)
            joins.append(f"{symbol.key.location} {'; '.join(summary(item) for item in evidence)}")
        self._take_home(meaning, other, document, source)
        self._keep_home(meaning, [str(entry["layout"]) for entry in moved], document)
        document["symbol"] = [*document.get("symbol", ()), *moved]
        if sources:
            document["source"] = sources
        layouts = set(meaning.symbols) | {
            str(entry.get("layout")) for entry in document["symbol"] if entry.get("layout")
        }
        formers = ([other.name] if other.semantic and other.name is not None else []) + list(
            source.get("former", ())
        )
        assert meaning.name is not None  # noqa: S101
        self._absorb(
            document,
            source,
            layouts,
            meaning,
            formers if meaning.semantic else [],
            meaning.name,
            f"{meaning.key} and {other.key}",
        )
        if other_path is not None:
            self._remove(other_path)
            self.moved[other_path] = path
        self.joined[other.key] = meaning.key
        others = {
            other.name,
            *(symbol.generated for symbol in symbols.values()),
            *(entry.get("name") for entry in source.get("symbol", ())),
        }
        other_names = {item for item in others if isinstance(item, str) and item != meaning.name}
        count = self._rename(other_names, meaning.kind, meaning.name, path)
        self.lines.append(
            f"merge {other.key} into {meaning.key}: {', '.join(joins)}{self._renames(count)}"
        )

    @staticmethod
    def _merge_file_symbols(  # noqa: PLR0913
        symbols: list[dict[str, Any]],
        source: Mapping[str, Any],
        path: Path,
        other_path: Path,
        kind: str,
        *,
        semantic: bool,
    ) -> None:
        own, name = path.stem, other_path.stem
        for entry in source.get("symbol", ()):
            layout, address = entry.get("layout"), entry.get("address")
            reference = f"{entry.get('name') or name}/{kind}/{layout}-{address}"
            held = next(
                (
                    item
                    for item in symbols
                    if (item.get("layout"), item.get("address")) == (layout, address)
                ),
                None,
            )
            if held is None:
                if any(item.get("layout") == layout for item in symbols):
                    raise KbError(
                        f"{path.as_posix()} and {other_path.as_posix()} hold two "
                        f"symbols on {layout}; `kb move` corrects a wrong symbol",
                        code=3,
                    )
                copied = dict(entry)
                if semantic:
                    copied.pop("name", None)
                    copied["former"] = _union([reference], copied.get("former", []))
                symbols.append(copied)
                continue
            for key, value in entry.items():
                if key in ENTRY:
                    continue
                if key not in held:
                    held[key] = value
                elif held[key] != value:
                    raise KbError(
                        f"the entries of {layout}:{address} in {path.as_posix()} and "
                        f"{other_path.as_posix()} disagree on {key}",
                        code=3,
                    )
            current = f"{held.get('name') or own}/{kind}/{layout}-{address}"
            former = [reference] if reference != current else []
            held["former"] = _union(held.get("former", []), former + list(entry.get("former", ())))
            held["evidence"] = _union(held.get("evidence", []), entry.get("evidence", ()))

    def _merge_files(
        self,
        meaning: Meaning,
        path: Path | None,
        other_path: Path | None,
        op: Mapping[str, Any],
    ) -> None:
        """Join the file `other_path` of a meaning into its file `path`: an
        entry of one symbol in both joins, and the name of the other file
        becomes a former reference of that symbol."""
        if path is None or other_path is None or path == other_path:
            raise KbError(
                f"{op['meaning']} and {op['other']} name one meaning, {meaning.key}", code=2
            )
        if op.get("evidence") or op.get("from"):
            raise KbError("the files of one meaning join without evidence", code=2)
        kind, own, name = meaning.kind, path.stem, other_path.stem
        semantic = bool(vocab.SEMANTIC_NAME.fullmatch(own))
        if not semantic and vocab.SEMANTIC_NAME.fullmatch(name):
            raise KbError(
                f"{name}/{kind} is a semantic name and {own}/{kind} a generated one; "
                f"`kb merge {name}/{kind} {own}/{kind}` keeps the semantic name",
                code=2,
            )
        document, source = self._open(path), self._open(other_path)
        sources = joined_sources(
            (path.as_posix(), document.get("source", []), _addresses(document), set()),
            (other_path.as_posix(), source.get("source", []), _addresses(source), set()),
            f"{path.as_posix()} and {other_path.as_posix()}",
        )
        if sources:
            document["source"] = sources
        symbols = document.setdefault("symbol", [])
        home = next((entry.get("layout") for entry in symbols if entry.get("name") == own), None)
        self._merge_file_symbols(symbols, source, path, other_path, kind, semantic=semantic)
        layouts = {str(entry.get("layout")) for entry in symbols if entry.get("layout")}
        if "home" in source:
            if document.get("home", source["home"]) != source["home"]:
                raise KbError(
                    f"{path.as_posix()} and {other_path.as_posix()} disagree on home", code=3
                )
            document["home"] = source["home"]
        if (
            not semantic
            and home is not None
            and "home" not in document
            and ("7mfk" if "7mfk" in layouts else min(layouts)) != home
        ):
            document["home"] = home
        formers = ([name] if vocab.SEMANTIC_NAME.fullmatch(name) else []) + list(
            source.get("former", ())
        )
        self._absorb(
            document,
            source,
            layouts,
            None,
            formers if semantic else [],
            own,
            f"{path.as_posix()} and {other_path.as_posix()}",
        )
        self._remove(other_path)
        self.moved[other_path] = path
        others = {name, *(entry.get("name") for entry in source.get("symbol", ()))}
        other_names = {item for item in others if isinstance(item, str) and item != own}
        count = self._rename(other_names, kind, own, path)
        self.lines.append(
            f"merge {name}/{kind} into {own}/{kind}: {other_path.as_posix()} "
            f"joins {path.as_posix()}{self._renames(count)}"
        )

    def _joining(
        self,
        meaning: Meaning,
        named: Symbol | None,
        layout: str | None,
        symbol: Symbol,
    ) -> list[dict[str, Any]]:
        """The evidence of the candidate at the address of a symbol that the
        search from a symbol of the meaning finds on the symbol's layout."""
        return self._found(self._source(meaning, named, layout), symbol.key)

    def _found(self, source: Symbol, key: SymbolKey) -> list[dict[str, Any]]:
        """The evidence of the candidate at the location of `key` that the
        search from the symbol `source` finds on its layout; exit code 3 with
        the candidates when the location is none."""
        found = match.search(self.model, source, key.layout)
        candidate = found.candidates.get(key.address)
        if candidate is None:
            listed = ", ".join(f"{key.layout}:{other:08x}" for other in sorted(found.candidates))
            raise KbError(
                f"the {found.method} search from {source.key.location} finds "
                f"{listed or 'no candidate'} on {key.layout}, not {key.location}; state the "
                "evidence",
                code=3,
            )
        return [dict(candidate.evidence)]

    @staticmethod
    def _entry_of(
        meaning: Meaning,
        other: Meaning,
        symbol: Symbol,
        entry: dict[str, Any],
    ) -> dict[str, Any]:
        """The entry of a symbol of `other` in the file of `meaning`: a named
        meaning keeps the name of the symbol in `other` as the first former
        reference."""
        if not meaning.semantic:
            return entry
        name = entry.pop("name", None)
        current = other.name if other.semantic else (name or symbol.generated)
        former = (
            [f"{current}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}"]
            if current is not None and current
            else []
        )
        former = _union(former, entry.get("former", ()))
        if former:
            entry["former"] = former
        return entry

    @staticmethod
    def _absorb(  # noqa: C901, PLR0913, PLR0917
        document: dict[str, Any],
        source: Mapping[str, Any],
        layouts: set[str],
        meaning: Meaning | None,
        formers: list[str],
        own: str,
        pair: str,
    ) -> None:
        """Join the statuses, keys, links, analogs, and former names of the
        file `source` into `document`, whose meaning has symbols on `layouts`:
        a status of such a layout leaves both, and a status or key that both
        state, or that `meaning` states from a registry, agrees."""
        statuses = {
            entry.get("layout"): entry
            for entry in document.get("status", ())
            if entry.get("layout") not in layouts
        }
        stated = meaning.statuses if meaning is not None else {}
        for entry in source.get("status", ()):
            layout = entry.get("layout")
            if layout in layouts:
                continue
            held = statuses.get(layout)
            state = (
                held.get("state")
                if held is not None
                else stated[layout].state
                if layout in stated
                else None
            )
            if state is None:
                statuses[layout] = entry
            elif state != entry.get("state"):
                raise KbError(
                    f"{pair} disagree on {layout}: {state} and {entry.get('state')}", code=3
                )
        document["status"] = list(statuses.values())
        for key, value in source.items():
            if key in JOINED:
                continue
            current = document.get(key)
            if current is None and meaning is not None:
                current = meaning.props.get(key, meaning.tables.get(key))
            if current is None:
                document[key] = value
            elif current != value:
                raise KbError(f"{pair} disagree on {key}", code=3)
        analogs = {entry.get("to"): entry for entry in document.get("analog", ())}
        for entry in source.get("analog", ()):
            analogs.setdefault(entry.get("to"), entry)
        document["analog"] = list(analogs.values())
        document["link"] = [*document.get("link", ()), *source.get("link", ())]
        former = _union(document.get("former", []), [name for name in formers if name != own])
        if former:
            document["former"] = former

    def _rename(
        self,
        others: set[str],
        kind: str,
        target: str,
        own: Path,
        *,
        keep_self_links: bool = False,
    ) -> int:
        """Rewrite the references of the entity files to a name of `others` of
        `kind` as references to `target`, join the links that the rewrite
        makes equal, and return the count of rewritten references. A semantic
        rename keeps self-links; joining meanings drops non-base self-links."""
        from kb import write  # noqa: PLC0415

        paths, index = self._store_index()
        candidates = set(self.documents)
        for name in others:
            candidates.update(index.get(name, ()))
        if own in paths:
            candidates.add(own)
        candidates -= self.removed
        total = 0
        for path in sorted(candidates, key=lambda item: item.as_posix()):
            document = self.documents.get(path)
            if document is None:
                document = write.store.load(self.root, path, self.model.overlay)
            if document.get("retired") is True:
                continue
            document, count = renamed(document, others, kind, target)
            if path == own and not keep_self_links:
                document["link"] = [
                    link
                    for link in document.get("link", ())
                    if link.get("type") == "base"
                    or not (
                        (found := REFERENCE.fullmatch(str(link.get("to"))))
                        and found.group("name") == target
                        and found.group("kind") == kind
                    )
                ]
            if count or path == own:
                document["link"] = joined_links(document.get("link", ()), path.as_posix())
                self.documents[path] = document
            total += count
        self.rewrites.append((frozenset(others), kind, target))
        return total

    def _rewritten(self, value: Any) -> Any:  # noqa: ANN401
        """A value of an entity file with the references that the renames and
        merges of the change rewrite, as the files of the change state them."""
        for others, kind, target in self.rewrites:
            value, _ = renamed(value, others, kind, target)
        return value

    def _final_key(self, key: str) -> str:
        """The key of the meaning that holds `key` after the merges of the change."""
        while key in self.joined:
            key = self.joined[key]
        return key

    def _final_path(self, path: Path) -> Path:
        """The file that holds the entries of `path` after the change."""
        while path in self.moved:
            path = self.moved[path]
        return path

    @staticmethod
    def _renames(count: int) -> str:
        return f"; {count} reference{'' if count == 1 else 's'} rewritten" if count else ""
