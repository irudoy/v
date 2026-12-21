"""ISO 15765-2 framing, Flow Control, NRC 0x78, and timeout tests for ``hitachi_flasher.isotp``."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

import pytest

from tools.hitachi_flasher.isotp import (
    DEFAULT_RX_ID,
    FS_WAIT,
    CanFrame,
    IsoTpTransport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
    encode_fc,
    pad_frame,
    parse_st_min_s,
)
from tools.hitachi_flasher.simulator import FaultScript, HitachiEcuSimulator, build_synthetic_rom

if TYPE_CHECKING:
    from collections.abc import Callable


class _ScriptedBus:
    def __init__(
        self, responses: list[CanFrame] | None = None, *, disconnect_on_send: bool = False
    ) -> None:
        self.sent: list[CanFrame] = []
        self.responses: deque[CanFrame] = deque(responses or [])
        self.disconnect_on_send = disconnect_on_send

    def send(self, frame: CanFrame) -> None:
        if self.disconnect_on_send:
            raise TransportDisconnectedError("bus gone")
        self.sent.append(frame)

    def recv(self, timeout_s: float) -> CanFrame | None:
        del timeout_s
        if self.responses:
            return self.responses.popleft()
        return None


def _fast_clock() -> Callable[[], float]:
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.25
        return t[0]

    return _clk


def test_parse_st_min_s() -> None:
    assert parse_st_min_s(0x00) == 0.0
    assert parse_st_min_s(0x0A) == pytest.approx(0.010)
    assert parse_st_min_s(0xF5) == pytest.approx(0.0005)
    assert parse_st_min_s(0x90) == pytest.approx(0.127)


def test_isotp_bs1_multiframe_tx_and_rx_against_simulator() -> None:
    rom = build_synthetic_rom(rom_size=0x100000)
    sim = HitachiEcuSimulator(rom)
    # Force bootloader mode so simulator uses BS=1 (30 01 00) like real low-ROM!
    sim.in_bootloader = True
    sim.session = 0xFA
    sim.sec_unlocked_fa = True

    tp = IsoTpTransport(sim, clock=_fast_clock(), sleep=lambda _s: None)
    # 136-byte PDU -> FF + 19 CFs, each gated by ECU FC 30 01 00.
    resp = tp.request(b"\x10\xfa")
    assert resp == b"\x50\xfa"

    # Also test multi-frame RX (64-byte 0x63 response in app mode)
    sim.power_on_reset()
    assert tp.request(b"\x10\xfb") == b"\x50\xfb"
    mem = tp.request(b"\x23\x00\x00\x00\x00\x00\x3f")
    assert len(mem) == 64
    assert mem[0] == 0x63
    assert mem[1:] == rom[:63]


def test_isotp_handles_fc_wait_and_nrc78() -> None:
    rom = build_synthetic_rom(rom_size=0x100000)
    faults = FaultScript(nrc78_once_on_sids={0x10}, fc_wait_frames_once=2)
    sim = HitachiEcuSimulator(rom, faults=faults)
    tp = IsoTpTransport(sim, clock=_fast_clock(), sleep=lambda _s: None)

    # NRC 0x78 before 50 FB
    assert tp.request(b"\x10\xfb") == b"\x50\xfb"
    assert 0x10 not in faults.nrc78_once_on_sids

    # FC WAIT x2 before CTS on a multi-frame send in bootloader
    sim.in_bootloader = True
    sim.session = 0xFA
    sim.sec_unlocked_fa = True
    from tools.hitachi_flasher.crypto import append_crc16_f0b8

    pdu = append_crc16_f0b8(bytes((0x34, 0x80, 0xFF, 0x85, 0x00, 0x20)) + (b"\x55" * 0x20))
    assert tp.request(pdu) == b"\x74\x02"


def test_isotp_fc_overflow_and_cf_sn_mismatch_and_timeout() -> None:
    # FC overflow
    rom = build_synthetic_rom(rom_size=0x100000)
    sim = HitachiEcuSimulator(rom, faults=FaultScript(fc_overflow_next_mf=True))
    tp = IsoTpTransport(sim, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportError, match="OVERFLOW"):
        tp.send_pdu(b"\x34\x82" + (b"\x00" * 20))

    # CF sequence number mismatch on RX
    bus = _ScriptedBus(
        [
            CanFrame(DEFAULT_RX_ID, pad_frame(b"\x10\x10\x61\x10\x01\x02\x03\x04")),
            CanFrame(
                DEFAULT_RX_ID, pad_frame(b"\x22\x05\x06\x07\x08\x09\x0a\x0b")
            ),  # SN=2 instead of 1
        ]
    )
    tp_bad_sn = IsoTpTransport(bus, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportError, match="sequence mismatch"):
        tp_bad_sn.recv_pdu(timeout_s=1.0)

    # Timeout when bus returns no frames
    empty_bus = _ScriptedBus([])
    tp_to = IsoTpTransport(empty_bus, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportTimeoutError):
        tp_to.request(b"\x10\xc0", timeout_s=0.5)

    # Bus disconnect propagates as TransportDisconnectedError
    disc_bus = _ScriptedBus([], disconnect_on_send=True)
    tp_disc = IsoTpTransport(disc_bus, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportDisconnectedError):
        tp_disc.request(b"\x10\xc0")

    # FC WAIT limit exceeded
    wait_bus = _ScriptedBus([CanFrame(DEFAULT_RX_ID, encode_fc(fs=FS_WAIT))] * 5)
    tp_wait = IsoTpTransport(wait_bus, max_wft=2, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportTimeoutError, match="WAIT limit"):
        tp_wait.send_pdu(b"\x34\x82" + (b"\x00" * 20))


def test_isotp_ignores_stale_non_fc_extended_id_and_rejects_truncated_frames() -> None:
    # Stale SF + extended-ID frame arrive before CTS Flow Control during multi-frame TX
    fc_bus = _ScriptedBus(
        [
            CanFrame(DEFAULT_RX_ID, pad_frame(b"\x02\x74\x02")),  # stale SF on 0x7E8
            CanFrame(DEFAULT_RX_ID, encode_fc(), is_extended_id=True),  # wrong IDE flag
            CanFrame(DEFAULT_RX_ID, encode_fc(block_size=0, st_min=0)),  # valid CTS
        ]
    )
    tp_fc = IsoTpTransport(fc_bus, n_bs_timeout_s=5.0, clock=_fast_clock(), sleep=lambda _s: None)
    tp_fc.send_pdu(b"\x34\x82" + (b"\xaa" * 16))
    assert len(fc_bus.sent) == 3  # FF (6B) + CF1 (7B) + CF2 (5B)

    # Truncated FF (< 8 bytes) rejected
    short_ff_bus = _ScriptedBus([CanFrame(DEFAULT_RX_ID, b"\x10\x10\x61\x10")])
    tp_short_ff = IsoTpTransport(short_ff_bus, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportError, match="First Frame truncated"):
        tp_short_ff.recv_pdu(timeout_s=1.0)

    # Truncated CF (< required bytes) rejected
    short_cf_bus = _ScriptedBus(
        [
            CanFrame(DEFAULT_RX_ID, pad_frame(b"\x10\x10\x61\x10\x01\x02\x03\x04")),
            CanFrame(DEFAULT_RX_ID, b"\x21\x05\x06"),  # only 2 data bytes, need 7
        ]
    )
    tp_short_cf = IsoTpTransport(short_cf_bus, clock=_fast_clock(), sleep=lambda _s: None)
    with pytest.raises(TransportError, match="Consecutive Frame truncated"):
        tp_short_cf.recv_pdu(timeout_s=1.0)


def test_isotp_recv_ignores_stale_cf_fc_and_caps_nrc78_deadline() -> None:
    # Stale CF and FC before a valid SF, and stray FC mid-MF RX, are ignored per ISO 15765-2.
    stale_bus = _ScriptedBus(
        [
            CanFrame(DEFAULT_RX_ID, pad_frame(b"\x21\xaa\xbb\xcc\xdd\xee\xff\x00")),  # stale CF
            CanFrame(DEFAULT_RX_ID, encode_fc(block_size=1, st_min=0)),  # stale FC
            CanFrame(
                DEFAULT_RX_ID, pad_frame(b"\x10\x0a\x61\x10\x01\x02\x03\x04")
            ),  # valid FF (10 B)
            CanFrame(DEFAULT_RX_ID, encode_fc(block_size=1, st_min=0)),  # stray FC mid-RX
            CanFrame(DEFAULT_RX_ID, pad_frame(b"\x21\x05\x06\x07\x08\x00\x00\x00")),  # CF1 (4 B)
        ]
    )
    tp = IsoTpTransport(stale_bus, n_cr_timeout_s=5.0, clock=_fast_clock(), sleep=lambda _s: None)
    assert tp.recv_pdu(timeout_s=5.0) == b"\x61\x10\x01\x02\x03\x04\x05\x06\x07\x08"

    # NRC 0x78 deadline must bound recv_pdu timeout and terminate once max_pending_s expires.
    nrc_bus = _ScriptedBus([CanFrame(DEFAULT_RX_ID, pad_frame(b"\x03\x7f\x10\x78"))] * 20)
    t_nrc = [0.0]

    def _small_step_clock() -> float:
        t_nrc[0] += 0.05
        return t_nrc[0]

    tp_nrc = IsoTpTransport(
        nrc_bus,
        pending_timeout_s=5.0,
        max_pending_s=0.6,
        clock=_small_step_clock,
        sleep=lambda _s: None,
    )
    with pytest.raises(TransportTimeoutError):
        tp_nrc.request(b"\x10\x85", timeout_s=0.5)
    assert t_nrc[0] < 1.2  # bounded by max_pending_s, never stretched by pending_timeout_s=5.0


def test_isotp_bs_boundary_does_not_sleep_before_next_fc() -> None:
    """When BS=1 is reached, sender must wait for the next FC without sleeping STmin."""
    sleeps: list[float] = []
    bus = _ScriptedBus(
        [
            CanFrame(DEFAULT_RX_ID, encode_fc(block_size=1, st_min=0x0A)),  # 10 ms STmin, BS=1
            CanFrame(DEFAULT_RX_ID, encode_fc(block_size=1, st_min=0x0A)),
        ]
    )
    tp = IsoTpTransport(bus, n_bs_timeout_s=5.0, clock=_fast_clock(), sleep=sleeps.append)
    tp.send_pdu(b"\x34\x82" + (b"\xaa" * 16))  # FF (6B) + CF1 (7B) + CF2 (5B)
    assert len(bus.sent) == 3
    assert sleeps == []


def test_open_python_can_transport_wraps_backend_init_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Backend initialization errors must be wrapped in TransportError so CLI exits cleanly."""
    import sys
    import types

    from tools.hitachi_flasher.cli import main as cli_main
    from tools.hitachi_flasher.isotp import open_python_can_transport

    class _FakeCanError(Exception):
        pass

    fake_can = types.SimpleNamespace()

    def _boom(**_kwargs):
        raise _FakeCanError("PCAN handle invalid")

    fake_can.Bus = _boom
    monkeypatch.setitem(sys.modules, "can", fake_can)

    with pytest.raises(TransportError, match="failed to open CAN interface 'pcan'"):
        open_python_can_transport(interface="pcan", channel="PCAN_USBBUS1")

    assert cli_main(["ident"]) == 1
