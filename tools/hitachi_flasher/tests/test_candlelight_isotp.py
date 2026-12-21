"""Unit tests for patched candleLight hardware ISO-TP host transport."""

from __future__ import annotations

import struct
from typing import Any
from unittest.mock import patch

import pytest

from tools.hitachi_flasher.candlelight_isotp import (
    GS_CAN_MODE_RESET,
    GS_CAN_MODE_START,
    GS_ISOTP_CFG_ENABLE,
    GS_ISOTP_CFG_HANDLE_NRC78,
    GS_ISOTP_CFG_HW_FILTER,
    GS_ISOTP_CFG_PAD_ENABLE,
    GS_ISOTP_CMD_FLUSH,
    GS_ISOTP_CMD_REQUEST,
    GS_ISOTP_ERR_N_BS_TIMEOUT,
    GS_ISOTP_ERR_SEQ,
    GS_ISOTP_ERR_TIMEOUT,
    GS_ISOTP_FEAT_EXTENDED,
    GS_ISOTP_FEAT_HW_FILTER,
    GS_ISOTP_FEAT_NRC78,
    GS_ISOTP_FEAT_STMIN_US,
    GS_ISOTP_MAGIC,
    GS_ISOTP_OK,
    GS_ISOTP_PKT_MAGIC,
    GS_ISOTP_PROTOCOL_VER,
    GS_USB_BREQ_BITTIMING,
    GS_USB_BREQ_BT_CONST,
    GS_USB_BREQ_HOST_FORMAT,
    GS_USB_BREQ_ISOTP_CONFIG,
    GS_USB_BREQ_ISOTP_INFO,
    GS_USB_BREQ_ISOTP_RESET,
    GS_USB_BREQ_MODE,
    GS_USB_ENDPOINT_IN,
    GS_USB_ENDPOINT_OUT,
    CandleLightIsoTpTransport,
    compute_gs_usb_bittiming,
    probe_candlelight_isotp,
)
from tools.hitachi_flasher.isotp import (
    IsoTpTransport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
    open_python_can_transport,
)
from tools.hitachi_flasher.protocol import HitachiCanFlasher, HitachiFlasherConfig
from tools.hitachi_flasher.simulator import (
    HitachiEcuSimulator,
    build_synthetic_rom,
    recalc_dual_sum16,
)


class FakeCandleLightUsb:
    """In-memory fake USB device emulating patched candleLight_fw (EP0 + EP1/EP2)."""

    def __init__(
        self,
        *,
        isotp_supported: bool = True,
        pdu_handler: Any = None,
        fclk_can: int = 48_000_000,
    ) -> None:
        self.isotp_supported = isotp_supported
        self.pdu_handler = pdu_handler
        self.fclk_can = fclk_can
        self.bus: int | None = None
        self.address: int | None = None
        self.ctrl_log: list[tuple[int, int, int, bytes]] = []
        self.isotp_enabled = False
        self.last_config: tuple[int, ...] | None = None
        self.reset_calls = 0
        self._pending_reads: list[bytes] = []

    def ctrl_transfer(
        self,
        bmRequestType: int,  # noqa: N803
        bRequest: int,  # noqa: N803
        wValue: int = 0,  # noqa: N803
        wIndex: int = 0,  # noqa: N803
        data_or_wLength: Any = None,  # noqa: N803
        timeout: int | None = None,
    ) -> bytes:
        is_in = bool(bmRequestType & 0x80)
        if is_in:
            self.ctrl_log.append((bmRequestType, bRequest, wValue, b""))
            if bRequest == GS_USB_BREQ_BT_CONST:
                return struct.pack(
                    "<10I",
                    0,
                    self.fclk_can,
                    1,
                    16,
                    1,
                    8,
                    4,
                    1,
                    1024,
                    1,
                )
            if bRequest == GS_USB_BREQ_ISOTP_INFO:
                if not self.isotp_supported:
                    raise OSError("USB pipe stall")
                feats = (
                    GS_ISOTP_FEAT_HW_FILTER
                    | GS_ISOTP_FEAT_NRC78
                    | GS_ISOTP_FEAT_EXTENDED
                    | GS_ISOTP_FEAT_STMIN_US
                )
                return struct.pack(
                    "<4sHHIBBH",
                    GS_ISOTP_MAGIC,
                    GS_ISOTP_PROTOCOL_VER,
                    512,
                    feats,
                    1 if self.isotp_enabled else 0,
                    32,
                    0,
                )
            raise OSError(f"unexpected IN ctrl 0x{bRequest:02X}")

        payload = bytes(data_or_wLength or b"")
        self.ctrl_log.append((bmRequestType, bRequest, wValue, payload))
        if bRequest == GS_USB_BREQ_ISOTP_CONFIG:
            if not self.isotp_supported:
                raise OSError("USB pipe stall")
            fields = struct.unpack("<IIIBBBBHHHH", payload)
            self.last_config = fields
            self.isotp_enabled = bool(fields[2] & GS_ISOTP_CFG_ENABLE)
        elif bRequest == GS_USB_BREQ_ISOTP_RESET:
            self.reset_calls += 1
        elif bRequest == GS_USB_BREQ_MODE:
            self.isotp_enabled = False
        return b""

    def write(self, endpoint: int, data: bytes, timeout: int | None = None) -> int:
        assert endpoint == GS_USB_ENDPOINT_OUT
        assert self.isotp_enabled
        magic, seq, cmd, tx_len, timeout_ms = struct.unpack_from("<2sBBHH", data, 0)
        assert magic == GS_ISOTP_PKT_MAGIC
        pdu = data[8 : 8 + tx_len]
        if cmd == GS_ISOTP_CMD_FLUSH:
            self._pending_reads.append(
                struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, seq, GS_ISOTP_OK, 0, 1)
            )
            return len(data)
        if self.pdu_handler is not None:
            status, resp, elapsed_100us = self.pdu_handler(cmd, pdu, timeout_ms, seq)
            self._pending_reads.append(
                struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, seq, status, len(resp), elapsed_100us)
                + resp
            )
        return len(data)

    def read(self, endpoint: int, size_or_buffer: int, timeout: int | None = None) -> bytes:
        assert endpoint == GS_USB_ENDPOINT_IN
        if not self._pending_reads:
            err = TimeoutError("Operation timed out")
            err.errno = 60  # type: ignore[attr-defined]
            raise err
        return self._pending_reads.pop(0)


