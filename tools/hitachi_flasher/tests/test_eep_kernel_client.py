"""Unit and end-to-end tests for the SH7058/SH7059 Serial EEPROM RAM-kernel ISO-TP SF client."""

from __future__ import annotations

import hashlib
import struct

import pytest

from tools.hitachi_flasher.crypto import build_ram_kernel_image, crc16_ccitt_reflected
from tools.hitachi_flasher.eep_kernel_client import (
    EEP_PAGE_SIZE,
    EEP_RESP_NRC,
    EEP_TOTAL_SIZE,
    EepKernelClient,
    EepKernelError,
    EepKernelNrcError,
    load_default_eep_kernel_image,
    run_eeprom_kernel_read,
    run_eeprom_kernel_write,
)
from tools.hitachi_flasher.eep_kernel_client import main as cli_main
from tools.hitachi_flasher.isotp import IsoTpTransport
from tools.hitachi_flasher.protocol import HitachiCanFlasher, HitachiFlasherConfig
from tools.hitachi_flasher.simulator import EepKernelSimulator as _FakeEepKernelBus
from tools.hitachi_flasher.simulator import (
    HitachiEcuSimulator,
    build_synthetic_rom,
)
from tools.hitachi_flasher.simulator import HitachiEepHandoffBus as _HandoffCanBus


def test_ping_read_sr_and_full_read_with_retry() -> None:
    bus = _FakeEepKernelBus()
    bus.drop_next_read = 2
    now = [0.0]

    def clock() -> float:
        now[0] += 0.01
        return now[0]

    transport = IsoTpTransport(bus, clock=clock, sleep=lambda _s: None)
    client = EepKernelClient(transport, timeout_s=0.05, max_retries=3, clock=clock)
    info = client.ping()
    assert (info.ver_major, info.ver_minor) == (1, 1)
    assert info.sci2_ready is True
    assert info.write_armed is False
    assert info.mem_read_mf is True

    sr = client.read_status_register()
    assert sr.sr == 0
    assert sr.pcdr == 0x0015
    assert sr.ssr2 == 0x84

    rep = client.read_all()
    assert rep.data == bytes(bus.eeprom)
    assert rep.crc16_host == rep.crc16_ecu
    assert rep.sha256 == hashlib.sha256(bus.eeprom).hexdigest()


def test_read_all_detects_crc_mismatch() -> None:
    bus = _FakeEepKernelBus()
    bus.corrupt_next_crc = True
    transport = IsoTpTransport(bus, clock=lambda: 0.0, sleep=lambda _s: None)
    client = EepKernelClient(transport, timeout_s=0.05, clock=lambda: 0.0)
    with pytest.raises(EepKernelError, match="CRC-16 mismatch"):
        client.read_all()


def test_write_image_skips_unchanged_pages_and_disarms() -> None:
    initial = bytes((i * 13) & 0xFF for i in range(EEP_TOTAL_SIZE))
    target = bytearray(initial)
    target[0x0040:0x0060] = bytes([0xAA] * 32)
    target[0x01E0:0x0200] = bytes([0x55] * 32)

    bus = _FakeEepKernelBus(initial)
    transport = IsoTpTransport(bus, clock=lambda: 0.0, sleep=lambda _s: None)
    client = EepKernelClient(transport, timeout_s=0.05)

    wrep = client.write_image(bytes(target), current_image=initial, only_changed_pages=True)
    assert wrep.pages_written == 2
    assert wrep.pages_skipped == 126
    assert wrep.bytes_written == 64
    assert bus.commits == [0x0040, 0x01E0]
    assert bytes(bus.eeprom) == bytes(target)
    assert bus.write_armed is False

    client.reboot()
    assert bus.rebooted is True


