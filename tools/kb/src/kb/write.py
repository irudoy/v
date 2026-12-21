"""Canonical native writer with locked validation and supported batch operations.

Historical evidence is retained as data. Stock-proof publication and
qualification operations belong to the local archive.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import tomllib
from typing import TYPE_CHECKING, Any, cast

from kb import (
    checks,
    compile,  # noqa: A004
    graph,
    ledger_projection,  # noqa: F401
    lock,
    match,
    publication,
    refs,
    repo,
    store,
)
from kb._write_core import _ChangeCoreMixin
from kb._write_docs import _ChangeDocsMixin
from kb._write_helpers import (  # noqa: F401
    CITATION,
    COMMANDS,
    ENTRY,
    ENTRY_OWNED,
    FEATURE_TARGET_KEYS,
    FUNCTION_ANCHOR,
    JOINED,
    LINK_CHOICE,
    LINK_JOINED,
    LINK_KEYS,
    LINK_LISTS,
    LINK_VOCABULARY,
    MEANING_OWNED,
    PROSE,
    REFERENCE,
    REGISTRIES,
    REQUIRED,
    SEARCH,
    SYMBOL_KEYS,
    TARGET_KEYS,
    _addresses,
    _bare,
    _candidate,
    _contained,
    _link_key,
    _listed,
    _merged,
    _paths,
    _referenced_names,
    _retains,
    _selection,
    _selection_row,
    _source_text,
    _union,
    _unset,
    _widen,
    checked,
    evidence_item,
    joined_links,
    joined_sources,
    parse_assignments,
    parse_evidence,
    read_batch,
    relocated,
    renamed,
    summary,
)
from kb._write_links import _ChangeLinksMixin
from kb._write_merge import _ChangeMergeMixin
from kb.allocation import allocation_phase
from kb.model import SymbolKey
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from kb.model import Issue, Meaning, Model, Symbol


def model_resolver(model: Model) -> Callable[[str], tuple[Meaning, Symbol | None]]:
    """A resolver over the model alone: a meaning key `<name>/<kind>` or a
    location `<layout>:<address>`, for callers without a graph."""
    meanings = {meaning.key: meaning for meaning in model.meanings}

    def resolve(text: str) -> tuple[Meaning, Symbol | None]:
        place = refs.LOCATION.fullmatch(text)
        if place:
            found = [
                symbol
                for key, symbol in model.symbols.items()
                if key.layout == place.group("layout")
                and key.address == int(place.group("address"), 16)
                and symbol.meaning is not None
            ]
            if len(found) > 1:
                raise KbError(f"{text!r} names {len(found)} symbols", code=4)
            if found:
                meaning = found[0].meaning
                assert meaning is not None  # noqa: S101
                return meaning, found[0]
        elif text in meanings:
            return meanings[text], None
        raise KbError(f"no meaning {text!r}", code=5)

    return resolve


def graph_resolver(
    session: Any,  # noqa: ANN401
    model: Model,
    root: Path = repo.ROOT,
    log: Callable[[str], object] = print,
) -> Callable[[str], tuple[Meaning, Symbol | None]]:
    """A resolver by the references of section 5.2 on a graph that the model
    loaded: (meaning, symbol, or None for a meaning reference)."""
    meanings = {meaning.key: meaning for meaning in model.meanings}

    def resolve(text: str) -> tuple[Meaning, Symbol | None]:
        ref = refs.resolve(session, text, root=root)
        if ref.note is not None and ref.note:
            log(f"{text}: {ref.note}")
        if ref.kind == "symbol":
            assert ref.layout is not None  # noqa: S101
            assert ref.node is not None  # noqa: S101
            assert ref.address is not None  # noqa: S101
            symbol = model.symbols.get(SymbolKey(ref.layout, ref.node["kind"], ref.address))
            if symbol is not None and symbol.meaning is not None:
                return symbol.meaning, symbol
        elif ref.kind == "meaning" and ref.node is not None and ref.node["key"] in meanings:
            return meanings[ref.node["key"]], None
        elif ref.kind == "entity":
            raise KbError(f"{ref.text} is a designed entity, not a meaning", code=2)
        raise KbError(f"{text!r} names no meaning", code=5)

    return resolve


class Change(_ChangeCoreMixin, _ChangeLinksMixin, _ChangeMergeMixin, _ChangeDocsMixin):
    """The documents that operations edit over the model of the working tree,
    and one line per operation."""


@allocation_phase
def _issues(model: Model) -> dict[tuple[str, str, str], Issue]:
    """Current model checks and retained review issues without proof plugins."""
    found: dict[tuple[str, str, str], Issue] = {}
    with match.verification_cache(model):
        for check in checks.CHECKS.values():
            for issue in check(model):
                found.setdefault((issue.check, issue.subject, issue.message), issue)
        for section, issues in checks.audit(model, ("disagreements", "chain-notes")).items():
            for issue in issues:
                found.setdefault((section, issue.subject, issue.message), issue)
    return found


def _base(root: Path) -> Model:
    """The model of the working tree with the digest of the inputs of its
    checks before it compiles (`kb.passes.checked`). A tree whose check
    inputs do not read gives no digest, and the issues of its model keep
    no record; its compilation reports what it lacks."""
    from kb import passes  # noqa: PLC0415

    try:
        checked_digest = passes.checked(root)
    except (OSError, ValueError, KbError):
        checked_digest = None
    base = compile.build(root)
    if checked_digest is not None:
        base.checked = checked_digest
    return base


def _base_issues(model: Model) -> dict[tuple[str, str, str], Issue]:
    """`_issues` of a base model; those of the working tree come from the
    record of the inputs of its checks (`kb.passes.issues`)."""
    checked_digest = getattr(model, "checked", None)
    if checked_digest is None or model.overlay:
        return _issues(model)
    from kb import passes  # noqa: PLC0415

    return cast("dict[tuple[str, str, str], Issue]", passes.issues(model, checked_digest, _issues))


def refusals(base: Model, result: Model) -> list[Issue]:
    """The issues of the model checks and the registry disagreements of
    `result` that `base` lacks."""
    before, after = _base_issues(base), _issues(result)
    return [issue for key, issue in sorted(after.items()) if key not in before]


def plan(  # noqa: PLR0913
    ops: Sequence[Mapping[str, Any]],
    base: Model,
    resolve: Callable[[str], tuple[Meaning, Symbol | None]],
    root: Path = repo.ROOT,
    census: bool = True,  # noqa: FBT001, FBT002
    *,
    strict: bool = False,
) -> tuple[Change, dict[Path, str | None], Model]:
    """Plan supported native operations and refuse new issues before writing.
    With `strict`, all issues of the result refuse the change. With `census`
    false, the `census` issues of the result do not refuse the
    change: they are the census files that the L0 export of the registries
    of the change adds (`registries`)."""
    if any(isinstance(op, dict) and op.get("cmd") == "rebase-reviews" for op in ops) and not all(
        isinstance(op, dict) and op.get("cmd") == "rebase-reviews" for op in ops
    ):
        raise KbError("run review rebasing separately from native fact edits", code=2)
    change = Change(base, resolve, root)
    for number, op in enumerate(ops, 1):
        change.run(op, number if len(ops) > 1 else None)
    texts = change.texts()
    result = compile.build(root, {**base.overlay, **texts})
    from kb import reconciliation  # noqa: PLC0415

    # No later operation names a meaning that a join or a rename takes out of
    # the change, so the two maps share no key and a claim follows both.
    replaced = {**change.joined, **change.renamed}
    owner_text = (
        reconciliation.rebase(base, result, replaced)
        if replaced
        or any(
            op["cmd"] == "unlink"
            or (op["cmd"] == "set-link" and "evidence" in (op.get("keys") or {}))
            for op in ops
        )
        else None
    )
    if owner_text is not None:
        texts[repo.OWNER_CONFIG] = owner_text
        result = compile.build(root, {**base.overlay, **texts})
    issues = _issues(result).values() if strict else refusals(base, result)
    refused = [issue for issue in issues if census or issue.check != "census"]
    unmet = [
        message
        for expected in change.expected
        for message in [expected(result)]
        if message is not None and message
    ]
    from kb import research, retirement  # noqa: PLC0415

    unmet += research.preservation(base, result, resolved=frozenset(change.resolved_steps))
    unmet += retirement.preserved(base, result)
    if refused or unmet:
        parts = [f"adds {len(refused)} issues"] if refused else []
        parts += [f"contradicts {len(unmet)} of its operations"] if unmet else []
        lines = [f"the change {' and '.join(parts)}; nothing is written"]
        lines += [
            f"  {issue.check}: {issue.path}: {issue.subject}: {issue.message}" for issue in refused
        ]
        lines += [f"  {message}" for message in unmet]
        raise KbError("\n".join(lines), code=3)
    return change, texts, result


def _source_only(ops: Sequence[Mapping[str, Any]]) -> str | None:
    for cmd in ("rebase-reviews", "retire"):
        if ops and all(
            isinstance(op, dict)
            and op.get("cmd") == cmd
            and (cmd != "retire" or op.get("withdraw_ledger"))
            for op in ops
        ):
            return cmd
    return None


def _plan_source_only(
    source_only: str,
    ops: Sequence[Mapping[str, Any]],
    root: Path,
    *,
    census: bool,
) -> tuple[Change, dict[Path, str | None], Model]:
    from kb import fingerprint, l0  # noqa: PLC0415

    before = fingerprint.compute(root)
    base = _base(root)
    change, texts, result = plan(ops, base, model_resolver(base), root, census=census)
    if source_only == "rebase-reviews":
        layouts = {str(op["layout"]) for op in ops}
    else:
        from kb import retirement  # noqa: PLC0415

        owned: dict[str, set[str]] = {
            meaning.key: set(meaning.symbols) for meaning in base.meanings
        }
        owned.update(
            {
                f"{name}/{kind}": {item["layout"] for item in document.get("symbol", ())}
                for kind, name, document, _ in retirement.records(base)
            }
        )
        layouts = set().union(*(owned[str(op["ref"]).strip()] for op in ops))
    base_layouts = getattr(base, "layouts", {})
    l0_layouts = sorted(layout for layout in layouts if repo.has_l0(base_layouts.get(layout)))
    failures = l0.check_all(root, only=l0_layouts) if l0_layouts else []
    if failures:
        raise KbError(
            "source-only write requires valid L0:\n" + "\n".join(map(str, failures)), code=3
        )
    if fingerprint.compute(root) != before:
        raise KbError("the sources change during source-only planning; nothing is written", code=6)
    return change, texts, result


def _planned(
    ops: Sequence[Mapping[str, Any]],
    root: Path,
    log: Callable[[str], object],
    census: bool = True,  # noqa: FBT001, FBT002
) -> tuple[Change, dict[Path, str | None], Model]:
    """`plan` of a native batch under the lock that the caller holds."""
    match.reset_indexes()
    source_only = _source_only(ops)
    if source_only is not None:
        return _plan_source_only(source_only, ops, root, census=census)
    if pending := pending_censuses(root):
        # The graph loads no census that its registry lacks, so the batch
        # whose L0 export added them plans over the model; the graph loads
        # them with the model of the written batch.
        base = _base(root)
        change, texts, result = plan(ops, base, model_resolver(base), root, census=census)
        from kb.adapters import interp  # noqa: PLC0415

        _require_pending_censuses(pending, interp.render_registries(result), result.config)
        return change, texts, result
    with graph.fresh(root, log=log, held=True) as session:
        base = _base(root)
        resolve = graph_resolver(session, base, root, log)
        if census:
            return plan(ops, base, resolve, root, census=census)
        # A pending census switches the writer to the graph-free resolver.
        fallback = model_resolver(base)
        model_resolvable = True

        def resolve_for_export(text: str) -> tuple[Meaning, Symbol | None]:
            nonlocal model_resolvable
            if not model_resolvable:
                return resolve(text)
            expected: tuple[Meaning, Symbol | None] | int
            try:
                expected = fallback(text)
            except KbError as error:
                expected = error.code
            try:
                found = resolve(text)
            except KbError as error:
                model_resolvable = expected == error.code
                raise
            model_resolvable = expected == found
            return found

        change, texts, result = plan(ops, base, resolve_for_export, root, census=False)
        change.model_resolvable = model_resolvable
        return change, texts, result


def pending_censuses(root: Path = repo.ROOT) -> dict[str, list[str]]:
    """{layout: kernels} of the censuses that the L0 manifest of a layout holds
    and the tracked registry of the layout does not plan: the L0 export by a
    batch (`kb.l0.export` with a batch) precedes the write of the batch."""
    from kb import l0  # noqa: PLC0415

    found: dict[str, list[str]] = {}
    for layout in sorted(repo.config(root).get("l0", {}).get("census", {})):
        manifest = root / repo.L0 / layout / l0.MANIFEST
        if not manifest.is_file():
            continue
        held = tomllib.loads(manifest.read_text(encoding="utf-8")).get("census", {})
        extra = sorted(set(held.get("kernels", ())) - set(l0.census(layout, root).kernels))
        if extra:
            found[layout] = extra
    return found


def _require_pending_censuses(
    pending: Mapping[str, Sequence[str]],
    registries_map: Mapping[str, str],
    config: Mapping[str, Any],
) -> None:
    """The planned registries include every census exported ahead of its batch."""
    from kb import l0  # noqa: PLC0415

    left: list[tuple[str, str]] = []
    for layout, kernels in pending.items():
        path = config["l0"]["census"][layout]["interp"]
        planned = {
            f"{int(row['kernel'], 16):08x}"
            for row in csv.DictReader(io.StringIO(registries_map[path]))
            if row["kernel"]
        }
        left.extend((layout, kernel) for kernel in kernels if kernel not in planned)
    if left:
        raise KbError(
            "the change does not plan the census that L0 holds; nothing is "
            "written\n"
            + "\n".join(
                f"  the L0 of {layout} holds {l0.Census.file(kernel)}, which no "
                f"registry row of the change plans; the change of its L0 export "
                f"comes first"
                for layout, kernel in left
            ),
            code=3,
        )


def apply(
    ops: Sequence[Mapping[str, Any]],
    root: Path = repo.ROOT,
    dry_run: bool = False,  # noqa: FBT001, FBT002
    log: Callable[[str], object] = print,
) -> tuple[Change, dict[Path, str | None]]:
    """Validate and apply a native batch under the lock; a dry run writes nothing."""
    with lock.held(root):
        change, texts, result = _planned(ops, root, log)
        if not dry_run and texts:
            with publication.transaction(root, texts):
                store.write(root, texts)
                compile.cached.cache_clear()
                graph.sync_held(root, False, log, result)  # noqa: FBT003
    return change, texts


def registries(
    ops: Sequence[Mapping[str, Any]],
    root: Path = repo.ROOT,
    log: Callable[[str], object] = print,
) -> dict[str, str]:
    """{path: text} of the interpolation registries of the model that a native
    batch makes, planned as `apply` plans it with `dry_run`; nothing is
    written. The `census` issues of the change do not refuse it: the L0
    export by these registries adds the census files that they name
    (`kb.l0.export` with a batch). Every other new issue refuses it.

    `.kb/cache/registries.json` binds the registries to the batch, the stated
    plan inputs, and the files discovered while checking evidence. Census
    outputs that the plan does not read can change between exports."""
    from kb import fingerprint, passes  # noqa: PLC0415
    from kb.adapters import interp  # noqa: PLC0415

    with lock.held(root):
        if _source_only(ops) is not None:
            _, _, result = _planned(ops, root, log, census=False)
            return dict(interp.render_registries(result))

        pending = pending_censuses(root)
        batch = hashlib.sha256(json.dumps(ops, sort_keys=True, default=str).encode()).hexdigest()
        path = root / REGISTRIES
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = {}
        inputs = passes.Passes(root)
        before = passes.registry_sources(inputs)
        if (
            isinstance(cached, dict)
            and cached.get("batch") == batch
            and isinstance(cached.get("read"), list)
            and isinstance(cached.get("registries"), dict)
            and (
                cached.get("pending") == bool(pending)
                or (pending and cached.get("model_resolvable"))
            )
        ):
            observed = {name: inputs.value(name) for name in cached["read"]}
            if cached.get("sources") == fingerprint.digest((before | observed).items()):
                _require_pending_censuses(pending, cached["registries"], repo.config(root))
                inputs.hashes.save()
                log("the registries of the batch come from its plan over the same sources")
                return dict(cached["registries"])

        read: dict[str, Any] = {}

        def observe(source_root: Path, name: str) -> None:
            if source_root == root and name not in before and name not in read:
                read[name] = inputs.value(name)

        inputs.hashes.save()
        with match.observe_inputs(observe):
            change, _, result = _planned(ops, root, log, census=False)
        found = dict(interp.render_registries(result))
        current = passes.Passes(root)
        after = passes.registry_sources(current) | {name: current.value(name) for name in read}
        current.hashes.save()
        if after == before | read and pending_censuses(root) == pending:
            entry = {
                "batch": batch,
                "sources": fingerprint.digest(after.items()),
                "read": sorted(read),
                "pending": bool(pending),
                "model_resolvable": change.model_resolvable,
                "registries": found,
            }
            with repo.cache_output(path) as output:
                output.write(json.dumps(entry, indent=1) + "\n")
    return found
