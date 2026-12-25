"""Validate exclusive active RAM and future growth budgets for JK08A."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from itertools import chain, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import jk08a_checksums as checksums  # noqa: E402
from patches import registry  # noqa: E402
from patches.can_telemetry import can_telemetry_compose, can_telemetry_profile  # noqa: E402
from patches.core.layout import AddressRange, require_exact_keys  # noqa: E402
from patches.live_tuning import live_tuning_compose  # noqa: E402
from patches.rotational_idle import rotational_idle_compose  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

DEFAULT_MANIFEST = Path(__file__).with_name("jk08a-runtime-reservations.toml")
OWNERS = registry.FEATURE_KEYS


@dataclass(frozen=True)
class Reservation:
    owner: str
    span: AddressRange
    purpose: str


@dataclass(frozen=True)
class Ledger:
    schema_version: int
    rom: str
    ram_proven_free: AddressRange
    active_ram: tuple[Reservation, ...]
    future_rom: tuple[Reservation, ...]
    future_ram: tuple[Reservation, ...]


def _reservations(rows: object, kind: str) -> tuple[Reservation, ...]:
    if not isinstance(rows, list):
        raise TypeError(f"{kind}: expected a list of reservation tables")
    result: list[Reservation] = []
    for index, raw_row in enumerate(rows):
        context = f"{kind}[{index}]"
        row = require_exact_keys(raw_row, ("owner", "start", "end", "purpose"), context)
        owner = row["owner"]
        if not isinstance(owner, str) or owner not in OWNERS:
            raise ValueError(f"{context}: unknown owner {owner!r}")
        purpose = row["purpose"]
        if not isinstance(purpose, str) or not purpose.strip():
            raise ValueError(f"{context}: purpose must be non-empty")
        start = row["start"]
        end = row["end"]
        if type(start) is not int or type(end) is not int:
            raise ValueError(f"{context}: start and end must be integers")
        result.append(
            Reservation(
                owner=owner,
                span=AddressRange(start, end, f"{kind}.{owner}"),
                purpose=purpose.strip(),
            )
        )
    return tuple(result)


def load_ledger(path: Path | str = DEFAULT_MANIFEST) -> Ledger:
    path = Path(path)
    deps = (
        path,
        registry.DEFAULT_REGISTRY,
        *(desc.manifest_path() for desc in registry.FEATURES),
        can_telemetry_profile.DEFAULT_SOURCE,
    )
    key = tuple((p.resolve(), p.stat().st_mtime_ns, p.stat().st_size) for p in deps)
    return _load_ledger_cached(path.resolve(), key)


@cache
def _load_ledger_cached(
    path: Path,
    _deps_key: tuple[tuple[Path, int, int], ...],
) -> Ledger:
    with path.open("rb") as source:
        loaded = tomllib.load(source)
    raw = require_exact_keys(
        loaded,
        (
            "schema_version",
            "rom",
            "ram_proven_free_start",
            "ram_proven_free_end",
            "active_ram",
            "future_rom",
            "future_ram",
        ),
        path.name,
    )
    schema_version = raw["schema_version"]
    rom = raw["rom"]
    ram_start = raw["ram_proven_free_start"]
    ram_end = raw["ram_proven_free_end"]
    if (
        type(schema_version) is not int
        or not isinstance(rom, str)
        or type(ram_start) is not int
        or type(ram_end) is not int
    ):
        raise ValueError("unsupported runtime reservation ledger")
    ledger = Ledger(
        schema_version=schema_version,
        rom=rom,
        ram_proven_free=AddressRange(ram_start, ram_end, "ram_proven_free"),
        active_ram=_reservations(raw["active_ram"], "active_ram"),
        future_rom=_reservations(raw["future_rom"], "future_rom"),
        future_ram=_reservations(raw["future_ram"], "future_ram"),
    )
    validate_ledger(ledger)
    return ledger


def _require_owner_set(items: Sequence[Reservation], context: str) -> None:
    if {item.owner for item in items} != OWNERS:
        raise ValueError(f"{context}: every runtime must have reservations")


def _owner_spans(items: Sequence[Reservation], owner: str) -> list[tuple[int, int]]:
    return sorted((item.span.start, item.span.end) for item in items if item.owner == owner)


def _require_disjoint(items: Sequence[Reservation], context: str) -> None:
    ordered = sorted(items, key=lambda item: item.span.start)
    for left, right in pairwise(ordered):
        if left.span.overlaps(right.span):
            raise ValueError(f"{context}: {left.owner} overlaps {right.owner}")


def _load_feature_layouts() -> dict[str, Any]:
    return {desc.key: desc.load_layout() for desc in registry.FEATURES}


def _rom_write_ranges(layouts: Mapping[str, Any]) -> tuple[AddressRange, ...]:
    return tuple(
        chain.from_iterable(
            desc.composition_write_ranges(layouts[desc.key]) for desc in registry.FEATURES
        )
    )


def _validate_ram_reservations(ledger: Ledger, layouts: Mapping[str, Any]) -> None:
    for desc in registry.FEATURES:
        expected = sorted(
            (span.start, span.end) for span in desc.active_ram_spans(layouts[desc.key])
        )
        if _owner_spans(ledger.active_ram, desc.key) != expected:
            raise ValueError(f"{desc.key}: active RAM differs from its layout")
    if ledger.ram_proven_free.start != 0xFFFF5D00 or ledger.ram_proven_free.end != 0xFFFF7000:
        raise ValueError("shared proven-free RAM boundary differs")
    for item in ledger.active_ram + ledger.future_ram:
        if not ledger.ram_proven_free.contains(item.span):
            raise ValueError(f"{item.owner}: RAM lies outside the free range")
    for desc in registry.FEATURES:
        future = desc.future_ram_span(layouts[desc.key])
        if future is not None and _owner_spans(ledger.future_ram, desc.key) != [
            (future.start, future.end)
        ]:
            raise ValueError(f"{desc.label} RAM reserve differs from its layout")


def _validate_future_rom_reservations(ledger: Ledger, layouts: Mapping[str, Any]) -> None:
    for desc in registry.FEATURES:
        reserved = desc.future_rom_span(layouts[desc.key])
        if reserved is not None and _owner_spans(ledger.future_rom, desc.key) != [
            (reserved.start, reserved.end)
        ]:
            raise ValueError(f"{desc.label} ROM reserve differs from its layout")
    free_by_owner = {desc.key: desc.free_rom_span(layouts[desc.key]) for desc in registry.FEATURES}
    writes = _rom_write_ranges(layouts)
    checksum_offsets = set(checksums.checksum_byte_offsets())
    for item in ledger.future_rom:
        if not free_by_owner[item.owner].contains(item.span):
            raise ValueError(f"{item.owner}: ROM reserve lies outside free ROM")
        for write in writes:
            if item.span.overlaps(write):
                raise ValueError(f"{item.owner}: ROM reserve overlaps active write {write.key}")
        if checksum_offsets & set(range(item.span.start, item.span.end)):
            raise ValueError(f"{item.owner}: ROM reserve overlaps a checksum")


def _validate_erased_reserves(ledger: Ledger, layouts: Mapping[str, Any]) -> None:
    launch_layout = layouts["launch_control"]
    live_layout = layouts["live_tuning"]
    if not launch_layout.payloads_ready:
        return
    base4 = rotational_idle_compose.compose(base=can_telemetry_compose.compose().data).data
    if live_layout.payloads_ready:
        composition = live_tuning_compose.compose(base=base4).data
        for item in ledger.future_rom:
            actual = composition[item.span.start : item.span.end]
            if actual != bytes([0xFF]) * item.span.size:
                raise ValueError(f"{item.owner}: ROM reserve is not erased")
        return
    for item in ledger.future_rom:
        actual = base4[item.span.start : item.span.end]
        if actual != bytes([0xFF]) * item.span.size:
            raise ValueError(f"{item.owner}: ROM reserve is not erased")
    for span in live_layout.claimed_rom_ranges:
        actual = base4[span.start : span.end]
        if actual != bytes([0xFF]) * span.size:
            raise ValueError(f"live_tuning: claimed ROM span {span.key} is not erased")


def validate_ledger(ledger: Ledger) -> None:
    if ledger.schema_version != 1 or ledger.rom != "JK08A":
        raise ValueError("unsupported runtime reservation ledger")
    _require_owner_set(ledger.active_ram, "active RAM")
    _require_owner_set(ledger.future_rom, "future ROM")
    _require_owner_set(ledger.future_ram, "future RAM")
    _require_disjoint(ledger.active_ram, "active RAM")
    _require_disjoint(ledger.future_rom, "future ROM")
    _require_disjoint(ledger.future_ram, "future RAM")
    _require_disjoint(ledger.active_ram + ledger.future_ram, "all RAM")

    layouts = _load_feature_layouts()
    _validate_ram_reservations(ledger, layouts)
    _validate_future_rom_reservations(ledger, layouts)
    _validate_erased_reserves(ledger, layouts)


def main() -> None:
    ledger = load_ledger()
    print(
        "status=PASS"
        f" active_ram_bytes={sum(item.span.size for item in ledger.active_ram)}"
        f" future_rom_bytes={sum(item.span.size for item in ledger.future_rom)}"
        f" future_ram_bytes={sum(item.span.size for item in ledger.future_ram)}"
        f" owners={len(OWNERS)}"
    )


if __name__ == "__main__":
    main()
