"""Unit tests for patched candleLight hardware ISO-TP host transport."""

from __future__ import annotations

import struct
from typing import Any
from unittest.mock import patch

import pytest

from tools.hitachi_flasher.candlelight_isotp import (
    CandleLightIsoTpTransport,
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
from tools.hitachi_flasher.simulator import HitachiEcuSimulator, build_synthetic_rom, recalc_dual_sum16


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
        self.ctrl_log: list[tuple[int, int, int, bytes]] = []
        self.isotp_enabled = False
        self.last_config: tuple[int, ...] | None = None
        self.reset_calls = 0
        self._pending_reads: list[bytes] = []

    def ctrl_transfer(
        self,
        bmRequestType: int,
        bRequest: int,
        wValue: int = 0,
        wIndex: int = 0,
        data_or_wLength: Any = None,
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
            self._pending_reads.append(struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, seq, GS_ISOTP_OK, 0, 1))
            return len(data)
        if self.pdu_handler is not None:
            status, resp, elapsed_100us = self.pdu_handler(cmd, pdu, timeout_ms, seq)
            self._pending_reads.append(
                struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, seq, status, len(resp), elapsed_100us) + resp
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
        pdu_handler=lambda cmd, pdu, _t, _s: (GS_ISOTP_OK, bytes(((pdu[0] + 0x40) & 0xFF,)) + pdu[1:], 158)
    )
    tr = CandleLightIsoTpTransport(dev, bitrate=500_000, manage_bus=True, release_fn=lambda: released.append(True))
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
        GS_ISOTP_CFG_ENABLE | GS_ISOTP_CFG_PAD_ENABLE | GS_ISOTP_CFG_HW_FILTER | GS_ISOTP_CFG_HANDLE_NRC78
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
        pdu_handler=lambda cmd, pdu, _t, _s: (GS_ISOTP_OK, b"\x50\xC0", 12)
    )
    borrowed_dev._pending_reads.append(b"\xFF" * 24)  # stale raw gs_usb broadcast frame
    tr_b = CandleLightIsoTpTransport(borrowed_dev, manage_bus=False)
    assert tr_b.request(b"\x10\xC0") == b"\x50\xC0"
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
        return GS_ISOTP_OK, b"\x50\xC0", 25

    dev = FakeCandleLightUsb(pdu_handler=_handler)
    tr = CandleLightIsoTpTransport(dev, manage_bus=False)

    with pytest.raises(TransportTimeoutError, match="N_Bs"):
        tr.request(b"\x01")
    with pytest.raises(TransportError, match="sequence"):
        tr.request(b"\x02")
    with pytest.raises(TransportTimeoutError, match="response timeout"):
        tr.request(b"\x03")

    # Stale out-of-order response with wrong seq must be discarded in favor of matching seq.
    dev._pending_reads.append(struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, 0xEE, GS_ISOTP_OK, 2, 1) + b"\x7F\x10")
    assert tr.request(b"\x10\xC0") == b"\x50\xC0"

    # USB read timeout must issue ISOTP_RESET to resync firmware FSM.
    dev.pdu_handler = None
    with pytest.raises(TransportTimeoutError):
        tr.request(b"\x10\xC0", timeout_s=0.05)
    assert dev.reset_calls == 1

    # USB disconnect raises TransportDisconnectedError.
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        err = OSError("No such device (it may have been disconnected)")
        err.errno = 19
        raise err

    dev.write = _boom  # type: ignore[method-assign]
    with pytest.raises(TransportDisconnectedError):
        tr.request(b"\x10\xC0")
    tr.close()