def test_compute_gs_usb_bittiming_48mhz_standard_rates() -> None:
    for rate in (125_000, 250_000, 500_000, 1_000_000):
        prop, p1, p2, sjw, brp = compute_gs_usb_bittiming(48_000_000, rate)
        tq = 1 + prop + p1 + p2
        actual = 48_000_000 / (brp * tq)
        assert actual == pytest.approx(rate, rel=1e-6)
        assert 1 <= sjw <= 4
        assert 0.75 <= (1 + prop + p1) / tq <= 0.90


def test_probe_candlelight_isotp_detects_patched_and_stock() -> None:
    patched = FakeCandleLightUsb(isotp_supported=True)
    info = probe_candlelight_isotp(patched)
    assert info is not None
    assert info.version == 1
    assert info.max_pdu_size == 512
    assert info.usb_mps == 32
    assert info.active is False

    stock = FakeCandleLightUsb(isotp_supported=False)
    assert probe_candlelight_isotp(stock) is None


def test_owned_and_borrowed_lifecycle() -> None:
    released = []
    dev = FakeCandleLightUsb(
        pdu_handler=lambda cmd, pdu, _t, _s: (
            GS_ISOTP_OK,
            bytes(((pdu[0] + 0x40) & 0xFF,)) + pdu[1:],
            158,
        )
    )
    tr = CandleLightIsoTpTransport(
        dev, bitrate=500_000, manage_bus=True, release_fn=lambda: released.append(True)
    )
    breqs = [entry[1] for entry in dev.ctrl_log]
    assert GS_USB_BREQ_HOST_FORMAT in breqs
    assert GS_USB_BREQ_BT_CONST in breqs
    assert GS_USB_BREQ_BITTIMING in breqs
    assert GS_USB_BREQ_MODE in breqs
    assert GS_USB_BREQ_ISOTP_CONFIG in breqs
    assert dev.isotp_enabled is True
    assert dev.last_config is not None
    assert dev.last_config[0] == 0x7E0
    assert dev.last_config[1] == 0x7E8
    assert dev.last_config[2] == (
        GS_ISOTP_CFG_ENABLE
        | GS_ISOTP_CFG_PAD_ENABLE
        | GS_ISOTP_CFG_HW_FILTER
        | GS_ISOTP_CFG_HANDLE_NRC78
    )

    resp = tr.request(b"\x10\x85")
    assert resp == b"\x50\x85"
    assert tr.last_elapsed_ms == pytest.approx(15.8)

    tr.flush()
    tr.close()
    assert dev.isotp_enabled is False
    assert released == [True]
    # Owned close must issue GS_CAN_MODE_RESET directly without an intermediate
    # ISOTP_CONFIG(disable) that would leak 20-byte frames into EP1 IN.
    owned_breqs_after_close = [entry[1] for entry in dev.ctrl_log]
    assert owned_breqs_after_close.count(GS_USB_BREQ_ISOTP_CONFIG) == 1
    assert owned_breqs_after_close[-1] == GS_USB_BREQ_MODE
    mode_payloads = [p for _, b, _, p in dev.ctrl_log if b == GS_USB_BREQ_MODE]
    assert struct.unpack("<II", mode_payloads[0])[0] == GS_CAN_MODE_RESET
    assert struct.unpack("<II", mode_payloads[1])[0] == GS_CAN_MODE_START
    assert struct.unpack("<II", mode_payloads[-1])[0] == GS_CAN_MODE_RESET

    # Borrowed mode (manage_bus=False) must NOT touch BITTIMING or MODE,
    # and must drain any stale pre-buffered gs_usb frames from OS USB IN queue.
    borrowed_dev = FakeCandleLightUsb(
        pdu_handler=lambda cmd, pdu, _t, _s: (GS_ISOTP_OK, b"\x50\xc0", 12)
    )
    borrowed_dev._pending_reads.append(b"\xff" * 24)  # stale raw gs_usb broadcast frame
    tr_b = CandleLightIsoTpTransport(borrowed_dev, manage_bus=False)
    assert tr_b.request(b"\x10\xc0") == b"\x50\xc0"
    tr_b.close()
    borrowed_breqs = [entry[1] for entry in borrowed_dev.ctrl_log]
    assert GS_USB_BREQ_BITTIMING not in borrowed_breqs
    assert GS_USB_BREQ_MODE not in borrowed_breqs
    assert borrowed_breqs.count(GS_USB_BREQ_ISOTP_CONFIG) == 2
    assert borrowed_dev.isotp_enabled is False


