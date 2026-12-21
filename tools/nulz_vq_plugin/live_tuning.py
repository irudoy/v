"""VQ HR Dynamic RamTune (``vq_ramtune_v1``) Live Tuning manager, transport, and provider.

Toolkit-free implementation against ``nulz.sdk`` (Plugin API v1.0) and the
bundled ``live_tuning_protocol`` wire codec.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import hashlib
import math
import queue
import struct
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping, Protocol, runtime_checkable

from nulz.sdk import (
    LiveAllocationItem,
    LiveResourceUsage,
    LiveSyncState,
    LiveTuningError,
    LiveTuningRomMeta,
    LiveTuningStateListener,
    LiveTuningStatus,
    LiveTuningTableMeta,
)

if TYPE_CHECKING:
    from nulz.rom.defs import TableDef
    from nulz.rom.engine import RomSession, Transaction

from .protocols import VQ_DEFAULT_CAN_ID

VQ_LIVE_TUNING_PROVIDER_ID = "vq.ramtune_v1"
VQ_LIVE_TUNING_PROTOCOL = "vq_ramtune_v1"
VQ_LIVE_TUNING_SUPPORTED_ECUS: tuple[str, ...] = (
    "JK08A",
    "JK00A",
    "JK03A",
    "JK03B",
    "1ME3B",
)

DEFAULT_POOL_BASE = 0xFFFF6400
ME3B_POOL_BASE = 0xFFFF1180
_POOL_BASE_BY_ROM: dict[str, int] = {
    "1ME3B": ME3B_POOL_BASE,
}
LTCF_CONFIG_ADDR = 0x000DBF00
ME3B_LTCF_CONFIG_ADDR = 0x00142300
_LTCF_CONFIG_ADDR_BY_ROM: dict[str, int] = {
    "1ME3B": ME3B_LTCF_CONFIG_ADDR,
}
LTCF_MAGIC = b"LTCF"
LTCF_INTEGRITY = b"LT01"

DEFAULT_TIMEOUT_S = 0.5
DEFAULT_MAX_RETRIES = 2

_DEFAULT_MAX_SLOTS = 16
_DEFAULT_MAX_SLOT_LENGTH = 1024
_DEFAULT_STAGING_SIZE = 64
_DEFAULT_UNLOCK_MODE_UNLOCK = 0

_POOL_CAPABILITIES = frozenset(
    {"2d_finisher", "explicit_1d", "explicit_axis", "hooked_implicit_1d"}
)
_SCALAR_CAPABILITIES = frozenset({"direct_scalar", "ms_limiter_shadow"})

_DISCONNECTED = object()


@dataclass(frozen=True)
class VqDirectScalarMeta:
    """VQ RamTune v1 direct scalar or MSCF limiter shadow descriptor."""

    scalar_id: int
    name: str
    rom_addr: int | None
    shadow_off: int
    width: int
    total_bytes: int
    allowed_sub_offs: tuple[int, ...] = (0,)
    reject_zero: bool = False
    requires_mscf: bool = False


@dataclass(frozen=True)
class _VqSlotAllocation:
    """Internal VQ RamTune v1 pool redirect slot state."""

    slot: int
    rom_addr: int
    pool_off: int
    length: int
    flags: int
    gen: int
    table_name: str

    def to_allocation_item(self) -> LiveAllocationItem:
        return LiveAllocationItem(
            item_id=f"slot:{self.slot}",
            table_name=self.table_name,
            rom_addr=self.rom_addr,
            length=self.length,
            state="active",
            detail=f"slot #{self.slot}, pool +0x{self.pool_off:04X}",
            protocol_meta={
                "slot": self.slot,
                "pool_off": self.pool_off,
                "flags": self.flags,
                "gen": self.gen,
            },
        )


def _parse_vq_direct_scalars(
    rom_meta: LiveTuningRomMeta | None,
) -> tuple[VqDirectScalarMeta, ...]:
    if rom_meta is None:
        return ()
    pm = getattr(rom_meta, "protocol_meta", None) or {}
    raw_list = pm.get("direct_scalars") or ()
    out: list[VqDirectScalarMeta] = []
    for item in raw_list:
        if isinstance(item, VqDirectScalarMeta):
            out.append(item)
            continue
        if not isinstance(item, Mapping):
            continue
        rom_addr_raw = item.get("rom_addr")
        width = int(item.get("width", 1))
        total_raw = item.get("total_bytes")
        allowed_raw = item.get("allowed_sub_offs")
        out.append(
            VqDirectScalarMeta(
                scalar_id=int(item["scalar_id"]),
                name=str(item.get("name", "")),
                rom_addr=int(rom_addr_raw) if rom_addr_raw is not None else None,
                shadow_off=int(item.get("shadow_off", 0)),
                width=width,
                total_bytes=int(total_raw) if total_raw is not None else width,
                allowed_sub_offs=(
                    tuple(int(off) for off in allowed_raw)
                    if allowed_raw is not None
                    else (0,)
                ),
                reject_zero=bool(item.get("reject_zero", False)),
                requires_mscf=bool(item.get("requires_mscf", False)),
            )
        )
    return tuple(out)


def _table_vq_fields(
    meta: LiveTuningTableMeta | None,
) -> tuple[str, int | None, int | None, tuple[int, ...], str | None, int | None]:
    if meta is None:
        return ("flash_only", None, None, (), None, None)
    pm = getattr(meta, "protocol_meta", None) or {}
    ctx_sel = getattr(meta, "context_selector", None) or {}
    cap = str(pm.get("capability") or ("flash_only" if not meta.is_live_tunable else meta.mode))
    scalar_id_raw = pm.get("scalar_id")
    sub_off_raw = pm.get("sub_off")
    linked_raw = pm.get("linked_addresses") or ()
    map_slot_raw = ctx_sel.get("active_map_slot")
    return (
        cap,
        int(scalar_id_raw) if scalar_id_raw is not None else None,
        int(sub_off_raw) if sub_off_raw is not None else None,
        tuple(int(addr) for addr in linked_raw),
        meta.axis_mono,
        int(map_slot_raw) if map_slot_raw is not None else None,
    )


# Fallback direct-scalar layout for synthetic ROM definitions that omit
# ``live_tuning.protocol_meta.direct_scalars``; matches the vq_ramtune_v1 wire specification.
_FALLBACK_SCALAR_SPECS: dict[int, VqDirectScalarMeta] = {
    0: VqDirectScalarMeta(
        scalar_id=0,
        name="maf_fuel_k_value",
        rom_addr=0x00009284,
        shadow_off=0x00,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    1: VqDirectScalarMeta(
        scalar_id=1,
        name="maf_scaling_factor",
        rom_addr=0x00008A27,
        shadow_off=0x02,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    2: VqDirectScalarMeta(
        scalar_id=2,
        name="base_fuel_schedule_reference",
        rom_addr=0x00009534,
        shadow_off=0x04,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    3: VqDirectScalarMeta(
        scalar_id=3,
        name="injector_latency_14v",
        rom_addr=0x00008C9E,
        shadow_off=0x06,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    4: VqDirectScalarMeta(
        scalar_id=4,
        name="injector_latency_voltage_slope",
        rom_addr=0x000084F6,
        shadow_off=0x07,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    5: VqDirectScalarMeta(
        scalar_id=5,
        name="injector_min_pulse_precursor",
        rom_addr=0x000094E8,
        shadow_off=0x08,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    6: VqDirectScalarMeta(
        scalar_id=6,
        name="injector_min_pulse_affine_floor",
        rom_addr=0x000091DA,
        shadow_off=0x0A,
        width=2,
        total_bytes=8,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        requires_mscf=False,
    ),
    7: VqDirectScalarMeta(
        scalar_id=7,
        name="rev_limit_fuel_cut",
        rom_addr=None,
        shadow_off=0x00,
        width=2,
        total_bytes=8,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        requires_mscf=True,
    ),
    8: VqDirectScalarMeta(
        scalar_id=8,
        name="rev_limit_throttle_cut",
        rom_addr=None,
        shadow_off=0x10,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(8,),
        reject_zero=False,
        requires_mscf=True,
    ),
}

_FALLBACK_1ME3B_SCALAR_SPECS: dict[int, VqDirectScalarMeta] = {
    0: VqDirectScalarMeta(
        scalar_id=0,
        name="maf_fuel_k_value",
        rom_addr=0x00009170,
        shadow_off=0x00,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    1: VqDirectScalarMeta(
        scalar_id=1,
        name="maf_scaling_factor",
        rom_addr=0x00008965,
        shadow_off=0x02,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    2: VqDirectScalarMeta(
        scalar_id=2,
        name="base_fuel_schedule_reference",
        rom_addr=0x000094D4,
        shadow_off=0x04,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=True,
        requires_mscf=False,
    ),
    3: VqDirectScalarMeta(
        scalar_id=3,
        name="injector_latency_14v",
        rom_addr=0x00008B79,
        shadow_off=0x06,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    4: VqDirectScalarMeta(
        scalar_id=4,
        name="injector_latency_voltage_slope",
        rom_addr=0x00008493,
        shadow_off=0x07,
        width=1,
        total_bytes=1,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    5: VqDirectScalarMeta(
        scalar_id=5,
        name="injector_min_pulse_precursor",
        rom_addr=0x00009492,
        shadow_off=0x08,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=False,
    ),
    6: VqDirectScalarMeta(
        scalar_id=6,
        name="injector_min_pulse_affine_floor",
        rom_addr=0x00009096,
        shadow_off=0x0A,
        width=2,
        total_bytes=8,
        allowed_sub_offs=(0, 2, 4, 6),
        reject_zero=False,
        requires_mscf=False,
    ),
    7: VqDirectScalarMeta(
        scalar_id=7,
        name="rev_limit_fuel_cut_caps",
        rom_addr=None,
        shadow_off=0x00,
        width=2,
        total_bytes=4,
        allowed_sub_offs=(0, 2),
        reject_zero=False,
        requires_mscf=True,
    ),
    8: VqDirectScalarMeta(
        scalar_id=8,
        name="rev_limit_throttle_cut",
        rom_addr=None,
        shadow_off=0x28,
        width=2,
        total_bytes=2,
        allowed_sub_offs=(0,),
        reject_zero=False,
        requires_mscf=True,
    ),
    9: VqDirectScalarMeta(
        scalar_id=9,
        name="rev_limit_fuel_cut_curves",
        rom_addr=None,
        shadow_off=0x04,
        width=2,
        total_bytes=32,
        allowed_sub_offs=tuple(range(0, 32, 2)),
        reject_zero=False,
        requires_mscf=True,
    ),
}

_FALLBACK_SCALAR_SPECS_BY_ROM: dict[str, dict[int, VqDirectScalarMeta]] = {
    "1ME3B": _FALLBACK_1ME3B_SCALAR_SPECS,
}


def _import_live_tuning_protocol() -> Any:
    """Resolve the bundled ``live_tuning_protocol`` module in zip, dir, or repo mode."""
    try:
        from . import live_tuning_protocol as ltp  # type: ignore[attr-defined]

        return ltp
    except ImportError:
        pass
    try:
        import live_tuning_protocol as ltp  # type: ignore[import-not-found]

        return ltp
    except ImportError:
        pass
    try:
        from tools.logs import live_tuning_protocol as ltp  # type: ignore[import-not-found]

        return ltp
    except ImportError as exc:
        raise RuntimeError(
            "live_tuning_protocol module is not bundled or installed; "
            "rebuild the nulz.vq plugin archive"
        ) from exc


class LiveTuningTransportError(RuntimeError):
    """Base error for VQ HR Live Tuning CAN transport failures."""


class LiveTuningTimeoutError(LiveTuningTransportError, TimeoutError):
    """Raised when the ECU does not reply on ``base + 0x0E`` within the timeout."""


class LiveTuningProtocolError(LiveTuningTransportError):
    """Raised on malformed responses, CRC errors, or unexpected ECU error statuses."""


def default_session_key_for_fingerprint(fingerprint: int) -> int:
    """Derive the deterministic non-zero 32-bit session key from a build fingerprint."""
    if type(fingerprint) is not int or not (0 <= fingerprint <= 0xFFFFFFFF):
        raise ValueError(f"build fingerprint must be u32, got {fingerprint!r}")
    digest = hashlib.sha256(
        b"VQ-LIVE-TUNING-KEY-V1:" + struct.pack(">I", fingerprint)
    ).digest()
    key = int.from_bytes(digest[:4], "big")
    return key if key != 0 else 0xA55A5AA5


@runtime_checkable
class LiveTuningTransportProvider(Protocol):
    """Protocol implemented by CAN or simulated ``vq_ramtune_v1`` transports."""

    def hello(self, page: int) -> Any:
        ...

    def unlock(self, key: int, mode: int = _DEFAULT_UNLOCK_MODE_UNLOCK) -> int:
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


def _status_name(ltp: Any, code: int) -> str:
    try:
        return str(ltp.Status(code).name)
    except ValueError:
        return f"STATUS_{code}"


def _status_or_none(ltp: Any, code: int) -> Any:
    try:
        return ltp.Status(code)
    except ValueError:
        return None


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


def _extract_rom_ltcf_fingerprint(
    image: bytes | bytearray,
    *,
    config_addr: int = LTCF_CONFIG_ADDR,
) -> int | None:
    """Return the 32-bit ``LTCF v1`` build fingerprint embedded in ``image``, if present."""
    if config_addr < 0 or len(image) < config_addr + 0x18:
        return None
    if image[config_addr : config_addr + 4] != LTCF_MAGIC:
        return None
    if image[config_addr + 0x14 : config_addr + 0x18] != LTCF_INTEGRITY:
        return None
    (fingerprint,) = struct.unpack_from(">I", image, config_addr + 0x0C)
    return fingerprint if fingerprint != 0 else None


class VqLiveTuningTransport:
    """Lockstep ``base+0x0F -> base+0x0E`` CAN transport for VQ HR Dynamic RamTune."""

    def __init__(
        self,
        controller: Any,
        base_can_id: int | None = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError(f"timeout_s must be positive, got {timeout_s!r}")
        if max_retries < 0:
            raise ValueError(f"max_retries must be non-negative, got {max_retries!r}")

        ltp = _import_live_tuning_protocol()
        self._ltp = ltp

        if base_can_id is not None:
            if isinstance(base_can_id, bool):
                raise ValueError(f"base_can_id must be int, got {base_can_id!r}")
            eff_base = int(base_can_id)
        else:
            model = getattr(controller, "model", None)
            model_can_id = getattr(model, "can_id", None)
            eff_base = (
                int(model_can_id)
                if isinstance(model_can_id, int) and not isinstance(model_can_id, bool)
                else VQ_DEFAULT_CAN_ID
            )

        self._base_can_id: int = eff_base
        self._rx_arb_id: int = ltp.response_can_id(eff_base)
        self._tx_arb_id: int = ltp.control_can_id(eff_base)
        self._controller = controller
        self._timeout_s = float(timeout_s)
        self._max_retries = int(max_retries)
        self._io_lock = threading.RLock()
        self._rx_queue: queue.Queue[bytes | object] = queue.Queue(maxsize=64)
        self._awaiting_rx = False
        self._closed = False
        self._read_nonce = 0

        if hasattr(controller, "add_can_rx_listener"):
            controller.add_can_rx_listener(self._rx_arb_id, self._on_can_rx)
        if hasattr(controller, "add_bus_lifecycle_listener"):
            controller.add_bus_lifecycle_listener(self._on_lifecycle)

    @property
    def base_can_id(self) -> int:
        return self._base_can_id

    @property
    def control_id(self) -> int:
        return self._tx_arb_id

    @property
    def tx_arb_id(self) -> int:
        return self._tx_arb_id

    @property
    def response_id(self) -> int:
        return self._rx_arb_id

    @property
    def rx_arb_id(self) -> int:
        return self._rx_arb_id

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Detach RX/lifecycle listeners and wake any in-flight wait."""
        if self._closed:
            return
        self._closed = True
        if hasattr(self._controller, "remove_can_rx_listener"):
            self._controller.remove_can_rx_listener(self._on_can_rx)
        if hasattr(self._controller, "remove_bus_lifecycle_listener"):
            self._controller.remove_bus_lifecycle_listener(self._on_lifecycle)
        self._push_rx(_DISCONNECTED)

    def __enter__(self) -> VqLiveTuningTransport:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        self.close()

    def _push_rx(self, item: bytes | object) -> None:
        try:
            self._rx_queue.put_nowait(item)
        except queue.Full:
            try:
                self._rx_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._rx_queue.put_nowait(item)
            except queue.Full:
                pass

    def _drain_rx(self) -> None:
        while True:
            try:
                self._rx_queue.get_nowait()
            except queue.Empty:
                return

    def _on_can_rx(self, arb_id: int, data: bytes) -> None:
        if self._closed:
            return
        if arb_id != self._rx_arb_id or len(data) != 8:
            return
        self._push_rx(bytes(data))

    def _on_lifecycle(self, event_name: str) -> None:
        if event_name == "disconnected" and self._awaiting_rx:
            self._push_rx(_DISCONNECTED)

    def _submit_frame(self, frame: bytes) -> bool:
        return bool(
            self._controller.send_can_frame(
                self._tx_arb_id,
                bytes(frame),
                command="live_tuning",
            )
        )

    def _next_read_nonce(self) -> int:
        nonce = self._read_nonce
        self._read_nonce = (self._read_nonce + 1) & 0xFF
        return nonce

    def _wait_for_response(
        self,
        opcode: Any,
        deadline: float,
        *,
        expected_seq: int | None,
        can_retry: bool,
    ) -> tuple[Any | None, bytes | None, LiveTuningTransportError | None]:
        """Wait until ``deadline`` for a matching reply frame."""
        ltp = self._ltp
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return (
                    None,
                    None,
                    LiveTuningTimeoutError(
                        f"timed out waiting for {opcode.name} response on 0x{self._rx_arb_id:03X}"
                    ),
                )
            try:
                item = self._rx_queue.get(timeout=remaining)
            except queue.Empty:
                return (
                    None,
                    None,
                    LiveTuningTimeoutError(
                        f"timed out waiting for {opcode.name} response on 0x{self._rx_arb_id:03X}"
                    ),
                )
            if item is _DISCONNECTED:
                raise LiveTuningTransportError(
                    f"CAN bus disconnected while awaiting {opcode.name} response"
                )
            try:
                resp_op, status_raw, data4, crc_ok = ltp.decode_response(
                    item  # type: ignore[arg-type]
                )
            except ValueError:
                continue
            if resp_op != int(opcode):
                continue
            if not crc_ok:
                err = LiveTuningProtocolError(
                    f"CRC mismatch on 0x{self._rx_arb_id:03X} response for {opcode.name}"
                )
                if can_retry:
                    return None, None, err
                raise err
            try:
                status = ltp.Status(status_raw)
            except ValueError as exc:
                raise LiveTuningProtocolError(
                    f"unknown live tuning status {status_raw:#04x} for {opcode.name}"
                ) from exc
            if status == ltp.Status.ERR_CRC and can_retry:
                return (
                    None,
                    None,
                    LiveTuningProtocolError(
                        f"ECU reported ERR_CRC for {opcode.name}"
                    ),
                )
            if expected_seq is not None and status == ltp.Status.OK:
                if ltp.parse_seq_response(data4) != (expected_seq & 0xFF):
                    continue
            return status, data4, None

    def _transact(
        self,
        opcode: Any,
        request_frame: bytes,
        *,
        idempotent: bool = False,
        expected_seq: int | None = None,
    ) -> tuple[Any, bytes]:
        with self._io_lock:
            if self._closed:
                raise LiveTuningTransportError("live tuning transport is closed")
            attempts = (1 + self._max_retries) if idempotent else 1
            last_error: LiveTuningTransportError | None = None
            for attempt in range(attempts):
                can_retry = idempotent and (attempt + 1 < attempts)
                self._drain_rx()
                self._awaiting_rx = True
                try:
                    if not self._submit_frame(request_frame):
                        raise LiveTuningTransportError(
                            "CAN transmit rejected or active/ACK bus not connected"
                        )
                    status, data4, err = self._wait_for_response(
                        opcode,
                        time.monotonic() + self._timeout_s,
                        expected_seq=expected_seq,
                        can_retry=can_retry,
                    )
                    if status is not None and data4 is not None:
                        return status, data4
                    assert err is not None
                    last_error = err
                    if (
                        can_retry
                        and expected_seq is None
                        and isinstance(err, LiveTuningTimeoutError)
                    ):
                        # Quiet-bus drain window for non-seq opcodes (LT_READ, LT_HELLO):
                        # capture a late matching reply before transmitting a retry so
                        # we do not induce lockstep phase-slip on the next request.
                        quiet_s = min(0.06, self._timeout_s * 0.25)
                        q_status, q_data4, q_err = self._wait_for_response(
                            opcode,
                            time.monotonic() + quiet_s,
                            expected_seq=None,
                            can_retry=True,
                        )
                        if q_status is not None and q_data4 is not None:
                            return q_status, q_data4
                        if q_err is not None and not isinstance(
                            q_err, LiveTuningTimeoutError
                        ):
                            last_error = q_err
                        self._drain_rx()
                finally:
                    self._awaiting_rx = False
            assert last_error is not None
            raise last_error

    def _stream_payload(
        self,
        pool_off: int,
        data: bytes,
        *,
        stream_mode: int,
        commit_mode: int,
        commit_slot: int,
    ) -> int:
        ltp = self._ltp
        raw = bytes(data)
        if not raw:
            raise ValueError("stream payload cannot be empty")
        with self._io_lock:
            status, _ = self._transact(
                ltp.Opcode.LT_STREAM_SET,
                ltp.build_stream_set(pool_off, len(raw), mode=stream_mode),
                idempotent=False,
            )
            if status != ltp.Status.OK:
                return status

            running_crc = 0xFFFF
            for idx, pos in enumerate(range(0, len(raw), 4)):
                chunk = raw[pos : pos + 4]
                seq = idx & 0xFF
                running_crc = ltp.crc16_ccitt_false_update(running_crc, chunk)
                status, _ = self._transact(
                    ltp.Opcode.LT_STREAM_DATA,
                    ltp.build_stream_data(seq, chunk),
                    idempotent=False,
                    expected_seq=seq,
                )
                if status != ltp.Status.OK:
                    return status

            status, _ = self._transact(
                ltp.Opcode.LT_STREAM_COMMIT,
                ltp.build_stream_commit(
                    running_crc,
                    slot=commit_slot,
                    commit_mode=commit_mode,
                ),
                idempotent=False,
            )
            return status

    def hello(self, page: int = 0) -> Any:
        """Query read-only ECU Live Tuning capabilities/state (page 0, 1, or 2)."""
        ltp = self._ltp
        if page not in (0, 1, 2):
            raise ValueError(f"LT_HELLO page must be 0, 1, or 2, got {page!r}")
        status, data4 = self._transact(
            ltp.Opcode.LT_HELLO,
            ltp.build_hello(page),
            idempotent=True,
        )
        if status != ltp.Status.OK:
            raise LiveTuningProtocolError(
                f"LT_HELLO(page={page}) failed with status {status.name} ({int(status)})"
            )
        if page == 0:
            return ltp.parse_hello_page0(data4)
        if page == 1:
            return ltp.parse_hello_page1(data4)
        return ltp.parse_hello_page2(data4)

    def unlock(self, key: int, mode: int = _DEFAULT_UNLOCK_MODE_UNLOCK) -> int:
        """Unlock mutating opcodes (``mode=0``) or lock while keeping RAM overlays (``mode=1``)."""
        ltp = self._ltp
        status, _ = self._transact(
            ltp.Opcode.LT_UNLOCK,
            ltp.build_unlock(key, mode),
            idempotent=False,
        )
        return status

    def revert_all(self) -> int:
        """Atomically revert all redirected tables, direct scalars, and limiters to Flash."""
        ltp = self._ltp
        status, _ = self._transact(
            ltp.Opcode.LT_REVERT_ALL,
            ltp.build_revert_all(),
            idempotent=False,
        )
        return status

    def map_slot(
        self,
        slot: int,
        rom_addr: int,
        pool_off: int,
        length: int,
        flags: int = 0,
        initial_bytes: bytes | None = None,
    ) -> int:
        """Map ``rom_addr`` into ``slot`` at ``pool_off``, populating from Flash or ``initial_bytes``."""
        ltp = self._ltp
        with self._io_lock:
            if initial_bytes is None:
                prep_flags = int(flags) | ltp.MAP_FLAG_COPY_FLASH
                status, _ = self._transact(
                    ltp.Opcode.LT_MAP_PREP,
                    ltp.build_map_prep(slot, rom_addr, prep_flags),
                    idempotent=False,
                )
                if status != ltp.Status.OK:
                    return status
                status, _ = self._transact(
                    ltp.Opcode.LT_MAP_COMMIT,
                    ltp.build_map_commit(slot, pool_off, length),
                    idempotent=False,
                )
                return status

            payload = bytes(initial_bytes)
            if len(payload) != length:
                raise ValueError(
                    f"initial_bytes length {len(payload)} does not match slot length {length}"
                )
            st = self._stream_payload(
                pool_off,
                payload,
                stream_mode=ltp.STREAM_MODE_INACTIVE_POOL,
                commit_mode=ltp.COMMIT_MODE_VERIFY_ONLY,
                commit_slot=ltp.SLOT_NONE,
            )
            if st != ltp.Status.OK:
                return st

            prep_flags = int(flags) & ~ltp.MAP_FLAG_COPY_FLASH
            status, _ = self._transact(
                ltp.Opcode.LT_MAP_PREP,
                ltp.build_map_prep(slot, rom_addr, prep_flags),
                idempotent=False,
            )
            if status != ltp.Status.OK:
                return status
            status, _ = self._transact(
                ltp.Opcode.LT_MAP_COMMIT,
                ltp.build_map_commit(slot, pool_off, length),
                idempotent=False,
            )
            return status

    def unmap_slot(self, slot: int) -> int:
        """Unmap an active redirect slot, returning reads of its ROM address to Flash."""
        ltp = self._ltp
        status, _ = self._transact(
            ltp.Opcode.LT_UNMAP,
            ltp.build_unmap(slot),
            idempotent=False,
        )
        return status

    def write_small(self, pool_off: int, data: bytes, seq: int = 0) -> int:
        """Atomically write 1 or 2 bytes into the live RAM pool via ``LT_WRITE_SMALL``."""
        ltp = self._ltp
        raw = bytes(data)
        width = len(raw)
        if width not in (1, 2):
            raise ValueError(f"write_small requires 1 or 2 bytes, got {width}")
        value = raw[0] if width == 1 else int.from_bytes(raw, "big")
        seq8 = int(seq) & 0xFF
        status, _ = self._transact(
            ltp.Opcode.LT_WRITE_SMALL,
            ltp.build_write_small(pool_off, value, width=width, seq=seq8),
            idempotent=True,
            expected_seq=seq8,
        )
        return status

    def write_staging(self, slot: int, pool_off: int, data: bytes) -> int:
        """Atomically patch up to 64 bytes of ``slot`` via staging stream commit."""
        ltp = self._ltp
        return self._stream_payload(
            pool_off,
            data,
            stream_mode=ltp.STREAM_MODE_STAGING,
            commit_mode=ltp.COMMIT_MODE_STAGING,
            commit_slot=slot,
        )

    def write_ping_pong(self, slot: int, new_pool_off: int, data: bytes) -> int:
        """Stream a full replacement table into an inactive pool span and atomically swap ``slot``."""
        ltp = self._ltp
        return self._stream_payload(
            new_pool_off,
            data,
            stream_mode=ltp.STREAM_MODE_INACTIVE_POOL,
            commit_mode=ltp.COMMIT_MODE_PING_PONG,
            commit_slot=slot,
        )

    def scalar_set(self, scalar_id: int, sub_off: int, data: bytes, seq: int = 0) -> int:
        """Atomically write 1 or 2 bytes to a direct scalar or Map Switching limiter shadow."""
        ltp = self._ltp
        raw = bytes(data)
        width = len(raw)
        if width not in (1, 2):
            raise ValueError(f"scalar_set requires 1 or 2 bytes, got {width}")
        value = raw[0] if width == 1 else int.from_bytes(raw, "big")
        seq7 = int(seq) & 0x7F
        status, _ = self._transact(
            ltp.Opcode.LT_SCALAR_SET,
            ltp.build_scalar_set(scalar_id, sub_off, value, width=width, seq=seq7),
            idempotent=True,
            expected_seq=seq7,
        )
        return status

    def scalar_revert(self, scalar_id: int) -> int:
        """Revert one direct/limiter scalar (or ``0xFF`` for all) back to Flash."""
        ltp = self._ltp
        status, _ = self._transact(
            ltp.Opcode.LT_SCALAR_REVERT,
            ltp.build_scalar_revert(scalar_id),
            idempotent=False,
        )
        return status

    def read_bytes(self, region: int, offset: int, length: int) -> bytes:
        """Read ``length`` bytes from ``region`` starting at ``offset`` in 1..4-byte chunks."""
        ltp = self._ltp
        if length < 0:
            raise ValueError(f"read length must be non-negative, got {length}")
        if length == 0:
            return b""
        out = bytearray()
        with self._io_lock:
            pos = 0
            while pos < length:
                chunk_len = min(4, length - pos)
                nonce = self._next_read_nonce()
                status, data4 = self._transact(
                    ltp.Opcode.LT_READ,
                    ltp.build_read(region, offset + pos, chunk_len, seq=nonce),
                    idempotent=True,
                )
                if status != ltp.Status.OK:
                    raise LiveTuningProtocolError(
                        f"LT_READ(region={region}, offset={offset + pos}, len={chunk_len}) "
                        f"failed with status {status.name} ({int(status)})"
                    )
                out.extend(ltp.parse_read_response(data4, chunk_len))
                pos += chunk_len
        return bytes(out)

    def discover_slots(self) -> list[tuple[int, int, int, int, int, int]]:
        """Read redirect table + metadata (region 3, 192 B) and return active slot tuples.

        Each tuple is ``(slot, rom_addr, ram_addr, length, flags, gen)``.
        """
        ltp = self._ltp
        redirect_table_bytes = ltp.MAX_SLOTS * 8
        redirect_total_bytes = redirect_table_bytes + (ltp.MAX_SLOTS * 4)
        raw = self.read_bytes(ltp.READ_REGION_REDIRECT_TABLE, 0, redirect_total_bytes)
        active: list[tuple[int, int, int, int, int, int]] = []
        for slot in range(ltp.MAX_SLOTS):
            rom_addr, ram_addr = ltp.parse_redirect_entry(raw[slot * 8 : slot * 8 + 8])
            if rom_addr == 0:
                continue
            length, flags, gen = ltp.parse_redirect_meta(
                raw[redirect_table_bytes + slot * 4 : redirect_table_bytes + slot * 4 + 4]
            )
            active.append((slot, rom_addr, ram_addr, length, flags, gen))
        return active

    @staticmethod
    def default_session_key_for_fingerprint(fingerprint: int) -> int:
        return default_session_key_for_fingerprint(fingerprint)


