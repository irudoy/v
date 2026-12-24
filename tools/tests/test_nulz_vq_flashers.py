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
    class _FlashEcuIdentity:
        ecu_id: str = ""
        rom_id: str = ""
        mcu: str = ""
        rom_size: int = 0
        protocol: str = ""
        battery_voltage: float | None = None
        in_bootloader: bool = False
        extra: dict[str, str] | None = None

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
            cfg = getattr(connection, "config", None)
            proto = str(getattr(cfg, "protocol", "") or "").strip().lower()
            iface = str(getattr(cfg, "interface", "") or "").strip().lower()
            self.use_hardware_isotp = bool(
                kwargs.get("use_hardware_isotp", proto == "iso15765" or iface == "iso15765")
            )

    @dataclass
    class _TransportConfig:
        provider_id: str = ""
        channel: str = ""
        interface: str = ""
        protocol: str = ""
        bitrate: int = 500_000
        listen_only: bool = False
        options: dict[str, Any] | None = None

    sdk_mod.ChecksumDomainStatus = type("ChecksumDomainStatus", (object,), {})
    sdk_mod.ChecksumReport = type("ChecksumReport", (object,), {})
    sdk_mod.FlashCapabilities = _FlashCapabilities
    sdk_mod.FlashEcuIdentity = _FlashEcuIdentity
    sdk_mod.FlashResult = _FlashResult
    sdk_mod.IsoTpRequestClient = _IsoTpRequestClient
    sdk_mod.NegativeResponseError = type("NegativeResponseError", (Exception,), {})
    sdk_mod.ProtocolError = type("ProtocolError", (Exception,), {})
    sdk_mod.TransportConfig = _TransportConfig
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


