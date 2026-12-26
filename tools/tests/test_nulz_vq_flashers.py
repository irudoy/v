"""Offline tests for tools/nulz_vq_plugin/flashers.py (log bridge, write_blocks, CAN sniff)."""

from __future__ import annotations

import logging
import struct
import types
from collections import deque
from contextlib import contextmanager
from typing import Any

import nulz_studio_sdk as sdk_mod
import pytest
from nulz_studio_sdk import (
    IsoTpError,
    IsoTpRequestClient,
    ProtocolError,
    TransportConfig,
    TransportConnection,
    TransportError,
)

from tools import hitachi_flasher as hf
from tools.hitachi_flasher.crypto import CAL_END, CAL_START, LOW_ROM_END
from tools.hitachi_flasher.isotp import IsoTpTransport, TransportDisconnectedError
from tools.hitachi_flasher.protocol import HitachiFlasherConfig
from tools.hitachi_flasher.protocol_types import EngineRunningError
from tools.hitachi_flasher.simulator import (
    HitachiEcuSimulator,
    build_synthetic_rom,
    recalc_dual_sum16,
)
from tools.nulz_vq_plugin.flashers import (
    HitachiCanFlashProvider,
    HitachiCanPluginConfig,
    NissanTcmFlashProvider,
    _NulzIsoTpAdapter,
    ensure_hitachi_flasher_log_bridge,
)


class _StubConn(TransportConnection):
    def __init__(self, config: TransportConfig | None = None) -> None:
        super().__init__(config or TransportConfig())
        self._open = True

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False


def test_hitachi_flasher_log_bridge_idempotent_and_debug_propagation() -> None:
    from tools.hitachi_flasher import eep_kernel_protocol as eep_mod

    assert eep_mod.log.name == "hitachi_flasher.eep_kernel"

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


def test_hitachi_provider_write_blocks_fail_closed_and_adapter_sniff_errors() -> None:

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
    class _J2534NonCanConn(_StubConn):
        def flush(self) -> None:
            pass

        def recv_frame(self, timeout_s: float = 0.0):
            del timeout_s
            raise sdk_mod.TransportError("recv_frame requires J2534 CAN protocol")

    adapter_j2534 = _NulzIsoTpAdapter(
        sdk_mod.IsoTpRequestClient(_J2534NonCanConn(), clock=_clk), hf
    )
    assert adapter_j2534.sniff_can_frame(0x180, 0.05) is None

    class _NotImplConn(_StubConn):
        def flush(self) -> None:
            raise NotImplementedError

        def recv_frame(self, timeout_s: float = 0.0):
            del timeout_s
            raise NotImplementedError

    adapter_notimpl = _NulzIsoTpAdapter(sdk_mod.IsoTpRequestClient(_NotImplConn(), clock=_clk), hf)
    assert adapter_notimpl.sniff_can_frame(0x180, 0.05) is None

    class _DisconnectedConn(_StubConn):
        def flush(self) -> None:
            pass

        def recv_frame(self, timeout_s: float = 0.0):
            del timeout_s
            raise sdk_mod.TransportError("USB CAN adapter disconnected")

    adapter_disc = _NulzIsoTpAdapter(
        sdk_mod.IsoTpRequestClient(_DisconnectedConn(), clock=_clk), hf
    )
    with pytest.raises(TransportDisconnectedError, match="USB CAN adapter disconnected"):
        adapter_disc.sniff_can_frame(0x180, 0.05)

    # Also verify flush() + busy-bus >64 frames works through _NulzIsoTpAdapter.sniff_can_frame().
    class _BusyNulzConn(_StubConn):
        def __init__(self) -> None:
            super().__init__()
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

        def recv_frame(self, timeout_s: float = 0.0):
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


