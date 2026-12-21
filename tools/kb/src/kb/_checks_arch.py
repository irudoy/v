"""Fields, architecture, L0/census checks, and audit helpers for `kb.checks`."""

import hashlib
from collections import defaultdict
from pathlib import Path

from kb import match, repo, research, store, vocab
from kb.model import Issue, SymbolKey
from kb.targets import CANONICAL

AUDIT_SECTIONS = ("disagreements", "names", "untyped", "levels", "chain-notes", "research")
# The model issues that each section reports.
AUDIT_ISSUES = {"audit": "disagreements", "untyped": "untyped"}


def writers(model):
    """Each store of a `ram` or `reg` symbol that aligns on the layout of
    another symbol of its meaning aligns with a store of that symbol (the
    writer gate); `[writers] review` of `tools/kb/config.toml` lists the
    contradictions that await review."""
    review = set(model.config.get("writers", {}).get("review", ()))
    issues, seen = [], set()
    for found in match.writers(model):
        meaning, symbol = found.meaning, found.symbol
        subject = f"{meaning.key}/{symbol.layout}" if meaning.name else symbol.key.key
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
    for entry in sorted(review - seen):
        issues.append(
            Issue(
                "writers",
                repo.CONFIG.as_posix(),
                entry,
                "the contradiction under review no longer reproduces; remove the entry",
            )
        )
    return issues


def _field_targets(model):
    """{field key: [(layout, target)]}: the targets of the features that
    require each field."""
    by_feature = defaultdict(list)
    for (feature, layout), target in sorted(model.targets.items()):
        by_feature[feature].append((layout, target))
    found = defaultdict(list)
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "feature":
            continue
        for ref in entity.refs.get("requires", ()):
            if isinstance(ref, tuple) and ref[0] == "field":
                found[ref] += by_feature[slug]
    return found


def _source_symbol(model, entity):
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


def _reads(model, entity, targets):
    """[(layout, symbol)] that an `ecu_ram` field reads: its source on `7mfk`,
    and on each other layout that a feature requiring it targets the symbol
    that fills the role of the field in the target, or else the symbol of the
    source meaning, or None."""
    source = _source_symbol(model, entity)
    found = {CANONICAL: source}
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


def _allocation(model, entity):
    """(feature, allocation name, allocation entry or None) that the source
    `<feature>.<allocation>` of a field of an origin other than `ecu_ram`
    names on the `7mfk` target of the feature."""
    source = entity.props.get("source")
    feature, _, name = source.partition(".") if isinstance(source, str) else ("", "", "")
    target = model.targets.get((feature, CANONICAL))
    entry = (target.props.get("allocations", {}) if target else {}).get(name)
    return feature, name, entry if isinstance(entry, dict) else None


def _span(entry):
    """(start, end) of an allocation entry, or None."""
    try:
        start = int(entry["address"], 16)
    except (KeyError, TypeError, ValueError):
        return None
    width = entry.get("width")
    return (start, start + width) if isinstance(width, int) and width > 0 else None