def test_error_mapping_stale_seq_and_usb_timeout_reset() -> None:
    def _handler(cmd: int, pdu: bytes, _t: int, seq: int) -> tuple[int, bytes, int]:
        if pdu == b"\x01":
            return GS_ISOTP_ERR_N_BS_TIMEOUT, b"", 5000
        if pdu == b"\x02":
            return GS_ISOTP_ERR_SEQ, b"", 10
        if pdu == b"\x03":
            return GS_ISOTP_ERR_TIMEOUT, b"", 20000
        return GS_ISOTP_OK, b"\x50\xc0", 25

    dev = FakeCandleLightUsb(pdu_handler=_handler)
    tr = CandleLightIsoTpTransport(dev, manage_bus=False)

    with pytest.raises(TransportTimeoutError, match="N_Bs"):
        tr.request(b"\x01")
    with pytest.raises(TransportError, match="sequence"):
        tr.request(b"\x02")
    with pytest.raises(TransportTimeoutError, match="response timeout"):
        tr.request(b"\x03")

    # Stale out-of-order response with wrong seq must be discarded in favor of matching seq.
    dev._pending_reads.append(
        struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, 0xEE, GS_ISOTP_OK, 2, 1) + b"\x7f\x10"
    )
    assert tr.request(b"\x10\xc0") == b"\x50\xc0"

    # USB read timeout must issue ISOTP_RESET to resync firmware FSM.
    dev.pdu_handler = None
    with pytest.raises(TransportTimeoutError):
        tr.request(b"\x10\xc0", timeout_s=0.05)
    assert dev.reset_calls == 1

    # USB disconnect raises TransportDisconnectedError.
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        err = OSError("No such device (it may have been disconnected)")
        err.errno = 19
        raise err

    dev.write = _boom  # type: ignore[method-assign]
    with pytest.raises(TransportDisconnectedError):
        tr.request(b"\x10\xc0")
    tr.close()


def test_end_to_end_hitachi_flasher_through_candlelight_isotp_wire() -> None:
    """Drive full identify + read + 34 81 cal-only write across the exact USB wire protocol."""
    stock_rom = build_synthetic_rom(rom_size=0x100000)
    tuned_rom = bytearray(stock_rom)
    tuned_rom[0x1FF00:0x1FF04] = b"\xde\xad\xbe\xef"
    recalc_dual_sum16(tuned_rom)
    tuned_bytes = bytes(tuned_rom)

    sim = HitachiEcuSimulator(stock_rom)
    tick = [0.0]

    def _sim_clock() -> float:
        tick[0] += 0.001
        return tick[0]

    ecu_isotp = IsoTpTransport(sim, clock=_sim_clock, sleep=lambda _s: None)

    def _on_chip_isotp(cmd: int, pdu: bytes, timeout_ms: int, _seq: int) -> tuple[int, bytes, int]:
        assert cmd == GS_ISOTP_CMD_REQUEST
        resp = ecu_isotp.request(pdu, timeout_s=timeout_ms / 1000.0)
        return GS_ISOTP_OK, resp, 160

    usb_dev = FakeCandleLightUsb(pdu_handler=_on_chip_isotp)
    hw_transport = CandleLightIsoTpTransport(usb_dev, manage_bus=True, clock=_sim_clock)
    cfg = HitachiFlasherConfig(
        erase_poll_interval_s=0.0,
        verify_poll_interval_s=0.0,
        post_reset_delay_s=0.0,
        voltage_poll_interval_s=0.0,
    )
    flasher = HitachiCanFlasher(hw_transport, config=cfg, clock=_sim_clock, sleep=lambda _s: None)

    ident = flasher.identify()
    assert ident.in_bootloader is False
    assert ident.rom_size == 0x100000

    cal_before = flasher.read_memory(0x8200, 0x200)
    assert cal_before == stock_rom[0x8200:0x8400]

    report = flasher.write_calibrations(tuned_bytes, reference_image=stock_rom)
    assert report.ok is True
    assert report.blocks_written == (0x20000 - 0x8200) // 0x80
    assert bytes(sim.flash[0x8200:0x20000]) == tuned_bytes[0x8200:0x20000]
    hw_transport.close()
    assert usb_dev.isotp_enabled is False


