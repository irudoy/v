"""Offline tests for tools/nulz_vq_plugin/flashers.py (log bridge, write_blocks, CAN sniff)."""

from __future__ import annotations

import logging
import struct
import sys
import types
from collections import deque
from dataclasses import dataclass
from typing import Any

import pytest

from tools.hitachi_flasher.crypto import CAL_END, CAL_START, LOW_ROM_END
from tools.hitachi_flasher.isotp import IsoTpTransport, TransportDisconnectedError
from tools.hitachi_flasher.protocol import HitachiFlasherConfig
from tools.hitachi_flasher.simulator import (
    HitachiEcuSimulator,
    build_synthetic_rom,
    recalc_dual_sum16,
)


class _StubModule(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)


def _install_nulz_stubs(monkeypatch: pytest.MonkeyPatch):
    """Register minimal nulz.sdk + nulz.transport.isotp stubs for flashers.py unit tests."""
    nulz_pkg = _StubModule("nulz")
    sdk_mod = _StubModule("nulz.sdk")

    @dataclass
    class _FlashCapabilities:
        supports_read: bool = True
        supports_verify: bool = True
        supports_write: bool = True
        supports_block_write: bool = True
        supports_recovery: bool = True
        write_hardware_qualified: bool = True
        read_only_default: bool = False
        supported_transports: tuple[str, ...] = ()
        expected_rom_sizes: tuple[int, ...] = ()
        block_size: int = 0x1000
        erase_blocks: tuple[tuple[int, int], ...] = ()
        protected_prefix_bytes: int = 0x8200
        protected_region_label: str = ""
        cal_region_range: tuple[int, int] = (0x8200, 0x20000)
        ecu_part_prefixes: tuple[str, ...] = ()
        self_verifying_write: bool = True
        supports_eeprom: bool = True
        eeprom_size: int = 4096
        eeprom_description: str = ""
        supports_reboot: bool = True
        notes: str = ""

    @dataclass
    class _FlashResult:
        ok: bool
        bytes_transferred: int = 0
        sha256: str = ""
        detail: str = ""
        ecu_modified: bool = False

    class _IsoTpRequestClient:
        def __init__(self, connection, **kwargs):
            self.connection = connection
            self._clock = kwargs.get("clock", lambda: 0.0)

    sdk_mod.ChecksumDomainStatus = type("ChecksumDomainStatus", (object,), {})
    sdk_mod.ChecksumReport = type("ChecksumReport", (object,), {})
    sdk_mod.FlashCapabilities = _FlashCapabilities
    sdk_mod.FlashEcuIdentity = type("FlashEcuIdentity", (object,), {})
    sdk_mod.FlashResult = _FlashResult
    sdk_mod.IsoTpRequestClient = _IsoTpRequestClient
    sdk_mod.NegativeResponseError = type("NegativeResponseError", (Exception,), {})
    sdk_mod.ProtocolError = type("ProtocolError", (Exception,), {})
    sdk_mod.TransportConfig = type("TransportConfig", (object,), {})
    sdk_mod.TransportConnection = type("TransportConnection", (object,), {})
    sdk_mod.TransportError = type("TransportError", (Exception,), {})

    transport_pkg = _StubModule("nulz.transport")
    isotp_mod = _StubModule("nulz.transport.isotp")
    isotp_mod.IsoTpError = type("IsoTpError", (Exception,), {})
    isotp_mod.IsoTpTimeoutError = type("IsoTpTimeoutError", (Exception,), {})
    nulz_pkg.sdk = sdk_mod
    nulz_pkg.transport = transport_pkg
    transport_pkg.isotp = isotp_mod
    monkeypatch.setitem(sys.modules, "nulz", nulz_pkg)
    monkeypatch.setitem(sys.modules, "nulz.sdk", sdk_mod)
    monkeypatch.setitem(sys.modules, "nulz.transport", transport_pkg)
    monkeypatch.setitem(sys.modules, "nulz.transport.isotp", isotp_mod)
    sys.modules.pop("tools.nulz_vq_plugin.flashers", None)
    return sdk_mod


