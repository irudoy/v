"""VQ HR Dynamic RamTune (``vq_ramtune_v1``) Live Tuning manager, transport, and provider.

Toolkit-free implementation against ``nulz.sdk`` (Plugin API v1.0) and the
bundled ``live_tuning_protocol`` wire codec.
"""

from __future__ import annotations

import contextlib
import sys
from bisect import bisect_right
from typing import TYPE_CHECKING, Any, Self

from nulz.sdk import (  # ty: ignore[import-not-found]
    LiveAllocationItem,  # noqa: F401
    LiveResourceUsage,
    LiveSyncState,
    LiveTuningError,  # noqa: F401
    LiveTuningRomMeta,
    LiveTuningStateListener,
    LiveTuningStatus,
    LiveTuningTableMeta,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from types import TracebackType

    from nulz.rom.defs import TableDef  # ty: ignore[import-not-found]
    from nulz.rom.engine import RomSession  # ty: ignore[import-not-found]

    from .live_tuning_types import CanController

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(
        f"{__package__}.protocols" if (__package__ is not None and __package__) else "protocols"
    ),
)
for _sub in (
    "live_tuning_types",
    "live_tuning_transport",
    "live_tuning_lifecycle",
    "live_tuning_pool",
    "live_tuning_tx",
):
    _full = f"{__package__}.{_sub}" if (__package__ is not None and __package__) else _sub
    _mod = sys.modules.get(_full)
    if _mod is not None and getattr(_mod, "_NULZ_ENV_REFS", _NULZ_ENV_REFS) != _NULZ_ENV_REFS:
        sys.modules.pop(_full, None)

from .live_tuning_lifecycle import _VqLiveTuningLifecycleMixin  # noqa: E402
from .live_tuning_pool import _VqLiveTuningPoolMixin  # noqa: E402
from .live_tuning_transport import VqLiveTuningTransport  # noqa: E402
from .live_tuning_tx import _VqLiveTuningTxMixin  # noqa: E402
from .live_tuning_types import (  # noqa: E402
    _DEFAULT_MAX_SLOT_LENGTH,  # noqa: F401
    _DEFAULT_MAX_SLOTS,  # noqa: F401
    _DEFAULT_STAGING_SIZE,  # noqa: F401
    _DEFAULT_UNLOCK_MODE_UNLOCK,  # noqa: F401
    _DISCONNECTED,  # noqa: F401
    _FALLBACK_1ME3B_SCALAR_SPECS,  # noqa: F401
    _FALLBACK_SCALAR_SPECS,
    _FALLBACK_SCALAR_SPECS_BY_ROM,
    _LTCF_CONFIG_ADDR_BY_ROM,
    _POOL_BASE_BY_ROM,
    _POOL_CAPABILITIES,  # noqa: F401
    _SCALAR_CAPABILITIES,  # noqa: F401
    DEFAULT_MAX_RETRIES,
    DEFAULT_POOL_BASE,
    DEFAULT_TIMEOUT_S,
    LTCF_CONFIG_ADDR,
    LTCF_INTEGRITY,
    LTCF_MAGIC,
    ME3B_LTCF_CONFIG_ADDR,
    ME3B_POOL_BASE,
    VQ_LIVE_TUNING_PROTOCOL,
    VQ_LIVE_TUNING_PROVIDER_ID,
    VQ_LIVE_TUNING_SUPPORTED_ECUS,
    LiveTuningProtocolError,
    LiveTuningTimeoutError,
    LiveTuningTransportError,
    LiveTuningTransportProvider,
    VqDirectScalarMeta,
    _coalesce_runs,  # noqa: F401
    _extract_rom_ltcf_fingerprint,  # noqa: F401
    _import_live_tuning_protocol,
    _is_axis_monotonic,  # noqa: F401
    _OwnedRegion,
    _parse_vq_direct_scalars,
    _status_name,  # noqa: F401
    _status_or_none,  # noqa: F401
    _table_vq_fields,
    _VqSlotAllocation,
    default_session_key_for_fingerprint,
)