def test_open_python_can_transport_autodetects_gs_usb_hw_isotp() -> None:
    dev = FakeCandleLightUsb()
    fake_hw = CandleLightIsoTpTransport(dev, manage_bus=False)
    with patch(
        "tools.hitachi_flasher.candlelight_isotp.try_open_candlelight_isotp_transport",
        return_value=fake_hw,
    ) as mock_try:
        transport, closer = open_python_can_transport(
            interface="gs_usb",
            channel="0",
            bitrate=500_000,
        )
    assert transport is fake_hw
    assert closer is fake_hw
    mock_try.assert_called_once()
    fake_hw.close()


def test_bittiming_high_clock_mcan_computes_nonunit_sjw() -> None:
    """80/170 MHz M_CAN clocks must pick SJW > 1 (not hardcoded 1) and handle brp_min=0 safely."""
    prop, p1, p2, sjw, brp = compute_gs_usb_bittiming(
        80_000_000,
        500_000,
        tseg1_max=256,
        tseg2_max=128,
        sjw_max=128,
        brp_min=0,
        brp_max=512,
    )
    tq = 1 + prop + p1 + p2
    assert 80_000_000 / (brp * tq) == pytest.approx(500_000, rel=1e-4)
    assert sjw == min(128, p1, p2)
    assert sjw >= 10


def test_arm_verification_short_write_zlp_coalesced_and_io_error() -> None:
    """Verify arm check, short write, ZLP discard, coalesced PAD_PKTS, and LIBUSB_ERROR_IO."""
    # 1) If firmware never flips active=1 after ISOTP_CONFIG, __init__ must fail and RESET bus.
    dev_stuck = FakeCandleLightUsb()
    orig_ctrl = dev_stuck.ctrl_transfer

    def _never_activate(
        bmRequestType: int,  # noqa: N803
        bRequest: int,  # noqa: N803
        wValue: int = 0,  # noqa: N803
        wIndex: int = 0,  # noqa: N803
        data_or_wLength: Any = None,  # noqa: N803
        timeout: int | None = None,
    ) -> bytes:
        res = orig_ctrl(bmRequestType, bRequest, wValue, wIndex, data_or_wLength, timeout)
        if bRequest == GS_USB_BREQ_ISOTP_CONFIG:
            dev_stuck.isotp_enabled = False
        return res

    dev_stuck.ctrl_transfer = _never_activate  # type: ignore[method-assign]
    with pytest.raises(TransportError, match="did not activate"):
        CandleLightIsoTpTransport(dev_stuck, manage_bus=True)
    mode_resets = [
        p
        for _, b, _, p in dev_stuck.ctrl_log
        if b == GS_USB_BREQ_MODE and struct.unpack("<II", p)[0] == GS_CAN_MODE_RESET
    ]
    assert len(mode_resets) >= 2  # initial RESET + rollback RESET on failed arm

    # 2) Borrowed mode: >16 stale gs_usb frames, coalesced 32B frame + "IT", and stray 0-byte ZLP.
    dev = FakeCandleLightUsb(pdu_handler=lambda _c, p, _t, _s: (GS_ISOTP_OK, b"\x50\xc0", 2))
    tr = CandleLightIsoTpTransport(dev, manage_bus=False)
    for _ in range(25):
        dev._pending_reads.append(b"\x00" * 20)
    # Coalesced 32B padded gs_usb frame + valid "IT" response for seq=1!
    expected_seq = 1
    coalesced = (
        (b"\xaa" * 32)
        + struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, expected_seq, GS_ISOTP_OK, 2, 5)
        + b"\x50\xc0"
    )
    dev._pending_reads.append(coalesced)
    assert tr.request(b"\x10\xc0") == b"\x50\xc0"
    # Consume the auto-generated response queued by FakeCandleLightUsb.write() before ZLP test.
    dev._pending_reads.clear()

    # Stray 0-byte ZLP must be discarded even after _skip_stale_gs_usb is False.
    dev._pending_reads.append(b"")
    assert tr.request(b"\x10\xc0") == b"\x50\xc0"

    # Short write triggers firmware reset and TransportError.
    orig_write = dev.write

    def _short_write(endpoint: int, data: bytes, timeout: int | None = None) -> int:
        del endpoint, timeout
        return len(data) - 1

    dev.write = _short_write  # type: ignore[method-assign]
    with pytest.raises(TransportError, match="short candleLight USB Bulk OUT write"):
        tr.request(b"\x10\xc0")
    assert dev.reset_calls == 1

    # LIBUSB_ERROR_IO (-1) maps to retryable TransportError, NOT TransportDisconnectedError.
    class _LibUsbIoError(OSError):
        backend_error_code = -1

    def _io_err(*_a: Any, **_kw: Any) -> Any:
        raise _LibUsbIoError("Input/Output Error")

    dev.write = _io_err  # type: ignore[method-assign]
    with pytest.raises(TransportError) as exc_info:
        tr.request(b"\x10\xc0")
    assert not isinstance(exc_info.value, TransportDisconnectedError)

    # Restore write & verify bounded seq mismatch cap with constant clock.
    dev.write = orig_write  # type: ignore[method-assign]
    tr._inner._clock = lambda: 0.0
    dev._pending_reads = [
        struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, 0xEE, GS_ISOTP_OK, 2, 1) + b"\x50\xc0"
        for _ in range(40)
    ]
    with pytest.raises(TransportTimeoutError, match="sequence mismatch"):
        tr.request(b"\x10\xc0")
    tr.close()


