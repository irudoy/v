"""Shared schema constants, types, and registry parsing for `kb.adapters.profiles`."""

from __future__ import annotations

import csv
import re
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from kb import store, targets
from kb.adapters import layouts
from kb.values import hexed

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kb.model import Builder, SymbolKey

STASH_KEY = "kb.adapters.profiles"
PROFILES = Path("patches/rom-address-profiles.toml")
PATCHES = Path("patches")
CORRESPONDENCE = "*-runtime-correspondence.csv"
CANONICAL = "7mfk"
RUNTIME = "runtime"
HOOK_TABLES = {
    "map_hooks": "map_switching",
    "rolling_hooks": "rolling_launch",
    "can_hooks": "can_telemetry",
}
FEATURES = tuple(HOOK_TABLES.values())
PROFILE_HOOKS = {feature: table for table, feature in HOOK_TABLES.items()}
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


def as_object(value: object) -> object:
    return value


class KeyFacts(Protocol):
    @property
    def roles(self) -> Mapping[tuple[str, str], tuple[int | None, dict[str, str]]]: ...

    @property
    def all_words(self) -> frozenset[tuple[str, int]]: ...

    def key_entries(
        self,
    ) -> tuple[
        dict[str, list[tuple[str, int, str, str]]],
        dict[str, dict[str, tuple[int, str]]],
    ]: ...


@dataclass
class Row:
    """A correspondence row with the symbols it names: `right` on its layout,
    `left` on `7mfk`, and `hook` for a hook row; `role` when the row binds a
    role of its feature."""

    layout: str
    path: str
    row: dict[str, str]
    left: SymbolKey | None = None
    right: SymbolKey | None = None
    hook: Hook | None = None
    role: bool = False


def inputs(root: Path) -> list[str]:
    """The registries, and the feature files of the `7mfk` key tables."""
    found = [PROFILES.as_posix()]
    found += [store.path_of("feature", feature).as_posix() for feature in CANONICAL_TABLES]
    found += [
        path.relative_to(root).as_posix() for path in sorted((root / PATCHES).glob(CORRESPONDENCE))
    ]
    return found


def correspondence(root: Path) -> dict[str, tuple[str, list[dict[str, str]]]]:
    """{layout: (path, rows)} of the correspondence files."""
    found: dict[str, tuple[str, list[dict[str, str]]]] = {}
    for path in sorted((root / PATCHES).glob(CORRESPONDENCE)):
        layout = path.name.removesuffix(CORRESPONDENCE[1:])
        with path.open(newline="", encoding="utf-8") as source:
            found[layout] = (path.relative_to(root).as_posix(), list(csv.DictReader(source)))
    return found


def parse_hex(text: str | None) -> int | None:
    return int(text, 16) if text is not None and text else None


def profile_value(key: str, value: object) -> object:
    if key in MAP_TABLE_ADDRESS_KEYS and isinstance(value, dict):
        addr_keys = MAP_TABLE_ADDRESS_KEYS[key]
        return {
            str(name): hexed(item) if name in addr_keys else item for name, item in value.items()
        }
    return hexed(value) if key in ADDRESS_KEYS else value


def unsupported_state(text: str | None) -> str:
    return "unresolved" if UNRESOLVED.search(text or "") else "absent"