def test_sm2_flasher_capabilities_preferred_config_and_fast_read_mode() -> None:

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
    bulk_events: list[str] = []

    @contextmanager
    def _fake_bulk_session():
        bulk_events.append("enter")
        try:
            yield
        finally:
            bulk_events.append("exit")

    class _Sm2IsoTpConn(_StubConn):
        def __init__(self) -> None:
            super().__init__(
                TransportConfig(provider_id="sm2", interface="iso15765", protocol="iso15765")
            )

        @property
        def hardware_isotp_max_pdu_size(self) -> int:
            return 4095

        def bulk_isotp_session(self):
            return _fake_bulk_session()

        def flush(self) -> None:
            pass

        def recv_frame(self, timeout_s: float = 0.0):
            del timeout_s
            raise NotImplementedError("recv_frame is not supported in SM2 'iso15765' mode")

    sm2_conn = _Sm2IsoTpConn()
    sm2_client = IsoTpRequestClient(sm2_conn)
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

    def _fake_request(
        payload: bytes,
        *,
        timeout_s: float = 2.0,
        pending_timeout_s: float = 5.0,
        tx_id: int | None = None,
        handle_nrc78: bool = True,
    ) -> bytes:
        del timeout_s, pending_timeout_s, tx_id, handle_nrc78
        seen_inside_bulk.append(bulk_events == ["enter"])
        if payload[0] == 0xA8:
            addr = (payload[1] << 16) | (payload[2] << 8) | payload[3]
            length = (payload[4] << 8) | payload[5]
            return b"\xe8\x00" + rom_sample[addr : addr + length]
        if payload[0] == 0xA9:
            crc = crc16_ccitt_reflected(rom_sample)
            return bytes((0xE9, 0x00, (crc >> 8) & 0xFF, crc & 0xFF))
        raise AssertionError(f"unexpected PDU: {payload.hex()}")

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

    def _fake_write_request(
        payload: bytes,
        *,
        timeout_s: float = 2.0,
        pending_timeout_s: float = 5.0,
        tx_id: int | None = None,
        handle_nrc78: bool = True,
    ) -> bytes:
        del timeout_s, pending_timeout_s, tx_id, handle_nrc78
        assert payload[0] == 0x34 and payload[1] == 0x81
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
    class _LegacyIsoTpConn(_StubConn):
        def __init__(self) -> None:
            super().__init__(
                TransportConfig(provider_id="sm2", interface="iso15765", protocol="iso15765")
            )

    legacy_client = IsoTpRequestClient(_LegacyIsoTpConn())
    legacy_adapter = _NulzIsoTpAdapter(legacy_client, hf)
    assert legacy_adapter.info is None
    with legacy_adapter.bulk_transfer_session():
        pass

    # IsoTpError cause maps to retryable TransportError; TransportError cause maps to disconnect.
    def _raise_isotp_framing(
        payload: bytes,
        *,
        timeout_s: float = 2.0,
        pending_timeout_s: float = 5.0,
        tx_id: int | None = None,
        handle_nrc78: bool = True,
    ) -> bytes:
        del payload, timeout_s, pending_timeout_s, tx_id, handle_nrc78
        raise ProtocolError("sequence mismatch") from IsoTpError("sequence mismatch")

    sm2_client.request = _raise_isotp_framing
    with pytest.raises(hf.TransportError) as exc_info:
        sm2_adapter.request(b"\xa8\x00\x00\x00\x00\x10")
    assert not isinstance(exc_info.value, hf.TransportDisconnectedError)

    def _raise_usb_disconnect(
        payload: bytes,
        *,
        timeout_s: float = 2.0,
        pending_timeout_s: float = 5.0,
        tx_id: int | None = None,
        handle_nrc78: bool = True,
    ) -> bytes:
        del payload, timeout_s, pending_timeout_s, tx_id, handle_nrc78
        raise ProtocolError("USB unplugged") from TransportError("USB unplugged")

    sm2_client.request = _raise_usb_disconnect
    with pytest.raises(hf.TransportDisconnectedError):
        sm2_adapter.request(b"\xa8\x00\x00\x00\x00\x10")

    # Provider must never expose private bus-borrowing helpers and must route
    # TransportConnection strictly through nulz_studio_sdk.IsoTpRequestClient.
    assert not hasattr(ecu_prov, "_try_borrow_candlelight_isotp")

    class _HostTransportConn(TransportConnection):
        def __init__(self) -> None:
            super().__init__(TransportConfig(provider_id="gs_usb", interface="can", protocol="can"))

        def open(self) -> None:
            self._open = True

        def close(self) -> None:
            self._open = False

        @property
        def hardware_isotp_max_pdu_size(self) -> int:
            return 512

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


