"""Session lifecycle, reconnect sync, slot unmap, and event mixin for ``VqLiveTuningManager``."""

from __future__ import annotations

import contextlib
import math
import sys
from typing import TYPE_CHECKING, Any

from nulz.sdk import (  # ty: ignore[import-not-found]
    LiveSyncState,
    LiveTuningError,
    LiveTuningStatus,
)

from .live_tuning_types import (
    LiveTuningTransportError,
    _extract_rom_ltcf_fingerprint,
    _status_name,
    _status_or_none,
    _VqSlotAllocation,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from nulz.rom.engine import RomSession, Transaction  # ty: ignore[import-not-found]
    from nulz.sdk import LiveTuningRomMeta  # ty: ignore[import-not-found]

    from tools.logs.live_tuning_protocol import HelloPage0, HelloPage1, HelloPage2

    from .live_tuning_types import (
        LiveTuningTransportProvider,
        VqDirectScalarMeta,
        _LtpModule,
        _OwnedRegion,
    )

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(
        f"{__package__}.protocols" if (__package__ is not None and __package__) else "protocols"
    ),
)


class _VqLiveTuningLifecycleMixin:
    """Arm/disarm, reconnect recovery, revert, slot unmapping, and lifecycle/context callbacks."""

    if TYPE_CHECKING:
        _ltp: _LtpModule
        _session: RomSession
        _provider: LiveTuningTransportProvider
        _rom_meta: LiveTuningRomMeta | None
        _expected_fingerprint: int | None
        _pool_base: int
        _pool_size: int
        _max_slots: int
        _scalar_count: int
        _cap_flags: int
        _armed: bool
        _locked_keep_ram: bool
        _connected: bool
        _ram_diverged: bool
        _transport_ram_diverged: bool
        _has_synced_writes: bool
        _last_error: str
        _fingerprint: int | None
        _session_key: int | None
        _active_map_slot: int | None
        _slots: dict[int, _VqSlotAllocation]
        _slot_by_rom_addr: dict[int, int]
        _slot_gen_cache: dict[int, int]
        _cell_states: dict[int, LiveSyncState]
        _rejected_offsets: set[int]
        _synced_scalars: dict[tuple[int, int], tuple[int, int]]
        _region_by_rom_addr: dict[int, _OwnedRegion]
        _ms_limiter_offsets: frozenset[int]
        _ms_limiter_by_key: dict[tuple[int, int], _OwnedRegion]

        @property
        def active_slots(self) -> tuple[_VqSlotAllocation, ...]: ...
        def status(self) -> LiveTuningStatus: ...
        def _notify_state_listeners(self) -> None: ...
        def _on_transaction(self, tx: Transaction, kind: str) -> None: ...
        def _find_owner(self, offset: int) -> _OwnedRegion | None: ...
        def _all_scalar_specs(self) -> tuple[VqDirectScalarMeta, ...]: ...
        def _is_mscf_scalar_id(self, scalar_id: int) -> bool: ...
        def _config_addr(self) -> int: ...
        def _has_active_rejected_divergence(self) -> bool: ...
        def _recompute_ram_diverged(self) -> None: ...

    def _fetch_and_validate_hello(
        self,
        rom_meta: LiveTuningRomMeta,
        expected_fingerprint: int | None,
    ) -> tuple[HelloPage0, HelloPage1, HelloPage2]:
        ltp = self._ltp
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

        self._validate_hello_capabilities(rom_meta, p0, p1, p2, expected_fingerprint)
        return p0, p1, p2

    def _validate_hello_capabilities(
        self,
        rom_meta: LiveTuningRomMeta,
        p0: HelloPage0,
        p1: HelloPage1,
        p2: HelloPage2,
        expected_fingerprint: int | None,
    ) -> None:
        ltp = self._ltp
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
                f"Invalid ECU pool_size {p0.pool_size} "
                f"(ROM definition allows up to {rom_pool_size})."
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
            expected_fingerprint if expected_fingerprint is not None else self._expected_fingerprint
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

        p0, p1, p2 = self._fetch_and_validate_hello(rom_meta, expected_fingerprint)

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
            with contextlib.suppress(Exception):
                self._provider.unlock(key, ltp.UNLOCK_MODE_LOCK_KEEP_RAM)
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

    def _build_recovered_slots(
        self,
        raw_slots: list[tuple[int, int, int, int, int, int]],
    ) -> tuple[dict[int, _VqSlotAllocation], dict[int, int]]:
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
            elif ram_addr >= 0 and ram_addr + length <= self._pool_size:
                pool_off = ram_addr
            else:
                raise LiveTuningError(
                    f"Discovered slot {slot} RAM address 0x{ram_addr:08X} outside pool "
                    f"[0x{self._pool_base:08X}, +0x{self._pool_size:X})."
                )
            reg = self._region_by_rom_addr.get(rom_addr)
            table_name = reg.table_name if reg is not None else f"0x{rom_addr:05X}"
            slots[slot] = _VqSlotAllocation(
                slot=slot,
                rom_addr=rom_addr,
                pool_off=pool_off,
                length=length,
                flags=flags,
                gen=gen,
                table_name=table_name,
            )
            by_rom[rom_addr] = slot
        return slots, by_rom

    def _sync_recovered_slot_readback(self) -> bool:
        ltp = self._ltp
        work = self._session.working
        stock = self._session.stock_bytes
        diverged = False
        for alloc in self.active_slots:
            expected = bytes(work[alloc.rom_addr : alloc.rom_addr + alloc.length])
            stock_slice = bytes(stock[alloc.rom_addr : alloc.rom_addr + alloc.length])
            actual = self._provider.read_bytes(ltp.READ_REGION_POOL, alloc.pool_off, alloc.length)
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
                    if actual[i] != stock_slice[i]:
                        self._cell_states[alloc.rom_addr + i] = LiveSyncState.SYNCED
        return diverged

    def _record_recovered_scalar(
        self,
        scalar_id: int,
        sub_off: int,
        *,
        rom_off: int,
        width: int,
        actual: bytes,
    ) -> bool:
        work = self._session.working
        stock = self._session.stock_bytes
        stock_val = bytes(stock[rom_off : rom_off + width])
        if actual == stock_val:
            return False
        self._synced_scalars[(scalar_id, sub_off)] = (rom_off, width)
        self._has_synced_writes = True
        work_val = bytes(work[rom_off : rom_off + width])
        state = LiveSyncState.SYNCED if actual == work_val else LiveSyncState.FAILED
        for p in range(rom_off, rom_off + width):
            self._cell_states[p] = state
        return actual != work_val

    def _recover_direct_scalars(self) -> bool:
        ltp = self._ltp
        work = self._session.working
        scalar_buf = self._provider.read_bytes(ltp.READ_REGION_SCALARS, 0, 64)
        diverged = False
        for spec in self._all_scalar_specs():
            if spec.requires_mscf or spec.rom_addr is None:
                continue
            for sub_off in spec.allowed_sub_offs:
                buf_off = spec.shadow_off + sub_off
                rom_off = spec.rom_addr + sub_off
                if buf_off + spec.width > len(scalar_buf) or rom_off + spec.width > len(work):
                    continue
                actual = bytes(scalar_buf[buf_off : buf_off + spec.width])
                if self._record_recovered_scalar(
                    spec.scalar_id, sub_off, rom_off=rom_off, width=spec.width, actual=actual
                ):
                    diverged = True
        return diverged

    def _recover_ms_limiters(self) -> bool:
        ltp = self._ltp
        if not (self._cap_flags & ltp.CAP_MSCF_PRESENT):
            return False
        work = self._session.working
        ms_buf = self._provider.read_bytes(ltp.READ_REGION_MS_LIMITERS, 0, 44)
        target_slot = self._active_map_slot if self._active_map_slot is not None else 0
        diverged = False
        for spec in self._all_scalar_specs():
            if not spec.requires_mscf:
                continue
            owner = self._ms_limiter_by_key.get((spec.scalar_id, target_slot))
            if owner is None:
                continue
            base_sub = owner.sub_off if owner.sub_off is not None else 0
            for sub_off in spec.allowed_sub_offs:
                elem_rel = sub_off - base_sub
                buf_off = spec.shadow_off + sub_off
                rom_off = owner.rom_addr + elem_rel
                if (
                    elem_rel < 0
                    or elem_rel + spec.width > owner.byte_length
                    or buf_off + spec.width > len(ms_buf)
                    or rom_off + spec.width > len(work)
                ):
                    continue
                actual = bytes(ms_buf[buf_off : buf_off + spec.width])
                if self._record_recovered_scalar(
                    spec.scalar_id, sub_off, rom_off=rom_off, width=spec.width, actual=actual
                ):
                    diverged = True
        return diverged

    def reconnect_sync(self) -> LiveTuningStatus:
        """Query ECU redirect table (region 3) plus scalar shadows and rebuild local state."""
        raw_slots = self._provider.discover_slots()
        slots, by_rom = self._build_recovered_slots(raw_slots)
        self._slots = slots
        self._slot_by_rom_addr = by_rom
        self._cell_states.clear()
        self._synced_scalars.clear()
        if slots:
            self._has_synced_writes = True

        diverged = self._sync_recovered_slot_readback()
        diverged = self._recover_direct_scalars() or diverged
        diverged = self._recover_ms_limiters() or diverged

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
        revert: bool = False,  # noqa: FBT001, FBT002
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
            except (
                LiveTuningError,
                LiveTuningTransportError,
                OSError,
                RuntimeError,
                TimeoutError,
            ) as exc:
                self._locked_keep_ram = False
                self._last_error = f"LOCK_KEEP_RAM failed: {exc}"
            else:
                if st == ltp.Status.OK:
                    self._locked_keep_ram = True
                else:
                    self._locked_keep_ram = False
                    self._last_error = f"LOCK_KEEP_RAM failed with {_status_name(ltp, st)}."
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

    def _direct_peer_addresses(self, addr: int) -> set[int]:
        peers: set[int] = set()
        reg = self._region_by_rom_addr.get(addr)
        if reg is not None:
            peers.update(reg.linked_addresses)
            peers.update(reg.mirror_addresses)
            if reg.table_id is not None:
                tbl = self._session.definition.table_by_id(reg.table_id)
                if tbl is not None:
                    peers.update(tbl.all_addresses)
        for other_addr, other_reg in self._region_by_rom_addr.items():
            if addr in other_reg.linked_addresses or addr in other_reg.mirror_addresses:
                peers.add(other_addr)
        return peers

    def _peer_slots(self, slot: int) -> list[int]:
        """Return ``slot`` followed by all mapped mirror/linked peer slots."""
        alloc = self._slots.get(slot)
        if alloc is None:
            return []
        visited: set[int] = {alloc.rom_addr}
        queue_addrs: list[int] = [alloc.rom_addr]
        while queue_addrs:
            addr = queue_addrs.pop()
            for peer in self._direct_peer_addresses(addr):
                if peer not in visited:
                    visited.add(peer)
                    queue_addrs.append(peer)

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
        raw = raw.removeprefix("slot:")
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
        slot = round(fval)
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
            except (
                LiveTuningError,
                LiveTuningTransportError,
                OSError,
                RuntimeError,
                TimeoutError,
            ):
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
        self._last_error = "ECU reset detected; live RAM overlays were cleared by ECU startup."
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