def test_end_to_end_hitachi_flasher_through_candlelight_isotp_wire() -> None:
    """Drive full identify + read + 34 81 cal-only write across the exact USB wire protocol."""
    stock_rom = build_synthetic_rom(rom_size=0x100000)
    tuned_rom = bytearray(stock_rom)
    tuned_rom[0x1FF00:0x1FF04] = b"\xDE\xAD\xBE\xEF"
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
    """Verify activation check, short write, ZLP discard, coalesced PAD_PKTS, and LIBUSB_ERROR_IO."""
    # 1) If firmware never flips active=1 after ISOTP_CONFIG, __init__ must fail and RESET bus.
    dev_stuck = FakeCandleLightUsb()
    orig_ctrl = dev_stuck.ctrl_transfer

    def _never_activate(bm: int, breq: int, wv: int = 0, wi: int = 0, data: Any = None, timeout: int | None = None) -> bytes:
        res = orig_ctrl(bm, breq, wv, wi, data, timeout)
        if breq == GS_USB_BREQ_ISOTP_CONFIG:
            dev_stuck.isotp_enabled = False
        return res

    dev_stuck.ctrl_transfer = _never_activate  # type: ignore[method-assign]
    with pytest.raises(TransportError, match="did not activate"):
        CandleLightIsoTpTransport(dev_stuck, manage_bus=True)
    mode_resets = [
        p for _, b, _, p in dev_stuck.ctrl_log
        if b == GS_USB_BREQ_MODE and struct.unpack("<II", p)[0] == GS_CAN_MODE_RESET
    ]
    assert len(mode_resets) >= 2  # initial RESET + rollback RESET on failed arm

    # 2) Borrowed mode: >16 stale gs_usb frames, coalesced 32B gs_usb + "IT" response, and stray 0-byte ZLP.
    dev = FakeCandleLightUsb(pdu_handler=lambda _c, p, _t, _s: (GS_ISOTP_OK, b"\x50\xC0", 2))
    tr = CandleLightIsoTpTransport(dev, manage_bus=False)
    for _ in range(25):
        dev._pending_reads.append(b"\x00" * 20)
    # Coalesced 32B padded gs_usb frame + valid "IT" response for seq=1!
    expected_seq = 1
    coalesced = (b"\xAA" * 32) + struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, expected_seq, GS_ISOTP_OK, 2, 5) + b"\x50\xC0"
    dev._pending_reads.append(coalesced)
    assert tr.request(b"\x10\xC0") == b"\x50\xC0"
    # Consume the auto-generated response queued by FakeCandleLightUsb.write() via stray ZLP test next.
    dev._pending_reads.clear()

    # Stray 0-byte ZLP must be discarded even after _skip_stale_gs_usb is False.
    dev._pending_reads.append(b"")
    assert tr.request(b"\x10\xC0") == b"\x50\xC0"

    # Short write triggers firmware reset and TransportError.
    orig_write = dev.write
    dev.write = lambda ep, data, timeout=None: len(data) - 1  # type: ignore[method-assign]
    with pytest.raises(TransportError, match="short candleLight USB Bulk OUT write"):
        tr.request(b"\x10\xC0")
    assert dev.reset_calls == 1

    # LIBUSB_ERROR_IO (-1) maps to retryable TransportError, NOT TransportDisconnectedError.
    class _LibUsbIoErr(OSError):
        backend_error_code = -1

    def _io_err(*_a: Any, **_kw: Any) -> Any:
        raise _LibUsbIoErr("Input/Output Error")

    dev.write = _io_err  # type: ignore[method-assign]
    with pytest.raises(TransportError) as exc_info:
        tr.request(b"\x10\xC0")
    assert not isinstance(exc_info.value, TransportDisconnectedError)

    # Restore write & verify bounded seq mismatch cap with constant clock.
    dev.write = orig_write  # type: ignore[method-assign]
    tr._clock = lambda: 0.0
    dev._pending_reads = [
        struct.pack("<2sBBHH", GS_ISOTP_PKT_MAGIC, 0xEE, GS_ISOTP_OK, 2, 1) + b"\x50\xC0"
        for _ in range(40)
    ]
    with pytest.raises(TransportTimeoutError, match="sequence mismatch"):
        tr.request(b"\x10\xC0")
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

    with patch("tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices", return_value=[dev0, dev1]):
        matched, idx = _candidate_gs_usb_devices("SN-ONE")
        assert matched == [dev1] and idx == 0
        with pytest.raises(TransportError, match="invalid gs_usb channel"):
            _candidate_gs_usb_devices("NOT-A-VALID-CHANNEL")
        with pytest.raises(TransportError, match="invalid gs_usb bus:address"):
            _candidate_gs_usb_devices("2:abc")

    class _BusyErr(OSError):
        errno = 16
        backend_error_code = -6

    def _claim(dev: Any) -> Any:
        if dev is dev0:
            raise _BusyErr("Resource busy")
        raise AssertionError("must not fall through to dev1 when channel 0 is EBUSY")

    with (
        patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
        patch("tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices", return_value=[dev0, dev1]),
        patch("tools.hitachi_flasher.candlelight_isotp._claim_usb_interface", side_effect=_claim),
    ):
        with pytest.raises(TransportError, match="busy"):
            open_candlelight_isotp_transport(channel="0")


