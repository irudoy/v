"""Toolkit-free Live Tuning (Dynamic RamTune) session manager.

Synchronizes transactional ``RomSession`` edits onto an ECU running the
``vq_ramtune_v1`` protocol through a transport-agnostic
``LiveTuningTransportProvider`` without importing Qt or ``patches/``.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from enum import Enum
import struct
from typing import Callable, Protocol, runtime_checkable

from tools.can_dashboard.rom.defs import (
    LiveTuningDirectScalarMeta,
    LiveTuningRomMeta,
    LiveTuningTableMeta,
    TableDef,
)
from tools.can_dashboard.rom.engine import RomSession, Transaction
from tools.logs.live_tuning_protocol import (
    CAP_MSCF_PRESENT,
    MAP_FLAG_AXIS_U8_MONO,
    MAP_FLAG_AXIS_U16_MONO,
    MAP_FLAG_COPY_FLASH,
    MAX_SLOT_LENGTH,
    MAX_SLOTS,
    PROTOCOL_VERSION,
    READ_REGION_MS_LIMITERS,
    READ_REGION_POOL,
    READ_REGION_SCALARS,
    STAGING_SIZE,
    Status,
    UNLOCK_MODE_LOCK_KEEP_RAM,
    UNLOCK_MODE_UNLOCK,
    HelloPage0,
    HelloPage1,
    HelloPage2,
)

DEFAULT_POOL_BASE = 0xFFFF6400
LTCF_CONFIG_ADDR = 0x000DBF00
LTCF_MAGIC = b"LTCF"
LTCF_INTEGRITY = b"LT01"

_POOL_CAPABILITIES = frozenset(
    {"2d_finisher", "explicit_1d", "explicit_axis", "hooked_implicit_1d"}
)
_SCALAR_CAPABILITIES = frozenset({"direct_scalar", "ms_limiter_shadow"})

# Fallback direct-scalar layout for synthetic ROM definitions that omit
# ``live_tuning.direct_scalars``; matches the vq_ramtune_v1 wire specification.
_FALLBACK_SCALAR_SPECS: dict[int, LiveTuningDirectScalarMeta] = {
    0: LiveTuningDirectScalarMeta(0, "maf_fuel_k_value", 0x00009284, 0x00, 2, 2, (0,), True, False),
    1: LiveTuningDirectScalarMeta(1, "maf_scaling_factor", 0x00008A27, 0x02, 1, 1, (0,), True, False),
    2: LiveTuningDirectScalarMeta(2, "base_fuel_schedule_reference", 0x00009534, 0x04, 2, 2, (0,), True, False),
    3: LiveTuningDirectScalarMeta(3, "injector_latency_14v", 0x00008C9E, 0x06, 1, 1, (0,), False, False),
    4: LiveTuningDirectScalarMeta(4, "injector_latency_voltage_slope", 0x000084F6, 0x07, 1, 1, (0,), False, False),
    5: LiveTuningDirectScalarMeta(5, "injector_min_pulse_precursor", 0x000094E8, 0x08, 2, 2, (0,), False, False),
    6: LiveTuningDirectScalarMeta(6, "injector_min_pulse_affine_floor", 0x000091DA, 0x0A, 2, 8, (0, 2, 4, 6), False, False),
    7: LiveTuningDirectScalarMeta(7, "rev_limit_fuel_cut", None, 0x00, 2, 8, (0, 2, 4, 6), False, True),
    8: LiveTuningDirectScalarMeta(8, "rev_limit_throttle_cut", None, 0x10, 2, 2, (8,), False, True),
}


class LiveSyncState(str, Enum):
    """Per-offset live RAM synchronization state."""

    IDLE = "idle"
    PENDING = "pending"
    SYNCED = "synced"
    FAILED = "failed"


class LiveTuningError(RuntimeError):
    """Raised when a live-tuning control operation fails or violates a safety gate."""

    def __init__(self, message: str, *, status: Status | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class LiveSlotAllocation:
    """One active ROM-to-RAM redirect slot tracked in the ECU pool."""

    slot: int
    rom_addr: int
    pool_off: int
    length: int
    flags: int
    gen: int
    table_name: str


@dataclass(frozen=True)
class LiveTuningStatus:
    """Immutable snapshot of the Live Tuning manager state for UI and diagnostics."""

    armed: bool = False
    locked_keep_ram: bool = False
    connected: bool = False
    ram_diverged: bool = False
    active_slots: tuple[LiveSlotAllocation, ...] = ()
    pool_used: int = 0
    pool_size: int = 0
    last_error: str = ""
    fingerprint_hex: str = ""

    @property
    def active_slot_count(self) -> int:
        return len(self.active_slots)


LiveTuningStateListener = Callable[[LiveTuningStatus], None]


@runtime_checkable
class LiveTuningTransportProvider(Protocol):
    """Protocol implemented by CAN or simulated ``vq_ramtune_v1`` providers."""

    def hello(self, page: int) -> HelloPage0 | HelloPage1 | HelloPage2:
        ...

    def unlock(self, key: int, mode: int = UNLOCK_MODE_UNLOCK) -> int:
        ...

    def revert_all(self) -> int:
        ...

    def map_slot(
        self,
        slot: int,
        rom_addr: int,
        pool_off: int,
        length: int,
        flags: int,
        initial_bytes: bytes | None = None,
    ) -> int:
        ...

    def unmap_slot(self, slot: int) -> int:
        ...

    def write_small(self, pool_off: int, data: bytes, seq: int) -> int:
        ...

    def write_staging(self, slot: int, pool_off: int, data: bytes) -> int:
        ...

    def write_ping_pong(self, slot: int, new_pool_off: int, data: bytes) -> int:
        ...

    def scalar_set(
        self,
        scalar_id: int,
        sub_off: int,
        data: bytes,
        seq: int,
    ) -> int:
        ...

    def scalar_revert(self, scalar_id: int) -> int:
        ...

    def read_bytes(self, region: int, offset: int, length: int) -> bytes:
        ...

    def discover_slots(self) -> list[tuple[int, int, int, int, int, int]]:
        ...

    def default_session_key_for_fingerprint(self, fingerprint: int) -> int:
        ...


@dataclass(frozen=True)
class _OwnedRegion:
    rom_addr: int
    byte_length: int
    table_id: str | None
    table_name: str
    capability: str
    scalar_id: int | None = None
    sub_off: int | None = None
    linked_addresses: tuple[int, ...] = ()
    mirror_addresses: tuple[int, ...] = ()
    axis_mono: str | None = None
    map_slot: int | None = None
    element_width: int = 1


def _status_name(code: int) -> str:
    try:
        return Status(code).name
    except ValueError:
        return f"STATUS_{code}"


def _is_axis_monotonic(data: bytes | bytearray, axis_mono: str | None) -> bool:
    if axis_mono == "u8":
        if len(data) < 2:
            return False
        return all(data[i] <= data[i + 1] for i in range(len(data) - 1))
    if axis_mono == "u16":
        if len(data) < 4 or (len(data) & 1) != 0:
            return False
        values = struct.unpack(f">{len(data) // 2}H", data)
        return all(values[i] <= values[i + 1] for i in range(len(values) - 1))
    return False


def _coalesce_runs(rel_offsets: list[int]) -> list[tuple[int, int]]:
    """Coalesce sorted relative byte offsets into half-open ``(start, end)`` runs."""
    if not rel_offsets:
        return []
    ordered = sorted(set(rel_offsets))
    runs: list[tuple[int, int]] = []
    start = ordered[0]
    prev = start
    for pos in ordered[1:]:
        if pos == prev + 1:
            prev = pos
        else:
            runs.append((start, prev + 1))
            start = pos
            prev = pos
    runs.append((start, prev + 1))
    return runs


def _extract_rom_ltcf_fingerprint(image: bytes | bytearray) -> int | None:
    """Return the 32-bit ``LTCF v1`` build fingerprint embedded in ``image``, if present."""
    if len(image) < LTCF_CONFIG_ADDR + 0x18:
        return None
    if image[LTCF_CONFIG_ADDR : LTCF_CONFIG_ADDR + 4] != LTCF_MAGIC:
        return None
    if image[LTCF_CONFIG_ADDR + 0x14 : LTCF_CONFIG_ADDR + 0x18] != LTCF_INTEGRITY:
        return None
    (fingerprint,) = struct.unpack_from(">I", image, LTCF_CONFIG_ADDR + 0x0C)
    return fingerprint if fingerprint != 0 else None


class LiveTuningManager:
    """Fail-closed coordinator binding ``RomSession`` edits to live ECU RAM."""

    def __init__(
        self,
        session: RomSession,
        provider: LiveTuningTransportProvider,
        *,
        expected_fingerprint: int | None = None,
        pool_base: int | None = None,
        initial_active_map_slot: int | None = None,
    ) -> None:
        self._session = session
        self._provider = provider
        self._expected_fingerprint = expected_fingerprint

        rom_meta = session.definition.live_tuning
        self._rom_meta: LiveTuningRomMeta | None = rom_meta
        self._pool_base: int = (
            pool_base
            if pool_base is not None
            else (rom_meta.pool_base if rom_meta is not None else DEFAULT_POOL_BASE)
        )
        self._pool_size: int = rom_meta.pool_size if rom_meta is not None else 0
        self._max_slots: int = rom_meta.max_slots if rom_meta is not None else MAX_SLOTS
        self._max_slot_length: int = (
            rom_meta.max_slot_length if rom_meta is not None else MAX_SLOT_LENGTH
        )
        self._staging_size: int = (
            rom_meta.staging_size if rom_meta is not None else STAGING_SIZE
        )
        self._scalar_count: int = 0
        self._cap_flags: int = 0

        self._armed: bool = False
        self._locked_keep_ram: bool = False
        self._connected: bool = False
        self._ram_diverged: bool = False
        self._transport_ram_diverged: bool = False
        self._has_synced_writes: bool = False
        self._last_error: str = ""
        self._fingerprint: int | None = None
        self._session_key: int | None = None
        self._active_map_slot: int | None = initial_active_map_slot
        self._seq8: int = 0
        self._seq7: int = 0

        self._slots: dict[int, LiveSlotAllocation] = {}
        self._slot_by_rom_addr: dict[int, int] = {}
        self._slot_gen_cache: dict[int, int] = {}
        self._cell_states: dict[int, LiveSyncState] = {}
        self._rejected_offsets: set[int] = set()
        # Map (scalar_id, wire_sub_off) -> (rom_offset, width) for readback verification.
        self._synced_scalars: dict[tuple[int, int], tuple[int, int]] = {}
        self._state_listeners: list[LiveTuningStateListener] = []

        self._region_by_rom_addr: dict[int, _OwnedRegion] = {}
        self._sorted_regions: list[_OwnedRegion] = []
        self._sorted_starts: list[int] = []
        self._ms_limiter_offsets: frozenset[int] = frozenset()
        self._ms_limiter_by_key: dict[tuple[int, int], _OwnedRegion] = {}
        self._build_ownership_index()

    # ------------------------------------------------------------------
    # Public properties and status
    # ------------------------------------------------------------------

    @property
    def session(self) -> RomSession:
        return self._session

    @property
    def provider(self) -> LiveTuningTransportProvider:
        return self._provider

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def locked_keep_ram(self) -> bool:
        return self._locked_keep_ram

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def ram_diverged(self) -> bool:
        return self._ram_diverged

    @property
    def pool_size(self) -> int:
        return self._pool_size

    @property
    def max_slots(self) -> int:
        return self._max_slots

    @property
    def active_map_slot(self) -> int | None:
        return self._active_map_slot

    @property
    def pool_used(self) -> int:
        return sum(alloc.length for alloc in self._slots.values())

    @property
    def active_slots(self) -> tuple[LiveSlotAllocation, ...]:
        return tuple(self._slots[idx] for idx in sorted(self._slots))

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def fingerprint_hex(self) -> str:
        if self._fingerprint is None:
            return ""
        return f"0x{self._fingerprint:08X}"

    def status(self) -> LiveTuningStatus:
        """Return an immutable snapshot of the current live-tuning state."""
        return LiveTuningStatus(
            armed=self._armed,
            locked_keep_ram=self._locked_keep_ram,
            connected=self._connected,
            ram_diverged=self._ram_diverged,
            active_slots=self.active_slots,
            pool_used=self.pool_used,
            pool_size=self._pool_size,
            last_error=self._last_error,
            fingerprint_hex=self.fingerprint_hex,
        )

    def add_state_listener(self, listener: LiveTuningStateListener) -> None:
        if listener not in self._state_listeners:
            self._state_listeners.append(listener)

    def remove_state_listener(self, listener: LiveTuningStateListener) -> None:
        try:
            self._state_listeners.remove(listener)
        except ValueError:
            pass

    def _notify_state_listeners(self) -> None:
        snap = self.status()
        for listener in tuple(self._state_listeners):
            listener(snap)

    def cell_state(self, addr: int) -> LiveSyncState:
        """Return the live RAM sync state for ROM byte offset ``addr``."""
        return self._cell_states.get(addr, LiveSyncState.IDLE)

    def table_state(self, table_id: str) -> LiveSyncState:
        """Aggregate sync state across every byte of ``table_id`` and its ROM axes."""
        tbl = self._session.table(table_id)
        spans: list[tuple[int, int]] = [
            (base, tbl.byte_length) for base in tbl.all_addresses
        ]
        for ax in (tbl.x_axis, tbl.y_axis):
            if ax is not None and ax.kind == "rom" and ax.byte_length > 0:
                for ax_base in ax.all_addresses:
                    spans.append((ax_base, ax.byte_length))
        has_pending = False
        has_synced = False
        for base, length in spans:
            for pos in range(base, base + length):
                st = self._cell_states.get(pos, LiveSyncState.IDLE)
                if st == LiveSyncState.FAILED:
                    return LiveSyncState.FAILED
                if st == LiveSyncState.PENDING:
                    has_pending = True
                elif st == LiveSyncState.SYNCED:
                    has_synced = True
        if has_pending:
            return LiveSyncState.PENDING
        if has_synced:
            return LiveSyncState.SYNCED
        return LiveSyncState.IDLE

    def is_table_mapped(self, table_id: str) -> bool:
        """Return True only when every address of ``table_id`` has an active redirect slot."""
        tbl = self._session.table(table_id)
        return all(addr in self._slot_by_rom_addr for addr in tbl.all_addresses)

    # ------------------------------------------------------------------
    # Ownership index
    # ------------------------------------------------------------------

    def _build_ownership_index(self) -> None:
        by_addr: dict[int, _OwnedRegion] = {}
        ms_offsets: set[int] = set()
        ms_by_key: dict[tuple[int, int], _OwnedRegion] = {}

        def _register(reg: _OwnedRegion, *, prefer: bool = False) -> None:
            existing = by_addr.get(reg.rom_addr)
            if existing is None or prefer:
                by_addr[reg.rom_addr] = reg
            elif existing.capability == "flash_only" and reg.capability != "flash_only":
                by_addr[reg.rom_addr] = reg

        for tbl in self._session.definition.tables:
            meta: LiveTuningTableMeta = tbl.live_tuning or LiveTuningTableMeta()
            prefer = tbl.bit_mask is None
            tbl_addrs = tbl.all_addresses
            for base_addr in tbl_addrs:
                mirrors = tuple(a for a in tbl_addrs if a != base_addr)
                reg = _OwnedRegion(
                    rom_addr=base_addr,
                    byte_length=tbl.byte_length,
                    table_id=tbl.id,
                    table_name=tbl.name,
                    capability=meta.capability,
                    scalar_id=meta.scalar_id,
                    sub_off=meta.sub_off,
                    linked_addresses=meta.linked_addresses,
                    mirror_addresses=mirrors,
                    axis_mono=meta.axis_mono,
                    map_slot=meta.map_slot,
                    element_width=tbl.element_width,
                )
                _register(reg, prefer=prefer)
                if meta.capability == "ms_limiter_shadow" and meta.scalar_id in (7, 8):
                    ms_offsets.update(range(base_addr, base_addr + tbl.byte_length))
                    if meta.map_slot is not None and (
                        (meta.scalar_id, meta.map_slot) not in ms_by_key or prefer
                    ):
                        ms_by_key[(meta.scalar_id, meta.map_slot)] = reg

            for ax in (tbl.x_axis, tbl.y_axis):
                if ax is None or ax.kind != "rom" or ax.address is None or ax.byte_length <= 0:
                    continue
                ax_meta = ax.live_tuning or LiveTuningTableMeta()
                ax_addrs = ax.all_addresses
                for ax_addr in ax_addrs:
                    ax_mirrors = tuple(a for a in ax_addrs if a != ax_addr)
                    ax_reg = _OwnedRegion(
                        rom_addr=ax_addr,
                        byte_length=ax.byte_length,
                        table_id=None,
                        table_name=ax.name,
                        capability=ax_meta.capability,
                        scalar_id=ax_meta.scalar_id,
                        sub_off=ax_meta.sub_off,
                        linked_addresses=ax_meta.linked_addresses,
                        mirror_addresses=ax_mirrors,
                        axis_mono=ax_meta.axis_mono,
                        map_slot=ax_meta.map_slot,
                        element_width=ax.element_width or 1,
                    )
                    _register(ax_reg, prefer=False)

        self._region_by_rom_addr = by_addr
        self._sorted_regions = sorted(by_addr.values(), key=lambda r: r.rom_addr)
        self._sorted_starts = [r.rom_addr for r in self._sorted_regions]
        self._ms_limiter_offsets = frozenset(ms_offsets)
        self._ms_limiter_by_key = ms_by_key

    def _find_owner(self, offset: int) -> _OwnedRegion | None:
        idx = bisect_right(self._sorted_starts, offset) - 1
        while idx >= 0:
            reg = self._sorted_regions[idx]
            if reg.rom_addr <= offset < reg.rom_addr + reg.byte_length:
                return reg
            if offset - reg.rom_addr > self._max_slot_length:
                break
            idx -= 1
        return None

    def _scalar_spec(self, scalar_id: int) -> LiveTuningDirectScalarMeta | None:
        if self._rom_meta is not None:
            found = self._rom_meta.scalar_by_id(scalar_id)
            if found is not None:
                return found
        return _FALLBACK_SCALAR_SPECS.get(scalar_id)

    def _all_scalar_specs(self) -> tuple[LiveTuningDirectScalarMeta, ...]:
        if self._rom_meta is not None and self._rom_meta.direct_scalars:
            return self._rom_meta.direct_scalars
        return tuple(_FALLBACK_SCALAR_SPECS.values())

    def _has_active_rejected_divergence(self) -> bool:
        work = self._session.working
        stock = self._session.stock_bytes
        stale = [pos for pos in self._rejected_offsets if work[pos] == stock[pos]]
        for pos in stale:
            self._rejected_offsets.discard(pos)
        return bool(self._rejected_offsets)

    def _recompute_ram_diverged(self) -> None:
        self._ram_diverged = (
            self._transport_ram_diverged
            or self._has_active_rejected_divergence()
            or any(st == LiveSyncState.FAILED for st in self._cell_states.values())
        )

    def _next_seq8(self) -> int:
        val = self._seq8
        self._seq8 = (self._seq8 + 1) & 0xFF
        return val

    def _next_seq7(self) -> int:
        val = self._seq7
        self._seq7 = (self._seq7 + 1) & 0x7F
        return val

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------

    def arm(
        self,
        session_key: int | None = None,
        *,
        expected_fingerprint: int | None = None,
        initial_active_map_slot: int | None = None,
    ) -> LiveTuningStatus:
        """Handshake with ECU, verify fingerprint, unlock, recover slots, and subscribe."""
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

        if not isinstance(p0, HelloPage0):
            self._fail_arm(f"LT_HELLO page 0 returned unexpected type {type(p0).__name__}")
            raise LiveTuningError(self._last_error)
        if not isinstance(p1, HelloPage1):
            self._fail_arm(f"LT_HELLO page 1 returned unexpected type {type(p1).__name__}")
            raise LiveTuningError(self._last_error)
        if not isinstance(p2, HelloPage2):
            self._fail_arm(f"LT_HELLO page 2 returned unexpected type {type(p2).__name__}")
            raise LiveTuningError(self._last_error)

        if p0.protocol_version != PROTOCOL_VERSION:
            self._fail_arm(
                f"Unsupported ECU live-tuning protocol version {p0.protocol_version} "
                f"(expected {PROTOCOL_VERSION})."
            )
            raise LiveTuningError(self._last_error)
        if p0.pool_size < 4 or (p0.pool_size & 3) != 0 or p0.pool_size > rom_meta.pool_size:
            self._fail_arm(
                f"Invalid ECU pool_size {p0.pool_size} (ROM definition allows up to {rom_meta.pool_size})."
            )
            raise LiveTuningError(self._last_error)
        if not (1 <= p2.max_slots <= min(MAX_SLOTS, rom_meta.max_slots)):
            self._fail_arm(
                f"Invalid ECU max_slots {p2.max_slots} (ROM definition allows 1..{rom_meta.max_slots})."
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
            req_fp = _extract_rom_ltcf_fingerprint(self._session.stock_bytes)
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
            st = self._provider.unlock(key, UNLOCK_MODE_UNLOCK)
        except Exception as exc:
            self._connected = False
            self._fail_arm(f"LT_UNLOCK transport error: {exc}")
            raise LiveTuningError(self._last_error) from exc

        if st != Status.OK:
            self._connected = True
            self._fingerprint = p1.build_fingerprint
            self._fail_arm(f"LT_UNLOCK failed with {_status_name(st)}.")
            raise LiveTuningError(
                self._last_error,
                status=Status(st) if st in Status._value2member_map_ else None,
            )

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
                self._provider.unlock(key, UNLOCK_MODE_LOCK_KEEP_RAM)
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

    def reconnect_sync(self) -> tuple[LiveSlotAllocation, ...]:
        """Query ECU redirect table (region 3) plus scalar shadows and rebuild local state."""
        raw_slots = self._provider.discover_slots()
        slots: dict[int, LiveSlotAllocation] = {}
        by_rom: dict[int, int] = {}
        for slot, rom_addr, ram_addr, length, flags, gen in raw_slots:
            self._slot_gen_cache[slot] = gen
            if rom_addr == 0:
                continue
            if not (0 <= slot < self._max_slots):
                raise LiveTuningError(f"Discovered out-of-range slot index {slot}")
            if ram_addr >= self._pool_base and (ram_addr - self._pool_base) + length <= self._pool_size:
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
            alloc = LiveSlotAllocation(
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
                READ_REGION_POOL, alloc.pool_off, alloc.length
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
        scalar_buf = self._provider.read_bytes(READ_REGION_SCALARS, 0, 64)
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
                    self._synced_scalars[(spec.scalar_id, sub_off)] = (rom_off, spec.width)
                    self._has_synced_writes = True
                    if actual == work_val:
                        for p in range(rom_off, rom_off + spec.width):
                            self._cell_states[p] = LiveSyncState.SYNCED
                    else:
                        diverged = True
                        for p in range(rom_off, rom_off + spec.width):
                            self._cell_states[p] = LiveSyncState.FAILED

        # 3) Recover Region 2 (44 B) Map Switching limiter shadow overrides when MSCF present.
        if self._cap_flags & CAP_MSCF_PRESENT:
            ms_buf = self._provider.read_bytes(READ_REGION_MS_LIMITERS, 0, 44)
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
        return self.active_slots

    def disarm(self, revert: bool = False) -> LiveTuningStatus:
        """Detach from ``RomSession`` and either revert RAM or lock while keeping RAM overlays."""
        self._session.remove_transaction_listener(self._on_transaction)
        if revert:
            return self.revert_all()

        self._armed = False
        if self._connected and self._session_key is not None:
            try:
                st = self._provider.unlock(self._session_key, UNLOCK_MODE_LOCK_KEEP_RAM)
            except Exception as exc:
                self._locked_keep_ram = False
                self._last_error = f"LOCK_KEEP_RAM failed: {exc}"
            else:
                if st == Status.OK:
                    self._locked_keep_ram = True
                else:
                    self._locked_keep_ram = False
                    self._last_error = f"LOCK_KEEP_RAM failed with {_status_name(st)}."
        else:
            self._locked_keep_ram = False
        self._notify_state_listeners()
        return self.status()

    def revert_all(self) -> LiveTuningStatus:
        """Send ``LT_REVERT_ALL``, clear local overlays/states, and disarm cleanly."""
        self._session.remove_transaction_listener(self._on_transaction)
        try:
            st = self._provider.revert_all()
        except Exception as exc:
            self._armed = False
            self._last_error = f"LT_REVERT_ALL transport error: {exc}"
            self._notify_state_listeners()
            raise LiveTuningError(self._last_error) from exc

        if st != Status.OK:
            self._armed = False
            self._last_error = f"LT_REVERT_ALL failed with {_status_name(st)}."
            self._notify_state_listeners()
            raise LiveTuningError(
                self._last_error,
                status=Status(st) if st in Status._value2member_map_ else None,
            )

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
        if slot not in self._slots:
            raise LiveTuningError(f"Slot {slot} is not mapped.")
        slots_to_unmap = self._peer_slots(slot)
        for target_slot in slots_to_unmap:
            alloc = self._slots.get(target_slot)
            if alloc is None:
                continue
            st = self._provider.unmap_slot(target_slot)
            if st != Status.OK:
                self._last_error = (
                    f"LT_UNMAP slot {target_slot} failed with {_status_name(st)}."
                )
                self._notify_state_listeners()
                raise LiveTuningError(
                    self._last_error,
                    status=Status(st) if st in Status._value2member_map_ else None,
                )
            self._slots.pop(target_slot, None)
            self._slot_by_rom_addr.pop(alloc.rom_addr, None)
            for pos in range(alloc.rom_addr, alloc.rom_addr + alloc.length):
                self._cell_states.pop(pos, None)
                self._rejected_offsets.discard(pos)
        self._recompute_ram_diverged()
        self._notify_state_listeners()
        return self.status()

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
            if isinstance(h0, HelloPage0) and (not h0.locked or h0.active_count > 0):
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
        for key in [k for k in self._synced_scalars if k[0] in (7, 8)]:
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

    # ------------------------------------------------------------------
    # Readback verification
    # ------------------------------------------------------------------

    def readback_verify_all(self) -> bool:
        """Verify every mapped pool slot and synced scalar against ``session.working``."""
        all_ok = True
        errors: list[str] = []

        for alloc in self.active_slots:
            expected = bytes(
                self._session.working[alloc.rom_addr : alloc.rom_addr + alloc.length]
            )
            try:
                actual = self._provider.read_bytes(
                    READ_REGION_POOL, alloc.pool_off, alloc.length
                )
            except Exception as exc:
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
                    if i >= len(actual) or actual[i] != expected[i]:
                        self._cell_states[pos] = LiveSyncState.FAILED
                    else:
                        self._cell_states[pos] = LiveSyncState.SYNCED
            else:
                for pos in range(alloc.rom_addr, alloc.rom_addr + alloc.length):
                    if (
                        self._cell_states.get(pos) in (LiveSyncState.PENDING, LiveSyncState.FAILED)
                        or self._session.working[pos] != self._session.stock_bytes[pos]
                    ):
                        self._cell_states[pos] = LiveSyncState.SYNCED

        for (scalar_id, wire_sub_off), (rom_off, width) in sorted(
            self._synced_scalars.items()
        ):
            spec = self._scalar_spec(scalar_id)
            if spec is None:
                continue
            region = (
                READ_REGION_MS_LIMITERS if spec.requires_mscf else READ_REGION_SCALARS
            )
            read_off = spec.shadow_off + wire_sub_off
            expected = bytes(self._session.working[rom_off : rom_off + width])
            try:
                actual = self._provider.read_bytes(region, read_off, width)
            except Exception as exc:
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
                for pos in range(rom_off, rom_off + width):
                    self._cell_states[pos] = LiveSyncState.FAILED
            else:
                for pos in range(rom_off, rom_off + width):
                    self._cell_states[pos] = LiveSyncState.SYNCED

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

    def _find_pool_span_in(
        self, spans: list[tuple[int, int]], length: int
    ) -> int | None:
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

    def _ensure_mapped(self, reg: _OwnedRegion) -> tuple[LiveSlotAllocation, bool]:
        """Return ``(allocation, newly_mapped)`` for a pool-backed region."""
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

        flags = MAP_FLAG_COPY_FLASH
        if reg.capability == "explicit_axis":
            if reg.axis_mono == "u8":
                flags |= MAP_FLAG_AXIS_U8_MONO
            elif reg.axis_mono == "u16":
                flags |= MAP_FLAG_AXIS_U16_MONO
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
        if st != Status.OK:
            raise LiveTuningError(
                f"LT_MAP_COMMIT failed for {reg.table_name} (0x{reg.rom_addr:05X}): "
                f"{_status_name(st)}.",
                status=Status(st) if st in Status._value2member_map_ else None,
            )

        next_gen = (self._slot_gen_cache.get(slot, 0) + 1) & 0xFF
        self._slot_gen_cache[slot] = next_gen
        alloc = LiveSlotAllocation(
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
    # Transaction synchronization
    # ------------------------------------------------------------------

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
                if spec.requires_mscf and not (self._cap_flags & CAP_MSCF_PRESENT):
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

    def _sync_scalar_region(self, owner: _OwnedRegion, offsets: list[int]) -> None:
        assert owner.scalar_id is not None
        spec = self._scalar_spec(owner.scalar_id)
        assert spec is not None
        base_sub = owner.sub_off if owner.sub_off is not None else 0
        elem_rels = sorted(
            {((pos - owner.rom_addr) // spec.width) * spec.width for pos in offsets}
        )
        region = (
            READ_REGION_MS_LIMITERS if spec.requires_mscf else READ_REGION_SCALARS
        )

        for elem_rel in elem_rels:
            rom_off = owner.rom_addr + elem_rel
            wire_sub = base_sub + elem_rel
            data = bytes(self._session.working[rom_off : rom_off + spec.width])
            st = self._provider.scalar_set(
                owner.scalar_id, wire_sub, data, self._next_seq7()
            )
            if st != Status.OK:
                for p in range(rom_off, rom_off + spec.width):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"LT_SCALAR_SET failed for {owner.table_name} "
                    f"(scalar_id={owner.scalar_id}, sub_off={wire_sub}): {_status_name(st)}.",
                    status=Status(st) if st in Status._value2member_map_ else None,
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

    def _sync_axis_region(self, owner: _OwnedRegion) -> None:
        alloc, _newly_mapped = self._ensure_mapped(owner)
        axis_bytes = bytes(
            self._session.working[owner.rom_addr : owner.rom_addr + owner.byte_length]
        )

        if len(axis_bytes) <= self._staging_size:
            st = self._provider.write_staging(alloc.slot, alloc.pool_off, axis_bytes)
            if st != Status.OK:
                for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"Staging axis update failed for {owner.table_name}: {_status_name(st)}.",
                    status=Status(st) if st in Status._value2member_map_ else None,
                )
            verify_off = alloc.pool_off
        else:
            new_off = self._allocate_pool_span(len(axis_bytes))
            if new_off is None:
                for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"Live RAM pool has insufficient inactive space ({len(axis_bytes)} B) "
                    f"for atomic ping-pong update of axis {owner.table_name}."
                )
            st = self._provider.write_ping_pong(alloc.slot, new_off, axis_bytes)
            if st != Status.OK:
                for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"Ping-pong axis update failed for {owner.table_name}: {_status_name(st)}.",
                    status=Status(st) if st in Status._value2member_map_ else None,
                )
            next_gen = (alloc.gen + 1) & 0xFF
            self._slot_gen_cache[alloc.slot] = next_gen
            alloc = LiveSlotAllocation(
                slot=alloc.slot,
                rom_addr=alloc.rom_addr,
                pool_off=new_off,
                length=alloc.length,
                flags=alloc.flags,
                gen=next_gen,
                table_name=alloc.table_name,
            )
            self._slots[alloc.slot] = alloc
            verify_off = new_off

        actual = self._provider.read_bytes(
            READ_REGION_POOL, verify_off, owner.byte_length
        )
        if actual != axis_bytes:
            self._transport_ram_diverged = True
            self._recompute_ram_diverged()
            for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
                self._cell_states[p] = LiveSyncState.FAILED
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

    def _write_pool_offsets(
        self,
        owner: _OwnedRegion,
        alloc: LiveSlotAllocation,
        rel_offsets: list[int],
    ) -> None:
        unique_rel = sorted(set(rel_offsets))
        if not unique_rel:
            return

        # Large multi-cell updates (> staging_size bytes) prefer a single atomic
        # ping-pong swap when inactive pool space is available.
        if len(unique_rel) > self._staging_size:
            new_off = self._allocate_pool_span(owner.byte_length)
            if new_off is not None:
                full_data = bytes(
                    self._session.working[
                        owner.rom_addr : owner.rom_addr + owner.byte_length
                    ]
                )
                st = self._provider.write_ping_pong(alloc.slot, new_off, full_data)
                if st != Status.OK:
                    for rel in unique_rel:
                        self._cell_states[owner.rom_addr + rel] = LiveSyncState.FAILED
                    raise LiveTuningError(
                        f"Ping-pong write failed on {owner.table_name}: "
                        f"{_status_name(st)}.",
                        status=Status(st) if st in Status._value2member_map_ else None,
                    )
                next_gen = (alloc.gen + 1) & 0xFF
                self._slot_gen_cache[alloc.slot] = next_gen
                alloc = LiveSlotAllocation(
                    slot=alloc.slot,
                    rom_addr=alloc.rom_addr,
                    pool_off=new_off,
                    length=alloc.length,
                    flags=alloc.flags,
                    gen=next_gen,
                    table_name=alloc.table_name,
                )
                self._slots[alloc.slot] = alloc
                actual = self._provider.read_bytes(
                    READ_REGION_POOL, new_off, owner.byte_length
                )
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
                return

        runs = _coalesce_runs(unique_rel)
        w = max(1, owner.element_width)
        if w > 1:
            aligned_runs: list[tuple[int, int]] = []
            for s, e in runs:
                s_al = s - (s % w)
                e_al = min(owner.byte_length, ((e + w - 1) // w) * w)
                if aligned_runs and s_al <= aligned_runs[-1][1]:
                    aligned_runs[-1] = (
                        aligned_runs[-1][0],
                        max(aligned_runs[-1][1], e_al),
                    )
                else:
                    aligned_runs.append((s_al, e_al))
            runs = aligned_runs

        chunk_step = (
            max(w, (self._staging_size // w) * w)
            if w <= self._staging_size
            else self._staging_size
        )

        for start_rel, end_rel in runs:
            run_len = end_rel - start_rel
            data = bytes(
                self._session.working[
                    owner.rom_addr + start_rel : owner.rom_addr + end_rel
                ]
            )
            pool_off = alloc.pool_off + start_rel

            if run_len == 1 or (run_len == 2 and (pool_off & 1) == 0):
                st = self._provider.write_small(pool_off, data, self._next_seq8())
                if st != Status.OK:
                    self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
                    raise LiveTuningError(
                        f"LT_WRITE_SMALL failed on {owner.table_name} "
                        f"(pool_off={pool_off}): {_status_name(st)}.",
                        status=Status(st) if st in Status._value2member_map_ else None,
                    )
            elif run_len <= self._staging_size:
                st = self._provider.write_staging(alloc.slot, pool_off, data)
                if st != Status.OK:
                    self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
                    raise LiveTuningError(
                        f"Staging write failed on {owner.table_name} "
                        f"(pool_off={pool_off}, len={run_len}): {_status_name(st)}.",
                        status=Status(st) if st in Status._value2member_map_ else None,
                    )
            else:
                for chunk_off in range(0, run_len, chunk_step):
                    chunk = data[chunk_off : chunk_off + chunk_step]
                    st = self._provider.write_staging(
                        alloc.slot, pool_off + chunk_off, chunk
                    )
                    if st != Status.OK:
                        self._mark_run_failed(owner.rom_addr, start_rel, end_rel)
                        raise LiveTuningError(
                            f"Chunked staging write failed on {owner.table_name} "
                            f"(off={pool_off + chunk_off}, len={len(chunk)}): "
                            f"{_status_name(st)}.",
                            status=(
                                Status(st)
                                if st in Status._value2member_map_
                                else None
                            ),
                        )

            actual = self._provider.read_bytes(READ_REGION_POOL, pool_off, run_len)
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

    def _mark_run_failed(self, base_addr: int, start_rel: int, end_rel: int) -> None:
        for rel in range(start_rel, end_rel):
            self._cell_states[base_addr + rel] = LiveSyncState.FAILED
