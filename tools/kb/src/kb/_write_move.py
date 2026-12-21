"""Move, rename, symbol-entry, and reference-relocation operations for `kb.write`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kb import refs, store, vocab
from kb._write_docs import _ChangeBase
from kb._write_helpers import (
    ENTRY,
    REFERENCE,
    _union,
    evidence_item,
    joined_sources,
    relocated,
    summary,
)
from kb.model import SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from kb.model import Meaning, Model, Symbol


class _ChangeMoveMixin(_ChangeBase):
    def move(self, op: Mapping[str, Any]) -> None:
        meaning, named = self.resolve(op["symbol"])
        if named is None:
            raise KbError(
                f"{op['symbol']} names the meaning {meaning.key}; `kb move` takes one "
                "of its symbols",
                code=2,
            )
        if refs.LOCATION.fullmatch(str(op["to"]).strip()):
            self._move_address(meaning, named, op)
        else:
            self._move_meaning(meaning, named, op)

    def _validate_move_target(
        self,
        meaning: Meaning,
        named: Symbol,
        target: Meaning,
        old: str,
    ) -> None:
        if target is meaning:
            raise KbError(f"{old} is a symbol of {meaning.key}", code=2)
        if target.kind != meaning.kind:
            raise KbError(
                f"{old} is a {meaning.kind} symbol and {target.key} a {target.kind} meaning", code=2
            )
        self._gate(meaning)
        self._gate(target)
        layout = named.layout
        if len(meaning.symbols) == 1:
            raise KbError(
                f"{old} is the only symbol of {meaning.key}; `kb merge` joins the two meanings",
                code=3,
            )
        if named is meaning.home_symbol and not meaning.semantic:
            raise KbError(
                f"{old} is the home symbol of {meaning.key} and gives its name; `kb "
                f"rename {meaning.key} <semantic-name>` names the meaning first",
                code=3,
            )
        if meaning.props.get("home") == layout:
            others = sorted(set(meaning.symbols) - {layout})
            hint = (
                f"`kb set {meaning.key} home=<layout>` states one of {', '.join(others)} first"
                if len(others) > 1 and "7mfk" not in others
                else f"`kb set {meaning.key} home=` unsets it first"
            )
            raise KbError(f"the home of {meaning.key} is {layout}; {hint}", code=3)
        self._free(target, layout)

    def _move_meaning(  # noqa: C901, PLR0915
        self,
        meaning: Meaning,
        named: Symbol,
        op: Mapping[str, Any],
    ) -> None:
        """Move a symbol into the meaning that `to` names: its entry leaves the
        file of its meaning and enters the file of the target, and the result
        must join it with the symbols of the target alone."""
        target, via = self.resolve(op["to"])
        old = self._ref(named)
        self._validate_move_target(meaning, named, target, old)
        layout = named.layout
        level = op.get("level")
        if level is not None and level not in vocab.LEVELS:
            raise KbError(f"level {level!r}; the levels are {', '.join(vocab.LEVELS)}", code=2)
        if op.get("evidence"):
            evidence = [evidence_item(item) for item in op["evidence"]]
        else:
            evidence = self._found(self._source(target, via, op.get("from")), named.key)
        left = self._held(meaning) or {}
        carried = [entry for entry in left.get("source", ()) if entry.get("layout") == layout]
        generated, former, keys = self._release(meaning, named)
        path, document = self.document(target)
        sources = joined_sources(
            (old, carried, {layout: named.address}, set()),
            (
                target.key,
                document.get("source", []),
                {item: symbol.address for item, symbol in self._symbols(target).items()},
                {layout},
            ),
            f"{old} and {target.key}",
        )
        if carried:
            kept = [entry for entry in left["source"] if entry.get("layout") != layout]
            if kept:
                left["source"] = kept
            else:
                del left["source"]
        if sources:
            document["source"] = sources
        kind, address = named.kind, f"{named.address:08x}"
        entry: dict[str, Any] = {"layout": layout, "address": address}
        if target.semantic:
            assert target.name is not None  # noqa: S101
            name = target.name
            if generated is not None and generated:
                former = [f"{generated}/{kind}/{layout}-{address}", *former]
        else:
            name = generated or self._draw(named.key)
            entry["name"] = name
        self._keep_home(target, [layout], document)
        current = f"{name}/{kind}/{layout}-{address}"
        former = [item for item in _union([old], former) if item != current]
        if former:
            entry["former"] = former
        entry.update(keys)
        entry.update({item: op[item] for item in ("level", "note") if op.get(item) is not None})
        entry["evidence"] = evidence
        document["symbol"] = [*document.get("symbol", ()), entry]
        document["status"] = [
            status for status in document.get("status", ()) if status.get("layout") != layout
        ]
        # A reference to the symbol by a name of its former meaning on its
        # layout, or by its previous full reference, names it in the target.
        moves = {
            f"{item}/{kind}/{layout}": f"{name}/{kind}/{layout}"
            for item in self._names(meaning)
            if item != name
        }
        moves[old] = current
        count = self._relocate({key: value for key, value in moves.items() if key != value})
        if generated is not None and generated and target.semantic:
            assert target.name is not None  # noqa: S101
            count += self._rename({generated}, kind, target.name, path)
        joined = {symbol.key for symbol in target.symbols.values()}
        apart = {symbol.key for symbol in meaning.symbols.values() if symbol is not named}

        def expect(result: Model) -> str | None:
            found = result.meaning_of(named.key)
            if (
                found is None
                or any(result.meaning_of(key) is not found for key in joined)
                or any(result.meaning_of(key) is found for key in apart)
            ):
                return (
                    f"move {old} to {target.key}: the compiled model does not join the "
                    f"symbol with {target.key} alone; `kb raw {old}` shows the registry rows "
                    "that state it, and the move waits for their conversion"
                )
            left_keys = sorted({getattr(result.meaning_of(key), "key", "?") for key in apart})
            if found.key != target.key or left_keys != [meaning.key]:
                return (
                    f"move {old} to {target.key}: the compiled model names the meanings "
                    f"{found.key} and {', '.join(left_keys)}; a registry name of the symbol moves "
                    "with it, and the move waits for the conversion of that registry"
                )
            return None

        self.expected.append(expect)
        named_as = f" as {current}" if name != target.name and current != old else ""
        self.lines.append(
            f"move {old} to {target.key}{named_as}: "
            f"{'; '.join(summary(item) for item in evidence)}"
            f"{self._renames(count)}"
        )

    def _release(
        self,
        meaning: Meaning,
        symbol: Symbol,
    ) -> tuple[str | None, list[str], dict[str, Any]]:
        """(generated name, former references, keys) of a symbol that leaves
        its meaning: its entry leaves the file of the meaning with its keys
        besides its place, names, evidence, level, and note, or else its row
        leaves `kb/names.csv`."""
        document = self._held(meaning)
        for entry in (document or {}).get("symbol", ()):
            if entry.get("layout") == symbol.layout:
                assert document is not None  # noqa: S101
                document["symbol"] = [item for item in document["symbol"] if item is not entry]
                keys = {
                    key: value
                    for key, value in entry.items()
                    if key not in (*ENTRY, "level", "note")
                }
                return entry.get("name"), list(entry.get("former", ())), keys
        row = self.rows.pop((symbol.layout, symbol.kind, symbol.address), None)
        if row is not None:
            self.rows_changed = True
            return (
                row.name,
                [
                    f"{name}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}"
                    for name in row.former
                ],
                {},
            )
        return symbol.generated, [], {}

    def rename(self, op: Mapping[str, Any]) -> None:
        meaning, _ = self.resolve(op["meaning"])
        name, kind = op["name"], meaning.kind
        if meaning.semantic and meaning.name == name:
            raise KbError(f"{meaning.key} has the name {name}", code=2)
        stated = [
            src for src in meaning.name_sources if not src.startswith(f"{store.TREE.as_posix()}/")
        ]
        if stated:
            raise KbError(
                f"{', '.join(stated)} names {meaning.key}; a registry owns its facts "
                "until its conversion",
                code=3,
            )
        self._semantic(name, kind, meaning)
        held = sorted(src for owner, src in self.model.files.values() if owner is meaning)
        if len(held) > 1:
            raise KbError(
                f"{meaning.key} has {len(held)} files, {', '.join(held)}; `kb merge` "
                "joins them first",
                code=3,
            )
        old = meaning.key
        path, document = self.document(meaning)
        target = store.path_of(kind, name)
        if target != path:
            self._fresh(target)
        others: set[str | None] = {
            meaning.name,
            *(symbol.generated for symbol in meaning.symbols.values()),
        }
        for entry in document.get("symbol", ()):
            generated = entry.pop("name", None)
            others.add(generated)
            previous = (
                f"{generated or meaning.name}/{kind}/{entry.get('layout')}-{entry.get('address')}"
            )
            former = [
                item
                for item in _union([previous], entry.get("former", ()))
                if item.partition("/")[0] != name
            ]
            entry.pop("former", None)
            if former:
                entry["former"] = former
        former = _union(
            document.pop("former", []),
            [meaning.name] if meaning.semantic and meaning.name is not None else [],
        )
        former = [item for item in former if item != name]
        if former:
            document["former"] = former
        if target != path:
            self._remove(path)
            self.documents[target] = document
            self.moved[path] = target
        self.renamed[old] = f"{name}/{kind}"
        other_names = {item for item in others if isinstance(item, str) and item != name}
        count = self._rename(other_names, kind, name, target, keep_self_links=True)
        self.lines.append(f"rename {old} to {name}/{kind}{self._renames(count)}")

    def _move_address(self, meaning: Meaning, named: Symbol, op: Mapping[str, Any]) -> None:
        layout, address = self._location(op["to"])
        if layout != named.layout:
            raise KbError(
                f"{self._ref(named)} lies on {named.layout}, not on {layout}; a symbol "
                "moves within its layout",
                code=2,
            )
        if address == named.address:
            raise KbError(f"{self._ref(named)} lies at {op['to']}", code=2)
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
            source = self._source(meaning, None, op.get("from"))
            if source is named:
                raise KbError(
                    f"{self._ref(named)} is the home symbol of {meaning.key}; `from` "
                    "names the symbol that the search starts from, or the evidence "
                    "is stated",
                    code=2,
                )
            evidence = self._found(source, key)
        _, document = self.document(meaning)
        entry = self._entry(meaning, document, named)
        name = entry.get("name") or meaning.name
        old = f"{name}/{meaning.kind}/{layout}-{entry['address']}"
        new = f"{name}/{meaning.kind}/{layout}-{address:08x}"
        entry["address"] = f"{address:08x}"
        entry["former"] = _union([old], entry.get("former", []))
        entry["evidence"] = evidence
        entry.update({item: op[item] for item in ("level", "note") if op.get(item) is not None})
        count = self._relocate({old: new})
        self.lines.append(
            f"move {old} to {key.location}: "
            f"{'; '.join(summary(item) for item in evidence)}"
            f"{self._renames(count)}"
        )

    def _entry(
        self,
        meaning: Meaning,
        document: dict[str, Any],
        symbol: Symbol,
    ) -> dict[str, Any]:
        """The entry of a symbol in the document of its meaning, the one entry
        of its layout, which an earlier operation of the change may have
        moved; the symbol of a registry enters the document."""
        for entry in document.get("symbol", ()):
            if entry.get("layout") == symbol.layout:
                return entry
        entry = self.adopt(meaning, symbol)
        document["symbol"] = [*document.get("symbol", ()), entry]
        return entry

    def _store_index(self) -> tuple[set[Path], dict[str, set[Path]]]:
        """(paths, {name: set(paths)}) for the base entity files of the change,
        built once so batch renames and relocations read each untouched file at
        most once."""
        from kb import write  # noqa: PLC0415
        from kb._write_helpers import _referenced_names  # noqa: PLC0415

        if self._store_paths is None or self._store_ref_index is None:
            paths = {path for _, _, path in write.store.files(self.root, self.model.overlay)}
            index: dict[str, set[Path]] = {}
            for path in paths:
                document = write.store.load(self.root, path, self.model.overlay)
                if document.get("retired") is True:
                    continue
                names_in_doc: set[str] = set()
                _referenced_names(document, names_in_doc)
                for name in names_in_doc:
                    index.setdefault(name, set()).add(path)
            self._store_paths = paths
            self._store_ref_index = index
        return self._store_paths, self._store_ref_index

    def _relocate(self, moves: Mapping[str, str]) -> int:
        """Rewrite the references of the entity files to a reference of
        `moves` {old: new} as references to its new one; returns their count."""
        from kb import write  # noqa: PLC0415

        paths, index = self._store_index()
        parsed = [REFERENCE.fullmatch(old) for old in moves]
        if all(found is not None for found in parsed):
            candidates = set(self.documents)
            for found in parsed:
                assert found is not None  # noqa: S101
                candidates.update(index.get(found.group("name"), ()))
        else:
            candidates = paths | set(self.documents)
        candidates -= self.removed
        total = 0
        for path in sorted(candidates, key=lambda item: item.as_posix()):
            document = self.documents.get(path)
            if document is None:
                document = write.store.load(self.root, path, self.model.overlay)
            if document.get("retired") is True:
                continue
            document, count = relocated(document, moves)
            if count:
                self.documents[path] = document
            total += count
        return total
