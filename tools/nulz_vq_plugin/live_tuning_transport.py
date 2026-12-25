"""Lockstep ``base+0x0F -> base+0x0E`` CAN transport for VQ HR Dynamic RamTune."""

from __future__ import annotations

import contextlib
import queue
import sys
import threading
import time
from typing import TYPE_CHECKING, Self

from .live_tuning_types import (
    _DEFAULT_UNLOCK_MODE_UNLOCK,
    _DISCONNECTED,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_S,
    LiveTuningProtocolError,
    LiveTuningTimeoutError,
    LiveTuningTransportError,
    _import_live_tuning_protocol,
    default_session_key_for_fingerprint,
)
from .protocols import VQ_DEFAULT_CAN_ID

if TYPE_CHECKING:
    from types import TracebackType

    from tools.protocols.live_tuning_protocol import Opcode, Status

    from .live_tuning_types import CanController, HelloPage

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
    sys.modules.get(
        f"{__package__}.protocols" if (__package__ is not None and __package__) else "protocols"
    ),
)


class VqLiveTuningTransport:
    """Lockstep ``base+0x0F -> base+0x0E`` CAN transport for VQ HR Dynamic RamTune."""

    def __init__(
        self,
        controller: CanController,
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

        add_rx = getattr(controller, "add_can_rx_listener", None)
        if callable(add_rx):
            add_rx(self._rx_arb_id, self._on_can_rx)
        add_lc = getattr(controller, "add_bus_lifecycle_listener", None)
        if callable(add_lc):
            add_lc(self._on_lifecycle)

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
        remove_rx = getattr(self._controller, "remove_can_rx_listener", None)
        if callable(remove_rx):
            remove_rx(self._on_can_rx)
        remove_lc = getattr(self._controller, "remove_bus_lifecycle_listener", None)
        if callable(remove_lc):
            remove_lc(self._on_lifecycle)
        self._push_rx(_DISCONNECTED)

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

    def _push_rx(self, item: bytes | object) -> None:
        try:
            self._rx_queue.put_nowait(item)
        except queue.Full:
            with contextlib.suppress(queue.Empty):
                self._rx_queue.get_nowait()
            with contextlib.suppress(queue.Full):
                self._rx_queue.put_nowait(item)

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

    def _decode_wait_item(
        self,
        item: bytes | object,
        opcode: Opcode,
        *,
        expected_seq: int | None,
        can_retry: bool,
    ) -> tuple[bool, Status | None, bytes | None, LiveTuningTransportError | None]:
        ltp = self._ltp
        if item is _DISCONNECTED:
            raise LiveTuningTransportError(
                f"CAN bus disconnected while awaiting {opcode.name} response"
            )
        if not isinstance(item, bytes):
            return False, None, None, None
        try:
            resp_op, status_raw, data4, crc_ok = ltp.decode_response(item)
        except ValueError:
            resp_op = -1
            status_raw = 0
            data4 = b""
            crc_ok = False
        if resp_op != int(opcode):
            return False, None, None, None
        if not crc_ok:
            err = LiveTuningProtocolError(
                f"CRC mismatch on 0x{self._rx_arb_id:03X} response for {opcode.name}"
            )
            if can_retry:
                return True, None, None, err
            raise err
        try:
            status = ltp.Status(status_raw)
        except ValueError as exc:
            raise LiveTuningProtocolError(
                f"unknown live tuning status {status_raw:#04x} for {opcode.name}"
            ) from exc
        if status == ltp.Status.ERR_CRC and can_retry:
            return (
                True,
                None,
                None,
                LiveTuningProtocolError(f"ECU reported ERR_CRC for {opcode.name}"),
            )
        if (
            expected_seq is not None
            and status == ltp.Status.OK
            and ltp.parse_seq_response(data4) != (expected_seq & 0xFF)
        ):
            return False, None, None, None
        return True, status, data4, None

    def _wait_for_response(
        self,
        opcode: Opcode,
        deadline: float,
        *,
        expected_seq: int | None,
        can_retry: bool,
    ) -> tuple[Status | None, bytes | None, LiveTuningTransportError | None]:
        """Wait until ``deadline`` for a matching reply frame."""
        timeout_msg = f"timed out waiting for {opcode.name} response on 0x{self._rx_arb_id:03X}"
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return None, None, LiveTuningTimeoutError(timeout_msg)
            try:
                item = self._rx_queue.get(timeout=remaining)
            except queue.Empty:
                return None, None, LiveTuningTimeoutError(timeout_msg)
            matched, status, data4, err = self._decode_wait_item(
                item,
                opcode,
                expected_seq=expected_seq,
                can_retry=can_retry,
            )
            if matched:
                return status, data4, err

    def _transact(
        self,
        opcode: Opcode,
        request_frame: bytes,
        *,
        idempotent: bool = False,
        expected_seq: int | None = None,
    ) -> tuple[Status, bytes]:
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
                    if err is None:
                        raise LiveTuningTransportError(f"empty response error for {opcode.name}")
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
                        if q_err is not None and not isinstance(q_err, LiveTuningTimeoutError):
                            last_error = q_err
                        self._drain_rx()
                finally:
                    self._awaiting_rx = False
            if last_error is None:
                raise LiveTuningTransportError(f"transaction failed for {opcode.name}")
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

    def hello(self, page: int = 0) -> HelloPage:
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

    def map_slot(  # noqa: PLR0913, PLR0917
        self,
        slot: int,
        rom_addr: int,
        pool_off: int,
        length: int,
        flags: int = 0,
        initial_bytes: bytes | None = None,
    ) -> int:
        """Map ``rom_addr`` into ``slot`` at ``pool_off`` from Flash or ``initial_bytes``."""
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
        """Stream a replacement table into an inactive pool span and atomically swap ``slot``."""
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