class Profiles:
    """The facts of the registries of this adapter, before they enter the model."""

    def __init__(self, b: Builder, root: Path) -> None:
        self.root: Path = root
        self.overlay: dict[Path, str | None] = b.overlay
        registered = layouts.profile_features(root)
        if registered != FEATURES:
            raise ValueError(
                f"{layouts.REGISTRY}: kb_profile features {registered!r} "
                f"disagree with profile schema {FEATURES!r}"
            )
        # {feature: {key: value}} of the `7mfk` targets.
        self.canonical: dict[str, dict[str, int]] = {
            feature: targets.canonical_symbols(feature, root, b.overlay)
            for feature in CANONICAL_TABLES
        }
        raw_doc = tomllib.loads((root / PROFILES).read_text(encoding="utf-8"))
        self.document: dict[str, object] = {str(k): as_object(v) for k, v in raw_doc.items()}
        self.layouts_doc: dict[str, dict[str, object]] = layouts.documents(root)
        self.rows: dict[str, tuple[str, list[dict[str, str]]]] = correspondence(root)
        # The rows with the symbols they name, as `_declare_rows` resolves them.
        self.resolved: list[Row] = []
        by_image = {image: layout.id for layout in b.layouts.values() for image in layout.images}
        self.profiles: dict[str, tuple[str, dict[str, object]]] = {}
        src = PROFILES.as_posix()
        raw_profiles = self.document.get("profile", {})
        if isinstance(raw_profiles, dict):
            self._load_profiles(
                b,
                by_image,
                {str(k): as_object(v) for k, v in raw_profiles.items()},
                src,
            )
        self.roles: dict[tuple[str, str], tuple[int | None, dict[str, str]]] = self._roles()
        self.canonical_map_keys: set[str] = layouts.canonical_keys(self.layouts_doc)
        # The `7mfk` words, which the layouts state.
        self.canonical_words: set[int] = {
            hook.address for hook in layouts.canonical_hooks(self.layouts_doc, root)
        }
        self.hooks: list[Hook] = self._hooks()
        self.words: dict[tuple[str, int], list[Hook]] = layouts.words(self.hooks, root)
        # The hook words of every layout, which the canonical layouts state on
        # `7mfk` and the address profiles elsewhere.
        self.all_words: frozenset[tuple[str, int]] = frozenset(
            {*self.words, *((CANONICAL, word) for word in self.canonical_words)}
        )

    def _load_profiles(
        self,
        b: Builder,
        by_image: Mapping[str, str],
        raw_profiles: Mapping[str, object],
        src: str,
    ) -> None:
        known = {*RUNTIME_KEYS, *MAP_KEYS, *DERIVED, *OTHER_KEYS, *HOOK_TABLES, *SYMBOL_TABLES}
        for rom, profile_raw in raw_profiles.items():
            if not isinstance(profile_raw, dict):
                continue
            profile: dict[str, object] = {str(k): as_object(v) for k, v in profile_raw.items()}
            layout = by_image.get(rom)
            if layout is None:
                b.issue("schema", src, f"profile.{rom}", "an image outside every layout")
                continue
            if "inherits" in profile:
                parent = profile["inherits"]
                if (
                    not isinstance(parent, str)
                    or by_image.get(parent) != layout
                    or not set(profile) <= {"inherits", "can_symbols"}
                ):
                    b.issue(
                        "schema",
                        src,
                        f"profile.{rom}",
                        f"inherits {parent} across layouts or with keys",
                    )
                continue
            if layout in self.profiles:
                b.issue("schema", src, f"profile.{rom}", f"a second profile of layout {layout}")
                continue
            unknown = sorted(set(profile) - known)
            if unknown:
                b.issue("schema", src, f"profile.{rom}", f"unknown keys {', '.join(unknown)}")
            self.profiles[layout] = (rom, profile)

    def _roles(self) -> dict[tuple[str, str], tuple[int | None, dict[str, str]]]:
        """{(layout, key): (target, row)} of the `target-specific` symbol rows
        whose target a `mapped` row, or a row that enters `requires`, of
        another key of the same file places, and of the `target-specific`
        telemetry rows: there the key fills a role of its feature with the
        symbol of another meaning, as the native rev-limit state byte of a
        VQ37VHR layout fills the fuel inhibit state of the rolling launch and
        the JK78C telemetry reads the Fuel Compensation Main column that the
        target maps take."""
        found: dict[tuple[str, str], tuple[int | None, dict[str, str]]] = {}
        for layout, (_path, rows) in self.rows.items():
            profile = self.profiles.get(layout, ("", {}))[1]
            keys: set[str] = set()
            for table in SYMBOL_TABLES:
                entries = profile.get(table)
                if isinstance(entries, dict):
                    keys.update(str(k) for k in entries)
            placed: dict[int | None, set[str]] = defaultdict(set)
            for row in rows:
                if row["target"] and (
                    row["status"] == "mapped"
                    or (row["domain"] in REQUIRING and row["key"] not in keys)
                ):
                    placed[parse_hex(row["target"])].add(row["key"])
            for row in rows:
                target = parse_hex(row["target"])
                if row["status"] != "target-specific":
                    continue
                if row["domain"] == "telemetry" or (
                    row["domain"] in SYMBOL_DOMAINS and placed.get(target, set()) - {row["key"]}
                ):
                    found[(layout, row["key"])] = (target, row)
        return found

    def hook_keys(self, layout: str) -> dict[str, str]:
        """{per-layout key: canonical key} of the map hooks of a layout: the
        key of the `7mfk` word of the meaning of each hook of its
        `map_switching` target in the canonical map layout."""
        raw_hooks = self.layouts_doc[FEATURES[0]].get("hook", ())
        words: dict[int, str] = {}
        if isinstance(raw_hooks, list):
            for entry in raw_hooks:
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("address"), int)
                    and isinstance(entry.get("key"), str)
                ):
                    words[entry["address"]] = entry["key"]
        return {
            key: words[word]
            for word, key in targets.hook_keys(FEATURES[0], layout, self.root, self.overlay).items()
            if word in words
        }

    def _hooks(self) -> list[Hook]:
        found: list[Hook] = []
        src = PROFILES.as_posix()
        for layout, (_rom, profile) in self.profiles.items():
            canonical = self.hook_keys(layout)
            for table, feature in HOOK_TABLES.items():
                entries = profile.get(table)
                if not isinstance(entries, dict):
                    continue
                for key, values in entries.items():
                    if not isinstance(key, str) or not isinstance(values, list):
                        continue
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

    def stock(self, word: tuple[str, int]) -> int:
        """The stock value of a hook word: the base of its first feature."""
        return self.words[word][0].base

    def canonical_numbers(self) -> dict[str, int]:
        """The `can_telemetry` numbers of `7mfk`: the mailbox of its target, and
        the payload offset of the feedback record of the map layout."""
        found = {
            key: value for key, value in self.canonical["can_telemetry"].items() if key in CAN_KEYS
        }
        feedback = self.layouts_doc["map_switching"].get("feedback", {})
        if isinstance(feedback, dict) and isinstance(feedback.get("payload_offset"), int):
            found["feedback_payload_offset"] = feedback["payload_offset"]
        return found

    def key_entries(
        self,
    ) -> tuple[
        dict[str, list[tuple[str, int, str, str]]],
        dict[str, dict[str, tuple[int, str]]],
    ]:
        """{key: [(layout, address, table, src)]} of the symbol tables, and the
        image-byte and target keys of `can_symbols` by layout."""
        entries: dict[str, list[tuple[str, int, str, str]]] = defaultdict(list)
        values: dict[str, dict[str, tuple[int, str]]] = defaultdict(dict)
        for feature, table in CANONICAL_TABLES.items():
            src = store.path_of("feature", feature).as_posix()
            for key, value in self.canonical[feature].items():
                if key in ROM_BYTES or key in CAN_KEYS:
                    values[CANONICAL][key] = (value, src)
                else:
                    entries[key].append((CANONICAL, value, table, src))
        src = PROFILES.as_posix()
        for layout, (_rom, profile) in self.profiles.items():
            for table in SYMBOL_TABLES:
                table_entries = profile.get(table)
                if not isinstance(table_entries, dict):
                    continue
                for key, value in table_entries.items():
                    if not isinstance(key, str) or not isinstance(value, int):
                        continue
                    if key in ROM_BYTES or key in CAN_KEYS:
                        values[layout][key] = (value, src)
                    else:
                        entries[key].append((layout, value, table, src))
        return entries, values
