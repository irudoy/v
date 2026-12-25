"""Exhaustive fault-injection, abort, preflight, and recovery tests for ``hitachi_flasher``."""

from __future__ import annotations

import contextlib
import logging
import struct
from typing import Any

import pytest

from tools.hitachi_flasher.crypto import (
    CAL_END,
    CAL_START,
    LOW_ROM_END,
    TAIL_MAGIC_FROM_END,
)
from tools.hitachi_flasher.isotp import (
    IsoTpTransport,
    TransportDisconnectedError,
    TransportTimeoutError,
)
from tools.hitachi_flasher.protocol import (
    FlashCancelledError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    FlashWriteInterruptedError,
    HitachiCanFlasher,
    HitachiFlasherConfig,
    validate_write_image,
)
from tools.hitachi_flasher.simulator import (
    FaultScript,
    HitachiEcuSimulator,
    build_synthetic_rom,
    recalc_dual_sum16,
)


def _make_flasher(sim: HitachiEcuSimulator, **cfg_overrides) -> HitachiCanFlasher:
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.2
        return t[0]

    defaults: dict[str, Any] = {
        "request_timeout_s": 0.5,
        "erase_poll_interval_s": 0.0,
        "erase_timeout_s": 100.0,
        "verify_poll_interval_s": 0.0,
        "verify_timeout_s": 100.0,
        "post_reset_delay_s": 0.0,
        "max_read_retries": 4,
        "max_block_retries": 4,
        "max_erase_poll_timeouts": 3,
    }
    defaults.update(cfg_overrides)
    tp = IsoTpTransport(
        sim, n_bs_timeout_s=0.5, n_cr_timeout_s=0.5, clock=_clk, sleep=lambda _s: None
    )
    return HitachiCanFlasher(
        tp, config=HitachiFlasherConfig(**defaults), clock=_clk, sleep=lambda _s: None
    )


def test_read_recovers_from_dropped_can_responses() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    # Drop multiple 0x23 responses (twice at 0x000000, once at 0x00007E, three times at 0x00017A)
    faults = FaultScript(drop_read_addresses={0x000000: 2, 0x00007E: 1, 0x00017A: 3})
    sim = HitachiEcuSimulator(stock, faults=faults)
    flasher = _make_flasher(sim)

    data = flasher.read_memory(0x000000, 0x400)
    assert data == stock[:0x400]
    assert all(v == 0 for v in faults.drop_read_addresses.values())


def test_27_81_precondition_failure_leaves_flash_untouched() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0xFF
    recalc_dual_sum16(tune)

    sim = HitachiEcuSimulator(stock, faults=FaultScript(reject_27_preconditions=True))
    flasher = _make_flasher(sim)

    with pytest.raises(FlashNegativeResponseError) as exc_info:
        flasher.write_rom(bytes(tune), reference_image=stock)
    assert exc_info.value.sid == 0x27
    assert exc_info.value.nrc == 0x22
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == stock


def test_cancel_after_unlock_before_erase_exits_cleanly() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0xFF
    recalc_dual_sum16(tune)

    sim = HitachiEcuSimulator(stock)
    flasher = _make_flasher(sim)
    calls = [0]

    def _cancel_on_third_check() -> bool:
        calls[0] += 1
        return calls[0] >= 3  # 1=pre-preflight, 2=post-preflight, 3=post-27-unlock (pre-erase)

    with pytest.raises(FlashCancelledError, match="before erase"):
        flasher.write_rom(bytes(tune), reference_image=stock, cancel_check=_cancel_on_third_check)

    assert sim.in_bootloader is False
    assert bytes(sim.flash) == stock


def test_transient_erase_poll_timeouts_succeed() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0xAA
    recalc_dual_sum16(tune)

    faults = FaultScript(erase_polls_needed=5, drop_erase_poll_numbers={2, 4})
    sim = HitachiEcuSimulator(stock, faults=faults)
    flasher = _make_flasher(sim)

    rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True
    assert bytes(sim.flash) == bytes(tune)


