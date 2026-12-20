"""VQ HR Dynamic RamTune (CAN v3 0x6FF/0x6FE) lockstep transport and LiveTuningProvider."""

from __future__ import annotations

import hashlib
import queue
import struct
import threading
import time
from typing import Any

from tools.can_dashboard.plugins.vq_hr.protocol import VQ_DEFAULT_CAN_ID
from tools.logs.live_tuning_protocol import (
    COMMIT_MODE_PING_PONG,
    COMMIT_MODE_STAGING,
    COMMIT_MODE_VERIFY_ONLY,
    MAP_FLAG_COPY_FLASH,
    MAX_SLOTS,
    READ_REGION_REDIRECT_TABLE,
    SLOT_NONE,
    STREAM_MODE_INACTIVE_POOL,
    STREAM_MODE_STAGING,
    UNLOCK_MODE_UNLOCK,
    HelloPage0,
    HelloPage1,
    HelloPage2,
    Opcode,
    Status,
    build_hello,
    build_map_commit,
    build_map_prep,
    build_read,
    build_revert_all,
    build_scalar_revert,
    build_scalar_set,
    build_stream_commit,
    build_stream_data,
    build_stream_set,
    build_unmap,
    build_unlock,
    build_write_small,
    control_can_id,
    crc16_ccitt_false_update,
    decode_response,
    parse_hello_page0,
    parse_hello_page1,
    parse_hello_page2,
    parse_read_response,
    parse_redirect_entry,
    parse_redirect_meta,
    parse_seq_response,
    response_can_id,
)

VQ_LIVE_TUNING_PROVIDER_ID = "vq_hr.ramtune_v1"
VQ_LIVE_TUNING_SUPPORTED_ECUS: tuple[str, ...] = ("JK08A", "JK00A", "JK03A", "JK03B")
DEFAULT_TIMEOUT_S = 0.5
DEFAULT_MAX_RETRIES = 2

