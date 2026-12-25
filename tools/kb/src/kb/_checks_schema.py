"""Schema, canonical, and naming checks plus shared helpers for `kb.checks`."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from kb import match, names, retirement, store, vocab
from kb.model import Issue

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from kb.model import Meaning, Model

LEVEL_KEYS = ("level", "contract_level", "scale_level")
VOCABULARY = {
    "access": vocab.TBL_ACCESS,
    "storage": vocab.STORAGE,
}
STATIC_DIAGNOSTIC_LEVELS = frozenset({"pattern", "candidate", "code"})
DIAGNOSTIC_SCOPES = frozenset({"exact-code", "exact-rom"})
DIAGNOSTIC_KINDS = frozenset(
    {"runtime_value", "monitor", "monitor_calibration", "calibration_context"}
)
DIAGNOSTIC_APPLICABILITIES = frozenset(
    {
        "exact_rom",
        "exact_code",
        "homologous_community",
        "homologous_vq35hr",
        "nissan_family_candidate",
    }
)
DTC_CODE_RE = re.compile(r"^[PBCU][0-9A-F]{4}$")


def sources(meaning: Meaning) -> str:
    return ";".join(sorted(meaning.sources)) or "model"


def file_source(src: str) -> bool:
    return src.startswith(f"{store.TREE.as_posix()}/")


def from_files(source_paths: Iterable[str]) -> bool:
    """Whether an entity file of `kb/` states the fact. The facts of an
    unconverted registry join the checks of stage 3 with its conversion."""
    return any(file_source(src) for src in source_paths)


def files_of(source_paths: Iterable[str]) -> str:
    prefix = f"{store.TREE.as_posix()}/"
    return ";".join(sorted(src for src in source_paths if src.startswith(prefix)))


def subject(meaning: Meaning) -> str:
    if meaning.name not in (None, ""):
        return meaning.key
    symbol = min(meaning.symbols.values(), key=lambda item: item.key, default=None)
    return symbol.key.key if symbol else f"?/{meaning.kind}"


def status_subject(meaning: Meaning, layout: str) -> str:
    return f"{subject(meaning)} on {layout}"


_sources = sources
_file = file_source
_from_files = from_files
_owned = store.owns
_files = files_of
_subject = subject
_status_subject = status_subject


def _evidence_item_issues(
    item: Mapping[str, object],
    path: str,
    target_subject: str,
    *,
    check_required: bool,
) -> Iterator[Issue]:
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in vocab.EVIDENCE_KINDS:
        yield Issue("schema", path, target_subject, f"evidence kind {kind!r}")
        return
    for key in item:
        if key != "legacy" and key not in vocab.EVIDENCE_KEYS:
            yield Issue("schema", path, target_subject, f"evidence key {key!r}")
    if item.get("supports") not in (None, *vocab.SUPPORTS):
        yield Issue("schema", path, target_subject, f"evidence supports {item['supports']!r}")
    if item.get("relies") not in (None, *vocab.RELIES):
        yield Issue("schema", path, target_subject, f"evidence relies {item['relies']!r}")
    mode = item.get("mode")
    if mode is not None and (not isinstance(mode, str) or not vocab.INDIRECT_MODE.fullmatch(mode)):
        yield Issue("schema", path, target_subject, f"evidence mode {item['mode']!r}")
    try:
        match.archived(item)
    except ValueError as error:
        yield Issue("schema", path, target_subject, str(error))
    if check_required and "legacy" not in item:
        required, _ = vocab.EVIDENCE_KINDS[kind]
        absent = [key for key in required if key not in item]
        if absent:
            yield Issue(
                "schema", path, target_subject, f"{kind} evidence lacks {', '.join(absent)}"
            )


def _evidence_issues(
    items: Iterable[Mapping[str, object]],
    path: str,
    target_subject: str,
    check_required: bool,  # noqa: FBT001
) -> Iterator[Issue]:
    for item in items:
        yield from _evidence_item_issues(
            item,
            path,
            target_subject,
            check_required=check_required,
        )


def _key_issues(
    props: Mapping[str, object],
    kind: str,
    path: str,
    target_subject: str,
    quantities: tuple[str, ...],
) -> Iterator[Issue]:
    """Levels and vocabulary values of the keys of a meaning or of the
    overrides of a symbol."""
    for key in LEVEL_KEYS:
        if props.get(key) not in (None, *vocab.LEVELS):
            yield Issue("schema", path, target_subject, f"{key} {props[key]!r}")
    for key, allowed in VOCABULARY.items():
        if props.get(key) not in (None, *allowed):
            yield Issue("schema", path, target_subject, f"{key} {props[key]!r}")
    if kind in ("ram", "reg") and "width" in props:
        width = props["width"]
        if type(width) is not int or width not in (8, 16, 32):
            yield Issue(
                "schema",
                path,
                target_subject,
                f"width {width!r} of a {kind} must be 8, 16, or 32 bits",
            )
    if kind == "axis" and props.get("quantity") not in (None, *quantities):
        yield Issue(
            "schema",
            path,
            target_subject,
            f"quantity {props['quantity']!r} outside [vocab] quantity of tools/kb/config.toml",
        )


def _home_issues(meaning: Meaning, path: str, target_subject: str) -> Iterator[Issue]:
    """A stated home is the layout of a symbol of the meaning, and a meaning
    with more than one symbol and none on 7mfk states its home."""
    home = meaning.props.get("home")
    if home is not None and home not in meaning.symbols:
        yield Issue("schema", path, target_subject, f"home {home!r} holds no symbol of the meaning")
    elif home is None and len(meaning.symbols) > 1 and "7mfk" not in meaning.symbols:
        yield Issue(
            "schema",
            path,
            target_subject,
            f"{len(meaning.symbols)} symbols, none on 7mfk, and no stated home",
        )


def _bit_issues(
    bits: object,
    width: int,
    path: str,
    target_subject: str,
) -> Iterator[Issue]:
    """Named bits of a bit field: a number below the access width in bits, a
    name, numbers and names that no other bit of the list repeats, a level
    from the vocabulary, and evidence items of section 7.6."""
    if not isinstance(bits, list) or not all(isinstance(bit, dict) for bit in bits):
        yield Issue("schema", path, target_subject, "bit is no array of tables")
        return
    numbers = Counter(bit.get("bit") for bit in bits)
    named = Counter(bit.get("name") for bit in bits)
    for bit in bits:
        number, name = bit.get("bit"), bit.get("name")
        where = f"{target_subject} bit {name}"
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
        yield from _evidence_issues(bit.get("evidence", ()), path, where, check_required=True)


def _width(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 8


def _schema_meaning_issues(meaning: Meaning, quantities: tuple[str, ...]) -> list[Issue]:
    issues: list[Issue] = []
    path, target_subject, props = sources(meaning), subject(meaning), meaning.props
    issues.extend(_key_issues(props, meaning.kind, path, target_subject, quantities))
    issues.extend(_home_issues(meaning, path, target_subject))
    role = props.get("role")
    roles = {"fn": vocab.FN_ROLES, "tbl": vocab.TBL_ROLES}.get(meaning.kind)
    if role is not None and (roles is None or role not in roles):
        issues.append(Issue("schema", path, target_subject, f"role {role!r} of a {meaning.kind}"))
    if "bit" in props:
        issues.extend(_bit_issues(props["bit"], _width(props.get("width")), path, target_subject))
    for symbol in meaning.symbols.values():
        issues.extend(_key_issues(symbol.props, meaning.kind, path, symbol.key.key, quantities))
        issues.extend(_evidence_issues(symbol.evidence, path, symbol.key.key, check_required=True))
        if "bit" in symbol.props:
            issues.extend(
                _bit_issues(
                    symbol.props["bit"], _width(symbol.value("width")), path, symbol.key.key
                )
            )
    issues.extend(_schema_diagnostics_and_links(meaning, path, target_subject))
    return issues


def _diagnostic_binding_issues(
    binding: Mapping[str, Any],
    path: str,
    target_subject: str,
) -> list[Issue]:
    issues: list[Issue] = []
    bid = binding["id"]
    level = binding.get("level")
    if level not in STATIC_DIAGNOSTIC_LEVELS:
        issues.append(Issue("schema", path, target_subject, f"diagnostic {bid} level {level!r}"))
    scope = binding.get("scope")
    if scope not in DIAGNOSTIC_SCOPES:
        issues.append(Issue("schema", path, target_subject, f"diagnostic {bid} scope {scope!r}"))
    kind = binding.get("kind")
    if kind not in DIAGNOSTIC_KINDS:
        issues.append(Issue("schema", path, target_subject, f"diagnostic {bid} kind {kind!r}"))
    applicability = binding.get("applicability")
    if applicability not in DIAGNOSTIC_APPLICABILITIES:
        issues.append(
            Issue(
                "schema",
                path,
                target_subject,
                f"diagnostic {bid} applicability {applicability!r}",
            )
        )
    priority = binding.get("priority")
    if isinstance(priority, bool) or not isinstance(priority, int) or not (0 <= priority <= 100):
        issues.append(
            Issue("schema", path, target_subject, f"diagnostic {bid} priority {priority!r}")
        )
    if binding.get("label") == "DtcCode":
        dtc_key = binding.get("key")
        if not isinstance(dtc_key, str) or not DTC_CODE_RE.fullmatch(dtc_key):
            issues.append(
                Issue("schema", path, target_subject, f"diagnostic {bid} DtcCode key {dtc_key!r}")
            )
    issues.extend(
        _evidence_issues(
            binding.get("evidence", ()),
            path,
            f"{target_subject} diagnostic {bid}",
            check_required=True,
        )
    )
    return issues


def _schema_diagnostics_and_links(
    meaning: Meaning,
    path: str,
    target_subject: str,
) -> list[Issue]:
    issues: list[Issue] = []
    for binding in meaning.tables.get("diagnostic", ()):
        issues.extend(_diagnostic_binding_issues(binding, path, target_subject))
    for link in meaning.links:
        if link.type not in vocab.LINK_TYPES:
            issues.append(Issue("schema", path, target_subject, f"link type {link.type!r}"))
        issues.extend(
            Issue("schema", path, target_subject, f"link {key} {link.props[key]!r}")
            for key in ("relies", "reverse_relies")
            if link.props.get(key) not in (None, *vocab.RELIES)
        )
        if link.type == "depends" and not link.roles:
            issues.append(Issue("schema", path, target_subject, "a depends link without role"))
    for layout, status in sorted(meaning.statuses.items()):
        if from_files(status.sources):
            issues.extend(
                _evidence_issues(
                    status.evidence,
                    files_of(status.sources),
                    status_subject(meaning, layout),
                    check_required=True,
                )
            )
    return issues


def schema(model: Model) -> list[Issue]:
    issues = [issue for issue in model.issues if issue.check == "schema"]
    quantities = tuple(model.config.get("vocab", {}).get("quantity", ()))
    for meaning in model.meanings:
        issues.extend(_schema_meaning_issues(meaning, quantities))
    for (kind, _), entity in sorted(model.entities.items()):
        path = ";".join(sorted(entity.sources))
        issues.extend(
            Issue("schema", path, entity.key, f"{key} {entity.props[key]!r}")
            for key, allowed in vocab.ENTITY_VOCABULARY.get(kind, {}).items()
            if entity.props.get(key) not in (None, *allowed)
        )
    return issues


def canonical(model: Model) -> list[Issue]:
    """Every entity file equals the canonical rendering of its parse."""
    return store.canonical(model.root, model.overlay)


def _check_generated_rows(
    model: Model,
    by_name: Counter[str],
    by_key: Counter[tuple[str, str, int]],
    semantic_names: set[str],
) -> list[Issue]:
    issues: list[Issue] = []
    where = names.PATH.as_posix()
    for row in model.names:
        row_subject = f"{row.layout}-{row.address:08x}/{row.kind}"
        if not vocab.GENERATED_NAME.fullmatch(row.name):
            issues.append(Issue("names", where, row_subject, f"generated name {row.name!r}"))
        if by_name[row.name] > 1:
            issues.append(Issue("names", where, row_subject, f"generated name {row.name} repeats"))
        if by_key[row.key] > 1:
            issues.append(Issue("names", where, row_subject, "two rows for one symbol"))
        if row.name in semantic_names:
            issues.append(Issue("names", where, row_subject, f"{row.name} is a semantic name"))
        if row.layout not in model.layouts or row.kind not in vocab.MEANING_KINDS:
            issues.append(Issue("names", where, row_subject, "unknown layout or kind"))
    return issues


def _check_retired_names(model: Model) -> list[Issue]:
    active: set[tuple[str, str | None]] = {
        (meaning.kind, alias)
        for meaning in model.meanings
        for alias in ({meaning.name} | {name for name, _, _ in meaning.other_names})
    }
    active.update((kind, slug) for kind, slug in model.entities)
    active.update(
        (key.kind, alias)
        for key, (name, former, _) in model.file_names.items()
        for alias in (([name] if name not in (None, "") else []) + list(former))
    )
    return [
        Issue("names", source, f"{slug}/{kind}", f"inactive reserved name {alias!r} is active")
        for kind, slug, document, source in retirement.records(model)
        for alias in retirement.aliases(kind, slug, document)
        if (kind, alias) in active
    ]


def names_check(model: Model) -> list[Issue]:
    issues: list[Issue] = []
    semantic: dict[tuple[str, str], list[Meaning]] = defaultdict(list)
    for meaning in model.meanings:
        if meaning.semantic and meaning.name is not None:
            semantic[(meaning.kind, meaning.name)].append(meaning)
            if not vocab.SEMANTIC_NAME.fullmatch(meaning.name) or not 3 <= len(meaning.name) <= 48:
                issues.append(
                    Issue(
                        "names",
                        sources(meaning),
                        meaning.key,
                        "a semantic name has 3 to 48 characters of [a-z][a-z0-9]*(_[a-z0-9]+)*",
                    )
                )
    for (kind, name), found in sorted(semantic.items()):
        if len(found) > 1:
            where = "; ".join(sorted(sources(meaning) for meaning in found))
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
    issues.extend(_check_generated_rows(model, by_name, by_key, semantic_names))
    issues.extend(_file_names(model, by_name, by_key, semantic_names))
    issues.extend(_check_retired_names(model))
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


def _file_generated_names(
    model: Model,
    by_name: Counter[str],
    by_key: Counter[tuple[str, str, int]],
    semantic_names: set[str],
) -> list[Issue]:
    issues: list[Issue] = []
    files: dict[str, list[str]] = defaultdict(list)
    for key, (name, _, src) in sorted(model.file_names.items()):
        key_subject = key.key
        if (key.layout, key.kind, key.address) in by_key:
            issues.append(
                Issue(
                    "names",
                    src,
                    key_subject,
                    f"the symbol has a row of {names.PATH.as_posix()} too",
                )
            )
        if name in (None, ""):
            continue
        files[name].append(src)
        if not vocab.GENERATED_NAME.fullmatch(name):
            issues.append(Issue("names", src, key_subject, f"generated name {name!r}"))
        if name in semantic_names:
            issues.append(Issue("names", src, key_subject, f"{name} is a semantic name"))
        if by_name.get(name, 0) > 0:
            issues.append(
                Issue(
                    "names",
                    src,
                    key_subject,
                    f"generated name {name} is a row of {names.PATH.as_posix()}",
                )
            )
    issues.extend(
        Issue("names", ";".join(sorted(srcs)), name, f"generated name {name} repeats")
        for name, srcs in sorted(files.items())
        if len(srcs) > 1
    )
    return issues


def _file_names(
    model: Model,
    by_name: Counter[str],
    by_key: Counter[tuple[str, str, int]],
    semantic_names: set[str],
) -> list[Issue]:
    """The generated names that files give symbols share the rules of the rows
    of `kb/names.csv`, and a file carries the name of its meaning."""
    issues = _file_generated_names(model, by_name, by_key, semantic_names)
    held: dict[int, list[str]] = defaultdict(list)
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
    issues.extend(
        Issue(
            "names",
            ";".join(srcs),
            f"{len(srcs)} files",
            "the files hold one meaning; merge them",
        )
        for srcs in held.values()
        if len(srcs) > 1
    )
    return issues
