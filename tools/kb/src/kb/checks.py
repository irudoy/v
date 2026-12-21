"""The model checks (tools/kb/SPEC.md, section 13).

Each check returns `Issue` records; `kb check` prints one line per issue with
the file, the subject, and the message. Adapters report the issues they find
while reading a registry under the check that owns them.
"""

from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import re

from kb import match, names, repo, research, store, vocab
from kb.model import MEANING_REF, SYMBOL_REF, Issue, SymbolKey
from kb.targets import CANONICAL

ROM = ("fn", "tbl", "axis", "const", "hook", "did", "dtc")
SPACE = {**{kind: "rom" for kind in ROM}, "ram": "ram", "reg": "io"}
LEVEL_KEYS = ("level", "contract_level", "scale_level")
VOCABULARY = {
    "access": vocab.TBL_ACCESS,
    "storage": vocab.STORAGE,
}
UNRESOLVED_KEYS = ("method", "target", "count", "l0")
L0_DIGEST = re.compile(r"[0-9a-f]{16}")


def _sources(meaning):
    return ";".join(sorted(meaning.sources)) or "model"


def _file(src):
    return src.startswith(f"{store.TREE.as_posix()}/")


def _from_files(sources):
    """Whether an entity file of `kb/` states the fact. The facts of an
    unconverted registry join the checks of stage 3 with its conversion."""
    return any(_file(src) for src in sources)


_owned = store.owns


def _files(sources):
    return ";".join(sorted(src for src in sources if src.startswith(f"{store.TREE.as_posix()}/")))


def _subject(meaning):
    if meaning.name:
        return meaning.key
    symbol = min(meaning.symbols.values(), key=lambda item: item.key, default=None)
    return symbol.key.key if symbol else f"?/{meaning.kind}"


def _evidence_issues(items, path, subject, check_required):
    for item in items:
        kind = item.get("kind")
        if kind not in vocab.EVIDENCE_KINDS:
            yield Issue("schema", path, subject, f"evidence kind {kind!r}")
            continue
        for key, value in item.items():
            if key == "legacy":
                continue
            if key not in vocab.EVIDENCE_KEYS:
                yield Issue("schema", path, subject, f"evidence key {key!r}")
        if item.get("supports") not in (None, *vocab.SUPPORTS):
            yield Issue("schema", path, subject, f"evidence supports {item['supports']!r}")
        if item.get("relies") not in (None, *vocab.RELIES):
            yield Issue("schema", path, subject, f"evidence relies {item['relies']!r}")
        mode = item.get("mode")
        if mode is not None and (
            not isinstance(mode, str) or not vocab.INDIRECT_MODE.fullmatch(mode)
        ):
            yield Issue("schema", path, subject, f"evidence mode {item['mode']!r}")
        try:
            match.archived(item)
        except ValueError as error:
            yield Issue("schema", path, subject, str(error))
        if check_required and "legacy" not in item:
            required, _ = vocab.EVIDENCE_KINDS[kind]
            absent = [key for key in required if key not in item]
            if absent:
                yield Issue("schema", path, subject, f"{kind} evidence lacks {', '.join(absent)}")


def _key_issues(props, kind, path, subject, quantities):
    """Levels and vocabulary values of the keys of a meaning or of the
    overrides of a symbol."""
    for key in LEVEL_KEYS:
        if props.get(key) not in (None, *vocab.LEVELS):
            yield Issue("schema", path, subject, f"{key} {props[key]!r}")
    for key, allowed in VOCABULARY.items():
        if props.get(key) not in (None, *allowed):
            yield Issue("schema", path, subject, f"{key} {props[key]!r}")
    if kind in ("ram", "reg") and "width" in props:
        width = props["width"]
        if type(width) is not int or width not in (8, 16, 32):
            yield Issue(
                "schema", path, subject, f"width {width!r} of a {kind} must be 8, 16, or 32 bits"
            )
    if kind == "axis" and props.get("quantity") not in (None, *quantities):
        yield Issue(
            "schema",
            path,
            subject,
            f"quantity {props['quantity']!r} outside [vocab] quantity of tools/kb/config.toml",
        )


