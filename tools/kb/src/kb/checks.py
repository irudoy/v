"""The model checks (tools/kb/SPEC.md, section 13).

Each check returns `Issue` records; `kb check` prints one line per issue with
the file, the subject, and the message. Adapters report the issues they find
while reading a registry under the check that owns them.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from kb import match, repo, store, vocab
from kb._checks_arch import (  # noqa: F401
    AUDIT_ISSUES,
    AUDIT_SECTIONS,
    _allocation,
    _architecture_metadata,
    _architecture_specs,
    _chain_research,
    _entity_ref,
    _field_targets,
    _reads,
    _source_symbol,
    _span,
    audit,
    blocks,
    catalog_check,
    census_check,
    chain_notes,
    chains,
    check_l0,
    code_check,
    fields,
    ledgers_check,
    levels_check,
    widths,
    writers,
)
from kb._checks_schema import (  # noqa: F401
    LEVEL_KEYS,
    VOCABULARY,
    _bit_issues,
    _evidence_issues,
    _file,
    _file_names,
    _files,
    _from_files,
    _home_issues,
    _key_issues,
    _owned,
    _sources,
    _status_subject,
    _subject,
    _width,
    canonical,
    files_of,
    from_files,
    names_check,
    schema,
    sources,
    status_subject,
    subject,
)
from kb.model import MEANING_REF, SYMBOL_REF, Issue, SymbolKey

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from kb.model import Link, Meaning, Model, Symbol

ROM = ("fn", "tbl", "axis", "const", "hook", "did", "dtc")
SPACE = {**dict.fromkeys(ROM, "rom"), "ram": "ram", "reg": "io"}
UNRESOLVED_KEYS = ("method", "target", "count", "l0")
L0_DIGEST = re.compile(r"[0-9a-f]{16}")


def references(model: Model) -> list[Issue]:
    issues = [issue for issue in model.issues if issue.check == "references"]
    known = set(model.symbols)
    for meaning in model.meanings:
        for symbol in meaning.symbols.values():
            for item in symbol.evidence:
                target = item.get("to")
                if isinstance(target, SymbolKey) and target not in known:
                    issues.append(
                        Issue(
                            "references",
                            sources(meaning),
                            symbol.key.key,
                            f"evidence names {target.key}, which no registry holds",
                        )
                    )
    return issues


def symbols(model: Model) -> list[Issue]:
    issues = [issue for issue in model.issues if issue.check == "symbols"]
    for key, symbol in sorted(model.symbols.items()):
        path = ";".join(sorted(symbol.sources))
        mcu = model.spaces[model.layouts[key.layout].mcu]
        start, end = mcu[SPACE[key.kind]]
        if not start <= key.address < end:
            issues.append(
                Issue(
                    "symbols",
                    path,
                    key.key,
                    f"the address lies outside the {SPACE[key.kind]} space of "
                    f"{model.layouts[key.layout].mcu}",
                )
            )
        if (
            key.kind == "fn"
            and repo.has_l0(model.layouts.get(key.layout))
            and key.address not in model.functions[key.layout]
        ):
            issues.append(
                Issue("symbols", path, key.key, f"no function entry of l0/{key.layout}/funcs.csv")
            )
    return issues


def _item(item: Mapping[str, object]) -> str:
    where = item.get("at") or item.get("to")
    if isinstance(where, SymbolKey):
        where = where.key
    return f"{item.get('kind')} evidence" + (f" at {where}" if where else "")


def _bit_evidence(
    meaning: Meaning,
) -> Iterator[tuple[str, str, Symbol | None, Mapping[str, object]]]:
    """(path, subject, symbol, item) of each evidence item of the named bits
    of a meaning and of the bits that its symbols override; the symbol is
    that of the meaning on the layout of the item's `at`, or None."""
    owners: list[tuple[str, object]] = [(subject(meaning), meaning.props.get("bit"))]
    owners += [
        (symbol.key.key, symbol.props.get("bit")) for _, symbol in sorted(meaning.symbols.items())
    ]
    for owner_subject, bits in owners:
        for bit in bits if isinstance(bits, list) else ():
            if not isinstance(bit, dict):
                continue
            for item in bit.get("evidence", ()):
                if not isinstance(item, dict):
                    continue
                item_map: dict[str, object] = {str(k): v for k, v in item.items()}
                at = match.location(item_map.get("at"))
                yield (
                    sources(meaning),
                    f"{owner_subject} bit {bit.get('name')}",
                    meaning.symbols.get(at[0]) if at else None,
                    item_map,
                )


