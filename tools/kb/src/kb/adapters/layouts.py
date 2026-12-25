"""The canonical feature layouts (tools/kb/SPEC.md, section 7.9),
which own the patch design of `7mfk`.

Feature metadata is loaded declaratively from `patches/features.toml` so Layer 1
(`kb`) consumes the unified patch feature registry without importing Layer 2
(`patches`) Python modules.

- The `[[hook]]` entries of each registered `7mfk` feature layout give the
  `7mfk` hook words and, under the canonical keys of their features, their
  replacements in the `7mfk` targets. The features apply in build order:
  a later feature redirects the replacement of an earlier one, the stock of the
  first feature is the stock word, and its key names the word.
- The `[[family]]` entries of the map layout give the `7mfk` tables of the map
  families under their keys, which enter `families` of the `7mfk` target of
  `map_switching`.
- The payload offset of the `[feedback]` record of the map layout is
  `feedback_payload_offset` of the `7mfk` target of `can_telemetry`, as the
  address profiles state it on the other layouts.
- The `[[diagnostic]]` entries of each layout give the `7mfk` DID slots with
  `number` and the allocations of its feature target.
- A hook word links to the meaning at its stock value with `target`.
- The `[[active_ram]]` entries of `patches/jk08a-runtime-reservations.toml`
  give the RAM that each feature allocates on `7mfk` (`feature_ram` of the
  stash), whose addresses name allocations and no meanings.
- The state and configuration records of the telemetry layout and the active
  RAM of runtime-state owning features are the regions where the source of a
  telemetry field of each origin other than `ecu_ram` lies (`origin_regions` of
  the stash), which the `fields` check reads.

The address profiles state the same facts of the other layouts with the
helpers of this module.
"""

from __future__ import annotations

import functools
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo
from kb.values import hexed

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import TypeAlias

    from kb.model import Builder, SymbolKey

    _TargetProps: TypeAlias = dict[str, dict[str, object]]
    _DidEntry: TypeAlias = tuple[str, str, int, int, int, int, str]

REGISTRY = Path("patches/features.toml")
RESERVATIONS = Path("patches/jk08a-runtime-reservations.toml")
CANONICAL = "7mfk"
HOOK_WIDTH = 32


@dataclass(frozen=True)
class _FeatureSpec:
    key: str
    kb_feature: str
    label: str
    kb_profile: bool
    runtime_state_owner: bool
    manifest: Path
    specs: tuple[str, ...]
    summary: str
    manifests_by_rom: tuple[tuple[str, Path], ...] = ()


@dataclass(frozen=True)
class _FeatureRegistry:
    specs: tuple[_FeatureSpec, ...]
    layouts: dict[str, Path]
    features: tuple[str, ...]
    profile_features: tuple[str, ...]
    runtime_owners: tuple[str, ...]
    owner_to_kb: dict[str, str]
    by_kb: dict[str, _FeatureSpec]


def _parse_manifests_by_rom(raw_value: object) -> tuple[tuple[str, Path], ...]:
    if not isinstance(raw_value, dict):
        return ()
    return tuple((str(rom).upper(), Path(str(path))) for rom, path in sorted(raw_value.items()))


@functools.lru_cache(maxsize=8)
def _read_registry(path: Path, mtime_ns: int, size: int) -> _FeatureRegistry:
    _ = (mtime_ns, size)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != 1 or not isinstance(raw.get("feature"), list):
        raise ValueError(f"{REGISTRY}: unsupported feature registry")
    specs = tuple(
        _FeatureSpec(
            key=str(row["key"]),
            kb_feature=str(row["kb_feature"]),
            label=str(row["label"]),
            kb_profile=bool(row["kb_profile"]),
            runtime_state_owner=bool(row["runtime_state_owner"]),
            manifest=Path(str(row["manifest"])),
            specs=tuple(str(item) for item in row.get("specs", ())),
            summary=str(row.get("summary", "")),
            manifests_by_rom=_parse_manifests_by_rom(row.get("manifests_by_rom")),
        )
        for row in raw["feature"]
    )
    return _FeatureRegistry(
        specs=specs,
        layouts={spec.kb_feature: spec.manifest for spec in specs},
        features=tuple(spec.kb_feature for spec in specs),
        profile_features=tuple(spec.kb_feature for spec in specs if spec.kb_profile),
        runtime_owners=tuple(spec.kb_feature for spec in specs if spec.runtime_state_owner),
        owner_to_kb={
            **{spec.key: spec.kb_feature for spec in specs},
            **{spec.kb_feature: spec.kb_feature for spec in specs},
        },
        by_kb={spec.kb_feature: spec for spec in specs},
    )


