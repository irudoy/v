"""Thin ``hitachi_flasher`` adapter over the shared ``nulz-gsusb`` package.

Adapts ``nulz_gsusb.CandleLightIsoTpTransport`` and ``nulz_gsusb.NativeGsUsbBus``
to ``tools.hitachi_flasher.isotp`` frame types (``CanFrame``) and exception
hierarchy (``TransportError``, ``TransportTimeoutError``,
``TransportDisconnectedError``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

import nulz_gsusb as _gs
from nulz_gsusb import (
    CAN_EFF_FLAG,
    CAN_EFF_MASK,
    CAN_ERR_FLAG,
    CAN_RTR_FLAG,
    CAN_SFF_MASK,
    GS_CAN_FEATURE_BATCH_RX,
    GS_CAN_FEATURE_PAD_PKTS_TO_MAX_PKT_SIZE,
    GS_CAN_MODE_HW_TIMESTAMP,
    GS_CAN_MODE_NORMAL,
    GS_CAN_MODE_RESET,
    GS_CAN_MODE_START,
    GS_ISOTP_CFG_ENABLE,
    GS_ISOTP_CFG_EXTENDED_ID,
    GS_ISOTP_CFG_HANDLE_NRC78,
    GS_ISOTP_CFG_HW_FILTER,
    GS_ISOTP_CFG_PAD_ENABLE,
    GS_ISOTP_CMD_FLUSH,
    GS_ISOTP_CMD_RECV_ONLY,
    GS_ISOTP_CMD_REQUEST,
    GS_ISOTP_CMD_SEND_ONLY,
    GS_ISOTP_ERR_BAD_ARG,
    GS_ISOTP_ERR_BAD_FRAME,
    GS_ISOTP_ERR_CAN_TX,
    GS_ISOTP_ERR_CANCELLED,
    GS_ISOTP_ERR_N_BS_TIMEOUT,
    GS_ISOTP_ERR_N_CR_TIMEOUT,
    GS_ISOTP_ERR_OVERFLOW,
    GS_ISOTP_ERR_PENDING_MAX,
    GS_ISOTP_ERR_SEQ,
    GS_ISOTP_ERR_TIMEOUT,
    GS_ISOTP_ERR_WFT,
    GS_ISOTP_FEAT_EXTENDED,
    GS_ISOTP_FEAT_HW_FILTER,
    GS_ISOTP_FEAT_NRC78,
    GS_ISOTP_FEAT_STMIN_US,
    GS_ISOTP_MAGIC,
    GS_ISOTP_OK,
    GS_ISOTP_PKT_MAGIC,
    GS_ISOTP_PROTOCOL_VER,
    GS_USB_BATCH_RX_READ_SIZE,
    GS_USB_BREQ_BITTIMING,
    GS_USB_BREQ_BT_CONST,
    GS_USB_BREQ_HOST_FORMAT,
    GS_USB_BREQ_ISOTP_CONFIG,
    GS_USB_BREQ_ISOTP_INFO,
    GS_USB_BREQ_ISOTP_RESET,
    GS_USB_BREQ_MODE,
    GS_USB_ENDPOINT_IN,
    GS_USB_ENDPOINT_OUT,
    GS_USB_NONE_ECHO_ID,
    GS_USB_VID_PIDS,
    USB_REQ_VENDOR_IFACE_IN,
    USB_REQ_VENDOR_IFACE_OUT,
    CandleLightIsoTpInfo,
    GsUsbDisconnectedError,
    GsUsbError,
    GsUsbTimeoutError,
    UsbDeviceLike,
    ensure_pyusb_libusb_backend,
    extract_gs_usb_device_from_python_can,
    probe_candlelight_isotp,
)
from nulz_gsusb.usb_utils import claim_usb_interface as _claim_usb_interface

from tools.hitachi_flasher.isotp import (
    DEFAULT_RX_ID,
    DEFAULT_TX_ID,
    CanFrame,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)

logger = logging.getLogger("hitachi_flasher.candlelight_isotp")

# Module-level seams retained for test injection.
_find_gs_usb_devices = _gs.find_gs_usb_devices


def _candidate_gs_usb_devices(
    channel: str | int = "0",
    *,
    bus: int | None = None,
    address: int | None = None,
) -> tuple[list[Any], int]:
    try:
        return _gs.candidate_gs_usb_devices(
            channel,
            bus=bus,
            address=address,
            find_fn=_find_gs_usb_devices,
        )
    except GsUsbError as exc:
        raise _translate_error(exc) from exc


def _translate_error(exc: GsUsbError) -> TransportError:
    if isinstance(exc, GsUsbDisconnectedError):
        return TransportDisconnectedError(str(exc))
    if isinstance(exc, GsUsbTimeoutError):
        return TransportTimeoutError(str(exc))
    return TransportError(str(exc))


def compute_gs_usb_bittiming(  # noqa: PLR0913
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
    try:
        return _gs.compute_gs_usb_bittiming(
            fclk_can,
            bitrate,
            tseg1_min=tseg1_min,
            tseg1_max=tseg1_max,
            tseg2_min=tseg2_min,
            tseg2_max=tseg2_max,
            sjw_max=sjw_max,
            brp_min=brp_min,
            brp_max=brp_max,
            brp_inc=brp_inc,
            target_sample_point=target_sample_point,
        )
    except GsUsbError as exc:
        raise _translate_error(exc) from exc


class CandleLightIsoTpTransport:
    """``PduTransport`` driving hardware ISO-TP inside patched ``candleLight`` firmware."""

    def __init__(  # noqa: PLR0913
        self,
        usb_dev: UsbDeviceLike | None = None,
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
        clock: Callable[[], float] | None = None,
        ep0_hard_timeout_s: float | None = None,
        _inner: _gs.CandleLightIsoTpTransport | None = None,
    ) -> None:
        if _inner is not None:
            self._inner = _inner
        else:
            if usb_dev is None:
                raise TransportError(
                    "usb_dev is required when constructing CandleLightIsoTpTransport directly"
                )
            kwargs: dict[str, Any] = {
                "info": info,
                "channel": channel,
                "bitrate": bitrate,
                "tx_id": tx_id,
                "rx_id": rx_id,
                "is_extended_id": is_extended_id,
                "pad_byte": pad_byte,
                "rx_block_size": rx_block_size,
                "rx_st_min": rx_st_min,
                "max_wft": max_wft,
                "n_bs_ms": n_bs_ms,
                "n_cr_ms": n_cr_ms,
                "pending_ms": pending_ms,
                "max_pending_ms": max_pending_ms,
                "hw_filter": hw_filter,
                "handle_nrc78": handle_nrc78,
                "manage_bus": manage_bus,
                "release_fn": release_fn,
                "ep0_hard_timeout_s": ep0_hard_timeout_s,
            }
            if clock is not None:
                kwargs["clock"] = clock
            try:
                self._inner = _gs.CandleLightIsoTpTransport(usb_dev, **kwargs)
            except GsUsbError as exc:
                raise _translate_error(exc) from exc

    @classmethod
    def from_inner(cls, inner: _gs.CandleLightIsoTpTransport) -> CandleLightIsoTpTransport:
        return cls(_inner=inner)

    @property
    def tx_id(self) -> int:
        return self._inner.tx_id

    @property
    def rx_id(self) -> int:
        return self._inner.rx_id

    @property
    def is_extended_id(self) -> bool:
        return self._inner.is_extended_id

    @property
    def info(self) -> CandleLightIsoTpInfo:
        return self._inner.info

    @property
    def last_elapsed_ms(self) -> float | None:
        return self._inner.last_elapsed_ms

    def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        try:
            return self._inner.request(pdu, timeout_s=timeout_s)
        except GsUsbError as exc:
            raise _translate_error(exc) from exc

    def send_only(self, pdu: bytes, *, timeout_s: float = 2.0) -> None:
        try:
            self._inner.send_only(pdu, timeout_s=timeout_s)
        except GsUsbError as exc:
            raise _translate_error(exc) from exc

    def recv_only(self, *, timeout_s: float = 2.0) -> bytes:
        try:
            return self._inner.recv_only(timeout_s=timeout_s)
        except GsUsbError as exc:
            raise _translate_error(exc) from exc

    def flush(self) -> None:
        self._inner.flush()

    def close(self) -> None:
        self._inner.close()


def try_open_candlelight_isotp_transport(  # noqa: PLR0913
    *,
    channel: str | int = "0",
    bitrate: int = 500_000,
    tx_id: int = DEFAULT_TX_ID,
    rx_id: int = DEFAULT_RX_ID,
    is_extended_id: bool = False,
    bus: int | None = None,
    address: int | None = None,
    ep0_hard_timeout_s: float | None = None,
) -> CandleLightIsoTpTransport | None:
    """Try opening a ``gs_usb`` adapter in hardware ISO-TP mode; return ``None`` if stock/absent."""
    try:
        inner = _gs.try_open_candlelight_isotp_transport(
            channel=channel,
            bitrate=bitrate,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_extended_id,
            bus=bus,
            address=address,
            find_fn=_find_gs_usb_devices,
            claim_fn=_claim_usb_interface,
            ep0_hard_timeout_s=ep0_hard_timeout_s,
        )
    except GsUsbError as exc:
        raise _translate_error(exc) from exc
    if inner is None:
        return None
    return CandleLightIsoTpTransport.from_inner(inner)


def open_candlelight_isotp_transport(  # noqa: PLR0913
    *,
    channel: str | int = "0",
    bitrate: int = 500_000,
    tx_id: int = DEFAULT_TX_ID,
    rx_id: int = DEFAULT_RX_ID,
    is_extended_id: bool = False,
    bus: int | None = None,
    address: int | None = None,
    ep0_hard_timeout_s: float | None = None,
) -> CandleLightIsoTpTransport:
    """Open a patched ``candleLight`` hardware ISO-TP adapter (fail-closed if unavailable)."""
    try:
        inner = _gs.open_candlelight_isotp_transport(
            channel=channel,
            bitrate=bitrate,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_extended_id,
            bus=bus,
            address=address,
            find_fn=_find_gs_usb_devices,
            claim_fn=_claim_usb_interface,
            ep0_hard_timeout_s=ep0_hard_timeout_s,
        )
    except GsUsbError as exc:
        raise _translate_error(exc) from exc
    return CandleLightIsoTpTransport.from_inner(inner)


class NativeGsUsbBus:
    """``RawCanBus`` adapter around ``nulz_gsusb.NativeGsUsbBus``."""

    supports_nonblocking_flush = False

    def __init__(  # noqa: PLR0913
        self,
        usb_dev: UsbDeviceLike | None = None,
        *,
        channel: int = 0,
        bitrate: int = 500_000,
        flags: int | None = None,
        enable_batch_rx: bool = True,
        macos_ep1_recover: bool | None = None,
        release_fn: Callable[[], None] | None = None,
        ep0_hard_timeout_s: float | None = None,
        bt_const: tuple[int, ...] | None = None,
        _inner: _gs.NativeGsUsbBus | None = None,
    ) -> None:
        if _inner is not None:
            self._inner = _inner
        else:
            if usb_dev is None:
                raise TransportError(
                    "usb_dev is required when constructing NativeGsUsbBus directly"
                )
            try:
                self._inner = _gs.NativeGsUsbBus(
                    channel=channel,
                    bitrate=bitrate,
                    flags=flags,
                    receive_own_messages=False,
                    enable_batch_rx=enable_batch_rx,
                    macos_ep1_recover=macos_ep1_recover,
                    device=usb_dev,
                    release_fn=release_fn,
                    ep0_hard_timeout_s=ep0_hard_timeout_s,
                    bt_const=bt_const,
                )
            except GsUsbError as exc:
                raise _translate_error(exc) from exc

    @classmethod
    def from_inner(cls, inner: _gs.NativeGsUsbBus) -> NativeGsUsbBus:
        return cls(_inner=inner)

    @property
    def usb_dev(self) -> UsbDeviceLike:
        return self._inner.usb_dev

    @property
    def channel(self) -> int:
        return self._inner.channel

    @property
    def device_flags(self) -> int:
        return self._inner.device_flags

    @property
    def batch_rx_enabled(self) -> bool:
        return self._inner.batch_rx_enabled

    def clear_rx_queue(self) -> None:
        self._inner.clear_rx_queue()

    def send(self, frame: CanFrame) -> None:
        try:
            self._inner.send_frame(
                int(frame.arbitration_id),
                bytes(frame.data),
                is_extended_id=bool(frame.is_extended_id),
                timeout_s=1.0,
            )
        except GsUsbError as exc:
            raise TransportDisconnectedError(str(exc)) from exc

    def recv(self, timeout_s: float) -> CanFrame | None:
        while True:
            try:
                frame = self._inner.recv(timeout=timeout_s)
            except GsUsbError as exc:
                raise TransportDisconnectedError(str(exc)) from exc
            if frame is None:
                return None
            if frame.is_remote_frame or frame.is_error_frame:
                continue
            return CanFrame(
                arbitration_id=frame.arbitration_id,
                data=frame.data,
                timestamp_s=frame.timestamp,
                is_extended_id=frame.is_extended_id,
            )

    def close(self) -> None:
        self._inner.shutdown()

    def shutdown(self) -> None:
        self._inner.shutdown()


def open_native_gs_usb_bus(  # noqa: PLR0913
    *,
    channel: str | int = "0",
    bitrate: int = 500_000,
    bus: int | None = None,
    address: int | None = None,
    enable_batch_rx: bool = True,
    macos_ep1_recover: bool | None = None,
    ep0_hard_timeout_s: float | None = None,
) -> NativeGsUsbBus:
    """Open a ``gs_usb`` / ``candleLight`` adapter natively over ``pyusb`` via ``nulz-gsusb``."""
    try:
        inner = _gs.NativeGsUsbBus(
            channel=channel,
            bitrate=bitrate,
            bus=bus,
            address=address,
            receive_own_messages=False,
            enable_batch_rx=enable_batch_rx,
            macos_ep1_recover=macos_ep1_recover,
            find_fn=_find_gs_usb_devices,
            claim_fn=_claim_usb_interface,
            ep0_hard_timeout_s=ep0_hard_timeout_s,
        )
    except GsUsbError as exc:
        raise _translate_error(exc) from exc
    return NativeGsUsbBus.from_inner(inner)


__all__: Sequence[str] = (
    "CAN_EFF_FLAG",
    "CAN_EFF_MASK",
    "CAN_ERR_FLAG",
    "CAN_RTR_FLAG",
    "CAN_SFF_MASK",
    "GS_CAN_FEATURE_BATCH_RX",
    "GS_CAN_FEATURE_PAD_PKTS_TO_MAX_PKT_SIZE",
    "GS_CAN_MODE_HW_TIMESTAMP",
    "GS_CAN_MODE_NORMAL",
    "GS_CAN_MODE_RESET",
    "GS_CAN_MODE_START",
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
    "GS_ISOTP_ERR_CANCELLED",
    "GS_ISOTP_ERR_CAN_TX",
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
    "USB_REQ_VENDOR_IFACE_IN",
    "USB_REQ_VENDOR_IFACE_OUT",
    "CandleLightIsoTpInfo",
    "CandleLightIsoTpTransport",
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