def test_open_python_can_transport_gs_usb_fallback_parses_bus_addr() -> None:
    captured: dict[str, Any] = {}

    class _FakeBus:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def shutdown(self) -> None:
            pass

    class _FakeCanModule:
        Bus = _FakeBus

    with (
        patch("tools.hitachi_flasher.candlelight_isotp.try_open_candlelight_isotp_transport", return_value=None),
        patch("tools.hitachi_flasher.candlelight_isotp.ensure_pyusb_libusb_backend", return_value=True) as mock_libusb,
        patch("tools.hitachi_flasher.candlelight_isotp.patch_gs_usb_macos_start", return_value=True),
        patch("tools.hitachi_flasher.candlelight_isotp.patch_gs_usb_recv_timeout", return_value=True) as mock_recv_patch,
        patch.dict("sys.modules", {"can": _FakeCanModule}),
    ):
        _tr, adapter = open_python_can_transport(
            interface="gs_usb",
            channel="2:5",
            bitrate=500_000,
            auto_hw_isotp=False,
        )
        adapter.close()
    assert captured["bus"] == 2
    assert captured["address"] == 5
    assert captured["channel"] == 0
    mock_libusb.assert_called_once()
    mock_recv_patch.assert_called_once()


def test_ensure_pyusb_libusb_backend_and_recv_timeout_patch() -> None:
    import types
    from tools.hitachi_flasher.candlelight_isotp import (
        ensure_pyusb_libusb_backend,
        patch_gs_usb_recv_timeout,
    )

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
        assert fake_libusb1.get_backend(find_library=lambda n: f"/explicit/{n}") == "custom:/explicit/libusb-1.0"

    seen_timeouts: list[float | None] = []

    class _FakeGsUsbBus:
        def _recv_internal(self, timeout: float | None) -> tuple[None, bool]:
            seen_timeouts.append(timeout)
            return None, False

    fake_can_gs = types.SimpleNamespace(GsUsbBus=_FakeGsUsbBus)
    with patch.dict("sys.modules", {"can.interfaces.gs_usb": fake_can_gs}):
        assert patch_gs_usb_recv_timeout() is True
        assert patch_gs_usb_recv_timeout() is True  # idempotent
        bus = _FakeGsUsbBus()
        bus._recv_internal(0.0002)
        bus._recv_internal(0.0)
        bus._recv_internal(None)
        bus._recv_internal(0.025)
    assert seen_timeouts == [0.001, 0.0, None, 0.025]


def test_isotp_transport_flush_skips_zero_timeout_on_gs_usb_adapter() -> None:
    from tools.hitachi_flasher.isotp import IsoTpTransport, PythonCanBusAdapter

    recv_calls: list[float] = []

    class GsUsbBus:
        def recv(self, timeout: float = 0.0) -> None:
            recv_calls.append(timeout)
            return None

    adapter = PythonCanBusAdapter(GsUsbBus())
    assert adapter.supports_nonblocking_flush is False
    IsoTpTransport(adapter).flush()
    assert recv_calls == []


