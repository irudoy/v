"""The canonical feature layouts (tools/kb/SPEC.md, section 7.9),
which own the patch design of `7mfk`.

- The `[[hook]]` entries of `patches/map_switching/map-switching-layout.toml`,
  `patches/launch_control/launch-control-layout.toml`, and
  `patches/can_telemetry/can-telemetry-layout.toml`
  give the `7mfk` hook words and, under the canonical keys of their features,
  their replacements in the `7mfk` targets. The features apply in that order:
  a later feature redirects the replacement of an earlier one, the stock of the
  first feature is the stock word, and its key names the word.
- The `[[family]]` entries of the map layout give the `7mfk` tables of the map
  families under their keys, which enter `families` of the `7mfk` target of
  `map_switching`.
- The payload offset of the `[feedback]` record of the map layout is
  `feedback_payload_offset` of the `7mfk` target of `can_telemetry`, as the
  address profiles state it on the other layouts.
- The `[[diagnostic]]` entries of the rolling layout give the `7mfk` DID slots
  with `number` and the allocations of the `rolling_launch` target.
- A hook word links to the meaning at its stock value with `target`.
- The `[[active_ram]]` entries of `patches/jk08a-runtime-reservations.toml`
  give the RAM that each feature allocates on `7mfk` (`feature_ram` of the
  stash), whose addresses name allocations and no meanings.
- The state and configuration records of the telemetry layout and the active
  RAM of `map_switching` and `rolling_launch` are the regions where the source
  of a telemetry field of each origin other than `ecu_ram` lies
  (`origin_regions` of the stash), which the `fields` check reads.

The address profiles state the same facts of the other layouts with the
helpers of this module.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb.values import hexed

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import TypeAlias

    from kb.model import Builder, SymbolKey

    _TargetProps: TypeAlias = dict[str, dict[str, object]]
    _DidEntry: TypeAlias = tuple[str, str, int, int, int, int, str]

LAYOUTS = {
    "map_switching": Path("patches/map_switching/map-switching-layout.toml"),
    "rolling_launch": Path("patches/launch_control/launch-control-layout.toml"),
    "can_telemetry": Path("patches/can_telemetry/can-telemetry-layout.toml"),
}
RESERVATIONS = Path("patches/jk08a-runtime-reservations.toml")
CANONICAL = "7mfk"
# Features in build order: a later feature redirects the replacement of an
# earlier one, and the first feature's key names a word without canonical key.
FEATURES = tuple(LAYOUTS)
HOOK_WIDTH = 32
# The features whose active RAM holds the sources of `runtime_state` fields.
RUNTIME_OWNERS = ("map_switching", "rolling_launch")


@dataclass
class Hook:
    """One feature's redirection of a ROM word. `base` is the word before the
    feature redirects it; `stock` is the stock word where the registry states
    it."""

    layout: str
    address: int
    feature: str
    key: str
    canonical: str | None
    stock: int | None
    base: int
    replacement: int
    src: str


def _as_int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"expected int, got {value!r}")
    return value


def _as_str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected str, got {value!r}")
    return value


def _as_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"expected mapping, got {value!r}")
    return {str(k): v for k, v in value.items()}


def _as_entries(value: object) -> Sequence[dict[str, object]]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise TypeError(f"expected list of tables, got {value!r}")
    return [_as_mapping(item) for item in value]


def inputs(root: Path) -> list[str]:
    _ = root
    return [path.as_posix() for path in (*LAYOUTS.values(), RESERVATIONS)]


def documents(root: Path) -> dict[str, dict[str, object]]:
    """{feature: document} of the canonical feature layouts."""
    return {
        feature: dict(tomllib.loads((root / path).read_text(encoding="utf-8")))
        for feature, path in LAYOUTS.items()
    }


def origin_regions(
    telemetry: Mapping[str, object],
    active: Sequence[tuple[int, int, str]],
) -> dict[str, list[tuple[int, int, str]]]:
    """{origin: [(start, end, feature)]}: the addresses where the source of a
    telemetry field of each origin other than `ecu_ram` lies, and the feature
    that owns them, from the telemetry layout document and the active RAM
    [(start, end, owner)] of the reservation ledger."""
    ram = _as_mapping(telemetry["ram"])
    configuration = _as_int(telemetry["configuration_address"])
    # The state record and the Dynamic Watch header hold the telemetry state
    # that the wire carries.
    state_start = _as_int(ram["state_start"])
    state_size = _as_int(ram["state_size"])
    state = [(state_start, state_start + state_size, "can_telemetry")]
    if "watch_start" in ram:
        watch_start = _as_int(ram["watch_start"])
        state.append((watch_start, watch_start + _as_int(ram["watch_size"]), "can_telemetry"))
    elif "dynamic_start" in ram:
        dynamic_start = _as_int(ram["dynamic_start"])
        state.append((dynamic_start, dynamic_start + _as_int(ram["dynamic_size"]), "can_telemetry"))
    return {
        "telemetry_state": state,
        "rom_configuration": [
            (
                configuration,
                configuration + _as_int(telemetry["configuration_size"]),
                "can_telemetry",
            )
        ],
        "runtime_state": [span for span in active if span[2] in RUNTIME_OWNERS],
    }


def canonical_hooks(found: Mapping[str, Mapping[str, object]]) -> list[Hook]:
    """The `7mfk` hooks of the layout documents `found`: the first feature
    states the stock word, and its key is the canonical key of the word."""
    hooks: list[Hook] = []
    for feature, document in found.items():
        src = LAYOUTS[feature].as_posix()
        first = feature == FEATURES[0]
        hooks.extend(
            Hook(
                CANONICAL,
                _as_int(entry["address"]),
                feature,
                _as_str(entry["key"]),
                _as_str(entry["key"]) if first else None,
                _as_int(entry["stock"]) if first else None,
                _as_int(entry["stock"]),
                _as_int(entry["replacement"]),
                src,
            )
            for entry in _as_entries(document.get("hook"))
        )
    return hooks


def canonical_keys(found: Mapping[str, Mapping[str, object]]) -> set[str]:
    """The canonical keys of the map hooks."""
    return {_as_str(entry["key"]) for entry in _as_entries(found["map_switching"].get("hook"))}


def words(hooks: Sequence[Hook]) -> dict[tuple[str, int], list[Hook]]:
    """{(layout, address): hooks} in build order."""
    found: dict[tuple[str, int], list[Hook]] = {}
    for hook in hooks:
        found.setdefault((hook.layout, hook.address), []).append(hook)
    for chain in found.values():
        chain.sort(key=lambda hook: FEATURES.index(hook.feature))
    return found


def declare_words(
    b: Builder,
    found: Mapping[tuple[str, int], Sequence[Hook]],
    targets: dict[tuple[str, str], _TargetProps],
    canonical: set[str] | frozenset[str],
) -> None:
    """The `hook` symbols of the words `found` in the groups of their keys,
    and their keys and replacements in `targets[(feature, layout)]["hooks"]`.
    `canonical` holds the canonical keys of the map hooks: a per-layout key
    that equals the canonical key of another word gives no name."""
    for (layout, address), hooks in sorted(found.items()):
        if not hooks:
            continue
        before = hooks[0].base
        first = hooks[0]
        key: SymbolKey | None = None
        for hook in hooks:
            if hook.stock is not None and hook.stock != first.base:
                b.issue(
                    "audit",
                    hook.src,
                    f"{hook.feature} {hook.key}@{layout}",
                    f"stock {hook.stock:08x} disagrees with {first.base:08x} of "
                    f"{first.feature} {first.key}",
                )
            if hook.base != before:
                b.issue(
                    "audit",
                    hook.src,
                    f"{hook.feature} {hook.key}@{layout}",
                    f"base {hook.base:08x} is not {before:08x}, the word before "
                    f"{hook.feature} redirects it",
                )
            before = hook.replacement
            if hook.feature == FEATURES[0]:
                group: tuple[str, ...] = (
                    ("hook", hook.feature, hook.canonical)
                    if hook.canonical is not None and hook.canonical != ""
                    else ("hook", hook.feature, "own", hook.key)
                )
            else:
                group = ("hook", hook.feature, hook.key)
            key = b.symbol(layout, "hook", address, hook.src, group=group)
            b.props(key, {"width": HOOK_WIDTH}, hook.src)
            targets.setdefault((hook.feature, layout), {}).setdefault("hooks", {})[hook.key] = {
                "hook": key,
                "replacement": hexed(hook.replacement),
            }
        # The canonical key of the first feature names the word, or else its
        # own key unless that is the canonical key of another word.
        if key is None:
            continue
        if first.canonical is not None and first.canonical != "":
            b.name(key, first.canonical, "hook", first.src, rank=FEATURES.index(first.feature))
        elif first.key not in canonical:
            b.name(key, first.key, "hook", first.src, rank=FEATURES.index(first.feature))


def declare_dids(
    b: Builder,
    entries: Sequence[_DidEntry],
    targets: dict[tuple[str, str], _TargetProps],
) -> None:
    """The `did` symbols of `entries` [(layout, name, did, pointer, target,
    width, src)] in the groups of their numbers, and their allocations in the
    `rolling_launch` targets."""
    for layout, name, did, pointer, target, width, src in entries:
        group = ("did", "number", did)
        key = b.symbol(layout, "did", pointer, src, group=group)
        b.props(group, {"number": did}, src)
        allocations = targets.setdefault(("rolling_launch", layout), {}).setdefault(
            "allocations", {}
        )
        allocations[name] = {"address": hexed(target), "width": width, "did": key}


def link_words(b: Builder, found: Mapping[tuple[str, int], Sequence[Hook]]) -> None:
    """A `target` link from each word to the meaning at its stock value."""
    for (layout, address), hooks in sorted(found.items()):
        first = hooks[0]
        key = b.symbol(layout, "hook", address, first.src)
        to = b.resolve(layout, first.base, ("fn", "tbl", "const"), first.src)
        if to is None:
            b.issue(
                "references",
                first.src,
                key.key,
                f"stock {first.base:08x} is no ROM function, table, or constant",
            )
            continue
        b.link(key, "target", to, first.src)


def declare(b: Builder, root: Path) -> None:
    found = documents(root)
    ledger = tomllib.loads((root / RESERVATIONS).read_text(encoding="utf-8"))
    feature_ram = [
        (_as_int(row["start"]), _as_int(row["end"]), _as_str(row["owner"]))
        for row in _as_entries(ledger.get("active_ram"))
    ]
    b.stash["feature_ram"] = feature_ram
    b.stash["origin_regions"] = origin_regions(found["can_telemetry"], feature_ram)
    chains = words(canonical_hooks(found))
    b.stash[__name__] = chains
    targets: dict[tuple[str, str], _TargetProps] = {}
    declare_words(b, chains, targets, canonical_keys(found))
    src = LAYOUTS["rolling_launch"].as_posix()
    declare_dids(
        b,
        [
            (
                CANONICAL,
                _as_str(entry["name"]),
                _as_int(entry["did"]),
                _as_int(entry["pointer_address"]),
                _as_int(entry["target"]),
                _as_int(entry["width"]),
                src,
            )
            for entry in _as_entries(found["rolling_launch"].get("diagnostic"))
        ],
        targets,
    )
    src = LAYOUTS["map_switching"].as_posix()
    families = targets.setdefault(("map_switching", CANONICAL), {}).setdefault("families", {})
    for family in _as_entries(found["map_switching"].get("family")):
        family_key = _as_str(family["key"])
        group = ("tbl", "key", family_key)
        families[family_key] = b.symbol(
            CANONICAL, "tbl", _as_int(family["canonical_address"]), src, group=group
        )
        b.name(group, family_key, "symbol_key", src)
    for feature in FEATURES:
        b.entity("feature", feature, LAYOUTS[feature].as_posix())
        props = targets.get((feature, CANONICAL), {})
        b.target(feature, CANONICAL, LAYOUTS[feature].as_posix(), status="supported", props=props)
    raw_feedback = found["map_switching"].get("feedback")
    feedback = _as_mapping(raw_feedback) if raw_feedback is not None else {}
    if "payload_offset" in feedback:
        b.target(
            "can_telemetry",
            CANONICAL,
            src,
            props={"feedback_payload_offset": feedback["payload_offset"]},
        )


def relate(b: Builder, root: Path) -> None:
    _ = root
    chains = b.stash.get(__name__)
    if chains is not None:
        link_words(b, chains)
