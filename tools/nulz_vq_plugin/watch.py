"""Dynamic Watch providers for VQ HR CAN Telemetry v3 (0x6FF/0x6F9) and Nissan NCS 0x2C."""

from __future__ import annotations

import contextlib
import time
from typing import TYPE_CHECKING, Any

from nulz_telemetry import (
    DynamicSignalCatalog,
    DynamicSignalDef,
    DynamicWatchCapabilities,
    DynamicWatchPlan,
    DynamicWatchStatus,
    decode_watch_group_payload,
    pack_dynamic_groups,
)

from .data_pack import VqDataPack, discover_default_data_pack
from .watch_catalog import (
    SH7058_RAM_WINDOW as _SH7058_RAM_WINDOW,
)
from .watch_catalog import (
    SH7059_RAM_WINDOW as _SH7059_RAM_WINDOW,
)
from .watch_catalog import (
    build_ncs_layout_watch_catalog,
    load_vq_watch_catalog,
    resolve_ncs_watch_layout,
)
from .watch_catalog import catalog_matches_ecu as _catalog_matches_ecu
from .watch_catalog import parse_ram_window as _parse_ram_window

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

VQ_WATCH_V3_PROVIDER_ID = "vq.watch_v3"
NISSAN_NCS_0X2C_PROVIDER_ID = "nissan.ncs_0x2c"

_OPCODE_WATCH_CLEAR = 0x10
_OPCODE_WATCH_SLOT = 0x11
_OPCODE_WATCH_COMMIT = 0x12
_WATCH_DIVIDER_TO_POW2: dict[int, int] = {1: 0, 2: 1, 4: 2, 8: 3}
_BASE_TICK_HZ = 20_000_000.0 / 204800.0
_CONTROL_OFFSET = 0x0F
_DEFAULT_INTER_FRAME_DELAY_S = 0.025


def _crc16_ccitt_false(data: bytes) -> int:
    value = 0xFFFF
    for byte in data:
        value ^= byte << 8
        for _ in range(8):
            value = ((value << 1) ^ 0x1021) & 0xFFFF if value & 0x8000 else (value << 1) & 0xFFFF
    return value


def _build_control_frame(opcode: int, args: tuple[int, ...] = ()) -> bytes:
    padded = (*args, 0, 0, 0, 0, 0)[:5]
    body = bytes((opcode & 0xFF, *(arg & 0xFF for arg in padded)))
    return body + _crc16_ccitt_false(body).to_bytes(2, "big")