def test_hitachi_flasher_log_bridge_idempotent_candlelight_and_debug_propagation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.hitachi_flasher import candlelight_isotp as cl_mod

    assert cl_mod.logger.name == "hitachi_flasher.candlelight_isotp"

    _install_nulz_stubs(monkeypatch)
    from tools.nulz_vq_plugin.flashers import ensure_hitachi_flasher_log_bridge

    captured: list[tuple[int, str]] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append((record.levelno, record.getMessage()))

    nulz_flasher_log = logging.getLogger("nulz.flasher")
    orig_nulz_level = nulz_flasher_log.level
    orig_nulz_prop = nulz_flasher_log.propagate
    hf_root = logging.getLogger("hitachi_flasher")
    orig_hf_level = hf_root.level

    nulz_flasher_log.setLevel(logging.INFO)
    nulz_flasher_log.propagate = False
    list_handler = _ListHandler()
    nulz_flasher_log.addHandler(list_handler)
    try:
        hf_root.setLevel(logging.NOTSET)
        hf_log = ensure_hitachi_flasher_log_bridge()
        ensure_hitachi_flasher_log_bridge()
        ensure_hitachi_flasher_log_bridge()
        bridges = [h for h in hf_log.handlers if getattr(h, "_is_nulz_flasher_bridge", False)]
        assert len(bridges) == 1

        logging.getLogger("hitachi_flasher.protocol").info("bridge-smoke-test-message")
        cl_mod.logger.info("candlelight-routed-info")
        cl_mod.logger.debug("candlelight-suppressed-at-info")
        assert captured == [
            (logging.INFO, "bridge-smoke-test-message"),
            (logging.INFO, "candlelight-routed-info"),
        ]

        captured.clear()
        nulz_flasher_log.setLevel(logging.DEBUG)
        ensure_hitachi_flasher_log_bridge()
        assert hf_log.level == logging.DEBUG
        cl_mod.logger.debug("candlelight-routed-debug")
        logging.getLogger("hitachi_flasher.protocol").debug("protocol-routed-debug")
        assert captured == [
            (logging.DEBUG, "candlelight-routed-debug"),
            (logging.DEBUG, "protocol-routed-debug"),
        ]
    finally:
        nulz_flasher_log.removeHandler(list_handler)
        nulz_flasher_log.setLevel(orig_nulz_level)
        nulz_flasher_log.propagate = orig_nulz_prop
        for b in [h for h in hf_root.handlers if getattr(h, "_is_nulz_flasher_bridge", False)]:
            hf_root.removeHandler(b)
        hf_root.setLevel(orig_hf_level)