class VqLiveTuningManager(
    _VqLiveTuningLifecycleMixin,
    _VqLiveTuningPoolMixin,
    _VqLiveTuningTxMixin,
):
    """Fail-closed coordinator binding ``RomSession`` edits to live ECU RAM."""

    def __init__(  # noqa: PLR0913
        self,
        session: RomSession,
        provider: LiveTuningTransportProvider,
        *,
        expected_fingerprint: int | None = None,
        pool_base: int | None = None,
        initial_active_map_slot: int | None = None,
        owns_transport: bool = False,
    ) -> None:
        ltp = _import_live_tuning_protocol()
        self._ltp = ltp
        self._session = session
        self._provider = provider
        self._expected_fingerprint = expected_fingerprint
        self._owns_transport = bool(owns_transport)

        rom_meta: LiveTuningRomMeta | None = getattr(session.definition, "live_tuning", None)
        self._rom_meta: LiveTuningRomMeta | None = rom_meta
        pm: Mapping[str, Any] = (
            getattr(rom_meta, "protocol_meta", None) or {} if rom_meta is not None else {}
        )
        self._rom_scalar_specs: dict[int, VqDirectScalarMeta] = {
            spec.scalar_id: spec for spec in _parse_vq_direct_scalars(rom_meta)
        }
        default_pool_base = _POOL_BASE_BY_ROM.get(self._rom_xmlid(), DEFAULT_POOL_BASE)
        pm_pool_base = int(pm.get("pool_base") or 0)
        self._pool_base: int = (
            pool_base
            if pool_base is not None
            else (pm_pool_base if pm_pool_base != 0 else default_pool_base)
        )
        self._pool_size: int = int(pm.get("pool_size") or 0)
        self._max_slots: int = int(pm.get("max_slots") or ltp.MAX_SLOTS)
        self._max_slot_length: int = int(pm.get("max_slot_length") or ltp.MAX_SLOT_LENGTH)
        self._staging_size: int = int(pm.get("staging_size") or ltp.STAGING_SIZE)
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

        self._slots: dict[int, _VqSlotAllocation] = {}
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
    def active_slots(self) -> tuple[_VqSlotAllocation, ...]:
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
        allocations = tuple(a.to_allocation_item() for a in self.active_slots)
        resources: tuple[LiveResourceUsage, ...] = (
            LiveResourceUsage("Slots", len(self._slots), self._max_slots),
            LiveResourceUsage("RAM Pool", self.pool_used, self._pool_size, "B"),
        )
        return LiveTuningStatus(
            armed=self._armed,
            locked_keep_ram=self._locked_keep_ram,
            connected=self._connected,
            ram_diverged=self._ram_diverged,
            allocations=allocations,
            resources=resources,
            last_error=self._last_error,
            fingerprint_hex=self.fingerprint_hex,
        )

    def add_state_listener(self, listener: LiveTuningStateListener) -> None:
        if listener not in self._state_listeners:
            self._state_listeners.append(listener)

    def remove_state_listener(self, listener: LiveTuningStateListener) -> None:
        with contextlib.suppress(ValueError):
            self._state_listeners.remove(listener)

    def add_listener(self, listener: LiveTuningStateListener) -> None:
        """Alias of ``add_state_listener`` implementing ``LiveTuningManagerProtocol``."""
        self.add_state_listener(listener)

    def remove_listener(self, listener: LiveTuningStateListener) -> None:
        """Alias of ``remove_state_listener`` implementing ``LiveTuningManagerProtocol``."""
        self.remove_state_listener(listener)

    def _notify_state_listeners(self) -> None:
        snap = self.status()
        for listener in tuple(self._state_listeners):
            listener(snap)

    def cell_state(self, addr: int) -> LiveSyncState:
        """Return the live RAM sync state for ROM byte offset ``addr``."""
        return self._cell_states.get(addr, LiveSyncState.IDLE)

    @staticmethod
    def _table_spans(tbl: TableDef) -> list[tuple[int, int]]:
        spans: list[tuple[int, int]] = [(base, tbl.byte_length) for base in tbl.all_addresses]
        for ax in (tbl.x_axis, tbl.y_axis):
            if ax is not None and ax.kind == "rom" and ax.byte_length > 0:
                spans.extend((ax_base, ax.byte_length) for ax_base in ax.all_addresses)
        return spans

    def table_state(self, table_or_id: str | TableDef) -> LiveSyncState:
        """Aggregate sync state across every byte of a table and its ROM axes."""
        tbl: TableDef = (
            self._session.table(table_or_id) if isinstance(table_or_id, str) else table_or_id
        )
        has_pending = False
        has_synced = False
        for base, length in self._table_spans(tbl):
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

    def is_table_mapped(self, table_or_id: str | TableDef) -> bool:
        """Return True only when every address of ``table_or_id`` has an active redirect slot."""
        tbl: TableDef = (
            self._session.table(table_or_id) if isinstance(table_or_id, str) else table_or_id
        )
        return all(addr in self._slot_by_rom_addr for addr in tbl.all_addresses)

    def close(self) -> None:
        """Unsubscribe from ``RomSession`` transaction listeners and release owned transport."""
        self._session.remove_transaction_listener(self._on_transaction)
        self._armed = False
        close_fn = getattr(self._provider, "close", None)
        if self._owns_transport and callable(close_fn):
            with contextlib.suppress(Exception):
                close_fn()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb
        self.close()

    # ------------------------------------------------------------------
    # Ownership index
    # ------------------------------------------------------------------

    @staticmethod
    def _register_region(
        by_addr: dict[int, _OwnedRegion],
        reg: _OwnedRegion,
        *,
        prefer: bool = False,
    ) -> None:
        existing = by_addr.get(reg.rom_addr)
        if (
            existing is None
            or prefer
            or (existing.capability == "flash_only" and reg.capability != "flash_only")
        ):
            by_addr[reg.rom_addr] = reg

    def _register_table_axes(
        self,
        tbl: TableDef,
        by_addr: dict[int, _OwnedRegion],
    ) -> None:
        for ax in (tbl.x_axis, tbl.y_axis):
            if ax is None or ax.kind != "rom" or ax.address is None or ax.byte_length <= 0:
                continue
            ax_meta: LiveTuningTableMeta = getattr(ax, "live_tuning", None) or LiveTuningTableMeta()
            (
                ax_cap,
                ax_scalar_id,
                ax_sub_off,
                ax_linked,
                ax_mono,
                ax_map_slot,
            ) = _table_vq_fields(ax_meta)
            ax_addrs = ax.all_addresses
            for ax_addr in ax_addrs:
                ax_mirrors = tuple(a for a in ax_addrs if a != ax_addr)
                ax_reg = _OwnedRegion(
                    rom_addr=ax_addr,
                    byte_length=ax.byte_length,
                    table_id=None,
                    table_name=ax.name,
                    capability=ax_cap,
                    scalar_id=ax_scalar_id,
                    sub_off=ax_sub_off,
                    linked_addresses=ax_linked,
                    mirror_addresses=ax_mirrors,
                    axis_mono=ax_mono,
                    map_slot=ax_map_slot,
                    element_width=ax.element_width or 1,
                )
                self._register_region(by_addr, ax_reg, prefer=False)

    def _register_table_regions(
        self,
        tbl: TableDef,
        by_addr: dict[int, _OwnedRegion],
        ms_offsets: set[int],
        ms_by_key: dict[tuple[int, int], _OwnedRegion],
    ) -> None:
        meta: LiveTuningTableMeta = getattr(tbl, "live_tuning", None) or LiveTuningTableMeta()
        cap, scalar_id, sub_off, linked_addresses, axis_mono, map_slot = _table_vq_fields(meta)
        prefer = tbl.bit_mask is None
        if getattr(tbl, "is_multi_segment_switch", False) and getattr(tbl, "switch_regions", None):
            for seg_addr, seg_len in tbl.switch_regions:
                reg = _OwnedRegion(
                    rom_addr=seg_addr,
                    byte_length=seg_len,
                    table_id=tbl.id,
                    table_name=tbl.name,
                    capability=cap,
                    scalar_id=scalar_id,
                    sub_off=sub_off,
                    linked_addresses=linked_addresses,
                    mirror_addresses=(),
                    axis_mono=axis_mono,
                    map_slot=map_slot,
                    element_width=1,
                )
                self._register_region(by_addr, reg, prefer=prefer)
            return
        tbl_addrs = tbl.all_addresses
        for base_addr in tbl_addrs:
            mirrors = tuple(a for a in tbl_addrs if a != base_addr)
            reg = _OwnedRegion(
                rom_addr=base_addr,
                byte_length=tbl.byte_length,
                table_id=tbl.id,
                table_name=tbl.name,
                capability=cap,
                scalar_id=scalar_id,
                sub_off=sub_off,
                linked_addresses=linked_addresses,
                mirror_addresses=mirrors,
                axis_mono=axis_mono,
                map_slot=map_slot,
                element_width=tbl.element_width,
            )
            self._register_region(by_addr, reg, prefer=prefer)
            if (
                cap == "ms_limiter_shadow"
                and scalar_id is not None
                and self._is_mscf_scalar_id(scalar_id)
            ):
                ms_offsets.update(range(base_addr, base_addr + tbl.byte_length))
                if map_slot is not None and ((scalar_id, map_slot) not in ms_by_key or prefer):
                    ms_by_key[(scalar_id, map_slot)] = reg
        self._register_table_axes(tbl, by_addr)

    def _build_ownership_index(self) -> None:
        by_addr: dict[int, _OwnedRegion] = {}
        ms_offsets: set[int] = set()
        ms_by_key: dict[tuple[int, int], _OwnedRegion] = {}
        for tbl in self._session.definition.tables:
            self._register_table_regions(tbl, by_addr, ms_offsets, ms_by_key)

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

    def _rom_xmlid(self) -> str:
        rom_id = getattr(self._session.definition, "rom_id", None)
        return str(getattr(rom_id, "xmlid", "") or "").upper()

    def _fallback_scalar_specs(self) -> dict[int, VqDirectScalarMeta]:
        return _FALLBACK_SCALAR_SPECS_BY_ROM.get(self._rom_xmlid(), _FALLBACK_SCALAR_SPECS)

    def _scalar_spec(self, scalar_id: int) -> VqDirectScalarMeta | None:
        found = self._rom_scalar_specs.get(scalar_id)
        if found is not None:
            return found
        return self._fallback_scalar_specs().get(scalar_id)

    def _all_scalar_specs(self) -> tuple[VqDirectScalarMeta, ...]:
        if self._rom_scalar_specs:
            return tuple(self._rom_scalar_specs.values())
        return tuple(self._fallback_scalar_specs().values())

    def _is_mscf_scalar_id(self, scalar_id: int) -> bool:
        spec = self._scalar_spec(scalar_id)
        if spec is not None:
            return bool(spec.requires_mscf)
        return scalar_id in (7, 8, 9)

    def _config_addr(self) -> int:
        pm = getattr(self._rom_meta, "protocol_meta", None) or {}
        raw = pm.get("config_addr")
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
            return raw
        return _LTCF_CONFIG_ADDR_BY_ROM.get(self._rom_xmlid(), LTCF_CONFIG_ADDR)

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


