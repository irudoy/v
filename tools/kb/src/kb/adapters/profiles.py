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

from collections import defaultdict
import csv
from dataclasses import dataclass
import io
from pathlib import Path
import re
import tomllib

from kb import match, repo, store, targets
from kb.adapters import layouts, telemetry
from kb.model import SymbolKey
from kb.repo import KbError
from kb.values import hexed

PROFILES = Path("patches/rom-address-profiles.toml")
PATCHES = Path("patches")
CORRESPONDENCE = "*-runtime-correspondence.csv"
CANONICAL = "7mfk"
FEATURES = layouts.FEATURES
RUNTIME = "runtime"
HOOK_TABLES = {
    "map_hooks": "map_switching",
    "rolling_hooks": "rolling_launch",
    "can_hooks": "can_telemetry",
}
SYMBOL_TABLES = ("map_families", "map_symbols", "rolling_symbols", "can_symbols")
# The symbol table of the key table `symbols` of the `7mfk` target of each
# feature.
CANONICAL_TABLES = {
    "map_switching": "map_symbols",
    "rolling_launch": "rolling_symbols",
    "can_telemetry": "can_symbols",
}
# `can_symbols` keys whose values are no addresses: the image bytes at the
# address of another key, and keys of the `can_telemetry` target.
ROM_BYTES = targets.RECORD_WORDS
CAN_KEYS = (*targets.NUMBERS, "feedback_payload_offset")
# The keys whose records the image-byte keys state: one four-byte record each,
# as one 32-bit word.
RECORDS = frozenset(ROM_BYTES.values())
RECORD_STORAGE = "uint32"
RUNTIME_KEYS = (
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
    "telemetry_zero_source",
    "ignition_unreferenced_routine",
)
MAP_KEYS = ("extra_cvtc_storage", "ignition_state_storage", "cruise_free", "eeprom_persistence")
CRUISE_FREE_ADDRESS_KEYS = frozenset(
    {
        "rom_start",
        "rom_end",
        "ram_start",
        "ram_end",
        "startup_wrapper_start",
        "startup_wrapper_end",
    }
)
CRUISE_FREE_ORDER = (
    "rom_start",
    "rom_end",
    "ram_start",
    "ram_end",
    "startup_wrapper_start",
    "startup_wrapper_end",
    "brake_mask",
    "port_ready_mask",
    "hcan1_init_mask",
    "rx_new_frame_mask",
    "mil_mask",
)
EEPROM_PERSISTENCE_ADDRESS_KEYS = frozenset(
    {
        "rom_start",
        "rom_end",
        "ram_start",
        "ram_end",
        "startup_cold_return_pc",
        "startup_warm_return_pc",
    }
)
EEPROM_PERSISTENCE_ORDER = (
    "rom_start",
    "rom_end",
    "ram_start",
    "ram_end",
    "page_a_address",
    "page_b_address",
    "pcdr_cs_mask",
    "pldr_ig_mask",
    "ig_on_mask",
    "start_mask",
    "shutdown_req_mask",
    "vbat_min_raw",
    "startup_cold_return_pc",
    "startup_warm_return_pc",
    "startup_shared_pointer",
    "acquire_entry_word",
    "release_entry_word",
)
MAP_TABLE_ADDRESS_KEYS = {
    "cruise_free": CRUISE_FREE_ADDRESS_KEYS,
    "eeprom_persistence": EEPROM_PERSISTENCE_ADDRESS_KEYS,
}
MAP_TABLE_ORDER = {
    "cruise_free": CRUISE_FREE_ORDER,
    "eeprom_persistence": EEPROM_PERSISTENCE_ORDER,
}
# Target keys whose values are addresses, or tables and lists of addresses; the
# other keys hold sizes, deltas, masks, indices, and names.
ADDRESS_KEYS = frozenset(
    {
        "free_rom_start",
        "free_rom_end",
        "injected_rom_start",
        "injected_rom_end",
        "free_ram_start",
        "free_ram_end",
        "injected_ram_start",
        "injected_ram_end",
        "telemetry_zero_source",
        "ignition_unreferenced_routine",
        "extra_cvtc_storage",
        "ignition_state_storage",
    }
)
DERIVED = ("family", "layout_source", "inherits")
OTHER_KEYS = (
    "capabilities",
    "rolling_diagnostics",
    "telemetry_sources",
    "telemetry_unavailable",
    "evidence",
)
EVIDENCE = {
    "free_rom": RUNTIME,
    "free_ram": RUNTIME,
    "maps": "map_switching",
    "rolling": "rolling_launch",
    "can": "can_telemetry",
    "telemetry": "can_telemetry",
}
TABLE_FEATURE = {
    "map_families": "map_switching",
    "map_symbols": "map_switching",
    "rolling_symbols": "rolling_launch",
    "can_symbols": "can_telemetry",
}
# The key table of a feature target that states the keys of a symbol table.
KEY_TABLE = {
    "map_families": "families",
    "map_symbols": "symbols",
    "rolling_symbols": "symbols",
    "can_symbols": "symbols",
}
# Domains of the rows that enter `requires` of their target where their key
# names no symbol-table key of the address profile.
REQUIRING = ("map", "map_native", "map_symbol", "rolling_symbol", "can_symbol")
DOMAIN_FEATURE = {
    "map": "map_switching",
    "map_native": "map_switching",
    "map_symbol": "map_switching",
    "map_hook": "map_switching",
    "rolling_symbol": "rolling_launch",
    "rolling_hook": "rolling_launch",
    "can_symbol": "can_telemetry",
    "can_hook": "can_telemetry",
    "telemetry": "can_telemetry",
    "allocation": RUNTIME,
}
HOOK_DOMAINS = ("map_hook", "rolling_hook", "can_hook")
SYMBOL_DOMAINS = ("map_symbol", "rolling_symbol", "can_symbol")
MAP_DOMAINS = ("map", "map_native")
# Kinds that a symbol-table key takes from the symbols that registries place
# at its addresses, in precedence order.
KIND_ORDER = ("hook", "fn", "tbl", "axis", "const", "did", "dtc", "ram", "reg")
# Evidence that a search found no symbol states `unresolved`; other evidence of
# an unsupported entry states that the mechanism is `absent`.
UNRESOLVED = re.compile(r"\bno homolog\b|\bnot traced\b|\bno match\b", re.IGNORECASE)
Hook = layouts.Hook