def test_hitachi_provider_write_blocks_fail_closed_and_adapter_sniff_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk_mod = _install_nulz_stubs(monkeypatch)
    from tools import hitachi_flasher as hf
    from tools.nulz_vq_plugin.flashers import (
        HitachiCanFlashProvider,
        HitachiCanPluginConfig,
        _NulzIsoTpAdapter,
    )

    stock = build_synthetic_rom(rom_size=0x100000)
    cal_tune = bytearray(stock)
    cal_tune[0x8500] ^= 0x77
    recalc_dual_sum16(cal_tune)

    # 1. HitachiCanFlashProvider.write_blocks() with ref=None MUST fail closed to full write 34 82!
    sim = HitachiEcuSimulator(stock)
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.001
        return t[0]

    tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
    provider = HitachiCanFlashProvider(
        HitachiCanPluginConfig(
            mcu="SH7058",
            flasher=HitachiFlasherConfig(
                erase_poll_interval_s=0.0,
                verify_poll_interval_s=0.0,
                post_reset_delay_s=0.0,
            ),
        ),
        clock=_clk,
        sleep=lambda _s: None,
    )
    res = provider.write_blocks(tp, bytes(cal_tune), [8], confirmed=True)
    assert res.ok is True
    assert res.bytes_transferred == len(stock) - LOW_ROM_END

    # 2. HitachiCanFlashProvider.write_rom() aligns auto_cal_only + baseline_image cleanly.
    sim.flash[:] = stock
    provider._last_read = None
    res_cal = provider.write_rom(
        tp,
        bytes(cal_tune),
        confirmed=True,
        auto_cal_only=True,
        baseline_image=stock,
    )
    assert res_cal.ok is True
    assert res_cal.bytes_transferred == CAL_END - CAL_START

    # 3. _NulzIsoTpAdapter.sniff_can_frame() returns None for J2534 non-CAN,
    #    re-raises TransportDisconnectedError on real TransportError disconnects!
    class _J2534NonCanConn:
        def flush(self) -> None:
            pass

        def recv_frame(self, *, timeout_s: float = 0.0):
            del timeout_s
            raise sdk_mod.TransportError("recv_frame requires J2534 CAN protocol")

    adapter_j2534 = _NulzIsoTpAdapter(
        sdk_mod.IsoTpRequestClient(_J2534NonCanConn(), clock=_clk), hf
    )
    assert adapter_j2534.sniff_can_frame(0x180, 0.05) is None

    class _NotImplConn:
        def flush(self) -> None:
            raise NotImplementedError

        def recv_frame(self, *, timeout_s: float = 0.0):
            del timeout_s
            raise NotImplementedError

    adapter_notimpl = _NulzIsoTpAdapter(sdk_mod.IsoTpRequestClient(_NotImplConn(), clock=_clk), hf)
    assert adapter_notimpl.sniff_can_frame(0x180, 0.05) is None

    class _DisconnectedConn:
        def flush(self) -> None:
            pass

        def recv_frame(self, *, timeout_s: float = 0.0):
            del timeout_s
            raise sdk_mod.TransportError("USB CAN adapter disconnected")

    adapter_disc = _NulzIsoTpAdapter(
        sdk_mod.IsoTpRequestClient(_DisconnectedConn(), clock=_clk), hf
    )
    with pytest.raises(TransportDisconnectedError, match="USB CAN adapter disconnected"):
        adapter_disc.sniff_can_frame(0x180, 0.05)

    # Also verify flush() + busy-bus >64 frames works through _NulzIsoTpAdapter.sniff_can_frame().
    class _BusyNulzConn:
        def __init__(self) -> None:
            self.stale = deque(
                [
                    types.SimpleNamespace(
                        arbitration_id=0x180, data=struct.pack(">H", 9999) + b"\x00" * 6
                    )
                ]
            )
            self.live = deque(
                [
                    *(
                        types.SimpleNamespace(arbitration_id=0x284, data=b"\x00" * 8)
                        for _ in range(90)
                    ),
                    types.SimpleNamespace(
                        arbitration_id=0x180,
                        data=struct.pack(">H", round(700.0 * 8.0)) + b"\x00" * 6,
                    ),
                ]
            )

        def flush(self) -> None:
            self.stale.clear()

        def recv_frame(self, *, timeout_s: float = 0.0):
            del timeout_s
            if self.stale:
                return self.stale.popleft()
            if self.live:
                return self.live.popleft()
            return None

    t_busy = [0.0]

    def _busy_clk() -> float:
        t_busy[0] += 0.0002
        return t_busy[0]

    adapter_busy = _NulzIsoTpAdapter(
        sdk_mod.IsoTpRequestClient(_BusyNulzConn(), clock=_busy_clk), hf
    )
    raw_180 = adapter_busy.sniff_can_frame(0x180, 0.10)
    assert raw_180 is not None
    assert round(((raw_180[0] << 8) | raw_180[1]) * 0.125, 1) == 700.0