def fields(model):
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
    from kb.adapters.telemetry import STORED_COUNT_SCALE

    issues = [issue for issue in model.issues if issue.check == "fields"]
    feature_ram = model.stash.get("feature_ram", ())
    regions = model.stash.get("origin_regions", {})
    targets = _field_targets(model)
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "field":
            continue
        props = entity.props
        found = []
        if props.get("origin") != "ecu_ram":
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
        else:
            if not any(
                ref in model.entities
                for ref in entity.refs.get("signal", ())
                if isinstance(ref, tuple)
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
                issues += [
                    Issue("fields", ";".join(sorted(entity.sources)), entity.key, message)
                    for message in found
                ]
                continue
            if any(start <= source.address < end for start, end, _ in feature_ram):
                found.append(
                    f"the source {source.key.key} lies in the RAM that a feature allocates"
                )
            for layout, symbol in _reads(model, entity, targets[(kind, slug)]):
                if symbol is None:
                    if layout not in source.meaning.statuses:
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
        issues += [
            Issue("fields", ";".join(sorted(entity.sources)), entity.key, message)
            for message in found
        ]
    return issues


def widths(model):
    """Every field width fits what the field reads: each symbol that an
    `ecu_ram` field reads (`_reads`) states a width of at least the bits of
    the field, and the allocation of a field of another origin holds at least
    its bytes. The access widths of the symbols in L0 join the check at stage
    8."""
    issues = []
    targets = _field_targets(model)
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "field":
            continue
        path, width = ";".join(sorted(entity.sources)), entity.props.get("width")
        found = []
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
            for layout, symbol in _reads(model, entity, targets[(kind, slug)]):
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
        issues += [Issue("widths", path, entity.key, message) for message in found]
    return issues


def levels_check(model):
    """The mandatory claim-level gate from stage 5."""
    from kb import levels

    return levels.check(model)


def ledgers_check(model):
    """Every owned ledger view selects facts that the compiled model holds."""
    if not model.stash.get("ledger_rows"):
        return []
    from kb import ledger_projection

    try:
        ledger_projection.render(model)
    except (repo.KbError, KeyError, TypeError, ValueError) as error:
        return [Issue("ledgers", "kb/", "ledger views", str(error))]
    return []


def _entity_ref(value, kind, model):
    return (
        isinstance(value, tuple)
        and len(value) == 2
        and all(isinstance(part, str) for part in value)
        and value[0] == kind
        and value in model.entities
    )


def _architecture_specs(value, model):
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return ["specs must be an array of paths"]
    root = Path(getattr(model, "root", repo.ROOT)).resolve()
    found = []
    for spec in value:
        path = Path(spec)
        try:
            target = (root / path).resolve()
            valid = not path.is_absolute() and target.is_relative_to(root) and target.is_file()
        except (OSError, ValueError):
            valid = False
        if not valid:
            found.append(f"specs names no repository file: {spec!r}")
    return found


def _architecture_metadata(entity, model, check):
    """The scalar metadata that the generated architecture view requires."""
    required = {
        "stage": ("title", "summary", "lane"),
        "block": ("title", "summary"),
        "endpoint": ("title", "summary", "direction", "peripheral"),
        "chain": ("title", "summary", "quantity"),
    }[entity.kind]
    found = [
        f"{field} must be a nonempty string"
        for field in required
        if not isinstance(entity.props.get(field), str) or not entity.props[field].strip()
    ]
    order = entity.props.get("order")
    if order is not None and (isinstance(order, bool) or not isinstance(order, int) or order < 1):
        found.append("order must be a positive integer")
    home = entity.props.get("home")
    if home is not None and (not isinstance(home, str) or home not in model.layouts):
        found.append("home must name a declared layout")
    layouts = entity.props.get("layouts")
    if entity.kind in ("chain", "endpoint") and layouts is not None:
        if (
            not isinstance(layouts, list)
            or not layouts
            or any(not isinstance(layout, str) or layout not in model.layouts for layout in layouts)
            or len(layouts) != len(set(layouts))
        ):
            found.append("layouts must list distinct declared layouts")
        elif entity.props.get("home", CANONICAL) not in layouts:
            found.append("layouts must include the home layout")
    if (
        entity.kind == "block"
        and entity.props.get("generic") is not None
        and not isinstance(entity.props["generic"], bool)
    ):
        found.append("generic must be a boolean")
    found += _architecture_specs(entity.props.get("specs"), model)
    path = ";".join(sorted(entity.sources))
    return [Issue(check, path, entity.key, message) for message in found]


def blocks(model):
    """Declared placements and endpoints resolve before a write is accepted."""
    from kb import checks

    issues = []
    for (kind, _), entity in model.entities.items():
        if kind in ("stage", "block", "endpoint"):
            issues += _architecture_metadata(entity, model, "blocks")
    declared = {
        entity.key: entity for (kind, _), entity in model.entities.items() if kind == "block"
    }
    for entity in declared.values():
        stage = entity.refs.get("stage", [])
        if len(stage) != 1 or not _entity_ref(stage[0], "stage", model):
            issues.append(
                Issue(
                    "blocks",
                    ";".join(sorted(entity.sources)),
                    entity.key,
                    "a block needs exactly one declared stage",
                )
            )
        subblocks = entity.props.get("subblock")
        if subblocks is not None:
            path = ";".join(sorted(entity.sources))
            if not isinstance(subblocks, list) or any(
                not isinstance(item, dict) for item in subblocks
            ):
                issues.append(
                    Issue("blocks", path, entity.key, "subblock must be an array of tables")
                )
            else:
                seen_ids, seen_members = set(), set()
                by_key = {m.key: m for m in model.meanings if m.name}
                for index, item in enumerate(subblocks, 1):
                    sid = item.get("id")
                    if not isinstance(sid, str) or not vocab.SEMANTIC_NAME.fullmatch(sid):
                        issues.append(
                            Issue(
                                "blocks",
                                path,
                                f"{entity.key}#{index}",
                                f"subblock id {sid!r} must be a semantic name",
                            )
                        )
                    elif sid in seen_ids:
                        issues.append(
                            Issue(
                                "blocks",
                                path,
                                f"{entity.key}#{sid}",
                                f"duplicate subblock id {sid!r}",
                            )
                        )
                    else:
                        seen_ids.add(sid)
                    title = item.get("title")
                    if not isinstance(title, str) or not title.strip():
                        issues.append(
                            Issue(
                                "blocks",
                                path,
                                f"{entity.key}#{sid or index}",
                                "subblock needs a non-empty title",
                            )
                        )
                    summary = item.get("summary")
                    if summary is not None and not isinstance(summary, str):
                        issues.append(
                            Issue(
                                "blocks",
                                path,
                                f"{entity.key}#{sid or index}",
                                "subblock summary must be text",
                            )
                        )
                    members = item.get("members")
                    if (
                        not isinstance(members, list)
                        or not members
                        or any(not isinstance(m, str) for m in members)
                    ):
                        issues.append(
                            Issue(
                                "blocks",
                                path,
                                f"{entity.key}#{sid or index}",
                                "subblock needs a non-empty members array",
                            )
                        )
                        continue
                    for ref in members:
                        target = by_key.get(ref)
                        if target is None or target.kind != "fn":
                            issues.append(
                                Issue(
                                    "blocks",
                                    path,
                                    f"{entity.key}#{sid or index}",
                                    f"subblock member {ref!r} is not a declared function meaning",
                                )
                            )
                        elif target.props.get("block") != entity.key:
                            issues.append(
                                Issue(
                                    "blocks",
                                    path,
                                    f"{entity.key}#{sid or index}",
                                    f"subblock member {ref!r} belongs to {target.props.get('block')!r}, not {entity.key!r}",
                                )
                            )
                        elif ref in seen_members:
                            issues.append(
                                Issue(
                                    "blocks",
                                    path,
                                    f"{entity.key}#{sid or index}",
                                    f"subblock member {ref!r} appears in more than one subblock",
                                )
                            )
                        else:
                            seen_members.add(ref)
    for meaning in model.meanings:
        block = meaning.props.get("block")
        if block is not None and (not isinstance(block, str) or block not in declared):
            issues.append(
                Issue(
                    "blocks",
                    checks._sources(meaning),
                    checks._subject(meaning),
                    f"block {block!r} is not a declared block",
                )
            )
        home = meaning.symbols.get(meaning.home)
        reviewed = home.value("level") if home else meaning.props.get("level")
        if meaning.kind == "fn" and reviewed in ("code", "silicon") and not block:
            issues.append(
                Issue(
                    "blocks",
                    checks._sources(meaning),
                    checks._subject(meaning),
                    "a reviewed function needs a block",
                )
            )
    for (kind, _), entity in model.entities.items():
        if kind != "endpoint":
            continue
        path = ";".join(sorted(entity.sources))
        target = entity.refs.get("block", [])
        if len(target) != 1 or not _entity_ref(target[0], "block", model):
            issues.append(Issue("blocks", path, entity.key, "an endpoint needs one declared block"))
        members = entity.refs.get("registers", []) + entity.refs.get("functions", [])
        if not members:
            issues.append(
                Issue("blocks", path, entity.key, "an endpoint needs registers or functions")
            )
        for field, kinds in (("registers", ("reg", "ram")), ("functions", ("fn",))):
            if any(
                not isinstance(key, SymbolKey) or key not in model.symbols or key.kind not in kinds
                for key in entity.refs.get(field, [])
            ):
                issues.append(
                    Issue("blocks", path, entity.key, f"{field} contain an invalid member")
                )
    return issues


def chains(model):
    """Ordered chain references, vocabulary, output, and acyclic flow.

    Arithmetic notes remain strict; source-bound unresolved records preserve
    open semantics separately. Connectivity and transfer prove no arithmetic.
    """
    issues = []
    from kb.arithmetic import Grammar

    grammar = Grammar(model.config)
    for (kind, _), entity in model.entities.items():
        if kind != "chain":
            continue
        issues += _architecture_metadata(entity, model, "chains")
        path = ";".join(sorted(entity.sources))
        home = entity.props.get("home", CANONICAL)
        output = entity.refs.get("output", [])
        if len(output) != 1 or not isinstance(output[0], SymbolKey):
            issues.append(Issue("chains", path, entity.key, "a chain needs one symbol output"))
        if not entity.steps:
            issues.append(Issue("chains", path, entity.key, "a chain needs ordered steps"))
        pairs, destinations, following = set(), set(), defaultdict(set)
        for index, step in enumerate(entity.steps, 1):
            subject = f"{entity.key} step {index}"
            if step.get("note") is not None and not isinstance(step["note"], str):
                issues.append(Issue("chains", path, subject, "note must be a string"))
            elif step.get("note") is not None:
                failure = grammar.validate(step["note"])
                if failure:
                    issues.append(Issue("chains", path, subject, f"arithmetic note: {failure}"))
            if "research" in step:
                issues += _chain_research(model, entity, step, index, path, subject, grammar)
            issues += [
                Issue("chains", path, subject, message)
                for message in _architecture_specs(step.get("specs"), model)
            ]
            if step.get("effect") not in vocab.STEP_EFFECTS:
                issues.append(Issue("chains", path, subject, f"effect {step.get('effect')!r}"))
            if step.get("sign") not in vocab.STEP_SIGNS:
                issues.append(Issue("chains", path, subject, f"sign {step.get('sign')!r}"))
            via = step.get("via", [])
            if not isinstance(via, list):
                issues.append(Issue("chains", path, subject, "via must be an ordered array"))
                via = []
            refs = [step.get("from"), step.get("to"), *via]
            valid = all(
                isinstance(key, SymbolKey) and key in model.symbols and key.layout == home
                for key in refs
            )
            if not valid:
                issues.append(
                    Issue("chains", path, subject, f"every reference needs a symbol on {home}")
                )
                continue
            if any(key.kind != "fn" for key in via):
                issues.append(Issue("chains", path, subject, "via must name functions"))
            first, second = refs[:2]
            pair = first, second
            if pair in pairs:
                issues.append(
                    Issue("chains", path, subject, "a source/destination pair is repeated")
                )
            pairs.add(pair)
            destinations.add(second)
            following[first].add(second)
        if (
            len(output) == 1
            and isinstance(output[0], SymbolKey)
            and (output[0] not in destinations or output[0].layout != home)
        ):
            issues.append(
                Issue(
                    "chains",
                    path,
                    entity.key,
                    "the output must be a step destination on the home layout",
                )
            )
        reached, active = set(), set()

        def cyclic(key):
            if key in active:
                return True
            if key in reached:
                return False
            active.add(key)
            if any(cyclic(child) for child in following[key]):
                return True
            active.remove(key)
            reached.add(key)
            return False

        if any(cyclic(key) for key in list(following)):
            issues.append(Issue("chains", path, entity.key, "steps form a cycle"))
    return issues


def _chain_research(model, entity, step, order, path, subject, grammar):
    """Bind an unresolved record to its exact original and current owner."""
    record = step["research"]
    source_path = store.path_of("chain", entity.slug).as_posix()
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("source_commit"), str)
        or not research.COMMIT.fullmatch(record["source_commit"])
        or record.get("source_path") != source_path
    ):
        return [Issue("chains", path, subject, "research has an invalid immutable owner source")]
    root = getattr(model, "root", repo.ROOT)
    try:
        historical = research.historical_source(root, record["source_commit"], source_path)
        current = store.load(root, Path(source_path), getattr(model, "overlay", {}))["step"][
            order - 1
        ]
        failure = research.validate(
            record,
            current,
            historical,
            grammar,
            source_path,
            order,
            model=model,
            home=entity.props.get("home", CANONICAL),
        )
    except (repo.KbError, OSError, ValueError, KeyError, IndexError, TypeError) as error:
        failure = f"research source binding: {error}"
    return [Issue("chains", path, subject, failure)] if failure else []