@dataclass
class Row:
    """A correspondence row with the symbols it names: `right` on its layout,
    `left` on `7mfk`, and `hook` for a hook row; `role` when the row binds a
    role of its feature."""

    layout: str
    path: str
    row: dict
    left: object = None
    right: object = None
    hook: Hook | None = None
    role: bool = False


def inputs(root):
    """The registries, and the feature files of the `7mfk` key tables."""
    found = [PROFILES.as_posix()]
    found += [store.path_of("feature", feature).as_posix() for feature in CANONICAL_TABLES]
    found += [
        path.relative_to(root).as_posix() for path in sorted((root / PATCHES).glob(CORRESPONDENCE))
    ]
    return found


def correspondence(root):
    """{layout: (path, rows)} of the correspondence files."""
    found = {}
    for path in sorted((root / PATCHES).glob(CORRESPONDENCE)):
        layout = path.name.removesuffix(CORRESPONDENCE[1:])
        with path.open(newline="", encoding="utf-8") as source:
            found[layout] = (path.relative_to(root).as_posix(), list(csv.DictReader(source)))
    return found


def _hex(text):
    return int(text, 16) if text else None


def _value(key, value):
    if key in MAP_TABLE_ADDRESS_KEYS and isinstance(value, dict):
        addr_keys = MAP_TABLE_ADDRESS_KEYS[key]
        return {name: hexed(item) if name in addr_keys else item for name, item in value.items()}
    return hexed(value) if key in ADDRESS_KEYS else value


def _state(text):
    return "unresolved" if UNRESOLVED.search(text or "") else "absent"


