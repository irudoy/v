"""Address profiles and runtime correspondence (tools/kb/SPEC.md, section 7.9).

`tools/kb/projections.toml` registers the generated profiles and
correspondences. `kb.model.TIERS` owns name precedence.

- The key tables of the `7mfk` targets of `kb/feature/` give the `7mfk`
  symbols of their keys (`kb.targets`), and the hooks of the `map_switching`
  target of a layout join the per-layout key of a map hook to the canonical
  key of its `7mfk` word.
- Each image profile of `patches/rom-address-profiles.toml` gives the symbols
  of its layout: a symbol-table key names the meaning at its address, a
  telemetry source the source meaning of its field, and a hook the ROM word
  that its features redirect, which joins the `7mfk` word of its canonical key
  (`kb.adapters.layouts`). The other keys go to the targets of `runtime`,
  `map_switching`, `rolling_launch`, and `can_telemetry`: a key of
  `map_families` enters `families` of its target and a key of another symbol
  table `symbols`, the storage tables, the numbers, and the variants their
  own keys, and each evidence topic `basis`.
- A row of `patches/<layout>-runtime-correspondence.csv` joins its target
  symbol to the meaning of its source symbol, and an `unsupported` row gives a
  status. A symbol or map row whose key names no symbol-table key of the
  address profile on its layout enters `requires` of its target with its
  symbol, and an `unsupported` map row enters `unsupported` with the `7mfk`
  symbol of its source and its text. The text of a hook row of a later
  feature than the first that redirects its word is the `note` of the hook
  key in its target, the text of an allocation or a target number the entry
  of `notes`, and the text of a capability the `note` of the target; the
  sources of the allocation rows give the `7mfk` bounds of `runtime`.
- A `target-specific` row whose target a `mapped` row, or a row that enters
  `requires`, of another key of the same file places binds a role of its
  feature: the key and the symbol enter
  `roles` of the feature target of the layout, and neither the row nor the
  profile entry of the key on that layout joins a meaning. A `target-specific`
  telemetry row binds the role of its field in the same way: the telemetry
  source of the profile is a symbol of another meaning than the source of the
  field.
- A register is physical: a `reg` key at another address than on the
  canonical layout binds a role of its feature with the register at that
  address, whose symbols on every layout form one meaning.
- The records that the image-byte keys of `can_symbols` state are one 32-bit
  word each.
- `render_profiles` and `render_correspondence` give the canonical text of the
  address profiles and of a correspondence file.

From their conversion the registries are projections of the files, which
`render_registries` gives:

- `patches/rom-address-profiles.toml` has a profile for the image of each
  layout other than `7mfk` with a `runtime` target, and an `inherits`
  profile for each other image of the layout. A profile states the family of
  its layout, the `7mfk` image as `layout_source`, the keys of the `runtime`
  and `map_switching` targets, the status of each feature target as its
  capability, and the addresses of the `families` symbols. A hook key takes
  the address of its symbol, the stock word that the `target` link of its
  meaning reaches, and its replacement, and a later feature than map
  switching takes as `base` the replacement of the previous feature that
  redirects the word, or else the stock word. The DID allocations of
  `rolling_launch` give `rolling_diagnostics`, the symbols and the roles of a
  target its symbol table with the `can_telemetry` numbers and the
  image-byte words of its records, a field role or the symbol of the source
  meaning of a field its telemetry source, a field whose source meaning has
  a status on the layout `telemetry_unavailable`, and the `basis` of the
  targets `evidence`.
- `patches/<layout>-runtime-correspondence.csv` exists for each layout whose
  `runtime` target states `notes`: an `allocation` row for each note, whose
  source is the bound of the `7mfk` target and which is `mapped` where the
  target is the source plus the relocation of the profile; for each feature a
  row of each family, hook, symbol, role, required meaning, unsupported
  entry, and number of its target; a `telemetry` row for each field with its
  role, the symbol of its source meaning, or the status of that meaning; and
  a `capability` row for each target that states a `note`. The row item of a
  symbol is the first evidence item of its entry that is homology evidence
  toward `7mfk`, which gives `mapped`, or identity evidence of its own layout
  other than image bytes, which gives `target-specific`, and its note is the
  text of the row. A role row is `target-specific` with the note of the role,
  an unsupported entry or a status `unsupported` with its note, and a number
  `mapped` where it equals the `7mfk` value; a `target-specific` map row
  takes the domain `map_native`, and the hook row of a later feature than
  the first that redirects its word the `note` of its hook key.
"""

from __future__ import annotations