def test_ebusy_channel_zero_does_not_open_second_adapter_and_invalid_channel_fails() -> None:
    from tools.hitachi_flasher.candlelight_isotp import (
        _candidate_gs_usb_devices,
        open_candlelight_isotp_transport,
    )

    class _FakeDev:
        def __init__(self, bus: int, addr: int, sn: str) -> None:
            self.bus = bus
            self.address = addr
            self.serial_number = sn

    dev0 = _FakeDev(1, 2, "SN-ZERO")
    dev1 = _FakeDev(1, 3, "SN-ONE")

    with patch(
        "tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices", return_value=[dev0, dev1]
    ):
        matched, idx = _candidate_gs_usb_devices("SN-ONE")
        assert matched == [dev1] and idx == 0
        with pytest.raises(TransportError, match="invalid gs_usb channel"):
            _candidate_gs_usb_devices("NOT-A-VALID-CHANNEL")
        with pytest.raises(TransportError, match="invalid gs_usb bus:address"):
            _candidate_gs_usb_devices("2:abc")

    class _BusyError(OSError):
        errno = 16
        backend_error_code = -6

    def _claim(dev: Any) -> Any:
        if dev is dev0:
            raise _BusyError("Resource busy")
        raise AssertionError("must not fall through to dev1 when channel 0 is EBUSY")

    with (
        patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
        patch(
            "tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices",
            return_value=[dev0, dev1],
        ),
        patch("tools.hitachi_flasher.candlelight_isotp._claim_usb_interface", side_effect=_claim),
        pytest.raises(TransportError, match="busy"),
    ):
        open_candlelight_isotp_transport(channel="0")


def test_open_python_can_transport_gs_usb_uses_native_bus_without_python_can() -> None:
    captured: dict[str, Any] = {}

    class _FakeNativeBus:
        supports_nonblocking_flush = False

        def send(self, _frame: Any) -> None:
            pass

        def recv(self, _timeout_s: float) -> None:
            return None

        def close(self) -> None:
            captured["closed"] = True

    def _fake_open_native(
        *, channel: str | int = "0", bitrate: int = 500_000, **_kw: Any
    ) -> _FakeNativeBus:
        captured["channel"] = channel
        captured["bitrate"] = bitrate
        return _FakeNativeBus()

    with (
        patch(
            "tools.hitachi_flasher.candlelight_isotp.open_native_gs_usb_bus",
            side_effect=_fake_open_native,
        ),
        patch.dict("sys.modules", {"can": None}),
    ):
        tr, bus = open_python_can_transport(
            interface="gs_usb",
            channel="2:5",
            bitrate=500_000,
            auto_hw_isotp=False,
        )
        bus.close()
    assert isinstance(tr, IsoTpTransport)
    assert captured == {"channel": "2:5", "bitrate": 500_000, "closed": True}


