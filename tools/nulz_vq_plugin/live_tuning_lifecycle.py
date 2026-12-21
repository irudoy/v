"""Session lifecycle, reconnect sync, slot unmap, and bus/ECU event mixin for ``VqLiveTuningManager``."""

from __future__ import annotations

import math
import sys
from typing import Any, Mapping

from nulz.sdk import (
    LiveSyncState,
    LiveTuningError,
    LiveTuningStatus,
)

from .live_tuning_types import (
    _VqSlotAllocation,
    _extract_rom_ltcf_fingerprint,
    _status_name,
    _status_or_none,
)

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(f"{__package__}.protocols" if __package__ else "protocols"),
)


class _VqLiveTuningLifecycleMixin:
    """Arm/disarm, reconnect recovery, revert, slot unmapping, and lifecycle/context callbacks."""

    def arm(
        self,
        session_key: int | None = None,
        *,
        expected_fingerprint: int | None = None,
        initial_active_map_slot: int | None = None,
    ) -> LiveTuningStatus:
        """Handshake with ECU, verify fingerprint, unlock, recover slots, and subscribe."""
        ltp = self._ltp
        self._session.remove_transaction_listener(self._on_transaction)
        rom_meta = self._rom_meta
        if rom_meta is None:
            self._fail_arm(
                f"ROM {self._session.definition.rom_id.xmlid!r} has no live_tuning metadata."
            )
            raise LiveTuningError(self._last_error)

        try:
            p0 = self._provider.hello(0)
            p1 = self._provider.hello(1)
            p2 = self._provider.hello(2)
        except Exception as exc:
            self._connected = False
            self._fail_arm(f"LT_HELLO handshake failed: {exc}")
            raise LiveTuningError(self._last_error) from exc

        if not isinstance(p0, ltp.HelloPage0):
            self._fail_arm(f"LT_HELLO page 0 returned unexpected type {type(p0).__name__}")
            raise LiveTuningError(self._last_error)
        if not isinstance(p1, ltp.HelloPage1):
            self._fail_arm(f"LT_HELLO page 1 returned unexpected type {type(p1).__name__}")
            raise LiveTuningError(self._last_error)
        if not isinstance(p2, ltp.HelloPage2):
            self._fail_arm(f"LT_HELLO page 2 returned unexpected type {type(p2).__name__}")
            raise LiveTuningError(self._last_error)

        pm = getattr(rom_meta, "protocol_meta", None) or {}
        rom_pool_size = int(pm.get("pool_size") or 0)
        rom_max_slots = int(pm.get("max_slots") or ltp.MAX_SLOTS)

        if p0.protocol_version != ltp.PROTOCOL_VERSION:
            self._fail_arm(
                f"Unsupported ECU live-tuning protocol version {p0.protocol_version} "
                f"(expected {ltp.PROTOCOL_VERSION})."
            )
            raise LiveTuningError(self._last_error)
        if p0.pool_size < 4 or (p0.pool_size & 3) != 0 or p0.pool_size > rom_pool_size:
            self._fail_arm(
                f"Invalid ECU pool_size {p0.pool_size} (ROM definition allows up to {rom_pool_size})."
            )
            raise LiveTuningError(self._last_error)
        if not (1 <= p2.max_slots <= min(ltp.MAX_SLOTS, rom_max_slots)):
            self._fail_arm(
                f"Invalid ECU max_slots {p2.max_slots} (ROM definition allows 1..{rom_max_slots})."
            )
            raise LiveTuningError(self._last_error)
        if p1.build_fingerprint == 0:
            self._fail_arm("ECU reported zero build_fingerprint; refusing to arm.")
            raise LiveTuningError(self._last_error)

        req_fp = (
            expected_fingerprint
            if expected_fingerprint is not None
            else self._expected_fingerprint
        )
        if req_fp is None:
            req_fp = _extract_rom_ltcf_fingerprint(
                self._session.stock_bytes, config_addr=self._config_addr()
            )
        if req_fp is not None and p1.build_fingerprint != req_fp:
            self._fail_arm(
                f"ECU build_fingerprint mismatch: ECU reported 0x{p1.build_fingerprint:08X}, "
                f"expected 0x{req_fp:08X}."
            )
            raise LiveTuningError(self._last_error)

        key = (
            session_key
            if session_key is not None
            else self._provider.default_session_key_for_fingerprint(p1.build_fingerprint)
        )
        try:
            st = self._provider.unlock(key, ltp.UNLOCK_MODE_UNLOCK)
        except Exception as exc:
            self._connected = False
            self._fail_arm(f"LT_UNLOCK transport error: {exc}")
            raise LiveTuningError(self._last_error) from exc

        if st != ltp.Status.OK:
            self._connected = True
            self._fingerprint = p1.build_fingerprint
            self._fail_arm(f"LT_UNLOCK failed with {_status_name(ltp, st)}.")
            raise LiveTuningError(self._last_error, status=_status_or_none(ltp, st))

        self._session_key = key
        self._fingerprint = p1.build_fingerprint
        self._pool_size = p0.pool_size
        self._max_slots = p2.max_slots
        self._scalar_count = p2.scalar_count
        self._cap_flags = p2.cap_flags
        self._connected = True
        self._locked_keep_ram = False
        if initial_active_map_slot is not None:
            self._active_map_slot = initial_active_map_slot

        try:
            self.reconnect_sync()
        except Exception as exc:
            try:
                self._provider.unlock(key, ltp.UNLOCK_MODE_LOCK_KEEP_RAM)
            except Exception:
                pass
            self._fail_arm(f"Slot discovery failed during arm: {exc}")
            raise LiveTuningError(self._last_error) from exc

        self._armed = True
        if not self._ram_diverged:
            self._last_error = ""
        self._session.add_transaction_listener(self._on_transaction)
        self._notify_state_listeners()
        return self.status()

    def _fail_arm(self, reason: str) -> None:
        self._session.remove_transaction_listener(self._on_transaction)
        self._armed = False
        self._locked_keep_ram = False
        self._last_error = reason
        self._notify_state_listeners()

    def reconnect_sync(self) -> LiveTuningStatus:
        """Query ECU redirect table (region 3) plus scalar shadows and rebuild local state."""
        ltp = self._ltp
        raw_slots = self._provider.discover_slots()
        slots: dict[int, _VqSlotAllocation] = {}
        by_rom: dict[int, int] = {}
        for slot, rom_addr, ram_addr, length, flags, gen in raw_slots:
            self._slot_gen_cache[slot] = gen
            if rom_addr == 0:
                continue
            if not (0 <= slot < self._max_slots):
                raise LiveTuningError(f"Discovered out-of-range slot index {slot}")
            if (
                ram_addr >= self._pool_base
                and (ram_addr - self._pool_base) + length <= self._pool_size
            ):
                pool_off = ram_addr - self._pool_base
            elif 0 <= ram_addr and ram_addr + length <= self._pool_size:
                pool_off = ram_addr
            else:
                raise LiveTuningError(
                    f"Discovered slot {slot} RAM address 0x{ram_addr:08X} outside pool "
                    f"[0x{self._pool_base:08X}, +0x{self._pool_size:X})."
                )
            reg = self._region_by_rom_addr.get(rom_addr)
            table_name = reg.table_name if reg is not None else f"0x{rom_addr:05X}"
            alloc = _VqSlotAllocation(
                slot=slot,
                rom_addr=rom_addr,
                pool_off=pool_off,
                length=length,
                flags=flags,
                gen=gen,
                table_name=table_name,
            )
            slots[slot] = alloc
            by_rom[rom_addr] = slot

        self._slots = slots
        self._slot_by_rom_addr = by_rom
        self._cell_states.clear()
        self._synced_scalars.clear()
        if slots:
            self._has_synced_writes = True

        diverged = False
        work = self._session.working
        stock = self._session.stock_bytes

        # 1) Readback-sync every recovered redirect slot into _cell_states.
        for alloc in self.active_slots:
            expected = bytes(work[alloc.rom_addr : alloc.rom_addr + alloc.length])
            stock_slice = bytes(stock[alloc.rom_addr : alloc.rom_addr + alloc.length])
            actual = self._provider.read_bytes(
                ltp.READ_REGION_POOL, alloc.pool_off, alloc.length
            )
            if actual != expected:
                diverged = True
                for i in range(alloc.length):
                    pos = alloc.rom_addr + i
                    if i >= len(actual) or actual[i] != expected[i]:
                        self._cell_states[pos] = LiveSyncState.FAILED
                    elif actual[i] != stock_slice[i]:
                        self._cell_states[pos] = LiveSyncState.SYNCED
            else:
                for i in range(alloc.length):
                    pos = alloc.rom_addr + i
                    if actual[i] != stock_slice[i]:
                        self._cell_states[pos] = LiveSyncState.SYNCED

        # 2) Recover Region 1 (64 B) direct scalar overrides.
        scalar_buf = self._provider.read_bytes(ltp.READ_REGION_SCALARS, 0, 64)
        for spec in self._all_scalar_specs():
            if spec.requires_mscf or spec.rom_addr is None:
                continue
            for sub_off in spec.allowed_sub_offs:
                buf_off = spec.shadow_off + sub_off
                if buf_off + spec.width > len(scalar_buf):
                    continue
                rom_off = spec.rom_addr + sub_off
                if rom_off + spec.width > len(work):
                    continue
                actual = bytes(scalar_buf[buf_off : buf_off + spec.width])
                stock_val = bytes(stock[rom_off : rom_off + spec.width])
                work_val = bytes(work[rom_off : rom_off + spec.width])
                if actual != stock_val:
                    self._synced_scalars[(spec.scalar_id, sub_off)] = (
                        rom_off,
                        spec.width,
                    )
                    self._has_synced_writes = True
                    if actual == work_val:
                        for p in range(rom_off, rom_off + spec.width):
                            self._cell_states[p] = LiveSyncState.SYNCED
                    else:
                        diverged = True
                        for p in range(rom_off, rom_off + spec.width):
                            self._cell_states[p] = LiveSyncState.FAILED

        # 3) Recover Region 2 (44 B) Map Switching limiter shadow overrides when MSCF present.
        if self._cap_flags & ltp.CAP_MSCF_PRESENT:
            ms_buf = self._provider.read_bytes(ltp.READ_REGION_MS_LIMITERS, 0, 44)
            target_slot = (
                self._active_map_slot if self._active_map_slot is not None else 0
            )
            for spec in self._all_scalar_specs():
                if not spec.requires_mscf:
                    continue
                owner = self._ms_limiter_by_key.get((spec.scalar_id, target_slot))
                if owner is None:
                    continue
                base_sub = owner.sub_off if owner.sub_off is not None else 0
                for sub_off in spec.allowed_sub_offs:
                    elem_rel = sub_off - base_sub
                    if elem_rel < 0 or elem_rel + spec.width > owner.byte_length:
                        continue
                    buf_off = spec.shadow_off + sub_off
                    if buf_off + spec.width > len(ms_buf):
                        continue
                    rom_off = owner.rom_addr + elem_rel
                    if rom_off + spec.width > len(work):
                        continue
                    actual = bytes(ms_buf[buf_off : buf_off + spec.width])
                    stock_val = bytes(stock[rom_off : rom_off + spec.width])
                    work_val = bytes(work[rom_off : rom_off + spec.width])
                    if actual != stock_val:
                        self._synced_scalars[(spec.scalar_id, sub_off)] = (
                            rom_off,
                            spec.width,
                        )
                        self._has_synced_writes = True
                        if actual == work_val:
                            for p in range(rom_off, rom_off + spec.width):
                                self._cell_states[p] = LiveSyncState.SYNCED
                        else:
                            diverged = True
                            for p in range(rom_off, rom_off + spec.width):
                                self._cell_states[p] = LiveSyncState.FAILED

        # Preserve FAILED state for any still-diverged rejected offsets.
        if self._has_active_rejected_divergence():
            for pos in self._rejected_offsets:
                self._cell_states[pos] = LiveSyncState.FAILED

        self._transport_ram_diverged = diverged
        self._recompute_ram_diverged()
        if diverged:
            self._last_error = "Reconnected ECU RAM differs from current working ROM."
        self._notify_state_listeners()
        return self.status()

    def disarm(
        self,
        revert: bool = False,
        *,
        lock_keep_ram: bool | None = None,
        session_key: int | None = None,
    ) -> LiveTuningStatus:
        """Detach from ``RomSession`` and either revert RAM or lock while keeping RAM overlays."""
        ltp = self._ltp
        self._session.remove_transaction_listener(self._on_transaction)
        if revert:
            return self.revert_all()

        self._armed = False
        eff_key = session_key if session_key is not None else self._session_key
        should_lock = True if lock_keep_ram is None else bool(lock_keep_ram)
        if should_lock and self._connected and eff_key is not None:
            try:
                st = self._provider.unlock(eff_key, ltp.UNLOCK_MODE_LOCK_KEEP_RAM)
            except Exception as exc:
                self._locked_keep_ram = False
                self._last_error = f"LOCK_KEEP_RAM failed: {exc}"
            else:
                if st == ltp.Status.OK:
                    self._locked_keep_ram = True
                else:
                    self._locked_keep_ram = False
                    self._last_error = (
                        f"LOCK_KEEP_RAM failed with {_status_name(ltp, st)}."
                    )
        else:
            self._locked_keep_ram = False
        self._notify_state_listeners()
        return self.status()

    def revert_all(self) -> LiveTuningStatus:
        """Send ``LT_REVERT_ALL``, clear local overlays/states, and disarm cleanly."""
        ltp = self._ltp
        self._session.remove_transaction_listener(self._on_transaction)
        try:
            st = self._provider.revert_all()
        except Exception as exc:
            self._armed = False
            self._last_error = f"LT_REVERT_ALL transport error: {exc}"
            self._notify_state_listeners()
            raise LiveTuningError(self._last_error) from exc

        if st != ltp.Status.OK:
            self._armed = False
            self._last_error = f"LT_REVERT_ALL failed with {_status_name(ltp, st)}."
            self._notify_state_listeners()
            raise LiveTuningError(self._last_error, status=_status_or_none(ltp, st))

        self._slots.clear()
        self._slot_by_rom_addr.clear()
        self._slot_gen_cache.clear()
        self._cell_states.clear()
        self._rejected_offsets.clear()
        self._synced_scalars.clear()
        self._armed = False
        self._locked_keep_ram = False
        self._transport_ram_diverged = False
        self._ram_diverged = False
        self._has_synced_writes = False
        self._last_error = ""
        self._notify_state_listeners()
        return self.status()

    def _peer_slots(self, slot: int) -> list[int]:
        """Return ``slot`` followed by all mapped mirror/linked peer slots."""
        alloc = self._slots.get(slot)
        if alloc is None:
            return []
        visited: set[int] = {alloc.rom_addr}
        queue_addrs: list[int] = [alloc.rom_addr]
        while queue_addrs:
            addr = queue_addrs.pop()
            reg = self._region_by_rom_addr.get(addr)
            if reg is not None:
                for peer in (*reg.linked_addresses, *reg.mirror_addresses):
                    if peer not in visited:
                        visited.add(peer)
                        queue_addrs.append(peer)
                if reg.table_id is not None:
                    tbl = self._session.definition.table_by_id(reg.table_id)
                    if tbl is not None:
                        for peer in tbl.all_addresses:
                            if peer not in visited:
                                visited.add(peer)
                                queue_addrs.append(peer)
            # Also catch reverse linked/mirror references if asymmetric.
            for other_addr, other_reg in self._region_by_rom_addr.items():
                if other_addr not in visited and (
                    addr in other_reg.linked_addresses
                    or addr in other_reg.mirror_addresses
                ):
                    visited.add(other_addr)
                    queue_addrs.append(other_addr)

        peers = sorted(
            {
                self._slot_by_rom_addr[a]
                for a in visited
                if a in self._slot_by_rom_addr and self._slot_by_rom_addr[a] != slot
            }
        )
        return [slot, *peers]

    def unmap_slot(self, slot: int) -> LiveTuningStatus:
        """Unmap ``slot`` and all mapped mirror/linked peer slots atomically."""
        ltp = self._ltp
        if slot not in self._slots:
            raise LiveTuningError(f"Slot {slot} is not mapped.")
        slots_to_unmap = self._peer_slots(slot)
        for target_slot in slots_to_unmap:
            alloc = self._slots.get(target_slot)
            if alloc is None:
                continue
            st = self._provider.unmap_slot(target_slot)
            if st != ltp.Status.OK:
                self._last_error = (
                    f"LT_UNMAP slot {target_slot} failed with {_status_name(ltp, st)}."
                )
                self._notify_state_listeners()
                raise LiveTuningError(self._last_error, status=_status_or_none(ltp, st))
            self._slots.pop(target_slot, None)
            self._slot_by_rom_addr.pop(alloc.rom_addr, None)
            for pos in range(alloc.rom_addr, alloc.rom_addr + alloc.length):
                self._cell_states.pop(pos, None)
                self._rejected_offsets.discard(pos)
        self._recompute_ram_diverged()
        self._notify_state_listeners()
        return self.status()

    def unmap_item(self, item_id: str) -> LiveTuningStatus:
        """Unmap an allocation by vendor-neutral ``item_id`` (``slot:<N>``)."""
        raw = str(item_id).strip()
        if raw.startswith("slot:"):
            raw = raw[5:]
        try:
            slot = int(raw)
        except ValueError as exc:
            raise LiveTuningError(f"Invalid allocation item_id {item_id!r}.") from exc
        return self.unmap_slot(slot)

    def required_telemetry_semantics(self) -> frozenset[str]:
        """Return semantic telemetry roles needed for live context tracking."""
        return frozenset({"active_map_slot"})

    def on_telemetry_context(self, values: Mapping[str, Any]) -> None:
        """Update active Map Switching slot from vendor-neutral telemetry context."""
        if "active_map_slot" not in values:
            return
        raw = values.get("active_map_slot")
        if raw is None or isinstance(raw, bool):
            self.on_active_map_slot_changed(None)
            return
        try:
            fval = float(raw)
        except (TypeError, ValueError):
            self.on_active_map_slot_changed(None)
            return
        if not math.isfinite(fval):
            self.on_active_map_slot_changed(None)
            return
        slot = int(round(fval))
        self.on_active_map_slot_changed(slot if 0 <= slot <= 4 else None)

    def on_bus_disconnect(self) -> None:
        """Fail-closed handler when the CAN bus disconnects."""
        if not (
            self._armed
            or self._connected
            or self._locked_keep_ram
            or self._slots
            or self._synced_scalars
        ):
            return
        self._session.remove_transaction_listener(self._on_transaction)
        had_live = self._had_live_overlays()
        self._armed = False
        self._locked_keep_ram = False
        self._connected = False
        if had_live:
            self._transport_ram_diverged = True
        self._recompute_ram_diverged()
        for pos, st in list(self._cell_states.items()):
            if st == LiveSyncState.PENDING:
                self._cell_states[pos] = LiveSyncState.FAILED
        self._last_error = "CAN bus disconnected; live tuning disarmed fail-closed."
        self._notify_state_listeners()

    def on_ecu_reset(self) -> None:
        """Fail-closed handler when telemetry signals an ECU reset."""
        ltp = self._ltp
        if not (
            self._armed
            or self._connected
            or self._locked_keep_ram
            or self._slots
            or self._synced_scalars
        ):
            return
        if self._armed or self._connected:
            try:
                h0 = self._provider.hello(0)
            except Exception:
                h0 = None
            if isinstance(h0, ltp.HelloPage0) and (not h0.locked or h0.active_count > 0):
                # ECU still holds an active session or live redirect slots;
                # ignore the transient telemetry discontinuity.
                return

        self._session.remove_transaction_listener(self._on_transaction)
        had_live = self._had_live_overlays()
        self._armed = False
        self._locked_keep_ram = False
        self._slots.clear()
        self._slot_by_rom_addr.clear()
        self._slot_gen_cache.clear()
        self._synced_scalars.clear()
        if had_live:
            self._transport_ram_diverged = True
            for pos, st in list(self._cell_states.items()):
                if st in (LiveSyncState.PENDING, LiveSyncState.SYNCED):
                    self._cell_states[pos] = LiveSyncState.FAILED
        else:
            self._cell_states.clear()
        self._recompute_ram_diverged()
        self._last_error = (
            "ECU reset detected; live RAM overlays were cleared by ECU startup."
        )
        self._notify_state_listeners()

    def on_active_map_slot_changed(self, slot: int | None) -> None:
        """Track active Map Switching slot (0..4 or None) and clear stale limiter SYNCED states."""
        if self._active_map_slot == slot:
            return
        prev = self._active_map_slot
        self._active_map_slot = slot
        changed = False
        for pos in self._ms_limiter_offsets:
            if self._cell_states.get(pos) == LiveSyncState.SYNCED:
                owner = self._find_owner(pos)
                if prev is not None or (owner is not None and owner.map_slot != slot):
                    self._cell_states[pos] = LiveSyncState.IDLE
                    changed = True
        for key in [k for k in self._synced_scalars if self._is_mscf_scalar_id(k[0])]:
            rom_off, _width = self._synced_scalars[key]
            owner = self._find_owner(rom_off)
            if prev is not None or (owner is not None and owner.map_slot != slot):
                del self._synced_scalars[key]
                changed = True
        if changed:
            self._notify_state_listeners()

    def _had_live_overlays(self) -> bool:
        return bool(
            self._has_synced_writes
            or self._slots
            or self._synced_scalars
            or any(st == LiveSyncState.SYNCED for st in self._cell_states.values())
        )
