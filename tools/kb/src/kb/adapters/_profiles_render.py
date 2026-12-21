"""Rendering and projection helpers for `kb.adapters.profiles`."""

from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING

from kb import repo, store
from kb.adapters import telemetry
from kb.adapters._profiles_core import (
    CANONICAL,
    CORRESPONDENCE,
    EVIDENCE,
    FEATURES,
    MAP_TABLE_ORDER,
    PATCHES,
    PROFILES,
    RUNTIME,
    RUNTIME_KEYS,
)
from kb.adapters._profiles_render_profile import (
    BOUND_DELTA,
    MAPPED,
    PREFIX,
    PROFILE_SYMBOLS,
    SCHEMA_VERSION,
    SPECIFIC,
    UNSUPPORTED,
    _bytes,
    _chains,
    _field_source,
    _held,
    _image_mailbox_override,
    _profile,
    _record_word,
    _stocks,
    _targets,
    _unhexed,
    profiles_document,
    telemetry_unsupported,
)
from kb.adapters._profiles_render_rows import (
    _map_domain,
    _origin,
    _row,
    _symbol_row,
    _text,
    _to,
    correspondence_rows,
    row_item,
)
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from kb.model import Model

__all__ = [
    "BLOCK",
    "BOUND_DELTA",
    "CSV_FIELDS",
    "DOMAIN_ORDER",
    "HEADER",
    "KEY_TABLES",
    "LINE",
    "MAPPED",
    "NUMBER_FORMAT",
    "PREFIX",
    "PROFILE_SYMBOLS",
    "SCALAR_ORDER",
    "SCHEMA_VERSION",
    "SORTED",
    "SPECIFIC",
    "STORAGE_ORDER",
    "TABLE_ORDER",
    "UNSUPPORTED",
    "_assignment",
    "_bytes",
    "_chains",
    "_field_source",
    "_held",
    "_image_mailbox_override",
    "_known",
    "_map_domain",
    "_number",
    "_origin",
    "_profile",
    "_record_word",
    "_row",
    "_stocks",
    "_symbol_row",
    "_table",
    "_targets",
    "_text",
    "_to",
    "_unhexed",
    "address_profiles",
    "correspondence_rows",
    "correspondences",
    "profiles_document",
    "render_correspondence",
    "render_profiles",
    "render_registries",
    "row_item",
    "telemetry_fields",
    "telemetry_unsupported",
]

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


def telemetry_fields(model: Model) -> list[str]:
    """The `ecu_ram` fields of the CAN telemetry profile in its order: the
    stream fields, then the fields of each context."""
    return [
        entity.slug for entity in telemetry.fields(model) if entity.props.get("origin") == "ecu_ram"
    ]


def render_profiles(document: Mapping[str, object], fields: Sequence[str]) -> str:
    """The text of `patches/rom-address-profiles.toml` from its document: the
    profiles by image id, the scalars and tables of a profile in the order of
    the file, the keys of a symbol or hook table and the unavailable fields by
    name, the diagnostics by DID number, and the telemetry sources in the
    order of `fields`."""
    blocks = [HEADER + f"\nschema_version = {document['schema_version']}"]
    raw_profiles = document.get("profile", {})
    profiles_map = raw_profiles if isinstance(raw_profiles, dict) else {}
    for rom in sorted(profiles_map):
        profile = profiles_map[rom]
        if not isinstance(profile, dict):
            continue
        _known(profile, (*SCALAR_ORDER, *TABLE_ORDER), f"profile.{rom}")
        lines = [f"[profile.{rom}]"]
        for key in SCALAR_ORDER:
            if key in profile:
                value = profile[key]
                rendered = sorted(value) if key in SORTED and isinstance(value, list) else value
                lines += _assignment(key, rendered)
        blocks.append("\n".join(lines))
        for table in TABLE_ORDER:
            if table in profile:
                table_value = profile[table]
                if isinstance(table_value, dict):
                    blocks += _table(f"profile.{rom}.{table}", table, table_value, fields)
    return "\n\n".join(blocks) + "\n"


def _storage_table(
    header: str,
    table: Mapping[str, object],
    fields: Sequence[str],
) -> list[str]:
    surfaces = sorted(key for key, value in table.items() if isinstance(value, dict))
    _known(table, (*STORAGE_ORDER, *surfaces), header)
    lines = [f"[{header}]"]
    for key in STORAGE_ORDER:
        if key in table:
            lines += _assignment(key, table[key])
    found: list[str] = ["\n".join(lines)]
    for surface in surfaces:
        nested = table[surface]
        if isinstance(nested, dict):
            found += _table(f"{header}.{surface}", "storage", nested, fields)
    return found


def _diagnostic_sort_key(table: Mapping[str, object], key: str) -> tuple[int, str]:
    value = table[key]
    first = value[0] if isinstance(value, list) and value and isinstance(value[0], int) else 0
    return first, key