def _home_issues(meaning, path, subject):
    """A stated home is the layout of a symbol of the meaning, and a meaning
    with more than one symbol and none on 7mfk states its home."""
    home = meaning.props.get("home")
    if home is not None and home not in meaning.symbols:
        yield Issue("schema", path, subject, f"home {home!r} holds no symbol of the meaning")
    elif home is None and len(meaning.symbols) > 1 and "7mfk" not in meaning.symbols:
        yield Issue(
            "schema",
            path,
            subject,
            f"{len(meaning.symbols)} symbols, none on 7mfk, and no stated home",
        )


def _bit_issues(bits, width, path, subject):
    """Named bits of a bit field: a number below the access width in bits, a
    name, numbers and names that no other bit of the list repeats, a level
    from the vocabulary, and evidence items of section 7.6."""
    if not isinstance(bits, list) or not all(isinstance(bit, dict) for bit in bits):
        yield Issue("schema", path, subject, "bit is no array of tables")
        return
    numbers = Counter(bit.get("bit") for bit in bits)
    named = Counter(bit.get("name") for bit in bits)
    for bit in bits:
        number, name = bit.get("bit"), bit.get("name")
        where = f"{subject} bit {name}"
        if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number < width:
            yield Issue("schema", path, where, f"bit {number!r} outside 0 to {width - 1}")
        elif numbers[number] > 1:
            yield Issue("schema", path, where, f"{numbers[number]} bits name bit {number}")
        if not isinstance(name, str) or not vocab.SEMANTIC_NAME.fullmatch(name):
            yield Issue("schema", path, where, f"bit name {name!r}")
        elif named[name] > 1:
            yield Issue("schema", path, where, f"{named[name]} bits share the name")
        if bit.get("level") not in (None, *vocab.LEVELS):
            yield Issue("schema", path, where, f"level {bit['level']!r}")
        yield from _evidence_issues(bit.get("evidence", ()), path, where, True)