def test_ensure_pyusb_libusb_backend_wires_bundled_library() -> None:
    import types

    from tools.hitachi_flasher.candlelight_isotp import ensure_pyusb_libusb_backend

    calls: list[Any] = []

    def _orig_get_backend(find_library: Any = None) -> Any:
        calls.append(find_library)
        if find_library is None:
            return "system-backend"
        res = find_library("libusb-1.0")
        return f"custom:{res}" if res else None

    fake_libusb1 = types.SimpleNamespace(get_backend=_orig_get_backend)
    fake_usb = types.SimpleNamespace(backend=types.SimpleNamespace(libusb1=fake_libusb1))
    broken = [False]

    def _pkg_find(name: str) -> str:
        if broken[0]:
            raise RuntimeError("broken resource")
        return f"/bundled/{name}"

    fake_pkg = types.SimpleNamespace(find_library=_pkg_find)
    with patch.dict(
        "sys.modules",
        {
            "libusb_package": fake_pkg,
            "usb": fake_usb,
            "usb.backend": fake_usb.backend,
            "usb.backend.libusb1": fake_libusb1,
        },
    ):
        assert ensure_pyusb_libusb_backend() is True
        assert ensure_pyusb_libusb_backend() is True  # idempotent
        assert fake_libusb1.get_backend() == "custom:/bundled/libusb-1.0"
        broken[0] = True
        assert fake_libusb1.get_backend() == "system-backend"
        assert (
            fake_libusb1.get_backend(find_library=lambda n: f"/explicit/{n}")
            == "custom:/explicit/libusb-1.0"
        )


def test_isotp_transport_flush_skips_zero_timeout_on_gs_usb_adapter() -> None:
    from tools.hitachi_flasher.isotp import IsoTpTransport, PythonCanBusAdapter

    recv_calls: list[float] = []

    class GsUsbBus:
        def recv(self, timeout: float = 0.0) -> None:
            recv_calls.append(timeout)

    adapter = PythonCanBusAdapter(GsUsbBus())
    assert adapter.supports_nonblocking_flush is False
    IsoTpTransport(adapter).flush()
    assert recv_calls == []


def test_hung_ep0_ghost_device_skipped_without_release_and_all_hung_fails_fast() -> None:
    import threading

    from tools.hitachi_flasher.candlelight_isotp import (
        try_open_candlelight_isotp_transport,
    )

    unblock = threading.Event()
    released: list[str] = []

    class _HungDev:
        bus = 128
        address = 2

        def ctrl_transfer(self, *_args: Any, **_kwargs: Any) -> bytes:
            unblock.wait(5.0)
            return b""

    live_dev = FakeCandleLightUsb(isotp_supported=True)
    live_dev.bus = 128
    live_dev.address = 3
    hung_dev = _HungDev()

    def _claim(dev: Any) -> Any:
        tag = f"{dev.bus}:{dev.address}"
        return lambda: released.append(tag)

    try:
        # 1) Hung ghost followed by live adapter: ghost skipped without release(), live opens.
        with (
            patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
            patch(
                "tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices",
                return_value=[hung_dev, live_dev],
            ),
            patch(
                "tools.hitachi_flasher.candlelight_isotp._claim_usb_interface", side_effect=_claim
            ),
        ):
            tr = try_open_candlelight_isotp_transport(channel="0", ep0_hard_timeout_s=0.08)
            assert tr is not None
            tr.close()
        assert "128:2" not in released
        assert "128:3" in released

        # 2) Only hung ghost present: raises TransportError fail-fast instead of returning None.
        with (
            patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
            patch(
                "tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices",
                return_value=[hung_dev],
            ),
            patch(
                "tools.hitachi_flasher.candlelight_isotp._claim_usb_interface", side_effect=_claim
            ),
            pytest.raises(TransportError, match="128:2.*did not complete EP0 control transfer"),
        ):
            try_open_candlelight_isotp_transport(channel="0", ep0_hard_timeout_s=0.08)
    finally:
        unblock.set()


