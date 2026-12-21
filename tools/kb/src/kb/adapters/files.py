"""The entity files of the store (tools/kb/SPEC.md, sections 4 and 7).

- A meaning file `<kind>/<name>.toml` of the store gives one meaning: its
  symbols join the group of the file with the strength `file`, a semantic file
  name names the meaning with the tier `file`, and each former name reserves
  the name with the tier `former`. The keys of the meaning, its feature
  tables, its statuses, and its links state the facts of the meaning; the keys
  of a symbol state the overrides of its layout.
- A generated file name leaves the meaning unnamed: every symbol carries its
  generated name in `name`, and the file takes the name of the home symbol.
- A symbol merges by layout, kind, and address with the symbols that the
  adapters of the unconverted registries declare, so a file owns the facts of
  its conversion stage and a registry keeps the others.
- References stay text until the model names the meanings: the `to` of a
  link, `via`, `kernel` of `[interp]`, `static_axis_operand` of `[editor]`,
  a reference-form `to` of evidence, the symbol references of the feature
  targets, and the meaning references of their `requires`. A location
  `<layout>:<address>` in evidence stays a location.
- A feature file `feature/<slug>.toml` gives the feature entity with its keys
  and each `[[target]]` the target of its layout; the keys of a feature and of
  its targets are those of the feature (section 7.9).
- A field file `field/<name>.toml` gives the field entity with its keys; its
  `signal` and the `source` of an `ecu_ram` field are references, and the
  source names the `7mfk` symbol of its meaning; the `fields` check verifies
  the signal, the source, and the scale of each field. The `can_telemetry`
  feature requires every field, and `telemetry_units` of the stash holds the
  `7mfk` symbols whose numeric source meanings own their unit, including an
  absent unit. Enumerations and bit fields without a file unit retain the
  ledger's storage description.
- A signal file `signal/<slug>.toml` gives the signal entity with its keys;
  `observes` lists meaning references, which name the `7mfk` symbols of
  their meanings, and allocation references `<feature>.<allocation>`, which
  are also a key of the signal. An allocation reference that names no
  allocation of a `7mfk` target fails the `references` check.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kb import store, vocab
from kb.model import MEANING_REF, Ref

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from kb.model import Builder, Entity, SymbolKey

ADDRESS_KEYS = ("layout", "address", "name", "former", "evidence")
MEANING_ARRAYS = ("symbol", "status", "link", "analog")
TABLE_KEYS = ("editor", "channel", "diagnostic", "ledger", "source")
# Keys of a feature target whose entries hold a symbol reference: tables of
# named entries, arrays of entries, tables of references, and lists of meaning
# references, which name the home symbol of their meaning.
TARGET_REFS = {"roles": "symbol", "hooks": "hook", "allocations": "did"}
TARGET_ARRAYS = {"variants": "symbol", "omitted": "symbol", "unsupported": "symbol"}
TARGET_TABLES = ("families", "symbols")
TARGET_LISTS = ("requires",)
# Designed kinds that the store holds from the stage that converts them.
CONVERTED_KINDS = ("feature", "field", "signal", "stage", "block", "endpoint", "chain")
# The feature that transmits the fields, and the layout of the symbols that
# the source of an `ecu_ram` field and the observed meanings of a signal name
# and of the targets whose allocations a signal observes.
TELEMETRY = "can_telemetry"
TELEMETRY_LAYOUT = "7mfk"


@dataclass(frozen=True)
class _SchemaCtx:
    b: Builder
    src: str
    subject: str


@dataclass(frozen=True)
class _MeaningCtx:
    b: Builder
    kind: str
    group: tuple[str, str, str]
    subject: str
    src: str


def _as_dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [{str(k): v for k, v in item.items()} for item in value if isinstance(item, dict)]


def inputs(root: Path) -> list[str]:
    return [path.as_posix() for _, _, path in store.files(root)]


def _declare_document(
    b: Builder,
    kind: str,
    name: str,
    document: Mapping[str, object],
    src: str,
) -> tuple[tuple[dict[str, SymbolKey], bool] | None, tuple[str, str] | None, str | None]:
    subject = f"{name}/{kind}"
    if kind in vocab.MEANING_KINDS:
        _unknown(_SchemaCtx(b, src, subject), document, store.schema(kind))
        keys = _meaning(b, kind, name, document, src)
        owns_unit = "unit" in document or not any(key in document for key in ("value", "bit"))
        return (keys, owns_unit), None, None
    if kind == "feature":
        _feature(b, name, document, src)
        return None, None, None
    if kind == "field":
        _unknown(_SchemaCtx(b, src, subject), document, store.schema(kind))
        return None, ("field", name), _field(b, name, document, src)
    if kind == "signal":
        _unknown(_SchemaCtx(b, src, subject), document, store.schema(kind))
        _signal(b, name, document, src)
        return None, None, None
    if kind in ("stage", "block", "endpoint", "chain"):
        _unknown(_SchemaCtx(b, src, subject), document, store.schema(kind))
        _architecture(b, kind, name, document, src)
        return None, None, None
    b.issue(
        "schema",
        src,
        subject,
        f"the store holds no {kind} entities before their conversion stage",
    )
    return None, None, None


def _collect_telemetry_units(
    b: Builder,
    meanings: Mapping[tuple[str, str], tuple[dict[str, SymbolKey], bool]],
    sources: Sequence[str],
) -> None:
    units = b.stash.setdefault("telemetry_units", set())
    for text in sources:
        found = MEANING_REF.fullmatch(text)
        place = (found["kind"], found["name"]) if found is not None else None
        keys, unit = meanings.get(place, ({}, False)) if place is not None else ({}, False)
        if unit and TELEMETRY_LAYOUT in keys:
            units.add(keys[TELEMETRY_LAYOUT])


def declare(b: Builder, root: Path) -> None:
    # {(kind, name): (symbol keys by layout, whether the file owns the unit)}
    # of the meaning files, and [(name, source reference)] of the `ecu_ram`
    # fields.
    meanings: dict[tuple[str, str], tuple[dict[str, SymbolKey], bool]] = {}
    sources: list[str] = []
    fields: list[tuple[str, str]] = []
    overlay: dict[Path | str, str | None] = dict(b.overlay)
    for kind, name, path in store.files(root, overlay):
        src = path.as_posix()
        try:
            document = store.load(root, path, b.overlay)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            b.issue("schema", src, f"{name}/{kind}", f"no TOML: {error}")
            continue
        if "retired" in document and type(document["retired"]) is not bool:
            b.issue("schema", src, f"{name}/{kind}", "retired must be boolean")
        if document.get("retired") is True:
            b.stash.setdefault("retired", []).append((kind, name, document, src))
            continue
        meaning_info, field_ref, source = _declare_document(b, kind, name, document, src)
        if meaning_info is not None:
            meanings[(kind, name)] = meaning_info
        if field_ref is not None:
            fields.append(field_ref)
        if source is not None:
            sources.append(source)
    if fields:
        b.entity(
            "feature",
            TELEMETRY,
            store.path_of("feature", TELEMETRY).as_posix(),
            refs={"requires": fields},
        )
    _collect_telemetry_units(b, meanings, sources)


def relate(b: Builder, root: Path) -> None:
    _ = root
    for slug, src, references in b.stash.get(__name__, ()):
        for reference in references:
            feature, _, name = reference.partition(".")
            target = b.targets.get((feature, TELEMETRY_LAYOUT))
            if target is None or name not in target.props.get("allocations", {}):
                b.issue(
                    "references",
                    src,
                    f"{slug}/signal",
                    f"{reference} is no allocation of a {TELEMETRY_LAYOUT} target",
                )


def _unknown(
    ctx: _SchemaCtx,
    document: Mapping[str, object],
    table: store.Table,
    path: str = "",
) -> None:
    """Schema issues of the keys outside the schema of a table and its
    nested tables."""
    for key, value in document.items():
        spec = table.spec(key)
        where = f"{path}{key}"
        if spec is None:
            ctx.b.issue("schema", ctx.src, ctx.subject, f"unknown key {where}")
        elif isinstance(spec, store.Array) and isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    _unknown(
                        ctx,
                        {str(k): v for k, v in item.items()},
                        spec.table,
                        f"{where}[{index}].",
                    )
        elif isinstance(spec, store.Table) and spec.keys and isinstance(value, dict):
            _unknown(ctx, {str(k): v for k, v in value.items()}, spec, f"{where}.")


def _address(
    b: Builder,
    src: str,
    subject: str,
    entry: Mapping[str, object],
) -> tuple[str, int] | None:
    layout, text = entry.get("layout"), entry.get("address")
    if not isinstance(layout, str) or layout not in b.layouts:
        b.issue("schema", src, subject, f"layout {layout!r}")
        return None
    if not isinstance(text, str) or not vocab.ADDRESS.fullmatch(text):
        b.issue(
            "schema",
            src,
            subject,
            f"address {text!r} of {layout} is not eight lowercase hexadecimal digits",
        )
        return None
    return layout, int(text, 16)


def _refs(value: object, src: str, layout: str | None = None) -> object:
    """References of a nested value of `[interp]`, `[editor]`, or a link."""
    return Ref(value, src, layout) if isinstance(value, str) else value


def _evidence(items: Sequence[Mapping[str, object]], src: str) -> list[dict[str, object]]:
    """Evidence items with a reference-form `to` as a reference."""
    found: list[dict[str, object]] = []
    for raw_item in items:
        item: dict[str, object] = dict(raw_item)
        target = item.get("to")
        if isinstance(target, str) and "/" in target:
            item["to"] = Ref(target, src)
        found.append(item)
    return found


def _keys(
    props: Mapping[str, object],
    src: str,
    layout: str | None = None,
) -> dict[str, object]:
    """Keys of a meaning or a symbol with their references."""
    found: dict[str, object] = dict(props)
    interp = found.get("interp")
    if isinstance(interp, dict) and "kernel" in interp:
        found["interp"] = {
            **interp,
            "kernel": _refs(interp["kernel"], src, layout),
        }
    editor = found.get("editor")
    if isinstance(editor, dict) and "static_axis_operand" in editor:
        found["editor"] = {
            **editor,
            "static_axis_operand": _refs(editor["static_axis_operand"], src, layout),
        }
    return found


def _meaning_analogs(ctx: _MeaningCtx, document: Mapping[str, object]) -> None:
    for entry in _as_dict_list(document.get("analog")):
        to, note = entry.get("to"), entry.get("note")
        if (
            not isinstance(to, str)
            or not MEANING_REF.fullmatch(to)
            or to.rsplit("/", 1)[1] not in vocab.MEANING_KINDS
        ):
            ctx.b.issue("schema", ctx.src, ctx.subject, "an analog must name a meaning")
            continue
        if not isinstance(note, str) or not note.strip():
            ctx.b.issue(
                "schema",
                ctx.src,
                ctx.subject,
                "an analog needs a note about similarities and differences",
            )
            continue
        ctx.b.table(
            ctx.group, "analog", {"to": Ref(to, ctx.src, meaning_only=True), "note": note}, ctx.src
        )


def _meaning_symbols(
    ctx: _MeaningCtx,
    document: Mapping[str, object],
    *,
    semantic: bool,
) -> dict[str, SymbolKey]:
    keys: dict[str, SymbolKey] = {}
    for index, entry in enumerate(_as_dict_list(document.get("symbol"))):
        place = _address(ctx.b, ctx.src, f"{ctx.subject} symbol {index}", entry)
        if place is None:
            continue
        layout, address = place
        props = {key: value for key, value in entry.items() if key not in ADDRESS_KEYS}
        evidence_items = _as_dict_list(entry.get("evidence"))
        key = ctx.b.symbol(
            layout,
            ctx.kind,
            address,
            ctx.src,
            group=ctx.group,
            strength="file",
            props=_keys(props, ctx.src, layout),
            evidence=_evidence(evidence_items, ctx.src),
        )
        keys.setdefault(layout, key)
        if entry.get("evidence"):
            ctx.b.file_evidence.add(key)
        generated = entry.get("name")
        generated_name = generated if isinstance(generated, str) and generated else None
        if semantic and generated:
            ctx.b.issue(
                "names", ctx.src, key.key, "a symbol of a named meaning carries a generated name"
            )
        if not semantic and not generated:
            ctx.b.issue(
                "names", ctx.src, key.key, "a symbol of an unnamed meaning lacks its generated name"
            )
        raw_former = entry.get("former", ())
        former_list = raw_former if isinstance(raw_former, list) else ()
        former = tuple(_former_name(str(text)) for text in former_list)
        ctx.b.file_names[key] = (generated_name if not semantic else None, former, ctx.src)
        if generated_name is not None and not semantic:
            ctx.b.generated[key] = generated_name
    return keys


def _meaning_statuses(ctx: _MeaningCtx, document: Mapping[str, object]) -> None:
    for entry in _as_dict_list(document.get("status")):
        layout = entry.get("layout")
        if not isinstance(layout, str) or layout not in ctx.b.layouts:
            ctx.b.issue("schema", ctx.src, ctx.subject, f"status layout {layout!r}")
            continue
        state = entry.get("state")
        if not isinstance(state, str) or state not in vocab.STATUS_STATES:
            ctx.b.issue("schema", ctx.src, ctx.subject, f"status state {state!r} on {layout}")
            continue
        props = {
            key: value for key, value in entry.items() if key not in ("layout", "state", "evidence")
        }
        ctx.b.status(
            ctx.group,
            layout,
            state,
            ctx.src,
            props=props,
            evidence=_evidence(_as_dict_list(entry.get("evidence")), ctx.src),
        )


def _meaning_links(ctx: _MeaningCtx, document: Mapping[str, object]) -> None:
    for entry in _as_dict_list(document.get("link")):
        to = entry.get("to")
        link_type = entry.get("type")
        if not isinstance(to, str) or not isinstance(link_type, str):
            ctx.b.issue("schema", ctx.src, ctx.subject, "a link without type or to")
            continue
        props = {
            key: value for key, value in entry.items() if key not in ("type", "to", "evidence")
        }
        via = props.get("via")
        if isinstance(via, list):
            props["via"] = [_refs(item, ctx.src) for item in via]
        evidence = _evidence(_as_dict_list(entry.get("evidence")), ctx.src)
        ctx.b.link(
            ctx.group,
            link_type,
            Ref(to, ctx.src),
            ctx.src,
            props=props,
            evidence=evidence,
            layouts=store.link_layouts(entry) or None,
        )


def _meaning_tables(ctx: _MeaningCtx, document: Mapping[str, object]) -> None:
    raw_sources = document.get("source", ())
    if isinstance(raw_sources, list):
        for item in raw_sources:
            ctx.b.table(ctx.group, "source", item, ctx.src)
    for binding in _as_dict_list(document.get("diagnostic")):
        ctx.b.table(
            ctx.group,
            "diagnostic",
            {**binding, "evidence": _evidence(_as_dict_list(binding.get("evidence")), ctx.src)},
            ctx.src,
        )


def _meaning(
    b: Builder,
    kind: str,
    name: str,
    document: Mapping[str, object],
    src: str,
) -> dict[str, SymbolKey]:
    """Declare a meaning file; returns {layout: symbol key} of its entries."""
    group = (kind, "file", name)
    subject = f"{name}/{kind}"
    ctx = _MeaningCtx(b, kind, group, subject, src)
    b.files[(kind, name)] = (group, src)
    semantic = bool(vocab.SEMANTIC_NAME.fullmatch(name))
    if semantic:
        b.name(group, name, "file", src)
    elif not vocab.GENERATED_NAME.fullmatch(name):
        b.issue("names", src, subject, "a file name is a semantic or a generated name")
    raw_former = document.get("former", ())
    if isinstance(raw_former, list):
        for former in raw_former:
            b.name(group, former, "former", src)
    props = {
        key: value
        for key, value in document.items()
        if key not in MEANING_ARRAYS + TABLE_KEYS + ("former",)
    }
    for key in ("editor", "channel"):
        if key in document:
            props[key] = document[key]
    b.props(group, _keys(props, src), src)
    if document.get("ledger"):
        b.stash.setdefault("ledger_rows", []).append((kind, name, document["ledger"], src))
    _meaning_tables(ctx, document)
    _meaning_analogs(ctx, document)
    keys = _meaning_symbols(ctx, document, semantic=semantic)
    _meaning_statuses(ctx, document)
    _meaning_links(ctx, document)
    return keys


def _former_name(text: str) -> str:
    """The name of a former full reference, or a former name."""
    return text.split("/", 1)[0]


def _field(b: Builder, name: str, document: Mapping[str, object], src: str) -> str | None:
    """Declare a field file; returns the source reference of an `ecu_ram`
    field, or None."""
    props: dict[str, object] = {key: value for key, value in document.items() if key != "signal"}
    refs: dict[str, list[Ref]] = {}
    signal = document.get("signal")
    if isinstance(signal, str):
        refs["signal"] = [Ref(signal, src)]
    source: str | None = None
    if document.get("origin") == "ecu_ram" and isinstance(props.get("source"), str):
        raw_source = props.pop("source")
        if isinstance(raw_source, str):
            source = raw_source
            refs["source"] = [Ref(source, src, TELEMETRY_LAYOUT)]
    b.entity("field", name, src, props=props, refs=refs)
    return source


def _signal(b: Builder, slug: str, document: Mapping[str, object], src: str) -> None:
    """Declare a signal file: the meaning references of `observes` name the
    `7mfk` symbols of their meanings, and its allocation references stay
    text, which `relate` checks."""
    props: dict[str, object] = {key: value for key, value in document.items() if key != "observes"}
    raw_observes = document.get("observes", [])
    observes: list[str]
    if not isinstance(raw_observes, list) or not all(
        isinstance(item, str) for item in raw_observes
    ):
        b.issue("schema", src, f"{slug}/signal", "observes is no array of references")
        observes = []
    else:
        observes = [item for item in raw_observes if isinstance(item, str)]
    allocated = [item for item in observes if not MEANING_REF.fullmatch(item)]
    if allocated:
        props["observes"] = allocated
        b.stash.setdefault(__name__, []).append((slug, src, allocated))
    refs: list[Ref | str] = [
        Ref(item, src, TELEMETRY_LAYOUT) if MEANING_REF.fullmatch(item) else item
        for item in observes
    ]
    b.entity("signal", slug, src, props=props, refs={"observes": refs} if refs else None)


def _architecture_steps(
    b: Builder,
    entity: Entity,
    document: Mapping[str, object],
    home: str,
    src: str,
) -> None:
    slug = entity.slug
    steps = document.get("step", [])
    if not isinstance(steps, list) or any(not isinstance(step, dict) for step in steps):
        b.issue("schema", src, f"{slug}/chain", "step is no array of tables")
        return
    for index, raw_step in enumerate(steps, 1):
        step: dict[str, object] = {str(k): v for k, v in raw_step.items()}
        from_ref = step.get("from")
        to_ref = step.get("to")
        if not isinstance(from_ref, str) or not isinstance(to_ref, str):
            b.issue("schema", src, f"{slug}/chain#{index}", "from and to must be references")
            continue
        via = step.get("via", [])
        if not isinstance(via, list) or any(not isinstance(ref, str) for ref in via):
            b.issue("schema", src, f"{slug}/chain#{index}", "via is no array of references")
            continue
        via_refs = [Ref(ref, src, home, strict=True) for ref in via if isinstance(ref, str)]
        entry: dict[str, object] = {
            "from": Ref(from_ref, src, home, strict=True),
            "to": Ref(to_ref, src, home, strict=True),
            "effect": step.get("effect"),
            "sign": step.get("sign"),
            "via": via_refs,
            "note": step.get("note"),
            "specs": step.get("specs"),
        }
        if "research" in step:
            entry["research"] = step["research"]
        entity.steps.append(entry)


def _architecture(
    b: Builder,
    kind: str,
    slug: str,
    document: Mapping[str, object],
    src: str,
) -> None:
    """Architecture references resolve on the entity's home layout."""
    fields = {
        "block": ("stage",),
        "endpoint": ("block", "registers", "functions"),
        "chain": ("output",),
    }.get(kind, ())
    props = {key: value for key, value in document.items() if key not in (*fields, "step")}
    home = document.get("home", "7mfk")
    if not isinstance(home, str) or home not in b.layouts:
        b.issue("schema", src, f"{slug}/{kind}", "home must name a declared layout")
        return
    references: dict[str, list[Ref]] = {}
    for field in fields:
        value = document.get(field)
        if value is None:
            continue
        listed = [value] if field in ("stage", "block", "output") else value
        if not isinstance(listed, list) or any(not isinstance(ref, str) for ref in listed):
            b.issue("schema", src, f"{slug}/{kind}", f"{field} is no array of references")
            continue
        references[field] = [
            Ref(ref, src, home, strict=True) for ref in listed if isinstance(ref, str)
        ]
    entity = b.entity(kind, slug, src, props=props, refs=references)
    if kind == "chain":
        _architecture_steps(b, entity, document, home, src)