def _bits(model: Model, subjects: frozenset[str] | None = None) -> list[Issue]:
    """Each typed evidence item of a named bit whose kind L0 decides holds
    for the symbol of the meaning on the layout of its `at`."""
    issues: list[Issue] = []
    for meaning in model.meanings:
        for path, bit_subject, symbol, item in _bit_evidence(meaning):
            if subjects is not None and bit_subject not in subjects:
                continue
            if "legacy" in item:
                continue
            if symbol is None:
                issues.append(
                    Issue(
                        "homology",
                        path,
                        bit_subject,
                        f"{_item(item)}: `at` lies on no layout of a symbol of the meaning",
                    )
                )
                continue
            if item.get("kind") == "rom-bytes":
                continue
            failure = match.verify(model, symbol, item)
            if failure is not None:
                issues.append(Issue("homology", path, bit_subject, f"{_item(item)}: {failure}"))
    return issues


def _explicit_terminal(item: Mapping[str, object]) -> bool:
    """Typed ledger terminals whose verification covers every supported claim."""
    return item.get("kind") in ("test", "l0-context") or (
        item.get("kind") == "indirect" and item.get("mode") == "base"
    )


def homology(model: Model, *, subjects: Iterable[str] | None = None) -> list[Issue]:
    """File-owned symbols need anchors except explicit candidate identities.
    Every typed base, test, and context item of a symbol holds,
    including ledger-owned symbols; other ledger items retain their scope.
    Typed evidence of a named bit holds for the symbol of its layout.

    With subjects, return exactly the full result filtered to those Issue
    subjects. Grounding retains every reachable donor on the complete model;
    explicit terminals remain checked for selected non-file-owned symbols.
    An empty selection differs from the default complete audit.
    """
    selected_subjects = None if subjects is None else frozenset(subjects)
    if selected_subjects == frozenset():
        return []
    with match.verification_cache(model):
        issues = _bits(model, selected_subjects)
        selected_symbols = sorted(
            (key, symbol)
            for key, symbol in model.symbols.items()
            if selected_subjects is None or key.key in selected_subjects
        )
        keys = [key for key, symbol in selected_symbols if store.owns(model, symbol)]
        owned = set(keys)
        ranks = match.grounded(model, keys) if keys else {}
        for key, symbol in selected_symbols:
            path = files_of(symbol.sources) if key in owned else ";".join(sorted(symbol.sources))
            for item in symbol.evidence:
                supports = item.get("supports", "identity")
                if item.get("kind") == "rom-bytes" or "legacy" in item:
                    continue
                explicit = _explicit_terminal(item)
                if not explicit and (key not in owned or supports not in ("identity", "homology")):
                    continue
                if (
                    key in owned
                    and supports == "homology"
                    and item.get("kind") not in match.HOMOLOGY_KINDS
                ):
                    issues.append(
                        Issue("homology", path, key.key, f"{_item(item)} supports no homology")
                    )
                    if not explicit:
                        continue
                failure = match.verify(model, symbol, item)
                if failure is not None:
                    issues.append(Issue("homology", path, key.key, f"{_item(item)}: {failure}"))
            if (
                key in owned
                and ranks[key][0] < match.CANDIDATE
                and symbol.value("level") != "candidate"
            ):
                issues.append(
                    Issue(
                        "homology",
                        path,
                        key.key,
                        "neither an anchor nor homologous to one: no identity evidence "
                        "of its layout grounds it, and no verified homology evidence "
                        "reaches an anchor",
                    )
                )
        return issues


