"""Link and ledger-selection operations (`link`, `set_link`, `unlink`, `select`) for `kb.write`."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import evidence_ref, store, vocab
from kb._write_docs import _ChangeBase
from kb._write_helpers import (
    LINK_CHOICE,
    LINK_JOINED,
    LINK_KEYS,
    LINK_LISTS,
    LINK_VOCABULARY,
    REFERENCE,
    _contained,
    _link_key,
    _listed,
    _retains,
    _selection,
    _selection_row,
    _union,
    _widen,
    checked,
    evidence_item,
    summary,
)
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Meaning, Model


def _ledger_dependencies(doc: Mapping[str, Any]) -> list[tuple[Any, Any, Any, Any]]:
    return [
        (
            marker.get("registry"),
            marker.get("order"),
            marker.get("binding"),
            copy.deepcopy(marker["dependency"]),
        )
        for marker in doc.get("ledger", ())
        if "dependency" in marker
    ]


class _ChangeLinksMixin(_ChangeBase):
    def link(self, op: Mapping[str, Any]) -> None:  # noqa: C901, PLR0912
        meaning, to, type_ = self._ends(op)
        owners, targets = vocab.LINK_TYPES[type_]
        if meaning.kind not in owners or to.kind not in targets:
            raise KbError(
                f"the {type_} type joins {'/'.join(owners)} to {'/'.join(targets)}, "
                f"not {meaning.kind} to {to.kind}",
                code=2,
            )
        keys = self._link_keys(op.get("keys"), tuple(LINK_KEYS))
        if type_ == "depends" and "role" not in keys:
            raise KbError("a depends link states its role", code=2)
        evidence = [evidence_item(item) for item in op.get("evidence") or ()]
        _, document = self.document(meaning)
        links = document.setdefault("link", [])
        entry: dict[str, Any] = {"type": type_, "to": to.key, **keys}
        held = next((link for link in links if self._same_link(link, entry, to)), None)
        if held is None:
            if evidence:
                entry["evidence"] = evidence
            _widen(entry)
            links.append(entry)
        else:
            if "layouts" in keys and "layouts" not in held:
                raise KbError(
                    f"the {type_} link of {meaning.key} to {to.key} has no layouts and "
                    "claims every layout where both ends have symbols; `kb set-link` "
                    "restricts it",
                    code=3,
                )
            added: dict[str, Any] = {}
            for name, value in keys.items():
                if name not in held:
                    added[name] = value
                elif name in LINK_JOINED:
                    joined = _union(_listed(held[name]), _listed(value))
                    if joined != _listed(held[name]):
                        added[name] = joined
                elif held[name] != value:
                    raise KbError(
                        f"the {type_} link of {meaning.key} to {to.key} holds {name} = "
                        f"{held[name]!r}; `kb unlink` removes it",
                        code=3,
                    )
            evidence = [item for item in evidence if item not in held.get("evidence", ())]
            if not added and not evidence:
                raise KbError(f"{meaning.key} has this {type_} link to {to.key}", code=3)
            held.update(added)
            if evidence:
                held["evidence"] = [*held.get("evidence", ()), *evidence]
            _widen(held)
        described = "; ".join(summary(item) for item in evidence) or "no evidence"
        self.lines.append(f"link {meaning.key} {type_} {to.key}: {described}")

    def _parse_set_link_args(
        self,
        op: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], list[str], bool]:
        if any(
            op.get(name) is not None and not isinstance(op[name], dict)
            for name in ("selector", "keys")
        ):
            raise KbError("set-link selector and keys are tables", code=2)
        selector = self._link_keys(op.get("selector"), LINK_CHOICE)
        if "slot" in selector and (not isinstance(selector["slot"], str) or not selector["slot"]):
            raise KbError("set-link slot is a nonempty string", code=2)
        if "offset" in selector and selector["offset"] < 0:
            raise KbError("set-link offset is nonnegative", code=2)
        allowed = tuple(key for key in LINK_KEYS if key not in LINK_CHOICE)
        archive = "evidence" in (op.get("keys") or {})
        if archive:
            if set(op["keys"]) != {"evidence"} or op.get("unset") not in (None, []):
                raise KbError("set-link archives evidence without other property changes", code=2)
            evidence = op["keys"]["evidence"]
            if not isinstance(evidence, list) or not evidence:
                raise KbError("set-link archives a nonempty evidence array", code=2)
            keys: dict[str, Any] = {"evidence": [evidence_item(item) for item in evidence]}
        else:
            keys = self._link_keys(op.get("keys"), allowed)
        unset = [] if op.get("unset") is None else op["unset"]
        if not isinstance(unset, list) or not all(
            isinstance(key, str) and key in allowed for key in unset
        ):
            raise KbError("set-link unsets only mutable property names", code=2)
        if len(set(unset)) != len(unset) or set(keys) & set(unset):
            raise KbError("set-link has repeated or conflicting unset keys", code=2)
        if not keys and not unset:
            raise KbError("set-link needs keys or unset", code=2)
        return selector, keys, unset, archive

    def _collect_set_link_claims(
        self,
        meaning: Meaning,
        to: Meaning,
        type_: str,
        held: Mapping[str, Any],
        *,
        archive: bool,
    ) -> tuple[
        dict[Path, dict[str, Any]],
        dict[Path, list[tuple[Any, Any, Any, Any]]],
        list[tuple[str, str, int, dict[str, Any]]],
        list[tuple[tuple[str, str, int, dict[str, Any]], Any]],
    ]:
        from kb import write  # noqa: PLC0415

        owned = {
            Path(src): write.store.load(self.root, Path(src), self.model.overlay)
            for owner, src in self.model.files.values()
            if owner is meaning or owner is to
        }
        selectors = {src: _ledger_dependencies(doc) for src, doc in owned.items()}
        claims: list[tuple[str, str, int, dict[str, Any]]] = []
        archive_claims: list[tuple[tuple[str, str, int, dict[str, Any]], Any]] = []
        for owner, src in self.model.files.values():
            if owner is not meaning and owner is not to:
                continue
            for marker in write.store.load(self.root, Path(src), self.model.overlay).get(
                "ledger", ()
            ):
                for item in marker.get("dependency", ()):
                    other = to if owner is meaning else meaning
                    end = "owner" if owner is meaning else "to"
                    if (
                        item.get("type") == type_
                        and item.get("end") == end
                        and self._final_key(self.resolve(item.get("to"))[0].key) == other.key
                        and item.get("offset", 0 if type_ == "base" else None)
                        == held.get("offset", 0 if type_ == "base" else None)
                    ):
                        claim = (
                            owner.key,
                            str(marker["registry"]),
                            int(marker["order"]),
                            copy.deepcopy(item),
                        )
                        if archive:
                            _, symbol, _, _ = _selection_row(self.model, *claim[:3])
                            projected = write.ledger_projection.dependency(self.model, symbol, item)
                            archive_claims.append((claim, projected))
                        else:
                            _selection(self.model, *claim)
                            claims.append(claim)
        return owned, selectors, claims, archive_claims

    def _validate_set_link_target(  # noqa: PLR0913, PLR0917
        self,
        meaning: Meaning,
        to: Meaning,
        path: Path,
        entry: Mapping[str, Any],
        keys: Mapping[str, Any],
        unset: list[str],
        *,
        archive: bool,
    ) -> dict[str, Any]:
        from kb import write  # noqa: PLC0415

        source = write.store.load(self.root, path, self.model.overlay)
        # A link of the working tree names its target as the earlier renames
        # and merges of the change rewrite it.
        original = [
            link
            for link in self._rewritten(source.get("link", []))
            if self._same_link(link, entry, to)
        ]
        if len(original) != 1:
            raise KbError(
                f"{meaning.key}: set-link needs one existing native relation; "
                f"found {len(original)}",
                code=3,
            )
        held_offset = original[0].get("offset")
        if held_offset is not None and (
            isinstance(held_offset, bool) or not isinstance(held_offset, int) or held_offset < 0
        ):
            raise KbError("set-link native offset is a nonnegative integer", code=3)
        document = self._open(path)
        selected = [link for link in document.get("link", ()) if self._same_link(link, entry, to)]
        if len(selected) != 1:
            raise KbError(
                f"{meaning.key}: set-link needs one current native relation; found {len(selected)}",
                code=3,
            )
        held = selected[0]
        if archive:
            if not evidence_ref.archive_equivalent(original[0], {**original[0], **keys}):
                raise KbError(
                    "set-link only replaces evidence refs with equivalent stock archive refs",
                    code=2,
                )
            if not evidence_ref.archive_equivalent(original[0], held):
                raise KbError(
                    f"{meaning.key}: set-link retains the original relation and evidence", code=3
                )
            if not evidence_ref.archive_equivalent(held, {**held, **keys}):
                raise KbError("set-link cannot restore or replace archived evidence", code=2)
        immutable = ("type", "to", "slot", "offset", "evidence")
        if not archive and (
            {key: held[key] for key in immutable if key in held}
            != {key: original[0][key] for key in immutable if key in original[0]}
        ):
            raise KbError(
                f"{meaning.key}: set-link retains the original identity and evidence", code=3
            )
        if any(key not in held for key in unset):
            missing = next(key for key in unset if key not in held)
            raise KbError(f"{meaning.key}: the selected link has no {missing}", code=3)
        return held

    def set_link(self, op: Mapping[str, Any]) -> None:  # noqa: C901
        """Replace mutable properties or archive equivalent evidence refs in place."""
        from kb import write  # noqa: PLC0415

        meaning, to, type_ = self._ends(op)
        selector, keys, unset, archive = self._parse_set_link_args(op)
        _, _, path = self._file_of(op["meaning"])
        if path is None or not any(
            owner is meaning and src is not None and Path(src) == path
            for owner, src in self.model.files.values()
        ):
            raise KbError(f"{meaning.key}: set-link needs an existing owned file", code=3)
        entry: dict[str, Any] = {"type": type_, "to": to.key, **selector}
        held = self._validate_set_link_target(
            meaning, to, path, entry, keys, unset, archive=archive
        )
        owned, selectors, claims, archive_claims = self._collect_set_link_claims(
            meaning, to, type_, held, archive=archive
        )
        for key in unset:
            del held[key]
        held.update(keys)
        expected = copy.deepcopy(held)

        def rewritten(
            claim: tuple[str, str, int, dict[str, Any]],
        ) -> tuple[str, str, int, dict[str, Any]]:
            key, registry, order, item = claim
            return str(self._rewritten(key)), registry, order, self._rewritten(item)

        def retained(result: Model) -> str | None:
            # The renames and merges of the whole change rewrite the expected
            # references and files; a later join of the link keeps the update
            # and may add list items.
            try:
                final = write.store.load(self.root, self._final_path(path), result.overlay)
                stated = self._rewritten(expected)
                found = [
                    link for link in final.get("link", ()) if _link_key(link) == _link_key(stated)
                ]
                if len(found) != 1 or not _retains(found[0], stated, unset):
                    return f"{meaning.key}: updated native link is not retained"
                for claim in claims:
                    _selection(result, *rewritten(claim))
                for claim, projected in archive_claims:
                    rewritten_claim = rewritten(claim)
                    _, symbol, _, _ = _selection_row(result, *rewritten_claim[:3])
                    if (
                        write.ledger_projection.dependency(result, symbol, rewritten_claim[3])
                        != projected
                    ):
                        return f"{meaning.key}: set-link does not retain ledger claims"
                for src, before in selectors.items():
                    current = write.store.load(self.root, self._final_path(src), result.overlay)
                    if not _contained(
                        [
                            (registry, order, binding, self._rewritten(item))
                            for registry, order, binding, item in before
                        ],
                        _ledger_dependencies(current),
                    ):
                        return f"{meaning.key}: set-link does not retain ledger dependencies"
                    if archive:
                        previous = self._rewritten(owned[src].get("link", []))
                        updated = current.get("link", [])
                        if len(previous) != len(updated) or any(
                            set(old) != set(new)
                            or not evidence_ref.archive_equivalent(
                                {**old, "evidence": old.get("evidence", [])},
                                {**new, "evidence": new.get("evidence", [])},
                            )
                            for old, new in zip(previous, updated, strict=True)
                        ):
                            return f"{meaning.key}: set-link does not retain native relations"
            except (KbError, OSError, TypeError, AttributeError, KeyError):
                return f"{meaning.key}: set-link does not retain its owned documents"
            return None

        self.expected.append(retained)
        self.lines.append(f"set-link {meaning.key} {type_} {to.key}")

    def unlink(self, op: Mapping[str, Any]) -> None:
        meaning, to, type_ = self._ends(op)
        keys = self._link_keys(op.get("keys"), LINK_CHOICE)
        document = self._held(meaning) or {}
        links = document.get("link", [])
        found = [
            link
            for link in links
            if self._same_link(link, {"type": type_, **keys}, to, keys=tuple(keys))
        ]
        if not found:
            stated = sorted(
                {
                    src
                    for link in meaning.links
                    if link.type == type_ and link.to is to
                    for src in link.sources
                    if not src.startswith(f"{store.TREE.as_posix()}/")
                }
            )
            if stated:
                raise KbError(
                    f"{', '.join(stated)} states the {type_} link of {meaning.key} to "
                    f"{to.key}; a registry owns its facts until its conversion",
                    code=3,
                )
            raise KbError(f"{meaning.key} has no {type_} link to {to.key}", code=5)
        if len(found) > 1:
            choices = "; ".join(
                ", ".join(f"{name} = {link[name]!r}" for name in LINK_CHOICE if name in link)
                or "no slot or offset"
                for link in found
            )
            raise KbError(
                f"{meaning.key} has {len(found)} {type_} links to {to.key} ({choices}); "
                "slot or offset chooses one",
                code=4,
            )
        document["link"] = [link for link in links if link is not found[0]]
        self._unselect_link(meaning, to, found[0])
        self.lines.append(f"unlink {meaning.key} {type_} {to.key}")

    def _unselect_link(
        self,
        meaning: Meaning,
        to: Meaning,
        removed: Mapping[str, Any],
    ) -> None:
        """Remove ledger selectors of this relation at both claiming ends."""
        type_ = removed["type"]
        offset = removed.get("offset", 0) if type_ == "base" else None
        for subject, other, end in ((meaning, to, "owner"), (to, meaning, "to")):
            document = self._held(subject)
            if document is None:
                continue
            for marker in document.get("ledger", ()):
                marker["dependency"] = [
                    item
                    for item in marker.get("dependency", ())
                    if not (
                        item.get("end") == end
                        and self._same_link(item, {"type": type_}, other, keys=())
                        and (item.get("offset", 0) if type_ == "base" else None) == offset
                    )
                ]
                if subject is meaning and type_ == "reader" and removed.get("role") == "accessor":
                    marker["fields"] = [
                        field for field in marker.get("fields", ()) if field != "accessor"
                    ]

    def select(self, op: Mapping[str, Any]) -> None:  # noqa: C901
        from kb import write  # noqa: PLC0415

        registry, order = op["registry"], op["order"]
        if not isinstance(registry, str) or registry not in write.ledger_projection.HEADERS:
            raise KbError(f"invalid ledger registry {registry!r}", code=2)
        if isinstance(order, bool) or not isinstance(order, int) or order < 0:
            raise KbError("a ledger order is a nonnegative integer", code=2)
        item = checked(store.LEDGER_DEPENDENCY, "dependency", op["dependency"])
        required = ("role", "to", "type", "end", "relies", "supports")
        if any(not isinstance(item.get(key), str) or not item[key] for key in required):
            raise KbError(
                "dependency needs string role, to, type, end, relies, and supports", code=2
            )
        if (
            ("link_role" in item and not isinstance(item["link_role"], str))
            or (
                "offset_text" in item
                and (not isinstance(item["offset_text"], str) or "offset" not in item)
            )
            or ("offset" in item and item["offset"] < 0)
        ):
            raise KbError("invalid dependency link_role or offset spelling", code=2)
        meaning, _ = self.resolve(op["meaning"])
        to, _ = self.resolve(item["to"])
        self._gate(meaning)
        self._gate(to)
        item["to"] = to.key
        _, _, original_path, _ = _selection_row(self.model, meaning.key, registry, order)
        texts = self.texts()
        current = (
            write.compile.build(self.root, {**self.model.overlay, **texts}) if texts else self.model
        )
        path, marker = _selection(current, meaning.key, registry, order, item)
        if path != original_path:
            raise KbError(f"{meaning.key}: ledger row changes its owned file", code=3)
        selected = marker.get("dependency", ())

        def identity(entry: Mapping[str, Any]) -> tuple[Any, ...]:
            return (
                *(entry.get(key) for key in ("role", "to", "type", "end", "link_role")),
                entry.get("offset", 0) if entry.get("type") == "base" else entry.get("offset"),
            )

        same = [entry for entry in selected if identity(entry) == identity(item)]
        if same and (len(same) != 1 or same[0] != item):
            raise KbError(f"{meaning.key}: incompatible or duplicate ledger dependency", code=3)
        if not same:
            document = self._open(path)
            [held] = [
                entry
                for entry in document.get("ledger", ())
                if entry.get("registry") == registry and entry.get("order") == order
            ]
            held["dependency"] = [*held.get("dependency", ()), item]

        def retained(result: Model) -> str | None:
            try:
                final_path, final = _selection(result, meaning.key, registry, order, item)
                same = [
                    entry
                    for entry in final.get("dependency", ())
                    if identity(entry) == identity(item)
                ]
                if final_path != original_path or same != [item]:
                    return f"{meaning.key}: selected ledger dependency is not retained"
            except KbError as error:
                return str(error)
            return None

        self.expected.append(retained)
        self.lines.append(f"select {meaning.key} {registry} {order}")

    def _ends(self, op: Mapping[str, Any]) -> tuple[Meaning, Meaning, str]:
        """(meaning, to, type) of a link operation."""
        meaning, _ = self.resolve(op["meaning"])
        to, _ = self.resolve(op["to"])
        type_ = op["type"]
        if not isinstance(type_, str) or type_ not in vocab.LINK_TYPES:
            raise KbError(
                f"link type {type_!r}; the types are {', '.join(vocab.LINK_TYPES)}", code=2
            )
        if to is meaning and type_ != "base":
            raise KbError(
                f"{op['meaning']} and {op['to']} name {meaning.key}; a link joins two meanings",
                code=2,
            )
        self._gate(meaning)
        self._gate(to)
        return meaning, to, type_

    def _link_keys(self, keys: object, allowed: Sequence[str]) -> dict[str, Any]:
        """Checked keys of a link among `allowed`; exit code 2 for another key
        or a value against its schema or vocabulary."""
        keys_map = keys or {}
        if not isinstance(keys_map, dict):
            raise KbError("the keys of a link are a table", code=2)
        found: dict[str, Any] = {}
        for name, raw_value in keys_map.items():
            if name not in allowed:
                raise KbError(
                    f"a link takes no {name} here; the keys are {', '.join(allowed)}", code=2
                )
            value = checked(LINK_KEYS[name], name, raw_value)
            if name in LINK_LISTS and not isinstance(value, list):
                raise KbError(f"{name} is an array", code=2)
            if name in LINK_VOCABULARY:
                # `supports` and `reverse_supports` join into arrays, and the
                # dependency of `relies` is one value.
                for item in value if isinstance(value, list) and name in LINK_JOINED else [value]:
                    if item not in LINK_VOCABULARY[name]:
                        raise KbError(
                            f"{name} {item!r}; the values are {', '.join(LINK_VOCABULARY[name])}",
                            code=2,
                        )
            if name == "layouts":
                value = [self._layout(item) for item in value]
            found[name] = value
        return found

    def _same_link(
        self,
        link: Mapping[str, Any],
        entry: Mapping[str, Any],
        to: Meaning,
        keys: tuple[str, ...] = LINK_CHOICE,
    ) -> bool:
        """Whether a link of a file has the type and the keys of `entry` and
        names the meaning `to`: by its name, a generated name of one of its
        symbols, or one of its other names."""
        found = REFERENCE.fullmatch(str(link.get("to")))
        return bool(
            link.get("type") == entry["type"]
            and found is not None
            and found.group("kind") == to.kind
            and found.group("name") in self._names(to)
            and all(link.get(name) == entry.get(name) for name in keys)
        )
