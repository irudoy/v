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

from pathlib import Path
import re
import tomllib

from kb import repo, store
from kb.adapters import layouts
from kb.model import SymbolKey
from kb.repo import KbError
from kb.values import hexed

PROFILE = Path("patches/can-telemetry-profile.toml")
LAYOUT = Path("patches/can-telemetry-layout.toml")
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


def inputs(root):
    return [PROFILE.as_posix(), LAYOUT.as_posix(), RESERVATIONS.as_posix()]


def parse_scale(text, units):
    """The keys that the scale of an `ecu_ram` field gives its source meaning,
    or None for a string that the parser cannot split."""
    match = SCALE.fullmatch(text)
    if match:
        arithmetic, unit, rest = match["arithmetic"], match["unit"], match["rest"]
        if len(RAW.findall(arithmetic)) != 1 or unit not in units or SECOND.search(rest):
            return None
        keys = {"scale": re.sub(r"\s+", "", arithmetic).replace("raw", "x"), "unit": unit}
        if match["candidate"]:
            keys["scale_level"] = "candidate"
        if rest:
            keys["summary"] = rest
        return keys
    for key, prefix in NAMED.items():
        if text.startswith(prefix):
            entries = [ENTRY.fullmatch(item) for item in text[len(prefix) :].split(", ")]
            if all(entries):
                return {key: [{key: int(item[1]), "name": item[2].lower()} for item in entries]}
    return None


def _regions(b, root):
    layout = tomllib.loads((root / LAYOUT).read_text(encoding="utf-8"))
    ledger = tomllib.loads((root / RESERVATIONS).read_text(encoding="utf-8"))
    active = [(row["start"], row["end"], row["owner"]) for row in ledger["active_ram"]]
    b.stash.setdefault("feature_ram", active)
    return layouts.origin_regions(layout, active)


def declare(b, root):
    declare_profile(
        b,
        tomllib.loads((root / PROFILE).read_text(encoding="utf-8")),
        _regions(b, root),
        PROFILE.as_posix(),
    )


def declare_profile(b, document, regions, src):
    if document.get("schema_version") != SCHEMA_VERSION:
        b.issue(
            "schema",
            src,
            "schema_version",
            f"schema_version {document.get('schema_version')!r}; the adapter reads {SCHEMA_VERSION}",
        )
        return
    for name in sorted(set(document) - DOCUMENT_KEYS):
        b.issue("schema", src, name, "unknown key")
    if document.get("rom") not in b.layouts[CANONICAL].images:
        b.issue("schema", src, "rom", f"{document.get('rom')!r} is no image of {CANONICAL}")
        return
    frames = []
    for index, item in enumerate(document.get("frame", ())):
        if set(item) != FRAME_KEYS:
            b.issue(
                "schema",
                src,
                f"frame.{item.get('frame', index)}",
                f"keys {sorted(item)}; the adapter reads {sorted(FRAME_KEYS)}",
            )
            continue
        frames.append(dict(item))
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
    seen, declared = set(), []
    for item in document.get("field", ()):
        name = item.get("name")
        subject = f"field.{name}"
        missing = FIELD_KEYS - set(item)
        unknown = set(item) - FIELD_KEYS - OPTIONAL_FIELD_KEYS
        if missing or unknown:
            b.issue("schema", src, subject, f"missing {sorted(missing)}; unknown {sorted(unknown)}")
            continue
        if name in seen:
            b.issue("schema", src, subject, "a second field of the name")
            continue
        seen.add(name)
        kind = item["kind"]
        props = {
            "origin": kind,
            "width": item["width"],
            "signed": item["signed"],
            "frame": item["frame"],
            "offset": item["offset"],
        }
        if "dashboard" in item:
            props["dashboard"] = item["dashboard"]
        refs = {}
        signal = owners.get(name)
        if signal is not None:
            refs["signal"] = [("signal", signal)]
        elif kind == "ecu_ram":
            b.issue("fields", src, subject, "an ecu_ram field that no signal lists")
        if kind == "ecu_ram":
            key = _ecu_source(b, item, src, subject)
            if key is None:
                continue
            refs["source"] = [key]
            if item["scale"] == STORED_COUNT_SCALE:
                props["scale"] = STORED_COUNT_SCALE
                parsed = {}
            else:
                parsed = parse_scale(item["scale"], units)
            if parsed is None:
                b.issue(
                    "fields",
                    src,
                    subject,
                    f"scale {item['scale']!r} gives the source meaning no keys",
                )
            else:
                b.props(key, parsed, src)
                if "unit" in parsed:
                    scaled.add(key)
        elif kind in regions:
            source = _allocation(b, item, regions[kind], src, subject)
            if source is None:
                continue
            props.update(source=source, scale=item["scale"])
        else:
            b.issue("schema", src, subject, f"kind {kind!r}")
            continue
        b.entity("field", name, src, props=props, refs=refs)
        declared.append(("field", name))
    b.entity("feature", FEATURE, src, refs={"requires": declared})
    for name, signal in sorted(owners.items()):
        if name not in seen:
            b.issue(
                "references",
                src,
                f"signal.{signal}",
                f"current field {name} is no field of the profile",
            )


def _ecu_source(b, item, src, subject):
    address = item["source"]
    kind = b.data_kind(CANONICAL, address)
    inside = any(start <= address < end for start, end, _ in b.stash.get("feature_ram", ()))
    if kind is None or inside:
        b.issue(
            "fields",
            src,
            subject,
            f"ecu_ram source {address:08x} lies outside the RAM and peripherals of the stock program",
        )
        return None
    name = item["name"]
    group = (kind, "field", name)
    key = b.symbol(CANONICAL, kind, address, src, group=group, strength="field")
    b.name(group, name.removesuffix("_raw"), "field", src)
    return key


