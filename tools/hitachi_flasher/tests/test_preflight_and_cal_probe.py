"""Tests for KOEO (RPM == 0) preflight, fast SUM16_B cal-only auto-detect, and wire logging."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import struct
import sys
import types

import pytest

from tools.hitachi_flasher.crypto import (
    CAL_END,
    CAL_START,
    LOW_ROM_END,
    RAM_KERNEL_BASE,
    RAM_KERNEL_ENTRY_VECTOR_OFFSET,
    build_ram_kernel_image,
)
from tools.hitachi_flasher.eep_kernel_client import run_eeprom_kernel_read
from tools.hitachi_flasher.isotp import (
    CanFrame,
    IsoTpTransport,
    TransportDisconnectedError,
    open_python_can_transport,
)
from tools.hitachi_flasher.protocol import (
    EngineRunningError,
    FlashSafetyViolationError,
    HitachiCanFlasher,
    HitachiFlasherConfig,
    SH7058_CANONICAL_MSCF_ADDRS,
    SH7059_CANONICAL_MSCF_ADDRS,
)
from tools.hitachi_flasher.simulator import (
    HitachiEcuSimulator,
    HitachiEepHandoffBus,
    build_synthetic_rom,
    recalc_dual_sum16,
)


JK08A_MSCF_ADDR = 0x000D6800
JK08A_LTCF_ADDR = 0x000DBF00
ME3B_MSCF_ADDR = 0x0013F000
ME3B_LTCF_ADDR = 0x00142300


def _make_flasher(sim: HitachiEcuSimulator, *, clock_step: float = 0.001, **cfg_overrides) -> HitachiCanFlasher:
    t = [0.0]

    def _clk() -> float:
        t[0] += clock_step
        return t[0]

    defaults = dict(
        erase_poll_interval_s=0.0,
        verify_poll_interval_s=0.0,
        post_reset_delay_s=0.0,
    )
    defaults.update(cfg_overrides)
    tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
    return HitachiCanFlasher(
        tp,
        config=HitachiFlasherConfig(**defaults),
        clock=_clk,
        sleep=lambda _s: None,
    )


def _install_nulz_stubs(monkeypatch: pytest.MonkeyPatch):
    """Register minimal nulz.sdk + nulz.transport.isotp stubs for flashers.py unit tests."""
    nulz_pkg = types.ModuleType("nulz")
    sdk_mod = types.ModuleType("nulz.sdk")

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

    transport_pkg = types.ModuleType("nulz.transport")
    isotp_mod = types.ModuleType("nulz.transport.isotp")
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


def test_engine_running_sid22_blocks_read_write_eeprom_and_ram_kernel() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0x55
    recalc_dual_sum16(tune)

    sim = HitachiEcuSimulator(stock, engine_rpm=750.0)
    flasher = _make_flasher(sim)

    with pytest.raises(EngineRunningError, match=r"Engine is running \(750 RPM\)"):
        flasher.read_rom()

    with pytest.raises(FlashSafetyViolationError, match=r"Engine is running \(750 RPM\)"):
        flasher.read_rom(rom_size=0x100000)

    with pytest.raises(EngineRunningError, match=r"Engine is running \(750 RPM\)"):
        flasher.read_eeprom()

    with pytest.raises(EngineRunningError, match=r"Engine is running \(750 RPM\)"):
        flasher.write_rom(bytes(tune), reference_image=stock)
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == stock

    with pytest.raises(EngineRunningError, match=r"Engine is running \(750 RPM\)"):
        flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == stock

    body = bytearray(0x300)
    struct.pack_into(">I", body, RAM_KERNEL_ENTRY_VECTOR_OFFSET, RAM_KERNEL_BASE + 0x180)
    kernel_img = build_ram_kernel_image(body)
    with pytest.raises(EngineRunningError, match=r"Engine is running \(750 RPM\)"):
        flasher.upload_ram_kernel(kernel_img)
    assert sim.in_bootloader is False

    # Explicit override for tests still works when requested.
    dumped = flasher.read_rom(allow_engine_running=True)
    assert dumped == stock


def test_identify_abort_if_engine_running_never_enters_10fb_or_sid23() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    sim = HitachiEcuSimulator(stock, engine_rpm=800.0)
    inner_tp = IsoTpTransport(sim, clock=lambda: 0.0, sleep=lambda _s: None)
    seen_pdus: list[bytes] = []

    class _SpyTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            seen_pdus.append(bytes(pdu))
            return inner_tp.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            inner_tp.flush()

    flasher = HitachiCanFlasher(
        _SpyTransport(),
        config=HitachiFlasherConfig(post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )

    with pytest.raises(EngineRunningError, match=r"Engine is running \(800 RPM\)"):
        flasher.identify(abort_if_engine_running=True)

    # Must have read 22 12 01, returned to 10 81, and NEVER entered 10 FB or issued SID 0x23!
    assert b"\x22\x12\x01" in seen_pdus
    assert seen_pdus[-1] == b"\x10\x81"
    assert b"\x10\xFB" not in seen_pdus
    assert not any(pdu and pdu[0] == 0x23 for pdu in seen_pdus)
    assert sim.session == 0x81

    # Also verify _open_eep_kernel_session / run_eeprom_kernel_read never enters 10 FB or SID 0x23.
    seen_pdus.clear()
    bridge = HitachiEepHandoffBus(sim)
    bridge_tp = IsoTpTransport(bridge, clock=lambda: 0.0, sleep=lambda _s: None)

    class _SpyBridgeTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            seen_pdus.append(bytes(pdu))
            return bridge_tp.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            bridge_tp.flush()

        def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
            return bridge_tp.sniff_can_frame(can_id, timeout_s)

    eep_flasher = HitachiCanFlasher(
        _SpyBridgeTransport(),
        config=HitachiFlasherConfig(post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(EngineRunningError, match=r"Engine is running \(800 RPM\)"):
        run_eeprom_kernel_read(eep_flasher, clock=lambda: 0.0, sleep=lambda _s: None)

    assert b"\x10\xFB" not in seen_pdus
    assert not any(pdu and pdu[0] == 0x23 for pdu in seen_pdus)
    assert b"\x10\xFA" not in seen_pdus


def test_engine_running_passive_can_0x180_blocks_read_and_write() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0xAA
    recalc_dual_sum16(tune)

    # Even if SID 0x22 reports 0 RPM, live passive CAN 0x180 > 0 RPM must fail closed (even after flush)!
    sim = HitachiEcuSimulator(stock, engine_rpm=0.0, passive_can_rpm=850.0)
    flasher = _make_flasher(sim)

    with pytest.raises(EngineRunningError, match=r"Engine is running \(850 RPM\)"):
        flasher.read_rom(rom_size=0x100000)

    sim.passive_can_rpm = 920.0
    with pytest.raises(EngineRunningError, match=r"Engine is running \(920 RPM\)"):
        flasher.write_rom(bytes(tune), reference_image=stock, auto_cal_only=False)
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == stock


def test_stale_0x180_rpm_frame_is_flushed_before_koeo_sniff() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0x11
    recalc_dual_sum16(tune)

    # Engine was shut down (now KOEO: live engine_rpm=0, live passive_can_rpm=0),
    # but a stale pre-shutdown 0x180 frame (1200 RPM) is still sitting in the RX queue!
    sim = HitachiEcuSimulator(stock, engine_rpm=0.0, broadcast_can_rpm=True)
    sim.inject_stock_rpm_frame(1200.0)
    flasher = _make_flasher(sim)

    # Flush drains the stale 1200 RPM frame and fresh sniff sees 0 RPM -> must NOT falsely block!
    assert flasher.read_rom() == stock

    sim.inject_stock_rpm_frame(1500.0)
    rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True
    assert bytes(sim.flash) == bytes(tune)


def test_busy_bus_more_than_64_non_0x180_frames_still_detects_running_rpm() -> None:
    # Simulate a busy 1000 fps powertrain CAN bus: 120 non-0x180 frames arrive before 0x180 (900 RPM).
    noise = [CanFrame(arbitration_id=0x284, data=b"\x01\x02\x03\x04\x05\x06\x07\x08") for _ in range(120)]
    rpm_raw = int(round(900.0 * 8.0))
    rpm_frame = CanFrame(arbitration_id=0x180, data=struct.pack(">H", rpm_raw) + b"\x00" * 6)

    class _BusyPowertrainBus:
        supports_nonblocking_flush = True

        def __init__(self) -> None:
            self.stale: deque[CanFrame] = deque(
                [CanFrame(arbitration_id=0x180, data=struct.pack(">H", 0) + b"\x00" * 6)]
            )
            self.live: deque[CanFrame] = deque([*noise, rpm_frame])
            self.flushed = False

        def send(self, frame: CanFrame) -> None:
            del frame

        def recv(self, timeout_s: float) -> CanFrame | None:
            if timeout_s == 0.0:
                self.flushed = True
                return self.stale.popleft() if self.stale else None
            if self.stale:
                return self.stale.popleft()
            if self.live:
                return self.live.popleft()
            return None

    bus = _BusyPowertrainBus()
    t = [0.0]

    def _fast_bus_clock() -> float:
        t[0] += 0.0002  # 0.2 ms per frame -> 121 frames = ~24 ms < 100 ms sniff window
        return t[0]

    tp = IsoTpTransport(bus, clock=_fast_bus_clock, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        tp,
        config=HitachiFlasherConfig(engine_off_sniff_s=0.10),
        clock=_fast_bus_clock,
        sleep=lambda _s: None,
    )

    with pytest.raises(EngineRunningError, match=r"Engine is running \(900 RPM\)"):
        flasher._check_engine_off(query_sid22=False)
    assert bus.flushed is True


def test_single_preflight_pass_per_read_rom_and_write_rom() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0x22
    recalc_dual_sum16(tune)

    sim = HitachiEcuSimulator(stock, engine_rpm=0.0, passive_can_rpm=0.0)
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.001
        return t[0]

    inner_tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
    sniff_calls = 0
    sid22_rpm_calls = 0

    class _CountingTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            nonlocal sid22_rpm_calls
            if pdu == b"\x22\x12\x01":
                sid22_rpm_calls += 1
            return inner_tp.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            inner_tp.flush()

        def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
            nonlocal sniff_calls
            sniff_calls += 1
            return inner_tp.sniff_can_frame(can_id, timeout_s)

    flasher = HitachiCanFlasher(
        _CountingTransport(),
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
            verify_boot_after_reset=False,
        ),
        clock=_clk,
        sleep=lambda _s: None,
    )

    # 1. read_rom() with auto-size -> exactly 1 passive sniff and 1 SID 22 12 01.
    assert flasher.read_rom() == stock
    assert sniff_calls == 1
    assert sid22_rpm_calls == 1

    # 2. read_rom(rom_size=...) -> exactly 1 passive sniff and 1 SID 22 12 01.
    sniff_calls = 0
    sid22_rpm_calls = 0
    assert flasher.read_rom(rom_size=0x100000) == stock
    assert sniff_calls == 1
    assert sid22_rpm_calls == 1

    # 3. write_rom(auto_cal_only=True, baseline_image=stock) -> exactly 1 passive sniff and 1 SID 22 12 01!
    sniff_calls = 0
    sid22_rpm_calls = 0
    rep = flasher.write_rom(bytes(tune), reference_image=None, auto_cal_only=True, baseline_image=stock)
    assert rep.ok is True
    assert rep.mode == "cal_only"
    assert sniff_calls == 1
    assert sid22_rpm_calls == 1


def test_koeo_zero_rpm_and_unsupported_sid22_bench_ecu_are_accepted() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0x33
    recalc_dual_sum16(tune)

    # 1. Explicit 0 RPM on both live 0x180 and SID 0x22 passes.
    sim = HitachiEcuSimulator(stock, engine_rpm=0.0, passive_can_rpm=0.0)
    flasher = _make_flasher(sim)
    assert flasher.read_rom(rom_size=0x100000) == stock
    rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True
    assert bytes(sim.flash) == bytes(tune)

    # 2. Bench ECU where 0x180 is absent AND 22 12 01 returns NRC 0x31 does NOT block KOEO.
    sim_bench = HitachiEcuSimulator(stock, engine_rpm=0.0)
    inner_tp = IsoTpTransport(sim_bench, clock=lambda: 0.0, sleep=lambda _s: None)

    class _NoRpmDidTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            if pdu == b"\x22\x12\x01":
                return b"\x7F\x22\x31"
            return inner_tp.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            inner_tp.flush()

    bench_flasher = HitachiCanFlasher(
        _NoRpmDidTransport(),
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
        ),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert bench_flasher.read_rom() == stock
    rep2 = bench_flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep2.ok is True


@pytest.mark.parametrize(
    ("rom_size", "mscf_addr", "ltcf_addr"),
    [
        (0x100000, JK08A_MSCF_ADDR, JK08A_LTCF_ADDR),
        (0x180000, ME3B_MSCF_ADDR, ME3B_LTCF_ADDR),
    ],
)
def test_fast_sum16_b_probe_dynamic_headers_32b_and_fail_closed_rules(
    rom_size: int,
    mscf_addr: int,
    ltcf_addr: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Build a patched base image with realistic 32-byte MSCF (incl. trailer a55a5aa5 at +0x1C)
    # and 32-byte LTCF (incl. build_fingerprint at +0x0C and LT01 integrity tag at +0x14).
    patched_base = bytearray(build_synthetic_rom(rom_size=rom_size))
    mscf_block = bytearray(32)
    mscf_block[0:4] = b"MSCF"
    mscf_block[4:8] = b"\x00\x02\x00\x05"
    mscf_block[0x1C:0x20] = bytes.fromhex("a55a5aa5")
    patched_base[mscf_addr : mscf_addr + 32] = mscf_block

    ltcf_block = bytearray(32)
    ltcf_block[0:4] = b"LTCF"
    ltcf_block[4:8] = b"\x00\x01\x00\x10"
    ltcf_block[0x0C:0x10] = bytes.fromhex("12345678")
    ltcf_block[0x14:0x18] = b"LT01"
    patched_base[ltcf_addr : ltcf_addr + 32] = ltcf_block
    recalc_dual_sum16(patched_base)
    base_bytes = bytes(patched_base)

    # Cal-only edit against patched_base.
    cal_tune = bytearray(base_bytes)
    cal_tune[0x8500:0x8510] = bytes(range(16))
    recalc_dual_sum16(cal_tune)

    sim = HitachiEcuSimulator(base_bytes)
    flasher = _make_flasher(sim)

    # 1. CRITICAL #2: baseline_image=None MUST fail closed to False / Full Flash 34 82!
    assert flasher.probe_cal_only_eligible(bytes(cal_tune), baseline_image=None) is False
    rep_no_base = flasher.write_rom(bytes(cal_tune), reference_image=None, auto_cal_only=True, baseline_image=None)
    assert rep_no_base.ok is True
    assert rep_no_base.mode == "full"

    # Reset ECU to base_bytes for remaining checks.
    sim.flash[:] = base_bytes

    # 2. Cal-only edit WITH baseline_image=base_bytes -> selects fast 34 81 Cal-Only!
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="hitachi_flasher"):
        rep_cal = flasher.write_rom(
            bytes(cal_tune),
            reference_image=None,
            auto_cal_only=True,
            baseline_image=base_bytes,
        )
    assert rep_cal.ok is True
    assert rep_cal.mode == "cal_only"
    assert rep_cal.blocks_written == (CAL_END - CAL_START) // 128
    assert bytes(sim.flash) == bytes(cal_tune)
    assert any("selecting fast 34 81 Cal-Only" in rec.message for rec in caplog.records)

    # 3. Balanced code/Map 2..5 edit in [CAL_END:] (SUM16_B collides intentionally!)
    #    where baseline_image[CAL_END:] != target[CAL_END:] -> MUST fail closed to False / 34 82!
    map2_edit = bytearray(cal_tune)
    map2_edit[0x8510] ^= 0x01
    w0 = struct.unpack_from(">H", map2_edit, 0x30000)[0]
    w1 = struct.unpack_from(">H", map2_edit, 0x30002)[0]
    struct.pack_into(">H", map2_edit, 0x30000, (w0 + 1) & 0xFFFF)
    struct.pack_into(">H", map2_edit, 0x30002, (w1 - 1) & 0xFFFF)
    recalc_dual_sum16(map2_edit)
    assert map2_edit[CAL_END : CAL_END + 2] == base_bytes[CAL_END : CAL_END + 2]  # SUM16_B collided!
    assert flasher.probe_cal_only_eligible(bytes(map2_edit), baseline_image=base_bytes) is False

    # 4. Balanced edit in MSCF bytes +0x10..+0x1F (e.g. trailer a55a5aa5) OR LTCF bytes +0x10..+0x1F (LT01)
    #    between ECU and target/baseline (SUM16_B collides!) -> 32-byte probe catches it and returns False!
    for hdr_addr, off_in_hdr in ((mscf_addr, 0x18), (ltcf_addr, 0x14)):
        alt_base = bytearray(cal_tune)
        w_a = struct.unpack_from(">H", alt_base, hdr_addr + off_in_hdr)[0]
        w_b = struct.unpack_from(">H", alt_base, hdr_addr + off_in_hdr + 2)[0]
        struct.pack_into(">H", alt_base, hdr_addr + off_in_hdr, (w_a + 1) & 0xFFFF)
        struct.pack_into(">H", alt_base, hdr_addr + off_in_hdr + 2, (w_b - 1) & 0xFFFF)
        recalc_dual_sum16(alt_base)
        assert alt_base[CAL_END : CAL_END + 2] == sim.flash[CAL_END : CAL_END + 2]  # SUM16_B collided!

        # Even if user opened alt_base as baseline_image, the ECU still has the old +0x14..+0x1F bytes!
        alt_tune = bytearray(alt_base)
        alt_tune[0x8520] ^= 0x05
        recalc_dual_sum16(alt_tune)
        assert flasher.probe_cal_only_eligible(bytes(alt_tune), baseline_image=bytes(alt_base)) is False

    # 5. Reverse direction: ECU has MSCF installed at canonical address (0x000D6800 / 0x0013F000),
    #    while target_image (and baseline_image) is unpatched stock (no MSCF magic in target!)
    #    with colliding SUM16_B -> canonical MSCF probe mismatches and returns False!
    stock_no_mscf = bytearray(cal_tune)
    # Remove MSCF & LTCF and compensate SUM16_B at 0x40000 so SUM16_B matches ECU!
    stock_no_mscf[mscf_addr : mscf_addr + 32] = b"\xFF" * 32
    stock_no_mscf[ltcf_addr : ltcf_addr + 32] = b"\xFF" * 32
    recalc_dual_sum16(stock_no_mscf)
    ecu_sum16_b = struct.unpack_from(">H", sim.flash, CAL_END)[0]
    cur_sum16_b = struct.unpack_from(">H", stock_no_mscf, CAL_END)[0]
    diff_u16 = (ecu_sum16_b - cur_sum16_b) & 0xFFFF
    orig_word = struct.unpack_from(">H", stock_no_mscf, 0x40000)[0]
    struct.pack_into(">H", stock_no_mscf, 0x40000, (orig_word + diff_u16) & 0xFFFF)
    recalc_dual_sum16(stock_no_mscf)
    assert stock_no_mscf[CAL_END : CAL_END + 2] == sim.flash[CAL_END : CAL_END + 2]  # SUM16_B collided!
    assert b"MSCF" not in stock_no_mscf[CAL_END:]
    assert mscf_addr in (SH7058_CANONICAL_MSCF_ADDRS if rom_size == 0x100000 else SH7059_CANONICAL_MSCF_ADDRS)
    assert flasher.probe_cal_only_eligible(bytes(stock_no_mscf), baseline_image=bytes(stock_no_mscf)) is False


def test_probe_cal_only_fails_closed_when_10fb_or_23_rejected() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    cal_tune = bytearray(stock)
    cal_tune[0x8500] ^= 0xFF
    recalc_dual_sum16(cal_tune)

    class _Reject10FbTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            del timeout_s
            if pdu == b"\x10\xFB":
                return b"\x7F\x10\x22"
            return b"\x7F\x23\x11"

        def flush(self) -> None:
            pass

    flasher = HitachiCanFlasher(_Reject10FbTransport(), clock=lambda: 0.0, sleep=lambda _s: None)
    assert flasher.probe_cal_only_eligible(bytes(cal_tune), baseline_image=stock) is False


def test_open_python_can_transport_includes_0x180_in_rx_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _FakeBus:
        def __init__(self, **kwargs):
            captured["init_kwargs"] = kwargs
            self.filters = kwargs.get("can_filters")

        def set_filters(self, filters):
            captured["set_filters"] = filters
            self.filters = filters

        def send(self, msg):
            del msg

        def recv(self, timeout=0.0):
            del timeout
            return None

    fake_can = types.SimpleNamespace(Bus=_FakeBus)
    monkeypatch.setitem(sys.modules, "can", fake_can)

    tp, _adapter = open_python_can_transport(
        interface="socketcan",
        channel="can0",
        tx_id=0x7E0,
        rx_id=0x7E8,
        auto_hw_isotp=False,
    )
    assert isinstance(tp, IsoTpTransport)
    filters = captured["init_kwargs"]["can_filters"]
    assert {"can_id": 0x7E8, "can_mask": 0x7FF, "extended": False} in filters
    assert {"can_id": 0x180, "can_mask": 0x7FF, "extended": False} in filters


def test_wire_logging_concise_info_candlelight_logger_and_debug_bridge(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0x42
    recalc_dual_sum16(tune)

    sim = HitachiEcuSimulator(stock)
    flasher = _make_flasher(sim)

    with caplog.at_level(logging.INFO, logger="hitachi_flasher"):
        rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True

    info_msgs = [r.message for r in caplog.records if r.levelno == logging.INFO]
    # Concise INFO summary: never emit one INFO line per 128-byte block (764 blocks)!
    assert len(info_msgs) < 40
    assert any("Identify:" in m for m in info_msgs)
    assert any("Session entered: 10 85" in m for m in info_msgs)
    assert any("SecurityAccess 27 81/82 unlocked" in m for m in info_msgs)
    assert any("Starting flash transfer: 34 81" in m for m in info_msgs)
    assert any("ECU 31 82 dual-SUM16 verified" in m for m in info_msgs)

    # candlelight_isotp logger must live under hitachi_flasher.* hierarchy!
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
        # Calling bridge setup multiple times attaches ONLY ONE bridge handler.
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

        # Enabling DEBUG on nulz.flasher propagates DEBUG through the bridge!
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
    assert res.bytes_transferred == len(stock) - LOW_ROM_END  # Full 34 82 write, NOT 34 81 Cal-Only!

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

    adapter_j2534 = _NulzIsoTpAdapter(sdk_mod.IsoTpRequestClient(_J2534NonCanConn(), clock=_clk), hf)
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

    adapter_disc = _NulzIsoTpAdapter(sdk_mod.IsoTpRequestClient(_DisconnectedConn(), clock=_clk), hf)
    with pytest.raises(TransportDisconnectedError, match="USB CAN adapter disconnected"):
        adapter_disc.sniff_can_frame(0x180, 0.05)

    # Also verify flush() + busy-bus >64 frames works through _NulzIsoTpAdapter.sniff_can_frame().
    class _BusyNulzConn:
        def __init__(self) -> None:
            self.stale = deque(
                [types.SimpleNamespace(arbitration_id=0x180, data=struct.pack(">H", 9999) + b"\x00" * 6)]
            )
            self.live = deque(
                [
                    *(
                        types.SimpleNamespace(arbitration_id=0x284, data=b"\x00" * 8)
                        for _ in range(90)
                    ),
                    types.SimpleNamespace(
                        arbitration_id=0x180,
                        data=struct.pack(">H", int(round(700.0 * 8.0))) + b"\x00" * 6,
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

    adapter_busy = _NulzIsoTpAdapter(sdk_mod.IsoTpRequestClient(_BusyNulzConn(), clock=_busy_clk), hf)
    raw_180 = adapter_busy.sniff_can_frame(0x180, 0.10)
    assert raw_180 is not None
    assert round(((raw_180[0] << 8) | raw_180[1]) * 0.125, 1) == 700.0
