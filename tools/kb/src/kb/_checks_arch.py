"""Architecture block/chain checks and re-exports for `kb.checks`."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo, research, store, vocab
from kb._checks_arch_fields import (  # noqa: F401
    AUDIT_ISSUES,
    AUDIT_SECTIONS,
    _allocation,
    _field_targets,
    _reads,
    _source_symbol,
    _span,
    audit,
    catalog_check,
    census_check,
    chain_notes,
    check_l0,
    code_check,
    fields,
    ledgers_check,
    levels_check,
    widths,
    writers,
)
from kb._checks_schema import sources, subject
from kb.arithmetic import Grammar
from kb.model import Issue, SymbolKey
from kb.targets import CANONICAL

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kb.model import Entity, Meaning, Model


def _entity_ref(value: object, kind: str, model: Model) -> bool:
    return bool(
        isinstance(value, tuple)
        and len(value) == 2
        and all(isinstance(part, str) for part in value)
        and value[0] == kind
        and value in model.entities
    )


def _architecture_specs(value: object, model: Model) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return ["specs must be an array of paths"]
    root = Path(getattr(model, "root", repo.ROOT)).resolve()
    found: list[str] = []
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


def _architecture_metadata(entity: Entity, model: Model, check: str) -> list[Issue]:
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


def _validate_subblock_members(
    entity: Entity,
    label: str,
    members: object,
    by_key: Mapping[str, Meaning],
    seen_members: set[str],
) -> list[Issue]:
    path = ";".join(sorted(entity.sources))
    if not isinstance(members, list) or not members or any(not isinstance(m, str) for m in members):
        return [Issue("blocks", path, label, "subblock needs a non-empty members array")]
    issues: list[Issue] = []
    for ref in members:
        target = by_key.get(ref)
        if target is None or target.kind != "fn":
            issues.append(
                Issue(
                    "blocks",
                    path,
                    label,
                    f"subblock member {ref!r} is not a declared function meaning",
                )
            )
        elif target.props.get("block") != entity.key:
            issues.append(
                Issue(
                    "blocks",
                    path,
                    label,
                    f"subblock member {ref!r} belongs to {target.props.get('block')!r}, "
                    f"not {entity.key!r}",
                )
            )
        elif ref in seen_members:
            issues.append(
                Issue(
                    "blocks",
                    path,
                    label,
                    f"subblock member {ref!r} appears in more than one subblock",
                )
            )
        else:
            seen_members.add(ref)
    return issues


def _validate_subblocks(
    entity: Entity,
    by_key: Mapping[str, Meaning],
) -> list[Issue]:
    subblocks = entity.props.get("subblock")
    if subblocks is None:
        return []
    path = ";".join(sorted(entity.sources))
    if not isinstance(subblocks, list) or any(not isinstance(item, dict) for item in subblocks):
        return [Issue("blocks", path, entity.key, "subblock must be an array of tables")]
    issues: list[Issue] = []
    seen_ids: set[str] = set()
    seen_members: set[str] = set()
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
                Issue("blocks", path, f"{entity.key}#{sid}", f"duplicate subblock id {sid!r}")
            )
        else:
            seen_ids.add(sid)
        label = f"{entity.key}#{sid or index}"
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            issues.append(Issue("blocks", path, label, "subblock needs a non-empty title"))
        summary = item.get("summary")
        if summary is not None and not isinstance(summary, str):
            issues.append(Issue("blocks", path, label, "subblock summary must be text"))
        issues.extend(
            _validate_subblock_members(entity, label, item.get("members"), by_key, seen_members)
        )
    return issues


def _validate_meaning_blocks(model: Model, declared: Mapping[str, Entity]) -> list[Issue]:
    issues: list[Issue] = []
    for meaning in model.meanings:
        block = meaning.props.get("block")
        if block is not None and (not isinstance(block, str) or block not in declared):
            issues.append(
                Issue(
                    "blocks",
                    sources(meaning),
                    subject(meaning),
                    f"block {block!r} is not a declared block",
                )
            )
        home = meaning.symbols.get(meaning.home)
        reviewed = home.value("level") if home else meaning.props.get("level")
        if meaning.kind == "fn" and reviewed in ("code", "silicon") and not block:
            issues.append(
                Issue(
                    "blocks",
                    sources(meaning),
                    subject(meaning),
                    "a reviewed function needs a block",
                )
            )
    return issues


def _validate_endpoints(model: Model) -> list[Issue]:
    issues: list[Issue] = []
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


def blocks(model: Model) -> list[Issue]:
    """Declared placements and endpoints resolve before a write is accepted."""
    issues: list[Issue] = []
    for (kind, _), entity in model.entities.items():
        if kind in ("stage", "block", "endpoint"):
            issues.extend(_architecture_metadata(entity, model, "blocks"))
    declared = {
        entity.key: entity for (kind, _), entity in model.entities.items() if kind == "block"
    }
    by_key = {m.key: m for m in model.meanings if m.name not in (None, "")}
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
        issues.extend(_validate_subblocks(entity, by_key))
    issues.extend(_validate_meaning_blocks(model, declared))
    issues.extend(_validate_endpoints(model))
    return issues


def _has_cycle(following: Mapping[SymbolKey, set[SymbolKey]]) -> bool:
    reached: set[SymbolKey] = set()
    active: set[SymbolKey] = set()

    def cyclic(key: SymbolKey) -> bool:
        if key in active:
            return True
        if key in reached:
            return False
        active.add(key)
        if any(cyclic(child) for child in following.get(key, ())):
            return True
        active.remove(key)
        reached.add(key)
        return False

    return any(cyclic(key) for key in list(following))


def _validate_chain_step_refs(
    model: Model,
    home: object,
    path: str,
    step_subject: str,
    step: Mapping[str, object],
) -> tuple[list[Issue], tuple[SymbolKey, SymbolKey] | None]:
    issues: list[Issue] = []
    raw_via = step.get("via", [])
    if not isinstance(raw_via, list):
        issues.append(Issue("chains", path, step_subject, "via must be an ordered array"))
        via: list[object] = []
    else:
        via = raw_via
    refs: list[object] = [step.get("from"), step.get("to"), *via]
    if not all(
        isinstance(key, SymbolKey) and key in model.symbols and key.layout == home for key in refs
    ):
        issues.append(
            Issue("chains", path, step_subject, f"every reference needs a symbol on {home}")
        )
        return issues, None
    typed_via = [key for key in via if isinstance(key, SymbolKey)]
    if any(key.kind != "fn" for key in typed_via):
        issues.append(Issue("chains", path, step_subject, "via must name functions"))
    first, second = refs[0], refs[1]
    if not isinstance(first, SymbolKey) or not isinstance(second, SymbolKey):
        return issues, None
    return issues, (first, second)


def _validate_chain_step(
    model: Model,
    entity: Entity,
    step: Mapping[str, object],
    index: int,
    grammar: Grammar,
) -> tuple[list[Issue], tuple[SymbolKey, SymbolKey] | None]:
    path = ";".join(sorted(entity.sources))
    home = entity.props.get("home", CANONICAL)
    step_subject = f"{entity.key} step {index}"
    issues: list[Issue] = []
    note = step.get("note")
    if note is not None and not isinstance(note, str):
        issues.append(Issue("chains", path, step_subject, "note must be a string"))
    elif note is not None:
        failure = grammar.validate(note)
        if failure not in (None, ""):
            issues.append(Issue("chains", path, step_subject, f"arithmetic note: {failure}"))
    if "research" in step:
        issues.extend(_chain_research(model, entity, step, index, grammar))
    issues.extend(
        Issue("chains", path, step_subject, message)
        for message in _architecture_specs(step.get("specs"), model)
    )
    if step.get("effect") not in vocab.STEP_EFFECTS:
        issues.append(Issue("chains", path, step_subject, f"effect {step.get('effect')!r}"))
    if step.get("sign") not in vocab.STEP_SIGNS:
        issues.append(Issue("chains", path, step_subject, f"sign {step.get('sign')!r}"))
    ref_issues, pair = _validate_chain_step_refs(model, home, path, step_subject, step)
    issues.extend(ref_issues)
    return issues, pair


def chains(model: Model) -> list[Issue]:
    """Ordered chain references, vocabulary, output, and acyclic flow.

    Arithmetic notes remain strict; source-bound unresolved records preserve
    open semantics separately. Connectivity and transfer prove no arithmetic.
    """
    issues: list[Issue] = []
    grammar = Grammar(model.config)
    for (kind, _), entity in model.entities.items():
        if kind != "chain":
            continue
        issues.extend(_architecture_metadata(entity, model, "chains"))
        path = ";".join(sorted(entity.sources))
        home = entity.props.get("home", CANONICAL)
        output = entity.refs.get("output", [])
        if len(output) != 1 or not isinstance(output[0], SymbolKey):
            issues.append(Issue("chains", path, entity.key, "a chain needs one symbol output"))
        if not entity.steps:
            issues.append(Issue("chains", path, entity.key, "a chain needs ordered steps"))
        pairs: set[tuple[SymbolKey, SymbolKey]] = set()
        destinations: set[SymbolKey] = set()
        following: defaultdict[SymbolKey, set[SymbolKey]] = defaultdict(set)
        for index, step in enumerate(entity.steps, 1):
            step_issues, pair = _validate_chain_step(model, entity, step, index, grammar)
            issues.extend(step_issues)
            if pair is None:
                continue
            first, second = pair
            if pair in pairs:
                issues.append(
                    Issue(
                        "chains",
                        path,
                        f"{entity.key} step {index}",
                        "a source/destination pair is repeated",
                    )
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
        if _has_cycle(following):
            issues.append(Issue("chains", path, entity.key, "steps form a cycle"))
    return issues


def _chain_research(
    model: Model,
    entity: Entity,
    step: Mapping[str, object],
    order: int,
    grammar: Grammar,
) -> list[Issue]:
    """Bind an unresolved record to its exact original and current owner."""
    path = ";".join(sorted(entity.sources))
    step_subject = f"{entity.key} step {order}"
    record = step["research"]
    source_path = store.path_of("chain", entity.slug).as_posix()
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("source_commit"), str)
        or not research.COMMIT.fullmatch(record["source_commit"])
        or record.get("source_path") != source_path
    ):
        return [
            Issue("chains", path, step_subject, "research has an invalid immutable owner source")
        ]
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
    return [Issue("chains", path, step_subject, failure)] if failure not in (None, "") else []
