"""Fail-closed transaction preflight and dispatch mixin for ``VqLiveTuningManager``."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from nulz.sdk import LiveSyncState, LiveTuningError  # ty: ignore[import-not-found]

from .live_tuning_types import (
    _POOL_CAPABILITIES,
    _SCALAR_CAPABILITIES,
    LiveTuningTransportError,
    _is_axis_monotonic,
    _OwnedRegion,
)

if TYPE_CHECKING:
    from nulz.rom.engine import RomSession, Transaction  # ty: ignore[import-not-found]
    from nulz.sdk import LiveTuningRomMeta  # ty: ignore[import-not-found]

    from .live_tuning_types import VqDirectScalarMeta, _LtpModule, _VqSlotAllocation

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(
        f"{__package__}.protocols" if (__package__ is not None and __package__) else "protocols"
    ),
)


class _VqLiveTuningTxMixin:
    """Transaction validation, calm flash-only filtering, and dispatch to region writers."""

    if TYPE_CHECKING:
        _ltp: _LtpModule
        _session: RomSession
        _rom_meta: LiveTuningRomMeta | None
        _armed: bool
        _ram_diverged: bool
        _last_error: str
        _cap_flags: int
        _pool_size: int
        _max_slots: int
        _max_slot_length: int
        _active_map_slot: int | None
        _slots: dict[int, _VqSlotAllocation]
        _slot_by_rom_addr: dict[int, int]
        _cell_states: dict[int, LiveSyncState]
        _rejected_offsets: set[int]
        _synced_scalars: dict[tuple[int, int], tuple[int, int]]
        _region_by_rom_addr: dict[int, _OwnedRegion]

        @property
        def pool_used(self) -> int: ...
        def _find_owner(self, offset: int) -> _OwnedRegion | None: ...
        def _scalar_spec(self, scalar_id: int) -> VqDirectScalarMeta | None: ...
        def _find_pool_span_in(self, spans: list[tuple[int, int]], length: int) -> int | None: ...
        def _sync_scalar_region(self, owner: _OwnedRegion, offsets: list[int]) -> None: ...
        def _sync_axis_region(self, owner: _OwnedRegion) -> None: ...
        def _sync_pool_region(self, owner: _OwnedRegion, offsets: list[int]) -> None: ...
        def _recompute_ram_diverged(self) -> None: ...
        def _notify_state_listeners(self) -> None: ...

    def _expand_element_offsets(self, offsets: list[int]) -> list[int]:
        """Expand changed byte offsets to full element spans for multi-byte tables/scalars."""
        expanded: list[int] = []
        seen: set[int] = set()
        for pos in offsets:
            owner = self._find_owner(pos)
            if owner is not None and owner.element_width > 1:
                w = owner.element_width
                elem_rel = ((pos - owner.rom_addr) // w) * w
                elem_start = owner.rom_addr + elem_rel
                elem_end = min(owner.rom_addr + owner.byte_length, elem_start + w)
                for p in range(elem_start, elem_end):
                    if p not in seen:
                        seen.add(p)
                        expanded.append(p)
            elif pos not in seen:
                seen.add(pos)
                expanded.append(pos)
        return expanded

    def _is_scalar_offset_unsynced_stock(self, owner: _OwnedRegion, pos: int) -> bool:
        if owner.scalar_id is None:
            return True
        spec = self._scalar_spec(owner.scalar_id)
        if spec is None:
            return True
        work = self._session.working
        stock = self._session.stock_bytes
        base_sub = owner.sub_off if owner.sub_off is not None else 0
        elem_rel = ((pos - owner.rom_addr) // spec.width) * spec.width
        elem_rom_off = owner.rom_addr + elem_rel
        wire_sub = base_sub + elem_rel
        if bytes(work[elem_rom_off : elem_rom_off + spec.width]) != bytes(
            stock[elem_rom_off : elem_rom_off + spec.width]
        ):
            return False
        synced = self._synced_scalars.get((owner.scalar_id, wire_sub))
        return synced is None or synced[0] != elem_rom_off

    def _is_offset_unsynced_stock(self, owner: _OwnedRegion | None, pos: int) -> bool:
        """Return True when ``pos`` (and enclosing element) equals stock with no RAM override."""
        work = self._session.working
        stock = self._session.stock_bytes
        if owner is not None and owner.element_width > 1:
            w = owner.element_width
            elem_rel = ((pos - owner.rom_addr) // w) * w
            elem_start = owner.rom_addr + elem_rel
            elem_end = min(owner.rom_addr + owner.byte_length, elem_start + w)
            if bytes(work[elem_start:elem_end]) != bytes(stock[elem_start:elem_end]):
                return False
        elif work[pos] != stock[pos]:
            return False
        if owner is None or owner.capability == "flash_only":
            return True
        if owner.capability in _POOL_CAPABILITIES:
            return owner.rom_addr not in self._slot_by_rom_addr
        if owner.capability in _SCALAR_CAPABILITIES:
            return self._is_scalar_offset_unsynced_stock(owner, pos)
        return False

    def _collect_changed_offsets(self, tx: Transaction, kind: str) -> list[int]:
        checksum_offsets = self._session.checksum_offsets()
        changed_offsets: list[int] = []
        for ch in tx.changes:
            length = len(ch.after) if kind != "undo" else len(ch.before)
            changed_offsets.extend(
                pos for pos in range(ch.offset, ch.offset + length) if pos not in checksum_offsets
            )
        return changed_offsets

    def _finish_noop_offsets(self, offsets: list[int]) -> None:
        for pos in offsets:
            self._rejected_offsets.discard(pos)
            if self._cell_states.get(pos) == LiveSyncState.FAILED:
                self._cell_states.pop(pos, None)
        self._recompute_ram_diverged()
        if not self._ram_diverged and not any(
            st == LiveSyncState.FAILED for st in self._cell_states.values()
        ):
            self._last_error = ""
        self._notify_state_listeners()

    def _group_and_validate_owners(
        self,
        active_offsets: list[int],
    ) -> dict[int, tuple[_OwnedRegion, list[int]]] | None:
        grouped: dict[int, tuple[_OwnedRegion, list[int]]] = {}
        for pos in active_offsets:
            owner = self._find_owner(pos)
            if owner is None or owner.capability == "flash_only":
                label = owner.table_name if owner is not None else "unknown ROM range"
                self._reject_transaction(
                    active_offsets,
                    f"Refused live edit on flash_only / unmapped region: {label} (0x{pos:05X}).",
                )
                return None
            if owner.capability in _POOL_CAPABILITIES:
                if (
                    self._rom_meta is None
                    or not self._rom_meta.contains_rom_range(owner.rom_addr, owner.byte_length)
                    or owner.byte_length > self._max_slot_length
                ):
                    self._reject_transaction(
                        active_offsets,
                        f"Refused live edit: {owner.table_name} (0x{owner.rom_addr:05X}, "
                        f"{owner.byte_length} B) is outside allowed ECU calibration windows.",
                    )
                    return None
            elif owner.capability in _SCALAR_CAPABILITIES:
                if owner.scalar_id is None:
                    self._reject_transaction(
                        active_offsets,
                        f"Refused live edit: {owner.table_name} has no scalar_id.",
                    )
                    return None
            else:
                self._reject_transaction(
                    active_offsets,
                    f"Refused live edit: unsupported capability {owner.capability!r} "
                    f"on {owner.table_name}.",
                )
                return None

            bucket = grouped.get(owner.rom_addr)
            if bucket is None:
                grouped[owner.rom_addr] = (owner, [pos])
            else:
                bucket[1].append(pos)
        return grouped

    def _validate_scalar_offsets(
        self,
        owner: _OwnedRegion,
        spec: VqDirectScalarMeta,
        offsets: list[int],
        active_offsets: list[int],
    ) -> bool:
        base_sub = owner.sub_off if owner.sub_off is not None else 0
        for pos in offsets:
            elem_rel = ((pos - owner.rom_addr) // spec.width) * spec.width
            wire_sub = base_sub + elem_rel
            if wire_sub not in spec.allowed_sub_offs:
                self._reject_transaction(
                    active_offsets,
                    f"Refused live scalar edit: sub_off {wire_sub} not allowed "
                    f"for {owner.table_name} (scalar_id {owner.scalar_id}).",
                )
                return False
            elem_bytes = bytes(
                self._session.working[
                    owner.rom_addr + elem_rel : owner.rom_addr + elem_rel + spec.width
                ]
            )
            if spec.reject_zero and int.from_bytes(elem_bytes, "big") == 0:
                self._reject_transaction(
                    active_offsets,
                    f"Refused zero value for protected scalar {owner.table_name} "
                    f"(scalar_id {owner.scalar_id}).",
                )
                return False
        return True

    def _validate_scalar_group(
        self,
        owner: _OwnedRegion,
        offsets: list[int],
        active_offsets: list[int],
    ) -> bool:
        ltp = self._ltp
        if owner.scalar_id is None:
            self._reject_transaction(
                active_offsets,
                f"Refused live edit: {owner.table_name} has no scalar_id.",
            )
            return False
        if (
            owner.capability == "ms_limiter_shadow"
            and owner.map_slot is not None
            and (self._active_map_slot is None or self._active_map_slot != owner.map_slot)
        ):
            active_desc = (
                f"Map {self._active_map_slot + 1}"
                if self._active_map_slot is not None
                else "unknown"
            )
            self._reject_transaction(
                active_offsets,
                f"Map {owner.map_slot + 1} limiter edit skipped: "
                f"active ECU map slot is {active_desc}.",
            )
            return False
        spec = self._scalar_spec(owner.scalar_id)
        if spec is None:
            self._reject_transaction(
                active_offsets,
                f"Unknown direct scalar_id {owner.scalar_id} for {owner.table_name}.",
            )
            return False
        if spec.requires_mscf and not (self._cap_flags & ltp.CAP_MSCF_PRESENT):
            self._reject_transaction(
                active_offsets,
                f"Refused live limiter edit on {owner.table_name}: "
                "ECU firmware reports MSCF absent.",
            )
            return False
        return self._validate_scalar_offsets(owner, spec, offsets, active_offsets)

    def _validate_grouped_regions(
        self,
        grouped: dict[int, tuple[_OwnedRegion, list[int]]],
        active_offsets: list[int],
    ) -> bool:
        for owner, offsets in grouped.values():
            if owner.capability == "explicit_axis":
                axis_bytes = bytes(
                    self._session.working[owner.rom_addr : owner.rom_addr + owner.byte_length]
                )
                if not _is_axis_monotonic(axis_bytes, owner.axis_mono):
                    self._reject_transaction(
                        active_offsets,
                        f"Refused non-monotonic axis edit on {owner.table_name} "
                        f"(0x{owner.rom_addr:05X}).",
                    )
                    return False
            elif owner.capability in _SCALAR_CAPABILITIES and not self._validate_scalar_group(
                owner, offsets, active_offsets
            ):
                return False
        return True

    def _collect_pending_map_regions(
        self,
        grouped: dict[int, tuple[_OwnedRegion, list[int]]],
        active_offsets: list[int],
    ) -> list[_OwnedRegion] | None:
        pending_map_regions: list[_OwnedRegion] = []
        seen_map_addrs: set[int] = set()
        for owner, _offsets in grouped.values():
            if owner.capability not in _POOL_CAPABILITIES:
                continue
            for linked_addr in owner.linked_addresses:
                linked_reg = self._region_by_rom_addr.get(linked_addr)
                if (
                    linked_reg is None
                    or linked_reg.capability not in _POOL_CAPABILITIES
                    or linked_reg.rom_addr in self._slot_by_rom_addr
                    or linked_reg.rom_addr in seen_map_addrs
                ):
                    continue
                if (
                    self._rom_meta is None
                    or not self._rom_meta.contains_rom_range(
                        linked_reg.rom_addr, linked_reg.byte_length
                    )
                    or linked_reg.byte_length > self._max_slot_length
                ):
                    self._reject_transaction(
                        active_offsets,
                        f"Refused live edit: linked table {linked_reg.table_name} "
                        f"(0x{linked_reg.rom_addr:05X}, {linked_reg.byte_length} B) "
                        "is outside allowed ECU calibration windows.",
                    )
                    return None
                seen_map_addrs.add(linked_reg.rom_addr)
                pending_map_regions.append(linked_reg)
            if (
                owner.rom_addr not in self._slot_by_rom_addr
                and owner.rom_addr not in seen_map_addrs
            ):
                seen_map_addrs.add(owner.rom_addr)
                pending_map_regions.append(owner)
        return pending_map_regions

    def _preflight_pool_capacity(
        self,
        grouped: dict[int, tuple[_OwnedRegion, list[int]]],
        active_offsets: list[int],
    ) -> bool:
        pending_map_regions = self._collect_pending_map_regions(grouped, active_offsets)
        if pending_map_regions is None:
            return False
        if not pending_map_regions:
            return True
        free_slot_count = self._max_slots - len(self._slots)
        if len(pending_map_regions) > free_slot_count:
            self._reject_transaction(
                active_offsets,
                f"Live tuning redirect table full: need {len(pending_map_regions)} slot(s), "
                f"only {free_slot_count} of {self._max_slots} free.",
            )
            return False
        sim_spans = [(alloc.pool_off, alloc.length) for alloc in self._slots.values()]
        for reg in pending_map_regions:
            sim_off = self._find_pool_span_in(sim_spans, reg.byte_length)
            if sim_off is None:
                need_bytes = sum(r.byte_length for r in pending_map_regions)
                self._reject_transaction(
                    active_offsets,
                    f"Live RAM pool full ({self.pool_used}/{self._pool_size} B used; "
                    f"need {need_bytes} B across {len(pending_map_regions)} slot(s) "
                    f"for {reg.table_name}).",
                )
                return False
            sim_spans.append((sim_off, reg.byte_length))
        return True

    def _partition_active_offsets(self, changed_offsets: list[int]) -> list[int]:
        """Clear unsynced stock offsets in place and return offsets needing sync."""
        active_offsets: list[int] = []
        for pos in changed_offsets:
            owner = self._find_owner(pos)
            if self._is_offset_unsynced_stock(owner, pos):
                self._rejected_offsets.discard(pos)
                if self._cell_states.get(pos) == LiveSyncState.FAILED:
                    self._cell_states.pop(pos, None)
            else:
                active_offsets.append(pos)
        return active_offsets

    def _is_strictly_flash_only(self, active_offsets: list[int]) -> bool:
        return all(
            (owner := self._find_owner(pos)) is not None and owner.capability == "flash_only"
            for pos in active_offsets
        )

    def _execute_grouped_sync(
        self,
        grouped: dict[int, tuple[_OwnedRegion, list[int]]],
        active_offsets: list[int],
    ) -> None:
        for pos in active_offsets:
            self._cell_states[pos] = LiveSyncState.PENDING
        try:
            for owner, offsets in grouped.values():
                if owner.capability in _SCALAR_CAPABILITIES:
                    self._sync_scalar_region(owner, offsets)
                elif owner.capability == "explicit_axis":
                    self._sync_axis_region(owner)
                else:
                    self._sync_pool_region(owner, offsets)
        except (
            LiveTuningError,
            LiveTuningTransportError,
            OSError,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as exc:
            self._last_error = str(exc)
            for pos in active_offsets:
                if self._cell_states.get(pos) == LiveSyncState.PENDING:
                    self._cell_states[pos] = LiveSyncState.FAILED
            self._recompute_ram_diverged()
            self._notify_state_listeners()
            return

        self._recompute_ram_diverged()
        self._last_error = ""
        self._notify_state_listeners()

    def _on_transaction(self, tx: Transaction, kind: str) -> None:
        if not self._armed:
            return
        changed_offsets = self._collect_changed_offsets(tx, kind)
        if not changed_offsets:
            return

        active_offsets = self._partition_active_offsets(
            self._expand_element_offsets(changed_offsets)
        )
        if not active_offsets:
            self._finish_noop_offsets([])
            return

        # Calm LOCAL ONLY handling: declared flash_only edits leave cells IDLE with zero
        # CAN frames and without setting ram_diverged or last_error. Unowned addresses and
        # mixed live+flash_only transactions still enter Phase 1 and fail closed.
        if self._is_strictly_flash_only(active_offsets):
            self._finish_noop_offsets(active_offsets)
            return

        # Phase 1: Fail-closed allowlist and pre-flight validation (zero ECU traffic on reject).
        grouped = self._group_and_validate_owners(active_offsets)
        if (
            grouped is None
            or not self._validate_grouped_regions(grouped, active_offsets)
            or not self._preflight_pool_capacity(grouped, active_offsets)
        ):
            return

        # Phase 2: Mark PENDING and synchronize to ECU with readback verification.
        self._execute_grouped_sync(grouped, active_offsets)

    def _reject_transaction(self, offsets: list[int], reason: str) -> None:
        self._last_error = reason
        work = self._session.working
        stock = self._session.stock_bytes
        for pos in offsets:
            self._cell_states[pos] = LiveSyncState.FAILED
            if work[pos] != stock[pos]:
                self._rejected_offsets.add(pos)
        self._recompute_ram_diverged()
        self._notify_state_listeners()