def test_native_gs_usb_bus_batch_rx_stock_fallback_ep1_recovery_and_extract() -> None:
    import threading

    from tools.hitachi_flasher.candlelight_isotp import (
        GS_CAN_FEATURE_BATCH_RX,
        GS_CAN_MODE_HW_TIMESTAMP,
        GS_CAN_MODE_RESET,
        GS_CAN_MODE_START,
        GS_USB_BATCH_RX_READ_SIZE,
        GS_USB_BREQ_BT_CONST,
        GS_USB_BREQ_MODE,
        GS_USB_NONE_ECHO_ID,
        NativeGsUsbBus,
        extract_gs_usb_device_from_python_can,
        open_native_gs_usb_bus,
    )
    from tools.hitachi_flasher.isotp import CanFrame

    class _FakeUsbTimeoutError(Exception):
        errno = 60

    class _FakeUsbDev:
        def __init__(
            self, feature: int, reads: list[bytes | Exception], *, bus: int = 128, address: int = 1
        ) -> None:
            self.bus = bus
            self.address = address
            self.feature = feature
            self.reads = list(reads)
            self.read_sizes: list[int] = []
            self.writes: list[bytes] = []
            self.ctrl_calls: list[tuple[int, int, bytes]] = []
            self.alt_resets: list[tuple[int, int]] = []
            self.reset_called = False

        def reset(self) -> None:
            self.reset_called = True

        def ctrl_transfer(
            self,
            bmRequestType: int,  # noqa: N803
            bRequest: int,  # noqa: N803
            wValue: int = 0,  # noqa: N803
            wIndex: int = 0,  # noqa: N803
            data_or_wLength: Any = None,  # noqa: N803
            timeout: int | None = None,
        ) -> Any:
            del wIndex, timeout
            if bmRequestType == 0xC1 and bRequest == GS_USB_BREQ_BT_CONST:
                return struct.pack("<10I", self.feature, 48_000_000, 1, 16, 1, 8, 4, 1, 1024, 1)
            payload = bytes(data_or_wLength or b"")
            self.ctrl_calls.append((bRequest, wValue, payload))
            return len(payload)

        def write(self, endpoint: int, data: bytes, timeout: int | None = None) -> int:
            del endpoint, timeout
            self.writes.append(bytes(data))
            return len(data)

        def read(self, endpoint: int, size_or_buffer: int, timeout: int | None = None) -> bytes:
            del endpoint, timeout
            self.read_sizes.append(size_or_buffer)
            if not self.reads:
                raise _FakeUsbTimeoutError("Operation timed out")
            item = self.reads.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def set_interface_altsetting(self, intf: int, alt: int) -> None:
            self.alt_resets.append((intf, alt))

    def _pack_frame(
        cid: int, payload: bytes, ts_us: int, echo_id: int = GS_USB_NONE_ECHO_ID
    ) -> bytes:
        return struct.pack(
            "<IIBBBB8sI", echo_id, cid, len(payload), 0, 0, 0, payload.ljust(8, b"\x00"), ts_us
        )

    # 1) Patched firmware with BATCH_RX: one 512 B USB read skips TX echo and yields 2 RX frames.
    batch_pkt = (
        _pack_frame(0x7E0, b"\x02\x3e\x00", 500, echo_id=0)
        + _pack_frame(0x7E8, b"\x02\x7e\x00", 1000)
        + _pack_frame(0x180, b"\xaa\xbb", 2000)
    )
    dev_batch = _FakeUsbDev(
        GS_CAN_MODE_HW_TIMESTAMP | GS_CAN_FEATURE_BATCH_RX,
        [batch_pkt, _FakeUsbTimeoutError("timed out")],
    )
    bus_batch = NativeGsUsbBus(dev_batch, bitrate=500_000, macos_ep1_recover=True)
    assert dev_batch.reset_called is False
    assert bus_batch.batch_rx_enabled is True
    assert bus_batch.device_flags == (GS_CAN_MODE_HW_TIMESTAMP | GS_CAN_FEATURE_BATCH_RX)
    assert bus_batch.supports_nonblocking_flush is False

    f1 = bus_batch.recv(0.05)
    assert f1 is not None and f1.arbitration_id == 0x7E8 and f1.data == b"\x02\x7e\x00"
    # extract_gs_usb_device_from_python_can clears buffered batch queue and returns public usb_dev.
    assert extract_gs_usb_device_from_python_can(bus_batch) is dev_batch
    assert bus_batch.recv(0.0) is None
    assert dev_batch.read_sizes == [GS_USB_BATCH_RX_READ_SIZE]

    # Startup sync + idle timeout each trigger SET_INTERFACE(0, 0) on macOS.
    assert bus_batch.recv(0.05) is None
    assert dev_batch.alt_resets == [(0, 0), (0, 0)]

    bus_batch.send(CanFrame(arbitration_id=0x7E0, data=b"\x02\x10\x81"))
    assert len(dev_batch.writes) == 1 and len(dev_batch.writes[0]) == 24
    bus_batch.close()
    assert struct.unpack("<II", dev_batch.ctrl_calls[-1][2]) == (GS_CAN_MODE_RESET, 0)

    # 2) Stock firmware without BATCH_RX: stays on single-frame 24B Bulk IN reads.
    dev_stock = _FakeUsbDev(GS_CAN_MODE_HW_TIMESTAMP, [_pack_frame(0x7E8, b"\x02\x7e\x00", 500)])
    bus_stock = NativeGsUsbBus(dev_stock, bitrate=500_000, macos_ep1_recover=False)
    assert bus_stock.batch_rx_enabled is False
    f_stock = bus_stock.recv(0.05)
    assert f_stock is not None and f_stock.arbitration_id == 0x7E8
    assert dev_stock.read_sizes == [24]
    bus_stock.close()

    # 3) open_native_gs_usb_bus skips hung EP0 ghost without releasing it, leaves non-target
    #    live_dev0 untouched (read-only BT_CONST only, zero MODE(RESET)), and opens channel="1".
    unblock = threading.Event()
    released: list[int] = []

    class _HungDev:
        bus = 128
        address = 2

        def ctrl_transfer(self, *_a: Any, **_kw: Any) -> bytes:
            unblock.wait(2.0)
            return b""

    live_dev0 = _FakeUsbDev(
        GS_CAN_MODE_HW_TIMESTAMP | GS_CAN_FEATURE_BATCH_RX, [], bus=128, address=1
    )
    live_dev1 = _FakeUsbDev(
        GS_CAN_MODE_HW_TIMESTAMP | GS_CAN_FEATURE_BATCH_RX, [], bus=128, address=3
    )
    try:
        with (
            patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
            patch(
                "tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices",
                return_value=[_HungDev(), live_dev0, live_dev1],
            ),
            patch(
                "tools.hitachi_flasher.candlelight_isotp._claim_usb_interface",
                side_effect=lambda d: lambda addr=d.address: released.append(addr),
            ),
        ):
            opened = open_native_gs_usb_bus(
                channel="1", bitrate=500_000, ep0_hard_timeout_s=0.08, macos_ep1_recover=False
            )
            assert opened.usb_dev is live_dev1
            assert live_dev0.ctrl_calls == []  # non-target live adapter was NOT reset
            opened.close()
        assert released == [1, 3]

        # 4) Hung SET_INTERFACE(0, 0) during EP1 IN timeout recovery raises
        #    TransportDisconnectedError and skips release_fn() on close().
        hung_alt_released: list[bool] = []
        dev_hung_alt = _FakeUsbDev(GS_CAN_MODE_HW_TIMESTAMP, [_FakeUsbTimeoutError("timed out")])
        bus_hung_alt = NativeGsUsbBus(
            dev_hung_alt,
            bitrate=500_000,
            release_fn=lambda: hung_alt_released.append(True),
            ep0_hard_timeout_s=0.08,
            macos_ep1_recover=False,
        )
        bus_hung_alt._inner._macos_ep1_recover = True

        def _hung_alt(intf: int, alt: int) -> None:
            del intf, alt
            unblock.wait(2.0)

        dev_hung_alt.set_interface_altsetting = _hung_alt  # type: ignore[method-assign]
        with pytest.raises(TransportDisconnectedError):
            bus_hung_alt.recv(0.05)
        bus_hung_alt.close()
        assert hung_alt_released == []

        # 5) Hung MODE(START) inside __init__ raises TransportError without calling release_fn().
        hung_start_released: list[bool] = []

        class _HungStartDev(_FakeUsbDev):
            def ctrl_transfer(
                self,
                bmRequestType: int,  # noqa: N803
                bRequest: int,  # noqa: N803
                wValue: int = 0,  # noqa: N803
                wIndex: int = 0,  # noqa: N803
                data_or_wLength: Any = None,  # noqa: N803
                timeout: int | None = None,
            ) -> Any:
                if (
                    bmRequestType == 0x41
                    and bRequest == GS_USB_BREQ_MODE
                    and struct.unpack("<II", bytes(data_or_wLength))[0] == GS_CAN_MODE_START
                ):
                    unblock.wait(2.0)
                return super().ctrl_transfer(
                    bmRequestType, bRequest, wValue, wIndex, data_or_wLength, timeout=timeout
                )

        with pytest.raises(TransportError):
            NativeGsUsbBus(
                _HungStartDev(GS_CAN_MODE_HW_TIMESTAMP, []),
                bitrate=500_000,
                release_fn=lambda: hung_start_released.append(True),
                ep0_hard_timeout_s=0.08,
                macos_ep1_recover=False,
            )
        assert hung_start_released == []
    finally:
        unblock.set()


