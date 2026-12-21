"""Standalone ISO 15765-2 (ISO-TP) transport and raw CAN bus protocol for ``hitachi_flasher``.

Kept self-contained so ``tools/hitachi_flasher`` can run standalone from CLI/bench
scripts or inside the external ``tools/nulz_vq_plugin`` package for ``nulz``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("hitachi_flasher.isotp")

DEFAULT_TX_ID = 0x7E0
DEFAULT_RX_ID = 0x7E8
DEFAULT_FUNC_ID = 0x7DF

PCI_SF = 0x0
PCI_FF = 0x1
PCI_CF = 0x2
PCI_FC = 0x3

FS_CTS = 0x0
FS_WAIT = 0x1
FS_OVERFLOW = 0x2

NRC_RESPONSE_PENDING = 0x78


class TransportError(RuntimeError):
    """Base error for CAN / ISO-TP transport failures."""


class TransportTimeoutError(TransportError):
    """Raised on CAN / ISO-TP N_Bs, N_Cr, or response timeouts."""


class TransportDisconnectedError(TransportError):
    """Raised when the underlying CAN interface disconnects or loses bus contact."""


@dataclass(frozen=True)
class CanFrame:
    """One classic CAN frame (11-bit standard ID, up to 8 bytes)."""

    arbitration_id: int
    data: bytes
    timestamp_s: float = 0.0
    is_extended_id: bool = False


@runtime_checkable
class RawCanBus(Protocol):
    """Minimal raw CAN bus interface required by ``IsoTpTransport``."""

    def send(self, frame: CanFrame) -> None: ...

    def recv(self, timeout_s: float) -> CanFrame | None: ...


@runtime_checkable
class PduTransport(Protocol):
    """Request/response ISO-TP PDU interface consumed by ``HitachiCanFlasher``."""

    def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes: ...

    def flush(self) -> None: ...


@runtime_checkable
class CloseableResource(Protocol):
    """Minimal closable handle returned alongside a live ``PduTransport``."""

    def close(self) -> None: ...


def pad_frame(data: bytes, *, pad_byte: int = 0x00, length: int = 8) -> bytes:
    if len(data) >= length:
        return data
    return data + bytes((pad_byte & 0xFF,)) * (length - len(data))


def parse_st_min_s(raw: int) -> float:
    val = int(raw) & 0xFF
    if val <= 0x7F:
        return val / 1000.0
    if 0xF1 <= val <= 0xF9:
        return (val - 0xF0) / 10_000.0
    return 0.127


def encode_fc(
    *,
    fs: int = FS_CTS,
    block_size: int = 0,
    st_min: int = 0,
    pad_byte: int = 0x00,
) -> bytes:
    return pad_frame(
        bytes(((PCI_FC << 4) | (fs & 0x0F), block_size & 0xFF, st_min & 0xFF)), pad_byte=pad_byte
    )


class IsoTpTransport:
    """Complete ISO 15765-2 client over any ``RawCanBus``.

    Supports:
    - Single Frame (1..7 bytes) and Multi-Frame (8..4095 bytes) TX/RX.
    - ECU Flow Control ``BS=1, STmin=0`` (``30 01 00`` used by Hitachi low-ROM)
      as well as ``BS=0`` and arbitrary ``BS``/``STmin``/``WAIT``/``OVERFLOW``.
    - Automatic ``NRC 0x78`` (``ResponsePending``) handling on ``request()``.
    - Strict sequence-number checking and zero-padding to 8 bytes.
    """

    def __init__(  # noqa: PLR0913
        self,
        bus: RawCanBus,
        *,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
        rx_block_size: int = 0,
        rx_st_min: int = 0,
        pad_byte: int = 0x00,
        n_bs_timeout_s: float = 1.0,
        n_cr_timeout_s: float = 1.0,
        max_wft: int = 10,
        pending_timeout_s: float = 5.0,
        max_pending_s: float = 30.0,
        is_extended_id: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.bus = bus
        self.tx_id = int(tx_id)
        self.rx_id = int(rx_id)
        self.rx_block_size = int(rx_block_size) & 0xFF
        self.rx_st_min = int(rx_st_min) & 0xFF
        self.pad_byte = int(pad_byte) & 0xFF
        self.n_bs_timeout_s = float(n_bs_timeout_s)
        self.n_cr_timeout_s = float(n_cr_timeout_s)
        self.max_wft = int(max_wft)
        self.pending_timeout_s = float(pending_timeout_s)
        self.max_pending_s = float(max_pending_s)
        self.is_extended_id = bool(is_extended_id)
        self._clock = clock
        self._sleep = sleep

    def flush(self, *, max_frames: int = 4096, max_time_s: float = 0.025) -> None:
        """Drain stale queued frames from the CAN bus receive buffer with time/count bounds."""
        if not getattr(self.bus, "supports_nonblocking_flush", True):
            return
        limit = max(0, int(max_frames))
        deadline = self._clock() + max(0.0, float(max_time_s)) if max_time_s > 0.0 else None
        for _ in range(limit):
            frame = self.bus.recv(0.0)
            if frame is None:
                break
            if deadline is not None and self._clock() >= deadline:
                break

    def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
        """Flush stale RX frames (when supported) and sniff briefly for a standard CAN frame."""
        self.flush()
        bus_sniff = getattr(self.bus, "sniff_can_frame", None)
        if callable(bus_sniff):
            sniffed = bus_sniff(can_id, timeout_s)
            if isinstance(sniffed, (bytes, bytearray, memoryview)):
                return bytes(sniffed)
            return None
        now = self._clock()
        deadline = now + max(0.0, float(timeout_s))
        empty_reads = 0
        for _ in range(2048):
            rem = deadline - now
            if rem <= 0.0:
                break
            t_before = now
            frame = self.bus.recv(min(rem, 0.02))
            now = self._clock()
            if frame is None:
                if now <= t_before:
                    break
                empty_reads += 1
                if empty_reads >= 4:
                    break
                continue
            empty_reads = 0
            if frame.arbitration_id == can_id and not bool(frame.is_extended_id):
                return bytes(frame.data)
        return None

    def _send_raw(self, data: bytes) -> None:
        self.bus.send(
            CanFrame(
                arbitration_id=self.tx_id,
                data=pad_frame(data, pad_byte=self.pad_byte),
                is_extended_id=self.is_extended_id,
            )
        )

    def _recv_rx_frame(self, timeout_s: float) -> CanFrame:
        deadline = self._clock() + max(0.0, timeout_s)
        while True:
            rem = deadline - self._clock()
            if rem <= 0.0:
                log.warning(
                    "ISO-TP timeout after %.3fs waiting for CAN ID 0x%03X",
                    timeout_s,
                    self.rx_id,
                )
                raise TransportTimeoutError(
                    f"ISO-TP timeout after {timeout_s:.3f}s waiting for CAN ID 0x{self.rx_id:03X}"
                )
            frame = self.bus.recv(min(rem, 0.05))
            if frame is None:
                # Re-check deadline (also handles virtual/fast clocks).
                if self._clock() >= deadline:
                    raise TransportTimeoutError(
                        f"ISO-TP timeout after {timeout_s:.3f}s waiting for "
                        f"CAN ID 0x{self.rx_id:03X}"
                    )
                continue
            if (
                frame.arbitration_id == self.rx_id
                and bool(frame.is_extended_id) == self.is_extended_id
            ):
                return frame

    def _wait_flow_control(self) -> tuple[int, float]:
        waits = 0
        deadline = self._clock() + max(0.0, self.n_bs_timeout_s)
        while True:
            rem = deadline - self._clock()
            if rem <= 0.0:
                raise TransportTimeoutError(
                    f"ISO-TP N_Bs timeout after {self.n_bs_timeout_s:.3f}s waiting for "
                    f"Flow Control on 0x{self.rx_id:03X}"
                )
            frame = self._recv_rx_frame(rem)
            if not frame.data:
                continue
            pci = (frame.data[0] >> 4) & 0x0F
            if pci != PCI_FC:
                # ISO 15765-2: ignore stale/non-FC frames while waiting for Flow Control.
                continue
            if len(frame.data) < 3:
                raise TransportError(f"ISO-TP Flow Control too short: {frame.data.hex()}")
            fs = frame.data[0] & 0x0F
            if fs == FS_CTS:
                return frame.data[1], parse_st_min_s(frame.data[2])
            if fs == FS_WAIT:
                waits += 1
                log.warning("ISO-TP Flow Control WAIT (%d/%d)", waits, self.max_wft)
                if waits > self.max_wft:
                    raise TransportTimeoutError(
                        f"ISO-TP Flow Control WAIT limit exceeded ({self.max_wft})"
                    )
                deadline = self._clock() + max(0.0, self.n_bs_timeout_s)
                continue
            if fs == FS_OVERFLOW:
                log.warning("ISO-TP peer reported Flow Control OVERFLOW (0x32)")
                raise TransportError("ISO-TP peer reported Flow Control OVERFLOW (0x32)")
            raise TransportError(f"invalid ISO-TP Flow Control status 0x{fs:X}")

    def send_pdu(self, pdu: bytes) -> None:
        raw = bytes(pdu)
        n = len(raw)
        if n == 0 or n > 4095:
            raise TransportError(f"ISO-TP PDU length must be in 1..4095, got {n}")
        if n <= 7:
            self._send_raw(bytes((n,)) + raw)
            return

        # First Frame
        ff = bytes(((PCI_FF << 4) | ((n >> 8) & 0x0F), n & 0xFF)) + raw[:6]
        self._send_raw(ff)

        offset = 6
        sn = 1
        while offset < n:
            bs, st_min_s = self._wait_flow_control()
            sent_in_block = 0
            while offset < n:
                chunk = raw[offset : offset + 7]
                cf = bytes(((PCI_CF << 4) | (sn & 0x0F),)) + chunk
                self._send_raw(cf)
                offset += len(chunk)
                sn = (sn + 1) & 0x0F
                sent_in_block += 1
                if bs > 0 and sent_in_block >= bs:
                    break
                if offset < n and st_min_s > 0.0:
                    self._sleep(st_min_s)

    def _send_rx_fc(self) -> None:
        self._send_raw(
            encode_fc(
                fs=FS_CTS,
                block_size=self.rx_block_size,
                st_min=self.rx_st_min,
                pad_byte=self.pad_byte,
            )
        )

    def _recv_initial_frame(self, timeout_s: float) -> tuple[bool, bytes]:
        """Receive either a Single Frame ``(True, payload)`` or First Frame ``(False, raw)``."""
        deadline = self._clock() + max(0.0, timeout_s)
        while True:
            rem = deadline - self._clock()
            if rem <= 0.0:
                log.warning(
                    "ISO-TP timeout after %.3fs waiting for CAN ID 0x%03X",
                    timeout_s,
                    self.rx_id,
                )
                raise TransportTimeoutError(
                    f"ISO-TP timeout after {timeout_s:.3f}s waiting for CAN ID 0x{self.rx_id:03X}"
                )
            first = self._recv_rx_frame(rem)
            if not first.data:
                continue
            pci = (first.data[0] >> 4) & 0x0F
            if pci in (PCI_CF, PCI_FC):
                # ISO 15765-2: ignore stale Consecutive / Flow Control frames while idle.
                continue
            if pci == PCI_SF:
                length = first.data[0] & 0x0F
                if length == 0 or length > len(first.data) - 1:
                    raise TransportError(f"invalid ISO-TP SF length {length} in {first.data.hex()}")
                return True, first.data[1 : 1 + length]
            if pci != PCI_FF:
                raise TransportError(
                    f"unexpected ISO-TP PCI 0x{pci:X} starting RX ({first.data.hex()})"
                )
            return False, first.data

    def _recv_consecutive_frame(self, expected_sn: int, need: int) -> bytes:
        cf_deadline = self._clock() + max(0.0, self.n_cr_timeout_s)
        while True:
            rem_cf = cf_deadline - self._clock()
            if rem_cf <= 0.0:
                raise TransportTimeoutError(
                    f"ISO-TP N_Cr timeout after {self.n_cr_timeout_s:.3f}s waiting for "
                    f"CF on 0x{self.rx_id:03X}"
                )
            cf = self._recv_rx_frame(rem_cf)
            if not cf.data:
                raise TransportError("received empty CAN frame during ISO-TP multi-frame RX")
            cf_pci = (cf.data[0] >> 4) & 0x0F
            if cf_pci == PCI_FC:
                # ISO 15765-2 Table 21: ignore unexpected FC frames during multi-frame RX.
                continue
            if cf_pci != PCI_CF:
                raise TransportError(f"expected ISO-TP CF, got {cf.data.hex()}")
            break
        sn = cf.data[0] & 0x0F
        if sn != expected_sn:
            log.warning("ISO-TP CF sequence mismatch: got %d, expected %d", sn, expected_sn)
            raise TransportError(f"ISO-TP CF sequence mismatch: got {sn}, expected {expected_sn}")
        avail = len(cf.data) - 1
        if avail < need:
            raise TransportError(
                f"ISO-TP Consecutive Frame truncated: got {avail} data bytes, "
                f"need {need} ({cf.data.hex()})"
            )
        return cf.data[1 : 1 + need]

    def recv_pdu(self, *, timeout_s: float = 2.0) -> bytes:
        is_sf, first_data = self._recv_initial_frame(timeout_s)
        if is_sf:
            return first_data

        if len(first_data) < 8:
            raise TransportError(
                f"ISO-TP First Frame truncated ({len(first_data)} bytes, expected 8): "
                f"{first_data.hex()}"
            )
        total_len = ((first_data[0] & 0x0F) << 8) | first_data[1]
        if total_len < 8 or total_len > 4095:
            raise TransportError(f"invalid ISO-TP FF length {total_len}")

        buf = bytearray(first_data[2:8])
        expected_sn = 1
        self._send_rx_fc()
        frames_since_fc = 0

        while len(buf) < total_len:
            need = min(7, total_len - len(buf))
            buf.extend(self._recv_consecutive_frame(expected_sn, need))
            expected_sn = (expected_sn + 1) & 0x0F
            frames_since_fc += 1
            if (
                len(buf) < total_len
                and self.rx_block_size > 0
                and frames_since_fc >= self.rx_block_size
            ):
                self._send_rx_fc()
                frames_since_fc = 0

        return bytes(buf[:total_len])

    def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        """Send one diagnostic PDU and return its final response (handling ``NRC 0x78``)."""
        req = bytes(pdu)
        if not req:
            raise TransportError("cannot send empty diagnostic PDU")
        req_sid = req[0]
        log.debug("TX PDU SID=0x%02X len=%d", req_sid, len(req))
        self.send_pdu(req)

        pending_deadline = self._clock() + max(timeout_s, self.max_pending_s)
        cur_timeout = timeout_s
        while True:
            resp = self.recv_pdu(timeout_s=cur_timeout)
            if (
                len(resp) >= 3
                and resp[0] == 0x7F
                and resp[1] == req_sid
                and resp[2] == NRC_RESPONSE_PENDING
            ):
                log.warning("ECU NRC 0x78 ResponsePending for SID 0x%02X", req_sid)
                rem_pending = pending_deadline - self._clock()
                if rem_pending <= 0.0:
                    raise TransportTimeoutError(
                        f"ECU stayed in NRC 0x78 ResponsePending for SID 0x{req_sid:02X} "
                        f"beyond {self.max_pending_s:.1f}s"
                    )
                cur_timeout = min(max(cur_timeout, self.pending_timeout_s), rem_pending)
                continue
            log.debug("RX PDU SID=0x%02X len=%d", resp[0] if resp else 0, len(resp))
            return resp


class PythonCanBusAdapter:
    """Thin ``RawCanBus`` adapter over an open ``python-can`` ``BusABC`` instance."""

    def __init__(self, bus: object) -> None:
        self._bus: Any = bus

    @property
    def supports_nonblocking_flush(self) -> bool:
        return (
            type(self._bus).__name__ not in ("GsUsbBus", "NativeGsUsbBus")
            and getattr(self._bus, "gs_usb", None) is None
            and getattr(self._bus, "usb_dev", None) is None
        )

    def send(self, frame: CanFrame) -> None:
        # Lazy import so tests and dashboard plugin never require python-can.
        import can  # noqa: PLC0415  # ty: ignore[import-not-found]

        msg = can.Message(
            arbitration_id=frame.arbitration_id,
            data=frame.data,
            is_extended_id=frame.is_extended_id,
        )
        try:
            self._bus.send(msg)
        except Exception as exc:  # pragma: no cover - hardware driver errors
            raise TransportDisconnectedError(f"CAN send failed: {exc}") from exc

    def recv(self, timeout_s: float) -> CanFrame | None:
        try:
            msg = self._bus.recv(timeout=max(0.0, timeout_s))
        except Exception as exc:  # pragma: no cover - hardware driver errors
            raise TransportDisconnectedError(f"CAN recv failed: {exc}") from exc
        if msg is None:
            return None
        return CanFrame(
            arbitration_id=int(msg.arbitration_id),
            data=bytes(msg.data),
            timestamp_s=float(getattr(msg, "timestamp", 0.0) or 0.0),
            is_extended_id=bool(getattr(msg, "is_extended_id", False)),
        )

    def close(self) -> None:
        gs_dev = None
        try:
            from tools.hitachi_flasher.candlelight_isotp import (  # noqa: PLC0415
                extract_gs_usb_device_from_python_can,
            )

            gs_dev = extract_gs_usb_device_from_python_can(self._bus)
        except Exception as exc:  # noqa: BLE001
            log.debug("gs_usb device extraction skipped during close: %s", exc)
            gs_dev = None
        shutdown = getattr(self._bus, "shutdown", None)
        if callable(shutdown):
            try:
                shutdown()
            except Exception as exc:  # noqa: BLE001
                log.debug("python-can bus shutdown error ignored: %s", exc)
        if gs_dev is not None:
            try:
                import usb.util  # noqa: PLC0415

                usb.util.dispose_resources(gs_dev)
            except Exception as exc:  # noqa: BLE001
                log.debug("pyusb resource disposal error ignored: %s", exc)


def _open_gs_usb_transport(
    *,
    channel: str,
    bitrate: int,
    can_ids: tuple[int, int, bool],
    auto_hw_isotp: bool,
) -> tuple[PduTransport, CloseableResource]:
    tx_id, rx_id, is_extended_id = can_ids
    from tools.hitachi_flasher.candlelight_isotp import (  # noqa: PLC0415
        open_native_gs_usb_bus,
        try_open_candlelight_isotp_transport,
    )

    if auto_hw_isotp:
        hw = try_open_candlelight_isotp_transport(
            channel=channel,
            bitrate=bitrate,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_extended_id,
        )
        if hw is not None:
            return hw, hw

    native_bus = open_native_gs_usb_bus(channel=channel, bitrate=bitrate)
    return (
        IsoTpTransport(native_bus, tx_id=tx_id, rx_id=rx_id, is_extended_id=is_extended_id),
        native_bus,
    )


def _build_rx_filters(rx_id: int, *, is_extended_id: bool) -> list[dict[str, Any]]:
    can_mask = 0x1FFFFFFF if is_extended_id else 0x7FF
    rx_filters: list[dict[str, Any]] = [
        {"can_id": int(rx_id), "can_mask": can_mask, "extended": bool(is_extended_id)}
    ]
    if is_extended_id or int(rx_id) != 0x180:
        rx_filters.append({"can_id": 0x180, "can_mask": 0x7FF, "extended": False})
    return rx_filters


def open_python_can_transport(  # noqa: PLR0913
    *,
    interface: str,
    channel: str,
    bitrate: int = 500_000,
    tx_id: int = DEFAULT_TX_ID,
    rx_id: int = DEFAULT_RX_ID,
    is_extended_id: bool = False,
    auto_hw_isotp: bool = True,
) -> tuple[PduTransport, CloseableResource]:
    """Open a live CAN bus (``pcan``, ``gs_usb``, ``socketcan``, ``slcan``) as ``PduTransport``.

    When ``interface == "gs_usb"`` and ``auto_hw_isotp=True`` (default), probes
    for the patched ``candleLight`` hardware ISO-TP extension first and uses it
    automatically if present, falling back transparently to software ISO-TP over
    ``python-can`` on stock ``candleLight`` adapters. Passing
    ``interface == "candlelight-isotp"`` requires hardware ISO-TP fail-closed.

    Applies a CAN acceptance filter for ``rx_id`` when supported by the backend
    so unrelated vehicle broadcast traffic does not overflow the driver RX queue
    during long flash erases. Wraps backend initialization and import failures
    into ``TransportError``.
    """
    iface = interface.strip().lower()
    if iface in ("candlelight-isotp", "candlelight_isotp"):
        from tools.hitachi_flasher.candlelight_isotp import (  # noqa: PLC0415
            open_candlelight_isotp_transport,
        )

        hw = open_candlelight_isotp_transport(
            channel=channel,
            bitrate=bitrate,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_extended_id,
        )
        return hw, hw

    if iface == "gs_usb":
        return _open_gs_usb_transport(
            channel=channel,
            bitrate=bitrate,
            can_ids=(tx_id, rx_id, is_extended_id),
            auto_hw_isotp=auto_hw_isotp,
        )

    try:
        import can  # noqa: PLC0415  # ty: ignore[import-not-found]
    except ImportError as exc:
        raise TransportError(
            "python-can is not installed (run with `uv run --with python-can ...` "
            "or install python-can)"
        ) from exc

    rx_filters = _build_rx_filters(rx_id, is_extended_id=is_extended_id)
    open_kwargs: dict[str, Any] = {
        "interface": interface,
        "channel": channel,
        "bitrate": bitrate,
        "receive_own_messages": False,
        "ignore_config": True,
        # MacCAN / PCBUSB can reject hardware acceptance filters during Initialize;
        # open unfiltered and apply software/driver filter best-effort afterwards.
        "can_filters": None if iface == "pcan" else rx_filters,
    }

    try:
        try:
            bus = can.Bus(**open_kwargs)
        except TypeError:
            bus = can.Bus(interface=interface, channel=channel, bitrate=bitrate)
    except Exception as exc:
        raise TransportError(
            f"failed to open CAN interface {interface!r} channel {channel!r}: {exc}"
        ) from exc

    if open_kwargs.get("can_filters") is None:
        set_filters = getattr(bus, "set_filters", None)
        if callable(set_filters):
            try:
                set_filters(rx_filters)
            except Exception as exc:  # noqa: BLE001
                log.debug("post-open CAN filter setup skipped: %s", exc)
    adapter = PythonCanBusAdapter(bus)
    return IsoTpTransport(adapter, tx_id=tx_id, rx_id=rx_id, is_extended_id=is_extended_id), adapter


__all__ = [
    "DEFAULT_FUNC_ID",
    "DEFAULT_RX_ID",
    "DEFAULT_TX_ID",
    "FS_CTS",
    "FS_OVERFLOW",
    "FS_WAIT",
    "NRC_RESPONSE_PENDING",
    "PCI_CF",
    "PCI_FC",
    "PCI_FF",
    "PCI_SF",
    "CanFrame",
    "IsoTpTransport",
    "PduTransport",
    "PythonCanBusAdapter",
    "RawCanBus",
    "TransportDisconnectedError",
    "TransportError",
    "TransportTimeoutError",
    "encode_fc",
    "open_python_can_transport",
    "pad_frame",
    "parse_st_min_s",
]