def test_power_loss_mid_erase_leaves_ecu_in_bootloader_and_recover_restores_it() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500] ^= 0x33
    tune[0x25000] ^= 0x77
    recalc_dual_sum16(tune)

    faults = FaultScript(erase_polls_needed=4, power_loss_on_erase_poll=2)
    sim = HitachiEcuSimulator(stock, faults=faults)
    flasher = _make_flasher(sim)

    with pytest.raises(FlashWriteInterruptedError) as exc_info:
        flasher.write_rom(bytes(tune), reference_image=stock)
    assert exc_info.value.phase == "erase"
    assert exc_info.value.ecu_in_bootloader is True

    # Power returns: ECU boots straight into low-ROM bootloader because NHU\xF9 was erased!
    sim.reconnect_bus(power_cycle=True)
    assert sim.in_bootloader is True

    # identify() detects stuck-in-bootloader state; read_rom() and write_rom() fail closed.
    stuck_ident = flasher.identify()
    assert stuck_ident.in_bootloader is True
    assert stuck_ident.key32_5fe0 is None  # 0x23 unavailable in low-ROM!
    with pytest.raises(FlashSafetyViolationError, match="recover_ecu"):
        flasher.read_rom()
    with pytest.raises(FlashSafetyViolationError, match="recover_ecu"):
        flasher.write_rom(bytes(tune))
    with pytest.raises(FlashSafetyViolationError, match="calibration-only"):
        flasher.write_calibrations(bytes(tune), reference_image=stock)

    # recover_ecu() pulls key32@0x5FE0 from backup image and restores full flash!
    rec = flasher.recover_ecu(stock)
    assert rec.ok is True
    assert rec.mode == "recovery"
    assert rec.post_reset_identity is not None
    assert rec.post_reset_identity.in_bootloader is False
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == stock


def test_crc_error_74_0a_and_lost_74_02_idempotent_retry() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8400:0x8600] = bytes(range(256)) * 2
    recalc_dual_sum16(tune)

    # Inject:
    # - 74 0A (CRC error) twice at 0x008200 and once at 0x008500
    # - Dropped 74 02 AFTER block is already programmed at 0x008280 (x2) and 0x01FF80 (last block)
    faults = FaultScript(
        crc_error_74_0a_addresses={0x008200: 2, 0x008500: 1},
        drop_74_02_after_write_addresses={0x008280: 2, 0x01FF80: 1},
    )
    sim = HitachiEcuSimulator(stock, faults=faults)
    flasher = _make_flasher(sim)

    rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True
    assert rep.block_retries == 6  # 2 + 1 + 2 + 1
    # Verify idempotency: blocks_programmed_count == exact unique blocks, NO double-programming!
    assert sim.blocks_programmed_count == (CAL_END - CAL_START) // 128
    assert bytes(sim.flash) == bytes(tune)


def test_write_error_74_04_and_power_loss_mid_write_then_recovery() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x30000] ^= 0x55
    recalc_dual_sum16(tune)

    # Case A: 74 04 flash program error at 0x020000
    sim_a = HitachiEcuSimulator(stock, faults=FaultScript(write_error_74_04_address=0x020000))
    flasher_a = _make_flasher(sim_a)
    with pytest.raises(FlashWriteInterruptedError) as exc_a:
        flasher_a.write_rom(bytes(tune), reference_image=stock)
    assert exc_a.value.phase == "write"
    assert exc_a.value.last_address == 0x020000
    assert sim_a.in_bootloader is True
    rec_a = flasher_a.recover_ecu(stock)
    assert rec_a.ok is True
    assert bytes(sim_a.flash) == stock

    # Case B: Power loss at 50% of full 1 MiB write (0x080000)
    sim_b = HitachiEcuSimulator(stock, faults=FaultScript(power_loss_at_write_address=0x080000))
    flasher_b = _make_flasher(sim_b)
    with pytest.raises(FlashWriteInterruptedError) as exc_b:
        flasher_b.write_rom(bytes(tune), reference_image=stock)
    assert exc_b.value.phase == "write"
    assert exc_b.value.last_address == 0x080000
    assert exc_b.value.bytes_written == 0x080000 - LOW_ROM_END

    # Power restored -> ECU stuck in low-ROM -> full recovery brings ECU back to application!
    sim_b.reconnect_bus(power_cycle=True)
    assert sim_b.in_bootloader is True
    rec_b = flasher_b.recover_ecu(bytes(tune))
    assert rec_b.ok is True
    assert sim_b.in_bootloader is False
    assert bytes(sim_b.flash) == bytes(tune)

    # Case C: Bus cable unplugged at 0x040000 without power cycle -> reconnect -> recover!
    sim_c = HitachiEcuSimulator(stock, faults=FaultScript(bus_disconnect_at_write_address=0x040000))
    flasher_c = _make_flasher(sim_c)
    with pytest.raises(FlashWriteInterruptedError) as exc_c:
        flasher_c.write_rom(bytes(tune), reference_image=stock)
    assert exc_c.value.phase == "write"
    sim_c.reconnect_bus(power_cycle=False)
    assert sim_c.in_bootloader is True
    rec_c = flasher_c.recover_ecu(stock)
    assert rec_c.ok is True
    assert bytes(sim_c.flash) == stock


