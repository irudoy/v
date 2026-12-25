"""Byte ranges that carry calibration between builds of one stock image.

The builder accepts calibration inside the compatible window of
``map_switching_layout``. Inside that window it owns or pins the ROM identity,
the component write sets, the checksum fields, and every byte that a layout
validates against its stock value: anchors, hook literals, the feedback CAN
record, erased regions, and runtime base records. The remaining window bytes
are calibration. The alternate map copies (Map 2 through Map 5) lie inside the
map write set and also carry calibration, so they are calibration ranges as
well. Rolling Launch and CAN telemetry configuration records are builder
write sets; their settings travel in a build profile, not as calibration. The
Rolling Launch efficiency table is a builder write set as well: the builder
derives it from the F table, which is calibration.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from functools import cache
from itertools import chain
from typing import TYPE_CHECKING

from romcore import rom_checksums

from patches import runtime_targets
from patches.can_telemetry import can_telemetry_compose
from patches.launch_control import launch_control_compose
from patches.live_tuning import live_tuning_compose
from patches.map_switching import map_switching_compose, map_switching_layout
from patches.rotational_idle import rotational_idle_compose

if TYPE_CHECKING:
    from collections.abc import Iterable

WINDOW_START = map_switching_layout.COMPATIBLE_CALIBRATION_START
WINDOW_END = map_switching_layout.COMPATIBLE_CALIBRATION_END
WINDOW_KEY = "calibration_window"


@dataclass(frozen=True)
class CalibrationRanges:
    rom: str
    window: tuple[map_switching_layout.AddressRange, ...]
    map_copies: tuple[map_switching_layout.AddressRange, ...]
    write_offsets: frozenset[int]
    checksum_offsets: frozenset[int]

    @property
    def ranges(self) -> tuple[map_switching_layout.AddressRange, ...]:
        return tuple(sorted(self.window + self.map_copies))

    def offsets(self) -> frozenset[int]:
        return frozenset(chain.from_iterable(range(item.start, item.end) for item in self.ranges))

    def containing(self, offset: int) -> map_switching_layout.AddressRange | None:
        """Return the calibration range that holds ``offset``, or None."""
        ranges = self.ranges
        index = bisect_right([item.start for item in ranges], offset) - 1
        if index >= 0 and offset < ranges[index].end:
            return ranges[index]
        return None


def _offsets(spans: Iterable[tuple[int, int]]) -> frozenset[int]:
    return frozenset(chain.from_iterable(range(start, start + size) for start, size in spans))


def write_offsets(target: runtime_targets.RuntimeTarget) -> frozenset[int]:
    """Return every byte that the builder composes for ``target``."""
    ranges = map_switching_compose.composition_write_ranges(target.map_layout)
    if target.rolling_layout is not None:
        ranges += launch_control_compose.composition_write_ranges(target.rolling_layout)
    if target.telemetry_layout is not None:
        ranges += can_telemetry_compose.composition_write_ranges(target.telemetry_layout)
    if target.rotational_idle_layout is not None:
        ranges += rotational_idle_compose.composition_write_ranges(target.rotational_idle_layout)
    if target.live_tuning_layout is not None:
        ranges += live_tuning_compose.composition_write_ranges(target.live_tuning_layout)
    return _offsets((item.start, item.size) for item in ranges)


def stock_pinned_offsets(target: runtime_targets.RuntimeTarget) -> frozenset[int]:
    """Return the bytes that the build layouts require to hold stock values."""
    map_layout = target.map_layout
    feedback = map_layout.feedback
    erased = map_switching_layout.erased_rom(map_layout)
    spans = [
        (
            map_switching_layout.COMPATIBLE_IDENTITY_START,
            map_switching_layout.COMPATIBLE_IDENTITY_END
            - map_switching_layout.COMPATIBLE_IDENTITY_START,
        ),
        (erased.start, erased.size),
        (feedback.config_record_address, 4),
        (feedback.serializer_payload_base_literal, 4),
    ]
    spans += [(item.address, item.width) for item in map_layout.anchors]
    spans += [(item.address, item.width) for item in map_layout.hooks]
    spans += [(item.start, item.size) for item in map_layout.claimed_rom_extensions]
    rolling = target.rolling_layout
    if rolling is not None:
        spans += [(item.start, item.size) for item in rolling.claimed_rom_ranges]
        spans += [(item.address, item.width) for item in rolling.hooks]
        spans += [(item.pointer_address, 4) for item in rolling.diagnostics]
    telemetry = target.telemetry_layout
    if telemetry is not None:
        spans += [(item.span.start, item.span.size) for item in telemetry.assembly_units]
        spans += [
            (telemetry.configuration.start, telemetry.configuration.size),
            (telemetry.reserved_rom.start, telemetry.reserved_rom.size),
            (telemetry.mailbox_record_address, 4),
        ]
        spans += [(item.address, item.width) for item in telemetry.hooks]
    ri = target.rotational_idle_layout
    if ri is not None:
        spans += [(item.span.start, item.span.size) for item in ri.assembly_units]
        spans += [
            (ri.configuration.start, ri.configuration.size),
            (ri.reserved_rom.start, ri.reserved_rom.size),
        ]
        spans += [(item.address, item.width) for item in ri.hooks]
        spans += [(item.pointer_address, 4) for item in ri.diagnostics]
    lt = target.live_tuning_layout
    if lt is not None:
        spans += [(item.span.start, item.span.size) for item in lt.assembly_units]
        spans += [
            (lt.configuration.start, lt.configuration.size),
            (lt.scalar_table.start, lt.scalar_table.size),
            (lt.reserved_rom.start, lt.reserved_rom.size),
        ]
        if lt.standalone_can and lt.can is not None:
            spans += [
                (lt.can.rx_mailbox_record_address, 4),
                (lt.can.tx_mailbox_record_address, 4),
            ]
        spans += [(item.address, item.width) for item in lt.hooks]
    return _offsets(spans)


def _runs(offsets: Iterable[int]) -> tuple[map_switching_layout.AddressRange, ...]:
    runs: list[list[int]] = []
    for offset in sorted(offsets):
        if runs and runs[-1][1] == offset:
            runs[-1][1] = offset + 1
        else:
            runs.append([offset, offset + 1])
    return tuple(map_switching_layout.AddressRange(start, end, WINDOW_KEY) for start, end in runs)


def stock_window(
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[map_switching_layout.AddressRange, ...]:
    """Return editor storage for a ROM with a stock checksum layout."""
    identity = frozenset(
        range(
            map_switching_layout.COMPATIBLE_IDENTITY_START,
            map_switching_layout.COMPATIBLE_IDENTITY_END,
        )
    )
    excluded = identity | rom_checksums.checksum_byte_offsets(checksum_layout)
    start = max(WINDOW_START, checksum_layout.sum16_a_start)
    end = min(WINDOW_END, checksum_layout.sum16_a_end)
    return _runs(offset for offset in range(start, end) if offset not in excluded)


def build_ranges(target: runtime_targets.RuntimeTarget) -> CalibrationRanges:
    """Return the calibration ranges of one runtime target."""
    writes = write_offsets(target)
    checksums = rom_checksums.checksum_byte_offsets(target.checksum_layout)
    excluded = writes | checksums | stock_pinned_offsets(target)
    window = _runs(offset for offset in range(WINDOW_START, WINDOW_END) if offset not in excluded)
    map_copies = tuple(
        map_switching_layout.AddressRange(
            address, address + family.byte_length, f"{family.key}.map_{slot}"
        )
        for family in target.map_layout.families
        for slot, address in enumerate(family.copies, 2)
    )
    for item in map_copies:
        copy = range(item.start, item.end)
        if not writes.issuperset(copy) or not checksums.isdisjoint(copy):
            raise ValueError(
                f"{target.rom}: map copy {item.key} at {item.start:#x} is not "
                "a builder-owned calibration slot"
            )
    return CalibrationRanges(
        rom=target.rom,
        window=window,
        map_copies=tuple(sorted(map_copies)),
        write_offsets=writes,
        checksum_offsets=checksums,
    )


@cache
def load(rom: str) -> CalibrationRanges:
    """Return the calibration ranges of a registered ROM."""
    return build_ranges(runtime_targets.load_runtime_target(rom))