def links(model: Model) -> list[Issue]:
    issues: list[Issue] = []
    for link in model.links:
        owners, targets = vocab.LINK_TYPES.get(link.type, ((), ()))
        if link.owner.kind not in owners or link.to.kind not in targets:
            issues.append(
                Issue(
                    "links",
                    ";".join(sorted(link.sources)),
                    subject(link.owner),
                    f"{link.type} link from a {link.owner.kind} to {subject(link.to)}; "
                    f"the type joins {'/'.join(owners)} to {'/'.join(targets)}",
                )
            )
        if link.type == "selector" and link.to.kind == "fn" and link.slot is not None:
            issues.append(
                Issue(
                    "links",
                    ";".join(sorted(link.sources)),
                    subject(link.owner),
                    "a function-result selector has no bit or axis slot",
                )
            )
        # `layouts` lists every stated layout, so it covers the evidence layouts.
        allowed = link.props.get("layouts")
        if isinstance(allowed, list):
            outside = sorted(store.evidence_layouts({"evidence": link.evidence}) - set(allowed))
            if outside:
                issues.append(
                    Issue(
                        "links",
                        ";".join(sorted(link.sources)),
                        subject(link.owner),
                        f"{link.type} link to {subject(link.to)} has evidence on "
                        f"{', '.join(outside)} outside its layouts {', '.join(allowed)}",
                    )
                )
    return issues


def mixed_layouts(model: Model) -> list[Issue]:
    """The links whose entries both carry and lack `layouts`. Such a link
    claims the restricted union, so its unrestricted entries claim no other
    layout; the narrowing is reported and does not fail."""
    return [
        Issue(
            "links",
            ";".join(sorted(link.sources)),
            subject(link.owner),
            f"{link.type} link to {subject(link.to)} joins entries with and without "
            f"layouts and claims only {', '.join(link.props['layouts'])}",
        )
        for link in model.mixed_links
    ]


def _claimed(link: Link) -> list[str]:
    """The layouts where both ends of a link have symbols, within `layouts`."""
    allowed = link.props.get("layouts")
    return [
        layout
        for layout in sorted(set(link.owner.symbols) & set(link.to.symbols))
        if not allowed or layout in allowed
    ]


def _hook_words(
    model: Model,
    path: str,
    symbol: Symbol,
    to: Symbol,
    offset: int,
) -> Iterator[Issue]:
    meaning_props = symbol.meaning.props if symbol.meaning is not None else {}
    props = {**meaning_props, **symbol.props}
    width = int(props.get("width") or 32) // 8
    expected = (to.address + offset) & ((1 << 8 * width) - 1)
    for rom, data in match.images(model, symbol.layout, symbol.props.get("images")):
        word = int.from_bytes(data[symbol.address : symbol.address + width], "big")
        if word != expected:
            shown = f"{to.key.key}" + (f" + {offset}" if offset else "")
            yield Issue(
                "image-bytes",
                path,
                symbol.key.key,
                f"{rom} holds {word:0{2 * width}x} at {symbol.address:08x}; the target "
                f"{shown} is {expected:0{2 * width}x}",
            )


def _did_sources(path: str, symbol: Symbol, to: Symbol, offset: int | None) -> Iterator[Issue]:
    tables = [item for item in symbol.evidence if item.get("kind") == "did-table"]
    if not tables:
        yield Issue(
            "image-bytes",
            path,
            symbol.key.key,
            f"the source {to.key.key} claims {symbol.layout}, where no did-table "
            "evidence states the entry",
        )
        return
    words = str(tables[0].get("value", "")).split()
    expected = f"{to.address:08x}"
    if offset is None:
        found = expected in words
    else:
        found = offset < len(words) and words[offset] == expected
    if not found:
        place = "" if offset is None else f" at position {offset}"
        yield Issue(
            "image-bytes",
            path,
            symbol.key.key,
            f"the entry {' '.join(words)} lacks the source {to.key.key}{place}",
        )


