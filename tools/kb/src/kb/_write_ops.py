"""`set`, `retire`, `rebase-reviews`, and `resolve-step` operations for `kb.write.Change`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kb import repo, store, vocab
from kb._write_docs import _ChangeBase
from kb._write_helpers import (
    FEATURE_TARGET_KEYS,
    MEANING_OWNED,
    SYMBOL_KEYS,
    TARGET_KEYS,
    _bare,
    _merged,
    _paths,
    _unset,
    checked,
)
from kb.model import MEANING_REF
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kb.model import Model


class _ChangeOpsMixin(_ChangeBase):
    def rebase_reviews(self, op: Mapping[str, Any]) -> None:
        from kb import reconciliation, write  # noqa: PLC0415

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

    def resolve_step(self, op: Mapping[str, Any]) -> None:
        from kb import arithmetic  # noqa: PLC0415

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
        if failure is not None and failure:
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

    def _prune_default_catalog_target(
        self,
        op: Mapping[str, Any],
        table: dict[str, Any],
    ) -> None:
        found_ref = MEANING_REF.fullmatch(str(op["ref"]).strip())
        if not found_ref or found_ref.group("kind") != "feature":
            return
        _, doc = self.designed("feature", found_ref.group("name"))
        target_layout = table.get("layout")
        if (
            doc.get("catalog")
            and target_layout is not None
            and repo.has_l0(self.model.layouts.get(target_layout))
        ):
            from kb import catalog  # noqa: PLC0415

            if catalog.is_default_planned(table):
                kept = [entry for entry in doc.get("target", ()) if entry is not table]
                if kept:
                    doc["target"] = kept
                else:
                    doc.pop("target", None)

    @staticmethod
    def _sync_ledger_scale_markers(
        table: dict[str, Any],
        keys: Mapping[str, Any],
        unset: list[str],
    ) -> None:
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

    def _sync_ledger_evidence_markers(
        self,
        op: Mapping[str, Any],
        table: dict[str, Any],
    ) -> None:
        meaning, _ = self.resolve(op["ref"])
        _, doc = self.document(meaning)
        if not doc.get("ledger"):
            return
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

    def set(self, op: Mapping[str, Any]) -> None:  # noqa: C901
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
            spec = None if isinstance(specs, str) else specs.get(name)
            table[name] = _merged(table.get(name), checked(spec, name, value))
        if op.get("layout") is not None:
            self._prune_default_catalog_target(op, table)
        if op.get("layout") is None and table.get("ledger"):
            self._sync_ledger_scale_markers(table, keys, unset)
        if op.get("layout") == "7mfk" and "evidence" in keys:
            self._sync_ledger_evidence_markers(op, table)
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

    def _designed_settable(
        self,
        kind: str,
        slug: str,
        layout: str | None,
        target_keys: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any] | str, str, str]:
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
        targets = [entry for entry in document.get("target", ()) if entry.get("layout") == layout]
        if not targets:
            if "status" in target_keys:
                status = target_keys["status"]
                if status not in vocab.TARGET_STATUSES:
                    raise KbError(
                        f"target status {status!r}; the statuses are "
                        f"{', '.join(vocab.TARGET_STATUSES)}",
                        code=2,
                    )
                entry: dict[str, Any] = {"layout": layout}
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

    def _settable(
        self,
        text: str,
        layout: str | None,
        *,
        target_keys: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any] | str, str, str]:
        """(table, specs, subject, hint) of a reference of `set`: a designed
        entity, the target of a feature on `layout`, a meaning, or the entry
        of the symbol that the reference or `layout` names."""
        found = MEANING_REF.fullmatch(str(text).strip())
        if found and found.group("kind") in store.DESIGNED:
            return self._designed_settable(
                found.group("kind"), found.group("name"), layout, target_keys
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

    def retire(self, op: Mapping[str, Any]) -> None:  # noqa: C901
        """Mark an unused owned entity inactive while preserving its document."""
        from kb import retirement  # noqa: PLC0415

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
        entity_key = (reference["kind"], reference["name"]) if reference is not None else None
        subject: Any
        if entity_key is not None and entity_key in self.model.entities:
            subject = self.model.entities[entity_key]
            _, document = self.designed(*entity_key)
        else:
            subject, symbol = self.resolve(text)
            if symbol is not None:
                raise KbError("retire takes a whole meaning, not one layout symbol", code=2)
            _, document = self.document(subject)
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
        if (document.get("ledger") and not withdrawn) or any(
            entry.get("curated") for entry in document.get("symbol", ())
        ):
            raise KbError(f"{subject.key}: generated selectors prevent retirement", code=3)
        document["retired"] = True
        key = str(subject.key)

        def inactive(result: Model) -> str | None:
            records = retirement.records(result)
            if not any(f"{name}/{kind}" == key for kind, name, _, _ in records):
                return f"{key}: retirement must retain the inactive owner"
            if any(meaning.key == key for meaning in result.meanings) or any(
                entity.key == key for entity in result.entities.values()
            ):
                return f"{key}: a retained source reconstructs the retired entity"
            return None

        self.expected.append(inactive)
        self.lines.append(f"retire {subject.key}: inactive; names remain reserved")
        if withdrawn:
            self.lines.append(
                "withdraw active ledger selectors: "
                + ", ".join(withdrawn)
                + "; their records remain in the inactive owner"
            )