def _width(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 8


def schema(model):
    issues = [issue for issue in model.issues if issue.check == "schema"]
    quantities = tuple(model.config.get("vocab", {}).get("quantity", ()))
    for meaning in model.meanings:
        path, subject, props = _sources(meaning), _subject(meaning), meaning.props
        issues.extend(_key_issues(props, meaning.kind, path, subject, quantities))
        issues.extend(_home_issues(meaning, path, subject))
        role = props.get("role")
        roles = {"fn": vocab.FN_ROLES, "tbl": vocab.TBL_ROLES}.get(meaning.kind)
        if role is not None and (roles is None or role not in roles):
            issues.append(Issue("schema", path, subject, f"role {role!r} of a {meaning.kind}"))
        if "bit" in props:
            issues.extend(_bit_issues(props["bit"], _width(props.get("width")), path, subject))
        for symbol in meaning.symbols.values():
            issues.extend(_key_issues(symbol.props, meaning.kind, path, symbol.key.key, quantities))
            issues.extend(_evidence_issues(symbol.evidence, path, symbol.key.key, True))
            if "bit" in symbol.props:
                issues.extend(
                    _bit_issues(
                        symbol.props["bit"], _width(symbol.value("width")), path, symbol.key.key
                    )
                )
        for binding in meaning.tables.get("diagnostic", ()):
            if binding.get("level") not in (None, *vocab.LEVELS):
                issues.append(
                    Issue(
                        "schema",
                        path,
                        subject,
                        f"diagnostic {binding['id']} level {binding['level']!r}",
                    )
                )
            issues.extend(
                _evidence_issues(
                    binding.get("evidence", ()), path, f"{subject} diagnostic {binding['id']}", True
                )
            )
        for link in meaning.links:
            if link.type not in vocab.LINK_TYPES:
                issues.append(Issue("schema", path, subject, f"link type {link.type!r}"))
            for key in ("relies", "reverse_relies"):
                if link.props.get(key) not in (None, *vocab.RELIES):
                    issues.append(Issue("schema", path, subject, f"link {key} {link.props[key]!r}"))
            if link.type == "depends" and not link.roles:
                issues.append(Issue("schema", path, subject, "a depends link without role"))
        for layout, status in sorted(meaning.statuses.items()):
            if _from_files(status.sources):
                issues.extend(
                    _evidence_issues(
                        status.evidence,
                        _files(status.sources),
                        _status_subject(meaning, layout),
                        True,
                    )
                )
    for (kind, _), entity in sorted(model.entities.items()):
        path = ";".join(sorted(entity.sources))
        for key, allowed in vocab.ENTITY_VOCABULARY.get(kind, {}).items():
            if entity.props.get(key) not in (None, *allowed):
                issues.append(Issue("schema", path, entity.key, f"{key} {entity.props[key]!r}"))
    return issues


def canonical(model):
    """Every entity file equals the canonical rendering of its parse."""
    return store.canonical(model.root, model.overlay)


def names_check(model):
    issues = []
    semantic = defaultdict(list)
    for meaning in model.meanings:
        if meaning.semantic:
            semantic[(meaning.kind, meaning.name)].append(meaning)
            if not vocab.SEMANTIC_NAME.fullmatch(meaning.name) or not 3 <= len(meaning.name) <= 48:
                issues.append(
                    Issue(
                        "names",
                        _sources(meaning),
                        meaning.key,
                        "a semantic name has 3 to 48 characters of [a-z][a-z0-9]*(_[a-z0-9]+)*",
                    )
                )
    for (kind, name), found in sorted(semantic.items()):
        if len(found) > 1:
            where = "; ".join(sorted(_sources(meaning) for meaning in found))
            issues.append(
                Issue(
                    "names",
                    where,
                    f"{name}/{kind}",
                    f"{len(found)} meanings of kind {kind} share the name",
                )
            )
    rows = model.names
    by_name = Counter(row.name for row in rows)
    by_key = Counter(row.key for row in rows)
    semantic_names = {name for _, name in semantic}
    for row in rows:
        where = names.PATH.as_posix()
        subject = f"{row.layout}-{row.address:08x}/{row.kind}"
        if not vocab.GENERATED_NAME.fullmatch(row.name):
            issues.append(Issue("names", where, subject, f"generated name {row.name!r}"))
        if by_name[row.name] > 1:
            issues.append(Issue("names", where, subject, f"generated name {row.name} repeats"))
        if by_key[row.key] > 1:
            issues.append(Issue("names", where, subject, "two rows for one symbol"))
        if row.name in semantic_names:
            issues.append(Issue("names", where, subject, f"{row.name} is a semantic name"))
        if row.layout not in model.layouts or row.kind not in vocab.MEANING_KINDS:
            issues.append(Issue("names", where, subject, "unknown layout or kind"))
    issues.extend(_file_names(model, by_name, by_key, semantic_names))
    from kb import retirement

    active = {
        (meaning.kind, alias)
        for meaning in model.meanings
        for alias in ({meaning.name} | {name for name, _, _ in meaning.other_names})
    }
    active.update((kind, slug) for kind, slug in model.entities)
    active.update(
        (key.kind, alias)
        for key, (name, former, _) in model.file_names.items()
        for alias in (([name] if name else []) + list(former))
    )
    for kind, slug, document, source in retirement.records(model):
        for alias in retirement.aliases(kind, slug, document):
            if (kind, alias) in active:
                issues.append(
                    Issue(
                        "names",
                        source,
                        f"{slug}/{kind}",
                        f"inactive reserved name {alias!r} is active",
                    )
                )
    lacking = names.missing(model, rows)
    if lacking:
        sample = ", ".join(key.key for key in lacking[:3])
        issues.append(
            Issue(
                "names",
                names.PATH.as_posix(),
                f"{len(lacking)} symbols",
                f"no generated name, among them {sample}; run `uv run kb sync`",
            )
        )
    issues.extend(names.owner_check(model))
    return issues


def _file_names(model, by_name, by_key, semantic_names):
    """The generated names that files give symbols share the rules of the rows
    of `kb/names.csv`, and a file carries the name of its meaning."""
    issues = []
    files = defaultdict(list)
    for key, (name, _, src) in sorted(model.file_names.items()):
        subject = key.key
        if (key.layout, key.kind, key.address) in by_key:
            issues.append(
                Issue("names", src, subject, f"the symbol has a row of {names.PATH.as_posix()} too")
            )
        if not name:
            continue
        files[name].append(src)
        if not vocab.GENERATED_NAME.fullmatch(name):
            issues.append(Issue("names", src, subject, f"generated name {name!r}"))
        if name in semantic_names:
            issues.append(Issue("names", src, subject, f"{name} is a semantic name"))
        if by_name.get(name):
            issues.append(
                Issue(
                    "names",
                    src,
                    subject,
                    f"generated name {name} is a row of {names.PATH.as_posix()}",
                )
            )
    for name, srcs in sorted(files.items()):
        if len(srcs) > 1:
            issues.append(
                Issue("names", ";".join(sorted(srcs)), name, f"generated name {name} repeats")
            )
    held = defaultdict(list)
    for (kind, name), (meaning, src) in sorted(model.files.items()):
        if meaning is None:
            continue
        held[id(meaning)].append(src)
        if meaning.name != name:
            issues.append(
                Issue(
                    "names",
                    src,
                    f"{name}/{kind}",
                    f"the meaning is {meaning.key}; a file carries the name of its meaning",
                )
            )
    for srcs in held.values():
        if len(srcs) > 1:
            issues.append(
                Issue(
                    "names",
                    ";".join(srcs),
                    f"{len(srcs)} files",
                    "the files hold one meaning; merge them",
                )
            )
    return issues


def references(model):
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
                            _sources(meaning),
                            symbol.key.key,
                            f"evidence names {target.key}, which no registry holds",
                        )
                    )
    return issues


