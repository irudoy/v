"""Silicon-faithful stateful SH7058/SH7059 ECU simulator and fault-injection CAN bus.

Operates on real ISO 15765-2 CAN frames (``0x7E0`` / ``0x7E8``) and models:
- CAN Application mode (``10 C0``, ``10 FB``, ``10 85``, ``10 FA``, ``21 xx``,
  ``23`` with 63-byte max, flash/EEPROM/RAM windows, ``27 81``/``27 FA``
  precondition checks and ``trapa #62`` handoff).
- Low-ROM CAN Bootloader mode (``FC = 30 01 00`` ``BS=1``, ``27 81/82`` and
  ``27 FA/FB`` with ``0x00002082`` and ``0xFFFF`` open-slot rule,
  ``31 81 81/82 F0 5A`` multi-poll erase, ``34 81/82`` monotonic ``+0x80`` +
  idempotent ``addr == prev_addr`` + CRC-16 ``0xF0B8`` + 2-round Feistel
  decryption, ``34 83`` 48-byte slot write, ``34 80`` 14 KiB RAM window,
  ``31 82`` dual-``SUM16`` / RIPEMD-160, and ``10 81`` WDT reset).
- Exact power-on reset gate (``0x0000261C``): checks ``NHU\\xF9`` at
  ``ROM_END - 0x7C``; if flash is erased/incomplete, ECU boots straight into
  low-ROM bootloader (``in_bootloader=True``) where ``0x23`` returns NRC ``0x11``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import struct
from typing import Any

from tools.hitachi_flasher.crypto import (
    CAL_END,
    CAL_START,
    FEISTEL_KEY_OFFSET,
    LOW_ROM_END,
    RAM_KERNEL_BASE,
    RAM_KERNEL_END,
    RAM_KERNEL_MAX_SIZE,
    SEC27_A_OFFSET,
    SEC27_FA_SLOT_OFFSET,
    TAIL_MAGIC,
    TAIL_MAGIC_FROM_END,
    TRANSFER_BLOCK_SIZE,
    crc16_ccitt_reflected,
    derive_key_27,
    extract_ners_slot_c,
    feistel_decrypt,
    has_valid_tail_magic,
    verify_crc16_f0b8,
    verify_dual_sum16,
    verify_ram_kernel_image,
)
from tools.hitachi_flasher.eep_kernel_client import (
    EEP_CMD_ARM_WRITE,
    EEP_CMD_COMMIT_PAGE,
    EEP_CMD_CRC16_MEM,
    EEP_CMD_CRC16_RANGE,
    EEP_CMD_PING,
    EEP_CMD_READ_CHUNK,
    EEP_CMD_READ_MEM,
    EEP_CMD_READ_SR,
    EEP_CMD_REBOOT,
    EEP_CMD_STAGE_PAGE,
    EEP_FLAG_MEM_READ_MF,
    EEP_MEM_MAX_END,
    EEP_MEM_READ_MAX,
    EEP_PAGE_SIZE,
    EEP_READ_CHUNK_MAX,
    EEP_RESP_NRC,
    EEP_RESP_OFFSET,
    EEP_TOTAL_SIZE,
    compute_commit_crc16,
)
from tools.hitachi_flasher.eep_kernel_payload import EEP_KERNEL_10FA_BYTES
from tools.hitachi_flasher.isotp import (
    CanFrame,
    DEFAULT_RX_ID,
    DEFAULT_TX_ID,
    FS_CTS,
    FS_OVERFLOW,
    FS_WAIT,
    NRC_RESPONSE_PENDING,
    PCI_CF,
    PCI_FC,
    PCI_FF,
    PCI_SF,
    TransportDisconnectedError,
    encode_fc,
    pad_frame,
)


def build_synthetic_rom(
    *,
    rom_size: int = 0x100000,
    key32: int = 0xCA908466,
    a_6f2e: int = 0xFFFF,
    c_fa: int = 0xFFFF,
    c_ners: int = 0xFFFF,
    part_tag: bytes = b"1JK08A00000",
    seed_pattern: int = 0xA5,
) -> bytes:
    """Build a valid synthetic SH7058/SH7059 ROM image passing tail magic and dual-SUM16."""
    rom = bytearray(b"\xFF" * rom_size)
    # Valid 0x8000 / 0x8080 boot flags so power-on reset boots into application.
    rom[0x8000] = 0xF0
    rom[0x8080] = 0xF0
    # Low-ROM key32 and security slots.
    struct.pack_into(">I", rom, FEISTEL_KEY_OFFSET, key32 & 0xFFFFFFFF)
    struct.pack_into(">H", rom, SEC27_FA_SLOT_OFFSET, c_fa & 0xFFFF)
    struct.pack_into(">H", rom, 0x6280, c_ners & 0xFFFF)
    struct.pack_into(">H", rom, 0x6300, 0xFFFF)
    struct.pack_into(">H", rom, 0x6380, 0xFFFF)
    # 21 F1 record header at 0x6F18..0x6F2F (24 bytes, `a` at 0x6F2E).
    f1_rec = bytearray(bytes.fromhex("010203040544414243444e4f4445780000010110115cffff"))
    struct.pack_into(">H", f1_rec, 22, a_6f2e & 0xFFFF)
    rom[0x6F18 : 0x6F18 + 24] = f1_rec
    # Deterministic non-FF calibration and code patterns.
    for off in range(0x8204, 0x9000, 4):
        struct.pack_into(">I", rom, off, ((off * 2654435761) ^ (seed_pattern << 24)) & 0xFFFFFFFF)
    for off in range(0x20004, 0x22000, 4):
        struct.pack_into(">I", rom, off, ((off * 2246822519) ^ (seed_pattern << 16)) & 0xFFFFFFFF)
    # Embed part tag for visibility.
    rom[0x8300 : 0x8300 + len(part_tag)] = part_tag
    # Tail magic NHU\xF9 at ROM_END - 0x7C.
    tail_off = rom_size - TAIL_MAGIC_FROM_END
    rom[tail_off : tail_off + 4] = TAIL_MAGIC
    # Compute and store exact dual-SUM16 (0x8200 and 0x20000).
    recalc_dual_sum16(rom)
    return bytes(rom)


def recalc_dual_sum16(rom: bytearray) -> None:
    """Recalculate and write both low-ROM ``31 82`` ``SUM16`` fields in-place."""
    rep = verify_dual_sum16(rom)
    struct.pack_into(">H", rom, CAL_START, rep.cal_calculated)
    struct.pack_into(">H", rom, CAL_END, rep.code_calculated)


@dataclass
class FaultScript:
    """Programmable fault-injection rules for ``HitachiEcuSimulator``."""

    reject_27_preconditions: bool = False
    reject_10_fa: bool = False
    drop_read_addresses: dict[int, int] = field(default_factory=dict)  # addr -> remaining drops
    eeprom_nrc23_polls: int = 0  # return 7F 23 23 (routineNotComplete) N times per EEPROM chunk
    erase_polls_needed: int = 2
    drop_erase_poll_numbers: set[int] = field(default_factory=set)
    power_loss_on_erase_poll: int | None = None
    crc_error_74_0a_addresses: dict[int, int] = field(default_factory=dict)  # addr -> remaining 74 0A
    drop_74_02_after_write_addresses: dict[int, int] = field(default_factory=dict)  # addr -> drops AFTER programming
    write_error_74_04_address: int | None = None
    power_loss_at_write_address: int | None = None
    bus_disconnect_at_write_address: int | None = None
    corrupt_flash_byte_on_verify: tuple[int, int] | None = None  # (addr, xor_mask) injected right before 31 82
    drop_verify_poll_numbers: set[int] = field(default_factory=set)
    crc_error_34_83_count: int = 0
    wdt_reset_silence_requests: int = 0  # drop N requests immediately after a low-ROM WDT reset
    nrc78_once_on_sids: set[int] = field(default_factory=set)
    fc_wait_frames_once: int = 0
    fc_overflow_next_mf: bool = False


class HitachiEcuSimulator:
    """Stateful CAN-frame-level simulator of Hitachi SH7058/SH7059 ECU + ``RawCanBus``."""

    def __init__(
        self,
        rom_bytes: bytes | bytearray,
        *,
        eeprom_bytes: bytes | bytearray | None = None,
        part_number: bytes = b"11ME3B00000",
        cal_id_record: bytes | None = None,
        seed_fixed: bytes = b"\x58\xF6\x05\x8C",
        battery_voltage_v: float = 12.64,
        engine_rpm: float = 0.0,
        passive_can_rpm: float | None = None,
        broadcast_can_rpm: bool = False,
        faults: FaultScript | None = None,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
    ) -> None:
        self.flash = bytearray(rom_bytes)
        self.rom_size = len(self.flash)
        self.eeprom_virtual_base = 0xFFF50000 if self.rom_size >= 0x180000 else 0xFFFE0000
        self._eeprom_pending_polls: dict[int, int] = {}
        self.eeprom = bytearray(eeprom_bytes if eeprom_bytes is not None else (b"\xAA" * 0x1000))
        if len(self.eeprom) != 0x1000:
            raise ValueError("simulated EEPROM must be 4096 bytes")
        self.ram_kernel = bytearray(b"\x00" * RAM_KERNEL_MAX_SIZE)
        self.part_number = bytes(part_number)
        self.cal_id_record = (
            bytes(cal_id_record)
            if cal_id_record is not None
            else bytes.fromhex("31323334350141060439465a335635444431000000000080")
        )
        self.seed_fixed = bytes(seed_fixed)
        self.battery_voltage_v = float(battery_voltage_v)
        self.engine_rpm = float(engine_rpm)
        self.passive_can_rpm: float | None = None if passive_can_rpm is None else float(passive_can_rpm)
        self.broadcast_can_rpm: bool = bool(broadcast_can_rpm)
        self.faults = faults if faults is not None else FaultScript()
        self.tx_id = int(tx_id)
        self.rx_id = int(rx_id)

        # Bus / ISO-TP state
        self._rx_queue: deque[CanFrame] = deque()
        self._bus_connected: bool = True
        self._iso_rx_expected: int = 0
        self._iso_rx_buf: bytearray = bytearray()
        self._iso_rx_next_sn: int = 1
        self._iso_tx_pending_cfs: deque[bytes] = deque()
        self._fc_wait_remaining: int = 0

        # ECU runtime / bootloader state
        self.in_bootloader: bool = False
        self.session: int = 0x81
        self.sec_unlocked_ners: bool = False
        self.sec_unlocked_fa: bool = False
        self.pending_seed_sub: int | None = None
        self.erase_mode: int | None = None  # 0x81 or 0x82
        self.erase_polls_left: int = 0
        self.erase_poll_count: int = 0
        self.erase_complete_mask: int = 0  # bit 0x10 for 34 81, bit 0x08 for 34 82
        self.last_write_addr: int | None = None
        self.sum16_verified: bool = False
        self.sum16_status: int = 0x00
        self.verify_poll_count: int = 0
        self.ram_kernel_status: int = 0x00
        self.launched_ram_kernel_entry: int | None = None
        self.history_writes: list[bytes] = []
        self.reset_count: int = 0
        self.blocks_programmed_count: int = 0
        self._wdt_silence_remaining: int = 0
        self._active_kernel: EepKernelSimulator | None = None

        # Run initial power-on reset check (0x0000261C)
        self.power_on_reset()

    # ------------------------------------------------------------------
    # Power-on reset / power-loss / reconnect controls
    # ------------------------------------------------------------------

    def power_on_reset(self) -> None:
        """Model ``boot_power_on_reset_entry`` (``0x0000261C`` / ``0x00002614``)."""
        self.reset_count += 1
        self._rx_queue.clear()
        self._iso_rx_expected = 0
        self._iso_rx_buf.clear()
        self._iso_tx_pending_cfs.clear()
        self.session = 0x81
        self.sec_unlocked_ners = False
        self.sec_unlocked_fa = False
        self.pending_seed_sub = None
        self.erase_mode = None
        self.erase_polls_left = 0
        self.erase_poll_count = 0
        self.erase_complete_mask = 0
        self.last_write_addr = None
        self.sum16_verified = False
        self.sum16_status = 0x00
        self.verify_poll_count = 0
        self.ram_kernel_status = 0x00
        self._wdt_silence_remaining = 0
        self._active_kernel = None

        r6 = self.flash[0x8000] & (self.flash[0x8080] | 0xF0)
        boot_header_ok = (r6 != 0xFF) and (r6 >= 0xF0)
        tail_magic_ok = has_valid_tail_magic(self.flash)
        tail_flag_erased = (self.flash[self.rom_size - 0x80] & 1) != 0
        if boot_header_ok and (tail_magic_ok or not tail_flag_erased):
            self.in_bootloader = False
        else:
            self.in_bootloader = True

    def disconnect_bus(self) -> None:
        self._bus_connected = False

    def reconnect_bus(self, *, power_cycle: bool = False) -> None:
        self._bus_connected = True
        if power_cycle:
            self.power_on_reset()

    def inject_stock_rpm_frame(self, rpm: float) -> None:
        """Enqueue one buffered passive stock Nissan CAN ``0x180`` RPM frame (``rpm * 8``)."""
        raw = max(0, min(0xFFFE, int(round(float(rpm) * 8.0))))
        payload = struct.pack(">H", raw) + b"\x00\x00\x00\x00\x00\x00"
        self._rx_queue.append(CanFrame(arbitration_id=0x180, data=payload))

    def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
        """Emit a fresh live passive CAN ``0x180`` frame based on current ECU state (survives flush)."""
        del timeout_s
        if not self._bus_connected:
            raise TransportDisconnectedError("simulated CAN bus is disconnected")
        if can_id != 0x180 or self.in_bootloader:
            return None
        live_rpm: float | None = self.passive_can_rpm
        if live_rpm is None and self.broadcast_can_rpm:
            live_rpm = self.engine_rpm
        if live_rpm is None:
            return None
        raw = max(0, min(0xFFFE, int(round(float(live_rpm) * 8.0))))
        return struct.pack(">H", raw) + b"\x00\x00\x00\x00\x00\x00"

    # ------------------------------------------------------------------
    # RawCanBus implementation (ISO-TP peer)
    # ------------------------------------------------------------------

    def send(self, frame: CanFrame) -> None:
        if not self._bus_connected:
            raise TransportDisconnectedError("simulated CAN bus is disconnected")
        if self._active_kernel is not None:
            self._active_kernel.send(frame)
            return
        if frame.arbitration_id != self.tx_id:
            return
        data = frame.data
        if not data:
            return
        pci = (data[0] >> 4) & 0x0F

        if pci == PCI_FC:
            # Tester sent Flow Control for ECU's multi-frame TX -> flush pending CFs.
            fs = data[0] & 0x0F
            if fs == FS_CTS:
                bs = data[1]
                sent = 0
                while self._iso_tx_pending_cfs:
                    cf = self._iso_tx_pending_cfs.popleft()
                    self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=pad_frame(cf)))
                    sent += 1
                    if bs > 0 and sent >= bs:
                        break
            return

        if pci == PCI_SF:
            n = data[0] & 0x0F
            pdu = data[1 : 1 + n]
            self._handle_pdu(pdu)
            return

        if pci == PCI_FF:
            total = ((data[0] & 0x0F) << 8) | data[1]
            self._iso_rx_expected = total
            self._iso_rx_buf = bytearray(data[2:])
            self._iso_rx_next_sn = 1
            if self.faults.fc_overflow_next_mf:
                self.faults.fc_overflow_next_mf = False
                self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_OVERFLOW)))
                self._iso_rx_expected = 0
                self._iso_rx_buf.clear()
                return
            if self.faults.fc_wait_frames_once > 0:
                for _ in range(self.faults.fc_wait_frames_once):
                    self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_WAIT)))
                self.faults.fc_wait_frames_once = 0
            # Low-ROM uses BS=1 (30 01 00), CAN App uses BS=0 (30 00 00).
            bs = 1 if self.in_bootloader else 0
            self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_CTS, block_size=bs, st_min=0)))
            return

        if pci == PCI_CF:
            if self._iso_rx_expected <= 0:
                return
            sn = data[0] & 0x0F
            if sn != self._iso_rx_next_sn:
                self._iso_rx_expected = 0
                self._iso_rx_buf.clear()
                return
            self._iso_rx_next_sn = (sn + 1) & 0x0F
            rem = self._iso_rx_expected - len(self._iso_rx_buf)
            self._iso_rx_buf.extend(data[1 : 1 + rem])
            if len(self._iso_rx_buf) >= self._iso_rx_expected:
                pdu = bytes(self._iso_rx_buf[: self._iso_rx_expected])
                self._iso_rx_expected = 0
                self._iso_rx_buf.clear()
                self._handle_pdu(pdu)
            elif self.in_bootloader:
                # Low-ROM BS=1 -> emit another FC 30 01 00 after every CF.
                self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_CTS, block_size=1, st_min=0)))

    def recv(self, timeout_s: float) -> CanFrame | None:
        if not self._bus_connected:
            raise TransportDisconnectedError("simulated CAN bus is disconnected")
        if self._rx_queue:
            return self._rx_queue.popleft()
        if self._active_kernel is not None:
            reply = self._active_kernel.recv(timeout_s)
            if self._active_kernel.rebooted and not self._active_kernel._rx:
                self.power_on_reset()
                self.launched_ram_kernel_entry = None
            return reply
        return None

    def _enqueue_response(self, pdu: bytes) -> None:
        n = len(pdu)
        if n <= 7:
            self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=pad_frame(bytes((n,)) + pdu)))
            return
        ff = bytes(((PCI_FF << 4) | ((n >> 8) & 0x0F), n & 0xFF)) + pdu[:6]
        self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=pad_frame(ff)))
        self._iso_tx_pending_cfs.clear()
        off = 6
        sn = 1
        while off < n:
            chunk = pdu[off : off + 7]
            self._iso_tx_pending_cfs.append(bytes(((PCI_CF << 4) | (sn & 0x0F),)) + chunk)
            off += len(chunk)
            sn = (sn + 1) & 0x0F

    def _nrc(self, sid: int, nrc: int) -> None:
        self._enqueue_response(bytes((0x7F, sid & 0xFF, nrc & 0xFF)))

    # ------------------------------------------------------------------
    # Diagnostic PDU dispatch (CAN App vs Low-ROM Bootloader)
    # ------------------------------------------------------------------

    def _handle_pdu(self, pdu: bytes) -> None:
        if not pdu:
            return
        if self._wdt_silence_remaining > 0:
            self._wdt_silence_remaining -= 1
            return
        sid = pdu[0]
        if sid in self.faults.nrc78_once_on_sids:
            self.faults.nrc78_once_on_sids.remove(sid)
            self._nrc(sid, NRC_RESPONSE_PENDING)

        if self.in_bootloader:
            self._handle_bootloader_pdu(pdu)
        else:
            self._handle_app_pdu(pdu)

    def _handle_app_pdu(self, pdu: bytes) -> None:
        sid = pdu[0]
        if sid == 0x10 and len(pdu) == 2:
            sub = pdu[1]
            if sub == 0xFA and self.faults.reject_10_fa:
                self._nrc(sid, 0x12)
                return
            if sub in (0x81, 0x85, 0xC0, 0xFA, 0xFB):
                self.session = sub
                self._enqueue_response(bytes((0x50, sub)))
            else:
                self._nrc(sid, 0x12)
            return

        if sid == 0x3E:
            self._enqueue_response(b"\x7E")
            return

        if sid == 0x21 and len(pdu) == 2:
            lid = pdu[1]
            if lid == 0x10:
                self._enqueue_response(b"\x61\x10" + self.part_number)
            elif lid == 0x81:
                self._enqueue_response(b"\x61\x81" + (b"\x00" * 19))
            elif lid in (0xFE, 0xF0):
                self._enqueue_response(bytes((0x61, lid)) + self.cal_id_record)
            elif lid == 0x83:
                rec = self.part_number[1:6].ljust(24, b"\x00")
                self._enqueue_response(b"\x61\x83" + rec)
            elif lid in (0xF1, 0xFF):
                self._enqueue_response(bytes((0x61, lid)) + bytes(self.flash[0x6F18 : 0x6F18 + 24]))
            else:
                self._nrc(sid, 0x12)
            return

        if sid == 0x22 and len(pdu) == 3:
            did = (pdu[1] << 8) | pdu[2]
            if did == 0x1103:
                if self.session != 0xC0:
                    self._nrc(sid, 0x80)
                    return
                raw_v = max(0, min(255, int(round(self.battery_voltage_v / 0.08))))
                self._enqueue_response(bytes((0x62, 0x11, 0x03, raw_v)))
                return
            if did == 0x1201:
                if self.session != 0xC0:
                    self._nrc(sid, 0x80)
                    return
                raw_rpm = max(0, min(0xFFFF, int(round(self.engine_rpm / 12.5))))
                self._enqueue_response(struct.pack(">BBBH", 0x62, 0x12, 0x01, raw_rpm))
                return
            self._nrc(sid, 0x31)
            return

        if sid == 0x23 and len(pdu) == 7:
            if self.session != 0xFB:
                self._nrc(sid, 0x22)
                return
            addr = struct.unpack_from(">I", pdu, 1)[0]
            length = struct.unpack_from(">H", pdu, 5)[0]
            if not (1 <= length <= 0x3F):
                self._nrc(sid, 0x12)
                return
            # Fault injection: drop read response
            rem_drops = self.faults.drop_read_addresses.get(addr, 0)
            if rem_drops > 0:
                self.faults.drop_read_addresses[addr] = rem_drops - 1
                return
            if addr + length <= self.rom_size:
                self._enqueue_response(b"\x63" + bytes(self.flash[addr : addr + length]))
            elif self.eeprom_virtual_base <= addr and addr + length <= self.eeprom_virtual_base + len(self.eeprom):
                if self.faults.eeprom_nrc23_polls > 0:
                    rem_polls = self._eeprom_pending_polls.get(addr)
                    if rem_polls is None:
                        rem_polls = self.faults.eeprom_nrc23_polls
                    if rem_polls > 0:
                        self._eeprom_pending_polls[addr] = rem_polls - 1
                        self._nrc(sid, 0x23)
                        return
                    self._eeprom_pending_polls.pop(addr, None)
                off = addr - self.eeprom_virtual_base
                self._enqueue_response(b"\x63" + bytes(self.eeprom[off : off + length]))
            elif 0xFFFE8000 <= addr and addr + length <= 0x100000000 and self.rom_size >= 0x180000:
                self._enqueue_response(b"\x63" + (b"\x00" * length))
            elif 0xFFFF0000 <= addr and addr + length <= 0x100000000:
                self._enqueue_response(b"\x63" + (b"\x00" * length))
            else:
                self._nrc(sid, 0x22)
            return

        if sid == 0x27 and len(pdu) == 2:
            sub = pdu[1]
            if (sub == 0x81 and self.session == 0x85) or (sub == 0xFA and self.session == 0xFA):
                if self.faults.reject_27_preconditions:
                    self._nrc(sid, 0x22)
                    return
                # Handoff via trapa #62 to low-ROM bootloader!
                self.in_bootloader = True
                self.pending_seed_sub = sub
                self._enqueue_response(bytes((0x67, sub)) + self.seed_fixed)
                return
            self._nrc(sid, 0x12)
            return

        self._nrc(sid, 0x11)

    def _handle_bootloader_pdu(self, pdu: bytes) -> None:
        sid = pdu[0]
        if sid == 0x10 and len(pdu) == 2:
            sub = pdu[1]
            if sub in (0x81, 0x85, 0xC0, 0xFA, 0xFB):
                # Exact silicon rule (7mfk:00004038 / 0x4198 / 0x417e / 0x41c0):
                # switching OUT of active 10 85 (0x04) or 10 FA (0x40) to any OTHER
                # session (including 10 81, 10 C0, 10 FB, 10 85 <-> 10 FA) triggers
                # WDT reset (0x047A) immediately after sending 50 <sub>.
                triggers_wdt = self.session in (0x85, 0xFA) and sub != self.session
                self._enqueue_response(bytes((0x50, sub)))
                if triggers_wdt:
                    saved = list(self._rx_queue)
                    self.power_on_reset()
                    self._rx_queue.extend(saved)
                    self._wdt_silence_remaining = max(0, int(self.faults.wdt_reset_silence_requests))
                else:
                    self.session = sub
                return
            self._nrc(sid, 0x12)
            return

        if sid == 0x3E:
            self._enqueue_response(b"\x7E")
            return

        if sid == 0x21 and len(pdu) == 2:
            lid = pdu[1]
            if lid in (0xF1, 0xFF):
                self._enqueue_response(bytes((0x61, lid)) + bytes(self.flash[0x6F18 : 0x6F18 + 24]))
            else:
                self._nrc(sid, 0x12)
            return

        if sid == 0x27:
            if len(pdu) == 2 and pdu[1] in (0x81, 0xFA):
                req_session = 0x85 if pdu[1] == 0x81 else 0xFA
                if self.session != req_session:
                    self._nrc(sid, 0x12)
                    return
                self.pending_seed_sub = pdu[1]
                self._enqueue_response(bytes((0x67, pdu[1])) + self.seed_fixed)
                return
            if len(pdu) == 6 and pdu[1] in (0x82, 0xFB):
                sub = pdu[1]
                req_session = 0x85 if sub == 0x82 else 0xFA
                if self.session != req_session:
                    self._nrc(sid, 0x12)
                    return
                expected_seed_sub = 0x81 if sub == 0x82 else 0xFA
                if self.pending_seed_sub != expected_seed_sub:
                    self._nrc(sid, 0x24)
                    return
                a_val = struct.unpack_from(">H", self.flash, SEC27_A_OFFSET)[0]
                c_val = (
                    extract_ners_slot_c(self.flash)
                    if sub == 0x82
                    else struct.unpack_from(">H", self.flash, SEC27_FA_SLOT_OFFSET)[0]
                )
                if c_val != 0xFFFF:
                    expected_key = derive_key_27(self.seed_fixed, a=a_val, c=c_val)
                    if pdu[2:6] != expected_key:
                        self._nrc(sid, 0x35)
                        return
                if sub == 0x82:
                    self.sec_unlocked_ners = True
                else:
                    self.sec_unlocked_fa = True
                self._enqueue_response(bytes((0x67, sub)))
                return
            self._nrc(sid, 0x12)
            return

        if sid == 0x31 and len(pdu) >= 3:
            # 10 FA RAM-kernel verification/launch
            if self.session == 0xFA and pdu[1] == 0x82:
                if pdu[2] == 0x00:
                    ok, entry = verify_ram_kernel_image(self.ram_kernel)
                    self.ram_kernel_status = 0x02 if ok else 0x08
                    self.launched_ram_kernel_entry = entry if ok else None
                    self._enqueue_response(b"\x71\x82\x01")
                    return
                if pdu[2] == 0x01:
                    self._enqueue_response(bytes((0x71, 0x82, self.ram_kernel_status or 0x08)))
                    if (
                        self.ram_kernel_status == 0x02
                        and self.launched_ram_kernel_entry is not None
                        and bytes(self.ram_kernel[: len(EEP_KERNEL_10FA_BYTES)]) == EEP_KERNEL_10FA_BYTES
                    ):
                        kbus = EepKernelSimulator(
                            self.eeprom,
                            flash=self.flash,
                            tx_id=self.tx_id,
                            rx_id=self.rx_id,
                        )
                        kbus.eeprom = self.eeprom
                        kbus.flash = self.flash
                        self._active_kernel = kbus
                    return

            # 10 85 NERS erase (31 81 81/82 F0 5A + poll 31 81 01)
            if pdu[1] == 0x81:
                if len(pdu) == 5 and pdu[2] in (0x81, 0x82) and pdu[3:5] == b"\xF0\x5A":
                    if not self.sec_unlocked_ners:
                        self._nrc(sid, 0x33)
                        return
                    self.erase_mode = pdu[2]
                    self.erase_polls_left = max(0, int(self.faults.erase_polls_needed))
                    self.erase_poll_count = 0
                    self.last_write_addr = None
                    self.sum16_verified = False
                    # Actually erase flash region to 0xFF (leaving low-ROM 0x0000..0x81FF intact!).
                    erase_end = CAL_END if self.erase_mode == 0x81 else self.rom_size
                    self.flash[LOW_ROM_END:erase_end] = b"\xFF" * (erase_end - LOW_ROM_END)
                    if self.erase_polls_left == 0:
                        self.erase_complete_mask = 0x10 if self.erase_mode == 0x81 else 0x08
                        self._enqueue_response(b"\x71\x81\x02")
                    else:
                        self._enqueue_response(b"\x71\x81\x01")
                    return
                if len(pdu) == 3 and pdu[2] == 0x01:
                    self.erase_poll_count += 1
                    if self.faults.power_loss_on_erase_poll == self.erase_poll_count:
                        self.faults.power_loss_on_erase_poll = None
                        self.power_on_reset()
                        self.disconnect_bus()
                        return
                    if self.erase_poll_count in self.faults.drop_erase_poll_numbers:
                        self.faults.drop_erase_poll_numbers.remove(self.erase_poll_count)
                        return
                    if self.erase_polls_left > 1:
                        self.erase_polls_left -= 1
                        self._enqueue_response(b"\x71\x81\x01")
                    else:
                        self.erase_polls_left = 0
                        self.erase_complete_mask = 0x10 if self.erase_mode == 0x81 else 0x08
                        self._enqueue_response(b"\x71\x81\x02")
                    return
                self._nrc(sid, 0x12)
                return

            # 10 85 NERS dual-SUM16 verification (31 82 00 / 31 82 01)
            if pdu[1] == 0x82:
                if pdu[2] == 0x00:
                    if self.faults.corrupt_flash_byte_on_verify is not None:
                        off, mask = self.faults.corrupt_flash_byte_on_verify
                        self.faults.corrupt_flash_byte_on_verify = None
                        self.flash[off] ^= mask
                    rep = verify_dual_sum16(self.flash)
                    self.sum16_status = rep.status_byte
                    self.verify_poll_count = 0
                    self._enqueue_response(b"\x71\x82\x01")
                    return
                if pdu[2] == 0x01:
                    self.verify_poll_count += 1
                    if self.verify_poll_count in self.faults.drop_verify_poll_numbers:
                        self.faults.drop_verify_poll_numbers.remove(self.verify_poll_count)
                        return
                    if self.sum16_status == 0x02:
                        self.sum16_verified = True
                    self._enqueue_response(bytes((0x71, 0x82, self.sum16_status or 0x08)))
                    return

            self._nrc(sid, 0x12)
            return

        if sid == 0x34 and len(pdu) >= 8:
            sub = pdu[1]
            # 10 FA RAM-kernel download (34 80)
            if self.session == 0xFA and sub == 0x80:
                if not self.sec_unlocked_fa:
                    self._nrc(sid, 0x33)
                    return
                if not verify_crc16_f0b8(pdu):
                    self._enqueue_response(b"\x74\x0A")
                    return
                addr = 0xFF000000 | (pdu[2] << 16) | (pdu[3] << 8) | pdu[4]
                dlen = pdu[5]
                if len(pdu) != 6 + dlen + 2 or addr < RAM_KERNEL_BASE or addr + dlen > RAM_KERNEL_END:
                    self._nrc(sid, 0x12)
                    return
                off = addr - RAM_KERNEL_BASE
                self.ram_kernel[off : off + dlen] = pdu[6 : 6 + dlen]
                self._enqueue_response(b"\x74\x02")
                return

            # 10 85 NERS flash write (34 81 / 34 82 / 34 83)
            if not self.sec_unlocked_ners:
                self._nrc(sid, 0x33)
                return
            if not verify_crc16_f0b8(pdu):
                self._enqueue_response(b"\x74\x0A")
                return
            addr = (pdu[2] << 16) | (pdu[3] << 8) | pdu[4]
            dlen = pdu[5]
            payload = pdu[6 : 6 + dlen]
            if len(pdu) != 6 + dlen + 2:
                self._nrc(sid, 0x12)
                return

            if sub == 0x83:
                if not self.sum16_verified or addr != 0 or dlen != 48:
                    self._nrc(sid, 0x22)
                    return
                if self.faults.crc_error_34_83_count > 0:
                    self.faults.crc_error_34_83_count -= 1
                    self._enqueue_response(b"\x74\x0A")
                    return
                self.history_writes.append(payload)
                self._enqueue_response(b"\x74\x02")
                return

            if sub in (0x81, 0x82):
                req_mask = 0x10 if sub == 0x81 else 0x08
                if not (self.erase_complete_mask & req_mask):
                    self._nrc(sid, 0x22)
                    return
                max_end = CAL_END if sub == 0x81 else self.rom_size
                if dlen != TRANSFER_BLOCK_SIZE or addr < LOW_ROM_END or addr + dlen > max_end:
                    self._nrc(sid, 0x12)
                    return

                # Fault injections
                if self.faults.bus_disconnect_at_write_address == addr:
                    self.faults.bus_disconnect_at_write_address = None
                    self.disconnect_bus()
                    return
                if self.faults.power_loss_at_write_address == addr:
                    self.faults.power_loss_at_write_address = None
                    self.power_on_reset()
                    self.disconnect_bus()
                    return
                rem_crc = self.faults.crc_error_74_0a_addresses.get(addr, 0)
                if rem_crc > 0:
                    self.faults.crc_error_74_0a_addresses[addr] = rem_crc - 1
                    self._enqueue_response(b"\x74\x0A")
                    return
                if self.faults.write_error_74_04_address == addr:
                    self.faults.write_error_74_04_address = None
                    self._enqueue_response(b"\x74\x04")
                    return

                # Exact low-ROM address sequencing rule (0x0000178A..0x000017DC):
                # - Idempotent re-send of exact previous address -> immediate 74 02 (no double write).
                if self.last_write_addr is not None and addr == self.last_write_addr:
                    rem_drop = self.faults.drop_74_02_after_write_addresses.get(addr, 0)
                    if rem_drop > 0:
                        self.faults.drop_74_02_after_write_addresses[addr] = rem_drop - 1
                        return
                    self._enqueue_response(b"\x74\x02")
                    return
                if self.last_write_addr is None:
                    if (addr & 0xFF) not in (0x00, 0x80):
                        self._nrc(sid, 0x12)
                        return
                elif addr - self.last_write_addr != TRANSFER_BLOCK_SIZE:
                    self._nrc(sid, 0x12)
                    return

                key32 = struct.unpack_from(">I", self.flash, FEISTEL_KEY_OFFSET)[0]
                plain = feistel_decrypt(payload, key32)
                self.flash[addr : addr + dlen] = plain
                self.last_write_addr = addr
                self.blocks_programmed_count += 1

                # Fault injection: drop 74 02 AFTER block has already been programmed into flash!
                rem_drop = self.faults.drop_74_02_after_write_addresses.get(addr, 0)
                if rem_drop > 0:
                    self.faults.drop_74_02_after_write_addresses[addr] = rem_drop - 1
                    return
                self._enqueue_response(b"\x74\x02")
                return

        # Note: SID 0x23 is NOT in low-ROM service table -> returns NRC 0x11!
        self._nrc(sid, 0x11)


class EepKernelSimulator:
    """In-memory mock of the running SH-2E ISO-TP SF/MF RAM-kernel on 0x7E0 <-> 0x7E8."""

    def __init__(
        self,
        initial: bytes | None = None,
        *,
        flash: bytearray | bytes | None = None,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
    ) -> None:
        self.eeprom = bytearray(
            initial if initial is not None else bytes((i * 19 + 7) & 0xFF for i in range(EEP_TOTAL_SIZE))
        )
        assert len(self.eeprom) == EEP_TOTAL_SIZE
        self.flash = (
            flash
            if isinstance(flash, bytearray)
            else (bytearray(flash) if flash is not None else bytearray())
        )
        self.tx_id = int(tx_id)
        self.rx_id = int(rx_id)
        self.write_armed = False
        self.staged = [False] * EEP_PAGE_SIZE
        self.page_buf = bytearray(EEP_PAGE_SIZE)
        self.rebooted = False
        self.bp = 0
        self.advertise_mem_read_mf = True
        self.drop_next_read = 0
        self.drop_next_mem_read = 0
        self.drop_next_stage = 0
        self.corrupt_next_crc = False
        self.corrupt_next_mem_crc = False
        self.corrupt_next_commit_addr = False
        self.fail_commit_at: int | None = None
        self.commits: list[int] = []
        self._rx: deque[CanFrame] = deque()
        self._mf_pending_cfs: deque[bytes] = deque()

    def _reply_sf(self, pdu: bytes) -> None:
        assert 1 <= len(pdu) <= 7
        frame = pad_frame(bytes((len(pdu),)) + pdu)
        self._rx.append(CanFrame(arbitration_id=self.rx_id, data=frame))

    def _reply_pdu(self, pdu: bytes) -> None:
        n = len(pdu)
        if n <= 7:
            self._reply_sf(pdu)
            return
        ff = bytes(((PCI_FF << 4) | ((n >> 8) & 0x0F), n & 0xFF)) + pdu[:6]
        self._rx.append(CanFrame(arbitration_id=self.rx_id, data=pad_frame(ff)))
        self._mf_pending_cfs.clear()
        off = 6
        sn = 1
        while off < n:
            chunk = pdu[off : off + 7]
            self._mf_pending_cfs.append(bytes(((PCI_CF << 4) | (sn & 0x0F),)) + chunk)
            off += len(chunk)
            sn = (sn + 1) & 0x0F

    def _nrc(self, cmd: int, err: int) -> None:
        self._reply_sf(bytes((EEP_RESP_NRC, cmd, err)))

    def send(self, frame: CanFrame) -> None:
        if frame.arbitration_id != self.tx_id or len(frame.data) != 8:
            return
        pci = frame.data[0]
        if (pci & 0xF0) == 0x30:
            fs = pci & 0x0F
            if fs == FS_CTS:
                bs = frame.data[1]
                sent = 0
                while self._mf_pending_cfs:
                    cf = self._mf_pending_cfs.popleft()
                    self._rx.append(CanFrame(arbitration_id=self.rx_id, data=pad_frame(cf)))
                    sent += 1
                    if bs > 0 and sent >= bs:
                        break
            elif fs == FS_OVERFLOW:
                self._mf_pending_cfs.clear()
            return
        if (pci & 0xF0) != 0 or pci == 0 or pci > 7:
            self._mf_pending_cfs.clear()
            self._nrc(0x00, 0x02)
            return
        # Fresh SF preempts any in-flight Multi-Frame TX (mirrors eep_kernel.c).
        self._mf_pending_cfs.clear()
        d = frame.data[1 : 1 + pci]
        cmd = d[0]

        if cmd == EEP_CMD_PING:
            flags = 0x02 | (0x01 if self.write_armed else 0x00)
            if self.advertise_mem_read_mf:
                flags |= EEP_FLAG_MEM_READ_MF
            ver = 0x11 if self.advertise_mem_read_mf else 0x10
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, ord("E"), ord("E"), ord("P"), ver, flags)))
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
            self._mf_pending_cfs.clear()
            self.rebooted = True
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0)))
            return
        if cmd == EEP_CMD_READ_MEM:
            if self.drop_next_mem_read > 0:
                self.drop_next_mem_read -= 1
                return
            if len(d) < 6:
                self._nrc(cmd, 0x02)
                return
            addr = (d[1] << 16) | (d[2] << 8) | d[3]
            length = (d[4] << 8) | d[5]
            if (
                not (1 <= length <= EEP_MEM_READ_MAX)
                or addr + length > EEP_MEM_MAX_END
                or addr + length > len(self.flash)
            ):
                self._nrc(cmd, 0x02)
                return
            self._reply_pdu(bytes((cmd | EEP_RESP_OFFSET, 0)) + bytes(self.flash[addr : addr + length]))
            return
        if cmd == EEP_CMD_CRC16_MEM:
            if len(d) < 7:
                self._nrc(cmd, 0x02)
                return
            addr = (d[1] << 16) | (d[2] << 8) | d[3]
            length = (d[4] << 16) | (d[5] << 8) | d[6]
            if length == 0 or addr + length > EEP_MEM_MAX_END or addr + length > len(self.flash):
                self._nrc(cmd, 0x02)
                return
            crc = crc16_ccitt_reflected(self.flash[addr : addr + length])
            if self.corrupt_next_mem_crc:
                self.corrupt_next_mem_crc = False
                crc ^= 0xFFFF
            self._reply_sf(struct.pack(">BBH", cmd | EEP_RESP_OFFSET, 0, crc))
            return
        self._nrc(cmd, 0x01)

    def recv(self, timeout_s: float) -> CanFrame | None:
        del timeout_s
        if self._rx:
            return self._rx.popleft()
        return None


class HitachiEepHandoffBus:
    """Bridges HitachiEcuSimulator (low-ROM 10 FA) into EepKernelSimulator upon 31 82 01 launch."""

    def __init__(self, ecu: HitachiEcuSimulator) -> None:
        self.ecu = ecu
        self.kernel_bus: EepKernelSimulator | None = None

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
            kbus = EepKernelSimulator(
                self.ecu.eeprom,
                flash=self.ecu.flash,
                tx_id=self.ecu.tx_id,
                rx_id=self.ecu.rx_id,
            )
            # Share the backing bytearrays directly, mirroring real SPI M95320 writes
            # and internal ROM reads without waiting for WDT reboot.
            kbus.eeprom = self.ecu.eeprom
            kbus.flash = self.ecu.flash
            self.kernel_bus = kbus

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

    def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
        if self.kernel_bus is not None:
            return None
        return self.ecu.sniff_can_frame(can_id, timeout_s)


__all__ = [
    "EepKernelSimulator",
    "FaultScript",
    "HitachiEcuSimulator",
    "HitachiEepHandoffBus",
    "build_synthetic_rom",
    "recalc_dual_sum16",
]