def catalog_check(model):
    """Complete source coverage is mandatory when parity owners exist."""
    from kb import catalog

    return catalog.check(model)


def code_check(model):
    from kb import reconciliation

    return reconciliation.check(model)


def check_l0(root=repo.ROOT, only=None):
    """The `l0` check over every L0-backed layout, forbidding `l0/<layout>/` on non-L0 layouts."""
    from kb import ghidra_preparation as preparation
    from kb import l0, lock

    known = repo.layouts(root)
    l0_known = {layout_id for layout_id, info in known.items() if repo.has_l0(info)}
    selected = sorted(l0_known if only is None else (set(only) & l0_known))
    if selected:
        with lock.cache_lock(root / repo.STATE / "cache" / "l0-normal.json"):
            failures = list(l0.check_all(root, only=selected))
    else:
        failures = []
    base = root / repo.L0
    for layout_id, info in sorted(known.items()):
        if repo.has_l0(info) or (only is not None and layout_id not in only):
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
    if only is None and base.is_dir():
        for path in sorted(base.iterdir()):
            if path.name not in known:
                failures.append(
                    l0.Failure(
                        f"{repo.L0}/{path.name}",
                        "layout",
                        "the directory is not a layout of rom-images/homology.toml",
                        "remove it or declare the layout",
                    )
                )
    if only is None and (root / l0.MERGES).is_dir():
        for path in sorted((root / l0.MERGES).glob("*.csv")):
            if path.stem not in l0_known:
                failures.append(
                    l0.Failure(
                        (l0.MERGES / path.name).as_posix(),
                        "layout",
                        "the registry is not of an L0-backed layout of rom-images/homology.toml",
                        "remove it or declare the layout with l0 = true",
                    )
                )
    if only is None:
        for path in sorted((root / preparation.SEEDS).glob("*.toml")):
            if path.stem not in l0_known:
                failures.append(
                    l0.Failure(
                        path.relative_to(root).as_posix(),
                        "layout",
                        "the preparation registry names an unknown or non-L0 layout",
                        "declare its layout with l0 = true or remove the registry",
                    )
                )
    return failures