def _table_order(
    header: str,
    name: str,
    table: Mapping[str, object],
    fields: Sequence[str],
) -> list[str]:
    if name == "capabilities":
        return [key for key in FEATURES if key in table]
    if name in KEY_TABLES:
        return sorted(table)
    if name == "rolling_diagnostics":
        return sorted(table, key=lambda key: _diagnostic_sort_key(table, key))
    fixed_orders: dict[str, Sequence[str]] = {
        "telemetry_sources": fields,
        "evidence": tuple(EVIDENCE),
        **MAP_TABLE_ORDER,
    }
    expected = fixed_orders[name]
    _known(table, expected, header)
    return [key for key in expected if key in table]


def _table(
    header: str,
    name: str,
    table: Mapping[str, object],
    fields: Sequence[str],
) -> list[str]:
    """The blocks of one table of a profile."""
    known_named = (
        name == "capabilities"
        or name in KEY_TABLES
        or name in ("rolling_diagnostics", "telemetry_sources", "evidence")
        or name in MAP_TABLE_ORDER
    )
    if not known_named:
        return _storage_table(header, table, fields)
    order = _table_order(header, name, table, fields)
    lines = [f"[{header}]"]
    for key in order:
        value = table[key]
        if name == "rolling_diagnostics" and isinstance(value, list):
            did, pointer, target, width = value
            lines.append(f"{key} = [0x{did:04X}, 0x{pointer:08X}, 0x{target:08X}, {width}]")
        else:
            lines += _assignment(key, value)
    return ["\n".join(lines)]


def _assignment(key: str, value: object) -> list[str]:
    if isinstance(value, bool):
        return [f"{key} = {'true' if value else 'false'}"]
    if isinstance(value, str):
        return [f'{key} = "{store.escape(value)}"']
    if isinstance(value, int):
        return [f"{key} = {_number(key, value)}"]
    if isinstance(value, list):
        if all(isinstance(item, str) for item in value):
            items = [f'"{store.escape(item)}"' for item in value if isinstance(item, str)]
            inline = f"{key} = [{', '.join(items)}]"
            if len(inline) <= LINE:
                return [inline]
            return [f"{key} = [", *(f"    {item}," for item in items), "]"]
        if all(isinstance(item, int) and not isinstance(item, bool) for item in value):
            rendered = ", ".join(f"0x{item:08X}" for item in value if isinstance(item, int))
            return [f"{key} = [{rendered}]"]
    raise KbError(f"{key}: no rendering of {value!r}", code=3)


def _number(key: str, value: int) -> str:
    if value < 0:
        return str(value)
    return NUMBER_FORMAT.get(key, "0x{:08X}").format(value)


def _known(table: Mapping[str, object], order: Iterable[str], subject: str) -> None:
    unknown = sorted(set(table) - set(order))
    if unknown:
        raise KbError(f"{subject}: no rendering of {', '.join(unknown)}", code=3)


def render_correspondence(rows: Sequence[Mapping[str, str]], fields: Sequence[str]) -> str:
    """The text of a correspondence file from its rows: the blocks of the
    domains in order, the allocation rows in the order of the runtime keys,
    the telemetry rows in the order of `fields`, the capability rows in the
    order of the features, and the other rows by key and variant."""
    orders: dict[str, tuple[str, ...]] = {
        "allocation": RUNTIME_KEYS,
        "telemetry": tuple(fields),
        "capability": FEATURES,
    }

    def order(row: Mapping[str, str]) -> tuple[int, int | str, str]:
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


def render_registries(model: Model) -> dict[str, str]:
    """{path: text} of the address profiles and of the correspondence file of
    each layout whose `runtime` target states the notes of its allocation
    rows."""
    fields = telemetry_fields(model)
    targets = _targets(model)
    stocks = _stocks(model)
    found = {
        PROFILES.as_posix(): render_profiles(
            profiles_document(model, fields, targets, stocks), fields
        )
    }
    for layout, held in sorted(targets.items()):
        runtime_target = held.get(RUNTIME)
        if layout == CANONICAL or runtime_target is None or "notes" not in runtime_target.props:
            continue
        path = PATCHES / f"{layout}{CORRESPONDENCE[1:]}"
        found[path.as_posix()] = render_correspondence(
            correspondence_rows(model, layout, held, fields, stocks), fields
        )
    return found


def _compiled_model(root: Path) -> Model:
    from kb import compile as kb_compile  # noqa: PLC0415

    return kb_compile.cached(root)


def address_profiles(root: Path = repo.ROOT) -> str:
    """The text of `patches/rom-address-profiles.toml` from the model."""
    return render_registries(_compiled_model(root))[PROFILES.as_posix()]


def correspondences(root: Path = repo.ROOT) -> dict[str, str]:
    """{path: text} of the correspondence file of every layout from the model."""
    found = render_registries(_compiled_model(root))
    del found[PROFILES.as_posix()]
    return found
