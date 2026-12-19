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
    # Last mode command on owned close must be RESET.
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


def test_dashboard_hitachi_provider_borrows_gs_usb_hw_isotp_and_disarms() -> None:
    from tools.can_dashboard.plugins.flashers.hitachi_can import HitachiCanFlashProvider

    stock_rom = build_synthetic_rom(rom_size=0x100000)
    sim = HitachiEcuSimulator(stock_rom)
    tick = [0.0]

    def _sim_clock() -> float:
        tick[0] += 0.001
        return tick[0]

    ecu_isotp = IsoTpTransport(sim, clock=_sim_clock, sleep=lambda _s: None)
    usb_dev = FakeCandleLightUsb(
        pdu_handler=lambda cmd, pdu, t, _s: (GS_ISOTP_OK, ecu_isotp.request(pdu, timeout_s=t / 1000.0), 10)
    )

    class _FakeGsWrapper:
        gs_usb = usb_dev

    class _FakeGsUsbBus:
        gs_usb = _FakeGsWrapper()

    class _FakePythonCanConn:
        bus = _FakeGsUsbBus()

    provider = HitachiCanFlashProvider(clock=_sim_clock, sleep=lambda _s: None)
    ident = provider.identify_ecu(_FakePythonCanConn())
    assert ident.rom_size == 0x100000
    assert ident.in_bootloader is False
    # Must have armed HW ISO-TP during identify() and cleanly disarmed it afterwards!
    cfg_calls = [p for _, b, _, p in usb_dev.ctrl_log if b == GS_USB_BREQ_ISOTP_CONFIG]
    assert len(cfg_calls) == 2
    assert bool(struct.unpack("<IIIBBBBHHHH", cfg_calls[0])[2] & GS_ISOTP_CFG_ENABLE) is True
    assert bool(struct.unpack("<IIIBBBBHHHH", cfg_calls[1])[2] & GS_ISOTP_CFG_ENABLE) is False
    assert usb_dev.isotp_enabled is False
