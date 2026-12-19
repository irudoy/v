"""Unit and end-to-end tests for the SH7058/SH7059 Serial EEPROM RAM-kernel ISO-TP SF client."""

from __future__ import annotations

from collections import deque
import hashlib
import struct

import pytest

from tools.hitachi_flasher.crypto import build_ram_kernel_image, crc16_ccitt_reflected
from tools.hitachi_flasher.eep_kernel_client import (
    EEP_CMD_ARM_WRITE,
    EEP_CMD_COMMIT_PAGE,
    EEP_CMD_CRC16_RANGE,
    EEP_CMD_PING,
    EEP_CMD_READ_CHUNK,
    EEP_CMD_READ_SR,
    EEP_CMD_REBOOT,
    EEP_CMD_STAGE_PAGE,
    EEP_PAGE_SIZE,
    EEP_READ_CHUNK_MAX,
    EEP_RESP_NRC,
    EEP_RESP_OFFSET,
    EEP_TOTAL_SIZE,
    EepKernelClient,
    EepKernelError,
    EepKernelNrcError,
    compute_commit_crc16,
    load_default_eep_kernel_image,
    main as cli_main,
    run_eeprom_kernel_read,
    run_eeprom_kernel_write,
)
from tools.hitachi_flasher.isotp import CanFrame, DEFAULT_RX_ID, DEFAULT_TX_ID, IsoTpTransport, pad_frame
from tools.hitachi_flasher.protocol import HitachiCanFlasher, HitachiFlasherConfig
from tools.hitachi_flasher.simulator import HitachiEcuSimulator, build_synthetic_rom


