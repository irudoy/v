"""Rendering and projection helpers for `kb.adapters.profiles`."""

import csv
import io
from collections import defaultdict

from kb import match, repo, store
from kb.adapters import telemetry
from kb.model import SymbolKey
from kb.repo import KbError

HEADER = (
    "# Exact stock-address and runtime-allocation profiles for near-code ROMs.\n"
    "#\n"
    "# JK08A is an explicit coordinate source for the existing runtime layouts. It\n"
    "# is not a default ROM selector. Every target profile names an exact stock ROM\n"
    "# and all nonuniform stock addresses remain explicit below.\n"
)
# Keys of a profile in the order of the file: the scalars, then the tables.
SCALAR_ORDER = (
    "family",
    "layout_source",
    "inherits",
    "rom_size",
    "rom_delta",
    "ram_delta",
    "free_rom_start",
    "free_rom_end",
    "injected_rom_start",
    "injected_rom_end",
    "free_ram_start",
    "free_ram_end",
    "injected_ram_start",
    "injected_ram_end",
    "map_variant",
    "telemetry_completion_variant",
    "telemetry_unavailable",
    "telemetry_zero_source",
)
TABLE_ORDER = (
    "capabilities",
    "map_families",
    "map_hooks",
    "map_symbols",
    "rolling_hooks",
    "rolling_diagnostics",
    "rolling_symbols",
    "can_hooks",
    "can_symbols",
    "telemetry_sources",
    "extra_cvtc_storage",
    "ignition_state_storage",
    "ignition_unreferenced_routine",
    "cruise_free",
    "eeprom_persistence",
    "evidence",
)
# Tables whose keys sort by name; the storage tables keep the order of their keys.
KEY_TABLES = (
    "map_families",
    "map_hooks",
    "map_symbols",
    "rolling_hooks",
    "rolling_symbols",
    "can_hooks",
    "can_symbols",
)
STORAGE_ORDER = ("adapter_start", "adapter_end", "pointer_table", "copies", "start", "end")
# Numbers that are no 32-bit words; a negative delta is decimal, since TOML
# has no signed hexadecimal integers.
NUMBER_FORMAT = {
    "rom_size": "0x{:X}",
    "feedback_payload_offset": "0x{:X}",
    "mailbox_mask": "0x{:04X}",
    "mailbox_index": "{}",
    "brake_mask": "0x{:02X}",
    "port_ready_mask": "0x{:02X}",
    "hcan1_init_mask": "0x{:02X}",
    "rx_new_frame_mask": "0x{:02X}",
    "mil_mask": "0x{:02X}",
    "ig_on_mask": "0x{:02X}",
    "start_mask": "0x{:02X}",
    "shutdown_req_mask": "0x{:02X}",
    "vbat_min_raw": "0x{:02X}",
    "page_a_address": "0x{:04X}",
    "page_b_address": "0x{:04X}",
    "pcdr_cs_mask": "0x{:04X}",
    "pldr_ig_mask": "0x{:04X}",
    "acquire_entry_word": "0x{:04X}",
    "release_entry_word": "0x{:04X}",
}
# Lists of names that sort by name.
SORTED = ("telemetry_unavailable",)
LINE = 79
CSV_FIELDS = ("domain", "key", "source", "target", "stock", "variant", "status", "evidence")
# Domains in the order of their blocks; `map_native` rows share the block of `map`.
DOMAIN_ORDER = (
    "allocation",
    "map",
    "map_hook",
    "map_symbol",
    "rolling_hook",
    "rolling_symbol",
    "can_hook",
    "can_symbol",
    "telemetry",
    "capability",
)
BLOCK = {"map_native": "map"}

SCHEMA_VERSION = 2
# The prefix of the domains of the hook and symbol rows of each feature, and
# the hook and symbol tables of each feature in a profile.
PREFIX = {"map_switching": "map", "rolling_launch": "rolling", "can_telemetry": "can"}
PROFILE_SYMBOLS = {feature: f"{prefix}_symbols" for feature, prefix in PREFIX.items()}
# The delta of a profile that relocates each allocation bound of `7mfk`.
BOUND_DELTA = {
    "free_rom_start": "rom_delta",
    "free_rom_end": "rom_delta",
    "injected_rom_start": "rom_delta",
    "injected_rom_end": "rom_delta",
    "free_ram_start": "ram_delta",
    "free_ram_end": "ram_delta",
    "injected_ram_start": "ram_delta",
    "injected_ram_end": "ram_delta",
}
MAPPED, SPECIFIC, UNSUPPORTED = "mapped", "target-specific", "unsupported"


