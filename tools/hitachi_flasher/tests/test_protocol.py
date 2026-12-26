"""End-to-end protocol and CLI tests for SH7058, SH7059, cal-only, RAM kernel, and stock ROMs."""

from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Any

import pytest

from tools.hitachi_flasher.crypto import (
    CAL_END,
    CAL_START,
    LOW_ROM_END,
    RAM_KERNEL_BASE,
    RAM_KERNEL_ENTRY_VECTOR_OFFSET,
    build_ram_kernel_image,
)
from tools.hitachi_flasher.isotp import IsoTpTransport
from tools.hitachi_flasher.protocol import (
    EEPROM_VIRTUAL_SIZE,
    FlashNegativeResponseError,
    FlashSafetyViolationError,
    HitachiCanFlasher,
    HitachiFlasherConfig,
    save_atomic_backup,
    validate_write_image,
)
from tools.hitachi_flasher.simulator import (
    FaultScript,
    HitachiEcuSimulator,
    build_synthetic_rom,
    recalc_dual_sum16,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
JK08A_STOCK = REPO_ROOT / "rom-images" / "23710-JK08A" / "1JK08A-20260726-stock.bin"
ME3B_STOCK = REPO_ROOT / "rom-images" / "23710-1ME3B" / "11ME3B-20260825-stock.bin"


def _fast_config(**overrides: Any) -> HitachiFlasherConfig:
    defaults: dict[str, Any] = {
        "erase_poll_interval_s": 0.0,
        "verify_poll_interval_s": 0.0,
        "post_reset_delay_s": 0.0,
    }
    defaults.update(overrides)
    return HitachiFlasherConfig(**defaults)


def _make_flasher(sim: HitachiEcuSimulator, **cfg_overrides) -> HitachiCanFlasher:
    t = [0.0]

    def _clk() -> float:
        t[0] += 0.001
        return t[0]

    tp = IsoTpTransport(sim, clock=_clk, sleep=lambda _s: None)
    return HitachiCanFlasher(
        tp, config=_fast_config(**cfg_overrides), clock=_clk, sleep=lambda _s: None
    )


@pytest.mark.parametrize(
    ("rom_size", "expected_mcu", "key32", "part_number"),
    [
        (0x100000, "SH7058", 0xCA908466, b"1JK08A00000"),
        (0x180000, "SH7059", 0x04C9BD9F, b"11ME3B00000"),
    ],
)
def test_full_lifecycle_ident_read_eeprom_write_and_cal_only(
    rom_size: int, expected_mcu: str, key32: int, part_number: bytes
) -> None:
    stock = build_synthetic_rom(
        rom_size=rom_size, key32=key32, part_tag=part_number, seed_pattern=0x11
    )
    eeprom = bytes((i * 19 + 7) & 0xFF for i in range(EEPROM_VIRTUAL_SIZE))
    sim = HitachiEcuSimulator(stock, eeprom_bytes=eeprom, part_number=part_number)
    flasher = _make_flasher(sim)

    # 1. Identify
    ident = flasher.identify()
    assert ident.in_bootloader is False
    assert ident.mcu == expected_mcu
    assert ident.rom_size == rom_size
    assert ident.key32_5fe0 == key32
    assert ident.sec27_a_6f2e == 0xFFFF
    assert ident.sec27_c_ners == 0xFFFF

    # 2. Read full ROM + EEPROM
    dumped = flasher.read_rom()
    assert dumped == stock
    assert flasher.read_eeprom() == eeprom

    # 3. Calibration-only write (34 81: only [0x8200..0x1FFFF] = 764 blocks)
    cal_tune = bytearray(stock)
    cal_tune[0x8500:0x8520] = bytes(range(32))
    recalc_dual_sum16(cal_tune)
    cal_report = flasher.write_calibrations(bytes(cal_tune), reference_image=stock)
    assert cal_report.ok is True
    assert cal_report.mode == "cal_only"
    assert cal_report.blocks_written == (CAL_END - CAL_START) // 128
    assert cal_report.verified_sum16 is True
    assert cal_report.wrote_history_log is True
    assert cal_report.post_reset_identity is not None
    assert cal_report.post_reset_identity.in_bootloader is False
    assert bytes(sim.flash) == bytes(cal_tune)

    # 4. Full write (34 82: [0x8200..ROM_END]) with both cal and code changes
    full_tune = bytearray(cal_tune)
    full_tune[0x20500:0x20540] = b"\x5a\xa5" * 32
    recalc_dual_sum16(full_tune)
    full_report = flasher.write_rom(bytes(full_tune), reference_image=bytes(cal_tune))
    assert full_report.ok is True
    assert full_report.mode == "full"
    assert full_report.blocks_written == (rom_size - LOW_ROM_END) // 128
    assert full_report.post_reset_identity is not None
    assert full_report.post_reset_identity.in_bootloader is False
    assert bytes(sim.flash) == bytes(full_tune)
    assert len(sim.history_writes) == 2
    assert sim.history_writes[-1] == b"\xff" * 48


def test_non_ffff_sec27_slot_enforces_exact_key_derivation() -> None:
    stock = build_synthetic_rom(rom_size=0x100000, key32=0xCA908466, a_6f2e=0x1234, c_ners=0x5678)
    sim = HitachiEcuSimulator(stock)
    flasher = _make_flasher(sim)

    ident = flasher.identify()
    assert ident.sec27_a_6f2e == 0x1234
    assert ident.sec27_c_ners == 0x5678

    # Flasher uses exact slot key -> unlocks cleanly.
    tune = bytearray(stock)
    tune[0x8600] ^= 0xFF
    recalc_dual_sum16(tune)
    rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True
    assert bytes(sim.flash) == bytes(tune)

    # Wrong key directly -> NRC 0x35 (invalidKey)
    sim.in_bootloader = True
    sim.session = 0x85
    sim.sec_unlocked_ners = False
    with pytest.raises(FlashNegativeResponseError) as exc_info:
        flasher._unlock_security(seed_sub=0x81, key_sub=0x82, a_val=0x1234, c_val=0x9999)
    assert exc_info.value.nrc == 0x35


def test_upload_ram_kernel_10fa_3480_3182() -> None:
    stock = build_synthetic_rom(rom_size=0x100000, c_fa=0x3456, a_6f2e=0x789A)
    sim = HitachiEcuSimulator(stock)
    flasher = _make_flasher(sim)

    body = bytearray(0x300)
    entry = RAM_KERNEL_BASE + 0x180
    struct.pack_into(">I", body, RAM_KERNEL_ENTRY_VECTOR_OFFSET, entry)
    body[0x180:0x188] = b"\x00\x0b\x00\x09\x00\x09\x00\x09"
    kernel_img = build_ram_kernel_image(body)

    launched = flasher.upload_ram_kernel(kernel_img, a_val=0x789A, c_val=0x3456)
    assert launched == entry
    assert sim.launched_ram_kernel_entry == entry
    assert bytes(sim.ram_kernel[: len(kernel_img)]) == kernel_img


def test_real_stock_rom_full_write_roundtrip() -> None:
    if not JK08A_STOCK.is_file():
        pytest.skip("JK08A stock ROM not present")
    stock = JK08A_STOCK.read_bytes()
    sim = HitachiEcuSimulator(stock, part_number=b"1JK08A00000")
    flasher = _make_flasher(sim)

    ident = flasher.identify()
    assert ident.mcu == "SH7058"
    assert ident.rom_size == 0x100000
    assert ident.key32_5fe0 == 0xCA908466

    # Modify a byte in cal area, fix dual SUM16, flash cal-only, verify exact bytes!
    tune = bytearray(stock)
    tune[0x8300] ^= 0x55
    recalc_dual_sum16(tune)
    rep = flasher.write_calibrations(bytes(tune), reference_image=stock)
    assert rep.ok is True
    assert bytes(sim.flash) == bytes(tune)


def test_atomic_backup_leaves_no_temp_files(tmp_path: Path) -> None:
    payload = b"\xde\xad\xbe\xef" * 1024
    dest = tmp_path / "nested" / "stock.bin"
    path, sha = save_atomic_backup(payload, dest, overwrite=False)
    assert path == dest
    assert dest.read_bytes() == payload
    assert len(sha) == 64
    assert list(dest.parent.iterdir()) == [dest]
    with pytest.raises(FileExistsError):
        save_atomic_backup(payload, dest, overwrite=False)


def test_read_eeprom_sh7059_virtual_base_and_async_nrc23_polling() -> None:
    """SH7059 reads 4 KiB EEPROM at 0xFFF50000 and polls through async NRC 0x23."""
    rom_59 = build_synthetic_rom(rom_size=0x180000, part_tag=b"11ME3B00000")
    eep_expected = bytes((i * 13 + 7) & 0xFF for i in range(EEPROM_VIRTUAL_SIZE))
    sim = HitachiEcuSimulator(
        rom_59,
        eeprom_bytes=eep_expected,
        faults=FaultScript(eeprom_nrc23_polls=2),
    )
    assert sim.eeprom_virtual_base == 0xFFF50000
    tp = IsoTpTransport(sim, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        tp,
        config=_fast_config(eeprom_poll_interval_s=0.0, eeprom_chunk_timeout_s=5.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    eep_got = flasher.read_eeprom()
    assert eep_got == eep_expected


def test_cal_only_rejects_embedded_rom_id_change_even_when_code_region_matches() -> None:
    """Same-code supersession (v2 -> v3) is blocked by cal_only (34 81) and allowed in 34 82."""
    v2 = bytearray(
        build_synthetic_rom(rom_size=0x180000, key32=0xF8F6B875, part_tag=b"13LW0A00000")
    )
    v2[0x8204:0x820F] = b"13LW0A00000"
    v2[0x820F:0x821A] = b"13LW0A00000"
    recalc_dual_sum16(v2)

    # cal_only without reference_image must fail closed.
    with pytest.raises(FlashSafetyViolationError, match="requires reference_image"):
        validate_write_image(bytes(v2), mode="cal_only", reference_image=None)

    # Same-code v3: identical low-ROM [:0x8200] & code [0x20000:], differing only in cal & ROM ID.
    v3_spliced = bytearray(v2)
    v3_spliced[0x8204:0x820F] = b"13LW0C00000"
    v3_spliced[0x820F:0x821A] = b"13LW0C00000"
    v3_spliced[0x8500] ^= 0x33
    recalc_dual_sum16(v3_spliced)

    # Copy-2-only mutation at [0x820F..0x821A) (Copy 1 unchanged!) must also fail in cal_only.
    copy2_only = bytearray(v2)
    copy2_only[0x820F:0x821A] = b"13LW0C00000"
    recalc_dual_sum16(copy2_only)

    assert bytes(v3_spliced[CAL_END:]) == bytes(v2[CAL_END:])
    assert bytes(copy2_only[CAL_END:]) == bytes(v2[CAL_END:])

    # cal_only must fail closed on embedded ROM ID difference (both copies AND copy-2-only)!
    with pytest.raises(FlashSafetyViolationError, match="embedded ROM ID"):
        validate_write_image(bytes(v3_spliced), mode="cal_only", reference_image=bytes(v2))
    with pytest.raises(FlashSafetyViolationError, match="embedded ROM ID"):
        validate_write_image(bytes(copy2_only), mode="cal_only", reference_image=bytes(v2))

    # Full mode accepts spliced v2[:0x8200] + v3[0x8200:] against backup_v2 reference.
    sha_hex, k32, _a, _c = validate_write_image(
        bytes(v3_spliced), mode="full", reference_image=bytes(v2)
    )
    assert len(sha_hex) == 64
    assert k32 == 0xF8F6B875

    # End-to-end simulator check: cal_only fails pre-erase; full write succeeds cleanly!
    sim = HitachiEcuSimulator(bytes(v2), part_number=b"13LW0A00000")
    flasher = _make_flasher(sim)
    with pytest.raises(FlashSafetyViolationError, match="embedded ROM ID"):
        flasher.write_calibrations(bytes(v3_spliced), reference_image=bytes(v2))
    assert bytes(sim.flash) == bytes(v2)

    report = flasher.write_rom(bytes(v3_spliced), reference_image=bytes(v2))
    assert report.ok is True
    assert report.mode == "full"
    assert bytes(sim.flash[LOW_ROM_END:]) == bytes(v3_spliced[LOW_ROM_END:])
    assert bytes(sim.flash[:0x7000]) == bytes(v2[:0x7000])


def test_last_identity_populated_by_read_rom_and_absent_on_koeo_abort() -> None:
    from tools.hitachi_flasher.protocol_types import EngineRunningError

    stock = build_synthetic_rom(
        rom_size=0x180000, key32=0x04C9BD9F, part_tag=b"11ME3B00000", seed_pattern=0x22
    )
    sim = HitachiEcuSimulator(stock, part_number=b"11ME3B00000")
    flasher = _make_flasher(sim, fast_read_ram_kernel=False)
    assert flasher.last_identity is None

    seen_in_progress: list[str] = []

    def _on_progress(_done: int, _total: int, _msg: str) -> None:
        if not seen_in_progress and flasher.last_identity is not None:
            seen_in_progress.append(flasher.last_identity.rom_id)

    dumped = flasher.read_rom(on_progress=_on_progress)
    assert dumped == stock
    assert seen_in_progress == ["1ME3B"]
    assert flasher.last_identity is not None
    assert flasher.last_identity.rom_id == "1ME3B"
    assert flasher.last_identity.mcu == "SH7059"
    assert flasher.last_identity.rom_size == 0x180000

    # KOEO abort during identify must not leave a partial/stale last_identity.
    sim_running = HitachiEcuSimulator(stock, part_number=b"11ME3B00000", engine_rpm=1200.0)
    flasher_running = _make_flasher(sim_running, fast_read_ram_kernel=False)
    with pytest.raises(EngineRunningError):
        flasher_running.read_rom()
    assert flasher_running.last_identity is None


def test_cross_flash_and_post_cross_flash_cal_writes_use_live_key32_and_sec27(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Cross-flash and subsequent cal writes encrypt 34 81/82 with live ECU low-ROM keys."""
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
    flasher = _make_flasher(sim, fast_read_ram_kernel=False)

    # 1. cal_only still rejects cross-flash (embedded ROM ID and code region differ).
    with pytest.raises(FlashSafetyViolationError, match="embedded ROM ID"):
        flasher.write_calibrations(tgt_bytes, reference_image=src_bytes)
    assert bytes(sim.flash) == src_bytes

    # 2. Full cross-flash SRC -> TGT with reference_image=SRC uses live K_SRC & live 27 81/82.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hitachi_flasher"):
        cf_rep = flasher.write_rom(tgt_bytes, reference_image=src_bytes)
    assert cf_rep.ok is True
    assert cf_rep.mode == "full"
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == tgt_bytes[LOW_ROM_END:]
    warn_text = "\n".join(r.message for r in caplog.records if r.levelno == logging.WARNING)
    assert "0x11223344" in warn_text
    assert "0xCA908466" in warn_text
    assert "immutable low-ROM" in warn_text

    # ECU now boots TGT application while retaining SRC immutable low-ROM (K_SRC).
    sim.part_number = b"1JK78C00000"
    ecu_after_cf = flasher.read_rom()
    assert ecu_after_cf == src_bytes[:LOW_ROM_END] + tgt_bytes[LOW_ROM_END:]

    # 3. Subsequent cal edit on TGT file (carries K_TGT) via write_calibrations (34 81).
    tgt_cal1 = bytearray(tgt_bytes)
    tgt_cal1[0x8500:0x8510] = bytes(range(16))
    recalc_dual_sum16(tgt_cal1)
    cal1_bytes = bytes(tgt_cal1)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hitachi_flasher"):
        cal_rep = flasher.write_calibrations(cal1_bytes, reference_image=ecu_after_cf)
    assert cal_rep.ok is True
    assert cal_rep.mode == "cal_only"
    assert cal_rep.blocks_written == (CAL_END - CAL_START) // 128
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == cal1_bytes[LOW_ROM_END:]
    assert any(
        "encrypting 34 81 blocks with live ECU key" in r.message
        for r in caplog.records
        if r.levelno == logging.WARNING
    )

    # 4. Subsequent cal edit via write_rom(auto_cal_only=True, baseline_image=cal1_bytes).
    tgt_cal2 = bytearray(cal1_bytes)
    tgt_cal2[0x8600] ^= 0x5A
    recalc_dual_sum16(tgt_cal2)
    cal2_bytes = bytes(tgt_cal2)

    auto_base_rep = flasher.write_rom(
        cal2_bytes,
        reference_image=None,
        auto_cal_only=True,
        baseline_image=cal1_bytes,
    )
    assert auto_base_rep.ok is True
    assert auto_base_rep.mode == "cal_only"
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == cal2_bytes[LOW_ROM_END:]

    # 5. Subsequent cal edit via write_rom(auto_cal_only=True, reference_image=ecu_readback).
    ecu_after_cal2 = flasher.read_rom()
    tgt_cal3 = bytearray(cal2_bytes)
    tgt_cal3[0x8700] ^= 0xA5
    recalc_dual_sum16(tgt_cal3)
    cal3_bytes = bytes(tgt_cal3)

    auto_ref_rep = flasher.write_rom(
        cal3_bytes,
        reference_image=ecu_after_cal2,
        auto_cal_only=True,
    )
    assert auto_ref_rep.ok is True
    assert auto_ref_rep.mode == "cal_only"
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == cal3_bytes[LOW_ROM_END:]

    # 6. Subsequent code edit (>= 0x20000) selects full 34 82 encrypted with live K_SRC.
    ecu_after_cal3 = flasher.read_rom()
    tgt_code = bytearray(cal3_bytes)
    tgt_code[0x25000] ^= 0xCC
    recalc_dual_sum16(tgt_code)
    code_bytes = bytes(tgt_code)

    code_rep = flasher.write_rom(
        code_bytes,
        reference_image=ecu_after_cal3,
        auto_cal_only=True,
    )
    assert code_rep.ok is True
    assert code_rep.mode == "full"
    assert bytes(sim.flash[:LOW_ROM_END]) == src_bytes[:LOW_ROM_END]
    assert bytes(sim.flash[LOW_ROM_END:]) == code_bytes[LOW_ROM_END:]


def test_cal_only_live_verification_blocks_mismatched_ecu_rom_id_and_code() -> None:
    """Direct write_calibrations and auto_cal_only+reference_image verify live ECU via 0x23."""
    src = bytearray(
        build_synthetic_rom(
            rom_size=0x100000,
            key32=0xF8F6B875,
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
    tgt_cal[0x8500] ^= 0x55
    recalc_dual_sum16(tgt_cal)
    tgt_cal_bytes = bytes(tgt_cal)

    # 1. Live ECU has JK08A while caller supplies matching local JK78C ref/target (same key32!).
    sim_diff_rom = HitachiEcuSimulator(src_bytes, part_number=b"1JK08A00000")
    flasher_diff_rom = _make_flasher(sim_diff_rom, fast_read_ram_kernel=False)
    with pytest.raises(FlashSafetyViolationError, match="live ECU embedded ROM ID"):
        flasher_diff_rom.write_calibrations(tgt_cal_bytes, reference_image=tgt_bytes)
    assert bytes(sim_diff_rom.flash) == src_bytes
    assert sim_diff_rom.in_bootloader is False

    with pytest.raises(FlashSafetyViolationError, match="live ECU embedded ROM ID"):
        flasher_diff_rom.write_rom(tgt_cal_bytes, reference_image=tgt_bytes, auto_cal_only=True)
    assert bytes(sim_diff_rom.flash) == src_bytes
    assert sim_diff_rom.in_bootloader is False

    # 2. Live ECU has same ROM ID and key32, but patched code (different SUM16_B at 0x20000).
    patched = bytearray(tgt_bytes)
    patched[0xD6800:0xD6804] = b"MSCF"
    recalc_dual_sum16(patched)
    patched_bytes = bytes(patched)
    assert patched_bytes[0x20000:0x20002] != tgt_bytes[0x20000:0x20002]

    sim_patched = HitachiEcuSimulator(patched_bytes, part_number=b"1JK78C00000")
    flasher_patched = _make_flasher(sim_patched, fast_read_ram_kernel=False)
    with pytest.raises(FlashSafetyViolationError, match="live ECU code region"):
        flasher_patched.write_calibrations(tgt_cal_bytes, reference_image=tgt_bytes)
    assert bytes(sim_patched.flash) == patched_bytes

    with pytest.raises(FlashSafetyViolationError, match="live ECU code region"):
        flasher_patched.write_rom(tgt_cal_bytes, reference_image=tgt_bytes, auto_cal_only=True)
    assert bytes(sim_patched.flash) == patched_bytes

    # 3. 10 FB / 0x23 rejected during preflight -> fail-closed before erase.
    sim_ok = HitachiEcuSimulator(tgt_bytes, part_number=b"1JK78C00000")
    inner_tp = IsoTpTransport(sim_ok, clock=lambda: 0.0, sleep=lambda _s: None)
    seen_10fb = 0

    class _RejectSecond10FbTransport:
        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            nonlocal seen_10fb
            if pdu == b"\x10\xfb":
                seen_10fb += 1
                if seen_10fb >= 2:
                    return b"\x7f\x10\x22"
            return inner_tp.request(pdu, timeout_s=timeout_s)

        def flush(self) -> None:
            inner_tp.flush()

    flasher_no_read = HitachiCanFlasher(
        _RejectSecond10FbTransport(),
        config=_fast_config(fast_read_ram_kernel=False),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(FlashSafetyViolationError, match="unable to verify live ECU"):
        flasher_no_read.write_calibrations(tgt_cal_bytes, reference_image=tgt_bytes)
    assert bytes(sim_ok.flash) == tgt_bytes
    assert sim_ok.in_bootloader is False

    # 4. Canonical MSCF patch with intentional SUM16_B collision at 0x20000 -> caught by
    #    _collect_cal_only_code_probes() in both write_calibrations and auto_cal_only+ref.
    colliding = bytearray(tgt_bytes)
    colliding[0xD6800:0xD6804] = b"MSCF"
    colliding[0xD681C:0xD6820] = bytes.fromhex("a55a5aa5")
    recalc_dual_sum16(colliding)
    tgt_sum16_b = struct.unpack_from(">H", tgt_bytes, CAL_END)[0]
    cur_sum16_b = struct.unpack_from(">H", colliding, CAL_END)[0]
    diff_u16 = (tgt_sum16_b - cur_sum16_b) & 0xFFFF
    orig_word = struct.unpack_from(">H", colliding, 0x40000)[0]
    struct.pack_into(">H", colliding, 0x40000, (orig_word + diff_u16) & 0xFFFF)
    recalc_dual_sum16(colliding)
    colliding_bytes = bytes(colliding)
    assert colliding_bytes[CAL_END : CAL_END + 2] == tgt_bytes[CAL_END : CAL_END + 2]

    sim_colliding = HitachiEcuSimulator(colliding_bytes, part_number=b"1JK78C00000")
    flasher_colliding = _make_flasher(sim_colliding, fast_read_ram_kernel=False)
    with pytest.raises(FlashSafetyViolationError, match="live ECU code region"):
        flasher_colliding.write_calibrations(tgt_cal_bytes, reference_image=tgt_bytes)
    assert bytes(sim_colliding.flash) == colliding_bytes

    with pytest.raises(FlashSafetyViolationError, match="live ECU code region"):
        flasher_colliding.write_rom(tgt_cal_bytes, reference_image=tgt_bytes, auto_cal_only=True)
    assert bytes(sim_colliding.flash) == colliding_bytes

    # 5. Calibration header mismatch at [0x8202..0x8204) with identical embedded ROM ID.
    hdr_diff = bytearray(tgt_bytes)
    hdr_diff[0x8202] ^= 0xFF
    recalc_dual_sum16(hdr_diff)
    hdr_diff_bytes = bytes(hdr_diff)

    sim_hdr = HitachiEcuSimulator(hdr_diff_bytes, part_number=b"1JK78C00000")
    flasher_hdr = _make_flasher(sim_hdr, fast_read_ram_kernel=False)
    with pytest.raises(FlashSafetyViolationError, match="live ECU calibration header"):
        flasher_hdr.write_calibrations(tgt_cal_bytes, reference_image=tgt_bytes)
    assert bytes(sim_hdr.flash) == hdr_diff_bytes

    # 6. Runtime32 field mismatch >= 0x20000 with colliding SUM16_B via rom_checksum_layout.
    rt_diff = bytearray(tgt_bytes)
    w_a = struct.unpack_from(">H", rt_diff, 0x20408)[0]
    w_b = struct.unpack_from(">H", rt_diff, 0x2040A)[0]
    struct.pack_into(">H", rt_diff, 0x20408, (w_a + 1) & 0xFFFF)
    struct.pack_into(">H", rt_diff, 0x2040A, (w_b - 1) & 0xFFFF)
    recalc_dual_sum16(rt_diff)
    rt_diff_bytes = bytes(rt_diff)
    assert rt_diff_bytes[CAL_END : CAL_END + 2] == tgt_bytes[CAL_END : CAL_END + 2]

    sim_rt = HitachiEcuSimulator(rt_diff_bytes, part_number=b"1JK78C00000")
    flasher_rt = _make_flasher(sim_rt, fast_read_ram_kernel=False)
    rt_layout = {"runtime32": [{"key": "rt_b", "xor_field": 0x20408, "sum_field": 0x20404}]}
    with pytest.raises(FlashSafetyViolationError, match="live ECU code region"):
        flasher_rt.write_rom(
            tgt_cal_bytes,
            reference_image=tgt_bytes,
            auto_cal_only=True,
            rom_checksum_layout=rt_layout,
        )
    assert bytes(sim_rt.flash) == rt_diff_bytes