def _meaning_link_image_issues(model: Model, meaning: Meaning, path: str) -> list[Issue]:
    issues: list[Issue] = []
    for link in meaning.links:
        if link.owner is not meaning or link.type not in ("target", "source"):
            continue
        for layout in _claimed(link):
            symbol, to = meaning.symbols[layout], link.to.symbols[layout]
            if link.type == "target" and meaning.kind == "hook":
                issues.extend(_hook_words(model, path, symbol, to, link.offset or 0))
            elif link.type == "source" and meaning.kind == "did":
                issues.extend(_did_sources(path, symbol, to, link.offset))
    return issues


def _meaning_evidence_image_issues(model: Model, meaning: Meaning, path: str) -> list[Issue]:
    issues: list[Issue] = []
    for symbol in meaning.symbols.values():
        for item in symbol.evidence:
            if item.get("kind") not in ("rom-bytes", "did-table") or "legacy" in item:
                continue
            failure = match.verify(model, symbol, item)
            if failure is not None:
                issues.append(
                    Issue("image-bytes", path, symbol.key.key, f"{_item(item)}: {failure}")
                )
    for bit_path, bit_subject, symbol, item in _bit_evidence(meaning):
        if item.get("kind") != "rom-bytes" or "legacy" in item or symbol is None:
            continue
        failure = match.verify(model, symbol, item)
        if failure is not None:
            issues.append(Issue("image-bytes", bit_path, bit_subject, f"{_item(item)}: {failure}"))
    return issues


def _meaning_image_byte_issues(model: Model, meaning: Meaning) -> list[Issue]:
    path = sources(meaning)
    return _meaning_link_image_issues(model, meaning, path) + _meaning_evidence_image_issues(
        model, meaning, path
    )


def image_bytes(model: Model) -> list[Issue]:
    """Hook target words, DID table entries and the sources they point at, and
    every typed `rom-bytes` value agree with every image of the layout that
    the symbol applies to (section 13; the storage and dimensions of the other
    ROM symbols join at stage 8)."""
    issues: list[Issue] = []
    for meaning in model.meanings:
        issues.extend(_meaning_image_byte_issues(model, meaning))
    return issues


def _unresolved_status_issues(
    props: Mapping[str, object],
    layout: str,
    path: str,
    target_subject: str,
) -> list[Issue]:
    lacking = [key for key in UNRESOLVED_KEYS if props.get(key) in (None, "")]
    if lacking:
        return [
            Issue(
                "statuses",
                path,
                target_subject,
                f"an unresolved status without {', '.join(lacking)}",
            )
        ]
    issues: list[Issue] = []
    if props["method"] not in vocab.EVIDENCE_KINDS:
        issues.append(
            Issue(
                "statuses",
                path,
                target_subject,
                f"method {props['method']!r} is no evidence kind",
            )
        )
    count, candidate = props["count"], props.get("candidate")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        issues.append(
            Issue(
                "statuses",
                path,
                target_subject,
                f"count {count!r}; a search states its number of matches",
            )
        )
    elif count == 1 and candidate in (None, ""):
        issues.append(
            Issue(
                "statuses",
                path,
                target_subject,
                "count 1 without a candidate; one match states its "
                "location and why it cannot be bound",
            )
        )
    issues.extend(_candidate_status_issues(props, layout, path, target_subject))
    if not L0_DIGEST.fullmatch(str(props["l0"])):
        issues.append(
            Issue(
                "statuses",
                path,
                target_subject,
                f"l0 {props['l0']!r} is not 16 hexadecimal digits",
            )
        )
    target = str(props["target"])
    if not search_target(target):
        issues.append(
            Issue(
                "statuses",
                path,
                target_subject,
                f"target {target!r} is neither a location nor a reference",
            )
        )
    return issues


def _candidate_status_issues(
    props: Mapping[str, object],
    layout: str,
    path: str,
    target_subject: str,
) -> list[Issue]:
    count, candidate = props["count"], props.get("candidate")
    if candidate in (None, ""):
        return []
    place = match.location(str(candidate))
    if count != 1:
        return [
            Issue(
                "statuses",
                path,
                target_subject,
                f"candidate {candidate} with count {count!r}; a "
                "candidate is the one match of its search",
            )
        ]
    if place is None or place[0] != layout:
        return [
            Issue(
                "statuses",
                path,
                target_subject,
                f"candidate {candidate!r} is no location on {layout}",
            )
        ]
    if not props.get("note"):
        return [
            Issue(
                "statuses",
                path,
                target_subject,
                "a candidate without a note of why it cannot be bound",
            )
        ]
    return []


