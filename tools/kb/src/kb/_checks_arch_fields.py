"""Field, width, writer, L0, census, and audit checks for `kb._checks_arch`."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import TYPE_CHECKING, cast

from kb import (
    ghidra_preparation as preparation,
)
from kb import (
    l0,
    ledger_projection,
    lock,
    match,
    reconciliation,
    repo,
)
from kb._checks_schema import sources
from kb.adapters import interp
from kb.adapters.telemetry import STORED_COUNT_SCALE
from kb.arithmetic import Grammar
from kb.model import Issue, SymbolKey
from kb.targets import CANONICAL

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from kb.model import Entity, Model, Symbol, Target

AUDIT_SECTIONS = ("disagreements", "names", "untyped", "levels", "chain-notes", "research")
# The model issues that each section reports.
AUDIT_ISSUES = {"audit": "disagreements", "untyped": "untyped"}


def writers(model: Model) -> list[Issue]:
    """Each store of a `ram` or `reg` symbol that aligns on the layout of
    another symbol of its meaning aligns with a store of that symbol (the
    writer gate); `[writers] review` of `tools/kb/config.toml` lists the
    contradictions that await review."""
    review = set(model.config.get("writers", {}).get("review", ()))
    issues: list[Issue] = []
    seen: set[str] = set()
    for found in match.writers(model):
        meaning, symbol = found.meaning, found.symbol
        subject = (
            f"{meaning.key}/{symbol.layout}"
            if meaning.name is not None and meaning.name
            else symbol.key.key
        )
        entry = f"{subject} {found.site}"
        seen.add(entry)
        if entry not in review:
            issues.append(
                Issue(
                    "writers",
                    ";".join(sorted(symbol.sources)),
                    subject,
                    f"{found.message}; review the binding, or list `{entry}` in "
                    f"[writers] review of {repo.CONFIG.as_posix()}",
                )
            )
    issues.extend(
        Issue(
            "writers",
            repo.CONFIG.as_posix(),
            entry,
            "the contradiction under review no longer reproduces; remove the entry",
        )
        for entry in sorted(review - seen)
    )
    return issues


def _field_targets(model: Model) -> defaultdict[tuple[str, str], list[tuple[str, Target]]]:
    """{field key: [(layout, target)]}: the targets of the features that
    require each field."""
    by_feature: defaultdict[str, list[tuple[str, Target]]] = defaultdict(list)
    for (feature, layout), target in sorted(model.targets.items()):
        by_feature[feature].append((layout, target))
    found: defaultdict[tuple[str, str], list[tuple[str, Target]]] = defaultdict(list)
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "feature":
            continue
        for ref in entity.refs.get("requires", ()):
            if isinstance(ref, tuple) and ref[0] == "field":
                found[ref] += by_feature[slug]
    return found


def _source_symbol(model: Model, entity: Entity) -> Symbol | None:
    """The `7mfk` `ram` or `reg` symbol that the source of an `ecu_ram` field
    names, or None."""
    keys = entity.refs.get("source", ())
    if (
        len(keys) == 1
        and isinstance(keys[0], SymbolKey)
        and keys[0].layout == CANONICAL
        and keys[0].kind in ("ram", "reg")
    ):
        return model.symbols.get(keys[0])
    return None


def _reads(
    model: Model,
    entity: Entity,
    targets: list[tuple[str, Target]],
) -> list[tuple[str, Symbol | None]]:
    """[(layout, symbol)] that an `ecu_ram` field reads: its source on `7mfk`,
    and on each other layout that a feature requiring it targets the symbol
    that fills the role of the field in the target, or else the symbol of the
    source meaning, or None."""
    source = _source_symbol(model, entity)
    found: dict[str, Symbol | None] = {CANONICAL: source}
    for layout, target in targets:
        if layout == CANONICAL:
            continue
        role = target.props.get("roles", {}).get(entity.slug)
        symbol = model.symbols.get(role.get("symbol")) if isinstance(role, dict) else None
        if symbol is None and source is not None and source.meaning is not None:
            symbol = source.meaning.symbols.get(layout)
        if found.get(layout) is None:
            found[layout] = symbol
    return sorted(found.items())


def _allocation(model: Model, entity: Entity) -> tuple[str, str, dict[str, object] | None]:
    """(feature, allocation name, allocation entry or None) that the source
    `<feature>.<allocation>` of a field of an origin other than `ecu_ram`
    names on the `7mfk` target of the feature."""
    source = entity.props.get("source")
    if isinstance(source, str):
        raw_feature, _, raw_name = source.partition(".")
        feature, name = str(raw_feature), str(raw_name)
    else:
        feature, name = "", ""
    target = model.targets.get((feature, CANONICAL))
    entry = (target.props.get("allocations", {}) if target else {}).get(name)
    entry_dict: dict[str, object] | None = (
        {str(k): cast("object", v) for k, v in entry.items()} if isinstance(entry, dict) else None
    )
    return feature, name, entry_dict


def _span(entry: Mapping[str, object]) -> tuple[int, int] | None:
    """(start, end) of an allocation entry, or None."""
    raw_address = entry.get("address")
    if not isinstance(raw_address, str):
        return None
    try:
        start = int(raw_address, 16)
    except ValueError:
        return None
    width = entry.get("width")
    return (
        (start, start + width)
        if isinstance(width, int) and not isinstance(width, bool) and width > 0
        else None
    )


def _non_ecu_ram_field_messages(
    model: Model,
    slug: str,
    entity: Entity,
    regions: Mapping[str, Iterable[tuple[int, int, str]]],
) -> list[str]:
    props = entity.props
    found: list[str] = []
    if not isinstance(props.get("scale"), str):
        found.append(f"a {props.get('origin')} field without scale")
    feature, name, entry = _allocation(model, entity)
    span = _span(entry) if entry is not None else None
    if name != slug.removesuffix("_raw") or entry is None:
        found.append(
            f"source {props.get('source')!r} is no allocation of a "
            f"{CANONICAL} target named after the field"
        )
    elif span is None or not any(
        owner == feature and start <= span[0] and span[1] <= end
        for start, end, owner in regions.get(props.get("origin"), ())
    ):
        found.append(
            f"allocation {props['source']} lies outside the "
            f"{props.get('origin')} regions of {feature}"
        )
    return found


def _ecu_ram_field_messages(
    model: Model,
    entity: Entity,
    field_targets: list[tuple[str, Target]],
    feature_ram: Iterable[tuple[int, int, str]],
) -> list[str]:
    props = entity.props
    found: list[str] = []
    if not any(
        ref in model.entities for ref in entity.refs.get("signal", ()) if isinstance(ref, tuple)
    ):
        found.append("an ecu_ram field that names no signal")
    if "scale" in props and props["scale"] != STORED_COUNT_SCALE:
        found.append(
            f"an ecu_ram field with scale {props['scale']!r}; the meaning of "
            "its source holds the scale"
        )
    source = _source_symbol(model, entity)
    if source is None:
        found.append(f"the source names no {CANONICAL} ram or reg symbol")
        return found
    if any(start <= source.address < end for start, end, _ in feature_ram):
        found.append(f"the source {source.key.key} lies in the RAM that a feature allocates")
    for layout, symbol in _reads(model, entity, field_targets):
        if symbol is None:
            if source.meaning is None or layout not in source.meaning.statuses:
                found.append(
                    f"on {layout} the source meaning has no symbol and no "
                    "status, and no symbol fills the role of the field"
                )
            continue
        signed = symbol.value("signed")
        if isinstance(signed, bool) and signed != bool(props.get("signed")):
            found.append(
                f"signed {bool(props.get('signed'))} disagrees with "
                f"{symbol.key.key}, whose signed is {signed}"
            )
    return found


def fields(model: Model) -> list[Issue]:
    """Every field names a source of its origin, and every `ecu_ram` field a
    signal and no semantic scale; an explicit raw-count storage view is
    allowed. The source of an `ecu_ram` field is a `7mfk` `ram` or
    `reg` symbol outside the RAM that the features allocate, and the `signed`
    of the field agrees with each symbol that it reads where the symbol
    states it; on every layout that a feature requiring the field targets,
    the source meaning has a symbol or a status, or a symbol fills the role of
    the field in the target. The source of a field of another origin is the
    allocation named after the field without `_raw`, inside a region of its
    origin that the feature of the allocation owns (`origin_regions` of the
    stash), and the field carries its scale (section 7.9)."""
    issues = [issue for issue in model.issues if issue.check == "fields"]
    feature_ram = model.stash.get("feature_ram", ())
    regions = model.stash.get("origin_regions", {})
    targets = _field_targets(model)
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "field":
            continue
        if entity.props.get("origin") != "ecu_ram":
            found = _non_ecu_ram_field_messages(model, slug, entity, regions)
        else:
            found = _ecu_ram_field_messages(model, entity, targets[(kind, slug)], feature_ram)
        path = ";".join(sorted(entity.sources))
        issues.extend(Issue("fields", path, entity.key, message) for message in found)
    return issues


def widths(model: Model) -> list[Issue]:
    """Every field width fits what the field reads: each symbol that an
    `ecu_ram` field reads (`_reads`) states a width of at least the bits of
    the field, and the allocation of a field of another origin holds at least
    its bytes. The access widths of the symbols in L0 join the check at stage
    8."""
    issues: list[Issue] = []
    targets = _field_targets(model)
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "field":
            continue
        path, width = ";".join(sorted(entity.sources)), entity.props.get("width")
        found: list[str] = []
        if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
            found.append(f"width {width!r} is no positive number of bytes")
        elif entity.props.get("origin") != "ecu_ram":
            _, _, entry = _allocation(model, entity)
            span = _span(entry) if entry is not None else None
            if span is not None and width > span[1] - span[0]:
                found.append(
                    f"the field of {width} bytes exceeds allocation "
                    f"{entity.props['source']}, which holds {span[1] - span[0]}"
                )
        else:
            for _, symbol in _reads(model, entity, targets[(kind, slug)]):
                if symbol is None:
                    continue
                bits = symbol.value("width")
                if isinstance(bits, bool) or not isinstance(bits, int):
                    found.append(f"{symbol.key.key} states no width")
                elif width * 8 > bits:
                    found.append(
                        f"the field of {width} bytes exceeds {symbol.key.key}, whose "
                        f"width is {bits} bits"
                    )
        issues.extend(Issue("widths", path, entity.key, message) for message in found)
    return issues


def levels_check(model: Model) -> list[Issue]:
    """The mandatory claim-level gate from stage 5."""
    from kb import levels  # noqa: PLC0415

    return levels.check(model)


def ledgers_check(model: Model) -> list[Issue]:
    """Every owned ledger view selects facts that the compiled model holds."""
    if not model.stash.get("ledger_rows"):
        return []
    try:
        ledger_projection.render(model)
    except (repo.KbError, KeyError, TypeError, ValueError) as error:
        return [Issue("ledgers", "kb/", "ledger views", str(error))]
    return []


def catalog_check(model: Model) -> list[Issue]:
    """Complete source coverage is mandatory when parity owners exist."""
    from kb import catalog  # noqa: PLC0415

    return catalog.check(model)


def code_check(model: Model) -> list[Issue]:
    return reconciliation.check(model)


def _check_l0_non_l0_dirs(
    root: Path,
    known: Mapping[str, repo.Layout],
    only: Iterable[str] | None,
) -> list[l0.Failure]:
    failures: list[l0.Failure] = []
    base = root / repo.L0
    only_set = set(only) if only is not None else None
    for layout_id, info in sorted(known.items()):
        if repo.has_l0(info) or (only_set is not None and layout_id not in only_set):
            continue
        if (base / layout_id).exists():
            failures.append(
                l0.Failure(
                    f"{repo.L0}/{layout_id}",
                    "layout",
                    "the layout declares l0 = false and must not carry a tracked l0 directory",
                    f"remove {repo.L0}/{layout_id} or set l0 = true",
                )
            )
    if only_set is None and base.is_dir():
        failures.extend(
            l0.Failure(
                f"{repo.L0}/{path.name}",
                "layout",
                "the directory is not a layout of rom-images/homology.toml",
                "remove it or declare the layout",
            )
            for path in sorted(base.iterdir())
            if path.name not in known
        )
    return failures


def _check_l0_registries(root: Path, l0_known: set[str]) -> list[l0.Failure]:
    failures: list[l0.Failure] = []
    if (root / l0.MERGES).is_dir():
        failures.extend(
            l0.Failure(
                (l0.MERGES / path.name).as_posix(),
                "layout",
                "the registry is not of an L0-backed layout of rom-images/homology.toml",
                "remove it or declare the layout with l0 = true",
            )
            for path in sorted((root / l0.MERGES).glob("*.csv"))
            if path.stem not in l0_known
        )
    failures.extend(
        l0.Failure(
            path.relative_to(root).as_posix(),
            "layout",
            "the preparation registry names an unknown or non-L0 layout",
            "declare its layout with l0 = true or remove the registry",
        )
        for path in sorted((root / preparation.SEEDS).glob("*.toml"))
        if path.stem not in l0_known
    )
    return failures


def check_l0(root: Path = repo.ROOT, only: Iterable[str] | None = None) -> list[l0.Failure]:
    """The `l0` check over every L0-backed layout, forbidding `l0/<layout>/` on non-L0 layouts."""
    known = repo.layouts(root)
    l0_known = {layout_id for layout_id, info in known.items() if repo.has_l0(info)}
    selected = sorted(l0_known if only is None else (set(only) & l0_known))
    if selected:
        with lock.cache_lock(root / repo.STATE / "cache" / "l0-normal.json"):
            failures = list(l0.check_all(root, only=selected))
    else:
        failures = []
    failures.extend(_check_l0_non_l0_dirs(root, known, only))
    if only is None:
        failures.extend(_check_l0_registries(root, l0_known))
    return failures


def census_check(model: Model) -> list[Issue]:
    """Every kernel entry that an interpolation registry of the model plans
    for the census of a layout has its census in the L0 of that layout. The
    issue names the sequence that exports the census before the change."""
    return [
        Issue(
            "census",
            sources(symbol.meaning)
            if symbol.meaning is not None
            else (";".join(sorted(symbol.sources)) or "model"),
            symbol.key.key,
            f"its [interp] plans the census of the kernel {kernel} on {layout}, and the "
            f"L0 of {layout} lacks {l0.Census.file(kernel)}; with the change in a batch "
            f"file, run tools/ghidra/export-l0.sh {layout} --batch <file>, then "
            f"kb apply <file>, kb project, and make check",
        )
        for symbol, layout, kernel in interp.census_gaps(model)
    ]


def _audit_names(model: Model) -> set[Issue]:
    found: set[Issue] = set()
    for meaning in model.meanings:
        others: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
        for name, tier, src in meaning.other_names:
            if tier != "former":
                others[(name, tier)].add(src)
        for (name, tier), srcs in others.items():
            found.add(
                Issue(
                    "audit",
                    ";".join(sorted(srcs)),
                    meaning.key,
                    f"the {tier} name {name} names the same meaning",
                )
            )
    return found


def _audit_research(model: Model) -> set[Issue]:
    found: set[Issue] = set()
    for entity in model.entities.values():
        if entity.kind != "chain":
            continue
        for order, step in enumerate(entity.steps, 1):
            record = step.get("research")
            if record:
                found.add(
                    Issue(
                        "research",
                        ";".join(sorted(entity.sources)),
                        f"{entity.key} step {order}",
                        f"unresolved semantics; source "
                        f"{record.get('source_commit')}:{record.get('source_path')} "
                        f"step {record.get('order')}; original {record.get('original')!r}",
                    )
                )
    return found


def audit(model: Model, sections: Iterable[str] = AUDIT_SECTIONS) -> dict[str, list[Issue]]:
    """{section: issues} of the requested sections: disagreements of one fact
    between registries, other registry names of a named meaning, legacy
    evidence without the keys of its kind under the registry that states it,
    which the conversion of its registry types, and the levels of the claims
    (`kb.levels`)."""
    requested = set(sections)
    found: dict[str, set[Issue]] = {
        section: set() for section in AUDIT_SECTIONS if section in requested
    }
    for issue in model.issues:
        section = AUDIT_ISSUES.get(issue.check)
        if section in found:
            found[section].add(issue)
    if "names" in found:
        found["names"].update(_audit_names(model))
    if "levels" in found:
        # kb.levels reads the helpers of kb.checks.
        from kb import levels  # noqa: PLC0415

        found["levels"].update(levels.check(model))
    if "chain-notes" in found:
        found["chain-notes"].update(chain_notes(model))
    if "research" in found:
        found["research"].update(_audit_research(model))
    return {section: sorted(issues) for section, issues in found.items()}


def chain_notes(model: Model) -> list[Issue]:
    """Notes awaiting arithmetic-only migration, without changing levels.

    The exact rejected text and the step binding enter each issue. A changed
    note or flow cannot reuse the held rejection in differential write checks.
    """
    grammar = Grammar(model.config)
    found: list[Issue] = []
    for (kind, _), entity in model.entities.items():
        if kind != "chain":
            continue
        for index, step in enumerate(entity.steps, 1):
            note = step.get("note")
            if note is None:
                continue
            failure = grammar.validate(note)
            if failure not in (None, ""):
                binding = repr(
                    tuple(step.get(field) for field in ("from", "to", "via", "effect", "sign"))
                )
                digest = hashlib.sha256(binding.encode()).hexdigest()[:16]
                found.append(
                    Issue(
                        "chain-notes",
                        ";".join(sorted(entity.sources)),
                        f"{entity.key} step {index}",
                        f"note {note!r}: {failure}; step binding {digest}",
                    )
                )
    return found