def telemetry_fields(model):
    """The `ecu_ram` fields of the CAN telemetry profile in its order: the
    stream fields, then the fields of each context."""
    return [
        entity.slug for entity in telemetry.fields(model) if entity.props.get("origin") == "ecu_ram"
    ]


def render_profiles(document, fields):
    """The text of `patches/rom-address-profiles.toml` from its document: the
    profiles by image id, the scalars and tables of a profile in the order of
    the file, the keys of a symbol or hook table and the unavailable fields by
    name, the diagnostics by DID number, and the telemetry sources in the
    order of `fields`."""
    blocks = [HEADER + f"\nschema_version = {document['schema_version']}"]
    for rom in sorted(document.get("profile", {})):
        profile = document["profile"][rom]
        _known(profile, (*SCALAR_ORDER, *TABLE_ORDER), f"profile.{rom}")
        lines = [f"[profile.{rom}]"]
        for key in SCALAR_ORDER:
            if key in profile:
                value = profile[key]
                lines += _assignment(key, sorted(value) if key in SORTED else value)
        blocks.append("\n".join(lines))
        for table in TABLE_ORDER:
            if table in profile:
                blocks += _table(f"profile.{rom}.{table}", table, profile[table], fields)
    return "\n\n".join(blocks) + "\n"


def _table(header, name, table, fields):
    """The blocks of one table of a profile."""
    from kb.adapters import profiles

    if name == "capabilities":
        order = [key for key in profiles.FEATURES if key in table]
    elif name in KEY_TABLES:
        order = sorted(table)
    elif name == "rolling_diagnostics":
        order = sorted(table, key=lambda key: (table[key][0], key))
    elif name == "telemetry_sources":
        _known(table, fields, header)
        order = [key for key in fields if key in table]
    elif name == "evidence":
        _known(table, profiles.EVIDENCE, header)
        order = [key for key in profiles.EVIDENCE if key in table]
    elif name in profiles.MAP_TABLE_ORDER:
        _known(table, profiles.MAP_TABLE_ORDER[name], header)
        order = [key for key in profiles.MAP_TABLE_ORDER[name] if key in table]
    else:
        surfaces = sorted(key for key, value in table.items() if isinstance(value, dict))
        _known(table, (*STORAGE_ORDER, *surfaces), header)
        lines = [f"[{header}]"]
        for key in STORAGE_ORDER:
            if key in table:
                lines += _assignment(key, table[key])
        found = ["\n".join(lines)]
        for surface in surfaces:
            found += _table(f"{header}.{surface}", "storage", table[surface], fields)
        return found
    lines = [f"[{header}]"]
    for key in order:
        value = table[key]
        if name == "rolling_diagnostics":
            did, pointer, target, width = value
            lines.append(f"{key} = [0x{did:04X}, 0x{pointer:08X}, 0x{target:08X}, {width}]")
        else:
            lines += _assignment(key, value)
    return ["\n".join(lines)]


def _assignment(key, value):
    if isinstance(value, bool):
        return [f"{key} = {'true' if value else 'false'}"]
    if isinstance(value, str):
        return [f'{key} = "{store.escape(value)}"']
    if isinstance(value, int):
        return [f"{key} = {_number(key, value)}"]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = [f'"{store.escape(item)}"' for item in value]
        inline = f"{key} = [{', '.join(items)}]"
        if len(inline) <= LINE:
            return [inline]
        return [f"{key} = ["] + [f"    {item}," for item in items] + ["]"]
    if isinstance(value, list) and all(isinstance(item, int) for item in value):
        return [f"{key} = [{', '.join(f'0x{item:08X}' for item in value)}]"]
    raise KbError(f"{key}: no rendering of {value!r}", code=3)


def _number(key, value):
    if value < 0:
        return str(value)
    return NUMBER_FORMAT.get(key, "0x{:08X}").format(value)


