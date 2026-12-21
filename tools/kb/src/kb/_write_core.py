"""Core `Change` state, resolution, and entity/status/retirement operations for `kb.write`."""

from kb import match, refs, repo, store, vocab
from kb._write_helpers import (
    COMMANDS,
    ENTRY,
    FEATURE_TARGET_KEYS,
    MEANING_OWNED,
    REQUIRED,
    SEARCH,
    SYMBOL_KEYS,
    TARGET_KEYS,
    _bare,
    _candidate,
    _merged,
    _paths,
    _unset,
    checked,
    evidence_item,
    summary,
)
from kb.adapters import files as file_adapter
from kb.model import MEANING_REF, Meaning, Symbol, SymbolKey
from kb.repo import KbError


class _ChangeCoreMixin:
    def __init__(self, model, resolve, root=repo.ROOT):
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

    def resolve(self, text):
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

    def _symbols(self, meaning):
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
        document = self.documents.get(path, {})
        for entry in document.get("symbol", ()):
            layout = entry["layout"]
            if not new and layout in symbols:
                continue
            key = SymbolKey(layout, meaning.kind, int(entry["address"], 16))
            symbols[layout] = Symbol(
                key,
                props={name: value for name, value in entry.items() if name not in ENTRY},
                evidence=entry.get("evidence", []),
                sources={path.as_posix()},
                implicit=False,
                name=entry.get("name") or meaning.name,
                generated=entry.get("name"),
                former=tuple(entry.get("former", ())),
                meaning=meaning,
            )
        return symbols

    def _pending_symbol(self, key):
        """The held symbol at a location, including earlier batch bindings."""
        for meaning in (*self.new_meanings.values(), *self.bound_meanings.values()):
            symbol = self._symbols(meaning).get(key.layout)
            if symbol is not None and symbol.key == key:
                return symbol
        return self.model.symbols.get(key)

    def _pending_references(self, text):
        """Meaning and symbol references among the pending documents."""
        full = refs.FULL.fullmatch(text)
        location = refs.LOCATION.fullmatch(text)
        named = refs.NAMED.fullmatch(text)
        address = refs.ADDRESS.fullmatch(text)
        found, addressed = [], []
        for meaning in (*self.new_meanings.values(), *self.bound_meanings.values()):
            path = self._path(meaning)
            if path not in self.documents:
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
            if location or address:
                matched = location or address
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
    def _reference_names(meaning, symbols=None):
        from kb import write

        symbols = meaning.symbols if symbols is None else symbols
        return write.Change._names(meaning, symbols) | {
            former.partition("/")[0] for symbol in symbols.values() for former in symbol.former
        }

    # Operations ------------------------------------------------------------

    def rebase_reviews(self, op):
        from kb import reconciliation, write

        current = (
            write.compile.build(self.root, {**self.model.overlay, **self.texts()})
            if self.review_text is not None
            else self.model
        )
        text, lines = reconciliation.rebase_export(
            current, op["layout"], op["from_l0"], reasons_reviewed=op.get("reasons_reviewed", False)
        )
        if text is not None:
            self.review_text = text
        self.lines.extend(lines)

    def resolve_step(self, op):
        from kb import arithmetic

        ref = str(op["chain"]).strip()
        found = MEANING_REF.fullmatch(ref)
        if not found or found.group("kind") != "chain":
            raise KbError(f"resolve-step takes a chain ref <slug>/chain, not {ref!r}", code=2)
        slug = found.group("name")
        if ("chain", slug) not in self.model.entities:
            raise KbError(f"no chain {slug}/chain", code=5)
        order = op["order"]
        if type(order) is not int or order < 1:
            raise KbError(f"order {order!r} must be a positive integer", code=2)
        note = op["note"]
        if not isinstance(note, str) or not note.strip():
            raise KbError("resolve-step needs a non-empty arithmetic note", code=2)
        failure = arithmetic.Grammar(self.model.config).validate(note)
        if failure:
            raise KbError(f"{slug}/chain step {order}: invalid arithmetic note: {failure}", code=2)
        _, document = self.designed("chain", slug)
        steps = document.get("step") or []
        if order > len(steps):
            raise KbError(f"{slug}/chain has {len(steps)} steps, not {order}", code=2)
        step = steps[order - 1]
        held = step.get("research")
        if not isinstance(held, dict):
            raise KbError(f"{slug}/chain step {order} has no unresolved research record", code=3)
        expected_sha = op.get("step_sha256")
        if expected_sha is not None and held.get("step_sha256") != expected_sha:
            raise KbError(f"{slug}/chain step {order}: step_sha256 mismatch", code=3)
        step.pop("research")
        step["note"] = note
        self.resolved_steps.add((f"{slug}/chain", order))
        self.lines.append(f"resolve-step {slug}/chain step {order}")

    def run(self, op, number=None):
        """Apply one operation; errors name its position in a batch."""
        try:
            if not isinstance(op, dict) or op.get("cmd") not in COMMANDS:
                cmd = op.get("cmd") if isinstance(op, dict) else None
                raise KbError(f"cmd {cmd!r}; the commands are {', '.join(COMMANDS)}", code=2)
            cmd = op["cmd"]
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
        except KbError as error:
            if number is None:
                raise
            raise KbError(f"op {number}: {error}", code=error.code) from None

    def new(self, op):
        kind = op["kind"]
        if kind not in vocab.KINDS:
            raise KbError(f"kind {kind!r}; the kinds are {', '.join(vocab.KINDS)}", code=2)
        if (op.get("symbol") is None) == (op.get("slug") is None):
            raise KbError("new takes a symbol <layout>:<address> or a slug", code=2)
        if op.get("slug") is not None:
            self._new_entity(kind, op)
        else:
            self._new_meaning(kind, op)

    def _new_meaning(self, kind, op):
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
        entry = {"layout": layout, "address": f"{address:08x}"}
        name = op.get("name")
        if name is not None:
            self._semantic(name, kind)
        else:
            name = former.pop(0) if former else self._draw(key)
            entry["name"] = name
        path = store.path_of(kind, name)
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
            name,
            semantic=op.get("name") is not None,
            sources={path.as_posix()},
            name_sources=(path.as_posix(),) if op.get("name") is not None else (),
        )
        self.new_meanings[meaning.key] = meaning
        self.lines.append(
            f"new {name}/{kind}/{layout}-{address:08x}: "
            f"{'; '.join(summary(item) for item in evidence)}"
        )

    def _new_entity(self, kind, op):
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

    def set(self, op):
        keys, unset = op.get("keys") or {}, op.get("unset") or []
        if (
            not isinstance(keys, dict)
            or not isinstance(unset, list)
            or not all(isinstance(path, str) and path for path in unset)
        ):
            raise KbError("set takes keys as a table and unset as an array of dotted keys", code=2)
        if not keys and not unset:
            raise KbError("set needs keys or unset", code=2)
        written = _paths(keys)
        both = sorted(set(written) & set(unset))
        if both:
            raise KbError(f"set writes and unsets {', '.join(both)}", code=2)
        table, specs, subject, hint = self._settable(op["ref"], op.get("layout"), target_keys=keys)
        _bare(keys, subject)
        whole = isinstance(specs, str)
        for name in [path.split(".", 1)[0] for path in unset] + list(keys):
            refused = name == "retired" or (name == specs if whole else name not in specs)
            if refused:
                allowed = f"every key besides {specs}" if whole else ", ".join(specs)
                raise KbError(
                    f"set writes no {name} of {subject}; it writes {allowed}{hint}", code=2
                )
        for path in unset:
            _unset(table, path, subject)
        for name, value in keys.items():
            spec = None if whole else specs.get(name)
            table[name] = _merged(table.get(name), checked(spec, name, value))
        if op.get("layout") is not None:
            found_ref = MEANING_REF.fullmatch(str(op["ref"]).strip())
            if found_ref and found_ref.group("kind") == "feature":
                _, doc = self.designed("feature", found_ref.group("name"))
                target_layout = table.get("layout")
                if (
                    doc.get("catalog")
                    and target_layout is not None
                    and repo.has_l0(self.model.layouts.get(target_layout))
                ):
                    from kb import catalog

                    if catalog.is_default_planned(table):
                        kept = [entry for entry in doc.get("target", ()) if entry is not table]
                        if kept:
                            doc["target"] = kept
                        else:
                            doc.pop("target", None)
        if op.get("layout") is None and isinstance(table, dict) and table.get("ledger"):
            scale_cols = (
                ("unit", "units"),
                ("scale", "scale_expr"),
                ("to_raw", "to_byte"),
                ("scale_level", "scale_conf"),
            )
            for key_name, col_name in scale_cols:
                if key_name in keys and table.get(key_name):
                    for marker in table["ledger"]:
                        if marker.get("registry") in (
                            "findings",
                            "axes",
                        ) and col_name not in marker.get("fields", ()):
                            marker["fields"] = [*marker.get("fields", ()), col_name]
                elif key_name in unset:
                    for marker in table["ledger"]:
                        if col_name in marker.get("fields", ()):
                            marker["fields"] = [
                                field for field in marker["fields"] if field != col_name
                            ]
                        if key_name == "scale_level":
                            marker.pop("scale", None)
        if op.get("layout") == "7mfk" and "evidence" in keys and isinstance(table, dict):
            meaning, _ = self.resolve(op["ref"])
            _, doc = self.document(meaning)
            if doc.get("ledger"):
                ev_list = table.get("evidence") or ()
                for marker in doc["ledger"]:
                    for supports in ("identity", "scale"):
                        if supports in marker or (
                            supports == "scale" and marker.get("registry") in ("findings", "axes")
                        ):
                            matched = [
                                idx
                                for idx, item in enumerate(ev_list)
                                if item.get("supports", "identity") == supports
                            ]
                            if matched:
                                marker[supports] = matched
                            else:
                                marker.pop(supports, None)
        parts = [", ".join(sorted(written))] if written else []
        parts += [f"unset {', '.join(sorted(unset))}"] if unset else []
        self.lines.append(f"set {subject}: {'; '.join(parts)}")
        found = MEANING_REF.fullmatch(str(op["ref"]).strip())
        if (
            ("home" in keys or "home" in unset)
            and op.get("layout") is None
            and not (found and found.group("kind") in store.DESIGNED)
        ):
            meaning, named = self.resolve(op["ref"])
            if named is None and not meaning.semantic:
                self._follow_home(meaning)

    def _settable(self, text, layout, *, target_keys):
        """(table, specs, subject, hint) of a reference of `set`: a designed
        entity, the target of a feature on `layout`, a meaning, or the entry
        of the symbol that the reference or `layout` names."""
        found = MEANING_REF.fullmatch(str(text).strip())
        if found and found.group("kind") in store.DESIGNED:
            kind, slug = found.group("kind"), found.group("name")
            if (kind, slug) not in self.model.entities and (kind, slug) not in self.started:
                raise KbError(f"no designed entity {slug}/{kind}", code=5)
            _, document = self.designed(kind, slug)
            if layout is None and kind == "feature":
                return document, "target", f"{slug}/{kind}", ""
            if layout is None:
                return document, dict(store.DESIGNED[kind].keys), f"{slug}/{kind}", ""
            if kind != "feature":
                raise KbError(
                    f"a layout names a target of a feature; {slug}/{kind} is a {kind}", code=2
                )
            layout = self._layout(layout)
            targets = [
                entry for entry in document.get("target", ()) if entry.get("layout") == layout
            ]
            if not targets:
                if "status" in target_keys:
                    status = target_keys["status"]
                    if status not in vocab.TARGET_STATUSES:
                        raise KbError(
                            f"target status {status!r}; the statuses are "
                            f"{', '.join(vocab.TARGET_STATUSES)}",
                            code=2,
                        )
                    entry = {"layout": layout}
                elif (
                    document.get("catalog")
                    and target_keys
                    and repo.has_l0(self.model.layouts.get(layout))
                ):
                    entry = {"layout": layout, "status": "planned"}
                else:
                    raise KbError(f"{slug}/feature has no target on {layout}", code=5)
                document.setdefault("target", []).append(entry)
                targets = [entry]
            known = [
                *TARGET_KEYS[1:],
                *sorted(
                    (
                        {name for entry in document["target"] for name in entry}
                        | set(FEATURE_TARGET_KEYS.get(slug, ()))
                    )
                    - set(TARGET_KEYS)
                ),
            ]
            return (
                targets[0],
                {name: store.TARGET.spec(name) for name in known},
                f"{slug}/feature on {layout}",
                "; a new target key needs a declared key schema of the feature",
            )
        meaning, named = self.resolve(text)
        if layout is not None:
            layout = self._layout(layout)
            if named is not None and named.layout != layout:
                raise KbError(f"{self._ref(named)} lies on {named.layout}, not on {layout}", code=2)
            named = self._symbols(meaning).get(layout)
            if named is None:
                raise KbError(f"{meaning.key} has no symbol on {layout}", code=5)
        _, document = self.document(meaning)
        if named is None:
            return (
                document,
                {
                    name: spec
                    for name, spec in store.schema(meaning.kind).keys
                    if name not in MEANING_OWNED
                },
                meaning.key,
                "",
            )
        return self._entry(meaning, document, named), SYMBOL_KEYS, self._ref(named), ""

    def bind(self, op):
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
        path, document = self.document(meaning)
        name = meaning.name if meaning.semantic else self._draw(key)
        entry = {"layout": layout, "address": f"{address:08x}"}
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

    def absent(self, op):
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

    def unresolved(self, op):
        from kb import write

        meaning, named = self.resolve(op["meaning"])
        layout = self._layout(op["layout"])
        self._free(meaning, layout, replace=True)
        candidate = _candidate(op.get("candidate"), layout, op.get("note"))
        stated = [op.get(key) for key in SEARCH]
        if any(value is not None for value in stated):
            if any(value is None for value in stated):
                raise KbError("method, target, and count state a search together", code=2)
            method, target, count = stated
            if not write.checks.search_target(str(target)):
                raise KbError(
                    f"target {target!r} is neither a location nor a reference; a stated "
                    "search names the <layout>:<address> or the symbol or meaning "
                    "reference that it looked for",
                    code=2,
                )
            try:
                count = int(count)
            except ValueError:
                raise KbError(f"count {count!r} is no integer", code=2) from None
            if count == 1 and candidate is None:
                raise KbError(
                    "a search with one match states its candidate and, in the "
                    "note, why it cannot be bound",
                    code=2,
                )
        else:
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
            method, target, count = found.method, found.target, found.count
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
        found = f"candidate {candidate}" if candidate else f"{count} matches"
        self.lines.append(
            f"unresolved {meaning.key} on {layout}: {method} search of {target}, {found}"
        )

    def retire(self, op):
        """Mark an unused owned entity inactive while preserving its document."""
        from kb import retirement

        text = str(op["ref"]).strip()
        held = next(
            (
                record
                for record in retirement.records(self.model)
                if text == f"{record[1]}/{record[0]}"
            ),
            None,
        )
        if held is not None:
            self.lines.append(f"retire {text}: inactive; names remain reserved")
            return
        reference = MEANING_REF.fullmatch(text)
        entity_key = (reference["kind"], reference["name"]) if reference else None
        if entity_key in self.model.entities:
            subject = self.model.entities[entity_key]
            path, document = self.designed(*entity_key)
        else:
            subject, symbol = self.resolve(text)
            if symbol is not None:
                raise KbError("retire takes a whole meaning, not one layout symbol", code=2)
            path, document = self.document(subject)
        withdrawn = (
            retirement.ledger_withdrawal(self.model, subject, document, op["withdraw_ledger"])
            if op.get("withdraw_ledger")
            else ()
        )
        consumers = retirement.consumers(self.model, subject)
        if withdrawn:
            consumers = [
                item for item in consumers if item != "a ledger projection selects this meaning"
            ]
        if consumers:
            raise KbError(
                f"{subject.key}: retirement has consumers: " + "; ".join(consumers), code=3
            )
        if (
            document.get("ledger")
            and not withdrawn
            or any(entry.get("curated") for entry in document.get("symbol", ()))
        ):
            raise KbError(f"{subject.key}: generated selectors prevent retirement", code=3)
        document["retired"] = True
        key = subject.key

        def inactive(result):
            records = retirement.records(result)
            if not any(f"{name}/{kind}" == key for kind, name, _, _ in records):
                return f"{key}: retirement must retain the inactive owner"
            if any(meaning.key == key for meaning in result.meanings) or any(
                entity.key == key for entity in result.entities.values()
            ):
                return f"{key}: a retained source reconstructs the retired entity"

        self.expected.append(inactive)
        self.lines.append(f"retire {subject.key}: inactive; names remain reserved")
        if withdrawn:
            self.lines.append(
                "withdraw active ledger selectors: "
                + ", ".join(withdrawn)
                + "; their records remain in the inactive owner"
            )