from kb.adapters._profiles_core import (
    ADDRESS_KEYS,
    CAN_KEYS,
    CANONICAL,
    CANONICAL_TABLES,
    CORRESPONDENCE,
    CRUISE_FREE_ADDRESS_KEYS,
    CRUISE_FREE_ORDER,
    DERIVED,
    DOMAIN_FEATURE,
    EEPROM_PERSISTENCE_ADDRESS_KEYS,
    EEPROM_PERSISTENCE_ORDER,
    EVIDENCE,
    FEATURES,
    HOOK_DOMAINS,
    HOOK_TABLES,
    KEY_TABLE,
    KIND_ORDER,
    MAP_DOMAINS,
    MAP_KEYS,
    MAP_TABLE_ADDRESS_KEYS,
    MAP_TABLE_ORDER,
    OTHER_KEYS,
    PATCHES,
    PROFILE_HOOKS,
    PROFILES,
    RECORD_STORAGE,
    RECORDS,
    REQUIRING,
    ROM_BYTES,
    RUNTIME,
    RUNTIME_KEYS,
    SYMBOL_DOMAINS,
    SYMBOL_TABLES,
    TABLE_FEATURE,
    UNRESOLVED,
    Hook,
    Profiles,
    Row,
    correspondence,
    inputs,
)
from kb.adapters._profiles_core import (
    parse_hex as _hex,
)
from kb.adapters._profiles_core import (
    profile_value as _value,
)
from kb.adapters._profiles_core import (
    unsupported_state as _state,
)
from kb.adapters._profiles_declare import (
    _allocation,
    _can_key,
    _declare_dids,
    _declare_keys,
    _declare_profiles,
    _declare_rows,
    _declare_telemetry,
    _declare_unavailable,
    _entry,
    _hook_row,
    _row_kind,
    declare,
    key_kind,
    relate,
)
from kb.adapters._profiles_render import (
    BLOCK,
    BOUND_DELTA,
    CSV_FIELDS,
    DOMAIN_ORDER,
    HEADER,
    KEY_TABLES,
    LINE,
    MAPPED,
    NUMBER_FORMAT,
    PREFIX,
    PROFILE_SYMBOLS,
    SCALAR_ORDER,
    SCHEMA_VERSION,
    SORTED,
    SPECIFIC,
    STORAGE_ORDER,
    TABLE_ORDER,
    UNSUPPORTED,
    _assignment,
    _bytes,
    _chains,
    _field_source,
    _held,
    _image_mailbox_override,
    _known,
    _map_domain,
    _number,
    _origin,
    _profile,
    _record_word,
    _row,
    _stocks,
    _symbol_row,
    _table,
    _targets,
    _text,
    _to,
    _unhexed,
    address_profiles,
    correspondence_rows,
    correspondences,
    profiles_document,
    render_correspondence,
    render_profiles,
    render_registries,
    row_item,
    telemetry_fields,
    telemetry_unsupported,
)

__all__ = [
    "ADDRESS_KEYS",
    "BLOCK",
    "BOUND_DELTA",
    "CANONICAL",
    "CANONICAL_TABLES",
    "CAN_KEYS",
    "CORRESPONDENCE",
    "CRUISE_FREE_ADDRESS_KEYS",
    "CRUISE_FREE_ORDER",
    "CSV_FIELDS",
    "DERIVED",
    "DOMAIN_FEATURE",
    "DOMAIN_ORDER",
    "EEPROM_PERSISTENCE_ADDRESS_KEYS",
    "EEPROM_PERSISTENCE_ORDER",
    "EVIDENCE",
    "FEATURES",
    "HEADER",
    "HOOK_DOMAINS",
    "HOOK_TABLES",
    "KEY_TABLE",
    "KEY_TABLES",
    "KIND_ORDER",
    "LINE",
    "MAPPED",
    "MAP_DOMAINS",
    "MAP_KEYS",
    "MAP_TABLE_ADDRESS_KEYS",
    "MAP_TABLE_ORDER",
    "NUMBER_FORMAT",
    "OTHER_KEYS",
    "PATCHES",
    "PREFIX",
    "PROFILES",
    "PROFILE_HOOKS",
    "PROFILE_SYMBOLS",
    "RECORDS",
    "RECORD_STORAGE",
    "REQUIRING",
    "ROM_BYTES",
    "RUNTIME",
    "RUNTIME_KEYS",
    "SCALAR_ORDER",
    "SCHEMA_VERSION",
    "SORTED",
    "SPECIFIC",
    "STORAGE_ORDER",
    "SYMBOL_DOMAINS",
    "SYMBOL_TABLES",
    "TABLE_FEATURE",
    "TABLE_ORDER",
    "UNRESOLVED",
    "UNSUPPORTED",
    "Hook",
    "Profiles",
    "Row",
    "_allocation",
    "_assignment",
    "_bytes",
    "_can_key",
    "_chains",
    "_declare_dids",
    "_declare_keys",
    "_declare_profiles",
    "_declare_rows",
    "_declare_telemetry",
    "_declare_unavailable",
    "_entry",
    "_field_source",
    "_held",
    "_hex",
    "_hook_row",
    "_image_mailbox_override",
    "_known",
    "_map_domain",
    "_number",
    "_origin",
    "_profile",
    "_record_word",
    "_row",
    "_row_kind",
    "_state",
    "_stocks",
    "_symbol_row",
    "_table",
    "_targets",
    "_text",
    "_to",
    "_unhexed",
    "_value",
    "address_profiles",
    "correspondence",
    "correspondence_rows",
    "correspondences",
    "declare",
    "inputs",
    "key_kind",
    "profiles_document",
    "relate",
    "render_correspondence",
    "render_profiles",
    "render_registries",
    "row_item",
    "telemetry_fields",
    "telemetry_unsupported",
]