def _known(table, order, subject):
    unknown = sorted(set(table) - set(order))
    if unknown:
        raise KbError(f"{subject}: no rendering of {', '.join(unknown)}", code=3)


def render_correspondence(rows, fields):
    """The text of a correspondence file from its rows: the blocks of the
    domains in order, the allocation rows in the order of the runtime keys,
    the telemetry rows in the order of `fields`, the capability rows in the
    order of the features, and the other rows by key and variant."""
    from kb.adapters import profiles

    orders = {
        "allocation": profiles.RUNTIME_KEYS,
        "telemetry": tuple(fields),
        "capability": profiles.FEATURES,
    }

    def order(row):
        domain = row["domain"]
        block = BLOCK.get(domain, domain)
        if block not in DOMAIN_ORDER:
            raise KbError(f"{domain}:{row['key']}: an unknown domain", code=3)
        if domain in orders:
            if row["key"] not in orders[domain]:
                raise KbError(f"{domain}:{row['key']}: an unknown key", code=3)
            return DOMAIN_ORDER.index(block), orders[domain].index(row["key"]), ""
        return DOMAIN_ORDER.index(block), row["key"], row["variant"]

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_FIELDS)
    writer.writerows([row[field] for field in CSV_FIELDS] for row in sorted(rows, key=order))
    return out.getvalue()


def _unhexed(value):
    """The addresses of a target value as integers."""
    if isinstance(value, str):
        return int(value, 16)
    if isinstance(value, dict):
        return {key: _unhexed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_unhexed(item) for item in value]
    return value


def _held(model, key, layout, subject):
    """The symbol of a key that a target of `layout` names, on that layout."""
    symbol = model.symbols.get(key) if isinstance(key, SymbolKey) else None
    if symbol is None or symbol.layout != layout:
        raise KbError(
            f"{subject} name {getattr(key, 'key', key)}, which is no symbol of {layout}", code=3
        )
    return symbol


def _targets(model):
    """{layout: {feature: target}} of the model."""
    found = defaultdict(dict)
    for (feature, layout), target in model.targets.items():
        found[layout][feature] = target
    return found


def _stocks(model):
    """{hook symbol key: stock word}: the address on the layout of a word of
    the symbol of the meaning that the `target` link of the word names there,
    plus the offset of the link."""
    found = {}
    for link in model.links:
        if link.type != "target":
            continue
        for layout in link.stated:
            owner, to = link.owner.symbols.get(layout), link.to.symbols.get(layout)
            if owner is None or owner.kind != "hook" or to is None:
                continue
            word = to.address + (link.offset or 0)
            if found.setdefault(owner.key, word) != word:
                raise KbError(
                    f"{owner.key.key}: target links name the stock words "
                    f"{found[owner.key]:08x} and {word:08x}",
                    code=3,
                )
    return found


def _chains(targets):
    """{word symbol key: [(feature, key, entry)]} of the hooks of the targets
    of a layout, in the order of the features."""
    from kb.adapters import profiles

    found = defaultdict(list)
    for feature in profiles.FEATURES:
        target = targets.get(feature)
        for key, entry in (target.props.get("hooks", {}) if target else {}).items():
            found[entry["hook"]].append((feature, key, entry))
    return found


def _field_source(model, field):
    """The source meaning of a telemetry field."""
    entity = model.entities.get(("field", field))
    keys = list(entity.refs.get("source", ())) if entity is not None else []
    meaning = model.meaning_of(keys[0]) if len(keys) == 1 else None
    if meaning is None:
        raise KbError(f"the field {field} names no source meaning", code=3)
    return meaning


def _record_word(model, key, layout, subject):
    """The image word of a record: the value of the `rom-bytes` identity item
    at its symbol."""
    values = _bytes(_held(model, key, layout, subject))
    if not values:
        raise KbError(f"{subject}: {key.key} states no image bytes of its record", code=3)
    return int(values, 16)


def _bytes(symbol):
    """The value of the `rom-bytes` identity item at a symbol, or ""."""
    values = {
        item.get("value")
        for item in symbol.evidence
        if item.get("kind") == "rom-bytes"
        and item.get("supports", "identity") == "identity"
        and match.location(item.get("at")) == (symbol.layout, symbol.address)
    }
    if len(values) > 1:
        raise KbError(
            f"{symbol.key.key} states the image bytes {', '.join(sorted(values))}", code=3
        )
    return values.pop() if values else ""


