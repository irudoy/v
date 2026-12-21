"""Document I/O, home tracking, and argument validation methods for `kb.write.Change`."""

import difflib
import random
from pathlib import Path

from kb import names, refs, repo, store, vocab
from kb._write_helpers import PROSE
from kb.model import MEANING_REF
from kb.repo import KbError


class _ChangeDocsMixin:
    # Documents -------------------------------------------------------------

    def texts(self):
        """{repository path: text, or None for a file that leaves the store} of
        the files that the change rewrites."""
        from kb import write

        found = {}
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

    def diff(self, texts):
        """The unified diff of `texts` against the working tree."""
        out = []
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

    def _current(self, path):
        """The text of a file in the base of the change: the overlay of its
        model, or else the working tree; None for no file."""
        if path in self.model.overlay:
            return self.model.overlay[path]
        target = self.root / path
        return target.read_text(encoding="utf-8") if target.exists() else None

    def document(self, meaning):
        """(path, document) of the file of a meaning; a meaning without one
        starts a file with the entry of its home symbol."""
        self._gate(meaning)
        path = self._path(meaning)
        if path is None:
            path = store.path_of(meaning.kind, meaning.name)
            if path not in self.documents and self._current(path) is not None:
                raise KbError(f"{path.as_posix()} holds another meaning than {meaning.key}", code=3)
        if path not in self.documents:
            if self._current(path) is not None:
                self._open(path)
            else:
                self.documents[path] = {"symbol": [self.adopt(meaning, meaning.home_symbol)]}
        return path, self.documents[path]

    def _held(self, meaning):
        """The document of the file of a meaning, or None when neither the
        change nor the working tree holds one."""
        path = self._path(meaning) or store.path_of(meaning.kind, meaning.name)
        if path in self.documents or self._current(path) is not None:
            return self.document(meaning)[1]
        return None

    def _fresh(self, path):
        """Refuse the path of a new file that the store or the change holds."""
        if path in self.removed:
            raise KbError(f"{path.as_posix()} leaves the store in this change", code=3)
        if path in self.documents or self._current(path) is not None:
            raise KbError(f"{path.as_posix()} exists", code=3)

    def _gate(self, meaning):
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

    def _path(self, meaning):
        """The file of a meaning: the file of its name, or else its only file."""
        if self.new_meanings.get(meaning.key) is meaning:
            return store.path_of(meaning.kind, meaning.name)
        held = self.model.files.get((meaning.kind, meaning.name))
        if held is not None and held[0] is meaning:
            return Path(held[1])
        return next(
            (Path(src) for owner, src in self.model.files.values() if owner is meaning), None
        )

    def _file_of(self, text):
        """(meaning, symbol or None, path of its file or None) of a reference;
        `<name>/<kind>` of a meaning file names that file, so that the files of
        one meaning resolve apart."""
        found = MEANING_REF.fullmatch(str(text).strip())
        held = found and self.model.files.get((found.group("kind"), found.group("name")))
        if held and held[0] is not None:
            return held[0], None, Path(held[1])
        meaning, symbol = self.resolve(text)
        return meaning, symbol, self._path(meaning)

    def _open(self, path):
        """The document of an entity file of the change or the working tree."""
        from kb import write

        if path in self.removed:
            raise KbError(f"{path.as_posix()} leaves the store in this change", code=3)
        if path not in self.documents:
            self.documents[path] = write.store.load(self.root, path, self.model.overlay)
        return self.documents[path]

    def _remove(self, path):
        self.documents.pop(path, None)
        self.removed.add(path)

    def designed(self, kind, slug):
        """(path, document) of the file of a designed entity; an entity without
        one starts an empty file."""
        from kb import write

        path = store.path_of(kind, slug)
        if path not in self.documents:
            self.documents[path] = (
                {}
                if self._current(path) is None
                else write.store.load(self.root, path, self.model.overlay)
            )
        return path, self.documents[path]

    def adopt(self, meaning, symbol):
        """The entry of a symbol that a registry states; its row of
        `kb/names.csv` moves into the entry."""
        entry = {"layout": symbol.layout, "address": f"{symbol.address:08x}"}
        row = self.rows.pop((symbol.layout, symbol.kind, symbol.address), None)
        former = list(row.former) if row else []
        if row is not None:
            self.rows_changed = True
        if not meaning.semantic:
            entry["name"] = row.name if row else symbol.generated or self._draw()
        elif row is not None:
            former.insert(0, row.name)
        if former:
            entry["former"] = [
                f"{name}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}" for name in former
            ]
        return entry

    def _status(self, meaning, status):
        _, document = self.document(meaning)
        kept = [
            entry for entry in document.get("status", ()) if entry.get("layout") != status["layout"]
        ]
        document["status"] = kept + [status]

    @staticmethod
    def _keep_home(meaning, layouts, document):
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
    def _take_home(meaning, other, document, source):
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

    def _follow_home(self, meaning):
        """Move the file of an unnamed meaning to the generated name of its
        home symbol. The former file name stays the generated name of a symbol
        of the meaning, so its references keep naming the meaning."""
        path, document = self.document(meaning)
        names_map = {layout: symbol.generated for layout, symbol in meaning.symbols.items()}
        names_map.update(
            {
                entry.get("layout"): entry["name"]
                for entry in document.get("symbol", ())
                if entry.get("name")
            }
        )
        home = document.get("home") or (
            "7mfk" if "7mfk" in names_map else min(names_map, default=None)
        )
        name = names_map.get(home)
        target = store.path_of(meaning.kind, name) if name else None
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

    def _layout(self, text):
        return repo.layout(str(text), self.root, self.model.overlay).id

    def _location(self, text):
        found = refs.LOCATION.fullmatch(str(text).strip())
        if not found:
            raise KbError(f"{text!r} is not <layout>:<address>", code=2)
        return self._layout(found.group("layout")), int(found.group("address"), 16)

    def _free(self, meaning, layout, *, replace=False):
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

        def dropped(result):
            found = result.meaning_of(symbol.key)
            if found is None:
                return None
            return (
                f"{meaning.key} on {layout}: the compiled model keeps {old} in {found.key}; "
                f"`kb raw {old}` shows the registry rows that state it"
            )

        self.expected.append(dropped)
        self.lines.append(f"drop {old}: its evidence grounds no level")

    def _ungrounded(self, meaning, symbol):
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
            vocab.EVIDENCE_KINDS.get(item.get("kind"), ((), "code"))[1] is not None
            for item in symbol.evidence
        ):
            return False
        document = self._held(meaning) or {}
        return not any(
            entry.get("layout") in (None, symbol.layout) for entry in document.get("source", ())
        )

    def _source(self, meaning, named, layout):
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
    def _grammar(text):
        """Whether a text is a semantic name or a slug (section 5.1)."""
        return bool(vocab.SEMANTIC_NAME.fullmatch(text)) and 3 <= len(text) <= 48

    def _semantic(self, name, kind, own=None):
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
    def _names(meaning, symbols=None):
        """The names that references of files give a meaning: its name, the
        generated names of its symbols, and its other names."""
        symbols = meaning.symbols if symbols is None else symbols
        return {
            meaning.name,
            *(symbol.generated for symbol in symbols.values()),
            *(name for name, _, _ in meaning.other_names),
        } - {None}

    @staticmethod
    def _ref(symbol):
        return f"{symbol.name or '?'}/{symbol.kind}/{symbol.layout}-{symbol.address:08x}"

    def _draw(self, key):
        if self._taken is None:
            self._taken = names.Taken(names.reserved(self.model, self.model.names))
            self._domain = names.domain_dictionary(self.model, self.root)
        attempts = self.model.config.get("names", {}).get("attempts", 1000)
        return names.draw(self._taken, self._domain, attempts, random.Random(key.key))