def _target_props(entry: Mapping[str, object], layout: str, src: str) -> dict[str, object]:
    props: dict[str, object] = {
        key: value for key, value in entry.items() if key not in ("layout", "status")
    }
    for key, field in TARGET_REFS.items():
        table = props.get(key)
        if isinstance(table, dict):
            props[key] = {
                name: (
                    {**item, field: Ref(item[field], src, layout)}
                    if isinstance(item, dict) and field in item
                    else item
                )
                for name, item in table.items()
            }
    for key, field in TARGET_ARRAYS.items():
        array = props.get(key)
        if isinstance(array, list):
            props[key] = [
                {**item, field: Ref(item[field], src, layout)}
                if isinstance(item, dict) and field in item
                else item
                for item in array
            ]
    for key in TARGET_TABLES:
        table = props.get(key)
        if isinstance(table, dict):
            props[key] = {
                name: Ref(item, src, layout) if isinstance(item, str) else item
                for name, item in table.items()
            }
    for key in TARGET_LISTS:
        items = props.get(key)
        if isinstance(items, list):
            props[key] = [Ref(item, src) if isinstance(item, str) else item for item in items]
    return props


def _feature(b: Builder, slug: str, document: Mapping[str, object], src: str) -> None:
    props = {key: value for key, value in document.items() if key not in ("target", "requires")}
    refs: dict[str, list[Ref]] | None = None
    requires = document.get("requires")
    if requires is not None:
        if not isinstance(requires, list) or not all(isinstance(item, str) for item in requires):
            b.issue("schema", src, f"{slug}/feature", "requires is no array of references")
        else:
            refs = {"requires": [Ref(item, src) for item in requires if isinstance(item, str)]}
    b.entity("feature", slug, src, props=props, refs=refs)
    for entry in _as_dict_list(document.get("target")):
        layout = entry.get("layout")
        if not isinstance(layout, str) or layout not in b.layouts:
            b.issue("schema", src, f"{slug}/feature", f"target layout {layout!r}")
            continue
        raw_status = entry.get("status")
        status = raw_status if isinstance(raw_status, str) else None
        b.target(slug, layout, src, status=status, props=_target_props(entry, layout, src))