def test_hitachi_flasher_log_bridge_idempotent_and_debug_propagation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.hitachi_flasher import eep_kernel_protocol as eep_mod

    assert eep_mod.log.name == "hitachi_flasher.eep_kernel"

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
        eep_mod.log.info("eep-kernel-routed-info")
        eep_mod.log.debug("eep-kernel-suppressed-at-info")
        assert captured == [
            (logging.INFO, "bridge-smoke-test-message"),
            (logging.INFO, "eep-kernel-routed-info"),
        ]

        captured.clear()
        nulz_flasher_log.setLevel(logging.DEBUG)
        ensure_hitachi_flasher_log_bridge()
        assert hf_log.level == logging.DEBUG
        eep_mod.log.debug("eep-kernel-routed-debug")
        logging.getLogger("hitachi_flasher.protocol").debug("protocol-routed-debug")
        assert captured == [
            (logging.DEBUG, "eep-kernel-routed-debug"),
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


def test_sm2_flasher_capabilities_preferred_config_and_fast_read_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk_mod = _install_nulz_stubs(monkeypatch)
    import tools.hitachi_flasher as hf
    from tools.nulz_vq_plugin.flashers import (
        HitachiCanFlashProvider,
        NissanTcmFlashProvider,
        _NulzIsoTpAdapter,
    )

    ecu_prov = HitachiCanFlashProvider()
    assert "sm2" in ecu_prov.capabilities().supported_transports
    assert "gs_usb" in ecu_prov.capabilities().supported_transports
    ecu_cfg = ecu_prov.preferred_transport_config("sm2", "128:1")
    assert ecu_cfg is not None
    assert ecu_cfg.provider_id == "sm2"
    assert ecu_cfg.interface == "iso15765"
    assert ecu_cfg.protocol == "iso15765"
    assert ecu_cfg.channel == "128:1"
    assert ecu_cfg.bitrate == 500_000
    assert ecu_cfg.options == {"isotp_tx_id": 0x7E0, "isotp_rx_id": 0x7E8}
    assert ecu_prov.preferred_transport_config("python-can", "0") is None

    tcm_prov = NissanTcmFlashProvider()
    assert "sm2" in tcm_prov.capabilities().supported_transports
    tcm_cfg = tcm_prov.preferred_transport_config("sm2", "128:1")
    assert tcm_cfg is not None
    assert tcm_cfg.provider_id == "sm2"
    assert tcm_cfg.interface == "iso14230"
    assert tcm_cfg.protocol == "iso14230"

    # Hardware ISO-TP adapter propagates IsoTpRequestClient.hardware_isotp_max_pdu_size
    # (for 496 B RAM-kernel reads), delegates bulk_transfer_session(), and suppresses non-CAN
    # recv_frame NotImplementedError in sniff_can_frame.
    from contextlib import contextmanager

    class _Sm2IsoTpConn:
        config = sdk_mod.TransportConfig(
            provider_id="sm2", interface="iso15765", protocol="iso15765"
        )

        def flush(self) -> None:
            pass

        def recv_frame(self, *, timeout_s: float = 0.0):
            del timeout_s
            raise NotImplementedError("recv_frame is not supported in SM2 'iso15765' mode")

    sm2_conn = _Sm2IsoTpConn()
    sm2_client = sdk_mod.IsoTpRequestClient(sm2_conn)
    sm2_client.hardware_isotp_max_pdu_size = 4095
    bulk_events: list[str] = []

    @contextmanager
    def _fake_bulk_session():
        bulk_events.append("enter")
        try:
            yield
        finally:
            bulk_events.append("exit")

    sm2_client.bulk_transfer_session = _fake_bulk_session
    sm2_adapter = _NulzIsoTpAdapter(sm2_client, hf)
    assert sm2_adapter.info is not None
    assert sm2_adapter.info.max_pdu_size == 4095
    assert sm2_adapter.sniff_can_frame(0x180, 0.05) is None

    # EepKernelClient.read_flash() enters bulk_transfer_session around 0xA8 reads + 0xA9 CRC-16.
    from tools.hitachi_flasher.crypto import crc16_ccitt_reflected
    from tools.hitachi_flasher.eep_kernel_protocol import EepKernelClient
    from tools.hitachi_flasher.protocol import HitachiCanFlasher
    from tools.hitachi_flasher.protocol_ners import _NersTransferPlan

    rom_sample = bytes((i * 37 + 11) & 0xFF for i in range(512))
    seen_inside_bulk: list[bool] = []

    def _fake_request(pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        del timeout_s
        seen_inside_bulk.append(bulk_events == ["enter"])
        if pdu[0] == 0xA8:
            addr = (pdu[1] << 16) | (pdu[2] << 8) | pdu[3]
            length = (pdu[4] << 8) | pdu[5]
            return b"\xe8\x00" + rom_sample[addr : addr + length]
        if pdu[0] == 0xA9:
            crc = crc16_ccitt_reflected(rom_sample)
            return bytes((0xE9, 0x00, (crc >> 8) & 0xFF, crc & 0xFF))
        raise AssertionError(f"unexpected PDU: {pdu.hex()}")

    sm2_client.request = _fake_request
    report = EepKernelClient(sm2_adapter).read_flash(len(rom_sample))
    assert report.data == rom_sample
    assert report.chunk_size == 496
    assert seen_inside_bulk == [True, True, True]
    assert bulk_events == ["enter", "exit"]

    # HitachiCanFlasher._transfer_ners_blocks() enters bulk_transfer_session around 34 81/82 writes
    # and restores the normal mode cleanly on exit.
    bulk_events.clear()
    write_inside_bulk: list[bool] = []

    def _fake_write_request(pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        del timeout_s
        assert pdu[0] == 0x34 and pdu[1] == 0x81
        write_inside_bulk.append(bulk_events == ["enter"])
        return b"\x74\x02"

    sm2_client.request = _fake_write_request
    flasher = HitachiCanFlasher(sm2_adapter)
    image = bytes(0x8300)
    plan = _NersTransferPlan(start_addr=0x8200, end_addr=0x8300, subfunc=0x81, key32=0x04C9BD9F)
    blocks_written, retries = flasher._transfer_ners_blocks(image, plan)
    assert blocks_written == 2
    assert retries == 0
    assert write_inside_bulk == [True, True]
    assert bulk_events == ["enter", "exit"]

    # Older IsoTpRequestClient without bulk/PDU hooks degrades cleanly.
    legacy_client = sdk_mod.IsoTpRequestClient(sm2_conn)
    legacy_adapter = _NulzIsoTpAdapter(legacy_client, hf)
    assert legacy_adapter.info is None
    with legacy_adapter.bulk_transfer_session():
        pass

    # IsoTpError cause maps to retryable TransportError; TransportError cause maps to disconnect.
    from nulz.transport.isotp import IsoTpError  # ty: ignore[import-not-found]

    def _raise_isotp_framing(_pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        del timeout_s
        raise sdk_mod.ProtocolError("sequence mismatch") from IsoTpError("sequence mismatch")

    sm2_client.request = _raise_isotp_framing
    with pytest.raises(hf.TransportError) as exc_info:
        sm2_adapter.request(b"\xa8\x00\x00\x00\x00\x10")
    assert not isinstance(exc_info.value, hf.TransportDisconnectedError)

    def _raise_usb_disconnect(_pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        del timeout_s
        raise sdk_mod.ProtocolError("USB unplugged") from sdk_mod.TransportError("USB unplugged")

    sm2_client.request = _raise_usb_disconnect
    with pytest.raises(hf.TransportDisconnectedError):
        sm2_adapter.request(b"\xa8\x00\x00\x00\x00\x10")

    # Provider must never expose private bus-borrowing helpers and must route
    # TransportConnection strictly through nulz.sdk.IsoTpRequestClient.
    assert not hasattr(ecu_prov, "_try_borrow_candlelight_isotp")

    class _HostTransportConn(sdk_mod.TransportConnection):
        config = sdk_mod.TransportConfig(provider_id="gs_usb", interface="can", protocol="can")
        hardware_isotp_max_pdu_size = 512

        @property
        def bus(self) -> object:
            raise AssertionError("nulz.vq must not access private connection.bus")

        def read_battery_voltage(self) -> float:
            return 12.6

    host_conn = _HostTransportConn()
    with ecu_prov._open_flasher(host_conn) as (opened_flasher, _hf_mod):
        assert isinstance(opened_flasher.transport, _NulzIsoTpAdapter)
        assert opened_flasher._voltage_reader is not None
        assert opened_flasher._voltage_reader() == 12.6


def test_hitachi_and_tcm_provider_last_ecu_identity_non_intrusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_nulz_stubs(monkeypatch)
    from tools.hitachi_flasher.protocol_types import EngineRunningError
    from tools.nulz_vq_plugin.flashers import (
        HitachiCanFlashProvider,
        HitachiCanPluginConfig,
        NissanTcmFlashProvider,
    )

    stock = build_synthetic_rom(
        rom_size=0x100000, key32=0xCA908466, part_tag=b"1JK08A00000", seed_pattern=0x11
    )
    sim = HitachiEcuSimulator(stock, part_number=b"1JK08A00000")
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.001
        return t[0]

    tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
    provider = HitachiCanFlashProvider(
        HitachiCanPluginConfig(
            mcu="auto",
            flasher=HitachiFlasherConfig(
                fast_read_ram_kernel=False,
                erase_poll_interval_s=0.0,
                verify_poll_interval_s=0.0,
                post_reset_delay_s=0.0,
            ),
        ),
        clock=_clk,
        sleep=lambda _s: None,
    )
    assert provider.last_ecu_identity is None

    # 1. read_rom populates last_ecu_identity live during progress callbacks without extra probe.
    live_ids: list[Any] = []

    def _on_progress(_done: int, _total: int) -> None:
        if not live_ids:
            live_ids.append(provider.last_ecu_identity)

    dumped = provider.read_rom(tp, on_progress=_on_progress)
    assert dumped == stock
    assert len(live_ids) == 1
    read_id = live_ids[0]
    assert read_id is not None
    assert read_id.rom_id == "JK08A"
    assert read_id.mcu == "SH7058"
    assert read_id.rom_size == 0x100000
    assert read_id.protocol == "hitachi-can-native"
    assert read_id.extra["key32_5fe0"] == "0xCA908466"
    assert provider.last_ecu_identity is read_id

    # 2. verify_rom updates last_ecu_identity with a fresh object distinct from prior_id.
    res = provider.verify_rom(tp, stock)
    assert res.ok is True
    verify_id = provider.last_ecu_identity
    assert verify_id is not None
    assert verify_id == read_id
    assert verify_id is not read_id

    # 3. Pre-identify abort (KOEO) leaves prior_id object untouched (no stale leak on error).
    sim.engine_rpm = 950.0
    with pytest.raises(EngineRunningError):
        provider.read_rom(tp)
    assert provider.last_ecu_identity is verify_id
    sim.engine_rpm = 0.0

    # 4. Mid-read error after identify still exposes the newly captured FlashEcuIdentity.
    def _boom(_done: int, _total: int) -> None:
        raise RuntimeError("simulated mid-read interruption")

    with pytest.raises(RuntimeError, match="simulated mid-read interruption"):
        provider.read_rom(tp, on_progress=_boom)
    mid_err_id = provider.last_ecu_identity
    assert mid_err_id is not None
    assert mid_err_id.rom_id == "JK08A"
    assert mid_err_id is not verify_id

    # 5. Reusing an external HitachiCanFlasher with pre-existing last_identity must not leak
    #    that stale identity into a fresh provider on KOEO abort (nor mutate the flasher).
    from tools.hitachi_flasher.protocol import HitachiCanFlasher

    reused_flasher = HitachiCanFlasher(
        tp,
        config=HitachiFlasherConfig(fast_read_ram_kernel=False, post_reset_delay_s=0.0),
        clock=_clk,
        sleep=lambda _s: None,
    )
    pre_ident = reused_flasher.identify()
    assert reused_flasher.last_identity is pre_ident
    fresh_provider = HitachiCanFlashProvider(clock=_clk, sleep=lambda _s: None)
    assert fresh_provider.last_ecu_identity is None
    sim.engine_rpm = 1200.0
    with pytest.raises(EngineRunningError):
        fresh_provider.read_rom(reused_flasher)
    assert fresh_provider.last_ecu_identity is None
    assert reused_flasher.last_identity is pre_ident
    sim.engine_rpm = 0.0
    assert fresh_provider.read_rom(reused_flasher) == stock
    assert fresh_provider.last_ecu_identity is not None
    assert fresh_provider.last_ecu_identity.rom_id == "JK08A"

    # 6. NissanTcmFlashProvider also tracks last_ecu_identity from identify_ecu().
    tcm = NissanTcmFlashProvider(clock=_clk, sleep=lambda _s: None)
    assert tcm.last_ecu_identity is None

    class _FakeKwpClient:
        def start_communication(self) -> tuple[int, int]:
            return (0xEF, 0x8F)

        def request(self, pdu: bytes, *, timeout_s: float = 0.8) -> bytes:
            del timeout_s
            if pdu == b"\x1a\x81":
                return b"\x5a\x81AT_IK2"
            if pdu == b"\x1a\x84":
                return b"\x5a\x84SC005"
            if pdu[0] == 0x23:
                return b"\x63" + b"IK2CAL00" + b"\x00" * 8
            raise AssertionError(f"unexpected KWP request: {pdu.hex()}")

        def stop_communication(self) -> None:
            pass

    monkeypatch.setattr(tcm, "_make_client", lambda _conn: _FakeKwpClient())
    tcm_id = tcm.identify_ecu(types.SimpleNamespace())
    assert tcm_id.rom_id == "AT_IK2_SC005"
    assert tcm.last_ecu_identity is tcm_id