def _image_mailbox_override(image, target, subject):
    """Per-image TX mailbox override for an exact-code sibling whose stock HCAN1
    table occupies the layout's default telemetry transmit mailbox."""
    overrides = (target.props.get("image_mailboxes") or {}) if target is not None else {}
    entry = overrides.get(image)
    if entry is None:
        return None
    mailbox_index = entry.get("mailbox_index")
    record_hex = entry.get("mailbox_record_address")
    if (
        type(mailbox_index) is not int
        or not 16 <= mailbox_index <= 31
        or mailbox_index in (27, 28, 29, 30)
        or not isinstance(record_hex, str)
    ):
        raise KbError(f"{subject}: invalid image_mailboxes override for {image}", code=3)
    return {
        "mailbox_data": 0xFFFFD900 + mailbox_index * 0x20 + 8,
        "mailbox_index": mailbox_index,
        "mailbox_mask": 1 << (mailbox_index - 16),
        "mailbox_record_address": int(record_hex, 16),
    }


def profiles_document(model, fields, targets, stocks):
    """The document of `patches/rom-address-profiles.toml`: a profile of the
    image of each layout other than `7mfk` with a `runtime` target, and one
    that inherits it for each other image of the layout."""
    from kb.adapters import profiles

    found = {}
    for layout in model.layouts.values():
        held = targets.get(layout.id, {})
        if layout.id == profiles.CANONICAL or profiles.RUNTIME not in held:
            continue
        found[layout.image] = _profile(model, layout, held, fields, stocks)
        can = held.get("can_telemetry")
        for image in layout.images:
            if image == layout.image:
                continue
            inherited = {"inherits": layout.image}
            override = _image_mailbox_override(image, can, f"the targets of {layout.id}")
            if override is not None:
                inherited["can_symbols"] = override
            found[image] = inherited
    return {"schema_version": SCHEMA_VERSION, "profile": found}