def test_hitachi_provider_cross_flash_live_key_reference_and_post_cross_flash_blocks() -> None:
    """Verify cross-flash, post-cross-flash write_blocks, and reference caching safety."""
    src = bytearray(
        build_synthetic_rom(
            rom_size=0x100000,
            key32=0xCA908466,
            a_6f2e=0x1234,
            c_ners=0x5678,
            part_tag=b"1JK08A00000",
            seed_pattern=0x11,
        )
    )
    src[0x8204:0x820F] = b"1JK08A00000"
    src[0x820F:0x821A] = b"1JK08A00000"
    recalc_dual_sum16(src)
    src_bytes = bytes(src)

    tgt = bytearray(
        build_synthetic_rom(
            rom_size=0x100000,
            key32=0x11223344,
            a_6f2e=0xAAAA,
            c_ners=0xBBBB,
            part_tag=b"1JK78C00000",
            seed_pattern=0x77,
        )
    )
    tgt[0x8204:0x820F] = b"1JK78C00000"
    tgt[0x820F:0x821A] = b"1JK78C00000"
    recalc_dual_sum16(tgt)
    tgt_bytes = bytes(tgt)

    sim = HitachiEcuSimulator(src_bytes, part_number=b"1JK08A00000")
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.001
        return t[0]

    tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
    provider = HitachiCanFlashProvider(
        HitachiCanPluginConfig(
            mcu="SH7058",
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

    # 1. Read SRC backup (primes _last_read = SRC), then cross-flash SRC -> TGT.
    assert provider.read_rom(tp) == src_bytes
    cf_res = provider.write_rom(tp, tgt_bytes, confirmed=True)
    assert cf_res.ok is True, cf_res.detail
    assert cf_res.bytes_transferred == len(tgt_bytes) - LOW_ROM_END
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == tgt_bytes[LOW_ROM_END:]

    # Cached reference preserves live ECU low-ROM prefix SRC[:0x8200] + TGT[0x8200:].
    cached_ref = provider._matching_reference(tp, len(tgt_bytes))
    assert cached_ref == src_bytes[:LOW_ROM_END] + tgt_bytes[LOW_ROM_END:]

    # verify_rom succeeds against TGT despite differing immutable low-ROM.
    sim.part_number = b"1JK78C00000"
    ver_res = provider.verify_rom(tp, tgt_bytes)
    assert ver_res.ok is True, ver_res.detail
    assert "immutable low-ROM" in ver_res.detail

    # 2. Subsequent calibration edit on TGT file via write_blocks([8]) uses fast 34 81 with K_SRC.
    tgt_tuned = bytearray(tgt_bytes)
    tgt_tuned[0x8500] ^= 0x3C
    recalc_dual_sum16(tgt_tuned)
    tgt_tuned_bytes = bytes(tgt_tuned)

    cal_res = provider.write_blocks(tp, tgt_tuned_bytes, [8], confirmed=True)
    assert cal_res.ok is True, cal_res.detail
    assert cal_res.bytes_transferred == CAL_END - CAL_START
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == tgt_tuned_bytes[LOW_ROM_END:]
    assert provider._matching_reference(tp, len(tgt_tuned_bytes)) == (
        src_bytes[:LOW_ROM_END] + tgt_tuned_bytes[LOW_ROM_END:]
    )

    # 3. Protected low-ROM block rejection remains fail-closed.
    for bad_blocks in ([0], [7], [0, 8]):
        rej = provider.write_blocks(tp, tgt_tuned_bytes, bad_blocks, confirmed=True)
        assert rej.ok is False
        assert rej.ecu_modified is False
        assert "overlap protected low-ROM" in rej.detail

    # 4. Cross-flash without prior read_rom clears _last_read (never caches mismatched TGT prefix).
    provider._last_read = None
    no_ref_res = provider.write_rom(tp, tgt_bytes, confirmed=True)
    assert no_ref_res.ok is True, no_ref_res.detail
    assert provider._matching_reference(tp, len(tgt_bytes)) is None

    # 5. Externally primed TGT reference (K_TGT != live K_SRC) works for write_blocks([8])
    #    and clears the mismatched reference afterwards instead of keeping K_TGT cached.
    provider.prime_reference(tp, tgt_bytes)
    primed_res = provider.write_blocks(tp, tgt_tuned_bytes, [8], confirmed=True)
    assert primed_res.ok is True, primed_res.detail
    assert primed_res.bytes_transferred == CAL_END - CAL_START
    assert provider._matching_reference(tp, len(tgt_tuned_bytes)) is None

    # 6. Hard safety guards remain unchanged: size mismatch & low battery voltage fail closed.
    wrong_size = build_synthetic_rom(rom_size=0x180000, key32=0x11223344)
    size_res = provider.write_rom(tp, wrong_size, confirmed=True)
    assert size_res.ok is False
    assert size_res.ecu_modified is False
    assert "image size" in size_res.detail

    sim.battery_voltage_v = 10.2
    vbat_res = provider.write_rom(tp, tgt_bytes, confirmed=True)
    assert vbat_res.ok is False
    assert vbat_res.ecu_modified is False
    assert "battery voltage" in vbat_res.detail


def test_hitachi_provider_primed_baseline_runs_live_probe_and_fails_closed() -> None:
    """prime_reference() stays separate from _last_read and probes live ECU before 34 81."""
    src = bytearray(
        build_synthetic_rom(
            rom_size=0x100000,
            key32=0xCA908466,
            part_tag=b"1JK08A00000",
            seed_pattern=0x11,
        )
    )
    src[0x8204:0x820F] = b"1JK08A00000"
    src[0x820F:0x821A] = b"1JK08A00000"
    recalc_dual_sum16(src)
    src_bytes = bytes(src)

    tgt = bytearray(
        build_synthetic_rom(
            rom_size=0x100000,
            key32=0xF8F6B875,
            part_tag=b"1JK78C00000",
            seed_pattern=0x77,
        )
    )
    tgt[0x8204:0x820F] = b"1JK78C00000"
    tgt[0x820F:0x821A] = b"1JK78C00000"
    recalc_dual_sum16(tgt)
    tgt_bytes = bytes(tgt)

    tgt_cal = bytearray(tgt_bytes)
    tgt_cal[0x8500] ^= 0x3C
    recalc_dual_sum16(tgt_cal)
    tgt_cal_bytes = bytes(tgt_cal)

    def _make_provider_and_tp(
        ecu_flash: bytes, part_number: bytes
    ) -> tuple[HitachiEcuSimulator, IsoTpTransport, HitachiCanFlashProvider]:
        sim = HitachiEcuSimulator(ecu_flash, part_number=part_number)
        t = [0.0]

        def _clk() -> float:
            t[0] += 0.001
            return t[0]

        tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
        prov = HitachiCanFlashProvider(
            HitachiCanPluginConfig(
                mcu="SH7058",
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
        return sim, tp, prov

    # 1. Primed baseline does NOT populate _last_read and is not promoted after 34 81 Cal-Only,
    #    even when target key32 matches live ECU key32.
    sim_match, tp_match, prov_match = _make_provider_and_tp(tgt_bytes, b"1JK78C00000")
    prov_match.prime_reference(tp_match, tgt_bytes)
    assert prov_match._matching_reference(tp_match, len(tgt_bytes)) is None
    assert prov_match._matching_primed_baseline(tp_match, len(tgt_bytes)) == tgt_bytes

    cal_res = prov_match.write_blocks(tp_match, tgt_cal_bytes, [8], confirmed=True)
    assert cal_res.ok is True, cal_res.detail
    assert cal_res.bytes_transferred == CAL_END - CAL_START
    assert bytes(sim_match.flash) == tgt_cal_bytes
    assert prov_match._matching_reference(tp_match, len(tgt_cal_bytes)) is None
    assert prov_match._matching_primed_baseline(tp_match, len(tgt_cal_bytes)) is None

    # 2. Scenario A: ECU runs cross-flashed JK78C (K_SRC) with an MSCF patch at canonical 0xD6800
    #    (even with an intentional SUM16_B collision against stock JK78C!), while caller primes
    #    stock JK78C baseline -> probe_cal_only_eligible() catches MSCF and escalates to 34 82.
    ecu_patched = bytearray(src_bytes[:LOW_ROM_END] + tgt_bytes[LOW_ROM_END:])
    ecu_patched[0xD6800:0xD6804] = b"MSCF"
    ecu_patched[0xD681C:0xD6820] = bytes.fromhex("a55a5aa5")
    recalc_dual_sum16(ecu_patched)
    tgt_sum16_b = struct.unpack_from(">H", tgt_bytes, CAL_END)[0]
    cur_sum16_b = struct.unpack_from(">H", ecu_patched, CAL_END)[0]
    diff_u16 = (tgt_sum16_b - cur_sum16_b) & 0xFFFF
    orig_word = struct.unpack_from(">H", ecu_patched, 0x40000)[0]
    struct.pack_into(">H", ecu_patched, 0x40000, (orig_word + diff_u16) & 0xFFFF)
    recalc_dual_sum16(ecu_patched)
    assert ecu_patched[CAL_END : CAL_END + 2] == tgt_bytes[CAL_END : CAL_END + 2]

    sim_a, tp_a, prov_a = _make_provider_and_tp(bytes(ecu_patched), b"1JK78C00000")
    prov_a.prime_reference(tp_a, tgt_bytes)
    res_a = prov_a.write_blocks(tp_a, tgt_cal_bytes, [8], confirmed=True)
    assert res_a.ok is True, res_a.detail
    assert res_a.bytes_transferred == len(tgt_cal_bytes) - LOW_ROM_END
    assert bytes(sim_a.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim_a.flash[LOW_ROM_END:]) == tgt_cal_bytes[LOW_ROM_END:]
    assert sim_a.in_bootloader is False
    assert prov_a._matching_reference(tp_a, len(tgt_cal_bytes)) is None

    # 3. Scenario B: ECU runs JK08A (K_SRC) while caller primes stock JK78C baseline and calls
    #    write_blocks([8]) -> live probe catches ROM ID/code mismatch and escalates to 34 82.
    sim_b, tp_b, prov_b = _make_provider_and_tp(src_bytes, b"1JK08A00000")
    prov_b.prime_reference(tp_b, tgt_bytes)
    res_b = prov_b.write_blocks(tp_b, tgt_cal_bytes, [8], confirmed=True)
    assert res_b.ok is True, res_b.detail
    assert res_b.bytes_transferred == len(tgt_cal_bytes) - LOW_ROM_END
    assert bytes(sim_b.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim_b.flash[LOW_ROM_END:]) == tgt_cal_bytes[LOW_ROM_END:]
    assert sim_b.in_bootloader is False

    # 4. write_rom(auto_cal_only=True) uses _primed_baseline as baseline_image when omitted.
    sim_w, tp_w, prov_w = _make_provider_and_tp(tgt_bytes, b"1JK78C00000")
    prov_w.prime_reference(tp_w, tgt_bytes)
    res_w = prov_w.write_rom(tp_w, tgt_cal_bytes, confirmed=True, auto_cal_only=True)
    assert res_w.ok is True, res_w.detail
    assert res_w.bytes_transferred == CAL_END - CAL_START
    assert bytes(sim_w.flash) == tgt_cal_bytes
    assert prov_w._matching_reference(tp_w, len(tgt_cal_bytes)) is None
    assert prov_w._matching_primed_baseline(tp_w, len(tgt_cal_bytes)) is None

    # 5. Primed baseline takes precedence over a stale _last_read on the same connection:
    #    - Matching live ECU runs probe_cal_only_eligible() -> 34 81 and clears _last_read.
    #    - Patched live ECU (SUM16_B collision) escalates to 34 82 rather than using stale read.
    sim_reuse, tp_reuse, prov_reuse = _make_provider_and_tp(tgt_bytes, b"1JK78C00000")
    assert prov_reuse.read_rom(tp_reuse) == tgt_bytes
    assert prov_reuse._matching_reference(tp_reuse, len(tgt_bytes)) == tgt_bytes
    prov_reuse.prime_reference(tp_reuse, tgt_bytes)
    res_reuse_cal = prov_reuse.write_blocks(tp_reuse, tgt_cal_bytes, [8], confirmed=True)
    assert res_reuse_cal.ok is True, res_reuse_cal.detail
    assert res_reuse_cal.bytes_transferred == CAL_END - CAL_START
    assert prov_reuse._matching_reference(tp_reuse, len(tgt_cal_bytes)) is None

    sim_reuse.flash[:] = tgt_bytes
    assert prov_reuse.read_rom(tp_reuse) == tgt_bytes
    sim_reuse.flash[:] = ecu_patched
    prov_reuse.prime_reference(tp_reuse, tgt_bytes)
    res_reuse_esc = prov_reuse.write_blocks(tp_reuse, tgt_cal_bytes, [8], confirmed=True)
    assert res_reuse_esc.ok is True, res_reuse_esc.detail
    assert res_reuse_esc.bytes_transferred == len(tgt_cal_bytes) - LOW_ROM_END
    assert bytes(sim_reuse.flash[LOW_ROM_END:]) == tgt_cal_bytes[LOW_ROM_END:]
    assert prov_reuse._matching_reference(tp_reuse, len(tgt_cal_bytes)) is None