class VqLiveTuningProvider:
    """``LiveTuningProvider`` for VQ HR Dynamic RamTune (``vq_ramtune_v1``)."""

    provider_id: str = VQ_LIVE_TUNING_PROVIDER_ID
    display_name: str = "VQ HR Dynamic RamTune (vq_ramtune_v1)"
    supported_ecus: tuple[str, ...] = VQ_LIVE_TUNING_SUPPORTED_ECUS
    supports_live_ram: bool = True

    def __init__(
        self,
        *,
        default_base_can_id_getter: Callable[[], int] | None = None,
    ) -> None:
        self._default_base_can_id_getter = default_base_can_id_getter

    def supports_rom(self, rom_def: object) -> bool:
        """Return True when ``rom_def`` declares the ``vq_ramtune_v1`` live-tuning protocol."""
        return bool(
            getattr(getattr(rom_def, "live_tuning", None), "protocol", "")
            == VQ_LIVE_TUNING_PROTOCOL
        )

    def create_transport(
        self,
        controller: CanController,
        base_can_id: int | None = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> VqLiveTuningTransport:
        """Create a lockstep ``VqLiveTuningTransport`` bound to ``controller``."""
        eff_base = base_can_id
        if eff_base is None and self._default_base_can_id_getter is not None:
            eff_base = int(self._default_base_can_id_getter())
        return VqLiveTuningTransport(
            controller,
            base_can_id=eff_base,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )

    def create_manager(  # noqa: PLR0913
        self,
        session: RomSession,
        controller: CanController,
        *,
        base_can_id: int | None = None,
        transport: LiveTuningTransportProvider | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
        expected_fingerprint: int | None = None,
        pool_base: int | None = None,
        initial_active_map_slot: int | None = None,
        **kwargs: object,
    ) -> VqLiveTuningManager:
        """Create a ``VqLiveTuningManager`` wired to ``session`` and ``controller``."""
        del kwargs
        if transport is not None:
            eff_transport: LiveTuningTransportProvider = transport
            owns_transport = False
        else:
            eff_transport = self.create_transport(
                controller,
                base_can_id=base_can_id,
                timeout_s=timeout_s,
                max_retries=max_retries,
            )
            owns_transport = True
        return VqLiveTuningManager(
            session,
            eff_transport,
            expected_fingerprint=expected_fingerprint,
            pool_base=pool_base,
            initial_active_map_slot=initial_active_map_slot,
            owns_transport=owns_transport,
        )

    def read_live_table(self, connection: object, table_id: str) -> bytes:
        """Read a live table through a bound live-tuning session object."""
        read_fn = getattr(connection, "read_live_table", None)
        if callable(read_fn):
            raw = read_fn(table_id)
            if isinstance(raw, (bytes, bytearray, memoryview)):
                return bytes(raw)
            raise TypeError(f"read_live_table returned non-bytes object: {type(raw).__name__}")
        raise NotImplementedError(
            "bind a VqLiveTuningManager via create_manager(session, controller) "
            "to read tables by table_id"
        )

    def write_live_table(
        self,
        connection: object,
        table_id: str,
        payload: bytes,
        *,
        confirmed: bool = False,
    ) -> bool:
        """Write a live table through a bound live-tuning session object (fail-closed)."""
        if not confirmed:
            return False
        write_fn = getattr(connection, "write_live_table", None)
        if callable(write_fn):
            return bool(write_fn(table_id, payload, confirmed=True))
        raise NotImplementedError(
            "bind a VqLiveTuningManager via create_manager(session, controller) "
            "to write tables by table_id"
        )

    @staticmethod
    def default_session_key_for_fingerprint(fingerprint: int) -> int:
        return default_session_key_for_fingerprint(fingerprint)


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_POOL_BASE",
    "DEFAULT_TIMEOUT_S",
    "LTCF_CONFIG_ADDR",
    "LTCF_INTEGRITY",
    "LTCF_MAGIC",
    "ME3B_LTCF_CONFIG_ADDR",
    "ME3B_POOL_BASE",
    "VQ_LIVE_TUNING_PROTOCOL",
    "VQ_LIVE_TUNING_PROVIDER_ID",
    "VQ_LIVE_TUNING_SUPPORTED_ECUS",
    "LiveTuningProtocolError",
    "LiveTuningTimeoutError",
    "LiveTuningTransportError",
    "LiveTuningTransportProvider",
    "VqLiveTuningManager",
    "VqLiveTuningProvider",
    "VqLiveTuningTransport",
    "default_session_key_for_fingerprint",
]