class _FakeEepKernelBus:
    """In-memory mock of the running SH-2E ISO-TP SF EEPROM RAM-kernel on 0x7E0 <-> 0x7E8."""

    def __init__(self, initial: bytes | None = None) -> None:
        self.eeprom = bytearray(
            initial if initial is not None else bytes((i * 19 + 7) & 0xFF for i in range(EEP_TOTAL_SIZE))
        )
        assert len(self.eeprom) == EEP_TOTAL_SIZE
        self.write_armed = False
        self.staged = [False] * EEP_PAGE_SIZE
        self.page_buf = bytearray(EEP_PAGE_SIZE)
        self.rebooted = False
        self.bp = 0
        self.drop_next_read = 0
        self.drop_next_stage = 0
        self.corrupt_next_crc = False
        self.corrupt_next_commit_addr = False
        self.fail_commit_at: int | None = None
        self.commits: list[int] = []
        self._rx: deque[CanFrame] = deque()

    def _reply_sf(self, pdu: bytes) -> None:
        assert 1 <= len(pdu) <= 7
        frame = pad_frame(bytes((len(pdu),)) + pdu)
        self._rx.append(CanFrame(arbitration_id=DEFAULT_RX_ID, data=frame))

    def _nrc(self, cmd: int, err: int) -> None:
        self._reply_sf(bytes((EEP_RESP_NRC, cmd, err)))

    def send(self, frame: CanFrame) -> None:
        if frame.arbitration_id != DEFAULT_TX_ID or len(frame.data) != 8:
            return
        pci = frame.data[0]
        if (pci & 0xF0) != 0 or pci == 0 or pci > 7:
            self._nrc(0x00, 0x02)
            return
        d = frame.data[1 : 1 + pci]
        cmd = d[0]

        if cmd == EEP_CMD_PING:
            flags = 0x02 | (0x01 if self.write_armed else 0x00)
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, ord("E"), ord("E"), ord("P"), 0x10, flags)))
            return
        if cmd == EEP_CMD_READ_SR:
            sr = (self.bp & 3) << 2
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, sr, 0x00, 0x15, 0x84)))
            return
        if cmd == EEP_CMD_READ_CHUNK:
            if self.drop_next_read > 0:
                self.drop_next_read -= 1
                return
            if len(d) < 4:
                self._nrc(cmd, 0x02)
                return
            length = d[1]
            addr = (d[2] << 8) | d[3]
            if not (1 <= length <= EEP_READ_CHUNK_MAX) or addr + length > EEP_TOTAL_SIZE:
                self._nrc(cmd, 0x02)
                return
            chunk = bytes(self.eeprom[addr : addr + length])
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, length)) + chunk)
            return
        if cmd == EEP_CMD_CRC16_RANGE:
            if len(d) < 5:
                self._nrc(cmd, 0x02)
                return
            addr = (d[1] << 8) | d[2]
            length = (d[3] << 8) | d[4]
            if length == 0 or addr + length > EEP_TOTAL_SIZE:
                self._nrc(cmd, 0x02)
                return
            crc = crc16_ccitt_reflected(self.eeprom[addr : addr + length])
            if self.corrupt_next_crc:
                self.corrupt_next_crc = False
                crc ^= 0xFFFF
            self._reply_sf(struct.pack(">BBH", cmd | EEP_RESP_OFFSET, 0, crc))
            return
        if cmd == EEP_CMD_ARM_WRITE:
            if len(d) < 2:
                self.write_armed = False
                self._nrc(cmd, 0x04)
                return
            if d[1] == 0:
                self.write_armed = False
                self.staged = [False] * EEP_PAGE_SIZE
                self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, 0)))
                return
            if d[1] == 1 and len(d) == 7 and d[2:7] == b"WREN\x5A":
                self.write_armed = True
                self.staged = [False] * EEP_PAGE_SIZE
                self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, 1)))
                return
            self.write_armed = False
            self._nrc(cmd, 0x04)
            return
        if cmd == EEP_CMD_STAGE_PAGE:
            if self.drop_next_stage > 0:
                self.drop_next_stage -= 1
                return
            if not self.write_armed:
                self._nrc(cmd, 0x03)
                return
            if len(d) < 4:
                self._nrc(cmd, 0x02)
                return
            off, length = d[1], d[2]
            if not (1 <= length <= 4) or len(d) < 3 + length or off + length > EEP_PAGE_SIZE:
                self._nrc(cmd, 0x02)
                return
            for i in range(length):
                self.page_buf[off + i] = d[3 + i]
                self.staged[off + i] = True
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, off, length)))
            return
        if cmd == EEP_CMD_COMMIT_PAGE:
            if not self.write_armed:
                self._nrc(cmd, 0x03)
                return
            if len(d) < 6:
                self._nrc(cmd, 0x02)
                return
            length = d[1]
            addr = (d[2] << 8) | d[3]
            want_crc = (d[4] << 8) | d[5]
            if (
                not (1 <= length <= EEP_PAGE_SIZE)
                or (addr & 0x1F) + length > EEP_PAGE_SIZE
                or addr + length > EEP_TOTAL_SIZE
            ):
                self._nrc(cmd, 0x02)
                return
            if not all(self.staged[:length]):
                self._nrc(cmd, 0x05)
                return
            if compute_commit_crc16(addr, self.page_buf[:length]) != want_crc:
                self._nrc(cmd, 0x06)
                return
            if self.fail_commit_at == addr:
                self._nrc(cmd, 0x0C)
                return
            self.eeprom[addr : addr + length] = self.page_buf[:length]
            self.staged = [False] * EEP_PAGE_SIZE
            self.commits.append(addr)
            echo_hi = d[2] ^ 0x01 if self.corrupt_next_commit_addr else d[2]
            self.corrupt_next_commit_addr = False
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, echo_hi, d[3], length, 0)))
            return
        if cmd == EEP_CMD_REBOOT:
            if len(d) < 3 or d[1:3] != b"\x5A\xA5":
                self._nrc(cmd, 0x04)
                return
            self.write_armed = False
            self.rebooted = True
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0)))
            return
        self._nrc(cmd, 0x01)

    def recv(self, timeout_s: float) -> CanFrame | None:
        if self._rx:
            return self._rx.popleft()
        return None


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
    assert (info.ver_major, info.ver_minor) == (1, 0)
    assert info.sci2_ready is True
    assert info.write_armed is False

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