def test_package_import_defers_nulz_gsusb_for_stdlib_only_submodules() -> None:
    """Pure-stdlib submodules stay importable when optional ``nulz_gsusb`` is absent."""
    import subprocess
    import sys

    import tools.hitachi_flasher as hf
    from tools.hitachi_flasher import candlelight_isotp as cl

    for name in hf._CANDLELIGHT_EXPORTS:
        assert getattr(hf, name) is getattr(cl, name)
        assert name in dir(hf)
    with pytest.raises(AttributeError):
        _ = hf.nonexistent_symbol_name

    script = (
        "import sys\n"
        "class _BlockNulzGsUsb:\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        if fullname == 'nulz_gsusb' or fullname.startswith('nulz_gsusb.'):\n"
        "            raise ModuleNotFoundError(\"No module named 'nulz_gsusb'\")\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockNulzGsUsb())\n"
        "from tools.hitachi_flasher import crypto\n"
        "assert hasattr(crypto, 'verify_dual_sum16')\n"
        "import tools.hitachi_flasher as hf\n"
        "assert 'nulz_gsusb' not in sys.modules\n"
        "try:\n"
        "    _ = hf.CandleLightIsoTpTransport\n"
        "except ModuleNotFoundError as exc:\n"
        "    assert 'nulz_gsusb' in str(exc)\n"
        "else:\n"
        "    raise AssertionError('expected ModuleNotFoundError on lazy candlelight access')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r}\nstderr={proc.stderr!r}"
