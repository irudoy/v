"""Hardware ISO 15765-2 (ISO-TP) USB transport for patched ``candleLight`` (``gs_usb``) adapters.

Communicates with ``candleLight_fw`` extended with vendor control requests
``0x50..0x52`` (``ISOTP_INFO``, ``ISOTP_CONFIG``, ``ISOTP_RESET``) while keeping
100% stock ``gs_usb`` USB descriptors (``1D50:606F``, ``EP1 IN``, ``EP2 OUT``,
DFU runtime, WinUSB WCID).

When hardware ISO-TP is active, the host submits a complete ISO-TP PDU in one
USB Bulk OUT transfer and receives the complete reassembled response PDU in one
USB Bulk IN transfer, eliminating per-CF USB/VirtualHere round-trips on Hitachi
low-ROM ``BS=1`` (``30 01 00``) flashing and ``SID 0x23`` reads.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import struct
import sys
import threading
import time
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from tools.hitachi_flasher.isotp import (
    CanFrame,
    DEFAULT_RX_ID,
    DEFAULT_TX_ID,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)

logger = logging.getLogger("hitachi_flasher.candlelight_isotp")
_LIBUSB_PATCH_LOCK = threading.Lock()


def ensure_pyusb_libusb_backend() -> bool:
    """Wire bundled ``libusb_package`` into ``pyusb``'s ``libusb1`` backend when installed.

    Allows frozen macOS ``.app`` and Windows ``.exe`` bundles (and systems without
    Homebrew/system ``libusb``) to discover and open ``gs_usb`` / ``candleLight``
    adapters transparently via ``usb.core.find()`` and ``python-can``.
    """
    with _LIBUSB_PATCH_LOCK:
        try:
            import libusb_package
            import usb.backend.libusb1 as libusb1
        except Exception:
            return False

        if getattr(libusb1.get_backend, "_vq_libusb_package_patched", False):
            return True

        orig_get_backend = libusb1.get_backend

        def _wrapped_get_backend(find_library: Any = None) -> Any:
            if find_library is None:
                try:
                    backend = orig_get_backend(find_library=libusb_package.find_library)
                except Exception:
                    backend = None
                if backend is not None:
                    return backend
            return orig_get_backend(find_library=find_library)

        _wrapped_get_backend._vq_libusb_package_patched = True  # type: ignore[attr-defined]
        libusb1.get_backend = _wrapped_get_backend  # type: ignore[assignment]
        return True

# Standard gs_usb / candleLight USB VID:PID pairs (same set as python-can gs_usb).
GS_USB_VID_PIDS: tuple[tuple[int, int], ...] = (
    (0x1D50, 0x606F),  # candleLight / CANable / Geschwister Schneider
    (0x1209, 0x2323),  # InterBiometrics / CES CANext
    (0x1CD2, 0x606F),  # CANalyst-II / candleLight clones
    (0x16D0, 0x10B8),  # BudgetCAN / candleLight clones
)

GS_USB_ENDPOINT_IN = 0x81
GS_USB_ENDPOINT_OUT = 0x02

# Standard gs_usb control requests
GS_USB_BREQ_HOST_FORMAT = 0x00
GS_USB_BREQ_BITTIMING = 0x01
GS_USB_BREQ_MODE = 0x02
GS_USB_BREQ_BT_CONST = 0x04

GS_CAN_MODE_RESET = 0
GS_CAN_MODE_START = 1
GS_CAN_MODE_NORMAL = 0
GS_CAN_MODE_HW_TIMESTAMP = 1 << 4
GS_CAN_FEATURE_PAD_PKTS_TO_MAX_PKT_SIZE = 1 << 7
GS_CAN_FEATURE_BATCH_RX = 1 << 24
GS_USB_NONE_ECHO_ID = 0xFFFFFFFF
GS_USB_BATCH_RX_READ_SIZE = 512

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
CAN_EFF_MASK = 0x1FFFFFFF
CAN_SFF_MASK = 0x000007FF

# Hardware ISO-TP extension control requests (Interface 0, EP0)
GS_USB_BREQ_ISOTP_INFO = 0x50
GS_USB_BREQ_ISOTP_CONFIG = 0x51
GS_USB_BREQ_ISOTP_RESET = 0x52

USB_REQ_VENDOR_IFACE_OUT = 0x41  # DIR_OUT | TYPE_VENDOR | RECIP_INTERFACE
USB_REQ_VENDOR_IFACE_IN = 0xC1   # DIR_IN  | TYPE_VENDOR | RECIP_INTERFACE

GS_ISOTP_MAGIC = b"ISOT"
GS_ISOTP_PROTOCOL_VER = 1
GS_ISOTP_PKT_MAGIC = b"IT"

GS_ISOTP_FEAT_HW_FILTER = 1 << 0
GS_ISOTP_FEAT_NRC78 = 1 << 1
GS_ISOTP_FEAT_EXTENDED = 1 << 2
GS_ISOTP_FEAT_STMIN_US = 1 << 3

GS_ISOTP_CFG_ENABLE = 1 << 0
GS_ISOTP_CFG_EXTENDED_ID = 1 << 1
GS_ISOTP_CFG_PAD_ENABLE = 1 << 2
GS_ISOTP_CFG_HW_FILTER = 1 << 3
GS_ISOTP_CFG_HANDLE_NRC78 = 1 << 4

GS_ISOTP_CMD_REQUEST = 1
GS_ISOTP_CMD_SEND_ONLY = 2
GS_ISOTP_CMD_RECV_ONLY = 3
GS_ISOTP_CMD_FLUSH = 4

GS_ISOTP_OK = 0
GS_ISOTP_ERR_TIMEOUT = 1
GS_ISOTP_ERR_N_BS_TIMEOUT = 2
GS_ISOTP_ERR_N_CR_TIMEOUT = 3
GS_ISOTP_ERR_OVERFLOW = 4
GS_ISOTP_ERR_SEQ = 5
GS_ISOTP_ERR_WFT = 6
GS_ISOTP_ERR_BAD_FRAME = 7
GS_ISOTP_ERR_CAN_TX = 8
GS_ISOTP_ERR_BAD_ARG = 9
GS_ISOTP_ERR_PENDING_MAX = 10
GS_ISOTP_ERR_CANCELLED = 11

_STATUS_NAMES: dict[int, str] = {
    GS_ISOTP_OK: "OK",
    GS_ISOTP_ERR_TIMEOUT: "response timeout",
    GS_ISOTP_ERR_N_BS_TIMEOUT: "N_Bs timeout waiting for Flow Control",
    GS_ISOTP_ERR_N_CR_TIMEOUT: "N_Cr timeout waiting for Consecutive Frame",
    GS_ISOTP_ERR_OVERFLOW: "ISO-TP buffer overflow",
    GS_ISOTP_ERR_SEQ: "ISO-TP Consecutive Frame sequence mismatch",
    GS_ISOTP_ERR_WFT: "ISO-TP Flow Control WAIT limit exceeded",
    GS_ISOTP_ERR_BAD_FRAME: "malformed ISO-TP CAN frame",
    GS_ISOTP_ERR_CAN_TX: "CAN TX mailbox timeout / bus error",
    GS_ISOTP_ERR_BAD_ARG: "invalid ISO-TP command or length",
    GS_ISOTP_ERR_PENDING_MAX: "ECU stayed in NRC 0x78 ResponsePending beyond max_pending",
    GS_ISOTP_ERR_CANCELLED: "ISO-TP transaction cancelled",
}

_TIMEOUT_STATUSES = frozenset(
    {
        GS_ISOTP_ERR_TIMEOUT,
        GS_ISOTP_ERR_N_BS_TIMEOUT,
        GS_ISOTP_ERR_N_CR_TIMEOUT,
        GS_ISOTP_ERR_WFT,
        GS_ISOTP_ERR_PENDING_MAX,
    }
)

_INFO_STRUCT = struct.Struct("<4sHHIBBH")
_CONFIG_STRUCT = struct.Struct("<IIIBBBBHHHH")
_RESET_STRUCT = struct.Struct("<I")
_REQ_HDR_STRUCT = struct.Struct("<2sBBHH")
_RESP_HDR_STRUCT = struct.Struct("<2sBBHH")
_BT_CONST_STRUCT = struct.Struct("<10I")
_BITTIMING_STRUCT = struct.Struct("<5I")
_MODE_STRUCT = struct.Struct("<II")
_FRAME_NO_TS_STRUCT = struct.Struct("<IIBBBB8s")
_FRAME_TS_STRUCT = struct.Struct("<IIBBBB8sI")


@runtime_checkable
class UsbDeviceLike(Protocol):
    """Minimal subset of ``usb.core.Device`` required by ``CandleLightIsoTpTransport``."""

    def ctrl_transfer(
        self,
        bmRequestType: int,
        bRequest: int,
        wValue: int = 0,
        wIndex: int = 0,
        data_or_wLength: Any = None,
        timeout: int | None = None,
    ) -> Any: ...

    def write(self, endpoint: int, data: bytes, timeout: int | None = None) -> int: ...

    def read(self, endpoint: int, size_or_buffer: int, timeout: int | None = None) -> Any: ...


@dataclass(frozen=True)
class CandleLightIsoTpInfo:
    """Capabilities reported by ``GS_USB_BREQ_ISOTP_INFO`` (``0x50``)."""

    version: int
    max_pdu_size: int
    features: int
    active: bool
    usb_mps: int


def _is_usb_timeout_exc(exc: Exception) -> bool:
    if isinstance(exc, (TypeError, ValueError, AttributeError, KeyError)):
        return False
    if isinstance(exc, TimeoutError):
        return True
    errno = getattr(exc, "errno", None)
    if errno in (60, 110):  # ETIMEDOUT on macOS (60) and Linux (110)
        return True
    if getattr(exc, "backend_error_code", None) == -7:  # LIBUSB_ERROR_TIMEOUT
        return True
    return "timed out" in str(exc).lower()


def _is_usb_disconnect_exc(exc: Exception) -> bool:
    errno = getattr(exc, "errno", None)
    if errno in (6, 19):  # ENXIO / ENODEV
        return True
    if getattr(exc, "backend_error_code", None) == -4:  # LIBUSB_ERROR_NO_DEVICE
        return True
    text = str(exc).lower()
    return "no such device" in text or "disconnected" in text


def _is_usb_busy_exc(exc: Exception) -> bool:
    errno = getattr(exc, "errno", None)
    if errno == 16:  # EBUSY
        return True
    if getattr(exc, "backend_error_code", None) == -6:  # LIBUSB_ERROR_BUSY
        return True
    return "resource busy" in str(exc).lower() or "busy" in str(exc).lower()


def compute_gs_usb_bittiming(
    fclk_can: int,
    bitrate: int,
    *,
    tseg1_min: int = 1,
    tseg1_max: int = 16,
    tseg2_min: int = 1,
    tseg2_max: int = 8,
    sjw_max: int = 4,
    brp_min: int = 1,
    brp_max: int = 1024,
    brp_inc: int = 1,
    target_sample_point: float = 0.875,
) -> tuple[int, int, int, int, int]:
    """Compute ``(prop_seg, phase_seg1, phase_seg2, sjw, brp)`` matching CiA / bxCAN constraints."""
    if fclk_can <= 0 or bitrate <= 0:
        raise ValueError(f"invalid fclk_can={fclk_can} or bitrate={bitrate}")
    eff_brp_min = max(1, int(brp_min))
    eff_sjw_max = max(1, int(sjw_max))
    best: tuple[float, float, int, int, int, int, int] | None = None
    step = max(1, int(brp_inc))
    for tq in range(1 + tseg1_max + tseg2_max, 1 + tseg1_min + tseg2_min - 1, -1):
        denom = bitrate * tq
        brp_raw = round(fclk_can / denom)
        if step > 1:
            brp = eff_brp_min + round((brp_raw - eff_brp_min) / step) * step
        else:
            brp = brp_raw
        if brp < eff_brp_min or brp > brp_max or ((brp - eff_brp_min) % step) != 0:
            continue
        actual_bitrate = fclk_can / (brp * tq)
        rate_err = abs(actual_bitrate - bitrate) / bitrate
        if rate_err > 0.005:
            continue
        tseg1 = round(tq * target_sample_point) - 1
        tseg1 = max(tseg1_min, min(tseg1_max, tseg1))
        tseg2 = tq - 1 - tseg1
        if tseg2 < tseg2_min or tseg2 > tseg2_max:
            tseg2 = max(tseg2_min, min(tseg2_max, tseg2))
            tseg1 = tq - 1 - tseg2
            if tseg1 < tseg1_min or tseg1 > tseg1_max:
                continue
        sp = (1 + tseg1) / tq
        sp_err = abs(sp - target_sample_point)
        prop_seg = 1 if tseg1 >= 2 else 0
        phase_seg1 = tseg1 - prop_seg
        sjw = max(1, min(eff_sjw_max, phase_seg1, tseg2))
        cand = (rate_err, sp_err, prop_seg, phase_seg1, tseg2, sjw, brp)
        if best is None or (cand[0], cand[1]) < (best[0], best[1]):
            best = cand
    if best is None:
        raise TransportError(
            f"cannot compute gs_usb bit timing for fclk_can={fclk_can} Hz, bitrate={bitrate} bps"
        )
    return best[2], best[3], best[4], best[5], best[6]


class _UsbControlTransferHungError(TimeoutError):
    """Raised when a macOS USB EP0 control transfer ignores its timeout and blocks."""


def _format_usb_dev_addr(dev: Any) -> str:
    bus = getattr(dev, "bus", None)
    addr = getattr(dev, "address", None)
    if bus is not None and addr is not None:
        return f"{int(bus)}:{int(addr)}"
    return "unknown"


def _run_with_hard_timeout(
    fn: Callable[[], Any],
    *,
    hard_timeout_s: float,
    desc: str,
) -> Any:
    done = threading.Event()
    result_box: list[Any] = []
    exc_box: list[BaseException] = []

    def _worker() -> None:
        try:
            result_box.append(fn())
        except BaseException as exc:  # noqa: BLE001
            exc_box.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=_worker, name="vq-usb-ep0-probe", daemon=True)
    worker.start()
    if not done.wait(max(0.05, float(hard_timeout_s))):
        raise _UsbControlTransferHungError(
            f"{desc} did not complete within {hard_timeout_s:.1f}s "
            "(unresponsive macOS USB handle or stale virtual port; reconnect the adapter or restart the USB bridge)"
        )
    if exc_box:
        raise exc_box[0]
    return result_box[0]


def _ctrl_transfer_bounded(
    usb_dev: UsbDeviceLike,
    bm_request_type: int,
    b_request: int,
    w_value: int,
    w_index: int,
    data_or_wlength: Any,
    *,
    timeout_ms: int = 500,
    hard_timeout_s: float | None = None,
) -> Any:
    """Invoke ``ctrl_transfer`` with an OS-independent watchdog on macOS.

    On macOS, ``libusb`` delegates control-transfer timeouts to IOKit. When a
    USB handle becomes unresponsive (for example, a stale ``AppleUSBUserHCI``
    virtual port), ``DeviceRequestAsyncTO`` never completes or times out,
    blocking ``libusb_control_transfer`` indefinitely.
    """
    eff_timeout_ms = int(timeout_ms)
    if hard_timeout_s is None and sys.platform != "darwin":
        return usb_dev.ctrl_transfer(
            bm_request_type,
            b_request,
            w_value,
            w_index,
            data_or_wlength,
            timeout=eff_timeout_ms,
        )
    eff_hard_s = (
        float(hard_timeout_s)
        if hard_timeout_s is not None
        else max(1.5, (eff_timeout_ms / 1000.0) + 1.0)
    )
    return _run_with_hard_timeout(
        lambda: usb_dev.ctrl_transfer(
            bm_request_type,
            b_request,
            w_value,
            w_index,
            data_or_wlength,
            timeout=eff_timeout_ms,
        ),
        hard_timeout_s=eff_hard_s,
        desc=(
            f"USB EP0 ctrl_transfer(0x{bm_request_type:02X}/0x{b_request:02X}) "
            f"on {_format_usb_dev_addr(usb_dev)}"
        ),
    )


def _probe_candlelight_isotp_checked(
    usb_dev: UsbDeviceLike,
    *,
    channel: int = 0,
    timeout_ms: int = 500,
    hard_timeout_s: float | None = None,
) -> CandleLightIsoTpInfo | None:
    try:
        raw = bytes(
            _ctrl_transfer_bounded(
                usb_dev,
                USB_REQ_VENDOR_IFACE_IN,
                GS_USB_BREQ_ISOTP_INFO,
                int(channel) & 0xFFFF,
                0,
                _INFO_STRUCT.size,
                timeout_ms=timeout_ms,
                hard_timeout_s=hard_timeout_s,
            )
        )
    except _UsbControlTransferHungError:
        raise
    except Exception:
        return None
    if len(raw) != _INFO_STRUCT.size:
        return None
    magic, version, max_pdu_size, features, active, usb_mps, _reserved = _INFO_STRUCT.unpack(raw)
    if magic != GS_ISOTP_MAGIC or version != GS_ISOTP_PROTOCOL_VER or max_pdu_size < 64:
        return None
    return CandleLightIsoTpInfo(
        version=version,
        max_pdu_size=max_pdu_size,
        features=features,
        active=bool(active),
        usb_mps=usb_mps or 32,
    )


def probe_candlelight_isotp(
    usb_dev: UsbDeviceLike,
    *,
    channel: int = 0,
    timeout_ms: int = 500,
) -> CandleLightIsoTpInfo | None:
    """Probe whether an open ``gs_usb`` USB device supports the hardware ISO-TP extension."""
    try:
        return _probe_candlelight_isotp_checked(usb_dev, channel=channel, timeout_ms=timeout_ms)
    except _UsbControlTransferHungError as exc:
        logger.warning("%s", exc)
        return None


class CandleLightIsoTpTransport:
    """``PduTransport`` driving hardware ISO-TP inside patched ``candleLight`` firmware."""

    def __init__(
        self,
        usb_dev: UsbDeviceLike,
        *,
        info: CandleLightIsoTpInfo | None = None,
        channel: int = 0,
        bitrate: int = 500_000,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
        is_extended_id: bool = False,
        pad_byte: int | None = 0x00,
        rx_block_size: int = 0,
        rx_st_min: int = 0,
        max_wft: int = 10,
        n_bs_ms: int = 1000,
        n_cr_ms: int = 1000,
        pending_ms: int = 5000,
        max_pending_ms: int = 30000,
        hw_filter: bool = True,
        handle_nrc78: bool = True,
        manage_bus: bool = True,
        release_fn: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._dev = usb_dev
        self._channel = int(channel)
        self._bitrate = int(bitrate)
        self.tx_id = int(tx_id)
        self.rx_id = int(rx_id)
        self.is_extended_id = bool(is_extended_id)
        self._pad_byte = pad_byte
        self._rx_block_size = int(rx_block_size) & 0xFF
        self._rx_st_min = int(rx_st_min) & 0xFF
        self._max_wft = int(max_wft) & 0xFF
        self._n_bs_ms = max(1, min(65535, int(n_bs_ms)))
        self._n_cr_ms = max(1, min(65535, int(n_cr_ms)))
        self._pending_ms = max(1, min(65535, int(pending_ms)))
        self._max_pending_ms = max(1, min(65535, int(max_pending_ms)))
        self._hw_filter = bool(hw_filter)
        self._handle_nrc78 = bool(handle_nrc78)
        self._manage_bus = bool(manage_bus)
        self._release_fn = release_fn
        self._clock = clock
        self._seq = 0
        self._armed = False
        self._closed = False
        self._skip_stale_gs_usb = False
        self.last_elapsed_ms: float | None = None

        probed = info if info is not None else probe_candlelight_isotp(usb_dev, channel=self._channel)
        if probed is None:
            raise TransportError(
                "candleLight device does not advertise hardware ISO-TP support (GS_USB_BREQ_ISOTP_INFO)"
            )
        self.info = probed

        if self._manage_bus:
            self._configure_and_start_bus()
        try:
            self._arm_isotp(enable=True)
        except Exception:
            if self._manage_bus:
                try:
                    self._ctrl_out(GS_USB_BREQ_MODE, _MODE_STRUCT.pack(GS_CAN_MODE_RESET, 0), timeout_ms=500)
                except Exception:
                    pass
            raise

    def _ctrl_out(self, breq: int, payload: bytes, *, w_value: int | None = None, timeout_ms: int = 1000) -> None:
        val = self._channel if w_value is None else int(w_value)
        try:
            self._dev.ctrl_transfer(
                USB_REQ_VENDOR_IFACE_OUT,
                int(breq),
                val & 0xFFFF,
                0,
                payload,
                timeout=int(timeout_ms),
            )
        except Exception as exc:
            if _is_usb_disconnect_exc(exc):
                raise TransportDisconnectedError(f"candleLight USB disconnected during ctrl 0x{breq:02X}: {exc}") from exc
            raise TransportError(f"candleLight USB ctrl 0x{breq:02X} failed: {exc}") from exc

    def _ctrl_in(self, breq: int, length: int, *, w_value: int | None = None, timeout_ms: int = 1000) -> bytes:
        val = self._channel if w_value is None else int(w_value)
        try:
            return bytes(
                self._dev.ctrl_transfer(
                    USB_REQ_VENDOR_IFACE_IN,
                    int(breq),
                    val & 0xFFFF,
                    0,
                    int(length),
                    timeout=int(timeout_ms),
                )
            )
        except Exception as exc:
            if _is_usb_disconnect_exc(exc):
                raise TransportDisconnectedError(f"candleLight USB disconnected during ctrl 0x{breq:02X}: {exc}") from exc
            raise TransportError(f"candleLight USB ctrl 0x{breq:02X} failed: {exc}") from exc

    def _configure_and_start_bus(self) -> None:
        # Host format (little-endian marker 0x0000BEEF, wValue=1 per Linux gs_usb).
        self._ctrl_out(GS_USB_BREQ_HOST_FORMAT, struct.pack("<I", 0x0000BEEF), w_value=1)
        # Ensure channel starts cleanly from RESET.
        self._ctrl_out(GS_USB_BREQ_MODE, _MODE_STRUCT.pack(GS_CAN_MODE_RESET, 0))
        bt_raw = self._ctrl_in(GS_USB_BREQ_BT_CONST, _BT_CONST_STRUCT.size)
        if len(bt_raw) != _BT_CONST_STRUCT.size:
            raise TransportError(f"unexpected GS_USB_BREQ_BT_CONST length {len(bt_raw)}")
        (
            _features,
            fclk_can,
            tseg1_min,
            tseg1_max,
            tseg2_min,
            tseg2_max,
            sjw_max,
            brp_min,
            brp_max,
            brp_inc,
        ) = _BT_CONST_STRUCT.unpack(bt_raw)
        prop_seg, phase_seg1, phase_seg2, sjw, brp = compute_gs_usb_bittiming(
            fclk_can,
            self._bitrate,
            tseg1_min=tseg1_min,
            tseg1_max=tseg1_max,
            tseg2_min=tseg2_min,
            tseg2_max=tseg2_max,
            sjw_max=sjw_max,
            brp_min=brp_min,
            brp_max=brp_max,
            brp_inc=brp_inc,
        )
        self._ctrl_out(
            GS_USB_BREQ_BITTIMING,
            _BITTIMING_STRUCT.pack(prop_seg, phase_seg1, phase_seg2, sjw, brp),
        )
        self._ctrl_out(GS_USB_BREQ_MODE, _MODE_STRUCT.pack(GS_CAN_MODE_START, 0))

    def _arm_isotp(self, *, enable: bool) -> None:
        flags = 0
        if enable:
            if self.is_extended_id and not (self.info.features & GS_ISOTP_FEAT_EXTENDED):
                raise TransportError(
                    "candleLight firmware does not advertise extended CAN ID support in hardware ISO-TP mode"
                )
            flags |= GS_ISOTP_CFG_ENABLE
            if self.is_extended_id:
                flags |= GS_ISOTP_CFG_EXTENDED_ID
            if self._pad_byte is not None:
                flags |= GS_ISOTP_CFG_PAD_ENABLE
            if self._hw_filter and (self.info.features & GS_ISOTP_FEAT_HW_FILTER):
                flags |= GS_ISOTP_CFG_HW_FILTER
            if self._handle_nrc78 and (self.info.features & GS_ISOTP_FEAT_NRC78):
                flags |= GS_ISOTP_CFG_HANDLE_NRC78
        payload = _CONFIG_STRUCT.pack(
            self.tx_id & (0x1FFFFFFF if self.is_extended_id else 0x7FF),
            self.rx_id & (0x1FFFFFFF if self.is_extended_id else 0x7FF),
            flags,
            (int(self._pad_byte) & 0xFF) if self._pad_byte is not None else 0x00,
            self._rx_block_size,
            self._rx_st_min,
            self._max_wft,
            self._n_bs_ms,
            self._n_cr_ms,
            self._pending_ms,
            self._max_pending_ms,
        )
        self._ctrl_out(GS_USB_BREQ_ISOTP_CONFIG, payload)
        if enable:
            verify = probe_candlelight_isotp(self._dev, channel=self._channel, timeout_ms=500)
            if verify is None or not verify.active:
                raise TransportError(
                    "candleLight hardware ISO-TP did not activate after GS_USB_BREQ_ISOTP_CONFIG "
                    "(verify CAN channel is started)"
                )
        self._armed = enable
        self._skip_stale_gs_usb = bool(enable and not self._manage_bus)

    def _reset_firmware_fsm(self) -> None:
        try:
            self._ctrl_out(GS_USB_BREQ_ISOTP_RESET, _RESET_STRUCT.pack(0), timeout_ms=500)
        except Exception:
            pass

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFF
        return self._seq

    def _exchange(self, cmd: int, pdu: bytes, *, timeout_s: float) -> bytes:
        if self._closed or not self._armed:
            raise TransportError("candleLight hardware ISO-TP transport is not open")
        if len(pdu) > self.info.max_pdu_size:
            raise TransportError(
                f"ISO-TP PDU length {len(pdu)} exceeds adapter max_pdu_size {self.info.max_pdu_size}"
            )
        seq = self._next_seq()
        timeout_ms = max(1, min(65535, int(round(max(0.05, float(timeout_s)) * 1000.0))))
        pkt = _REQ_HDR_STRUCT.pack(GS_ISOTP_PKT_MAGIC, seq, cmd, len(pdu), timeout_ms) + pdu

        try:
            written = self._dev.write(GS_USB_ENDPOINT_OUT, pkt, timeout=max(1000, timeout_ms + 1000))
        except Exception as exc:
            if _is_usb_disconnect_exc(exc):
                raise TransportDisconnectedError(f"candleLight USB write disconnected: {exc}") from exc
            if _is_usb_timeout_exc(exc):
                self._reset_firmware_fsm()
                raise TransportTimeoutError(f"candleLight USB Bulk OUT timed out: {exc}") from exc
            raise TransportError(f"candleLight USB Bulk OUT failed: {exc}") from exc
        if written is not None and int(written) != len(pkt):
            self._reset_firmware_fsm()
            raise TransportError(
                f"short candleLight USB Bulk OUT write ({written}/{len(pkt)} bytes)"
            )

        # Allow full NRC 0x78 budget + USB slack before host USB read times out.
        wait_budget_ms = max(timeout_ms, self._max_pending_ms if (cmd == GS_ISOTP_CMD_REQUEST and self._handle_nrc78) else timeout_ms)
        usb_read_timeout_ms = wait_budget_ms + 2000
        read_cap = _RESP_HDR_STRUCT.size + self.info.max_pdu_size + self.info.usb_mps

        deadline = self._clock() + (usb_read_timeout_ms / 1000.0)
        stale_discarded = 0
        zlp_discarded = 0
        seq_mismatch_discarded = 0
        mps = max(1, int(self.info.usb_mps))
        while True:
            rem_ms = max(100, int((deadline - self._clock()) * 1000.0))
            try:
                raw = bytes(self._dev.read(GS_USB_ENDPOINT_IN, read_cap, timeout=rem_ms))
            except Exception as exc:
                if _is_usb_disconnect_exc(exc):
                    raise TransportDisconnectedError(f"candleLight USB read disconnected: {exc}") from exc
                if _is_usb_timeout_exc(exc):
                    self._reset_firmware_fsm()
                    raise TransportTimeoutError(
                        f"candleLight hardware ISO-TP USB read timed out after {usb_read_timeout_ms / 1000.0:.2f}s"
                    ) from exc
                raise TransportError(f"candleLight USB Bulk IN failed: {exc}") from exc

            if len(raw) == 0:
                if zlp_discarded < 8 and self._clock() < deadline:
                    zlp_discarded += 1
                    continue
                raise TransportError("truncated candleLight ISO-TP response (0 bytes)")

            if len(raw) < _RESP_HDR_STRUCT.size:
                if self._skip_stale_gs_usb and stale_discarded < 256 and self._clock() < deadline:
                    stale_discarded += 1
                    continue
                raise TransportError(f"truncated candleLight ISO-TP response ({len(raw)} bytes)")

            magic, r_seq, status, rx_len, elapsed_100us = _RESP_HDR_STRUCT.unpack_from(raw, 0)
            if magic != GS_ISOTP_PKT_MAGIC and self._skip_stale_gs_usb:
                # If PAD_PKTS_TO_MAX_PKT_SIZE coalesced one or more usb_mps-sized gs_usb
                # frames ahead of our ISO-TP response inside a single read(), slice to the
                # aligned "IT" header matching our sequence number.
                aligned_found = False
                for off in range(mps, len(raw) - _RESP_HDR_STRUCT.size + 1, mps):
                    c_magic, c_seq, c_status, c_rx_len, c_elapsed = _RESP_HDR_STRUCT.unpack_from(raw, off)
                    if (
                        c_magic == GS_ISOTP_PKT_MAGIC
                        and c_seq == seq
                        and c_rx_len <= self.info.max_pdu_size
                        and len(raw) - off - _RESP_HDR_STRUCT.size >= c_rx_len
                    ):
                        raw = raw[off:]
                        magic, r_seq, status, rx_len, elapsed_100us = (
                            c_magic,
                            c_seq,
                            c_status,
                            c_rx_len,
                            c_elapsed,
                        )
                        aligned_found = True
                        break
                if not aligned_found:
                    if stale_discarded < 256 and self._clock() < deadline:
                        stale_discarded += 1
                        continue
                    raise TransportError(f"invalid candleLight ISO-TP response magic: {magic!r}")
            elif magic != GS_ISOTP_PKT_MAGIC:
                raise TransportError(f"invalid candleLight ISO-TP response magic: {magic!r}")

            self._skip_stale_gs_usb = False
            if r_seq != seq:
                # Discard stale out-of-order response from an earlier timed-out exchange.
                seq_mismatch_discarded += 1
                if seq_mismatch_discarded >= 32 or self._clock() >= deadline:
                    self._reset_firmware_fsm()
                    raise TransportTimeoutError(
                        f"candleLight ISO-TP sequence mismatch (got {r_seq}, expected {seq})"
                    )
                continue
            self.last_elapsed_ms = elapsed_100us / 10.0
            if status != GS_ISOTP_OK:
                desc = _STATUS_NAMES.get(status, f"status=0x{status:02X}")
                if status in _TIMEOUT_STATUSES:
                    raise TransportTimeoutError(f"candleLight HW ISO-TP {desc} (0x{self.rx_id:03X})")
                raise TransportError(f"candleLight HW ISO-TP error: {desc}")
            payload = raw[_RESP_HDR_STRUCT.size :]
            if len(payload) < rx_len:
                raise TransportError(
                    f"candleLight ISO-TP payload truncated: got {len(payload)}, header rx_len={rx_len}"
                )
            return payload[:rx_len]

    def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        raw = bytes(pdu)
        if not raw:
            raise TransportError("cannot send empty diagnostic PDU")
        return self._exchange(GS_ISOTP_CMD_REQUEST, raw, timeout_s=timeout_s)

    def send_only(self, pdu: bytes, *, timeout_s: float = 2.0) -> None:
        raw = bytes(pdu)
        if not raw:
            raise TransportError("cannot send empty diagnostic PDU")
        self._exchange(GS_ISOTP_CMD_SEND_ONLY, raw, timeout_s=timeout_s)

    def recv_only(self, *, timeout_s: float = 2.0) -> bytes:
        return self._exchange(GS_ISOTP_CMD_RECV_ONLY, b"", timeout_s=timeout_s)

    def flush(self) -> None:
        if self._closed or not self._armed:
            return
        try:
            self._exchange(GS_ISOTP_CMD_FLUSH, b"", timeout_s=0.5)
        except Exception:
            self._reset_firmware_fsm()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._manage_bus:
            # Stop the CAN channel first: firmware's GS_USB_BREQ_MODE(RESET) atomically
            # disables ISO-TP and CAN without reopening a window where flags=0 (20-byte)
            # raw gs_usb frames could queue into EP1 IN before a 24-byte HW_TIMESTAMP open.
            reset_ok = False
            try:
                self._ctrl_out(GS_USB_BREQ_MODE, _MODE_STRUCT.pack(GS_CAN_MODE_RESET, 0), timeout_ms=500)
                reset_ok = True
                self._armed = False
            except Exception:
                pass
            if not reset_ok and self._armed:
                try:
                    self._arm_isotp(enable=False)
                except Exception:
                    pass
        elif self._armed:
            last_disarm_exc: Exception | None = None
            for _attempt in range(2):
                try:
                    self._arm_isotp(enable=False)
                    last_disarm_exc = None
                    break
                except Exception as exc:
                    last_disarm_exc = exc
            if last_disarm_exc is not None:
                logger.warning(
                    "failed to disable candleLight hardware ISO-TP before returning borrowed gs_usb bus: %s",
                    last_disarm_exc,
                )
        if self._release_fn is not None:
            try:
                self._release_fn()
            except Exception:
                pass


def _find_gs_usb_devices(
    *,
    bus: int | None = None,
    address: int | None = None,
) -> list[Any]:
    ensure_pyusb_libusb_backend()
    import usb.core

    found: list[Any] = []
    seen_bus_addr: set[tuple[int, int]] = set()
    for vid, pid in GS_USB_VID_PIDS:
        kwargs: dict[str, Any] = {"find_all": True, "idVendor": vid, "idProduct": pid}
        if bus is not None:
            kwargs["bus"] = int(bus)
        if address is not None:
            kwargs["address"] = int(address)
        devs = usb.core.find(**kwargs)
        if devs is not None:
            for dev in devs:
                d_bus = getattr(dev, "bus", None)
                d_addr = getattr(dev, "address", None)
                if d_bus is not None and d_addr is not None:
                    key = (int(d_bus), int(d_addr))
                    if key in seen_bus_addr:
                        continue
                    seen_bus_addr.add(key)
                found.append(dev)
    found.sort(key=lambda d: (int(getattr(d, "bus", 0) or 0), int(getattr(d, "address", 0) or 0)))
    return found


def _candidate_gs_usb_devices(
    channel: str | int = "0",
    *,
    bus: int | None = None,
    address: int | None = None,
) -> tuple[list[Any], int]:
    """Return ``(candidate_devices, target_live_index)`` in probe order."""
    eff_bus = bus
    eff_addr = address
    idx: int | None = None
    serial_query: str | None = None
    if eff_bus is None and eff_addr is None:
        if isinstance(channel, int):
            if channel < 0:
                raise TransportError(f"invalid negative gs_usb channel {channel!r}")
            idx = channel
        else:
            cleaned = str(channel).strip()
            if not cleaned:
                idx = 0
            elif ":" in cleaned:
                left, right = cleaned.split(":", 1)
                try:
                    eff_bus = int(left.strip(), 0)
                    eff_addr = int(right.strip(), 0)
                except ValueError as exc:
                    raise TransportError(f"invalid gs_usb bus:address channel {channel!r}") from exc
            else:
                try:
                    idx = int(cleaned, 0)
                    if idx < 0:
                        raise TransportError(f"invalid negative gs_usb channel {channel!r}")
                except ValueError:
                    serial_query = cleaned

    devs = _find_gs_usb_devices(bus=eff_bus, address=eff_addr)
    if serial_query is not None:
        matched: list[Any] = []
        for dev in devs:
            try:
                sn = getattr(dev, "serial_number", None)
            except Exception:
                sn = None
            if sn is not None and str(sn).strip() == serial_query:
                matched.append(dev)
        if not matched:
            raise TransportError(f"invalid gs_usb channel or unknown USB serial {channel!r}")
        return matched, 0
    if eff_bus is not None or eff_addr is not None:
        return devs, 0
    return devs, max(0, int(idx or 0))


def _claim_usb_interface(dev: Any) -> Callable[[], None]:
    import usb.util

    detached = False
    try:
        if dev.is_kernel_driver_active(0):
            dev.detach_kernel_driver(0)
            detached = True
    except (NotImplementedError, Exception):
        pass
    try:
        try:
            active_cfg = dev.get_active_configuration()
        except Exception:
            active_cfg = None
        if active_cfg is None:
            try:
                dev.set_configuration()
            except Exception:
                pass
        usb.util.claim_interface(dev, 0)
    except Exception:
        if detached:
            try:
                dev.attach_kernel_driver(0)
            except Exception:
                pass
        try:
            usb.util.dispose_resources(dev)
        except Exception:
            pass
        raise

    def _release() -> None:
        try:
            usb.util.release_interface(dev, 0)
        except Exception:
            pass
        if detached:
            try:
                dev.attach_kernel_driver(0)
            except Exception:
                pass
        try:
            usb.util.dispose_resources(dev)
        except Exception:
            pass

    return _release


def try_open_candlelight_isotp_transport(
    *,
    channel: str | int = "0",
    bitrate: int = 500_000,
    tx_id: int = DEFAULT_TX_ID,
    rx_id: int = DEFAULT_RX_ID,
    is_extended_id: bool = False,
    bus: int | None = None,
    address: int | None = None,
) -> CandleLightIsoTpTransport | None:
    """Try opening a ``gs_usb`` adapter in hardware ISO-TP mode; return ``None`` if stock/absent."""
    try:
        import usb.core  # noqa: F401
    except ImportError:
        return None

    try:
        devs, target_idx = _candidate_gs_usb_devices(channel, bus=bus, address=address)
    except Exception:
        return None
    if not devs:
        return None

    live_seen = 0
    hung_addrs: list[str] = []
    for dev in devs:
        try:
            release = _claim_usb_interface(dev)
        except Exception as exc:
            if _is_usb_busy_exc(exc):
                if live_seen == target_idx:
                    return None
                live_seen += 1
            continue
        try:
            info = _probe_candlelight_isotp_checked(dev, channel=0)
        except _UsbControlTransferHungError as exc:
            # Do not call release()/dispose_resources() while the daemon probe thread
            # is still blocked inside libusb_control_transfer on this handle.
            logger.warning("%s", exc)
            hung_addrs.append(_format_usb_dev_addr(dev))
            continue
        if info is None:
            # Verify whether this handle is alive (stock candleLight) or a dead ghost USB entry.
            try:
                _ctrl_transfer_bounded(
                    dev,
                    USB_REQ_VENDOR_IFACE_IN,
                    GS_USB_BREQ_BT_CONST,
                    0,
                    0,
                    _BT_CONST_STRUCT.size,
                    timeout_ms=300,
                )
                is_alive = True
            except _UsbControlTransferHungError as exc:
                logger.warning("%s", exc)
                hung_addrs.append(_format_usb_dev_addr(dev))
                continue
            except Exception:
                is_alive = False
            release()
            if is_alive:
                if live_seen == target_idx:
                    return None
                live_seen += 1
            continue

        if live_seen != target_idx:
            release()
            live_seen += 1
            continue

        try:
            return CandleLightIsoTpTransport(
                dev,
                info=info,
                channel=0,
                bitrate=bitrate,
                tx_id=tx_id,
                rx_id=rx_id,
                is_extended_id=is_extended_id,
                manage_bus=True,
                release_fn=release,
            )
        except Exception:
            release()
            raise
    if hung_addrs:
        joined = ", ".join(hung_addrs)
        raise TransportError(
            f"gs_usb USB device(s) at {joined} did not complete EP0 control transfer "
            "(unresponsive macOS USB handle or stale virtual port; reconnect the adapter or restart the USB bridge)"
        )
    return None


def open_candlelight_isotp_transport(
    *,
    channel: str | int = "0",
    bitrate: int = 500_000,
    tx_id: int = DEFAULT_TX_ID,
    rx_id: int = DEFAULT_RX_ID,
    is_extended_id: bool = False,
    bus: int | None = None,
    address: int | None = None,
) -> CandleLightIsoTpTransport:
    """Open a patched ``candleLight`` hardware ISO-TP adapter (fail-closed if unavailable)."""
    try:
        import usb.core  # noqa: F401
    except ImportError as exc:
        raise TransportError(
            "pyusb is not installed (run with `uv run --with pyusb ...` or install pyusb)"
        ) from exc

    devs, target_idx = _candidate_gs_usb_devices(channel, bus=bus, address=address)
    if not devs:
        raise TransportError(f"no candleLight/gs_usb USB device found for channel {channel!r}")

    live_seen = 0
    last_claim_err: Exception | None = None
    hung_addrs: list[str] = []
    for dev in devs:
        try:
            release = _claim_usb_interface(dev)
        except Exception as exc:
            last_claim_err = exc
            if _is_usb_busy_exc(exc):
                if live_seen == target_idx:
                    raise TransportError(
                        f"candleLight USB device for channel {channel!r} is busy: {exc}"
                    ) from exc
                live_seen += 1
            continue
        try:
            info = _probe_candlelight_isotp_checked(dev, channel=0)
        except _UsbControlTransferHungError as exc:
            logger.warning("%s", exc)
            hung_addrs.append(_format_usb_dev_addr(dev))
            continue
        if info is None:
            try:
                _ctrl_transfer_bounded(
                    dev,
                    USB_REQ_VENDOR_IFACE_IN,
                    GS_USB_BREQ_BT_CONST,
                    0,
                    0,
                    _BT_CONST_STRUCT.size,
                    timeout_ms=300,
                )
                is_alive = True
            except _UsbControlTransferHungError as exc:
                logger.warning("%s", exc)
                hung_addrs.append(_format_usb_dev_addr(dev))
                continue
            except Exception:
                is_alive = False
            release()
            if is_alive:
                if live_seen == target_idx:
                    raise TransportError(
                        "candleLight device found, but it does not run hardware ISO-TP firmware "
                        "(GS_USB_BREQ_ISOTP_INFO not supported)"
                    )
                live_seen += 1
            continue

        if live_seen != target_idx:
            release()
            live_seen += 1
            continue

        try:
            return CandleLightIsoTpTransport(
                dev,
                info=info,
                channel=0,
                bitrate=bitrate,
                tx_id=tx_id,
                rx_id=rx_id,
                is_extended_id=is_extended_id,
                manage_bus=True,
                release_fn=release,
            )
        except Exception:
            release()
            raise

    if hung_addrs:
        joined = ", ".join(hung_addrs)
        raise TransportError(
            f"candleLight/gs_usb USB device(s) at {joined} did not complete EP0 control transfer "
            "(unresponsive macOS USB handle or stale virtual port; reconnect the adapter or restart the USB bridge)"
        )
    if last_claim_err is not None:
        raise TransportError(f"failed to claim candleLight USB interface 0: {last_claim_err}") from last_claim_err
    raise TransportError(f"no active candleLight/gs_usb USB device found for channel {channel!r}")


def extract_gs_usb_device_from_python_can(bus: Any) -> UsbDeviceLike | None:
    """Extract the underlying ``usb.core.Device`` from a native or ``python-can`` ``gs_usb`` bus."""
    clear_q = getattr(bus, "clear_rx_queue", None)
    if callable(clear_q):
        try:
            clear_q()
        except Exception:
            pass
    direct_dev = getattr(bus, "usb_dev", None)
    if direct_dev is not None and isinstance(direct_dev, UsbDeviceLike):
        return direct_dev

    # Legacy fallback for python-can GsUsbBus instances.
    gs_wrapper = getattr(bus, "gs_usb", None)
    if gs_wrapper is None:
        return None
    q = getattr(gs_wrapper, "_gs_rx_batch_queue", None)
    if q is not None:
        q.clear()
    dev = getattr(gs_wrapper, "gs_usb", None)
    if dev is not None and isinstance(dev, UsbDeviceLike):
        return dev
    return None


class NativeGsUsbBus:
    """Direct ``pyusb`` ``RawCanBus`` driver for ``gs_usb`` / ``candleLight`` adapters.

    Replaces ``gs-usb`` + ``can.interfaces.gs_usb`` and avoids ``libusb_reset_device()``
    on macOS, negotiates opt-in ``GS_CAN_FEATURE_BATCH_RX`` when advertised, bounds
    EP0 control transfers against hung handles, and recovers ``EP1 IN`` via
    ``SET_INTERFACE(0, 0)`` after idle timeouts on macOS ``AppleUSBUserHCI``.
    """

    supports_nonblocking_flush = False

    def __init__(
        self,
        usb_dev: UsbDeviceLike,
        *,
        channel: int = 0,
        bitrate: int = 500_000,
        flags: int | None = None,
        enable_batch_rx: bool = True,
        macos_ep1_recover: bool | None = None,
        release_fn: Callable[[], None] | None = None,
        ep0_hard_timeout_s: float | None = None,
        bt_const: tuple[int, ...] | None = None,
    ) -> None:
        self._dev = usb_dev
        self.channel = int(channel)
        self._bitrate = int(bitrate)
        self._enable_batch_rx = bool(enable_batch_rx)
        self._macos_ep1_recover = (sys.platform == "darwin") if macos_ep1_recover is None else bool(macos_ep1_recover)
        self._release_fn = release_fn
        self._ep0_hard_timeout_s = ep0_hard_timeout_s
        self._ctrl_lock = threading.Lock()
        self._tx_lock = threading.Lock()
        self._tx_seq = 0
        self._rx_queue: deque[CanFrame] = deque()
        self._closed = False
        self._ep0_hung = False
        self.device_flags = 0
        self._hw_timestamps = False
        self._batch_rx_enabled = False
        self._frame_size = _FRAME_NO_TS_STRUCT.size

        try:
            self._configure_and_start(flags=flags, bt_const=bt_const)
        except _UsbControlTransferHungError as exc:
            self._closed = True
            self._ep0_hung = True
            self._release_fn = None
            raise TransportError(str(exc)) from exc
        except Exception:
            self._closed = True
            if self._release_fn is not None and not self._ep0_hung:
                try:
                    self._release_fn()
                except Exception:
                    pass
                self._release_fn = None
            raise

    @property
    def usb_dev(self) -> UsbDeviceLike:
        """Underlying ``usb.core.Device`` handle for hardware ISO-TP handoff."""
        return self._dev

    @property
    def batch_rx_enabled(self) -> bool:
        return self._batch_rx_enabled

    def clear_rx_queue(self) -> None:
        """Discard any buffered frames unpacked from a previous batch Bulk IN read."""
        self._rx_queue.clear()

    def _ctrl_out(self, breq: int, payload: bytes, *, w_value: int | None = None, timeout_ms: int = 500) -> None:
        val = self.channel if w_value is None else int(w_value)
        with self._ctrl_lock:
            _ctrl_transfer_bounded(
                self._dev,
                USB_REQ_VENDOR_IFACE_OUT,
                int(breq),
                val & 0xFFFF,
                0,
                payload,
                timeout_ms=timeout_ms,
                hard_timeout_s=self._ep0_hard_timeout_s,
            )

    def _ctrl_in(self, breq: int, length: int, *, w_value: int | None = None, timeout_ms: int = 500) -> bytes:
        val = self.channel if w_value is None else int(w_value)
        with self._ctrl_lock:
            return bytes(
                _ctrl_transfer_bounded(
                    self._dev,
                    USB_REQ_VENDOR_IFACE_IN,
                    int(breq),
                    val & 0xFFFF,
                    0,
                    int(length),
                    timeout_ms=timeout_ms,
                    hard_timeout_s=self._ep0_hard_timeout_s,
                )
            )

    def _configure_and_start(self, *, flags: int | None, bt_const: tuple[int, ...] | None) -> None:
        if bt_const is None:
            bt_raw = self._ctrl_in(GS_USB_BREQ_BT_CONST, _BT_CONST_STRUCT.size)
            if len(bt_raw) != _BT_CONST_STRUCT.size:
                raise TransportError(f"unexpected GS_USB_BREQ_BT_CONST length {len(bt_raw)}")
            bt_const = _BT_CONST_STRUCT.unpack(bt_raw)
        self._ctrl_out(GS_USB_BREQ_HOST_FORMAT, struct.pack("<I", 0x0000BEEF), w_value=1)
        self._ctrl_out(GS_USB_BREQ_MODE, _MODE_STRUCT.pack(GS_CAN_MODE_RESET, 0))
        (
            feature,
            fclk_can,
            tseg1_min,
            tseg1_max,
            tseg2_min,
            tseg2_max,
            sjw_max,
            brp_min,
            brp_max,
            brp_inc,
        ) = bt_const
        prop_seg, phase_seg1, phase_seg2, sjw, brp = compute_gs_usb_bittiming(
            fclk_can,
            self._bitrate,
            tseg1_min=tseg1_min,
            tseg1_max=tseg1_max,
            tseg2_min=tseg2_min,
            tseg2_max=tseg2_max,
            sjw_max=sjw_max,
            brp_min=brp_min,
            brp_max=brp_max,
            brp_inc=brp_inc,
        )
        self._ctrl_out(
            GS_USB_BREQ_BITTIMING,
            _BITTIMING_STRUCT.pack(prop_seg, phase_seg1, phase_seg2, sjw, brp),
        )
        req_flags = (GS_CAN_MODE_NORMAL | GS_CAN_MODE_HW_TIMESTAMP) if flags is None else int(flags)
        if self._enable_batch_rx and not (req_flags & GS_CAN_FEATURE_PAD_PKTS_TO_MAX_PKT_SIZE):
            req_flags |= GS_CAN_FEATURE_BATCH_RX
        eff_flags = req_flags & int(feature)
        self._rx_queue.clear()
        if self._macos_ep1_recover:
            self._recover_ep1_after_timeout()
        self._ctrl_out(GS_USB_BREQ_MODE, _MODE_STRUCT.pack(GS_CAN_MODE_START, eff_flags))
        self.device_flags = eff_flags
        self._hw_timestamps = bool(eff_flags & GS_CAN_MODE_HW_TIMESTAMP)
        self._batch_rx_enabled = bool(eff_flags & GS_CAN_FEATURE_BATCH_RX)
        self._frame_size = _FRAME_TS_STRUCT.size if self._hw_timestamps else _FRAME_NO_TS_STRUCT.size

    def _recover_ep1_after_timeout(self) -> None:
        set_alt = getattr(self._dev, "set_interface_altsetting", None)
        if not callable(set_alt):
            return
        with self._tx_lock, self._ctrl_lock:
            if self._closed:
                return
            try:
                hard_s = self._ep0_hard_timeout_s if self._ep0_hard_timeout_s is not None else 2.0
                if sys.platform == "darwin" or self._ep0_hard_timeout_s is not None:
                    _run_with_hard_timeout(
                        lambda: set_alt(0, 0),
                        hard_timeout_s=hard_s,
                        desc=f"USB SET_INTERFACE(0,0) recovery on {_format_usb_dev_addr(self._dev)}",
                    )
                else:
                    set_alt(0, 0)
            except _UsbControlTransferHungError as exc:
                self._ep0_hung = True
                raise TransportDisconnectedError(str(exc)) from exc
            except Exception as exc:
                logger.debug("gs_usb EP1 IN SET_INTERFACE(0,0) recovery failed: %s", exc)

    def send(self, frame: CanFrame) -> None:
        if self._closed:
            raise TransportDisconnectedError("gs_usb bus is closed")
        raw_id = int(frame.arbitration_id) & (CAN_EFF_MASK if frame.is_extended_id else CAN_SFF_MASK)
        if frame.is_extended_id:
            raw_id |= CAN_EFF_FLAG
        payload = bytes(frame.data)
        dlc = min(len(payload), 8)
        padded = payload[:8].ljust(8, b"\x00")
        with self._tx_lock:
            if self._closed:
                raise TransportDisconnectedError("gs_usb bus is closed")
            echo_id = self._tx_seq & 0x7FFFFFFF
            self._tx_seq = (self._tx_seq + 1) & 0x7FFFFFFF
            if self._hw_timestamps:
                wire = _FRAME_TS_STRUCT.pack(echo_id, raw_id, dlc, self.channel, 0, 0, padded, 0)
            else:
                wire = _FRAME_NO_TS_STRUCT.pack(echo_id, raw_id, dlc, self.channel, 0, 0, padded)
            try:
                self._dev.write(GS_USB_ENDPOINT_OUT, wire, timeout=1000)
            except Exception as exc:
                raise TransportDisconnectedError(f"gs_usb send failed: {exc}") from exc

    def recv(self, timeout_s: float) -> CanFrame | None:
        if self._closed:
            return None
        if self._rx_queue:
            return self._rx_queue.popleft()
        if timeout_s <= 0.0:
            return None

        deadline = time.monotonic() + float(timeout_s)
        read_size = GS_USB_BATCH_RX_READ_SIZE if self._batch_rx_enabled else self._frame_size
        fsize = self._frame_size

        while not self._closed:
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                return None
            timeout_ms = max(1, round(rem * 1000.0))
            try:
                raw = self._dev.read(GS_USB_ENDPOINT_IN, read_size, timeout=timeout_ms)
            except Exception as exc:
                if self._closed:
                    return None
                if _is_usb_disconnect_exc(exc):
                    raise TransportDisconnectedError(f"gs_usb read disconnected: {exc}") from exc
                if _is_usb_timeout_exc(exc):
                    if self._macos_ep1_recover:
                        self._recover_ep1_after_timeout()
                    return None
                raise TransportDisconnectedError(f"gs_usb read failed: {exc}") from exc

            buf = raw if isinstance(raw, (bytes, bytearray)) else bytes(raw)
            n_bytes = len(buf)
            if n_bytes < fsize:
                if time.monotonic() >= deadline:
                    return None
                continue

            for off in range(0, n_bytes - fsize + 1, fsize):
                if self._hw_timestamps:
                    echo_id, raw_id, dlc, _ch, _fl, _res, raw_data, ts_us = _FRAME_TS_STRUCT.unpack_from(buf, off)
                    ts_s = ts_us / 1_000_000.0
                else:
                    echo_id, raw_id, dlc, _ch, _fl, _res, raw_data = _FRAME_NO_TS_STRUCT.unpack_from(buf, off)
                    ts_s = time.time()
                if echo_id != GS_USB_NONE_ECHO_ID:
                    continue
                if raw_id & (CAN_RTR_FLAG | CAN_ERR_FLAG):
                    continue
                is_ext = bool(raw_id & CAN_EFF_FLAG)
                arb_id = raw_id & (CAN_EFF_MASK if is_ext else CAN_SFF_MASK)
                eff_dlc = min(int(dlc), 8)
                self._rx_queue.append(
                    CanFrame(
                        arbitration_id=arb_id,
                        data=raw_data[:eff_dlc],
                        timestamp_s=ts_s,
                        is_extended_id=is_ext,
                    )
                )

            if self._rx_queue:
                return self._rx_queue.popleft()
            if time.monotonic() >= deadline:
                return None

        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._rx_queue.clear()
        if self._ep0_hung:
            self._release_fn = None
            return
        try:
            with self._ctrl_lock:
                _ctrl_transfer_bounded(
                    self._dev,
                    USB_REQ_VENDOR_IFACE_OUT,
                    GS_USB_BREQ_MODE,
                    self.channel & 0xFFFF,
                    0,
                    _MODE_STRUCT.pack(GS_CAN_MODE_RESET, 0),
                    timeout_ms=300,
                    hard_timeout_s=self._ep0_hard_timeout_s if self._ep0_hard_timeout_s is not None else 1.0,
                )
        except _UsbControlTransferHungError as exc:
            logger.warning("%s", exc)
            self._ep0_hung = True
            self._release_fn = None
            return
        except Exception:
            pass
        if self._release_fn is not None:
            rel = self._release_fn
            self._release_fn = None
            try:
                rel()
            except Exception:
                pass

    def shutdown(self) -> None:
        self.close()


def open_native_gs_usb_bus(
    *,
    channel: str | int = "0",
    bitrate: int = 500_000,
    bus: int | None = None,
    address: int | None = None,
    enable_batch_rx: bool = True,
    macos_ep1_recover: bool | None = None,
    ep0_hard_timeout_s: float | None = None,
) -> NativeGsUsbBus:
    """Open a ``gs_usb`` / ``candleLight`` adapter natively over ``pyusb`` (no ``gs-usb`` dependency)."""
    try:
        import usb.core  # noqa: F401
    except ImportError as exc:
        raise TransportError(
            "pyusb is not installed (run with `uv run --with pyusb ...` or install pyusb)"
        ) from exc

    devs, target_idx = _candidate_gs_usb_devices(channel, bus=bus, address=address)
    if not devs:
        raise TransportError(f"no candleLight/gs_usb USB device found for channel {channel!r}")

    live_seen = 0
    last_err: Exception | None = None
    hung_addrs: list[str] = []

    for dev in devs:
        try:
            release = _claim_usb_interface(dev)
        except Exception as exc:
            last_err = exc
            if _is_usb_busy_exc(exc):
                if live_seen == target_idx:
                    raise TransportError(
                        f"gs_usb USB device for channel {channel!r} is busy: {exc}"
                    ) from exc
                live_seen += 1
            continue

        try:
            # Read-only liveness/capability probe so non-target live adapters are never reset.
            bt_raw = bytes(
                _ctrl_transfer_bounded(
                    dev,
                    USB_REQ_VENDOR_IFACE_IN,
                    GS_USB_BREQ_BT_CONST,
                    0,
                    0,
                    _BT_CONST_STRUCT.size,
                    timeout_ms=500,
                    hard_timeout_s=ep0_hard_timeout_s,
                )
            )
            if len(bt_raw) != _BT_CONST_STRUCT.size:
                raise TransportError(f"unexpected GS_USB_BREQ_BT_CONST length {len(bt_raw)}")
            bt_const = _BT_CONST_STRUCT.unpack(bt_raw)
        except _UsbControlTransferHungError as exc:
            logger.warning("%s", exc)
            hung_addrs.append(_format_usb_dev_addr(dev))
            continue
        except Exception as exc:
            last_err = exc
            release()
            continue

        if live_seen != target_idx:
            release()
            live_seen += 1
            continue

        return NativeGsUsbBus(
            dev,
            channel=0,
            bitrate=bitrate,
            enable_batch_rx=enable_batch_rx,
            macos_ep1_recover=macos_ep1_recover,
            release_fn=release,
            ep0_hard_timeout_s=ep0_hard_timeout_s,
            bt_const=bt_const,
        )

    if hung_addrs:
        joined = ", ".join(hung_addrs)
        raise TransportError(
            f"gs_usb USB device(s) at {joined} did not complete EP0 control transfer "
            "(unresponsive macOS USB handle or stale virtual port; reconnect the adapter or restart the USB bridge)"
        )
    if last_err is not None:
        raise TransportError(f"failed to open gs_usb device for channel {channel!r}: {last_err}") from last_err
    raise TransportError(f"no active candleLight/gs_usb USB device found for channel {channel!r}")


__all__: Sequence[str] = (
    "CAN_EFF_FLAG",
    "CAN_EFF_MASK",
    "CAN_ERR_FLAG",
    "CAN_RTR_FLAG",
    "CAN_SFF_MASK",
    "CandleLightIsoTpInfo",
    "CandleLightIsoTpTransport",
    "GS_CAN_FEATURE_BATCH_RX",
    "GS_CAN_FEATURE_PAD_PKTS_TO_MAX_PKT_SIZE",
    "GS_CAN_MODE_HW_TIMESTAMP",
    "GS_CAN_MODE_NORMAL",
    "GS_ISOTP_CFG_ENABLE",
    "GS_ISOTP_CFG_EXTENDED_ID",
    "GS_ISOTP_CFG_HANDLE_NRC78",
    "GS_ISOTP_CFG_HW_FILTER",
    "GS_ISOTP_CFG_PAD_ENABLE",
    "GS_ISOTP_CMD_FLUSH",
    "GS_ISOTP_CMD_RECV_ONLY",
    "GS_ISOTP_CMD_REQUEST",
    "GS_ISOTP_CMD_SEND_ONLY",
    "GS_ISOTP_ERR_BAD_ARG",
    "GS_ISOTP_ERR_BAD_FRAME",
    "GS_ISOTP_ERR_CAN_TX",
    "GS_ISOTP_ERR_CANCELLED",
    "GS_ISOTP_ERR_N_BS_TIMEOUT",
    "GS_ISOTP_ERR_N_CR_TIMEOUT",
    "GS_ISOTP_ERR_OVERFLOW",
    "GS_ISOTP_ERR_PENDING_MAX",
    "GS_ISOTP_ERR_SEQ",
    "GS_ISOTP_ERR_TIMEOUT",
    "GS_ISOTP_ERR_WFT",
    "GS_ISOTP_FEAT_EXTENDED",
    "GS_ISOTP_FEAT_HW_FILTER",
    "GS_ISOTP_FEAT_NRC78",
    "GS_ISOTP_FEAT_STMIN_US",
    "GS_ISOTP_MAGIC",
    "GS_ISOTP_OK",
    "GS_ISOTP_PKT_MAGIC",
    "GS_ISOTP_PROTOCOL_VER",
    "GS_USB_BATCH_RX_READ_SIZE",
    "GS_USB_BREQ_BITTIMING",
    "GS_USB_BREQ_BT_CONST",
    "GS_USB_BREQ_HOST_FORMAT",
    "GS_USB_BREQ_ISOTP_CONFIG",
    "GS_USB_BREQ_ISOTP_INFO",
    "GS_USB_BREQ_ISOTP_RESET",
    "GS_USB_BREQ_MODE",
    "GS_USB_ENDPOINT_IN",
    "GS_USB_ENDPOINT_OUT",
    "GS_USB_NONE_ECHO_ID",
    "GS_USB_VID_PIDS",
    "NativeGsUsbBus",
    "UsbDeviceLike",
    "compute_gs_usb_bittiming",
    "ensure_pyusb_libusb_backend",
    "extract_gs_usb_device_from_python_can",
    "open_candlelight_isotp_transport",
    "open_native_gs_usb_bus",
    "probe_candlelight_isotp",
    "try_open_candlelight_isotp_transport",
)
