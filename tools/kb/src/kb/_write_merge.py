"""Merge, move, rename, and reference-rewriting operations for `kb.write`."""

from kb import match, refs, store, vocab
from kb._write_helpers import (
    ENTRY,
    JOINED,
    REFERENCE,
    _addresses,
    _referenced_names,
    _union,
    evidence_item,
    joined_links,
    joined_sources,
    relocated,
    renamed,
    summary,
)
from kb.model import SymbolKey
from kb.repo import KbError


class _ChangeMergeMixin:
    def merge(self, op):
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

    def _merge_meanings(self, meaning, named, other, other_path, op):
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
        moved, joins = [], []
        for layout, symbol in sorted(symbols.items()):
            items = [
                item
                for item in stated
                if not several or match.location(item.get("at"))[0] == layout
            ]
            evidence = items or self._joining(meaning, named, op.get("from"), symbol)
            entry = entries.get((layout, f"{symbol.address:08x}"))
            entry = self._entry_of(
                meaning,
                other,
                symbol,
                dict(entry) if entry is not None else self.adopt(meaning, symbol),
            )
            entry["evidence"] = _union(entry.get("evidence", []), evidence)
            moved.append(entry)
            joins.append(f"{symbol.key.location} {'; '.join(summary(item) for item in evidence)}")
        self._take_home(meaning, other, document, source)
        self._keep_home(meaning, [entry["layout"] for entry in moved], document)
        document["symbol"] = [*document.get("symbol", ()), *moved]
        if sources:
            document["source"] = sources
        layouts = set(meaning.symbols) | {entry.get("layout") for entry in document["symbol"]}
        formers = ([other.name] if other.semantic else []) + list(source.get("former", ()))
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
        count = self._rename(others - {None, meaning.name}, meaning.kind, meaning.name, path)
        self.lines.append(
            f"merge {other.key} into {meaning.key}: {', '.join(joins)}{self._renames(count)}"
        )

    def _merge_files(self, meaning, path, other_path, op):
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
                entry = dict(entry)
                if semantic:
                    entry.pop("name", None)
                    entry["former"] = _union([reference], entry.get("former", []))
                symbols.append(entry)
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
        layouts = {entry.get("layout") for entry in symbols}
        if "home" in source:
            if document.get("home", source["home"]) != source["home"]:
                raise KbError(
                    f"{path.as_posix()} and {other_path.as_posix()} disagree on home", code=3
                )
            document["home"] = source["home"]
        if not semantic and home is not None and "home" not in document:
            if ("7mfk" if "7mfk" in layouts else min(layouts)) != home:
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
        count = self._rename(others - {None, own}, kind, own, path)
        self.lines.append(
            f"merge {name}/{kind} into {own}/{kind}: {other_path.as_posix()} "
            f"joins {path.as_posix()}{self._renames(count)}"
        )

    def _joining(self, meaning, named, layout, symbol):
        """The evidence of the candidate at the address of a symbol that the
        search from a symbol of the meaning finds on the symbol's layout."""
        return self._found(self._source(meaning, named, layout), symbol.key)

    def _found(self, source, key):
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
    def _entry_of(meaning, other, symbol, entry):
        """The entry of a symbol of `other` in the file of `meaning`: a named
        meaning keeps the name of the symbol in `other` as the first former
        reference."""
        if not meaning.semantic:
            return entry
        name = entry.pop("name", None)
        current = other.name if other.semantic else name or symbol.generated
        former = (
            [f"{current}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}"] if current else []
        )
        former = _union(former, entry.get("former", ()))
        if former:
            entry["former"] = former
        return entry

    @staticmethod
    def _absorb(document, source, layouts, meaning, formers, own, pair):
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

    def _store_index(self):
        """(paths, {name: set(paths)}) for the base entity files of the change,
        built once so batch renames and relocations read each untouched file at
        most once."""
        from kb import write

        if self._store_paths is None:
            paths = {path for _, _, path in write.store.files(self.root, self.model.overlay)}
            index = {}
            for path in paths:
                document = write.store.load(self.root, path, self.model.overlay)
                if document.get("retired") is True:
                    continue
                names_in_doc = set()
                _referenced_names(document, names_in_doc)
                for name in names_in_doc:
                    index.setdefault(name, set()).add(path)
            self._store_paths = paths
            self._store_ref_index = index
        return self._store_paths, self._store_ref_index

    def _rename(self, others, kind, target, own, *, keep_self_links=False):
        """Rewrite the references of the entity files to a name of `others` of
        `kind` as references to `target`, join the links that the rewrite
        makes equal, and return the count of rewritten references. A semantic
        rename keeps self-links; joining meanings drops non-base self-links."""
        from kb import write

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

    def _rewritten(self, value):
        """A value of an entity file with the references that the renames and
        merges of the change rewrite, as the files of the change state them."""
        for others, kind, target in self.rewrites:
            value, _ = renamed(value, others, kind, target)
        return value

    def _final_key(self, key):
        """The key of the meaning that holds `key` after the merges of the change."""
        while key in self.joined:
            key = self.joined[key]
        return key

    def _final_path(self, path):
        """The file that holds the entries of `path` after the change."""
        while path in self.moved:
            path = self.moved[path]
        return path

    @staticmethod
    def _renames(count):
        return f"; {count} reference{'' if count == 1 else 's'} rewritten" if count else ""

    def move(self, op):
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

    def _move_meaning(self, meaning, named, op):
        """Move a symbol into the meaning that `to` names: its entry leaves the
        file of its meaning and enters the file of the target, and the result
        must join it with the symbols of the target alone."""
        target, via = self.resolve(op["to"])
        old = self._ref(named)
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
        entry = {"layout": layout, "address": address}
        if target.semantic:
            name = target.name
            if generated:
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
        if generated and target.semantic:
            count += self._rename({generated}, kind, target.name, path)
        joined = {symbol.key for symbol in target.symbols.values()}
        apart = {symbol.key for symbol in meaning.symbols.values() if symbol is not named}

        def expect(result):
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

    def _release(self, meaning, symbol):
        """(generated name, former references, keys) of a symbol that leaves
        its meaning: its entry leaves the file of the meaning with its keys
        besides its place, names, evidence, level, and note, or else its row
        leaves `kb/names.csv`."""
        document = self._held(meaning)
        for entry in (document or {}).get("symbol", ()):
            if entry.get("layout") == symbol.layout:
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

    def rename(self, op):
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
        others = {meaning.name, *(symbol.generated for symbol in meaning.symbols.values())}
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
        former = _union(document.pop("former", []), [meaning.name] if meaning.semantic else [])
        former = [item for item in former if item != name]
        if former:
            document["former"] = former
        if target != path:
            self._remove(path)
            self.documents[target] = document
            self.moved[path] = target
        self.renamed[old] = f"{name}/{kind}"
        count = self._rename(others - {None, name}, kind, name, target, keep_self_links=True)
        self.lines.append(f"rename {old} to {name}/{kind}{self._renames(count)}")

    def _move_address(self, meaning, named, op):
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
        path, document = self.document(meaning)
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

    def _entry(self, meaning, document, symbol):
        """The entry of a symbol in the document of its meaning, the one entry
        of its layout, which an earlier operation of the change may have
        moved; the symbol of a registry enters the document."""
        for entry in document.get("symbol", ()):
            if entry.get("layout") == symbol.layout:
                return entry
        entry = self.adopt(meaning, symbol)
        document["symbol"] = [*document.get("symbol", ()), entry]
        return entry

    def _relocate(self, moves):
        """Rewrite the references of the entity files to a reference of
        `moves` {old: new} as references to its new one; returns their count."""
        from kb import write

        paths, index = self._store_index()
        parsed = [REFERENCE.fullmatch(old) for old in moves]
        if all(parsed):
            candidates = set(self.documents)
            for found in parsed:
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