class _HandoffCanBus:
    """Bridges HitachiEcuSimulator (low-ROM 10 FA) into _FakeEepKernelBus upon 31 82 01 launch."""

    def __init__(self, ecu: HitachiEcuSimulator) -> None:
        self.ecu = ecu
        self.kernel_bus: _FakeEepKernelBus | None = None

    def send(self, frame: CanFrame) -> None:
        if self.kernel_bus is not None:
            self.kernel_bus.send(frame)
            return
        self.ecu.send(frame)
        # Low-ROM jumps via trapa #62 in post-TX of 31 82 01 -> 71 82 02.
        if (
            frame.arbitration_id == DEFAULT_TX_ID
            and frame.data[:4] == b"\x03\x31\x82\x01"
            and self.ecu.launched_ram_kernel_entry is not None
            and self.kernel_bus is None
        ):
            self.kernel_bus = _FakeEepKernelBus(bytes(self.ecu.eeprom))

    def recv(self, timeout_s: float) -> CanFrame | None:
        if self.ecu._rx_queue:
            return self.ecu.recv(timeout_s)
        if self.kernel_bus is not None:
            reply = self.kernel_bus.recv(timeout_s)
            if self.kernel_bus.rebooted and not self.kernel_bus._rx:
                self.ecu.eeprom[:] = self.kernel_bus.eeprom
                self.ecu.power_on_reset()
                self.ecu.launched_ram_kernel_entry = None
                self.kernel_bus = None
            return reply
        return self.ecu.recv(timeout_s)


def test_end_to_end_10fa_upload_eeprom_clone_and_reboot_same_pdu_transport() -> None:
    """Same PduTransport handles both 10 FA upload and ISO-TP SF RAM-kernel commands."""
    stock_rom = build_synthetic_rom(rom_size=0x180000, part_tag=b"11ME3B00000")
    orig_eep = bytes((i * 29 + 3) & 0xFF for i in range(EEP_TOTAL_SIZE))
    clone_eep = bytearray(orig_eep)
    clone_eep[0x01E0:0x0200] = b"\xDE\xAD\xBE\xEF" * 8
    clone_eep[0x0300:0x0320] = b"JN1BV36A08M123456" + bytes(15)

    ecu = HitachiEcuSimulator(stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000")
    bridge = _HandoffCanBus(ecu)
    # Single unified PduTransport (identical interface to CandleLightIsoTpTransport and IsoTpTransport).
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

    # 2. Same PduTransport drives EepKernelClient directly (works identically on hw candleLight ISO-TP).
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

    monkeypatch.setattr("tools.hitachi_flasher.eep_kernel_client.open_python_can_transport", _must_not_open)

    kernel_file = tmp_path / "k.bin"
    kernel_file.write_bytes(b"unused")
    inp_file = tmp_path / "in.bin"
    inp_file.write_bytes(bytes(EEP_TOTAL_SIZE))
    bkp_file = tmp_path / "bkp.bin"

    # Missing --allow-write
    assert cli_main(["--kernel", str(kernel_file), "write", str(inp_file), "--backup", str(bkp_file)]) == 2
    assert "--allow-write" in capsys.readouterr().err

    # Wrong input size
    short_in = tmp_path / "short.bin"
    short_in.write_bytes(bytes(128))
    assert (
        cli_main(
            ["--kernel", str(kernel_file), "write", str(short_in), "--backup", str(bkp_file), "--allow-write"]
        )
        == 2
    )
    assert "4096" in capsys.readouterr().err

    # Existing backup destination
    bkp_file.write_bytes(bytes(EEP_TOTAL_SIZE))
    assert (
        cli_main(
            ["--kernel", str(kernel_file), "write", str(inp_file), "--backup", str(bkp_file), "--allow-write"]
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
    new_eep[0x0040:0x0060] = b"\xAB" * 32

    # 1. Low battery voltage (< 11.0 V) blocks EEPROM write before launching RAM-kernel.
    low_ecu = HitachiEcuSimulator(stock_rom, eeprom_bytes=orig_eep, part_number=b"11ME3B00000", battery_voltage_v=10.4)
    low_bridge = _HandoffCanBus(low_ecu)
    low_tr = IsoTpTransport(low_bridge, clock=lambda: 0.0, sleep=lambda _s: None)
    low_flasher = HitachiCanFlasher(
        low_tr,
        config=HitachiFlasherConfig(verify_poll_interval_s=0.0, post_reset_delay_s=0.0, min_battery_voltage_v=11.0),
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

    # 3. ECU initially stuck in low-ROM bootloader writes EEPROM and succeeds without false in_bootloader error.
    ecu.flash[0x8200:] = b"\xFF" * (len(ecu.flash) - 0x8200)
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