def statuses(model: Model) -> list[Issue]:
    """`absent` carries evidence, `unresolved` carries the method, the target,
    the count, and the L0 digest of its search (section 7.4), and each `l0`
    and `rom-bytes` evidence item holds on the L0 and the images of the
    status's layout, for the statuses that files state."""
    issues: list[Issue] = []
    for meaning in model.meanings:
        for layout, status in sorted(meaning.statuses.items()):
            if not from_files(status.sources):
                continue
            path, target_subject = files_of(status.sources), status_subject(meaning, layout)
            if status.state == "absent" and not status.evidence:
                issues.append(
                    Issue("statuses", path, target_subject, "an absent status without evidence")
                )
            for item in status.evidence:
                failure = match.verify_status(model, layout, item)
                if failure is not None:
                    issues.append(
                        Issue("statuses", path, target_subject, f"{_item(item)}: {failure}")
                    )
            if status.state == "unresolved":
                issues.extend(_unresolved_status_issues(status.props, layout, path, target_subject))
    return issues


def search_target(text: str) -> bool:
    """Whether `text` names what a search looked for: a location, or a symbol
    or meaning reference."""
    return bool(match.location(text) or SYMBOL_REF.fullmatch(text) or MEANING_REF.fullmatch(text))


def stale(model: Model) -> list[Issue]:
    """The `unresolved` statuses of files whose search predates the L0 of
    their layout; staleness is reported and does not fail."""
    notes: list[Issue] = []
    digests: dict[str, str] = {}
    for meaning in model.meanings:
        for layout, status in sorted(meaning.statuses.items()):
            recorded = status.props.get("l0")
            if status.state != "unresolved" or not recorded or not from_files(status.sources):
                continue
            if layout not in digests:
                digests[layout] = match.search_digest(layout, model.root)
            if recorded != digests[layout]:
                notes.append(
                    Issue(
                        "statuses",
                        files_of(status.sources),
                        status_subject(meaning, layout),
                        f"the search ran on L0 {recorded}, and the L0 of {layout} is "
                        f"{digests[layout]}; `{_repeat(meaning, layout, status.props)}` repeats it",
                    )
                )
    return notes


def _repeat(meaning: Meaning, layout: str, props: Mapping[str, object]) -> str:
    """The command that repeats a held search and keeps its note: the search
    of `kb.match` from the symbol that it names, or else the stated search."""
    command = f"uv run kb unresolved {meaning.key} --layout {layout}"
    place = match.location(str(props.get("target")))
    source = meaning.symbols.get(place[0]) if place is not None else None
    if (
        place is not None
        and props.get("method") == "masked-match"
        and source is not None
        and source.address == place[1]
    ):
        home = meaning.home_symbol
        return command if home is source else f"{command} --from {place[0]}"
    method = props.get("method")
    target = props.get("target")
    count = props.get("count")
    command += f" --method {method} --target {target} --count {count}"
    if props.get("candidate"):
        command += f" --candidate {props['candidate']}"
    return command


CHECKS: dict[str, Callable[[Model], list[Issue]]] = {
    "schema": schema,
    "canonical": canonical,
    "names": names_check,
    "references": references,
    "symbols": symbols,
    "homology": homology,
    "links": links,
    "widths": widths,
    "image-bytes": image_bytes,
    "statuses": statuses,
    "writers": writers,
    "fields": fields,
    "levels": levels_check,
    "ledgers": ledgers_check,
    "blocks": blocks,
    "chains": chains,
    "catalog": catalog_check,
    "code": code_check,
    "census": census_check,
}

# Reports of a check that do not fail it.
NOTES: dict[str, Callable[[Model], list[Issue]]] = {
    "statuses": stale,
    "links": mixed_layouts,
}