def test_hung_ep0_ghost_device_skipped_without_release_and_all_hung_fails_fast() -> None:
    import threading
    from tools.hitachi_flasher.candlelight_isotp import (
        _ctrl_transfer_bounded,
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
    live_dev.bus = 128  # type: ignore[attr-defined]
    live_dev.address = 3  # type: ignore[attr-defined]
    hung_dev = _HungDev()

    def _fast_bounded(usb_dev: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs["hard_timeout_s"] = 0.08
        return _ctrl_transfer_bounded(usb_dev, *args, **kwargs)

    def _claim(dev: Any) -> Any:
        tag = f"{dev.bus}:{dev.address}"
        return lambda: released.append(tag)

    try:
        # 1) Hung ghost followed by live adapter: ghost is skipped WITHOUT calling release(), live opens cleanly.
        with (
            patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
            patch("tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices", return_value=[hung_dev, live_dev]),
            patch("tools.hitachi_flasher.candlelight_isotp._claim_usb_interface", side_effect=_claim),
            patch("tools.hitachi_flasher.candlelight_isotp._ctrl_transfer_bounded", side_effect=_fast_bounded),
        ):
            tr = try_open_candlelight_isotp_transport(channel="0")
            assert tr is not None
            tr.close()
        assert "128:2" not in released
        assert "128:3" in released

        # 2) Only hung ghost present: raises TransportError fail-fast instead of returning None into GsUsbBus.
        with (
            patch.dict("sys.modules", {"usb": object(), "usb.core": object()}),
            patch("tools.hitachi_flasher.candlelight_isotp._find_gs_usb_devices", return_value=[hung_dev]),
            patch("tools.hitachi_flasher.candlelight_isotp._claim_usb_interface", side_effect=_claim),
            patch("tools.hitachi_flasher.candlelight_isotp._ctrl_transfer_bounded", side_effect=_fast_bounded),
        ):
            with pytest.raises(TransportError, match="128:2.*did not complete EP0 control transfer"):
                try_open_candlelight_isotp_transport(channel="0")
    finally:
        unblock.set()


def test_patch_gs_usb_macos_start_bounds_hung_device_capability() -> None:
    import threading
    import types
    from tools.hitachi_flasher.candlelight_isotp import (
        _UsbControlTransferHungError,
        _run_with_hard_timeout,
        patch_gs_usb_macos_start,
    )

    unblock = threading.Event()

    class _FakeGsUsb:
        def __init__(self) -> None:
            self.gs_usb = types.SimpleNamespace(bus=128, address=2)
            self.capability = None

        @property
        def device_capability(self) -> Any:
            unblock.wait(5.0)
            return types.SimpleNamespace(feature=0)

        def start(self, flags: int = 0) -> None:
            raise AssertionError("original start must be replaced")

    fake_gs_mod = types.SimpleNamespace(
        GS_CAN_MODE_HW_TIMESTAMP=1,
        GS_CAN_MODE_NORMAL=0,
        GS_CAN_MODE_START=1,
        GsUsb=_FakeGsUsb,
    )
    fake_struct_mod = types.SimpleNamespace(DeviceMode=lambda mode, flags: types.SimpleNamespace(pack=lambda: b""))

    def _fast_timeout(fn: Any, *, hard_timeout_s: float, desc: str) -> Any:
        return _run_with_hard_timeout(fn, hard_timeout_s=0.08, desc=desc)

    try:
        with (
            patch("tools.hitachi_flasher.candlelight_isotp.sys.platform", "darwin"),
            patch("tools.hitachi_flasher.candlelight_isotp._run_with_hard_timeout", side_effect=_fast_timeout),
            patch.dict(
                "sys.modules",
                {
                    "gs_usb": types.SimpleNamespace(),
                    "gs_usb.gs_usb": fake_gs_mod,
                    "gs_usb.gs_usb_structures": fake_struct_mod,
                },
            ),
        ):
            assert patch_gs_usb_macos_start() is True
            assert patch_gs_usb_macos_start() is True  # idempotent
            inst = _FakeGsUsb()
            with pytest.raises(_UsbControlTransferHungError, match="128:2"):
                _ = inst.device_capability
    finally:
        unblock.set()


def test_patch_gs_usb_batch_rx_enables_and_unpacks_multiframe_bulk_in() -> None:
    import types
    from tools.hitachi_flasher.candlelight_isotp import (
        GS_CAN_FEATURE_BATCH_RX,
        GS_USB_BATCH_RX_READ_SIZE,
        patch_gs_usb_batch_rx,
    )

    class _FakeUsbError(Exception):
        pass

    class _FakeFrame:
        def __init__(self) -> None:
            self.can_id = 0
            self.data = b""
            self.timestamp = 0

        def __sizeof__(self, hw_ts: bool = False) -> int:
            return 24 if hw_ts else 20

        @staticmethod
        def unpack_into(frame: Any, data: bytes, hw_ts: bool) -> None:
            echo, cid, dlc = struct.unpack_from("<IIB", data, 0)
            frame.echo_id = echo
            frame.can_id = cid
            frame.data = data[12 : 12 + dlc]
            frame.timestamp = struct.unpack_from("<I", data, 20)[0] if hw_ts else 0

    class _FakeUsbDev:
        def __init__(self, payloads: list[bytes]) -> None:
            self.payloads = list(payloads)
            self.read_sizes: list[int] = []
            self.ctrl_calls: list[tuple[int, int, bytes]] = []

        def reset(self) -> None:
            pass

        def is_kernel_driver_active(self, _iface: int) -> bool:
            return False

        def ctrl_transfer(self, bm: int, breq: int, _wv: int, _wi: int, data: bytes) -> int:
            self.ctrl_calls.append((bm, breq, bytes(data)))
            return len(data)

        def read(self, _ep: int, size: int, _timeout: int) -> bytes:
            self.read_sizes.append(size)
            if not self.payloads:
                raise _FakeUsbError("timeout")
            return self.payloads.pop(0)

    class _FakeGsUsb:
        def __init__(self, dev: _FakeUsbDev, cap_feat: int) -> None:
            self.gs_usb = dev
            self.device_capability = types.SimpleNamespace(feature=cap_feat)
            self.device_flags = 0

        def start(self, flags: int = 0x10) -> None:
            self.device_flags = flags & 0x1F & self.device_capability.feature

        def stop(self) -> None:
            pass

        def read(self, frame: Any, timeout_ms: int) -> bool:
            hw_ts = bool(self.device_flags & 0x10)
            try:
                data = self.gs_usb.read(0x81, frame.__sizeof__(hw_ts), timeout_ms)
            except _FakeUsbError:
                return False
            _FakeFrame.unpack_into(frame, data, hw_ts)
            return True

    def _pack_frame(cid: int, payload: bytes, ts: int) -> bytes:
        return struct.pack("<IIBBBB8sI", 0xFFFFFFFF, cid, len(payload), 0, 0, 0, payload.ljust(8, b"\x00"), ts)

    batch_pkt = (
        _pack_frame(0x6FE, b"\x01\x02\x03\x04", 1000)
        + _pack_frame(0x160, b"\xAA\xBB", 2000)
        + _pack_frame(0x6FE, b"\x05\x06\x07\x08", 3000)
    )
    fake_usb_core = types.SimpleNamespace(USBError=_FakeUsbError)
    fake_usb = types.SimpleNamespace(core=fake_usb_core)
    fake_gs_mod = types.SimpleNamespace(
        GS_CAN_MODE_HW_TIMESTAMP=0x10,
        GS_CAN_MODE_NORMAL=0,
        GS_CAN_MODE_START=1,
        GsUsb=_FakeGsUsb,
    )
    fake_frame_mod = types.SimpleNamespace(GsUsbFrame=_FakeFrame)
    fake_struct_mod = types.SimpleNamespace(
        DeviceMode=lambda mode, flags: types.SimpleNamespace(pack=lambda: struct.pack("<II", mode, flags))
    )

    with patch.dict(
        "sys.modules",
        {
            "usb": fake_usb,
            "usb.core": fake_usb_core,
            "gs_usb": types.SimpleNamespace(),
            "gs_usb.gs_usb": fake_gs_mod,
            "gs_usb.gs_usb_frame": fake_frame_mod,
            "gs_usb.gs_usb_structures": fake_struct_mod,
        },
    ):
        assert patch_gs_usb_batch_rx() is True
        assert patch_gs_usb_batch_rx() is True  # idempotent

        # 1) Patched firmware advertising BATCH_RX: 1 USB read of 512 B yields 3 frames.
        dev_batch = _FakeUsbDev([batch_pkt])
        gs_batch = _FakeGsUsb(dev_batch, 0x10 | GS_CAN_FEATURE_BATCH_RX)
        gs_batch.start(0x10)
        assert gs_batch.device_flags == (0x10 | GS_CAN_FEATURE_BATCH_RX)
        got = []
        for _ in range(3):
            f = _FakeFrame()
            assert gs_batch.read(f, 50) is True
            got.append((f.can_id, f.data, f.timestamp))
        assert got == [
            (0x6FE, b"\x01\x02\x03\x04", 1000),
            (0x160, b"\xAA\xBB", 2000),
            (0x6FE, b"\x05\x06\x07\x08", 3000),
        ]
        assert dev_batch.read_sizes == [GS_USB_BATCH_RX_READ_SIZE]
        assert gs_batch.read(_FakeFrame(), 50) is False

        # 2) Stock firmware without BATCH_RX: stays on single-frame read size (24 B).
        dev_stock = _FakeUsbDev([_pack_frame(0x180, b"\x11", 500)])
        gs_stock = _FakeGsUsb(dev_stock, 0x10)
        gs_stock.start(0x10)
        assert (gs_stock.device_flags & GS_CAN_FEATURE_BATCH_RX) == 0
        f_stock = _FakeFrame()
        assert gs_stock.read(f_stock, 50) is True
        assert f_stock.can_id == 0x180
        assert dev_stock.read_sizes == [24]