def _profile(model, layout, targets, fields, stocks):
    """The profile of a layout from its targets: the runtime and map keys, the
    capabilities, the families, the hooks with the stock word of their
    `target` link and the replacement of the previous feature as their base,
    the DID slots of the allocations, the symbol tables with the non-field
    roles, the numbers, and the record words, the telemetry sources, the
    fields whose source has a status on the layout, and the basis."""
    from kb.adapters import profiles

    subject = f"the targets of {layout.id}"
    runtime = targets[profiles.RUNTIME].props
    profile = {"family": layout.family, "layout_source": model.layouts[profiles.CANONICAL].image}
    profile.update(
        {
            key: _unhexed(runtime[key]) if key in profiles.ADDRESS_KEYS else runtime[key]
            for key in profiles.RUNTIME_KEYS
            if key in runtime
        }
    )
    maps = targets.get(profiles.FEATURES[0])
    props = maps.props if maps is not None else {}
    for key in profiles.MAP_KEYS:
        if key not in props:
            continue
        if key in profiles.MAP_TABLE_ADDRESS_KEYS and isinstance(props[key], dict):
            addr_keys = profiles.MAP_TABLE_ADDRESS_KEYS[key]
            profile[key] = {
                name: _unhexed(item) if name in addr_keys else item
                for name, item in props[key].items()
            }
        else:
            profile[key] = _unhexed(props[key]) if key in profiles.ADDRESS_KEYS else props[key]
    profile["capabilities"] = {
        feature: targets[feature].status == "supported"
        for feature in profiles.FEATURES
        if feature in targets
    }
    if "families" in props:
        profile["map_families"] = {
            key: _held(model, value, layout.id, subject).address
            for key, value in props["families"].items()
        }
    for word, chain in _chains(targets).items():
        symbol = _held(model, word, layout.id, subject)
        if word not in stocks:
            raise KbError(f"{symbol.key.key}: no target link states the stock word", code=3)
        stock = base = stocks[word]
        for feature, key, entry in chain:
            replacement = int(entry["replacement"], 16)
            value = [symbol.address, stock, replacement]
            if feature != profiles.FEATURES[0]:
                value[2:2] = [base]
            profile.setdefault(profiles.PROFILE_HOOKS[feature], {})[key] = value
            base = replacement
    rolling = targets.get("rolling_launch")
    diagnostics = {}
    for name, entry in (rolling.props.get("allocations", {}) if rolling else {}).items():
        if "did" in entry:
            did = _held(model, entry["did"], layout.id, subject)
            diagnostics[name] = [
                did.value("number"),
                did.address,
                int(entry["address"], 16),
                entry["width"],
            ]
    if diagnostics:
        profile["rolling_diagnostics"] = diagnostics
    sources = {}
    for feature, table in PROFILE_SYMBOLS.items():
        target = targets.get(feature)
        if target is None:
            continue
        symbols = target.props.get("symbols", {})
        found = {
            key: _held(model, value, layout.id, subject).address for key, value in symbols.items()
        }
        for key, role in target.props.get("roles", {}).items():
            address = _held(model, role["symbol"], layout.id, subject).address
            (sources if key in fields else found)[key] = address
        found.update({key: target.props[key] for key in profiles.CAN_KEYS if key in target.props})
        found.update(
            {
                key: _record_word(model, symbols[record], layout.id, subject)
                for key, record in profiles.ROM_BYTES.items()
                if record in symbols
            }
        )
        if found:
            profile[table] = found
    if "can_telemetry" in targets:
        unavailable = []
        unsupported = telemetry_unsupported(model, targets["can_telemetry"])
        for field in fields:
            meaning = _field_source(model, field)
            if meaning.key in unsupported:
                sources.pop(field, None)
                unavailable.append(field)
                continue
            if field in sources:
                continue
            symbol = meaning.symbols.get(layout.id)
            if symbol is not None:
                sources[field] = symbol.address
            elif layout.id in meaning.statuses:
                unavailable.append(field)
            else:
                raise KbError(
                    f"the source {meaning.key} of the field {field} has neither a "
                    f"symbol nor a status on {layout.id}",
                    code=3,
                )
        profile["telemetry_sources"] = sources
        profile["telemetry_unavailable"] = unavailable
    basis = {}
    for feature in (profiles.RUNTIME, *profiles.FEATURES):
        if feature in targets:
            basis.update(targets[feature].props.get("basis", {}))
    if basis:
        profile["evidence"] = basis
    return profile


def _to(item):
    """(layout, address) that the `to` of an evidence item locates."""
    to = item.get("to")
    if isinstance(to, SymbolKey):
        return to.layout, to.address
    return match.location(to)


def row_item(symbol, subject):
    """(status, item) of the row of a symbol: its first evidence item that is
    homology evidence toward `7mfk`, `mapped`, or identity evidence of the
    symbol on its own layout other than image bytes, `target-specific`."""
    from kb.adapters import profiles

    for item in symbol.evidence:
        kind, supports = item.get("kind"), item.get("supports", "identity")
        to = _to(item)
        if (
            supports == "homology"
            and kind in match.HOMOLOGY_KINDS
            and to is not None
            and to[0] == profiles.CANONICAL
        ):
            return MAPPED, item
        if supports == "identity" and kind != "rom-bytes":
            at = match.location(item.get("at"))
            if at is None or at[0] == symbol.layout:
                return SPECIFIC, item
    raise KbError(
        f"{subject}: {symbol.key.key} has neither homology evidence toward "
        f"{profiles.CANONICAL} nor identity evidence on {symbol.layout}",
        code=3,
    )


def telemetry_unsupported(model, target):
    """Source roles that a target cannot encode in the shared wire contract.

    A reviewed native symbol can exist while its bit layout requires an
    unimplemented wire conversion. This is a feature limitation, not absence
    of the underlying meaning on that layout.
    """
    return {
        model.meaning_of(entry["symbol"]).key: entry.get("note")
        for entry in target.props.get("unsupported", ())
    }


def _text(value, subject):
    """The one text of a note."""
    texts = [value] if isinstance(value, str) else list(value or ())
    if len(texts) != 1 or not texts[0].strip():
        raise KbError(f"{subject}: {len(texts)} texts where the row takes one", code=3)
    return texts[0]


