"""Fail-closed transaction preflight and dispatch mixin for ``VqLiveTuningManager``."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from nulz.sdk import LiveSyncState

from .live_tuning_types import (
    _OwnedRegion,
    _POOL_CAPABILITIES,
    _SCALAR_CAPABILITIES,
    _is_axis_monotonic,
)

if TYPE_CHECKING:
    from nulz.rom.engine import Transaction

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(f"{__package__}.protocols" if __package__ else "protocols"),
)


class _VqLiveTuningTxMixin:
    """Transaction validation, calm flash-only filtering, and dispatch to region writers."""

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

    def _is_offset_unsynced_stock(self, owner: _OwnedRegion | None, pos: int) -> bool:
        """Return True when ``pos`` (and its enclosing element) equals stock with no RAM override."""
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
            if owner.scalar_id is None:
                return True
            spec = self._scalar_spec(owner.scalar_id)
            if spec is None:
                return True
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
        return False

    def _on_transaction(self, tx: Transaction, kind: str) -> None:
        if not self._armed:
            return

        ltp = self._ltp
        checksum_offsets = self._session.checksum_offsets()
        changed_offsets: list[int] = []
        for ch in tx.changes:
            length = len(ch.after) if kind != "undo" else len(ch.before)
            for pos in range(ch.offset, ch.offset + length):
                if pos not in checksum_offsets:
                    changed_offsets.append(pos)

        if not changed_offsets:
            return

        changed_offsets = self._expand_element_offsets(changed_offsets)

        # Clear flash_only / unmapped offsets that have returned to stock_bytes
        # (e.g. Undo / Revert Table to Stock) with ZERO CAN frames and no new slots.
        noop_stock_offsets: list[int] = []
        active_offsets: list[int] = []
        for pos in changed_offsets:
            owner = self._find_owner(pos)
            if self._is_offset_unsynced_stock(owner, pos):
                noop_stock_offsets.append(pos)
            else:
                active_offsets.append(pos)

        for pos in noop_stock_offsets:
            self._rejected_offsets.discard(pos)
            if self._cell_states.get(pos) == LiveSyncState.FAILED:
                self._cell_states.pop(pos, None)

        if not active_offsets:
            self._recompute_ram_diverged()
            if not self._ram_diverged and not any(
                st == LiveSyncState.FAILED for st in self._cell_states.values()
            ):
                self._last_error = ""
            self._notify_state_listeners()
            return

        # Calm LOCAL ONLY handling: if every active offset belongs strictly to a
        # declared flash_only table/axis/switch, leave cells IDLE with zero CAN
        # frames, without setting ram_diverged or last_error. Unowned/unknown
        # addresses (owner is None) and mixed live+flash_only transactions still
        # enter Phase 1 and fail closed.
        if all(
            (owner := self._find_owner(pos)) is not None
            and owner.capability == "flash_only"
            for pos in active_offsets
        ):
            for pos in active_offsets:
                self._rejected_offsets.discard(pos)
                if self._cell_states.get(pos) == LiveSyncState.FAILED:
                    self._cell_states.pop(pos, None)
            self._recompute_ram_diverged()
            if not self._ram_diverged and not any(
                st == LiveSyncState.FAILED for st in self._cell_states.values()
            ):
                self._last_error = ""
            self._notify_state_listeners()
            return

        # Phase 1: Fail-closed allowlist and pre-flight validation (zero ECU traffic on reject).
        grouped: dict[int, tuple[_OwnedRegion, list[int]]] = {}
        for pos in active_offsets:
            owner = self._find_owner(pos)
            if owner is None or owner.capability == "flash_only":
                label = owner.table_name if owner is not None else "unknown ROM range"
                self._reject_transaction(
                    active_offsets,
                    f"Refused live edit on flash_only / unmapped region: "
                    f"{label} (0x{pos:05X}).",
                )
                return
            if owner.capability in _POOL_CAPABILITIES:
                if (
                    self._rom_meta is None
                    or not self._rom_meta.contains_rom_range(
                        owner.rom_addr, owner.byte_length
                    )
                    or owner.byte_length > self._max_slot_length
                ):
                    self._reject_transaction(
                        active_offsets,
                        f"Refused live edit: {owner.table_name} (0x{owner.rom_addr:05X}, "
                        f"{owner.byte_length} B) is outside allowed ECU calibration windows.",
                    )
                    return
            elif owner.capability in _SCALAR_CAPABILITIES:
                if owner.scalar_id is None:
                    self._reject_transaction(
                        active_offsets,
                        f"Refused live edit: {owner.table_name} has no scalar_id.",
                    )
                    return
            else:
                self._reject_transaction(
                    active_offsets,
                    f"Refused live edit: unsupported capability {owner.capability!r} "
                    f"on {owner.table_name}.",
                )
                return

            bucket = grouped.get(owner.rom_addr)
            if bucket is None:
                grouped[owner.rom_addr] = (owner, [pos])
            else:
                bucket[1].append(pos)

        for owner, offsets in grouped.values():
            if owner.capability == "explicit_axis":
                axis_bytes = bytes(
                    self._session.working[
                        owner.rom_addr : owner.rom_addr + owner.byte_length
                    ]
                )
                if not _is_axis_monotonic(axis_bytes, owner.axis_mono):
                    self._reject_transaction(
                        active_offsets,
                        f"Refused non-monotonic axis edit on {owner.table_name} "
                        f"(0x{owner.rom_addr:05X}).",
                    )
                    return
            elif owner.capability in _SCALAR_CAPABILITIES:
                assert owner.scalar_id is not None
                if (
                    owner.capability == "ms_limiter_shadow"
                    and owner.map_slot is not None
                ):
                    if (
                        self._active_map_slot is None
                        or self._active_map_slot != owner.map_slot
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
                        return
                spec = self._scalar_spec(owner.scalar_id)
                if spec is None:
                    self._reject_transaction(
                        active_offsets,
                        f"Unknown direct scalar_id {owner.scalar_id} for {owner.table_name}.",
                    )
                    return
                if spec.requires_mscf and not (self._cap_flags & ltp.CAP_MSCF_PRESENT):
                    self._reject_transaction(
                        active_offsets,
                        f"Refused live limiter edit on {owner.table_name}: "
                        "ECU firmware reports MSCF absent.",
                    )
                    return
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
                        return
                    elem_bytes = bytes(
                        self._session.working[
                            owner.rom_addr + elem_rel : owner.rom_addr + elem_rel + spec.width
                        ]
                    )
                    val = int.from_bytes(elem_bytes, "big")
                    if spec.reject_zero and val == 0:
                        self._reject_transaction(
                            active_offsets,
                            f"Refused zero value for protected scalar {owner.table_name} "
                            f"(scalar_id {owner.scalar_id}).",
                        )
                        return

        # Pre-flight atomic slot + pool simulation across ALL unmapped regions in
        # grouped AND their linked_addresses (Dual MAF, DBW mirrored validation copies).
        pending_map_regions: list[_OwnedRegion] = []
        seen_map_addrs: set[int] = set()
        for owner, _offsets in grouped.values():
            if owner.capability not in _POOL_CAPABILITIES:
                continue
            for linked_addr in owner.linked_addresses:
                linked_reg = self._region_by_rom_addr.get(linked_addr)
                if (
                    linked_reg is not None
                    and linked_reg.capability in _POOL_CAPABILITIES
                    and linked_reg.rom_addr not in self._slot_by_rom_addr
                    and linked_reg.rom_addr not in seen_map_addrs
                ):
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
                        return
                    seen_map_addrs.add(linked_reg.rom_addr)
                    pending_map_regions.append(linked_reg)
            if (
                owner.rom_addr not in self._slot_by_rom_addr
                and owner.rom_addr not in seen_map_addrs
            ):
                seen_map_addrs.add(owner.rom_addr)
                pending_map_regions.append(owner)

        if pending_map_regions:
            free_slot_count = self._max_slots - len(self._slots)
            if len(pending_map_regions) > free_slot_count:
                self._reject_transaction(
                    active_offsets,
                    f"Live tuning redirect table full: need {len(pending_map_regions)} slot(s), "
                    f"only {free_slot_count} of {self._max_slots} free.",
                )
                return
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
                    return
                sim_spans.append((sim_off, reg.byte_length))

        # Phase 2: Mark PENDING and synchronize to ECU with readback verification.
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
        except Exception as exc:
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