class VqDynamicWatchProvider:
    """``DynamicWatchProvider`` for CAN Telemetry v3 Dynamic Watch (``0x6FF`` / ``0x6F9``)."""

    provider_id: str = VQ_WATCH_V3_PROVIDER_ID
    display_name: str = "VQ HR CAN Telemetry v3 Dynamic Watch (0x6FF / 0x6F9)"

    def __init__(
        self,
        *,
        data_pack: VqDataPack | None = None,
        base_can_id_getter: Callable[[], int] | None = None,
        base_can_id: int = 0x6F0,
        inter_frame_delay_s: float = _DEFAULT_INTER_FRAME_DELAY_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._data_pack = data_pack or discover_default_data_pack()
        self._base_can_id_getter = base_can_id_getter
        self._base_can_id = int(base_can_id) & 0x7FF
        self._inter_frame_delay_s = max(0.0, float(inter_frame_delay_s))
        self._sleep = sleep
        self._catalog_cache: DynamicSignalCatalog | None = None
        self._ram_window: tuple[int, int] | None = None
        self._next_gen: int = 1
        self._revision: int = 0
        self._active_plan: DynamicWatchPlan | None = None
        self._confirmed: bool = False
        self._unknown_frames: int = 0
        self._last_error: str = ""

    @property
    def revision(self) -> int:
        """Monotonic counter incremented on apply, clear, or ECU watch reset."""
        return self._revision

    @property
    def base_can_id(self) -> int:
        if self._base_can_id_getter is not None:
            return int(self._base_can_id_getter()) & 0x7FF
        return self._base_can_id

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._catalog_cache = None
        self._ram_window = None

    def _current_ram_window(self) -> tuple[int, int]:
        if self._ram_window is None:
            raw = self._data_pack.load_watch_catalog()
            self._ram_window = _parse_ram_window(raw, default=_SH7058_RAM_WINDOW)
        return self._ram_window

    def capabilities(self) -> DynamicWatchCapabilities:
        return DynamicWatchCapabilities(
            supported_binding_kinds=frozenset({"ram"}),
            max_groups=4,
            max_bytes_per_group=7,
            max_slots_per_group=7,
            allowed_widths=(1, 2, 4),
            allowed_dividers=(1, 2, 4, 8),
            base_rate_hz=_BASE_TICK_HZ,
            supports_live_reconfigure=True,
            requires_active_tx=True,
            address_alignment_required=True,
            address_range=self._current_ram_window(),
        )

    def catalog_for(
        self, ecu_identity: Mapping[str, Any] | None = None
    ) -> DynamicSignalCatalog | None:
        if self._catalog_cache is None:
            raw = self._data_pack.load_watch_catalog()
            if raw is None:
                return None
            self._ram_window = _parse_ram_window(raw, default=_SH7058_RAM_WINDOW)
            self._catalog_cache = load_vq_watch_catalog(raw)
        if not _catalog_matches_ecu(self._catalog_cache, ecu_identity):
            return None
        return self._catalog_cache

    def plan(self, signals: Sequence[DynamicSignalDef], *, divider: int = 1) -> DynamicWatchPlan:
        gen = self._next_gen
        self._next_gen = 1 if gen >= 63 else gen + 1
        return pack_dynamic_groups(
            signals,
            self.capabilities(),
            divider=divider,
            generation=gen,
        )

    @staticmethod
    def _encode_watch_group(
        grp_idx: int,
        group: Sequence[DynamicSignalDef],
        *,
        generation: int,
        caps: DynamicWatchCapabilities,
        addr_bounds: tuple[int, int],
    ) -> list[bytes]:
        max_slots = caps.max_slots_per_group
        if not group or (max_slots is not None and len(group) > max_slots):
            raise ValueError(
                f"watch group {grp_idx} slot count must be in 1..{max_slots}, got {len(group)}"
            )
        addr_lo, addr_hi = addr_bounds
        grp_frames: list[bytes] = []
        grp_bytes = 0
        for slot_idx, sig in enumerate(group):
            if sig.binding.kind != "ram":
                raise ValueError(
                    f"watch signal {sig.channel.key!r} requires RAM binding, "
                    f"got {sig.binding.kind!r}"
                )
            width = sig.binding.width
            if width not in caps.allowed_widths:
                raise ValueError(
                    f"watch signal {sig.channel.key!r} width {width} not in {caps.allowed_widths}"
                )
            addr = sig.binding.address
            if addr < addr_lo or (addr + width - 1) > addr_hi:
                raise ValueError(
                    f"watch signal {sig.channel.key!r} address 0x{addr:08X} ({width} B) "
                    f"outside RAM window 0x{addr_lo:08X}..0x{addr_hi:08X}"
                )
            if caps.address_alignment_required and (addr % width) != 0:
                raise ValueError(
                    f"watch signal {sig.channel.key!r} address 0x{addr:08X} is not "
                    f"{width}-byte aligned"
                )
            grp_bytes += width
            desc = (grp_idx << 6) | (slot_idx << 3) | width
            addr24 = addr & 0xFFFFFF
            grp_frames.append(
                _build_control_frame(
                    _OPCODE_WATCH_SLOT,
                    (
                        generation,
                        desc,
                        (addr24 >> 16) & 0xFF,
                        (addr24 >> 8) & 0xFF,
                        addr24 & 0xFF,
                    ),
                )
            )
        if grp_bytes > caps.max_bytes_per_group:
            raise ValueError(
                f"watch group {grp_idx} uses {grp_bytes} B > max {caps.max_bytes_per_group} B"
            )
        return grp_frames

    def encode_apply_frames(self, plan: DynamicWatchPlan) -> tuple[int, tuple[bytes, ...]]:
        """Encode ``WATCH_SLOT`` + ``WATCH_COMMIT`` CAN payloads for ``plan``."""
        caps = self.capabilities()
        if plan.divider not in _WATCH_DIVIDER_TO_POW2:
            raise ValueError(f"unsupported watch divider {plan.divider}")
        if not (1 <= plan.generation <= 63):
            raise ValueError(f"watch generation must be in 1..63, got {plan.generation}")
        if not (1 <= len(plan.groups) <= caps.max_groups):
            raise ValueError(
                f"watch group count must be in 1..{caps.max_groups}, got {len(plan.groups)}"
            )
        addr_bounds = caps.address_range or (0xFFFF0000, 0xFFFFBFFF)
        frames: list[bytes] = []
        counts = [0, 0, 0, 0]
        for grp_idx, group in enumerate(plan.groups):
            frames.extend(
                self._encode_watch_group(
                    grp_idx,
                    group,
                    generation=plan.generation,
                    caps=caps,
                    addr_bounds=addr_bounds,
                )
            )
            counts[grp_idx] = len(group)
        rate_grp = (_WATCH_DIVIDER_TO_POW2[plan.divider] << 4) | len(plan.groups)
        n0_n1 = (counts[0] << 4) | counts[1]
        n2_n3 = (counts[2] << 4) | counts[3]
        frames.append(
            _build_control_frame(
                _OPCODE_WATCH_COMMIT,
                (plan.generation, rate_grp, n0_n1, n2_n3, 0),
            )
        )
        return self.base_can_id + _CONTROL_OFFSET, tuple(frames)

    def _send_control_or_raise(
        self,
        send_frame: Callable[[int, bytes], object],
        ctrl_id: int,
        payload: bytes,
        error_msg: str,
    ) -> None:
        if send_frame(ctrl_id, payload) is False:
            raise RuntimeError(error_msg)

    def apply(self, connection: object, plan: DynamicWatchPlan) -> DynamicWatchStatus:
        send_frame = getattr(connection, "send_frame", None)
        if connection is None or not callable(send_frame):
            self._last_error = "Dynamic Watch apply requires a CAN connection with send_frame()"
            raise TypeError(self._last_error)
        if getattr(getattr(connection, "config", None), "listen_only", False):
            self._last_error = "Cannot apply Dynamic Watch in listen-only mode"
            raise RuntimeError(self._last_error)
        ctrl_id = self.base_can_id + _CONTROL_OFFSET
        sent_count = 0
        try:
            ctrl_id, frames = self.encode_apply_frames(plan)
            for idx, payload in enumerate(frames):
                if idx > 0 and self._inter_frame_delay_s > 0.0:
                    self._sleep(self._inter_frame_delay_s)
                self._send_control_or_raise(
                    send_frame,
                    ctrl_id,
                    payload,
                    "CAN connection rejected Dynamic Watch control frame",
                )
                sent_count += 1
        except Exception as exc:
            self._last_error = str(exc)
            if sent_count > 0:
                with contextlib.suppress(Exception):
                    if self._inter_frame_delay_s > 0.0:
                        self._sleep(self._inter_frame_delay_s)
                    send_frame(ctrl_id, _build_control_frame(_OPCODE_WATCH_CLEAR))
            raise
        self._active_plan = plan
        self._confirmed = False
        self._unknown_frames = 0
        self._last_error = ""
        self._revision += 1
        return self.status()

    def clear(self, connection: object) -> DynamicWatchStatus:
        if connection is not None:
            send_frame = getattr(connection, "send_frame", None)
            if not callable(send_frame):
                self._last_error = "Dynamic Watch clear requires a CAN connection with send_frame()"
                raise TypeError(self._last_error)
            if getattr(getattr(connection, "config", None), "listen_only", False):
                self._last_error = "Cannot clear Dynamic Watch in listen-only mode"
                raise RuntimeError(self._last_error)
            try:
                self._send_control_or_raise(
                    send_frame,
                    self.base_can_id + _CONTROL_OFFSET,
                    _build_control_frame(_OPCODE_WATCH_CLEAR),
                    "CAN connection rejected Dynamic Watch clear frame",
                )
            except Exception as exc:
                self._last_error = str(exc)
                raise
        self._active_plan = None
        self._confirmed = False
        self._last_error = ""
        self._revision += 1
        return self.status()

    def update_watch_state_echo(self, watch_state_byte: int) -> None:
        """Update confirmation state from frame ``0x6F8`` ``watch_state`` echo."""
        plan = self._active_plan
        if plan is None:
            self._confirmed = False
            return
        gen = int(watch_state_byte) & 0x3F
        groups = ((int(watch_state_byte) >> 6) & 0x03) + 1 if gen else 0
        was_confirmed = self._confirmed
        self._confirmed = gen == plan.generation and groups == len(plan.groups)
        if was_confirmed and gen == 0:
            self._revision += 1

    def decode_watch_frame(self, payload: bytes | bytearray | memoryview) -> dict[str, Any]:
        """Decode one ``0x6F9`` watch frame using full ``ValueCodec`` conversions."""
        plan = self._active_plan
        if plan is None or len(payload) != 8:
            return {}
        header = payload[0]
        gen = header & 0x3F
        sub_group = (header >> 6) & 0x03
        if gen != plan.generation or sub_group >= len(plan.groups):
            self._unknown_frames += 1
            return {}
        group = plan.groups[sub_group]
        used_bytes = sum(sig.binding.width for sig in group)
        if any(payload[1 + used_bytes :]):
            self._unknown_frames += 1
            return {}
        self._confirmed = True
        return decode_watch_group_payload(
            group,
            payload,
            start_offset=1,
            key_prefix="watch:",
        )

    def status(self) -> DynamicWatchStatus:
        plan = self._active_plan
        if plan is None:
            return DynamicWatchStatus(
                active=False,
                confirmed=False,
                unknown_frames=self._unknown_frames,
                last_error=self._last_error,
            )
        return DynamicWatchStatus(
            active=True,
            confirmed=self._confirmed,
            generation=plan.generation,
            group_count=len(plan.groups),
            signal_keys=plan.signal_keys,
            effective_hz=plan.estimated_rate_hz,
            unknown_frames=self._unknown_frames,
            last_error=self._last_error,
        )


class NissanNcsDynamicWatchProvider:
    """``DynamicWatchProvider`` using Nissan CAN ``0x2C`` Dynamic LID (62 B, ``0xE0..0xEF``)."""

    provider_id: str = NISSAN_NCS_0X2C_PROVIDER_ID
    display_name: str = "Nissan NCS / CAN Dynamic LID (0x2C / 0x21 0xE0..0xEF)"

    def __init__(
        self,
        *,
        data_pack: VqDataPack | None = None,
        lid: int = 0xE0,
        ram_window: tuple[int, int] | None = None,
    ) -> None:
        lid_i = int(lid)
        if lid_i != 0xE0:
            raise ValueError(
                f"Nissan CAN 0x2C Dynamic LID must start at 0xE0 (0xE0..0xEF), got 0x{lid_i:02X}"
            )
        self._data_pack = data_pack or discover_default_data_pack()
        self.lid = lid_i
        self._active_lid: int = self.lid
        self._mode: str = "0x2c"
        self._catalog_cache: DynamicSignalCatalog | None = None
        self._layout_catalogs: dict[str, DynamicSignalCatalog] = {}
        self._explicit_ram_window: tuple[int, int] | None = (
            (int(ram_window[0]), int(ram_window[1])) if ram_window is not None else None
        )
        self._ram_window: tuple[int, int] | None = self._explicit_ram_window
        self._plan_windows: dict[DynamicWatchPlan, tuple[int, int]] = {}
        self._active_plan: DynamicWatchPlan | None = None
        self._confirmed: bool = False
        self._last_error: str = ""

    def set_data_pack(self, data_pack: VqDataPack) -> None:
        self._data_pack = data_pack
        self._catalog_cache = None
        self._layout_catalogs.clear()
        self._plan_windows.clear()
        self._ram_window = self._explicit_ram_window

    def _load_7mfk_catalog(self) -> DynamicSignalCatalog | None:
        if self._catalog_cache is None:
            raw = self._data_pack.load_watch_catalog()
            if raw is not None:
                self._catalog_cache = load_vq_watch_catalog(raw)
            else:
                self._catalog_cache = build_ncs_layout_watch_catalog("7mfk")
        return self._catalog_cache

    def _current_ram_window(self) -> tuple[int, int]:
        if self._ram_window is None:
            raw = self._data_pack.load_watch_catalog()
            self._ram_window = _parse_ram_window(raw, default=_SH7058_RAM_WINDOW)
        return self._ram_window

    def ram_window_for(self, ecu_identity: Mapping[str, Any] | None = None) -> tuple[int, int]:
        """Return the on-chip RAM window for ``ecu_identity`` without mutating provider state."""
        prof = resolve_ncs_watch_layout(ecu_identity)
        if prof is not None:
            return prof.ram_window
        return self._current_ram_window()

    def capabilities(
        self,
        ecu_identity: Mapping[str, Any] | None = None,
        *,
        ram_window: tuple[int, int] | None = None,
    ) -> DynamicWatchCapabilities:
        eff_window = (
            (int(ram_window[0]), int(ram_window[1]))
            if ram_window is not None
            else (
                self.ram_window_for(ecu_identity)
                if ecu_identity is not None
                else self._current_ram_window()
            )
        )
        return DynamicWatchCapabilities(
            supported_binding_kinds=frozenset({"ram"}),
            max_groups=1,
            max_bytes_per_group=62,
            allowed_widths=(1, 2, 4),
            allowed_dividers=(1,),
            base_rate_hz=None,
            supports_live_reconfigure=True,
            requires_active_tx=True,
            address_alignment_required=False,
            address_range=eff_window,
        )

    def catalog_for(
        self, ecu_identity: Mapping[str, Any] | None = None
    ) -> DynamicSignalCatalog | None:
        if (
            ecu_identity is None
            or not ecu_identity
            or (
                not ecu_identity.get("layout")
                and not ecu_identity.get("ecu_family")
                and not ecu_identity.get("rom_id")
                and not ecu_identity.get("cal_id")
            )
        ):
            return self._load_7mfk_catalog()
        prof = resolve_ncs_watch_layout(ecu_identity)
        if prof is None:
            return None
        if prof.layout == "7mfk":
            return self._load_7mfk_catalog()
        cat = self._layout_catalogs.get(prof.layout)
        if cat is None:
            cat = build_ncs_layout_watch_catalog(prof.layout)
            if cat is None:
                return None
            self._layout_catalogs[prof.layout] = cat
        return cat

    def _infer_plan_window(
        self,
        signals: Sequence[DynamicSignalDef],
        *,
        ecu_identity: Mapping[str, Any] | None,
        ram_window: tuple[int, int] | None,
    ) -> tuple[int, int]:
        if ram_window is not None:
            return (int(ram_window[0]), int(ram_window[1]))
        if ecu_identity is not None:
            return self.ram_window_for(ecu_identity)
        if self._explicit_ram_window is not None:
            return self._explicit_ram_window
        if any(
            sig.origin == "ecu_ram_sid22"
            and _SH7059_RAM_WINDOW[0] <= sig.binding.address < _SH7058_RAM_WINDOW[0]
            for sig in signals
        ):
            return _SH7059_RAM_WINDOW
        return self._current_ram_window()

    def plan(
        self,
        signals: Sequence[DynamicSignalDef],
        *,
        divider: int = 1,
        ecu_identity: Mapping[str, Any] | None = None,
        ram_window: tuple[int, int] | None = None,
    ) -> DynamicWatchPlan:
        eff_window = self._infer_plan_window(
            signals, ecu_identity=ecu_identity, ram_window=ram_window
        )
        built = pack_dynamic_groups(
            signals,
            self.capabilities(ram_window=eff_window),
            divider=divider,
            generation=1,
        )
        if len(self._plan_windows) >= 64:
            self._plan_windows.pop(next(iter(self._plan_windows)))
        self._plan_windows[built] = eff_window
        return built

    @staticmethod
    def expand_byte_addresses(
        plan: DynamicWatchPlan,
        *,
        address_range: tuple[int, int] = _SH7058_RAM_WINDOW,
    ) -> tuple[int, ...]:
        if len(plan.groups) != 1:
            raise ValueError(
                f"Nissan 0x2C Dynamic LID requires exactly 1 group, got {len(plan.groups)}"
            )
        addr_lo, addr_hi = address_range
        addrs: list[int] = []
        for sig in plan.groups[0]:
            if sig.binding.kind != "ram":
                raise ValueError(
                    f"Nissan 0x2C signal {sig.channel.key!r} requires RAM binding, "
                    f"got {sig.binding.kind!r}"
                )
            if sig.binding.width not in (1, 2, 4):
                raise ValueError(
                    f"Nissan 0x2C signal {sig.channel.key!r} width {sig.binding.width} "
                    "not in (1, 2, 4)"
                )
            addr = sig.binding.address
            if addr < addr_lo or (addr + sig.binding.width - 1) > addr_hi:
                raise ValueError(
                    f"Nissan 0x2C signal {sig.channel.key!r} address "
                    f"0x{addr:08X} ({sig.binding.width} B) "
                    f"outside RAM window 0x{addr_lo:08X}..0x{addr_hi:08X}"
                )
            addrs.extend(addr + off for off in range(sig.binding.width))
        if not (1 <= len(addrs) <= 62):
            raise ValueError(
                f"Nissan 0x2C Dynamic LID byte count must be in 1..62, got {len(addrs)}"
            )
        return tuple(addrs)

    @property
    def active_lid(self) -> int:
        return self._active_lid

    @property
    def mode(self) -> str:
        return self._mode

    def _reset_active_state(self, error: str = "") -> None:
        self._active_plan = None
        self._active_lid = self.lid
        self._mode = "0x2c"
        self._confirmed = False
        self._last_error = error

    def _resolve_apply_window(
        self,
        connection: object,
        plan: DynamicWatchPlan,
        explicit: tuple[int, int] | None,
    ) -> tuple[int, int]:
        if explicit is not None:
            return (int(explicit[0]), int(explicit[1]))
        conn_win = getattr(connection, "ram_window", None)
        if (
            isinstance(conn_win, (tuple, list))
            and len(conn_win) == 2
            and isinstance(conn_win[0], int)
            and isinstance(conn_win[1], int)
            and _SH7059_RAM_WINDOW[0] <= conn_win[0] <= conn_win[1] <= _SH7059_RAM_WINDOW[1]
        ):
            return (conn_win[0], conn_win[1])
        plan_win = self._plan_windows.get(plan)
        if plan_win is not None:
            return plan_win
        return self._current_ram_window()

    def apply(
        self,
        connection: object,
        plan: DynamicWatchPlan,
        *,
        ram_window: tuple[int, int] | None = None,
        allow_bench_fallback: bool = True,
    ) -> DynamicWatchStatus:
        define_fn = getattr(connection, "nissan_define_dynamic_lid", None)
        if not callable(define_fn):
            self._reset_active_state(
                "NissanNcsDynamicWatchProvider.apply expects a NissanNcsSession"
            )
            raise TypeError(self._last_error)
        ram_win = self._resolve_apply_window(connection, plan, ram_window)
        try:
            byte_addrs = self.expand_byte_addresses(plan, address_range=ram_win)
        except Exception as exc:
            self._reset_active_state(str(exc))
            raise
        try:
            returned_lid = define_fn(byte_addrs, lid=self.lid, ram_window=ram_win)
        except Exception as exc:
            if allow_bench_fallback and getattr(exc, "nrc", None) == 0x22:
                self._active_lid = self.lid
                self._active_plan = plan
                self._mode = "0x23_fb"
                self._confirmed = True
                self._last_error = ""
                return self.status()
            self._reset_active_state(str(exc))
            raise
        self._active_lid = int(returned_lid) & 0xFF if isinstance(returned_lid, int) else self.lid
        self._active_plan = plan
        self._mode = "0x2c"
        self._confirmed = True
        self._last_error = ""
        return self.status()

    def decode_lid_response(self, payload: bytes | bytearray | memoryview) -> dict[str, Any]:
        plan = self._active_plan
        if plan is None or not plan.groups:
            return {}
        return decode_watch_group_payload(
            plan.groups[0],
            payload,
            start_offset=0,
            key_prefix="watch:",
        )

    def read_sample(
        self,
        connection: object,
        *,
        allow_bench_fallback: bool = True,
    ) -> dict[str, Any]:
        """Read one sample via ``21 <active_lid>`` (or batched ``0x23`` in ``0xFB`` on bench)."""
        plan = self._active_plan
        if plan is None or not plan.groups:
            return {}
        if self._mode == "0x2c":
            read_lid_fn = getattr(connection, "nissan_read_dynamic_lid", None)
            if callable(read_lid_fn):
                try:
                    raw = read_lid_fn(lid=self._active_lid)
                    return self.decode_lid_response(raw)
                except Exception as exc:
                    if not allow_bench_fallback or getattr(exc, "nrc", None) != 0x22:
                        raise
                    self._mode = "0x23_fb"
        spans = [(sig.binding.address, sig.binding.width) for sig in plan.groups[0]]
        read_spans_fn = getattr(connection, "read_memory_spans", None)
        if callable(read_spans_fn):
            chunks = read_spans_fn(spans, allow_engineering_fallback=True)
            return self.decode_lid_response(b"".join(chunks))
        read_mem_fn = getattr(connection, "read_memory_by_address", None)
        if not callable(read_mem_fn):
            raise TypeError("NissanNcsDynamicWatchProvider.read_sample expects a NissanNcsSession")
        buf = bytearray()
        for addr, width in spans:
            buf.extend(read_mem_fn(addr, width, allow_engineering_fallback=True))
        return self.decode_lid_response(buf)

    def clear(self, connection: object) -> DynamicWatchStatus:
        clear_fn = getattr(connection, "nissan_clear_dynamic_lid", None)
        if callable(clear_fn) and self._active_plan is not None and self._mode == "0x2c":
            with contextlib.suppress(Exception):
                clear_fn(lid=self._active_lid)
        self._reset_active_state("")
        self._last_error = ""
        return self.status()

    def status(self) -> DynamicWatchStatus:
        plan = self._active_plan
        if plan is None:
            return DynamicWatchStatus(active=False, confirmed=False, last_error=self._last_error)
        return DynamicWatchStatus(
            active=True,
            confirmed=self._confirmed,
            generation=plan.generation,
            group_count=len(plan.groups),
            signal_keys=plan.signal_keys,
            effective_hz=plan.estimated_rate_hz,
            last_error=self._last_error,
        )


__all__ = [
    "NISSAN_NCS_0X2C_PROVIDER_ID",
    "VQ_WATCH_V3_PROVIDER_ID",
    "NissanNcsDynamicWatchProvider",
    "VqDynamicWatchProvider",
    "load_vq_watch_catalog",
]
