"""End-to-end protocol and CLI tests for SH7058, SH7059, cal-only, RAM kernel, and real stock ROMs."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from tools.hitachi_flasher.cli import main as cli_main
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
    FlashProtocolError,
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


def _fast_config(**overrides) -> HitachiFlasherConfig:
    defaults = dict(
        erase_poll_interval_s=0.0,
        verify_poll_interval_s=0.0,
        post_reset_delay_s=0.0,
    )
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


def test_cli_simulated_commands(tmp_path: Path) -> None:
    sim_rom = build_synthetic_rom(rom_size=0x100000)
    rom_file = tmp_path / "stock.bin"
    rom_file.write_bytes(sim_rom)
    read_out = tmp_path / "read.bin"
    eep_out = tmp_path / "eeprom.bin"
    backup_out = tmp_path / "backup.bin"

    assert cli_main(["--simulate", "--sim-rom", str(rom_file), "ident"]) == 0
    assert cli_main(["--simulate", "--sim-rom", str(rom_file), "read", "-o", str(read_out)]) == 0
    assert read_out.read_bytes() == sim_rom
    assert (
        cli_main(["--simulate", "--sim-rom", str(rom_file), "read-eeprom", "-o", str(eep_out)]) == 0
    )
    assert len(eep_out.read_bytes()) == EEPROM_VIRTUAL_SIZE
    assert cli_main(["--simulate", "--sim-rom", str(rom_file), "verify", str(rom_file)]) == 0

    # Write without --allow-write fails closed (rc=3); without --backup fails closed (rc=3); --dry-run succeeds (rc=0)
    assert cli_main(["--simulate", "--sim-rom", str(rom_file), "write", str(rom_file)]) == 3
    assert (
        cli_main(
            ["--simulate", "--sim-rom", str(rom_file), "write", str(rom_file), "--allow-write"]
        )
        == 3
    )
    assert (
        cli_main(["--simulate", "--sim-rom", str(rom_file), "write", str(rom_file), "--dry-run"])
        == 0
    )
    # Stuck-in-bootloader dry-run fails closed (rc=1)
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "--sim-stuck-bootloader",
                "write",
                str(rom_file),
                "--dry-run",
            ]
        )
        == 1
    )
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "write",
                str(rom_file),
                "--allow-write",
                "--cal-only",
                "--backup",
                str(backup_out),
            ]
        )
        == 0
    )
    assert backup_out.read_bytes() == sim_rom

    # Existing --backup file is protected against accidental overwrite unless --overwrite-backup is passed.
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "write",
                str(rom_file),
                "--allow-write",
                "--cal-only",
                "--backup",
                str(backup_out),
            ]
        )
        == 3
    )
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "write",
                str(rom_file),
                "--allow-write",
                "--cal-only",
                "--backup",
                str(backup_out),
                "--overwrite-backup",
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "write",
                str(rom_file),
                "--allow-write",
                "--cal-only",
                "--skip-backup",
                "--reference",
                str(backup_out),
            ]
        )
        == 0
    )

    # Recovery from stuck-in-bootloader simulator
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "--sim-stuck-bootloader",
                "recover",
                str(rom_file),
            ]
        )
        == 3
    )
    assert (
        cli_main(
            [
                "--simulate",
                "--sim-rom",
                str(rom_file),
                "--sim-stuck-bootloader",
                "recover",
                str(rom_file),
                "--allow-write",
            ]
        )
        == 0
    )

    # Missing image file returns clean rc=1 (no uncaught traceback)
    assert cli_main(["--simulate", "verify", str(tmp_path / "does-not-exist.bin")]) == 1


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
    """Same-code supersession (v2 -> v3) must be blocked by cal_only (34 81) and allowed only in full mode (34 82)."""
    v2 = bytearray(
        build_synthetic_rom(rom_size=0x180000, key32=0xF8F6B875, part_tag=b"13LW0A00000")
    )
    v2[0x8204:0x820F] = b"13LW0A00000"
    v2[0x820F:0x821A] = b"13LW0A00000"
    recalc_dual_sum16(v2)

    # cal_only without reference_image must fail closed.
    with pytest.raises(FlashSafetyViolationError, match="requires reference_image"):
        validate_write_image(bytes(v2), mode="cal_only", reference_image=None)

    # Same-code v3: identical low-ROM [:0x8200] AND identical code [0x20000:], differing only in cal & embedded ROM ID.
    v3_spliced = bytearray(v2)
    v3_spliced[0x8204:0x820F] = b"13LW0C00000"
    v3_spliced[0x820F:0x821A] = b"13LW0C00000"
    v3_spliced[0x8500] ^= 0x33
    recalc_dual_sum16(v3_spliced)

    # Copy-2-only mutation at [0x820F..0x821A) (Copy 1 unchanged!) must also fail closed in cal_only.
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