def test_write_image_disarms_on_commit_error() -> None:
    initial = bytes([0xFF] * EEP_TOTAL_SIZE)
    target = bytearray(initial)
    target[0x0000] = 0x11
    target[0x0020] = 0x22

    bus = _FakeEepKernelBus(initial)
    bus.fail_commit_at = 0x0020
    transport = IsoTpTransport(bus, clock=lambda: 0.0, sleep=lambda _s: None)
    client = EepKernelClient(transport, timeout_s=0.05)

    with pytest.raises(EepKernelNrcError) as exc:
        client.write_image(bytes(target), current_image=initial)
    assert exc.value.err_code == 0x0C
    assert bus.write_armed is False


def test_end_to_end_10fa_upload_eeprom_clone_and_reboot_same_pdu_transport() -> None:
    """Same PduTransport handles both 10 FA upload and ISO-TP SF RAM-kernel commands."""
    stock_rom = build_synthetic_rom(rom_size=0x180000, part_tag=b"11ME3B00000")
    orig_eep = bytes((i * 29 + 3) & 0xFF for i in range(EEP_TOTAL_SIZE))
    clone_eep = bytearray(orig_eep)
    clone_eep[0x01E0:0x0200] = b"\xde\xad\xbe\xef" * 8
    clone_eep[0x0300:0x0320] = b"JN1BV36A08M123456" + bytes(15)

    ecu = HitachiEcuSimulator(stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000")
    bridge = _HandoffCanBus(ecu)
    # Unified PduTransport (identical interface to CandleLightIsoTpTransport and IsoTpTransport).
    transport = IsoTpTransport(bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        transport,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )

    body = bytearray(0x420)
    struct.pack_into(">I", body, 0xFC, 0xFFFF8900)
    kernel_img = build_ram_kernel_image(body)

    # 1. Identify + native 10 FA -> 27 FA/FB -> 34 80 -> 31 82 00/01 launch.
    pre_ident = flasher.identify()
    assert pre_ident.in_bootloader is False
    entry = flasher.upload_ram_kernel(
        kernel_img,
        a_val=pre_ident.sec27_a_6f2e or 0xFFFF,
        c_val=pre_ident.sec27_c_fa or 0xFFFF,
    )
    assert entry == 0xFFFF8900
    assert bridge.kernel_bus is not None

    # 2. Same PduTransport drives EepKernelClient directly (works identically on hw candleLight).
    client = EepKernelClient(transport, timeout_s=0.1)
    assert client.ping().write_armed is False
    read_rep = client.read_all()
    assert read_rep.data == orig_eep

    # 3. Write cloned EEPROM (only 2 changed pages) and verify full 4 KiB CRC-16.
    write_rep = client.write_image(bytes(clone_eep), current_image=read_rep.data)
    assert write_rep.pages_written == 2
    assert write_rep.pages_skipped == 126
    assert bridge.kernel_bus.write_armed is False

    # 4. Clean WDT reboot returns ECU to normal CAN Application with cloned EEPROM intact.
    client.reboot()
    assert bridge.kernel_bus is None
    assert bytes(ecu.eeprom) == bytes(clone_eep)
    post_ident = flasher.identify()
    assert post_ident.in_bootloader is False
    assert post_ident.rom_id == "1ME3B"


def test_stage_page_retries_on_timeout_and_commit_checks_addr_echo() -> None:
    bus = _FakeEepKernelBus()
    bus.drop_next_stage = 2
    now = [0.0]

    def clock() -> float:
        now[0] += 0.01
        return now[0]

    transport = IsoTpTransport(bus, clock=clock, sleep=lambda _s: None)
    client = EepKernelClient(transport, timeout_s=0.05, max_retries=3, clock=clock)
    assert client.arm_write(enable=True) is True
    page = bytes(range(EEP_PAGE_SIZE))
    client.stage_page(page)

    # Corrupted address echo in COMMIT_PAGE response must fail closed.
    bus.corrupt_next_commit_addr = True
    with pytest.raises(EepKernelError, match="malformed COMMIT_PAGE response"):
        client.commit_page(0x0040, page)


def test_request_raises_nrc_even_when_kernel_reports_cmd_zero() -> None:
    class _ZeroCmdNrcTransport:
        def flush(self) -> None:
            pass

        def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
            return bytes((EEP_RESP_NRC, 0x00, 0x02))

    client = EepKernelClient(_ZeroCmdNrcTransport())
    with pytest.raises(EepKernelNrcError) as exc:
        client.ping()
    assert exc.value.cmd == 0x00
    assert exc.value.err_code == 0x02


def test_cli_preflight_refuses_bad_inputs_before_opening_can(tmp_path, capsys, monkeypatch) -> None:
    def _must_not_open(**_kwargs):
        raise AssertionError("CAN transport must not be opened when preflight checks fail")

    monkeypatch.setattr(
        "tools.hitachi_flasher.eep_kernel_client.open_python_can_transport", _must_not_open
    )

    kernel_file = tmp_path / "k.bin"
    kernel_file.write_bytes(b"unused")
    inp_file = tmp_path / "in.bin"
    inp_file.write_bytes(bytes(EEP_TOTAL_SIZE))
    bkp_file = tmp_path / "bkp.bin"

    # Missing --allow-write
    assert (
        cli_main(["--kernel", str(kernel_file), "write", str(inp_file), "--backup", str(bkp_file)])
        == 2
    )
    assert "--allow-write" in capsys.readouterr().err

    # Wrong input size
    short_in = tmp_path / "short.bin"
    short_in.write_bytes(bytes(128))
    assert (
        cli_main(
            [
                "--kernel",
                str(kernel_file),
                "write",
                str(short_in),
                "--backup",
                str(bkp_file),
                "--allow-write",
            ]
        )
        == 2
    )
    assert "4096" in capsys.readouterr().err

    # Existing backup destination
    bkp_file.write_bytes(bytes(EEP_TOTAL_SIZE))
    assert (
        cli_main(
            [
                "--kernel",
                str(kernel_file),
                "write",
                str(inp_file),
                "--backup",
                str(bkp_file),
                "--allow-write",
            ]
        )
        == 2
    )
    assert "existing backup" in capsys.readouterr().err

    # Nonexistent explicit --kernel path fails preflight before CAN open
    assert cli_main(["--kernel", str(tmp_path / "missing.bin"), "probe"]) == 2
    assert "not found" in capsys.readouterr().err


def test_builtin_payload_and_high_level_read_write_helpers(tmp_path) -> None:
    builtin = load_default_eep_kernel_image()
    assert len(builtin) > 0x420

    stock_rom = build_synthetic_rom(rom_size=0x180000, part_tag=b"11ME3B00000")
    orig_eep = bytes((i * 17 + 5) & 0xFF for i in range(EEP_TOTAL_SIZE))
    new_eep = bytearray(orig_eep)
    new_eep[0x0FE0:0x0FE8] = b"VQCLONE!"

    ecu = HitachiEcuSimulator(stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000")
    bridge = _HandoffCanBus(ecu)
    transport = IsoTpTransport(bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        transport,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )

    read_rep = run_eeprom_kernel_read(flasher, clock=lambda: 0.0, sleep=lambda _s: None)
    assert read_rep.data == orig_eep

    bkp_path = tmp_path / "pre_write_backup.bin"
    wrep, cur_rep, saved_bkp = run_eeprom_kernel_write(
        flasher,
        bytes(new_eep),
        backup_path=bkp_path,
        only_changed_pages=True,
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert wrep.pages_written == 1
    assert wrep.pages_skipped == 127
    assert cur_rep.data == orig_eep
    assert saved_bkp == bkp_path
    assert bkp_path.read_bytes() == orig_eep
    assert bytes(ecu.eeprom) == bytes(new_eep)


def test_run_eeprom_kernel_write_enforces_vbat_cancel_and_bootloader_roundtrip(tmp_path) -> None:
    from tools.hitachi_flasher.protocol import FlashCancelledError, FlashSafetyViolationError

    stock_rom = build_synthetic_rom(rom_size=0x180000, part_tag=b"11ME3B00000")
    orig_eep = bytes((i * 11 + 3) & 0xFF for i in range(EEP_TOTAL_SIZE))
    new_eep = bytearray(orig_eep)
    new_eep[0x0040:0x0060] = b"\xab" * 32

    # 1. Low battery voltage (< 11.0 V) blocks EEPROM write before launching RAM-kernel.
    low_ecu = HitachiEcuSimulator(
        stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000", battery_voltage_v=10.4
    )
    low_bridge = _HandoffCanBus(low_ecu)
    low_tr = IsoTpTransport(low_bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    low_flasher = HitachiCanFlasher(
        low_tr,
        config=HitachiFlasherConfig(
            verify_poll_interval_s=0.0, post_reset_delay_s=0.0, min_battery_voltage_v=11.0
        ),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    with pytest.raises(FlashSafetyViolationError, match="battery voltage"):
        run_eeprom_kernel_write(
            low_flasher,
            bytes(new_eep),
            backup_path=tmp_path / "low_vbat_bkp.bin",
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        )
    assert bytes(low_ecu.eeprom) == orig_eep
    assert not (tmp_path / "low_vbat_bkp.bin").exists()

    # 2. Cancel during backup aborts cleanly, reboots ECU, and leaves EEPROM unmodified.
    ecu = HitachiEcuSimulator(stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000")
    bridge = _HandoffCanBus(ecu)
    tr = IsoTpTransport(bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        tr,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    cancelled = {"flag": False}

    def _cancel_mid_backup(done: int, _total: int, msg: str) -> None:
        if "Backing up" in msg and done >= 64:
            cancelled["flag"] = True

    with pytest.raises(FlashCancelledError):
        run_eeprom_kernel_write(
            flasher,
            bytes(new_eep),
            backup_path=tmp_path / "cancel_bkp.bin",
            on_progress=_cancel_mid_backup,
            cancel_check=lambda: cancelled["flag"],
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        )
    assert bytes(ecu.eeprom) == orig_eep
    assert bridge.kernel_bus is None  # clean reboot after cancel

    # 3. ECU stuck in bootloader writes EEPROM and succeeds without false in_bootloader error.
    ecu.flash[0x8200:] = b"\xff" * (len(ecu.flash) - 0x8200)
    ecu.power_on_reset()
    assert ecu.in_bootloader is True
    wrep, _cur, saved = run_eeprom_kernel_write(
        flasher,
        bytes(new_eep),
        backup_path=tmp_path / "boot_bkp.bin",
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert wrep.pages_written == 1
    assert saved == tmp_path / "boot_bkp.bin"
    assert bytes(ecu.eeprom) == bytes(new_eep)
    assert ecu.in_bootloader is True


def test_cli_reboot_subcommand_works_without_kernel_arg(monkeypatch) -> None:
    bus = _FakeEepKernelBus()
    transport = IsoTpTransport(bus, clock=lambda: 0.0, sleep=lambda _s: None)
    monkeypatch.setattr(
        "tools.hitachi_flasher.eep_kernel_client.open_python_can_transport",
        lambda **_kwargs: (transport, None),
    )
    rc = cli_main(["--no-verify-reboot", "reboot"])
    assert rc == 0
    assert bus.rebooted is True


def test_eeprom_kernel_no_wdt_on_error_session_reuse_and_explicit_reboot(tmp_path) -> None:
    from tools.hitachi_flasher.eep_kernel_client import reboot_eeprom_kernel

    stock_rom = build_synthetic_rom(rom_size=0x180000, part_tag=b"11ME3B00000")
    orig_eep = bytes((i * 19 + 5) & 0xFF for i in range(EEP_TOTAL_SIZE))
    new_eep = bytearray(orig_eep)
    new_eep[0x0040:0x0060] = b"\x5a" * 32

    ecu = HitachiEcuSimulator(stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000")
    bridge = _HandoffCanBus(ecu)
    tr = IsoTpTransport(bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        tr,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )

    # 1. Inject COMMIT_PAGE error during write: must NEVER trigger WDT reboot (0xA7).
    def _inject_commit_error(stage: str) -> None:
        if stage == "writing" and bridge.kernel_bus is not None:
            bridge.kernel_bus.fail_commit_at = 0x0040

    with pytest.raises(EepKernelError):
        run_eeprom_kernel_write(
            flasher,
            bytes(new_eep),
            backup_path=tmp_path / "err_bkp.bin",
            on_stage=_inject_commit_error,
            auto_reboot=True,
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        )
    assert bridge.kernel_bus is not None
    assert bridge.kernel_bus.rebooted is False

    # 2. Clear fault and re-run with auto_reboot=False: reuses active RAM-kernel without 10 FA.
    bridge.kernel_bus.fail_commit_at = None
    upload_calls = 0
    orig_upload = flasher.upload_ram_kernel

    def _counting_upload(*args, **kwargs):
        nonlocal upload_calls
        upload_calls += 1
        return orig_upload(*args, **kwargs)

    flasher.upload_ram_kernel = _counting_upload  # type: ignore[method-assign]
    wrep, _cur, _bkp = run_eeprom_kernel_write(
        flasher,
        bytes(new_eep),
        backup_path=tmp_path / "retry_bkp.bin",
        auto_reboot=False,
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert upload_calls == 0
    assert wrep.pages_written == 1
    assert bytes(ecu.eeprom) == bytes(new_eep)
    assert bridge.kernel_bus is not None

    # 3. Explicit reboot_eeprom_kernel sends 0xA7 and returns ECU to application.
    method, post_ident = reboot_eeprom_kernel(
        flasher,
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert method == "ram_kernel_wdt"
    assert bridge.kernel_bus is None
    assert post_ident is not None and post_ident.in_bootloader is False

    # 4. Calling reboot_eeprom_kernel when already in application falls back to 10 81.
    method2, post_ident2 = reboot_eeprom_kernel(
        flasher,
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert method2 == "session_1081"
    assert post_ident2 is not None and post_ident2.in_bootloader is False


def test_fast_ram_kernel_read_mem_sf_mf_retry_and_max_pdu_clamp() -> None:
    from types import SimpleNamespace

    from tools.hitachi_flasher.eep_kernel_client import EEP_MEM_READ_MAX

    fake_rom = bytes(((i * 73) ^ (i >> 3) ^ 0x5A) & 0xFF for i in range(4096))
    bus = _FakeEepKernelBus(flash=fake_rom)
    bus.drop_next_mem_read = 2
    now = [0.0]

    def clock() -> float:
        now[0] += 0.01
        return now[0]

    class _MaxPduIsoTpTransport(IsoTpTransport):
        info: SimpleNamespace | None = None

    transport = _MaxPduIsoTpTransport(bus, clock=clock, sleep=lambda _s: None)
    client = EepKernelClient(transport, timeout_s=0.05, max_retries=3, clock=clock)

    # SF boundary (1 B and 5 B) and MF boundary (6 B and 496 B)
    assert client.read_mem_chunk(0x0000, 1) == fake_rom[0:1]
    assert client.read_mem_chunk(0x0007, 5) == fake_rom[7:12]
    assert client.read_mem_chunk(0x0010, 6) == fake_rom[16:22]
    assert (
        client.read_mem_chunk(0x0200, EEP_MEM_READ_MAX)
        == fake_rom[0x200 : 0x200 + EEP_MEM_READ_MAX]
    )

    # Transport advertising max_pdu_size=128 clamps chunk_size to 126
    transport.info = SimpleNamespace(max_pdu_size=128)
    rep = client.read_flash(len(fake_rom))
    assert rep.chunk_size == 126
    assert rep.data == fake_rom
    assert rep.crc16_host == rep.crc16_ecu == crc16_ccitt_reflected(fake_rom)


def test_fast_ram_kernel_read_rom_fallback_cancel_and_reboot_on_crc_error() -> None:
    from tools.hitachi_flasher.eep_kernel_client import run_flash_kernel_read
    from tools.hitachi_flasher.protocol import FlashCancelledError
    from tools.hitachi_flasher.simulator import FaultScript

    stock_rom = build_synthetic_rom(rom_size=0x100000, part_tag=b"1JK08A00000")

    # 1. Normal fast read_rom() via 10 FA RAM-kernel v1.1 with monotonic progress and clean reboot.
    ecu = HitachiEcuSimulator(stock_rom, part_number=b"1JK08A00000")
    tr = IsoTpTransport(ecu, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher = HitachiCanFlasher(
        tr,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    progress_seen: list[tuple[int, int]] = []
    dumped = flasher.read_rom(on_progress=lambda d, t, _m: progress_seen.append((d, t)))
    assert dumped == stock_rom
    assert ecu._active_kernel is None
    assert ecu.in_bootloader is False
    assert progress_seen and all(t == len(stock_rom) for _d, t in progress_seen)
    assert [d for d, _t in progress_seen] == sorted(d for d, _t in progress_seen)

    # 2. Cancel mid-read cleanly reboots ECU back to CAN Application via 0xA7.
    cancel_flag = {"stop": False}

    def _cancel_cb(done: int, _total: int, _msg: str) -> None:
        if done >= 4096:
            cancel_flag["stop"] = True

    with pytest.raises(FlashCancelledError):
        flasher.read_rom(on_progress=_cancel_cb, cancel_check=lambda: cancel_flag["stop"])
    assert ecu._active_kernel is None
    assert flasher.identify().in_bootloader is False

    # 3. CRC-16 mismatch in read-only run_flash_kernel_read raises AND still reboots ECU via 0xA7.
    bridge = _HandoffCanBus(ecu)
    tr_b = IsoTpTransport(bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher_b = HitachiCanFlasher(
        tr_b,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )

    def _corrupt_crc_at_end(done: int, total: int, _msg: str) -> None:
        if done == total and bridge.kernel_bus is not None:
            bridge.kernel_bus.corrupt_next_mem_crc = True

    with pytest.raises(EepKernelError, match="CRC-16 mismatch"):
        run_flash_kernel_read(
            flasher_b,
            rom_size=4096,
            on_progress=_corrupt_crc_at_end,
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        )
    assert bridge.kernel_bus is None  # read-only error must not strand ECU in RAM-kernel

    # 4. Pre-launch 10 FA rejection cleanly falls back to native 10 FB -> 0x23.
    ecu_nofa = HitachiEcuSimulator(
        stock_rom,
        part_number=b"1JK08A00000",
        faults=FaultScript(reject_10_fa=True),
    )
    tr_nofa = IsoTpTransport(ecu_nofa, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher_nofa = HitachiCanFlasher(
        tr_nofa,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert flasher_nofa.read_rom(rom_size=4096) == stock_rom[:4096]
    assert ecu_nofa.launched_ram_kernel_entry is None

    # 5. Explicit use_ram_kernel=False skips 10 FA entirely.
    ecu_legacy = HitachiEcuSimulator(stock_rom, part_number=b"1JK08A00000")
    tr_legacy = IsoTpTransport(ecu_legacy, clock=lambda: 0.0, sleep=lambda _s: None)
    flasher_legacy = HitachiCanFlasher(
        tr_legacy,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    assert flasher_legacy.read_rom(rom_size=4096, use_ram_kernel=False) == stock_rom[:4096]
    assert ecu_legacy.launched_ram_kernel_entry is None