def symbols(model):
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


def _item(item):
    where = item.get("at") or item.get("to")
    if isinstance(where, SymbolKey):
        where = where.key
    return f"{item.get('kind')} evidence" + (f" at {where}" if where else "")


def _bit_evidence(meaning):
    """(path, subject, symbol, item) of each evidence item of the named bits
    of a meaning and of the bits that its symbols override; the symbol is
    that of the meaning on the layout of the item's `at`, or None."""
    owners = [(_subject(meaning), meaning.props.get("bit"))]
    owners += [
        (symbol.key.key, symbol.props.get("bit")) for _, symbol in sorted(meaning.symbols.items())
    ]
    for subject, bits in owners:
        for bit in bits if isinstance(bits, list) else ():
            if not isinstance(bit, dict):
                continue
            for item in bit.get("evidence", ()):
                at = match.location(item.get("at"))
                yield (
                    _sources(meaning),
                    f"{subject} bit {bit.get('name')}",
                    meaning.symbols.get(at[0]) if at else None,
                    item,
                )


def _bits(model, subjects=None):
    """Each typed evidence item of a named bit whose kind L0 decides holds
    for the symbol of the meaning on the layout of its `at`."""
    issues = []
    for meaning in model.meanings:
        for path, subject, symbol, item in _bit_evidence(meaning):
            if subjects is not None and subject not in subjects:
                continue
            if "legacy" in item:
                continue
            if symbol is None:
                issues.append(
                    Issue(
                        "homology",
                        path,
                        subject,
                        f"{_item(item)}: `at` lies on no layout of a symbol of the meaning",
                    )
                )
                continue
            if item.get("kind") == "rom-bytes":
                continue
            failure = match.verify(model, symbol, item)
            if failure:
                issues.append(Issue("homology", path, subject, f"{_item(item)}: {failure}"))
    return issues


def _explicit_terminal(item):
    """Typed ledger terminals whose verification covers every supported claim."""
    return item.get("kind") in ("test", "l0-context") or (
        item.get("kind") == "indirect" and item.get("mode") == "base"
    )


def homology(model, *, subjects=None):
    """File-owned symbols need anchors except explicit candidate identities.
    Every typed base, test, and context item of a symbol holds,
    including ledger-owned symbols; other ledger items retain their scope.
    Typed evidence of a named bit holds for the symbol of its layout.

    With subjects, return exactly the full result filtered to those Issue
    subjects. Grounding retains every reachable donor on the complete model;
    explicit terminals remain checked for selected non-file-owned symbols.
    An empty selection differs from the default complete audit.
    """
    subjects = None if subjects is None else frozenset(subjects)
    if subjects == frozenset():
        return []
    with match.verification_cache(model):
        issues = _bits(model, subjects)
        symbols = sorted(
            (key, symbol)
            for key, symbol in model.symbols.items()
            if subjects is None or key.key in subjects
        )
        keys = [key for key, symbol in symbols if store.owns(model, symbol)]
        owned = set(keys)
        ranks = match.grounded(model, keys) if keys else {}
        for key, symbol in symbols:
            path = _files(symbol.sources) if key in owned else ";".join(sorted(symbol.sources))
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
                if failure:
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