@pytest.mark.parametrize(
    ("corrupt_addr", "expected_msg"),
    [
        (0x008500, "calibration SUM16 mismatch"),
        (0x030000, "main code SUM16 mismatch"),
    ],
)
def test_ecu_31_82_checksum_mismatch_detected_and_recoverable(
    corrupt_addr: int, expected_msg: str
) -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    faults = FaultScript(corrupt_flash_byte_on_verify=(corrupt_addr, 0xFF))
    sim = HitachiEcuSimulator(stock, faults=faults)
    flasher = _make_flasher(sim)

    with pytest.raises(FlashWriteInterruptedError, match=expected_msg) as exc_info:
        flasher.write_rom(stock, reference_image=stock)
    assert exc_info.value.phase == "verify"
    assert sim.in_bootloader is True

    # Recover cleanly on retry
    rec = flasher.recover_ecu(stock)
    assert rec.ok is True
    assert bytes(sim.flash) == stock


def test_preflight_safety_rejections_block_before_erase(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stock = build_synthetic_rom(rom_size=0x100000)

    # 1. Invalid boot header flags (0x8000 / 0x8080)
    bad_hdr = bytearray(stock)
    bad_hdr[0x8000] = 0xFF
    bad_hdr[0x8080] = 0xFF
    with pytest.raises(FlashSafetyViolationError, match="boot header flags"):
        validate_write_image(bytes(bad_hdr), expected_size=0x100000)

    # 2. Missing NHU\xF9 tail magic
    no_magic = bytearray(stock)
    no_magic[len(no_magic) - TAIL_MAGIC_FROM_END] = 0x00
    recalc_dual_sum16(no_magic)
    with pytest.raises(FlashSafetyViolationError, match="NHU"):
        validate_write_image(bytes(no_magic), expected_size=0x100000)

    # 3. Invalid dual-SUM16
    bad_sum = bytearray(stock)
    bad_sum[0x008500] ^= 0x01
    with pytest.raises(FlashSafetyViolationError, match="dual-SUM16"):
        validate_write_image(bytes(bad_sum), expected_size=0x100000)

    # 4. Wrong ROM size
    with pytest.raises(FlashSafetyViolationError, match="image size"):
        validate_write_image(stock, expected_size=0x180000)

    # 5. Differing immutable low-ROM [0x0000..0x6FFF] warns (never written by 34 81/82)
    mod_low = bytearray(stock)
    mod_low[0x1234] ^= 0xFF
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hitachi_flasher"):
        validate_write_image(bytes(mod_low), expected_size=0x100000, reference_image=stock)
    assert any("immutable low-ROM" in r.message for r in caplog.records)

    # 6. cal_only rejects changes >= 0x20000
    code_diff = bytearray(stock)
    code_diff[0x25000] ^= 0xFF
    recalc_dual_sum16(code_diff)
    with pytest.raises(FlashSafetyViolationError, match="calibration-only"):
        validate_write_image(
            bytes(code_diff), expected_size=0x100000, mode="cal_only", reference_image=stock
        )

    # 7. Mismatched Feistel key32 against live ECU logs advisory warning and uses live ECU key
    other_key_rom = build_synthetic_rom(rom_size=0x100000, key32=0x11223344, seed_pattern=0x55)
    sim = HitachiEcuSimulator(stock)
    flasher = _make_flasher(sim)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hitachi_flasher"):
        rep = flasher.write_rom(other_key_rom)
    assert rep.ok is True
    assert sim.in_bootloader is False
    assert bytes(sim.flash[:LOW_ROM_END]) == stock[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == other_key_rom[LOW_ROM_END:]
    assert any("0x11223344" in r.message and "0xCA908466" in r.message for r in caplog.records)

    # 8. Wrong image size against live ECU still blocks before erase
    wrong_size_rom = build_synthetic_rom(rom_size=0x180000, key32=0x11223344)
    with pytest.raises(FlashSafetyViolationError, match="image size"):
        flasher.write_rom(wrong_size_rom)

    # 9. Custom extra_checksum_validator (e.g. runtime32) fails closed
    def _reject_runtime32(_data: bytes) -> None:
        raise FlashSafetyViolationError("runtime32 mismatch")

    with pytest.raises(FlashSafetyViolationError, match="runtime32"):
        validate_write_image(
            stock, expected_size=0x100000, extra_checksum_validator=_reject_runtime32
        )


def test_low_rom_session_switch_wdt_reset_window_and_verify_3483_retries() -> None:
    """Verify silicon WDT reset window on 10 85 -> 10 C0 plus 31 82 / 34 83 / post-reset retries."""
    stock = build_synthetic_rom(rom_size=0x100000)
    tune = bytearray(stock)
    tune[0x8500:0x8520] = b"\x5a\xa5" * 16
    recalc_dual_sum16(tune)

    # 1) Simulate interrupted write (74 04) with realistic WDT reset silence window (2 drops)
    #    and NO manual power cycle before calling recover_ecu()!
    faults_wdt = FaultScript(
        write_error_74_04_address=0x020000,
        wdt_reset_silence_requests=2,
        drop_verify_poll_numbers={1, 2},
        crc_error_34_83_count=2,
    )
    sim = HitachiEcuSimulator(stock, faults=faults_wdt)
    flasher = _make_flasher(sim)

    with pytest.raises(FlashWriteInterruptedError) as exc_info:
        flasher.write_rom(bytes(tune), reference_image=stock)
    assert exc_info.value.phase == "write"
    assert sim.in_bootloader is True
    assert sim.session == 0x85  # still in active 10 85 -> next 10 C0 triggers WDT reset + silence!

    resets_before = sim.reset_count
    rec = flasher.recover_ecu(bytes(tune))
    assert rec.ok is True
    # WDT reset occurred both on 10 C0 exit from 10 85 AND on final 10 81 reboot!
    assert sim.reset_count >= resets_before + 2
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == bytes(tune)
    assert faults_wdt.drop_verify_poll_numbers == set()
    assert faults_wdt.crc_error_34_83_count == 0


def test_recovery_rejects_unsupported_rom_size_and_ram_kernel_cancel_resets() -> None:
    stock = build_synthetic_rom(rom_size=0x100000)
    sim = HitachiEcuSimulator(stock)
    sim.flash[0x8200:] = b"\xff" * (len(sim.flash) - 0x8200)
    sim.power_on_reset()
    assert sim.in_bootloader is True
    flasher = _make_flasher(sim)

    # Non-standard size (256 KiB) must be rejected even when ECU is in low-ROM (rom_size == 0).
    weird = build_synthetic_rom(rom_size=0x40000)
    with pytest.raises(FlashSafetyViolationError, match="unsupported ROM image size"):
        flasher.recover_ecu(weird)

    # Cancelling upload_ram_kernel mid-transfer sends 10 81 to exit 10 FA via WDT reset.
    sim_ok = HitachiEcuSimulator(stock)
    flasher_ok = _make_flasher(sim_ok)
    from tools.hitachi_flasher.crypto import (
        RAM_KERNEL_BASE,
        RAM_KERNEL_ENTRY_VECTOR_OFFSET,
        build_ram_kernel_image,
    )

    body = bytearray(0x300)
    struct.pack_into(">I", body, RAM_KERNEL_ENTRY_VECTOR_OFFSET, RAM_KERNEL_BASE + 0x100)
    kernel_img = build_ram_kernel_image(body)
    checks = [0]

    def _cancel_mid_upload() -> bool:
        checks[0] += 1
        return checks[0] >= 3  # allow pre-session + first chunk, cancel on second chunk

    with pytest.raises(FlashCancelledError):
        flasher_ok.upload_ram_kernel(kernel_img, cancel_check=_cancel_mid_upload)
    assert sim_ok.in_bootloader is False


def test_pre_erase_and_ram_kernel_failures_exit_low_rom_cleanly() -> None:
    """Failures before flash erase or during RAM-kernel load must send 10 81 to exit low-ROM."""
    stock = build_synthetic_rom(rom_size=0x100000, c_ners=0x1234, c_fa=0x5678)

    # 1) Wrong 27 82 key (NRC 0x35) after 27 81 already entered low-ROM.
    sim_key = HitachiEcuSimulator(stock)
    inner_key = IsoTpTransport(sim_key, clock=lambda: 0.0, sleep=lambda _s: None)

    class _Corrupt27KeyTransport:
        def __init__(self, inner: IsoTpTransport, target_sub: int) -> None:
            self._inner = inner
            self._target_sub = target_sub

        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            if len(pdu) == 6 and pdu[0] == 0x27 and pdu[1] == self._target_sub:
                pdu = pdu[:-1] + bytes((pdu[-1] ^ 0xFF,))
            return self._inner.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            self._inner.flush()

    flasher_key = HitachiCanFlasher(
        _Corrupt27KeyTransport(inner_key, 0x82),
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
        ),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(FlashNegativeResponseError) as exc_key:
        flasher_key.write_rom(stock, reference_image=stock)
    assert exc_key.value.nrc == 0x35
    assert sim_key.in_bootloader is False
    assert bytes(sim_key.flash) == stock

    # 2) Pre-erase NRC 0x22 on 31 81 82 F0 5A after 27 82 unlock.
    sim_erase = HitachiEcuSimulator(stock)
    inner_tp = IsoTpTransport(sim_erase, clock=lambda: 0.0, sleep=lambda _s: None)

    class _RejectEraseTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            if pdu[:3] == b"\x31\x81\x82":
                return b"\x7f\x31\x22"
            return inner_tp.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            inner_tp.flush()

    flasher_erase = HitachiCanFlasher(
        _RejectEraseTransport(),
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
        ),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(FlashNegativeResponseError) as exc_erase:
        flasher_erase.write_rom(stock, reference_image=stock)
    assert exc_erase.value.nrc == 0x22
    assert sim_erase.in_bootloader is False
    assert bytes(sim_erase.flash) == stock

    # 3) RAM-kernel 27 FB key failure and 31 82 RIPEMD-160 rejection both exit 10 FA cleanly.
    from tools.hitachi_flasher.crypto import (
        RAM_KERNEL_BASE,
        RAM_KERNEL_ENTRY_VECTOR_OFFSET,
        build_ram_kernel_image,
    )

    body = bytearray(0x200)
    struct.pack_into(">I", body, RAM_KERNEL_ENTRY_VECTOR_OFFSET, RAM_KERNEL_BASE + 0x100)
    kernel_img = build_ram_kernel_image(body)

    sim_fa = HitachiEcuSimulator(stock)
    inner_fa = IsoTpTransport(sim_fa, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher_fa = HitachiCanFlasher(
        _Corrupt27KeyTransport(inner_fa, 0xFB),
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
        ),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(FlashNegativeResponseError) as exc_fa:
        flasher_fa.upload_ram_kernel(kernel_img, c_val=0x5678)
    assert exc_fa.value.nrc == 0x35
    assert sim_fa.in_bootloader is False

    sim_ripemd = HitachiEcuSimulator(stock)
    inner_ripemd = IsoTpTransport(sim_ripemd, clock=lambda: 0.0, sleep=lambda _s: None)

    class _RejectRipemdTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            if pdu == b"\x31\x82\x01":
                return b"\x71\x82\x08"
            return inner_ripemd.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            inner_ripemd.flush()

    flasher_ripemd = HitachiCanFlasher(
        _RejectRipemdTransport(),
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
        ),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(FlashProtocolError, match="RIPEMD-160"):
        flasher_ripemd.upload_ram_kernel(kernel_img, c_val=0x5678)
    assert sim_ripemd.in_bootloader is False


def test_write_validates_image_before_touching_can_bus() -> None:
    """Invalid images must fail locally before any CAN traffic or identify() probe."""
    called: list[bytes] = []

    class _NoTouchTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            del timeout_s
            called.append(pdu)
            raise AssertionError(f"CAN bus must not be touched for invalid image, got {pdu.hex()}")

        def flush(self) -> None:
            pass

    flasher = HitachiCanFlasher(_NoTouchTransport(), clock=lambda: 0.0, sleep=lambda _s: None)
    with pytest.raises(FlashSafetyViolationError, match="unsupported ROM image size"):
        flasher.write_rom(b"")
    with pytest.raises(FlashSafetyViolationError, match="unsupported ROM image size"):
        flasher.recover_ecu(b"\xff" * 16)
    assert called == []


def test_identify_once_skips_10_81_when_no_session_or_transport_disconnected() -> None:
    """_identify_once() must not emit 10 81 when no session was entered or the bus disconnected."""
    sent_a: list[bytes] = []

    class _NoSessionTimeoutTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            del timeout_s
            sent_a.append(pdu)
            if pdu == b"\x10\xc0":
                return b"\x7f\x10\x12"
            if pdu[0] == 0x21:
                return b"\x7f\x21\x12"
            raise TransportTimeoutError("no response on 10 FB")

        def flush(self) -> None:
            pass

    flasher_a = HitachiCanFlasher(
        _NoSessionTimeoutTransport(), clock=lambda: 0.0, sleep=lambda _s: None
    )
    with pytest.raises(TransportTimeoutError):
        flasher_a._identify_once()
    assert b"\x10\x81" not in sent_a

    sent_b: list[bytes] = []

    class _DisconnectMidIdentifyTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            del timeout_s
            sent_b.append(pdu)
            if pdu == b"\x10\xc0":
                return b"\x50\xc0"
            if pdu[0] == 0x21:
                return b"\x7f\x21\x12"
            if pdu == b"\x10\xfb":
                return b"\x50\xfb"
            raise TransportDisconnectedError("adapter unplugged")

        def flush(self) -> None:
            pass

    flasher_b = HitachiCanFlasher(
        _DisconnectMidIdentifyTransport(), clock=lambda: 0.0, sleep=lambda _s: None
    )
    with pytest.raises(TransportDisconnectedError):
        flasher_b._identify_once()
    assert b"\x10\x81" not in sent_b


def test_validate_write_image_allows_reprog_flag_and_3483_log_differences_in_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Restoring pre-reflash stock (0x8080=0xEE) over a reflashed ECU (0x8080=0x00) must pass."""
    stock = bytearray(build_synthetic_rom(rom_size=0x100000))
    stock[0x8000:0x8080] = b"\xff" * 0x80
    stock[0x8080:0x8100] = b"\xee" * 0x80

    reflashed_ref = bytearray(stock)
    reflashed_ref[0x8080:0x8100] = (
        b"\x00" * 0x80
    )  # low-ROM sets 0x8080..0x80FF to 0x00 after first reflash
    reflashed_ref[0x7000:0x7030] = b"\x12" * 0x30  # 34 83 dealer reprog history slot

    # Pre-reflash stock vs reflashed ECU reference is allowed without low-ROM warning.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hitachi_flasher"):
        validate_write_image(bytes(stock), reference_image=bytes(reflashed_ref), mode="full")
        validate_write_image(bytes(stock), reference_image=bytes(reflashed_ref), mode="cal_only")
    assert not any("immutable low-ROM" in r.message for r in caplog.records)

    # Differing immutable low-ROM [0x0000..0x6FFF] emits an advisory warning without blocking.
    diff_low = bytearray(stock)
    diff_low[0x1000] ^= 0xFF
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hitachi_flasher"):
        validate_write_image(bytes(diff_low), reference_image=bytes(reflashed_ref), mode="full")
    assert any("immutable low-ROM" in r.message for r in caplog.records)


def test_power_loss_mid_cross_flash_recovers_with_original_ecu_backup() -> None:
    """Power loss mid-cross-flash (K_SRC != K_TGT) leaves ECU recoverable via SRC backup."""
    src = build_synthetic_rom(rom_size=0x100000, key32=0xCA908466, seed_pattern=0x11)
    tgt = build_synthetic_rom(rom_size=0x100000, key32=0x11223344, seed_pattern=0x77)
    sim = HitachiEcuSimulator(src, faults=FaultScript(power_loss_at_write_address=0x080000))
    flasher = _make_flasher(sim)

    with pytest.raises(FlashWriteInterruptedError) as exc_info:
        flasher.write_rom(tgt, reference_image=src)
    assert exc_info.value.phase == "write"
    assert exc_info.value.last_address == 0x080000

    sim.reconnect_bus(power_cycle=True)
    assert sim.in_bootloader is True
    with pytest.raises(FlashSafetyViolationError, match="recover_ecu"):
        flasher.write_rom(tgt)

    # Pre-write SRC backup carries the ECU's live K_SRC low-ROM key -> recovers cleanly!
    rec = flasher.recover_ecu(src)
    assert rec.ok is True
    assert sim.in_bootloader is False
    assert bytes(sim.flash) == src


def test_battery_voltage_monitoring_preflight_read_and_write_tracking() -> None:
    """VBAT via SID 0x22 1103 and external reader must gate writes and track dips across phases."""
    stock = build_synthetic_rom(rom_size=0x100000)

    # 1) Low VBAT (< 11.0V) blocks write before entering 10 85.
    sim_low = HitachiEcuSimulator(stock, battery_voltage_v=10.40)
    flasher_low = _make_flasher(sim_low)
    ident_low = flasher_low.identify()
    assert ident_low.battery_voltage_v == pytest.approx(10.40, abs=0.08)
    with pytest.raises(FlashSafetyViolationError, match="below minimum safe write threshold"):
        flasher_low.write_rom(stock, reference_image=stock)
    assert sim_low.in_bootloader is False

    # 2) High VBAT (> 15.5V) also blocks write.
    sim_high = HitachiEcuSimulator(stock, battery_voltage_v=16.00)
    flasher_high = _make_flasher(sim_high)
    with pytest.raises(FlashSafetyViolationError, match="exceeds maximum safe write threshold"):
        flasher_high.write_rom(stock, reference_image=stock)

    # 3) Periodic VBAT polling during read_memory() and external voltage_reader min tracking.
    sim_ok = HitachiEcuSimulator(stock, battery_voltage_v=12.64)
    samples = iter([12.60, 12.10, 11.85, 12.40])
    last_ext = [12.60]

    def _ext_v() -> float:
        with contextlib.suppress(StopIteration):
            last_ext[0] = next(samples)
        return last_ext[0]

    seen: list[tuple[float, str]] = []
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.05
        return t[0]

    tp = IsoTpTransport(sim_ok, clock=_clk, sleep=lambda _s: None)
    flasher_ext = HitachiCanFlasher(
        tp,
        config=HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
            voltage_poll_interval_s=0.2,
        ),
        clock=_clk,
        sleep=lambda _s: None,
        voltage_reader=_ext_v,
        on_voltage=lambda v, stage: seen.append((v, stage)),
    )
    rep = flasher_ext.write_calibrations(stock, reference_image=stock)
    assert rep.ok is True
    assert rep.battery_voltage_start_v == pytest.approx(12.60)
    assert rep.battery_voltage_min_v == pytest.approx(11.85)
    assert rep.battery_voltage_end_v == pytest.approx(12.40)
    assert "vbat=" in rep.detail
    assert any(stage == "erase" for _v, stage in seen)
    assert any(stage == "write" for _v, stage in seen)

    # 4) CAN-only VBAT polling during read_memory() switches 10 FB -> 10 C0 -> 22 11 03 -> 10 FB.
    can_seen: list[tuple[float, str]] = []
    t2 = [0.0]

    def _clk2() -> float:
        t2[0] += 0.05
        return t2[0]

    tp2 = IsoTpTransport(sim_ok, clock=_clk2, sleep=lambda _s: None)
    flasher_can = HitachiCanFlasher(
        tp2,
        config=HitachiFlasherConfig(voltage_poll_interval_s=0.2),
        clock=_clk2,
        sleep=lambda _s: None,
        on_voltage=lambda v, stage: can_seen.append((v, stage)),
    )
    chunk = flasher_can.read_memory(0x00000000, 256)
    assert chunk == stock[:256]
    assert any(stage == "read" and abs(v - 12.64) <= 0.08 for v, stage in can_seen)
