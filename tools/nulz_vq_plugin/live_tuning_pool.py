"""Readback verification, pool allocation, and region write mixin for ``VqLiveTuningManager``."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from nulz.sdk import LiveSyncState, LiveTuningError  # ty: ignore[import-not-found]

from .live_tuning_types import (
    _POOL_CAPABILITIES,
    LiveTuningTransportError,
    _coalesce_runs,
    _OwnedRegion,
    _status_name,
    _status_or_none,
    _VqSlotAllocation,
)

if TYPE_CHECKING:
    from nulz.rom.engine import RomSession  # ty: ignore[import-not-found]

    from .live_tuning_types import (
        LiveTuningTransportProvider,
        VqDirectScalarMeta,
        _LtpModule,
    )

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(
        f"{__package__}.protocols" if (__package__ is not None and __package__) else "protocols"
    ),
)


class _VqLiveTuningPoolMixin:
    """Readback verification, pool allocator, slot mapping, and scalar/axis/pool sync writers."""

    if TYPE_CHECKING:
        _ltp: _LtpModule
        _session: RomSession
        _provider: LiveTuningTransportProvider
        _pool_size: int
        _max_slots: int
        _staging_size: int
        _ram_diverged: bool
        _transport_ram_diverged: bool
        _has_synced_writes: bool
        _last_error: str
        _slots: dict[int, _VqSlotAllocation]
        _slot_by_rom_addr: dict[int, int]
        _slot_gen_cache: dict[int, int]
        _cell_states: dict[int, LiveSyncState]
        _rejected_offsets: set[int]
        _synced_scalars: dict[tuple[int, int], tuple[int, int]]
        _region_by_rom_addr: dict[int, _OwnedRegion]

        @property
        def pool_used(self) -> int: ...
        @property
        def active_slots(self) -> tuple[_VqSlotAllocation, ...]: ...
        def _scalar_spec(self, scalar_id: int) -> VqDirectScalarMeta | None: ...
        def _has_active_rejected_divergence(self) -> bool: ...
        def _recompute_ram_diverged(self) -> None: ...
        def _notify_state_listeners(self) -> None: ...
        def _next_seq8(self) -> int: ...
        def _next_seq7(self) -> int: ...

    # ------------------------------------------------------------------
    # Readback verification
    # ------------------------------------------------------------------

    def _verify_slot_readbacks(self, errors: list[str]) -> bool:
        ltp = self._ltp
        all_ok = True
        for alloc in self.active_slots:
            expected = bytes(self._session.working[alloc.rom_addr : alloc.rom_addr + alloc.length])
            try:
                actual = self._provider.read_bytes(
                    ltp.READ_REGION_POOL, alloc.pool_off, alloc.length
                )
            except (
                LiveTuningError,
                LiveTuningTransportError,
                OSError,
                RuntimeError,
                TimeoutError,
            ) as exc:
                all_ok = False
                errors.append(f"slot {alloc.slot} ({alloc.table_name}): read error {exc}")
                for pos in range(alloc.rom_addr, alloc.rom_addr + alloc.length):
                    self._cell_states[pos] = LiveSyncState.FAILED
                continue
            if actual != expected:
                all_ok = False
                errors.append(f"slot {alloc.slot} ({alloc.table_name}): RAM mismatch")
                for i in range(alloc.length):
                    pos = alloc.rom_addr + i
                    self._cell_states[pos] = (
                        LiveSyncState.FAILED
                        if (i >= len(actual) or actual[i] != expected[i])
                        else LiveSyncState.SYNCED
                    )
            else:
                for pos in range(alloc.rom_addr, alloc.rom_addr + alloc.length):
                    if (
                        self._cell_states.get(pos) in (LiveSyncState.PENDING, LiveSyncState.FAILED)
                        or self._session.working[pos] != self._session.stock_bytes[pos]
                    ):
                        self._cell_states[pos] = LiveSyncState.SYNCED
        return all_ok

    def _verify_scalar_readbacks(self, errors: list[str]) -> bool:
        ltp = self._ltp
        all_ok = True
        for (scalar_id, wire_sub_off), (rom_off, width) in sorted(self._synced_scalars.items()):
            spec = self._scalar_spec(scalar_id)
            if spec is None:
                continue
            region = ltp.READ_REGION_MS_LIMITERS if spec.requires_mscf else ltp.READ_REGION_SCALARS
            read_off = spec.shadow_off + wire_sub_off
            expected = bytes(self._session.working[rom_off : rom_off + width])
            try:
                actual = self._provider.read_bytes(region, read_off, width)
            except (
                LiveTuningError,
                LiveTuningTransportError,
                OSError,
                RuntimeError,
                TimeoutError,
            ) as exc:
                all_ok = False
                errors.append(f"scalar {scalar_id}+{wire_sub_off}: read error {exc}")
                for pos in range(rom_off, rom_off + width):
                    self._cell_states[pos] = LiveSyncState.FAILED
                continue
            if actual != expected:
                all_ok = False
                errors.append(
                    f"scalar {scalar_id}+{wire_sub_off}: RAM {actual.hex()} != {expected.hex()}"
                )
                state = LiveSyncState.FAILED
            else:
                state = LiveSyncState.SYNCED
            for pos in range(rom_off, rom_off + width):
                self._cell_states[pos] = state
        return all_ok

    def readback_verify_all(self) -> bool:
        """Verify every mapped pool slot and synced scalar against ``session.working``."""
        errors: list[str] = []
        slots_ok = self._verify_slot_readbacks(errors)
        scalars_ok = self._verify_scalar_readbacks(errors)
        all_ok = slots_ok and scalars_ok

        self._transport_ram_diverged = not all_ok
        if self._has_active_rejected_divergence():
            all_ok = False
            errors.append(
                f"{len(self._rejected_offsets)} rejected edit byte(s) differ from ECU Flash/RAM"
            )
            for pos in self._rejected_offsets:
                self._cell_states[pos] = LiveSyncState.FAILED

        self._recompute_ram_diverged()
        if not all_ok:
            self._ram_diverged = True
            self._last_error = "Readback mismatch: " + "; ".join(errors[:4])
        else:
            self._ram_diverged = False
            self._last_error = ""
        self._notify_state_listeners()
        return all_ok

    # ------------------------------------------------------------------
    # Pool allocation and mapping helpers
    # ------------------------------------------------------------------

    def _allocate_slot_index(self) -> int | None:
        for idx in range(self._max_slots):
            if idx not in self._slots:
                return idx
        return None

    def _find_pool_span_in(self, spans: list[tuple[int, int]], length: int) -> int | None:
        """First-fit 4-byte-aligned gap of ``length`` bytes among ``spans``."""
        if length <= 0 or length > self._pool_size:
            return None
        ordered = sorted(spans, key=lambda s: s[0])
        cursor = 0
        for span_off, span_len in ordered:
            cursor = (cursor + 3) & ~3
            if cursor + length <= span_off:
                return cursor
            cursor = max(cursor, span_off + span_len)
        cursor = (cursor + 3) & ~3
        if cursor + length <= self._pool_size:
            return cursor
        return None

    def _allocate_pool_span(self, length: int) -> int | None:
        """First-fit 4-byte-aligned inactive span of ``length`` bytes in the ECU pool."""
        spans = [(alloc.pool_off, alloc.length) for alloc in self._slots.values()]
        return self._find_pool_span_in(spans, length)

    def _ensure_mapped(self, reg: _OwnedRegion) -> tuple[_VqSlotAllocation, bool]:
        """Return ``(allocation, newly_mapped)`` for a pool-backed region."""
        ltp = self._ltp
        existing_slot = self._slot_by_rom_addr.get(reg.rom_addr)
        if existing_slot is not None:
            return self._slots[existing_slot], False

        slot = self._allocate_slot_index()
        if slot is None:
            raise LiveTuningError(
                f"Live tuning redirect table full (all {self._max_slots} slots in use); "
                f"unmap an unused table before editing {reg.table_name}."
            )
        pool_off = self._allocate_pool_span(reg.byte_length)
        if pool_off is None:
            raise LiveTuningError(
                f"Live RAM pool full ({self.pool_used}/{self._pool_size} B used; "
                f"need {reg.byte_length} B for {reg.table_name})."
            )

        flags = ltp.MAP_FLAG_COPY_FLASH
        if reg.capability == "explicit_axis":
            if reg.axis_mono == "u8":
                flags |= ltp.MAP_FLAG_AXIS_U8_MONO
            elif reg.axis_mono == "u16":
                flags |= ltp.MAP_FLAG_AXIS_U16_MONO
            else:
                raise LiveTuningError(
                    f"Axis {reg.table_name} has invalid axis_mono={reg.axis_mono!r}."
                )

        st = self._provider.map_slot(
            slot,
            reg.rom_addr,
            pool_off,
            reg.byte_length,
            flags,
            initial_bytes=None,
        )
        if st != ltp.Status.OK:
            raise LiveTuningError(
                f"LT_MAP_COMMIT failed for {reg.table_name} (0x{reg.rom_addr:05X}): "
                f"{_status_name(ltp, st)}.",
                status=_status_or_none(ltp, st),
            )

        next_gen = (self._slot_gen_cache.get(slot, 0) + 1) & 0xFF
        self._slot_gen_cache[slot] = next_gen
        alloc = _VqSlotAllocation(
            slot=slot,
            rom_addr=reg.rom_addr,
            pool_off=pool_off,
            length=reg.byte_length,
            flags=flags,
            gen=next_gen,
            table_name=reg.table_name,
        )
        self._slots[slot] = alloc
        self._slot_by_rom_addr[reg.rom_addr] = slot
        return alloc, True

    # ------------------------------------------------------------------
    # Region writers (scalar, axis, pool)
    # ------------------------------------------------------------------

    def _sync_scalar_region(self, owner: _OwnedRegion, offsets: list[int]) -> None:
        ltp = self._ltp
        if owner.scalar_id is None:
            raise LiveTuningError(f"Scalar region {owner.table_name} has no scalar_id.")
        spec = self._scalar_spec(owner.scalar_id)
        if spec is None:
            raise LiveTuningError(
                f"Unknown direct scalar_id {owner.scalar_id} for {owner.table_name}."
            )
        base_sub = owner.sub_off if owner.sub_off is not None else 0
        elem_rels = sorted({((pos - owner.rom_addr) // spec.width) * spec.width for pos in offsets})
        region = ltp.READ_REGION_MS_LIMITERS if spec.requires_mscf else ltp.READ_REGION_SCALARS

        for elem_rel in elem_rels:
            rom_off = owner.rom_addr + elem_rel
            wire_sub = base_sub + elem_rel
            data = bytes(self._session.working[rom_off : rom_off + spec.width])
            st = self._provider.scalar_set(owner.scalar_id, wire_sub, data, self._next_seq7())
            if st != ltp.Status.OK:
                for p in range(rom_off, rom_off + spec.width):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"LT_SCALAR_SET failed for {owner.table_name} "
                    f"(scalar_id={owner.scalar_id}, sub_off={wire_sub}): "
                    f"{_status_name(ltp, st)}.",
                    status=_status_or_none(ltp, st),
                )

            read_off = spec.shadow_off + wire_sub
            actual = self._provider.read_bytes(region, read_off, spec.width)
            if actual != data:
                self._transport_ram_diverged = True
                self._recompute_ram_diverged()
                for p in range(rom_off, rom_off + spec.width):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"Scalar readback mismatch on {owner.table_name} "
                    f"(wrote {data.hex()}, read {actual.hex()})."
                )

            for p in range(rom_off, rom_off + spec.width):
                self._cell_states[p] = LiveSyncState.SYNCED
                self._rejected_offsets.discard(p)
            self._synced_scalars[(owner.scalar_id, wire_sub)] = (rom_off, spec.width)
            self._has_synced_writes = True

    def _commit_ping_pong_slot(
        self,
        alloc: _VqSlotAllocation,
        new_off: int,
        payload: bytes,
    ) -> _VqSlotAllocation:
        next_gen = (alloc.gen + 1) & 0xFF
        self._slot_gen_cache[alloc.slot] = next_gen
        updated = _VqSlotAllocation(
            slot=alloc.slot,
            rom_addr=alloc.rom_addr,
            pool_off=new_off,
            length=len(payload),
            flags=alloc.flags,
            gen=next_gen,
            table_name=alloc.table_name,
        )
        self._slots[alloc.slot] = updated
        return updated

    def _write_axis_payload(
        self,
        owner: _OwnedRegion,
        alloc: _VqSlotAllocation,
        axis_bytes: bytes,
    ) -> int:
        ltp = self._ltp
        if len(axis_bytes) <= self._staging_size:
            st = self._provider.write_staging(alloc.slot, alloc.pool_off, axis_bytes)
            if st != ltp.Status.OK:
                self._mark_run_failed(owner.rom_addr, 0, owner.byte_length)
                raise LiveTuningError(
                    f"Staging axis update failed for {owner.table_name}: {_status_name(ltp, st)}.",
                    status=_status_or_none(ltp, st),
                )
            return alloc.pool_off

        new_off = self._allocate_pool_span(len(axis_bytes))
        if new_off is None:
            self._mark_run_failed(owner.rom_addr, 0, owner.byte_length)
            raise LiveTuningError(
                f"Live RAM pool has insufficient inactive space ({len(axis_bytes)} B) "
                f"for atomic ping-pong update of axis {owner.table_name}."
            )
        st = self._provider.write_ping_pong(alloc.slot, new_off, axis_bytes)
        if st != ltp.Status.OK:
            self._mark_run_failed(owner.rom_addr, 0, owner.byte_length)
            raise LiveTuningError(
                f"Ping-pong axis update failed for {owner.table_name}: {_status_name(ltp, st)}.",
                status=_status_or_none(ltp, st),
            )
        self._commit_ping_pong_slot(alloc, new_off, axis_bytes)
        return new_off

    def _sync_axis_region(self, owner: _OwnedRegion) -> None:
        ltp = self._ltp
        alloc, _newly_mapped = self._ensure_mapped(owner)
        axis_bytes = bytes(
            self._session.working[owner.rom_addr : owner.rom_addr + owner.byte_length]
        )
        verify_off = self._write_axis_payload(owner, alloc, axis_bytes)
        actual = self._provider.read_bytes(ltp.READ_REGION_POOL, verify_off, owner.byte_length)
        if actual != axis_bytes:
            self._transport_ram_diverged = True
            self._recompute_ram_diverged()
            self._mark_run_failed(owner.rom_addr, 0, owner.byte_length)
            raise LiveTuningError(
                f"Axis readback mismatch on {owner.table_name} (0x{owner.rom_addr:05X})."
            )

        for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
            self._cell_states[p] = LiveSyncState.SYNCED
            self._rejected_offsets.discard(p)
        self._has_synced_writes = True

    def _sync_pool_region(self, owner: _OwnedRegion, offsets: list[int]) -> None:
        # Ensure Dual MAF (or any linked companion table) is mapped alongside this region.
        for linked_addr in owner.linked_addresses:
            linked_reg = self._region_by_rom_addr.get(linked_addr)
            if linked_reg is not None and linked_reg.capability in _POOL_CAPABILITIES:
                linked_alloc, linked_new = self._ensure_mapped(linked_reg)
                if linked_new:
                    prior_linked = self._preexisting_diff_offsets(linked_reg)
                    if prior_linked:
                        self._write_pool_offsets(linked_reg, linked_alloc, prior_linked)

        alloc, newly_mapped = self._ensure_mapped(owner)
        all_rel = {pos - owner.rom_addr for pos in offsets}
        if newly_mapped:
            all_rel.update(self._preexisting_diff_offsets(owner))

        self._write_pool_offsets(owner, alloc, sorted(all_rel))

    def _preexisting_diff_offsets(self, reg: _OwnedRegion) -> list[int]:
        work = self._session.working
        stock = self._session.stock_bytes
        return [
            rel
            for rel in range(reg.byte_length)
            if work[reg.rom_addr + rel] != stock[reg.rom_addr + rel]
        ]

    def _try_ping_pong_write(
        self,
        owner: _OwnedRegion,
        alloc: _VqSlotAllocation,
        unique_rel: list[int],
    ) -> bool:
        ltp = self._ltp
        new_off = self._allocate_pool_span(owner.byte_length)
        if new_off is None:
            return False
        full_data = bytes(
            self._session.working[owner.rom_addr : owner.rom_addr + owner.byte_length]
        )
        st = self._provider.write_ping_pong(alloc.slot, new_off, full_data)
        if st != ltp.Status.OK:
            for rel in unique_rel:
                self._cell_states[owner.rom_addr + rel] = LiveSyncState.FAILED
            raise LiveTuningError(
                f"Ping-pong write failed on {owner.table_name}: {_status_name(ltp, st)}.",
                status=_status_or_none(ltp, st),
            )
        self._commit_ping_pong_slot(alloc, new_off, full_data)
        actual = self._provider.read_bytes(ltp.READ_REGION_POOL, new_off, owner.byte_length)
        if actual != full_data:
            self._transport_ram_diverged = True
            self._recompute_ram_diverged()
            for rel in unique_rel:
                self._cell_states[owner.rom_addr + rel] = LiveSyncState.FAILED
            raise LiveTuningError(
                f"Pool readback mismatch on {owner.table_name} "
                f"(0x{owner.rom_addr:05X}, {owner.byte_length} B)."
            )
        for rel in unique_rel:
            pos = owner.rom_addr + rel
            self._cell_states[pos] = LiveSyncState.SYNCED
            self._rejected_offsets.discard(pos)
        self._has_synced_writes = True
        return True

    @staticmethod
    def _align_element_runs(
        owner: _OwnedRegion,
        runs: list[tuple[int, int]],
    ) -> list[tuple[int, int]]:
        w = max(1, owner.element_width)
        if w <= 1:
            return runs
        aligned_runs: list[tuple[int, int]] = []
        for s, e in runs:
            s_al = s - (s % w)
            e_al = min(owner.byte_length, ((e + w - 1) // w) * w)
            if aligned_runs and s_al <= aligned_runs[-1][1]:
                aligned_runs[-1] = (aligned_runs[-1][0], max(aligned_runs[-1][1], e_al))
            else:
                aligned_runs.append((s_al, e_al))
        return aligned_runs

    def _write_pool_run(
        self,
        owner: _OwnedRegion,
        alloc: _VqSlotAllocation,
        start_rel: int,
        end_rel: int,
        *,
        chunk_step: int,
    ) -> None:
        ltp = self._ltp
        run_len = end_rel - start_rel
        data = bytes(self._session.working[owner.rom_addr + start_rel : owner.rom_addr + end_rel])
        pool_off = alloc.pool_off + start_rel

        if run_len == 1 or (run_len == 2 and (pool_off & 1) == 0):
            st = self._provider.write_small(pool_off, data, self._next_seq8())
            if st != ltp.Status.OK:
                self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
                raise LiveTuningError(
                    f"LT_WRITE_SMALL failed on {owner.table_name} "
                    f"(pool_off={pool_off}): {_status_name(ltp, st)}.",
                    status=_status_or_none(ltp, st),
                )
        elif run_len <= self._staging_size:
            st = self._provider.write_staging(alloc.slot, pool_off, data)
            if st != ltp.Status.OK:
                self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
                raise LiveTuningError(
                    f"Staging write failed on {owner.table_name} "
                    f"(pool_off={pool_off}, len={run_len}): {_status_name(ltp, st)}.",
                    status=_status_or_none(ltp, st),
                )
        else:
            for chunk_off in range(0, run_len, chunk_step):
                chunk = data[chunk_off : chunk_off + chunk_step]
                st = self._provider.write_staging(alloc.slot, pool_off + chunk_off, chunk)
                if st != ltp.Status.OK:
                    self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
                    raise LiveTuningError(
                        f"Chunked staging write failed on {owner.table_name} "
                        f"(off={pool_off + chunk_off}, len={len(chunk)}): "
                        f"{_status_name(ltp, st)}.",
                        status=_status_or_none(ltp, st),
                    )

        actual = self._provider.read_bytes(ltp.READ_REGION_POOL, pool_off, run_len)
        if actual != data:
            self._transport_ram_diverged = True
            self._recompute_ram_diverged()
            self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
            raise LiveTuningError(
                f"Pool readback mismatch on {owner.table_name} "
                f"(0x{owner.rom_addr + start_rel:05X}, {run_len} B)."
            )

        for rel in range(start_rel, end_rel):
            pos = owner.rom_addr + rel
            self._cell_states[pos] = LiveSyncState.SYNCED
            self._rejected_offsets.discard(pos)
        self._has_synced_writes = True

    def _write_pool_offsets(
        self,
        owner: _OwnedRegion,
        alloc: _VqSlotAllocation,
        rel_offsets: list[int],
    ) -> None:
        unique_rel = sorted(set(rel_offsets))
        if not unique_rel:
            return

        # Large multi-cell updates (> staging_size bytes) prefer a single atomic
        # ping-pong swap when inactive pool space is available.
        if len(unique_rel) > self._staging_size and self._try_ping_pong_write(
            owner, alloc, unique_rel
        ):
            return

        runs = self._align_element_runs(owner, _coalesce_runs(unique_rel))
        w = max(1, owner.element_width)
        chunk_step = (
            max(w, (self._staging_size // w) * w) if w <= self._staging_size else self._staging_size
        )
        for start_rel, end_rel in runs:
            self._write_pool_run(owner, alloc, start_rel, end_rel, chunk_step=chunk_step)

    def _mark_run_failed(self, base_addr: int, start_rel: int, end_rel: int) -> None:
        for rel in range(start_rel, end_rel):
            self._cell_states[base_addr + rel] = LiveSyncState.FAILED