def links(model):
    issues = []
    for link in model.links:
        owners, targets = vocab.LINK_TYPES.get(link.type, ((), ()))
        if link.owner.kind not in owners or link.to.kind not in targets:
            issues.append(
                Issue(
                    "links",
                    ";".join(sorted(link.sources)),
                    _subject(link.owner),
                    f"{link.type} link from a {link.owner.kind} to {_subject(link.to)}; "
                    f"the type joins {'/'.join(owners)} to {'/'.join(targets)}",
                )
            )
        if link.type == "selector" and link.to.kind == "fn" and link.slot is not None:
            issues.append(
                Issue(
                    "links",
                    ";".join(sorted(link.sources)),
                    _subject(link.owner),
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
                        _subject(link.owner),
                        f"{link.type} link to {_subject(link.to)} has evidence on "
                        f"{', '.join(outside)} outside its layouts {', '.join(allowed)}",
                    )
                )
    return issues


def mixed_layouts(model):
    """The links whose entries both carry and lack `layouts`. Such a link
    claims the restricted union, so its unrestricted entries claim no other
    layout; the narrowing is reported and does not fail."""
    return [
        Issue(
            "links",
            ";".join(sorted(link.sources)),
            _subject(link.owner),
            f"{link.type} link to {_subject(link.to)} joins entries with and without "
            f"layouts and claims only {', '.join(link.props['layouts'])}",
        )
        for link in model.mixed_links
    ]


def _claimed(link):
    """The layouts where both ends of a link have symbols, within `layouts`."""
    allowed = link.props.get("layouts")
    return [
        layout
        for layout in sorted(set(link.owner.symbols) & set(link.to.symbols))
        if not allowed or layout in allowed
    ]


def _hook_words(model, path, symbol, to, offset):
    props = {**symbol.meaning.props, **symbol.props}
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


def _did_sources(path, symbol, to, offset):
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


def image_bytes(model):
    """Hook target words, DID table entries and the sources they point at, and
    every typed `rom-bytes` value agree with every image of the layout that
    the symbol applies to (section 13; the storage and dimensions of the other
    ROM symbols join at stage 8)."""
    issues = []
    for meaning in model.meanings:
        path = _sources(meaning)
        for link in meaning.links:
            if link.owner is not meaning or link.type not in ("target", "source"):
                continue
            for layout in _claimed(link):
                symbol, to = meaning.symbols[layout], link.to.symbols[layout]
                if link.type == "target" and meaning.kind == "hook":
                    issues.extend(_hook_words(model, path, symbol, to, link.offset or 0))
                elif link.type == "source" and meaning.kind == "did":
                    issues.extend(_did_sources(path, symbol, to, link.offset))
        for symbol in meaning.symbols.values():
            for item in symbol.evidence:
                if item.get("kind") not in ("rom-bytes", "did-table") or "legacy" in item:
                    continue
                failure = match.verify(model, symbol, item)
                if failure:
                    issues.append(
                        Issue("image-bytes", path, symbol.key.key, f"{_item(item)}: {failure}")
                    )
        for path, subject, symbol, item in _bit_evidence(meaning):
            if item.get("kind") != "rom-bytes" or "legacy" in item or symbol is None:
                continue
            failure = match.verify(model, symbol, item)
            if failure:
                issues.append(Issue("image-bytes", path, subject, f"{_item(item)}: {failure}"))
    return issues


def _status_subject(meaning, layout):
    return f"{_subject(meaning)} on {layout}"