class Profiles:
    """The facts of the registries of this adapter, before they enter the model."""

    def __init__(self, b, root):
        self.root, self.overlay = root, b.overlay
        # {feature: {key: value}} of the `7mfk` targets.
        self.canonical = {
            feature: targets.canonical_symbols(feature, root, b.overlay)
            for feature in CANONICAL_TABLES
        }
        self.document = tomllib.loads((root / PROFILES).read_text(encoding="utf-8"))
        self.layouts_doc = layouts.documents(root)
        self.rows = correspondence(root)
        # The rows with the symbols they name, as `_declare_rows` resolves them.
        self.resolved = []
        by_image = {image: layout.id for layout in b.layouts.values() for image in layout.images}
        self.profiles = {}
        src = PROFILES.as_posix()
        for rom, profile in self.document.get("profile", {}).items():
            layout = by_image.get(rom)
            if layout is None:
                b.issue("schema", src, f"profile.{rom}", "an image outside every layout")
                continue
            if "inherits" in profile:
                if by_image.get(profile["inherits"]) != layout or not set(profile) <= {
                    "inherits",
                    "can_symbols",
                }:
                    b.issue(
                        "schema",
                        src,
                        f"profile.{rom}",
                        f"inherits {profile['inherits']} across layouts or with keys",
                    )
                continue
            if layout in self.profiles:
                b.issue("schema", src, f"profile.{rom}", f"a second profile of layout {layout}")
                continue
            unknown = sorted(
                set(profile)
                - {*RUNTIME_KEYS, *MAP_KEYS, *DERIVED, *OTHER_KEYS, *HOOK_TABLES, *SYMBOL_TABLES}
            )
            if unknown:
                b.issue("schema", src, f"profile.{rom}", f"unknown keys {', '.join(unknown)}")
            self.profiles[layout] = (rom, profile)
        self.roles = self._roles()
        self.canonical_map_keys = layouts.canonical_keys(self.layouts_doc)
        # The `7mfk` words, which the layouts state.
        self.canonical_words = {hook.address for hook in layouts.canonical_hooks(self.layouts_doc)}
        self.hooks = self._hooks()
        self.words = layouts.words(self.hooks)
        # The hook words of every layout, which the canonical layouts state on
        # `7mfk` and the address profiles elsewhere.
        self.all_words = frozenset(
            {*self.words, *((CANONICAL, word) for word in self.canonical_words)}
        )

    def _roles(self):
        """{(layout, key): (target, row)} of the `target-specific` symbol rows
        whose target a `mapped` row, or a row that enters `requires`, of
        another key of the same file places, and of the `target-specific`
        telemetry rows: there the key fills a role of its feature with the
        symbol of another meaning, as the native rev-limit state byte of a
        VQ37VHR layout fills the fuel inhibit state of the rolling launch and
        the JK78C telemetry reads the Fuel Compensation Main column that the
        target maps take."""
        found = {}
        for layout, (path, rows) in self.rows.items():
            profile = self.profiles.get(layout, (None, {}))[1]
            keys = {key for table in SYMBOL_TABLES for key in profile.get(table, {})}
            placed = defaultdict(set)
            for row in rows:
                if row["target"] and (
                    row["status"] == "mapped"
                    or (row["domain"] in REQUIRING and row["key"] not in keys)
                ):
                    placed[_hex(row["target"])].add(row["key"])
            for row in rows:
                target = _hex(row["target"])
                if row["status"] != "target-specific":
                    continue
                if row["domain"] == "telemetry" or (
                    row["domain"] in SYMBOL_DOMAINS and placed.get(target, set()) - {row["key"]}
                ):
                    found[(layout, row["key"])] = (target, row)
        return found

    def hook_keys(self, layout):
        """{per-layout key: canonical key} of the map hooks of a layout: the
        key of the `7mfk` word of the meaning of each hook of its
        `map_switching` target in the canonical map layout."""
        words = {
            entry["address"]: entry["key"]
            for entry in self.layouts_doc[FEATURES[0]].get("hook", ())
        }
        return {
            key: words[word]
            for word, key in targets.hook_keys(FEATURES[0], layout, self.root, self.overlay).items()
            if word in words
        }

    def _hooks(self):
        found = []
        src = PROFILES.as_posix()
        for layout, (rom, profile) in self.profiles.items():
            canonical = self.hook_keys(layout)
            for table, feature in HOOK_TABLES.items():
                for key, values in profile.get(table, {}).items():
                    if feature == FEATURES[0]:
                        address, stock, replacement = values
                        found.append(
                            Hook(
                                layout,
                                address,
                                feature,
                                key,
                                canonical.get(key),
                                stock,
                                stock,
                                replacement,
                                src,
                            )
                        )
                    else:
                        address, stock, base, replacement = values
                        found.append(
                            Hook(layout, address, feature, key, None, stock, base, replacement, src)
                        )
        return found

    def stock(self, word):
        """The stock value of a hook word: the base of its first feature."""
        return self.words[word][0].base

    def canonical_numbers(self):
        """The `can_telemetry` numbers of `7mfk`: the mailbox of its target, and
        the payload offset of the feedback record of the map layout."""
        found = {
            key: value for key, value in self.canonical["can_telemetry"].items() if key in CAN_KEYS
        }
        feedback = self.layouts_doc["map_switching"].get("feedback", {})
        if "payload_offset" in feedback:
            found["feedback_payload_offset"] = feedback["payload_offset"]
        return found

    def key_entries(self):
        """{key: [(layout, address, table, src)]} of the symbol tables, and the
        image-byte and target keys of `can_symbols` by layout."""
        entries = defaultdict(list)
        values = defaultdict(dict)
        for feature, table in CANONICAL_TABLES.items():
            src = store.path_of("feature", feature).as_posix()
            for key, value in self.canonical[feature].items():
                if key in ROM_BYTES or key in CAN_KEYS:
                    values[CANONICAL][key] = (value, src)
                else:
                    entries[key].append((CANONICAL, value, table, src))
        src = PROFILES.as_posix()
        for layout, (rom, profile) in self.profiles.items():
            for table in SYMBOL_TABLES:
                for key, value in profile.get(table, {}).items():
                    if key in ROM_BYTES or key in CAN_KEYS:
                        values[layout][key] = (value, src)
                    else:
                        entries[key].append((layout, value, table, src))
        return entries, values


PROFILE_HOOKS = {feature: table for table, feature in HOOK_TABLES.items()}

from kb.adapters._profiles_declare import (  # noqa: E402, F401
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
from kb.adapters._profiles_render import (  # noqa: E402, F401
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