def _allocation(b, item, spans, src, subject):
    address, width = item["source"], item["width"]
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
    name = item["name"].removesuffix("_raw")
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


def relate(b, root):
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
    **{key: "0x{:08X}" for key in ADDRESS_KEYS},
}
TOKEN = re.compile(r"x|\d+(?:\.\d+)?|[-+*/]")


def fields(model):
    """The field entities in wire order: by frame, then byte offset."""
    found = [entity for (kind, _), entity in sorted(model.entities.items()) if kind == "field"]
    return sorted(
        found, key=lambda entity: (entity.props.get("frame", -1), entity.props.get("offset", -1))
    )


def scale_text(props):
    """The profile string of the scale of a meaning."""
    scale, unit = props.get("scale"), props.get("unit")
    if isinstance(scale, str) and isinstance(unit, str):
        tokens = TOKEN.findall(scale)
        if "".join(tokens) != re.sub(r"\s+", "", scale):
            return None
        text = " ".join("raw" if token == "x" else token for token in tokens) + f" {unit}"
        return f"candidate {text}" if props.get("scale_level") == "candidate" else text
    for key, prefix in NAMED.items():
        if props.get(key):
            return prefix + ", ".join(
                f"{item[key]} {item['name'].upper()}"
                for item in sorted(props[key], key=lambda item: item[key])
            )
    return None


def profile_document(model):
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
    document = {
        "schema_version": SCHEMA_VERSION,
        "rom": model.layouts[CANONICAL].image,
        "mailbox": target.props.get("mailbox_index"),
        **{key: feature.props.get(key) for key in WIRE_KEYS},
        **{key: int(target.props[key], 16) for key in ADDRESS_KEYS if key in target.props},
        "frame": [dict(item) for item in feature.props.get("frames", ())],
        "field": [],
    }
    for entity in fields(model):
        props = entity.props
        item = {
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
        document["field"].append(item)
    return document


def _source(model, entity, allocations):
    props = entity.props
    if props.get("origin") != "ecu_ram":
        entry = allocations.get(props.get("source"))
        if entry is None:
            raise KbError(
                f"{entity.key}: source {props.get('source')!r} is no allocation of a "
                f"{CANONICAL} target",
                code=3,
            )
        return {"source": int(entry["address"], 16), "scale": props.get("scale")}
    keys = entity.refs.get("source", ())
    if len(keys) != 1 or not isinstance(keys[0], SymbolKey) or keys[0].layout != CANONICAL:
        raise KbError(f"{entity.key}: the source names no {CANONICAL} symbol", code=3)
    if props.get("scale") == STORED_COUNT_SCALE:
        return {"source": keys[0].address, "scale": STORED_COUNT_SCALE}
    meaning = model.meaning_of(keys[0])
    scale = scale_text(meaning.props) if meaning else None
    if meaning is not None and not any(
        key in meaning.props for key in ("scale", "unit", "value", "bit")
    ):
        scale = STORED_COUNT_SCALE
    return {"source": keys[0].address, "scale": scale}


def _toml(key, value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return HEXADECIMAL.get(key, "{}").format(value)
    if isinstance(value, str):
        return f'"{store.escape(value)}"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml(key, item) for item in value) + "]"
    raise KbError(f"no profile form of {key} = {value!r}", code=3)


def _assignment(key, value):
    if isinstance(value, str) and len(value) > store.SHORT:
        return store.string_lines(value, f"{key} = ", "")
    return [f"{key} = {_toml(key, value)}"]


def _block(header, item, order, subject, optional=False):
    unknown = sorted(set(item) - set(order) - {"dashboard"})
    missing = [] if optional else [key for key in order if item.get(key) is None]
    if unknown or missing:
        raise KbError(f"{subject}: unknown keys {unknown}, no value of {missing}", code=3)
    lines = [header] if header else []
    for key in order:
        if item.get(key) is not None:
            lines += _assignment(key, item[key])
    blocks = ["\n".join(lines)]
    table = header.strip("[]") if header else None
    if item.get("dashboard"):
        blocks.append(
            _block(
                f"[{table}.dashboard]",
                item["dashboard"],
                DASHBOARD_ORDER,
                f"{subject}.dashboard",
                optional=True,
            )
        )
    return "\n\n".join(blocks)


def render_profile(document):
    """The text of `patches/can-telemetry-profile.toml` from its document."""
    top = {key: value for key, value in document.items() if key not in ("frame", "field")}
    blocks = [HEADER + "\n" + _block(None, top, TOP, "profile")]
    blocks += [
        _block("[[frame]]", item, FRAME_ORDER, f"frame.{item.get('frame')}")
        for item in document.get("frame", ())
    ]
    blocks += [
        _block("[[field]]", item, FIELD_ORDER, f"field.{item.get('name')}")
        for item in document.get("field", ())
    ]
    return "\n\n".join(blocks) + "\n"


def _scales(document):
    scales = {}

    def strip(item):
        if item.get("kind") != "ecu_ram":
            return item
        scales[item.get("name")] = item.get("scale")
        return {key: value for key, value in item.items() if key != "scale"}

    found = {**document, "field": [strip(item) for item in document.get("field", ())]}
    return found, scales


def scale_changes(text, document):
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
    return [(name, old[name], new[name]) for name in old if old[name] != new.get(name)]


def profile(root=repo.ROOT):
    """The text of `patches/can-telemetry-profile.toml` from the model."""
    from kb import compile

    return render_profile(profile_document(compile.cached(root)))