def census_check(model):
    """Every kernel entry that an interpolation registry of the model plans
    for the census of a layout has its census in the L0 of that layout. The
    issue names the sequence that exports the census before the change."""
    from kb import checks, l0
    from kb.adapters import interp

    return [
        Issue(
            "census",
            checks._sources(symbol.meaning),
            symbol.key.key,
            f"its [interp] plans the census of the kernel {kernel} on {layout}, and the "
            f"L0 of {layout} lacks {l0.Census.file(kernel)}; with the change in a batch "
            f"file, run tools/ghidra/export-l0.sh {layout} --batch <file>, then "
            f"kb apply <file>, kb project, and make check",
        )
        for symbol, layout, kernel in interp.census_gaps(model)
    ]


def audit(model, sections=AUDIT_SECTIONS):
    """{section: issues} of the requested sections: disagreements of one fact
    between registries, other registry names of a named meaning, legacy
    evidence without the keys of its kind under the registry that states it,
    which the conversion of its registry types, and the levels of the claims
    (`kb.levels`)."""
    found = {section: set() for section in AUDIT_SECTIONS if section in sections}
    for issue in model.issues:
        section = AUDIT_ISSUES.get(issue.check)
        if section in found:
            found[section].add(issue)
    for meaning in model.meanings if "names" in found else ():
        others = defaultdict(set)
        for name, tier, src in meaning.other_names:
            if tier != "former":
                others[(name, tier)].add(src)
        for (name, tier), srcs in others.items():
            found["names"].add(
                Issue(
                    "audit",
                    ";".join(sorted(srcs)),
                    meaning.key,
                    f"the {tier} name {name} names the same meaning",
                )
            )
    if "levels" in found:
        # kb.levels reads the helpers of this module.
        from kb import levels

        found["levels"].update(levels.check(model))
    if "chain-notes" in found:
        found["chain-notes"].update(chain_notes(model))
    if "research" in found:
        for entity in model.entities.values():
            if entity.kind != "chain":
                continue
            for order, step in enumerate(entity.steps, 1):
                record = step.get("research")
                if record:
                    found["research"].add(
                        Issue(
                            "research",
                            ";".join(sorted(entity.sources)),
                            f"{entity.key} step {order}",
                            f"unresolved semantics; source {record.get('source_commit')}:{record.get('source_path')} "
                            f"step {record.get('order')}; original {record.get('original')!r}",
                        )
                    )
    return {section: sorted(issues) for section, issues in found.items()}


def chain_notes(model):
    """Notes awaiting arithmetic-only migration, without changing levels.

    The exact rejected text and the step binding enter each issue. A changed
    note or flow cannot reuse the held rejection in differential write checks.
    """
    from kb.arithmetic import Grammar

    grammar = Grammar(model.config)
    found = []
    for (kind, _), entity in model.entities.items():
        if kind != "chain":
            continue
        for index, step in enumerate(entity.steps, 1):
            note = step.get("note")
            if note is None:
                continue
            failure = grammar.validate(note)
            if failure:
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