def _row(domain, key, source=None, target=None, stock="", variant="", status=SPECIFIC, text=""):
    return {
        "domain": domain,
        "key": key,
        "source": f"{source:08x}" if source is not None else "",
        "target": f"{target:08x}" if target is not None else "",
        "stock": stock,
        "variant": variant,
        "status": status,
        "evidence": text,
    }


def _origin(symbol):
    """The address of the `7mfk` symbol of the meaning of a symbol, or None."""
    from kb.adapters import profiles

    origin = symbol.meaning.symbols.get(profiles.CANONICAL) if symbol.meaning is not None else None
    return origin.address if origin is not None else None


def _symbol_row(domain, key, symbol, variants, subject):
    """The row of a symbol with the status and the note of its row item."""
    where = f"{subject}: {domain}:{key}"
    status, item = row_item(symbol, where)
    return _row(
        domain,
        key,
        _origin(symbol),
        symbol.address,
        _bytes(symbol),
        variants.get(symbol.key, ""),
        status,
        _text(item.get("note"), where),
    )


def _map_domain(row):
    """`map` of a mapped table and `map_native` of a target-specific one."""
    if row["status"] == SPECIFIC:
        row["domain"] = "map_native"
    return row


def correspondence_rows(model, layout, targets, fields, stocks):
    """The rows of the correspondence file of a layout from its targets."""
    from kb.adapters import profiles

    subject = f"the targets of {layout}"
    rows = []
    runtime = targets[profiles.RUNTIME].props
    canonical = model.targets.get((profiles.RUNTIME, profiles.CANONICAL))
    bounds = canonical.props if canonical is not None else {}
    for key, text in runtime.get("notes", {}).items():
        target = int(runtime[key], 16)
        source = int(bounds[key], 16) if key in bounds else None
        mapped = source is not None and (source + runtime[BOUND_DELTA[key]]) % (1 << 32) == target
        rows.append(
            _row(
                "allocation",
                key,
                source,
                target,
                status=MAPPED if mapped else SPECIFIC,
                text=_text(text, f"{subject}: allocation:{key}"),
            )
        )
    chains = _chains(targets)
    for feature in profiles.FEATURES:
        target = targets.get(feature)
        if target is None:
            continue
        props, prefix = target.props, PREFIX[feature]
        home = model.targets.get((feature, profiles.CANONICAL))
        home = home.props if home is not None else {}
        variants = {entry["symbol"]: entry["variant"] for entry in props.get("variants", ())}
        for key, value in props.get("families", {}).items():
            rows.append(
                _map_domain(
                    _symbol_row("map", key, _held(model, value, layout, subject), variants, subject)
                )
            )
        for key, entry in props.get("hooks", {}).items():
            symbol = _held(model, entry["hook"], layout, subject)
            where = f"{subject}: {prefix}_hook:{key}"
            status, item = row_item(symbol, where)
            first = chains[entry["hook"]][0][0] == feature
            rows.append(
                _row(
                    f"{prefix}_hook",
                    key,
                    _origin(symbol),
                    symbol.address,
                    f"{stocks[entry['hook']]:08x}",
                    "",
                    status,
                    _text(item.get("note") if first else entry.get("note"), where),
                )
            )
        for key, value in props.get("symbols", {}).items():
            rows.append(
                _symbol_row(
                    f"{prefix}_symbol", key, _held(model, value, layout, subject), variants, subject
                )
            )
        for key, role in props.get("roles", {}).items():
            if key in fields:
                continue
            symbol = _held(model, role["symbol"], layout, subject)
            source = home.get("symbols", {}).get(key)
            rows.append(
                _row(
                    f"{prefix}_symbol",
                    key,
                    source.address if isinstance(source, SymbolKey) else None,
                    symbol.address,
                    _bytes(symbol),
                    "",
                    SPECIFIC,
                    _text(role.get("note"), f"{subject}: role {key}"),
                )
            )
        for value in props.get("requires", ()):
            meaning = model.meaning_of(value)
            symbol = meaning.symbols.get(layout) if meaning is not None else None
            if symbol is None:
                raise KbError(
                    f"{subject}: {feature} requires "
                    f"{meaning.key if meaning else value}, which has no symbol on "
                    f"{layout}",
                    code=3,
                )
            if feature == profiles.FEATURES[0] and meaning.kind == "tbl":
                rows.append(
                    _map_domain(_symbol_row("map", meaning.name, symbol, variants, subject))
                )
            else:
                rows.append(
                    _symbol_row(f"{prefix}_symbol", meaning.name, symbol, variants, subject)
                )
        for entry in props.get("unsupported", ()):
            meaning = model.meaning_of(entry["symbol"])
            origin = meaning.symbols.get(profiles.CANONICAL) if meaning is not None else None
            if origin is None:
                raise KbError(
                    f"{subject}: an unsupported entry of {feature} names no meaning "
                    f"with a {profiles.CANONICAL} symbol",
                    code=3,
                )
            rows.append(
                _row(
                    "map" if feature == profiles.FEATURES[0] else f"{prefix}_symbol",
                    meaning.name,
                    origin.address,
                    status=UNSUPPORTED,
                    text=_text(entry.get("note"), f"{subject}: {meaning.key}"),
                )
            )
        for key, text in props.get("notes", {}).items():
            source, value = home.get(key), props.get(key)
            rows.append(
                _row(
                    f"{prefix}_symbol",
                    key,
                    source,
                    value,
                    status=MAPPED if source == value else SPECIFIC,
                    text=_text(text, f"{subject}: {prefix}_symbol:{key}"),
                )
            )
    can = targets.get("can_telemetry")
    roles = can.props.get("roles", {}) if can is not None else {}
    unsupported = telemetry_unsupported(model, can) if can is not None else {}
    for field in fields:
        meaning = _field_source(model, field)
        origin = meaning.symbols.get(profiles.CANONICAL)
        source = origin.address if origin is not None else None
        where = f"{subject}: telemetry:{field}"
        if meaning.key in unsupported:
            rows.append(
                _row(
                    "telemetry",
                    field,
                    source,
                    status=UNSUPPORTED,
                    text=_text(unsupported[meaning.key], where),
                )
            )
            continue
        if field in roles:
            symbol = _held(model, roles[field]["symbol"], layout, subject)
            rows.append(
                _row(
                    "telemetry",
                    field,
                    source,
                    symbol.address,
                    text=_text(roles[field].get("note"), where),
                )
            )
            continue
        symbol = meaning.symbols.get(layout)
        if symbol is not None:
            rows.append(_symbol_row("telemetry", field, symbol, {}, subject))
            continue
        status = meaning.statuses.get(layout)
        if status is None:
            raise KbError(f"{where}: {meaning.key} has neither a symbol nor a status", code=3)
        rows.append(
            _row(
                "telemetry",
                field,
                source,
                status=UNSUPPORTED,
                text=_text(status.props.get("note"), where),
            )
        )
    for feature in profiles.FEATURES:
        target = targets.get(feature)
        if target is not None and target.props.get("note"):
            rows.append(
                _row(
                    "capability", feature, text=_text(target.props["note"], f"{subject}: {feature}")
                )
            )
    return rows