_REDIRECT_TABLE_BYTES = MAX_SLOTS * 8
_REDIRECT_META_BYTES = MAX_SLOTS * 4
_REDIRECT_TOTAL_BYTES = _REDIRECT_TABLE_BYTES + _REDIRECT_META_BYTES
_DISCONNECTED = object()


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
        if base_can_id is not None:
            # Validate range via protocol helpers without storing magic literals.
            response_can_id(int(base_can_id))
        self._controller = controller
        self._explicit_base_can_id: int | None = (
            None if base_can_id is None else int(base_can_id)
        )
        self._timeout_s = float(timeout_s)
        self._max_retries = int(max_retries)
        self._io_lock = threading.RLock()
        self._rx_queue: queue.Queue[bytes | object] = queue.Queue(maxsize=64)
        self._awaiting_rx = False
        self._closed = False
        self._read_nonce = 0

        if hasattr(controller, "add_live_tuning_rx_listener"):
            controller.add_live_tuning_rx_listener(self._on_rx_frame)
        if hasattr(controller, "add_bus_lifecycle_listener"):
            controller.add_bus_lifecycle_listener(self._on_lifecycle)

    @property
    def base_can_id(self) -> int:
        if self._explicit_base_can_id is not None:
            return self._explicit_base_can_id
        model = getattr(self._controller, "model", None)
        return int(getattr(model, "can_id", VQ_DEFAULT_CAN_ID))

    @property
    def control_id(self) -> int:
        return control_can_id(self.base_can_id)

    @property
    def response_id(self) -> int:
        return response_can_id(self.base_can_id)

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Detach RX/lifecycle listeners and wake any in-flight wait."""
        if self._closed:
            return
        self._closed = True
        if hasattr(self._controller, "remove_live_tuning_rx_listener"):
            self._controller.remove_live_tuning_rx_listener(self._on_rx_frame)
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

    def _on_rx_frame(self, arb_id: int, data: bytes) -> None:
        if self._closed:
            return
        if arb_id != self.response_id or len(data) != 8:
            return
        self._push_rx(bytes(data))

    def _on_lifecycle(self, event_name: str) -> None:
        if event_name == "disconnected" and self._awaiting_rx:
            self._push_rx(_DISCONNECTED)

    def _submit_frame(self, frame: bytes) -> bool:
        submit = self._controller.submit_live_tuning_frame
        if self._explicit_base_can_id is not None:
            model = getattr(self._controller, "model", None)
            model_base = getattr(model, "can_id", None)
            if model_base != self._explicit_base_can_id:
                try:
                    return bool(submit(frame, base_can_id=self._explicit_base_can_id))
                except TypeError:
                    pass
        return bool(submit(frame))

    def _next_read_nonce(self) -> int:
        nonce = self._read_nonce
        self._read_nonce = (self._read_nonce + 1) & 0xFF
        return nonce

    def _wait_for_response(
        self,
        opcode: Opcode,
        deadline: float,
        *,
        expected_seq: int | None,
        can_retry: bool,
    ) -> tuple[Status | None, bytes | None, LiveTuningTransportError | None]:
        """Wait until ``deadline`` for a matching reply frame.

        Returns ``(status, data4, None)`` on a completed reply, or
        ``(None, None, error)`` on timeout / retryable CRC failure.
        """
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return (
                    None,
                    None,
                    LiveTuningTimeoutError(
                        f"timed out waiting for {opcode.name} response on 0x{self.response_id:03X}"
                    ),
                )
            try:
                item = self._rx_queue.get(timeout=remaining)
            except queue.Empty:
                return (
                    None,
                    None,
                    LiveTuningTimeoutError(
                        f"timed out waiting for {opcode.name} response on 0x{self.response_id:03X}"
                    ),
                )
            if item is _DISCONNECTED:
                raise LiveTuningTransportError(
                    f"CAN bus disconnected while awaiting {opcode.name} response"
                )
            try:
                resp_op, status_raw, data4, crc_ok = decode_response(
                    item  # type: ignore[arg-type]
                )
            except ValueError:
                continue
            if resp_op != int(opcode):
                continue
            if not crc_ok:
                err = LiveTuningProtocolError(
                    f"CRC mismatch on 0x{self.response_id:03X} response for {opcode.name}"
                )
                if can_retry:
                    return None, None, err
                raise err
            try:
                status = Status(status_raw)
            except ValueError as exc:
                raise LiveTuningProtocolError(
                    f"unknown live tuning status {status_raw:#04x} for {opcode.name}"
                ) from exc
            if status == Status.ERR_CRC and can_retry:
                return (
                    None,
                    None,
                    LiveTuningProtocolError(
                        f"ECU reported ERR_CRC for {opcode.name}"
                    ),
                )
            if expected_seq is not None and status == Status.OK:
                if parse_seq_response(data4) != (expected_seq & 0xFF):
                    continue
            return status, data4, None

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
        raw = bytes(data)
        if not raw:
            raise ValueError("stream payload cannot be empty")
        with self._io_lock:
            status, _ = self._transact(
                Opcode.LT_STREAM_SET,
                build_stream_set(pool_off, len(raw), mode=stream_mode),
                idempotent=False,
            )
            if status != Status.OK:
                return status

            running_crc = 0xFFFF
            for idx, pos in enumerate(range(0, len(raw), 4)):
                chunk = raw[pos : pos + 4]
                seq = idx & 0xFF
                running_crc = crc16_ccitt_false_update(running_crc, chunk)
                status, _ = self._transact(
                    Opcode.LT_STREAM_DATA,
                    build_stream_data(seq, chunk),
                    idempotent=False,
                    expected_seq=seq,
                )
                if status != Status.OK:
                    return status

            status, _ = self._transact(
                Opcode.LT_STREAM_COMMIT,
                build_stream_commit(
                    running_crc,
                    slot=commit_slot,
                    commit_mode=commit_mode,
                ),
                idempotent=False,
            )
            return status

    def hello(self, page: int = 0) -> HelloPage0 | HelloPage1 | HelloPage2:
        """Query read-only ECU Live Tuning capabilities/state (page 0, 1, or 2)."""
        if page not in (0, 1, 2):
            raise ValueError(f"LT_HELLO page must be 0, 1, or 2, got {page!r}")
        status, data4 = self._transact(
            Opcode.LT_HELLO,
            build_hello(page),
            idempotent=True,
        )
        if status != Status.OK:
            raise LiveTuningProtocolError(
                f"LT_HELLO(page={page}) failed with status {status.name} ({int(status)})"
            )
        if page == 0:
            return parse_hello_page0(data4)
        if page == 1:
            return parse_hello_page1(data4)
        return parse_hello_page2(data4)

    def unlock(self, key: int, mode: int = UNLOCK_MODE_UNLOCK) -> int:
        """Unlock mutating opcodes (``mode=0``) or lock while keeping RAM overlays (``mode=1``)."""
        status, _ = self._transact(
            Opcode.LT_UNLOCK,
            build_unlock(key, mode),
            idempotent=False,
        )
        return status

    def revert_all(self) -> int:
        """Atomically revert all redirected tables, direct scalars, and limiters to Flash."""
        status, _ = self._transact(
            Opcode.LT_REVERT_ALL,
            build_revert_all(),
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
        with self._io_lock:
            if initial_bytes is None:
                prep_flags = int(flags) | MAP_FLAG_COPY_FLASH
                status, _ = self._transact(
                    Opcode.LT_MAP_PREP,
                    build_map_prep(slot, rom_addr, prep_flags),
                    idempotent=False,
                )
                if status != Status.OK:
                    return status
                status, _ = self._transact(
                    Opcode.LT_MAP_COMMIT,
                    build_map_commit(slot, pool_off, length),
                    idempotent=False,
                )
                return status

            payload = bytes(initial_bytes)
            if len(payload) != length:
                raise ValueError(
                    f"initial_bytes length {len(payload)} does not match slot length {length}"
                )
            status = self._stream_payload(
                pool_off,
                payload,
                stream_mode=STREAM_MODE_INACTIVE_POOL,
                commit_mode=COMMIT_MODE_VERIFY_ONLY,
                commit_slot=SLOT_NONE,
            )
            if status != Status.OK:
                return status

            prep_flags = int(flags) & ~MAP_FLAG_COPY_FLASH
            status, _ = self._transact(
                Opcode.LT_MAP_PREP,
                build_map_prep(slot, rom_addr, prep_flags),
                idempotent=False,
            )
            if status != Status.OK:
                return status
            status, _ = self._transact(
                Opcode.LT_MAP_COMMIT,
                build_map_commit(slot, pool_off, length),
                idempotent=False,
            )
            return status

    def unmap_slot(self, slot: int) -> int:
        """Unmap an active redirect slot, returning reads of its ROM address to Flash."""
        status, _ = self._transact(
            Opcode.LT_UNMAP,
            build_unmap(slot),
            idempotent=False,
        )
        return status

    def write_small(self, pool_off: int, data: bytes, seq: int = 0) -> int:
        """Atomically write 1 or 2 bytes into the live RAM pool via ``LT_WRITE_SMALL``."""
        raw = bytes(data)
        width = len(raw)
        if width not in (1, 2):
            raise ValueError(f"write_small requires 1 or 2 bytes, got {width}")
        value = raw[0] if width == 1 else int.from_bytes(raw, "big")
        seq8 = int(seq) & 0xFF
        status, _ = self._transact(
            Opcode.LT_WRITE_SMALL,
            build_write_small(pool_off, value, width=width, seq=seq8),
            idempotent=True,
            expected_seq=seq8,
        )
        return status

    def write_staging(self, slot: int, pool_off: int, data: bytes) -> int:
        """Atomically patch up to 64 bytes of ``slot`` via staging stream commit."""
        return self._stream_payload(
            pool_off,
            data,
            stream_mode=STREAM_MODE_STAGING,
            commit_mode=COMMIT_MODE_STAGING,
            commit_slot=slot,
        )

    def write_ping_pong(self, slot: int, new_pool_off: int, data: bytes) -> int:
        """Stream a full replacement table into an inactive pool span and atomically swap ``slot``."""
        return self._stream_payload(
            new_pool_off,
            data,
            stream_mode=STREAM_MODE_INACTIVE_POOL,
            commit_mode=COMMIT_MODE_PING_PONG,
            commit_slot=slot,
        )

    def scalar_set(self, scalar_id: int, sub_off: int, data: bytes, seq: int = 0) -> int:
        """Atomically write 1 or 2 bytes to a direct scalar or Map Switching limiter shadow."""
        raw = bytes(data)
        width = len(raw)
        if width not in (1, 2):
            raise ValueError(f"scalar_set requires 1 or 2 bytes, got {width}")
        value = raw[0] if width == 1 else int.from_bytes(raw, "big")
        seq7 = int(seq) & 0x7F
        status, _ = self._transact(
            Opcode.LT_SCALAR_SET,
            build_scalar_set(scalar_id, sub_off, value, width=width, seq=seq7),
            idempotent=True,
            expected_seq=seq7,
        )
        return status

    def scalar_revert(self, scalar_id: int) -> int:
        """Revert one direct/limiter scalar (or ``0xFF`` for all) back to Flash."""
        status, _ = self._transact(
            Opcode.LT_SCALAR_REVERT,
            build_scalar_revert(scalar_id),
            idempotent=False,
        )
        return status

    def read_bytes(self, region: int, offset: int, length: int) -> bytes:
        """Read ``length`` bytes from ``region`` starting at ``offset`` in 1..4-byte chunks."""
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
                    Opcode.LT_READ,
                    build_read(region, offset + pos, chunk_len, seq=nonce),
                    idempotent=True,
                )
                if status != Status.OK:
                    raise LiveTuningProtocolError(
                        f"LT_READ(region={region}, offset={offset + pos}, len={chunk_len}) "
                        f"failed with status {status.name} ({int(status)})"
                    )
                out.extend(parse_read_response(data4, chunk_len))
                pos += chunk_len
        return bytes(out)

    def discover_slots(self) -> list[tuple[int, int, int, int, int, int]]:
        """Read redirect table + metadata (region 3, 192 B) and return active slot tuples.

        Each tuple is ``(slot, rom_addr, ram_addr, length, flags, gen)``.
        """
        raw = self.read_bytes(READ_REGION_REDIRECT_TABLE, 0, _REDIRECT_TOTAL_BYTES)
        active: list[tuple[int, int, int, int, int, int]] = []
        for slot in range(MAX_SLOTS):
            rom_addr, ram_addr = parse_redirect_entry(raw[slot * 8 : slot * 8 + 8])
            if rom_addr == 0:
                continue
            length, flags, gen = parse_redirect_meta(
                raw[_REDIRECT_TABLE_BYTES + slot * 4 : _REDIRECT_TABLE_BYTES + slot * 4 + 4]
            )
            active.append((slot, rom_addr, ram_addr, length, flags, gen))
        return active

    @staticmethod
    def default_session_key_for_fingerprint(fingerprint: int) -> int:
        return default_session_key_for_fingerprint(fingerprint)


class VqLiveTuningProvider:
    """``LiveTuningProvider`` and ``LiveTuningSessionFactory`` for VQ HR Dynamic RamTune."""

    provider_id: str = VQ_LIVE_TUNING_PROVIDER_ID
    display_name: str = "VQ HR Dynamic RamTune (CAN v3)"
    supported_ecus: tuple[str, ...] = VQ_LIVE_TUNING_SUPPORTED_ECUS
    supports_live_ram: bool = True

    def create_transport(
        self,
        controller: Any,
        base_can_id: int | None = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> VqLiveTuningTransport:
        """Create a lockstep ``VqLiveTuningTransport`` bound to ``controller``."""
        return VqLiveTuningTransport(
            controller,
            base_can_id=base_can_id,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )

    def read_live_table(self, connection: Any, table_id: str) -> bytes:
        """Read a live table through a bound live-tuning session object."""
        if hasattr(connection, "read_live_table"):
            return bytes(connection.read_live_table(table_id))
        raise NotImplementedError(
            "bind a LiveTuningSession via create_transport(controller, base_can_id) "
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
            "bind a LiveTuningSession via create_transport(controller, base_can_id) "
            "to write tables by table_id"
        )

    @staticmethod
    def default_session_key_for_fingerprint(fingerprint: int) -> int:
        return default_session_key_for_fingerprint(fingerprint)


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT_S",
    "LiveTuningProtocolError",
    "LiveTuningTimeoutError",
    "LiveTuningTransportError",
    "VQ_LIVE_TUNING_PROVIDER_ID",
    "VQ_LIVE_TUNING_SUPPORTED_ECUS",
    "VqLiveTuningProvider",
    "VqLiveTuningTransport",
    "default_session_key_for_fingerprint",
]
