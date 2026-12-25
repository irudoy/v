"""Validate exclusive active RAM and future growth budgets for JK08A."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from itertools import chain, pairwise
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import jk08a_checksums as checksums  # noqa: E402
from patches.can_telemetry import can_telemetry_compose, can_telemetry_layout  # noqa: E402
from patches.launch_control import launch_control_compose, launch_control_layout  # noqa: E402
from patches.live_tuning import live_tuning_compose, live_tuning_layout  # noqa: E402
from patches.map_switching import map_switching_compose, map_switching_layout  # noqa: E402
from patches.rotational_idle import rotational_idle_compose, rotational_idle_layout  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

DEFAULT_MANIFEST = Path(__file__).with_name("jk08a-runtime-reservations.toml")
OWNERS = frozenset(
    (
        "map_switching",
        "rolling_launch",
        "can_telemetry",
        "rotational_idle",
        "live_tuning",
    )
)


@dataclass(frozen=True)
class Reservation:
    owner: str
    span: map_switching_layout.AddressRange
    purpose: str


@dataclass(frozen=True)
class Ledger:
    schema_version: int
    rom: str
    ram_proven_free: map_switching_layout.AddressRange
    active_ram: tuple[Reservation, ...]
    future_rom: tuple[Reservation, ...]
    future_ram: tuple[Reservation, ...]


@dataclass(frozen=True)
class _Layouts:
    map_layout: map_switching_layout.Layout
    launch_layout: launch_control_layout.Layout
    telemetry_layout: can_telemetry_layout.Layout
    ri_layout: rotational_idle_layout.Layout
    live_layout: live_tuning_layout.Layout


def _require_exact_keys(table: object, expected: Iterable[str], context: str) -> dict[str, object]:
    expected_set = set(expected)
    if not isinstance(table, dict) or set(table) != expected_set:
        actual = set(table) if isinstance(table, dict) else set()
        raise ValueError(
            f"{context}: fields differ; "
            f"missing={sorted(expected_set - actual)}; "
            f"extra={sorted(actual - expected_set)}"
        )
    result: dict[str, object] = {}
    for key, value in table.items():
        if not isinstance(key, str):
            raise TypeError(f"{context}: expected string keys")
        result[key] = value
    return result


def _reservations(rows: object, kind: str) -> tuple[Reservation, ...]:
    if not isinstance(rows, list):
        raise TypeError(f"{kind}: expected a list of reservation tables")
    result: list[Reservation] = []
    for index, raw_row in enumerate(rows):
        context = f"{kind}[{index}]"
        row = _require_exact_keys(raw_row, ("owner", "start", "end", "purpose"), context)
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
                span=map_switching_layout.AddressRange(start, end, f"{kind}.{owner}"),
                purpose=purpose.strip(),
            )
        )
    return tuple(result)


def load_ledger(path: Path | str = DEFAULT_MANIFEST) -> Ledger:
    path = Path(path)
    deps = (
        path,
        map_switching_layout.DEFAULT_MANIFEST,
        launch_control_layout.DEFAULT_MANIFEST,
        can_telemetry_layout.DEFAULT_MANIFEST,
        rotational_idle_layout.DEFAULT_MANIFEST,
        live_tuning_layout.DEFAULT_MANIFEST,
        can_telemetry_layout.can_telemetry_profile.DEFAULT_SOURCE,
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
    raw = _require_exact_keys(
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
        ram_proven_free=map_switching_layout.AddressRange(ram_start, ram_end, "ram_proven_free"),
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


def _rom_write_ranges(layouts: _Layouts) -> tuple[map_switching_layout.AddressRange, ...]:
    return tuple(
        chain(
            map_switching_compose.composition_write_ranges(layouts.map_layout),
            launch_control_compose.composition_write_ranges(layouts.launch_layout),
            can_telemetry_compose.composition_write_ranges(layouts.telemetry_layout),
            rotational_idle_compose.composition_write_ranges(layouts.ri_layout),
            live_tuning_compose.composition_write_ranges(layouts.live_layout),
        )
    )


def _validate_ram_reservations(ledger: Ledger, layouts: _Layouts) -> None:
    expected_active = {
        "map_switching": layouts.map_layout.ram.active_spans,
        "rolling_launch": layouts.launch_layout.ram.active_spans,
        "can_telemetry": (layouts.telemetry_layout.ram.active,),
        "rotational_idle": (layouts.ri_layout.ram.active,),
        "live_tuning": (layouts.live_layout.ram.active,),
    }
    for owner, spans in expected_active.items():
        expected = sorted((span.start, span.end) for span in spans)
        if _owner_spans(ledger.active_ram, owner) != expected:
            raise ValueError(f"{owner}: active RAM differs from its layout")
    if ledger.ram_proven_free.start != 0xFFFF5D00 or ledger.ram_proven_free.end != 0xFFFF7000:
        raise ValueError("shared proven-free RAM boundary differs")
    for item in ledger.active_ram + ledger.future_ram:
        if not ledger.ram_proven_free.contains(item.span):
            raise ValueError(f"{item.owner}: RAM lies outside the free range")
    if _owner_spans(ledger.future_ram, "live_tuning") != [
        (layouts.live_layout.ram.future.start, layouts.live_layout.ram.future.end)
    ]:
        raise ValueError("Live Tuning RAM reserve differs from its layout")


def _validate_future_rom_reservations(ledger: Ledger, layouts: _Layouts) -> None:
    expected_reserves = (
        ("can_telemetry", layouts.telemetry_layout.reserved_rom, "CAN telemetry"),
        ("rotational_idle", layouts.ri_layout.reserved_rom, "Rotational Idle"),
        ("live_tuning", layouts.live_layout.reserved_rom, "Live Tuning"),
    )
    for owner, reserved_rom, label in expected_reserves:
        if _owner_spans(ledger.future_rom, owner) != [(reserved_rom.start, reserved_rom.end)]:
            raise ValueError(f"{label} ROM reserve differs from its layout")
    free_by_owner = {
        "map_switching": layouts.map_layout.free_rom,
        "rolling_launch": layouts.launch_layout.free_rom,
        "can_telemetry": layouts.telemetry_layout.free_rom,
        "rotational_idle": layouts.ri_layout.free_rom,
        "live_tuning": layouts.live_layout.free_rom,
    }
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


def _validate_erased_reserves(ledger: Ledger, layouts: _Layouts) -> None:
    if not layouts.launch_layout.payloads_ready:
        return
    base4 = rotational_idle_compose.compose(base=can_telemetry_compose.compose().data).data
    if layouts.live_layout.payloads_ready:
        composition = live_tuning_compose.compose(base=base4).data
        for item in ledger.future_rom:
            actual = composition[item.span.start : item.span.end]
            if actual != bytes([0xFF]) * item.span.size:
                raise ValueError(f"{item.owner}: ROM reserve is not erased")
        return
    # While live_layout.payloads_ready is False, validate erased reserves
    # and claimed Live Tuning ROM spans against the 4-layer Rotational Idle
    # composition.
    for item in ledger.future_rom:
        actual = base4[item.span.start : item.span.end]
        if actual != bytes([0xFF]) * item.span.size:
            raise ValueError(f"{item.owner}: ROM reserve is not erased")
    for span in layouts.live_layout.claimed_rom_ranges:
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

    layouts = _Layouts(
        map_layout=map_switching_layout.load_layout(),
        launch_layout=launch_control_layout.load_layout(),
        telemetry_layout=can_telemetry_layout.load_layout(),
        ri_layout=rotational_idle_layout.load_layout(),
        live_layout=live_tuning_layout.load_layout(),
    )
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