def render_registries(model):
    """{path: text} of the address profiles and of the correspondence file of
    each layout whose `runtime` target states the notes of its allocation
    rows."""
    from kb.adapters import profiles

    fields = telemetry_fields(model)
    targets = _targets(model)
    stocks = _stocks(model)
    found = {
        profiles.PROFILES.as_posix(): render_profiles(
            profiles_document(model, fields, targets, stocks), fields
        )
    }
    for layout, held in sorted(targets.items()):
        if layout == profiles.CANONICAL or "notes" not in getattr(
            held.get(profiles.RUNTIME), "props", {}
        ):
            continue
        path = profiles.PATCHES / f"{layout}{profiles.CORRESPONDENCE[1:]}"
        found[path.as_posix()] = render_correspondence(
            correspondence_rows(model, layout, held, fields, stocks), fields
        )
    return found


def address_profiles(root=repo.ROOT):
    """The text of `patches/rom-address-profiles.toml` from the model."""
    from kb import compile
    from kb.adapters import profiles

    return render_registries(compile.cached(root))[profiles.PROFILES.as_posix()]


def correspondences(root=repo.ROOT):
    """{path: text} of the correspondence file of every layout from the model."""
    from kb import compile
    from kb.adapters import profiles

    found = render_registries(compile.cached(root))
    del found[profiles.PROFILES.as_posix()]
    return found
