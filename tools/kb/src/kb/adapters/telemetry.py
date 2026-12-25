"""The CAN telemetry v3 profile of JK08A (tools/kb/SPEC.md, section 7.9).

`tools/kb/projections.toml` registers the generated telemetry profile.

- Each `[[field]]` gives the `field` entity of its `name` with `kind` as
  `origin`, `width`, `signed`, and its placement (`frame`, `offset`) in the
  Multi-ID stream (`base_can_id + frame`). The signal whose `current_fields`
  lists the field is its `signal`, and its `dashboard` table, where declared,
  is its `dashboard`.
- The source of an `ecu_ram` field is the `7mfk` symbol at its address. Its
  `scale` parses into the source meaning unless it is the raw-count storage
  view (`raw count`).
- The source of a field of another origin is the allocation, named after the
  field without `_raw`, of the feature that owns its address (`layouts.origin_regions`).
- The wire constants and `[[frame]]` schedule become keys of the
  `can_telemetry` feature; the mailbox and table/configuration/state addresses
  become keys of its `7mfk` target. The feature `requires` every field it
  declares.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo, store
from kb.adapters import layouts
from kb.model import SymbolKey
from kb.repo import KbError
from kb.values import hexed

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kb.model import Builder, Entity, Model

PROFILE = Path("patches/can_telemetry/can-telemetry-profile.toml")
LAYOUT = Path("patches/can_telemetry/can-telemetry-layout.toml")
RESERVATIONS = Path("patches/jk08a-runtime-reservations.toml")
SCHEMA_VERSION = 3
CANONICAL = "7mfk"
FEATURE = "can_telemetry"
STORED_COUNT_SCALE = "raw count"
WIRE_KEYS = (
    "protocol_version",
    "byte_order",
    "candidate_can_id",
    "control_can_id_offset",
    "candidate_tick_divisor",
    "base_tick_numerator",
    "pphi_hz",
    "core_frame_count",
    "watch_frame_offset",
    "watch_max_groups",
    "watch_max_bytes_per_group",
)
ADDRESS_KEYS = ("table_address", "table_end", "configuration_address", "state_address")
DOCUMENT_KEYS = frozenset(
    {
        "schema_version",
        "rom",
        "mailbox",
        "frame",
        "field",
        *WIRE_KEYS,
        *ADDRESS_KEYS,
    }
)
FRAME_KEYS = frozenset({"frame", "name", "rate_div", "phase"})
FIELD_KEYS = frozenset({"name", "frame", "offset", "width", "source", "kind", "signed", "scale"})
OPTIONAL_FIELD_KEYS = frozenset({"dashboard"})
KINDS = ("ecu_ram", "rom_configuration", "runtime_state", "telemetry_state")

NUMBER = r"\d+(?:\.\d+)?"
TERM = rf"(?:raw|{NUMBER})"
SCALE = re.compile(
    rf"(?P<candidate>candidate\s+)?(?P<arithmetic>{TERM}(?:\s*[-+*/]\s*{TERM})*)"
    r"\s+(?P<unit>[^\s,;]+)[,;]?\s*(?P<rest>.*)",
    re.DOTALL,
)
SECOND = re.compile(r"\braw\s*[-+*/]|[-+*/]\s*raw\b")
RAW = re.compile(r"\braw\b")
ENUMERATION = "enumeration: "
BITS = "bits: "
NAMED = {"value": ENUMERATION, "bit": BITS}
ENTRY = re.compile(r"(\d+) ([A-Z][A-Z0-9_]*)")


@dataclass(frozen=True)
class _ProfileCtx:
    b: Builder
    regions: Mapping[str, Sequence[tuple[int, int, str]]]
    src: str
    units: frozenset[str]
    owners: Mapping[str, str]
    scaled: set[SymbolKey]


def inputs(root: Path) -> list[str]:
    _ = root
    return [PROFILE.as_posix(), LAYOUT.as_posix(), RESERVATIONS.as_posix()]


def parse_scale(text: str, units: frozenset[str] | set[str]) -> dict[str, object] | None:
    """The keys that the scale of an `ecu_ram` field gives its source meaning,
    or None for a string that the parser cannot split."""
    match = SCALE.fullmatch(text)
    if match is not None:
        arithmetic, unit, rest = match["arithmetic"], match["unit"], match["rest"]
        if len(RAW.findall(arithmetic)) != 1 or unit not in units or SECOND.search(rest):
            return None
        keys: dict[str, object] = {
            "scale": re.sub(r"\s+", "", arithmetic).replace("raw", "x"),
            "unit": unit,
        }
        if match["candidate"]:
            keys["scale_level"] = "candidate"
        if rest:
            keys["summary"] = rest
        return keys
    for key, prefix in NAMED.items():
        if text.startswith(prefix):
            parts = text[len(prefix) :].split(", ")
            matches = [ENTRY.fullmatch(item) for item in parts]
            matched = [item for item in matches if item is not None]
            if len(matched) == len(parts):
                return {key: [{key: int(item[1]), "name": item[2].lower()} for item in matched]}
    return None


def _regions(b: Builder, root: Path) -> dict[str, list[tuple[int, int, str]]]:
    layout = tomllib.loads((root / LAYOUT).read_text(encoding="utf-8"))
    ledger = tomllib.loads((root / RESERVATIONS).read_text(encoding="utf-8"))
    active = [
        (int(row["start"]), int(row["end"]), layouts.canonical_owner(str(row["owner"]), root))
        for row in ledger["active_ram"]
    ]
    b.stash.setdefault("feature_ram", active)
    return layouts.origin_regions(layout, active, root)


def declare(b: Builder, root: Path) -> None:
    declare_profile(
        b,
        tomllib.loads((root / PROFILE).read_text(encoding="utf-8")),
        _regions(b, root),
        PROFILE.as_posix(),
    )


def _declare_frames(
    b: Builder,
    document: Mapping[str, object],
    src: str,
) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    raw_frames = document.get("frame", ())
    items = raw_frames if isinstance(raw_frames, list) else ()
    for index, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            continue
        item: dict[str, object] = {str(k): v for k, v in raw_item.items()}
        if set(item) != FRAME_KEYS:
            b.issue(
                "schema",
                src,
                f"frame.{item.get('frame', index)}",
                f"keys {sorted(item)}; the adapter reads {sorted(FRAME_KEYS)}",
            )
            continue
        frames.append(item)
    return frames


def _declare_ecu_field(
    ctx: _ProfileCtx,
    item: Mapping[str, object],
    subject: str,
    props: dict[str, object],
    refs: dict[str, list[object]],
) -> bool:
    key = _ecu_source(ctx.b, item, ctx.src, subject)
    if key is None:
        return False
    refs["source"] = [key]
    scale_val = str(item["scale"])
    if scale_val == STORED_COUNT_SCALE:
        props["scale"] = STORED_COUNT_SCALE
        parsed: dict[str, object] | None = {}
    else:
        parsed = parse_scale(scale_val, ctx.units)
    if parsed is None:
        ctx.b.issue(
            "fields",
            ctx.src,
            subject,
            f"scale {item['scale']!r} gives the source meaning no keys",
        )
    else:
        ctx.b.props(key, parsed, ctx.src)
        if "unit" in parsed:
            ctx.scaled.add(key)
    return True


def _declare_field(
    ctx: _ProfileCtx,
    item: Mapping[str, object],
    seen: set[str],
) -> tuple[str, str] | None:
    name = item.get("name")
    subject = f"field.{name}"
    missing = FIELD_KEYS - set(item)
    unknown = set(item) - FIELD_KEYS - OPTIONAL_FIELD_KEYS
    if missing or unknown or not isinstance(name, str):
        ctx.b.issue(
            "schema", ctx.src, subject, f"missing {sorted(missing)}; unknown {sorted(unknown)}"
        )
        return None
    if name in seen:
        ctx.b.issue("schema", ctx.src, subject, "a second field of the name")
        return None
    seen.add(name)
    kind = item["kind"]
    props: dict[str, object] = {
        "origin": kind,
        "width": item["width"],
        "signed": item["signed"],
        "frame": item["frame"],
        "offset": item["offset"],
    }
    if "dashboard" in item:
        props["dashboard"] = item["dashboard"]
    refs: dict[str, list[object]] = {}
    signal = ctx.owners.get(name)
    if signal is not None:
        refs["signal"] = [("signal", signal)]
    elif kind == "ecu_ram":
        ctx.b.issue("fields", ctx.src, subject, "an ecu_ram field that no signal lists")
    if kind == "ecu_ram":
        if not _declare_ecu_field(ctx, item, subject, props, refs):
            return None
    elif isinstance(kind, str) and kind in ctx.regions:
        source = _allocation(ctx.b, item, ctx.regions[kind], ctx.src, subject)
        if source is None:
            return None
        props.update(source=source, scale=item["scale"])
    else:
        ctx.b.issue("schema", ctx.src, subject, f"kind {kind!r}")
        return None
    ctx.b.entity("field", name, ctx.src, props=props, refs=refs)
    return ("field", name)


def declare_profile(
    b: Builder,
    document: Mapping[str, object],
    regions: Mapping[str, Sequence[tuple[int, int, str]]],
    src: str,
) -> None:
    if document.get("schema_version") != SCHEMA_VERSION:
        b.issue(
            "schema",
            src,
            "schema_version",
            f"schema_version {document.get('schema_version')!r}; "
            f"the adapter reads {SCHEMA_VERSION}",
        )
        return
    for name in sorted(set(document) - DOCUMENT_KEYS):
        b.issue("schema", src, name, "unknown key")
    if document.get("rom") not in b.layouts[CANONICAL].images:
        b.issue("schema", src, "rom", f"{document.get('rom')!r} is no image of {CANONICAL}")
        return
    frames = _declare_frames(b, document, src)
    b.entity(
        "feature",
        FEATURE,
        src,
        props={
            **{name: document[name] for name in WIRE_KEYS if name in document},
            "frames": frames,
        },
    )
    b.target(
        FEATURE,
        CANONICAL,
        src,
        props={
            "mailbox_index": document.get("mailbox"),
            **{name: hexed(document[name]) for name in ADDRESS_KEYS if name in document},
        },
    )
    units = frozenset(b.config.get("vocab", {}).get("unit", ()))
    owners = b.stash.get("signal_fields", {})
    scaled = b.stash.setdefault("telemetry_units", set())
    ctx = _ProfileCtx(b, regions, src, units, owners, scaled)
    seen: set[str] = set()
    declared: list[tuple[str, str]] = []
    raw_fields = document.get("field", ())
    field_items = raw_fields if isinstance(raw_fields, list) else ()
    for raw_item in field_items:
        if not isinstance(raw_item, dict):
            continue
        item: dict[str, object] = {str(k): v for k, v in raw_item.items()}
        entity_ref = _declare_field(ctx, item, seen)
        if entity_ref is not None:
            declared.append(entity_ref)
    b.entity("feature", FEATURE, src, refs={"requires": declared})
    for name, signal in sorted(owners.items()):
        if name not in seen:
            b.issue(
                "references",
                src,
                f"signal.{signal}",
                f"current field {name} is no field of the profile",
            )


def _ecu_source(b: Builder, item: Mapping[str, object], src: str, subject: str) -> SymbolKey | None:
    raw_address = item["source"]
    if not isinstance(raw_address, int):
        b.issue("fields", src, subject, f"ecu_ram source {raw_address!r} is not an integer")
        return None
    address = raw_address
    kind = b.data_kind(CANONICAL, address)
    inside = any(start <= address < end for start, end, _ in b.stash.get("feature_ram", ()))
    if kind is None or inside:
        b.issue(
            "fields",
            src,
            subject,
            f"ecu_ram source {address:08x} lies outside the RAM and peripherals "
            "of the stock program",
        )
        return None
    name = str(item["name"])
    group = (kind, "field", name)
    key = b.symbol(CANONICAL, kind, address, src, group=group, strength="field")
    b.name(group, name.removesuffix("_raw"), "field", src)
    return key


def _allocation(
    b: Builder,
    item: Mapping[str, object],
    spans: Sequence[tuple[int, int, str]],
    src: str,
    subject: str,
) -> str | None:
    raw_address, raw_width = item["source"], item["width"]
    if not isinstance(raw_address, int) or not isinstance(raw_width, int):
        b.issue("fields", src, subject, f"{item['kind']} source/width must be integers")
        return None
    address, width = raw_address, raw_width
    owner = next(
        (feature for start, end, feature in spans if start <= address and address + width <= end),
        None,
    )
    if owner is None:
        b.issue(
            "fields",
            src,
            subject,
            f"{item['kind']} source {address:08x} lies outside "
            f"{', '.join(f'{start:08x}-{end:08x}' for start, end, _ in spans)}",
        )
        return None
    name = str(item["name"]).removesuffix("_raw")
    entry = {"address": hexed(address), "width": width}
    allocations = b.target(owner, CANONICAL, src).props.setdefault("allocations", {})
    if allocations.setdefault(name, entry) != entry:
        b.issue(
            "audit",
            src,
            f"{owner}.{name}",
            f"allocation {entry} disagrees with {allocations[name]}",
        )
    return f"{owner}.{name}"


def relate(b: Builder, root: Path) -> None:
    pass


# Projection ----------------------------------------------------------------

HEADER = """\
# Authoritative CAN Telemetry v3 wire schema and exact JK08A producer binding.
#
# Multi-ID staggered framing over base_can_id + 0..8 (72/72 data bytes, zero
# padding) plus optional Dynamic Watch on base_can_id + 9 and unified control
# on base_can_id + 0x0F. The generator expands every core frame into 8 byte-
# source pointers for the SH-2E capture loop and emits a ROM-neutral host
# schema and auto-generated Dynamic Watch RAM catalog.
"""
TOP = ("schema_version", "rom", "mailbox", *WIRE_KEYS, *ADDRESS_KEYS)
FRAME_ORDER = ("frame", "name", "rate_div", "phase")
FIELD_ORDER = ("name", "frame", "offset", "width", "source", "kind", "signed", "scale")
DASHBOARD_ORDER = tuple(name for name, _ in store.DASHBOARD.keys)
HEXADECIMAL = {
    "candidate_can_id": "0x{:X}",
    "control_can_id_offset": "0x{:X}",
    "source": "0x{:08X}",
    **dict.fromkeys(ADDRESS_KEYS, "0x{:08X}"),
}
EXPR_PART = re.compile(r"x|\d+(?:\.\d+)?|[-+*/]")


def fields(model: Model) -> list[Entity]:
    """The field entities in wire order: by frame, then byte offset."""
    found = [entity for (kind, _), entity in sorted(model.entities.items()) if kind == "field"]
    return sorted(
        found, key=lambda entity: (entity.props.get("frame", -1), entity.props.get("offset", -1))
    )


def scale_text(props: Mapping[str, object]) -> str | None:
    """The profile string of the scale of a meaning."""
    scale, unit = props.get("scale"), props.get("unit")
    if isinstance(scale, str) and isinstance(unit, str):
        parts = [match.group(0) for match in EXPR_PART.finditer(scale)]
        if "".join(parts) != re.sub(r"\s+", "", scale):
            return None
        text = " ".join("raw" if part == "x" else part for part in parts) + f" {unit}"
        return f"candidate {text}" if props.get("scale_level") == "candidate" else text
    for key, prefix in NAMED.items():
        entries = props.get(key)
        if isinstance(entries, list) and entries:
            return prefix + ", ".join(
                f"{item[key]} {str(item['name']).upper()}"
                for item in sorted(entries, key=lambda item: item[key])
            )
    return None


def profile_document(model: Model) -> dict[str, object]:
    """The document of the v3 profile from the fields, feature, and 7mfk target."""
    feature = model.entities.get(("feature", FEATURE))
    target = model.targets.get((FEATURE, CANONICAL))
    if feature is None or target is None:
        raise KbError(f"the model holds no {FEATURE} feature with a {CANONICAL} target", code=3)
    allocations = {
        f"{owner}.{name}": entry
        for (owner, layout), held in sorted(model.targets.items())
        if layout == CANONICAL
        for name, entry in held.props.get("allocations", {}).items()
    }
    field_entries: list[dict[str, object]] = []
    document: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "rom": model.layouts[CANONICAL].image,
        "mailbox": target.props.get("mailbox_index"),
        **{key: feature.props.get(key) for key in WIRE_KEYS},
        **{key: int(target.props[key], 16) for key in ADDRESS_KEYS if key in target.props},
        "frame": [dict(item) for item in feature.props.get("frames", ())],
        "field": field_entries,
    }
    for entity in fields(model):
        props = entity.props
        item: dict[str, object] = {
            "name": entity.slug,
            "frame": props.get("frame"),
            "offset": props.get("offset"),
            "width": props.get("width"),
            "kind": props.get("origin"),
            "signed": props.get("signed"),
            **_source(model, entity, allocations),
        }
        if props.get("dashboard"):
            item["dashboard"] = props["dashboard"]
        field_entries.append(item)
    return document


def _source(
    model: Model,
    entity: Entity,
    allocations: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    props = entity.props
    if props.get("origin") != "ecu_ram":
        source_name = props.get("source")
        entry = allocations.get(source_name) if isinstance(source_name, str) else None
        if entry is None:
            raise KbError(
                f"{entity.key}: source {source_name!r} is no allocation of a {CANONICAL} target",
                code=3,
            )
        return {"source": int(str(entry["address"]), 16), "scale": props.get("scale")}
    keys = entity.refs.get("source", ())
    if len(keys) != 1 or not isinstance(keys[0], SymbolKey) or keys[0].layout != CANONICAL:
        raise KbError(f"{entity.key}: the source names no {CANONICAL} symbol", code=3)
    if props.get("scale") == STORED_COUNT_SCALE:
        return {"source": keys[0].address, "scale": STORED_COUNT_SCALE}
    meaning = model.meaning_of(keys[0])
    scale = scale_text(meaning.props) if meaning is not None else None
    if meaning is not None and not any(
        key in meaning.props for key in ("scale", "unit", "value", "bit")
    ):
        scale = STORED_COUNT_SCALE
    return {"source": keys[0].address, "scale": scale}


def _toml(key: str, value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return HEXADECIMAL.get(key, "{}").format(value)
    if isinstance(value, str):
        return f'"{store.escape(value)}"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml(key, item) for item in value) + "]"
    raise KbError(f"no profile form of {key} = {value!r}", code=3)


def _assignment(key: str, value: object) -> list[str]:
    if isinstance(value, str) and len(value) > store.SHORT:
        return list(store.string_lines(value, f"{key} = ", ""))
    return [f"{key} = {_toml(key, value)}"]


def _block(
    header: str | None,
    item: Mapping[str, object],
    order: Sequence[str],
    subject: str,
    *,
    optional: bool = False,
) -> str:
    unknown = sorted(set(item) - set(order) - {"dashboard"})
    missing = [] if optional else [key for key in order if item.get(key) is None]
    if unknown or missing:
        raise KbError(f"{subject}: unknown keys {unknown}, no value of {missing}", code=3)
    lines = [header] if header is not None else []
    for key in order:
        if item.get(key) is not None:
            lines += _assignment(key, item[key])
    blocks = ["\n".join(lines)]
    table = header.strip("[]") if header is not None else None
    dashboard = item.get("dashboard")
    if isinstance(dashboard, dict) and dashboard:
        blocks.append(
            _block(
                f"[{table}.dashboard]",
                {str(k): v for k, v in dashboard.items()},
                DASHBOARD_ORDER,
                f"{subject}.dashboard",
                optional=True,
            )
        )
    return "\n\n".join(blocks)


def render_profile(document: Mapping[str, object]) -> str:
    """The text of `patches/can_telemetry/can-telemetry-profile.toml` from its document."""
    top = {key: value for key, value in document.items() if key not in ("frame", "field")}
    blocks = [HEADER + "\n" + _block(None, top, TOP, "profile")]
    raw_frames = document.get("frame", ())
    if isinstance(raw_frames, list):
        for item in raw_frames:
            if isinstance(item, dict):
                typed_frame: dict[str, object] = {str(k): v for k, v in item.items()}
                blocks.append(
                    _block(
                        "[[frame]]",
                        typed_frame,
                        FRAME_ORDER,
                        f"frame.{typed_frame.get('frame')}",
                    )
                )
    raw_fields = document.get("field", ())
    if isinstance(raw_fields, list):
        for item in raw_fields:
            if isinstance(item, dict):
                typed_field: dict[str, object] = {str(k): v for k, v in item.items()}
                blocks.append(
                    _block(
                        "[[field]]",
                        typed_field,
                        FIELD_ORDER,
                        f"field.{typed_field.get('name')}",
                    )
                )
    return "\n\n".join(blocks) + "\n"


def _scales(document: Mapping[str, object]) -> tuple[dict[str, object], dict[object, object]]:
    scales: dict[object, object] = {}

    def strip(item: Mapping[str, object]) -> dict[str, object]:
        if item.get("kind") != "ecu_ram":
            return dict(item)
        scales[item.get("name")] = item.get("scale")
        return {key: value for key, value in item.items() if key != "scale"}

    raw_fields = document.get("field", ())
    field_list = (
        [
            strip({str(k): v for k, v in item.items()})
            for item in raw_fields
            if isinstance(item, dict)
        ]
        if isinstance(raw_fields, list)
        else []
    )
    found: dict[str, object] = {**document, "field": field_list}
    return found, scales


def scale_changes(
    text: str,
    document: Mapping[str, object],
) -> list[tuple[object, object, object]]:
    held = tomllib.loads(text)
    if render_profile(held) != text:
        raise KbError(f"{PROFILE.as_posix()} is not in the form of its projection", code=3)
    before, old = _scales(held)
    after, new = _scales(document)
    if before != after:
        raise KbError(
            f"the model changes {PROFILE.as_posix()} beyond the scales of its ecu_ram fields",
            code=3,
        )
    return [(name, old[name], new.get(name)) for name in old if old[name] != new.get(name)]


def profile(root: Path = repo.ROOT) -> str:
    """The text of `patches/can_telemetry/can-telemetry-profile.toml` from the model."""
    from kb import compile as kb_compile  # noqa: PLC0415

    return render_profile(profile_document(kb_compile.cached(root)))