class VqLiveTuningManager:
    """Fail-closed coordinator binding ``RomSession`` edits to live ECU RAM."""

    def __init__(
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

        rom_meta: LiveTuningRomMeta | None = getattr(
            session.definition, "live_tuning", None
        )
        self._rom_meta: LiveTuningRomMeta | None = rom_meta
        pm: Mapping[str, Any] = (
            getattr(rom_meta, "protocol_meta", None) or {}
            if rom_meta is not None
            else {}
        )
        self._rom_scalar_specs: dict[int, VqDirectScalarMeta] = {
            spec.scalar_id: spec for spec in _parse_vq_direct_scalars(rom_meta)
        }
        default_pool_base = _POOL_BASE_BY_ROM.get(
            self._rom_xmlid(), DEFAULT_POOL_BASE
        )
        pm_pool_base = int(pm.get("pool_base") or 0)
        self._pool_base: int = (
            pool_base
            if pool_base is not None
            else (pm_pool_base if pm_pool_base != 0 else default_pool_base)
        )
        self._pool_size: int = int(pm.get("pool_size") or 0)
        self._max_slots: int = int(pm.get("max_slots") or ltp.MAX_SLOTS)
        self._max_slot_length: int = int(
            pm.get("max_slot_length") or ltp.MAX_SLOT_LENGTH
        )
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
        try:
            self._state_listeners.remove(listener)
        except ValueError:
            pass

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

    def table_state(self, table_or_id: str | TableDef) -> LiveSyncState:
        """Aggregate sync state across every byte of a table (by ``TableDef`` or ID) and its ROM axes."""
        tbl: TableDef = (
            self._session.table(table_or_id)
            if isinstance(table_or_id, str)
            else table_or_id
        )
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

    def is_table_mapped(self, table_or_id: str | TableDef) -> bool:
        """Return True only when every address of ``table_or_id`` has an active redirect slot."""
        tbl: TableDef = (
            self._session.table(table_or_id)
            if isinstance(table_or_id, str)
            else table_or_id
        )
        return all(addr in self._slot_by_rom_addr for addr in tbl.all_addresses)

    def close(self) -> None:
        """Unsubscribe from ``RomSession`` transaction listeners and release owned transport."""
        self._session.remove_transaction_listener(self._on_transaction)
        self._armed = False
        if self._owns_transport and hasattr(self._provider, "close"):
            try:
                self._provider.close()
            except Exception:
                pass

    def __enter__(self) -> VqLiveTuningManager:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        self.close()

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
            meta: LiveTuningTableMeta = (
                getattr(tbl, "live_tuning", None) or LiveTuningTableMeta()
            )
            (
                cap,
                scalar_id,
                sub_off,
                linked_addresses,
                axis_mono,
                map_slot,
            ) = _table_vq_fields(meta)
            prefer = tbl.bit_mask is None
            if getattr(tbl, "is_multi_segment_switch", False) and getattr(
                tbl, "switch_regions", None
            ):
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
                    _register(reg, prefer=prefer)
                continue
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
                _register(reg, prefer=prefer)
                if (
                    cap == "ms_limiter_shadow"
                    and scalar_id is not None
                    and self._is_mscf_scalar_id(scalar_id)
                ):
                    ms_offsets.update(range(base_addr, base_addr + tbl.byte_length))
                    if map_slot is not None and (
                        (scalar_id, map_slot) not in ms_by_key or prefer
                    ):
                        ms_by_key[(scalar_id, map_slot)] = reg

            for ax in (tbl.x_axis, tbl.y_axis):
                if (
                    ax is None
                    or ax.kind != "rom"
                    or ax.address is None
                    or ax.byte_length <= 0
                ):
                    continue
                ax_meta: LiveTuningTableMeta = (
                    getattr(ax, "live_tuning", None) or LiveTuningTableMeta()
                )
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

    def _rom_xmlid(self) -> str:
        rom_id = getattr(self._session.definition, "rom_id", None)
        return str(getattr(rom_id, "xmlid", "") or "").upper()

    def _fallback_scalar_specs(self) -> dict[int, VqDirectScalarMeta]:
        return _FALLBACK_SCALAR_SPECS_BY_ROM.get(
            self._rom_xmlid(), _FALLBACK_SCALAR_SPECS
        )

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

    # ------------------------------------------------------------------
    # Readback verification
    # ------------------------------------------------------------------

    def readback_verify_all(self) -> bool:
        """Verify every mapped pool slot and synced scalar against ``session.working``."""
        ltp = self._ltp
        all_ok = True
        errors: list[str] = []

        for alloc in self.active_slots:
            expected = bytes(
                self._session.working[alloc.rom_addr : alloc.rom_addr + alloc.length]
            )
            try:
                actual = self._provider.read_bytes(
                    ltp.READ_REGION_POOL, alloc.pool_off, alloc.length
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
                        self._cell_states.get(pos)
                        in (LiveSyncState.PENDING, LiveSyncState.FAILED)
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
                ltp.READ_REGION_MS_LIMITERS
                if spec.requires_mscf
                else ltp.READ_REGION_SCALARS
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

    def _sync_scalar_region(self, owner: _OwnedRegion, offsets: list[int]) -> None:
        ltp = self._ltp
        assert owner.scalar_id is not None
        spec = self._scalar_spec(owner.scalar_id)
        assert spec is not None
        base_sub = owner.sub_off if owner.sub_off is not None else 0
        elem_rels = sorted(
            {((pos - owner.rom_addr) // spec.width) * spec.width for pos in offsets}
        )
        region = (
            ltp.READ_REGION_MS_LIMITERS
            if spec.requires_mscf
            else ltp.READ_REGION_SCALARS
        )

        for elem_rel in elem_rels:
            rom_off = owner.rom_addr + elem_rel
            wire_sub = base_sub + elem_rel
            data = bytes(self._session.working[rom_off : rom_off + spec.width])
            st = self._provider.scalar_set(
                owner.scalar_id, wire_sub, data, self._next_seq7()
            )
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

    def _sync_axis_region(self, owner: _OwnedRegion) -> None:
        ltp = self._ltp
        alloc, _newly_mapped = self._ensure_mapped(owner)
        axis_bytes = bytes(
            self._session.working[owner.rom_addr : owner.rom_addr + owner.byte_length]
        )

        if len(axis_bytes) <= self._staging_size:
            st = self._provider.write_staging(alloc.slot, alloc.pool_off, axis_bytes)
            if st != ltp.Status.OK:
                for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"Staging axis update failed for {owner.table_name}: "
                    f"{_status_name(ltp, st)}.",
                    status=_status_or_none(ltp, st),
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
            if st != ltp.Status.OK:
                for p in range(owner.rom_addr, owner.rom_addr + owner.byte_length):
                    self._cell_states[p] = LiveSyncState.FAILED
                raise LiveTuningError(
                    f"Ping-pong axis update failed for {owner.table_name}: "
                    f"{_status_name(ltp, st)}.",
                    status=_status_or_none(ltp, st),
                )
            next_gen = (alloc.gen + 1) & 0xFF
            self._slot_gen_cache[alloc.slot] = next_gen
            alloc = _VqSlotAllocation(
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
            ltp.READ_REGION_POOL, verify_off, owner.byte_length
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
        alloc: _VqSlotAllocation,
        rel_offsets: list[int],
    ) -> None:
        ltp = self._ltp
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
                if st != ltp.Status.OK:
                    for rel in unique_rel:
                        self._cell_states[owner.rom_addr + rel] = LiveSyncState.FAILED
                    raise LiveTuningError(
                        f"Ping-pong write failed on {owner.table_name}: "
                        f"{_status_name(ltp, st)}.",
                        status=_status_or_none(ltp, st),
                    )
                next_gen = (alloc.gen + 1) & 0xFF
                self._slot_gen_cache[alloc.slot] = next_gen
                alloc = _VqSlotAllocation(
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
                    ltp.READ_REGION_POOL, new_off, owner.byte_length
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
                    st = self._provider.write_staging(
                        alloc.slot, pool_off + chunk_off, chunk
                    )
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

    def _mark_run_failed(self, base_addr: int, start_rel: int, end_rel: int) -> None:
        for rel in range(start_rel, end_rel):
            self._cell_states[base_addr + rel] = LiveSyncState.FAILED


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

    def supports_rom(self, rom_def: Any) -> bool:
        """Return True when ``rom_def`` declares the ``vq_ramtune_v1`` live-tuning protocol."""
        return (
            getattr(getattr(rom_def, "live_tuning", None), "protocol", "")
            == VQ_LIVE_TUNING_PROTOCOL
        )

    def create_transport(
        self,
        controller: Any,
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

    def create_manager(
        self,
        session: Any,
        controller: Any,
        *,
        base_can_id: int | None = None,
        transport: Any = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
        expected_fingerprint: int | None = None,
        pool_base: int | None = None,
        initial_active_map_slot: int | None = None,
        **kwargs: Any,
    ) -> VqLiveTuningManager:
        """Create a ``VqLiveTuningManager`` wired to ``session`` and ``controller``."""
        del kwargs
        if transport is not None:
            eff_transport = transport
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

    def read_live_table(self, connection: Any, table_id: str) -> bytes:
        """Read a live table through a bound live-tuning session object."""
        if hasattr(connection, "read_live_table"):
            return bytes(connection.read_live_table(table_id))
        raise NotImplementedError(
            "bind a VqLiveTuningManager via create_manager(session, controller) "
            "to read tables by table_id"
        )

    def write_live_table(
        self,
        connection: Any,
        table_id: str,
        payload: bytes,
        *,
        confirmed: bool = False,
    ) -> bool:
        """Write a live table through a bound live-tuning session object (fail-closed)."""
        if not confirmed:
            return False
        if hasattr(connection, "write_live_table"):
            return bool(connection.write_live_table(table_id, payload, confirmed=True))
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
    "LiveTuningProtocolError",
    "LiveTuningTimeoutError",
    "LiveTuningTransportError",
    "LiveTuningTransportProvider",
    "VQ_LIVE_TUNING_PROTOCOL",
    "VQ_LIVE_TUNING_PROVIDER_ID",
    "VQ_LIVE_TUNING_SUPPORTED_ECUS",
    "VqLiveTuningManager",
    "VqLiveTuningProvider",
    "VqLiveTuningTransport",
    "default_session_key_for_fingerprint",
]