def _registry(root: Path = repo.ROOT) -> _FeatureRegistry:
    path = (root / REGISTRY).resolve()
    stat = path.stat()
    return _read_registry(path, stat.st_mtime_ns, stat.st_size)


def features(root: Path = repo.ROOT) -> tuple[str, ...]:
    """Registered KB feature slugs in build order, or empty when absent."""
    if not (root / REGISTRY).is_file():
        return ()
    return _registry(root).features


def profile_features(root: Path = repo.ROOT) -> tuple[str, ...]:
    """Subset of features projected into relocated `patches/rom-address-profiles.toml`."""
    if not (root / REGISTRY).is_file():
        return ()
    return _registry(root).profile_features


def canonical_owner(owner: str, root: Path = repo.ROOT) -> str:
    """Map a patches reservation owner key (e.g. ``launch_control``) to its KB feature slug."""
    if not (root / REGISTRY).is_file():
        return owner
    return _registry(root).owner_to_kb.get(owner, owner)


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
    if not (root / REGISTRY).is_file():
        return [REGISTRY.as_posix(), RESERVATIONS.as_posix()]
    reg = _registry(root)
    paths: list[str] = [REGISTRY.as_posix()]
    seen: set[str] = {REGISTRY.as_posix()}
    for spec in reg.specs:
        for candidate in (spec.manifest, *(path for _rom, path in spec.manifests_by_rom)):
            text = candidate.as_posix()
            if text not in seen:
                seen.add(text)
                paths.append(text)
    if RESERVATIONS.as_posix() not in seen:
        paths.append(RESERVATIONS.as_posix())
    return paths


def documents(root: Path) -> dict[str, dict[str, object]]:
    """{feature: document} of the canonical feature layouts."""
    reg = _registry(root)
    return {
        feature: dict(tomllib.loads((root / path).read_text(encoding="utf-8")))
        for feature, path in reg.layouts.items()
    }


def origin_regions(
    telemetry: Mapping[str, object],
    active: Sequence[tuple[int, int, str]],
    root: Path = repo.ROOT,
) -> dict[str, list[tuple[int, int, str]]]:
    """{origin: [(start, end, feature)]}: the addresses where the source of a
    telemetry field of each origin other than `ecu_ram` lies, and the feature
    that owns them, from the telemetry layout document and the active RAM
    [(start, end, owner)] of the reservation ledger."""
    reg = _registry(root)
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
        "runtime_state": [
            (start, end, canonical_owner(owner, root))
            for start, end, owner in active
            if canonical_owner(owner, root) in reg.runtime_owners
        ],
    }


def canonical_hooks(
    found: Mapping[str, Mapping[str, object]],
    root: Path = repo.ROOT,
) -> list[Hook]:
    """The `7mfk` stock-ROM hooks of the layout documents `found`: the first
    feature states the stock word, and its key is the canonical key of the
    word. Entries patching injected flash inside `free_rom` (such as Live
    Tuning redirecting a Map Switching adapter literal) are excluded because
    KB `hook` symbols represent stock ROM words verified by `image-bytes`."""
    reg = _registry(root)
    map_doc = found["map_switching"]
    free_start = _as_int(map_doc["free_rom_start"])
    free_end = _as_int(map_doc["free_rom_end"])
    hooks: list[Hook] = []
    for feature, document in found.items():
        src = reg.layouts[feature].as_posix()
        first = feature == reg.features[0]
        hooks.extend(
            Hook(
                CANONICAL,
                address,
                feature,
                _as_str(entry["key"]),
                _as_str(entry["key"]) if first else None,
                _as_int(entry["stock"]) if first else None,
                _as_int(entry["stock"]),
                _as_int(entry["replacement"]),
                src,
            )
            for entry in _as_entries(document.get("hook"))
            if not (free_start <= (address := _as_int(entry["address"])) < free_end)
        )
    return hooks


def canonical_keys(found: Mapping[str, Mapping[str, object]]) -> set[str]:
    """The canonical keys of the map hooks."""
    return {_as_str(entry["key"]) for entry in _as_entries(found["map_switching"].get("hook"))}