def statuses(model):
    """`absent` carries evidence, `unresolved` carries the method, the target,
    the count, and the L0 digest of its search (section 7.4), and each `l0`
    and `rom-bytes` evidence item holds on the L0 and the images of the
    status's layout, for the statuses that files state."""
    issues = []
    for meaning in model.meanings:
        for layout, status in sorted(meaning.statuses.items()):
            if not _from_files(status.sources):
                continue
            path, subject = _files(status.sources), _status_subject(meaning, layout)
            if status.state == "absent" and not status.evidence:
                issues.append(Issue("statuses", path, subject, "an absent status without evidence"))
            for item in status.evidence:
                failure = match.verify_status(model, layout, item)
                if failure:
                    issues.append(Issue("statuses", path, subject, f"{_item(item)}: {failure}"))
            if status.state != "unresolved":
                continue
            props = status.props
            lacking = [key for key in UNRESOLVED_KEYS if props.get(key) in (None, "")]
            if lacking:
                issues.append(
                    Issue(
                        "statuses",
                        path,
                        subject,
                        f"an unresolved status without {', '.join(lacking)}",
                    )
                )
                continue
            if props["method"] not in vocab.EVIDENCE_KINDS:
                issues.append(
                    Issue(
                        "statuses", path, subject, f"method {props['method']!r} is no evidence kind"
                    )
                )
            count, candidate = props["count"], props.get("candidate")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                issues.append(
                    Issue(
                        "statuses",
                        path,
                        subject,
                        f"count {count!r}; a search states its number of matches",
                    )
                )
            elif count == 1 and candidate in (None, ""):
                issues.append(
                    Issue(
                        "statuses",
                        path,
                        subject,
                        "count 1 without a candidate; one match states its "
                        "location and why it cannot be bound",
                    )
                )
            if candidate not in (None, ""):
                place = match.location(str(candidate))
                if count != 1:
                    issues.append(
                        Issue(
                            "statuses",
                            path,
                            subject,
                            f"candidate {candidate} with count {count!r}; a "
                            "candidate is the one match of its search",
                        )
                    )
                elif place is None or place[0] != layout:
                    issues.append(
                        Issue(
                            "statuses",
                            path,
                            subject,
                            f"candidate {candidate!r} is no location on {layout}",
                        )
                    )
                elif not props.get("note"):
                    issues.append(
                        Issue(
                            "statuses",
                            path,
                            subject,
                            "a candidate without a note of why it cannot be bound",
                        )
                    )
            if not L0_DIGEST.fullmatch(str(props["l0"])):
                issues.append(
                    Issue(
                        "statuses",
                        path,
                        subject,
                        f"l0 {props['l0']!r} is not 16 hexadecimal digits",
                    )
                )
            target = str(props["target"])
            if not search_target(target):
                issues.append(
                    Issue(
                        "statuses",
                        path,
                        subject,
                        f"target {target!r} is neither a location nor a reference",
                    )
                )
    return issues


def search_target(text):
    """Whether `text` names what a search looked for: a location, or a symbol
    or meaning reference."""
    return bool(match.location(text) or SYMBOL_REF.fullmatch(text) or MEANING_REF.fullmatch(text))


def stale(model):
    """The `unresolved` statuses of files whose search predates the L0 of
    their layout; staleness is reported and does not fail."""
    notes, digests = [], {}
    for meaning in model.meanings:
        for layout, status in sorted(meaning.statuses.items()):
            recorded = status.props.get("l0")
            if status.state != "unresolved" or not recorded or not _from_files(status.sources):
                continue
            if layout not in digests:
                digests[layout] = match.search_digest(layout, model.root)
            if recorded != digests[layout]:
                notes.append(
                    Issue(
                        "statuses",
                        _files(status.sources),
                        _status_subject(meaning, layout),
                        f"the search ran on L0 {recorded}, and the L0 of {layout} is "
                        f"{digests[layout]}; `{_repeat(meaning, layout, status.props)}` repeats it",
                    )
                )
    return notes


def _repeat(meaning, layout, props):
    """The command that repeats a held search and keeps its note: the search
    of `kb.match` from the symbol that it names, or else the stated search."""
    command = f"uv run kb unresolved {meaning.key} --layout {layout}"
    place = match.location(str(props.get("target")))
    source = meaning.symbols.get(place[0]) if place else None
    if props.get("method") == "masked-match" and source is not None and source.address == place[1]:
        home = meaning.home_symbol
        return command if home is source else f"{command} --from {place[0]}"
    command += f" --method {props.get('method')} --target {props.get('target')} --count {props.get('count')}"
    if props.get("candidate"):
        command += f" --candidate {props['candidate']}"
    return command


from kb._checks_arch import (  # noqa: E402, F401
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

CHECKS = {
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
NOTES = {
    "statuses": stale,
    "links": mixed_layouts,
}