def words(
    hooks: Sequence[Hook],
    root: Path = repo.ROOT,
) -> dict[tuple[str, int], list[Hook]]:
    """{(layout, address): hooks} in build order."""
    reg = _registry(root)
    found: dict[tuple[str, int], list[Hook]] = {}
    for hook in hooks:
        found.setdefault((hook.layout, hook.address), []).append(hook)
    for chain in found.values():
        chain.sort(key=lambda hook: reg.features.index(hook.feature))
    return found


def declare_words(
    b: Builder,
    found: Mapping[tuple[str, int], Sequence[Hook]],
    targets: dict[tuple[str, str], _TargetProps],
    canonical: set[str] | frozenset[str],
    root: Path = repo.ROOT,
) -> None:
    """The `hook` symbols of the words `found` in the groups of their keys,
    and their keys and replacements in `targets[(feature, layout)]["hooks"]`.
    `canonical` holds the canonical keys of the map hooks: a per-layout key
    that equals the canonical key of another word gives no name."""
    reg = _registry(root)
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
            if hook.feature == reg.features[0]:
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
            b.name(key, first.canonical, "hook", first.src, rank=reg.features.index(first.feature))
        elif first.key not in canonical:
            b.name(key, first.key, "hook", first.src, rank=reg.features.index(first.feature))


def declare_dids(
    b: Builder,
    entries: Sequence[_DidEntry],
    targets: dict[tuple[str, str], _TargetProps],
    *,
    feature: str = "rolling_launch",
    name_from_layout: bool = False,
) -> None:
    """The `did` symbols of `entries` [(layout, name, did, pointer, target,
    width, src)] in the groups of their numbers, and their allocations in the
    owning feature targets."""
    for layout, name, did, pointer, target, width, src in entries:
        group = ("did", "number", did)
        key = b.symbol(layout, "did", pointer, src, group=group)
        b.props(group, {"number": did}, src)
        if name_from_layout:
            b.name(group, name, "symbol_key", src)
        allocations = targets.setdefault((feature, layout), {}).setdefault("allocations", {})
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
    reg = _registry(root)
    found = documents(root)
    ledger = tomllib.loads((root / RESERVATIONS).read_text(encoding="utf-8"))
    feature_ram = [
        (
            _as_int(row["start"]),
            _as_int(row["end"]),
            canonical_owner(_as_str(row["owner"]), root),
        )
        for row in _as_entries(ledger.get("active_ram"))
    ]
    b.stash["feature_ram"] = feature_ram
    b.stash["origin_regions"] = origin_regions(found["can_telemetry"], feature_ram, root)
    chains = words(canonical_hooks(found, root), root)
    b.stash[__name__] = chains
    targets: dict[tuple[str, str], _TargetProps] = {}
    declare_words(b, chains, targets, canonical_keys(found), root)
    for feature, doc in found.items():
        diags = _as_entries(doc.get("diagnostic"))
        if not diags:
            continue
        src = reg.layouts[feature].as_posix()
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
                for entry in diags
            ],
            targets,
            feature=feature,
            name_from_layout=not reg.by_kb[feature].kb_profile,
        )
    src = reg.layouts["map_switching"].as_posix()
    families = targets.setdefault(("map_switching", CANONICAL), {}).setdefault("families", {})
    for family in _as_entries(found["map_switching"].get("family")):
        family_key = _as_str(family["key"])
        group = ("tbl", "key", family_key)
        families[family_key] = b.symbol(
            CANONICAL, "tbl", _as_int(family["canonical_address"]), src, group=group
        )
        b.name(group, family_key, "symbol_key", src)
    by_image = {
        image.upper(): layout.id for layout in b.layouts.values() for image in layout.images
    }
    for feature in reg.features:
        feature_src = reg.layouts[feature].as_posix()
        spec = reg.by_kb[feature]
        entity_props = (
            None
            if spec.kb_profile
            else {
                "title": spec.label,
                "summary": spec.summary,
                "specs": list(spec.specs),
            }
        )
        b.entity("feature", feature, feature_src, props=entity_props)
        props = targets.get((feature, CANONICAL), {})
        b.target(feature, CANONICAL, feature_src, status="supported", props=props)
        for rom, manifest_path in spec.manifests_by_rom:
            layout_id = by_image.get(rom)
            if layout_id is not None and layout_id != CANONICAL:
                b.target(feature, layout_id, manifest_path.as_posix(), status="supported")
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
