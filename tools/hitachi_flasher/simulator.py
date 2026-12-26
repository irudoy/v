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

import struct
from collections import deque
from dataclasses import dataclass, field

from .crypto import (
    CAL_END,
    CAL_START,
    FEISTEL_KEY_OFFSET,
    RAM_KERNEL_MAX_SIZE,
    SEC27_FA_SLOT_OFFSET,
    TAIL_MAGIC,
    TAIL_MAGIC_FROM_END,
    has_valid_tail_magic,
    verify_dual_sum16,
)
from .isotp import (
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
    CanFrame,
    TransportDisconnectedError,
    encode_fc,
    pad_frame,
)
from .simulator_app_diag import _HitachiAppDiagnosticsMixin
from .simulator_bootloader import _HitachiBootloaderMixin
from .simulator_eep import (
    EepKernelSimulator,
    HitachiEepHandoffBus,
)


def build_synthetic_rom(  # noqa: PLR0913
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
    rom = bytearray(b"\xff" * rom_size)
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
    crc_error_74_0a_addresses: dict[int, int] = field(
        default_factory=dict
    )  # addr -> remaining 74 0A
    drop_74_02_after_write_addresses: dict[int, int] = field(
        default_factory=dict
    )  # addr -> drops AFTER programming
    write_error_74_04_address: int | None = None
    power_loss_at_write_address: int | None = None
    bus_disconnect_at_write_address: int | None = None
    corrupt_flash_byte_on_verify: tuple[int, int] | None = (
        None  # (addr, xor_mask) injected right before 31 82
    )
    drop_verify_poll_numbers: set[int] = field(default_factory=set)
    crc_error_34_83_count: int = 0
    wdt_reset_silence_requests: int = 0  # drop N requests immediately after a low-ROM WDT reset
    nrc78_once_on_sids: set[int] = field(default_factory=set)
    fc_wait_frames_once: int = 0
    fc_overflow_next_mf: bool = False


class HitachiEcuSimulator(_HitachiBootloaderMixin, _HitachiAppDiagnosticsMixin):
    """Stateful CAN-frame-level simulator of Hitachi SH7058/SH7059 ECU + ``RawCanBus``."""

    def __init__(  # noqa: PLR0913
        self,
        rom_bytes: bytes | bytearray,
        *,
        eeprom_bytes: bytes | bytearray | None = None,
        part_number: bytes = b"11ME3B00000",
        cal_id_record: bytes | None = None,
        seed_fixed: bytes = b"\x58\xf6\x05\x8c",
        battery_voltage_v: float = 12.64,
        engine_rpm: float = 0.0,
        passive_can_rpm: float | None = None,
        broadcast_can_rpm: bool = False,
        gen2: bool = False,
        nats_locked: bool = False,
        four_bank_3b: bool = False,
        faults: FaultScript | None = None,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
    ) -> None:
        self.flash = bytearray(rom_bytes)
        self.rom_size = len(self.flash)
        self.eeprom_virtual_base = 0xFFF50000 if self.rom_size >= 0x180000 else 0xFFFE0000
        self._eeprom_pending_polls: dict[int, int] = {}
        self.eeprom = bytearray(eeprom_bytes if eeprom_bytes is not None else (b"\xaa" * 0x1000))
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
        self.passive_can_rpm: float | None = (
            None if passive_can_rpm is None else float(passive_can_rpm)
        )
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
        self._init_app_diag_state(
            gen2=gen2,
            nats_locked=nats_locked,
            four_bank_3b=four_bank_3b,
        )

        # Run initial power-on reset check (0x0000261C)
        self.power_on_reset()

    @property
    def has_pending_rx(self) -> bool:
        return bool(self._rx_queue)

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
        self._reset_app_diag_volatile()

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
        raw = max(0, min(0xFFFE, round(float(rpm) * 8.0)))
        payload = struct.pack(">H", raw) + b"\x00\x00\x00\x00\x00\x00"
        self._rx_queue.append(CanFrame(arbitration_id=0x180, data=payload))

    def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
        """Emit a fresh live passive CAN ``0x180`` frame from ECU state (survives flush)."""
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
        raw = max(0, min(0xFFFE, round(float(live_rpm) * 8.0)))
        return struct.pack(">H", raw) + b"\x00\x00\x00\x00\x00\x00"

    # ------------------------------------------------------------------
    # RawCanBus implementation (ISO-TP peer)
    # ------------------------------------------------------------------

    def _handle_isotp_fc(self, data: bytes) -> None:
        fs = data[0] & 0x0F
        if fs != FS_CTS:
            return
        bs = data[1]
        sent = 0
        while self._iso_tx_pending_cfs:
            cf = self._iso_tx_pending_cfs.popleft()
            self._rx_queue.append(CanFrame(arbitration_id=self.rx_id, data=pad_frame(cf)))
            sent += 1
            if bs > 0 and sent >= bs:
                break

    def _handle_isotp_ff(self, data: bytes) -> None:
        total = ((data[0] & 0x0F) << 8) | data[1]
        self._iso_rx_expected = total
        self._iso_rx_buf = bytearray(data[2:])
        self._iso_rx_next_sn = 1
        if self.faults.fc_overflow_next_mf:
            self.faults.fc_overflow_next_mf = False
            self._rx_queue.append(
                CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_OVERFLOW))
            )
            self._iso_rx_expected = 0
            self._iso_rx_buf.clear()
            return
        if self.faults.fc_wait_frames_once > 0:
            for _ in range(self.faults.fc_wait_frames_once):
                self._rx_queue.append(
                    CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_WAIT))
                )
            self.faults.fc_wait_frames_once = 0
        # Low-ROM uses BS=1 (30 01 00), CAN App uses BS=0 (30 00 00).
        bs = 1 if self.in_bootloader else 0
        self._rx_queue.append(
            CanFrame(arbitration_id=self.rx_id, data=encode_fc(fs=FS_CTS, block_size=bs, st_min=0))
        )

    def _handle_isotp_cf(self, data: bytes) -> None:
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
            self._rx_queue.append(
                CanFrame(
                    arbitration_id=self.rx_id, data=encode_fc(fs=FS_CTS, block_size=1, st_min=0)
                )
            )

    def send(self, frame: CanFrame) -> None:
        if not self._bus_connected:
            raise TransportDisconnectedError("simulated CAN bus is disconnected")
        if self._active_kernel is not None:
            self._active_kernel.send(frame)
            return
        if frame.arbitration_id != self.tx_id or not frame.data:
            return
        data = frame.data
        pci = (data[0] >> 4) & 0x0F
        if pci == PCI_FC:
            self._handle_isotp_fc(data)
        elif pci == PCI_SF:
            n = data[0] & 0x0F
            self._handle_pdu(data[1 : 1 + n])
        elif pci == PCI_FF:
            self._handle_isotp_ff(data)
        elif pci == PCI_CF:
            self._handle_isotp_cf(data)

    def recv(self, timeout_s: float) -> CanFrame | None:
        if not self._bus_connected:
            raise TransportDisconnectedError("simulated CAN bus is disconnected")
        if self._rx_queue:
            return self._rx_queue.popleft()
        if self._active_kernel is not None:
            reply = self._active_kernel.recv(timeout_s)
            if self._active_kernel.rebooted and not self._active_kernel.has_pending_rx:
                self.power_on_reset()
                self.launched_ram_kernel_entry = None
            return reply
        return None

    def _enqueue_response(self, pdu: bytes) -> None:
        n = len(pdu)
        if n <= 7:
            self._rx_queue.append(
                CanFrame(arbitration_id=self.rx_id, data=pad_frame(bytes((n,)) + pdu))
            )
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

    def _handle_app_session(self, sub: int) -> None:
        if sub == 0xFA and self.faults.reject_10_fa:
            self._nrc(0x10, 0x12)
            return
        allowed = (
            (0x81, 0x85, 0xC0, 0xDA, 0xFA, 0xFB)
            if self.diag_gen2
            else (0x81, 0x85, 0xC0, 0xFA, 0xFB)
        )
        if sub in allowed:
            if sub == 0x81:
                self._reset_app_diag_volatile()
            self.session = sub
            self._enqueue_response(bytes((0x50, sub)))
        else:
            self._nrc(0x10, 0x12)

    def _handle_app_21(self, lid: int) -> None:
        if lid == 0x10:
            self._enqueue_response(b"\x61\x10" + self.part_number)
        elif lid == 0x81:
            self._enqueue_response(b"\x61\x81" + bytes(self.diag_vin_record))
        elif lid in (0xFE, 0xF0):
            self._enqueue_response(bytes((0x61, lid)) + self.cal_id_record)
        elif lid == 0x83:
            rec = self.part_number[1:6].ljust(24, b"\x00")
            self._enqueue_response(b"\x61\x83" + rec)
        elif lid in (0xF1, 0xFF):
            self._enqueue_response(bytes((0x61, lid)) + bytes(self.flash[0x6F18 : 0x6F18 + 24]))
        elif self._handle_app_21_dynamic(lid):
            return
        else:
            self._nrc(0x21, 0x12)

    def _handle_app_22(self, did: int) -> None:
        self._handle_app_22_extended(did)

    def _handle_app_23(self, pdu: bytes) -> None:
        if self.session != 0xFB:
            self._nrc(0x23, 0x22)
            return
        addr = struct.unpack_from(">I", pdu, 1)[0]
        length = struct.unpack_from(">H", pdu, 5)[0]
        if not (1 <= length <= 0x3F):
            self._nrc(0x23, 0x12)
            return
        # Fault injection: drop read response
        rem_drops = self.faults.drop_read_addresses.get(addr, 0)
        if rem_drops > 0:
            self.faults.drop_read_addresses[addr] = rem_drops - 1
            return
        if addr + length <= self.rom_size:
            self._enqueue_response(b"\x63" + bytes(self.flash[addr : addr + length]))
        elif self.eeprom_virtual_base <= addr and addr + length <= self.eeprom_virtual_base + len(
            self.eeprom
        ):
            self._handle_app_23_eeprom(addr, length)
        elif (
            addr >= 0xFFFE8000 and addr + length <= 0x100000000 and self.rom_size >= 0x180000
        ) or (addr >= 0xFFFF0000 and addr + length <= 0x100000000):
            ram_bytes = bytes(self.diag_app_ram.get(addr + off, 0) & 0xFF for off in range(length))
            self._enqueue_response(b"\x63" + ram_bytes)
        else:
            self._nrc(0x23, 0x22)

    def _handle_app_23_eeprom(self, addr: int, length: int) -> None:
        if self.faults.eeprom_nrc23_polls > 0:
            rem_polls = self._eeprom_pending_polls.get(addr)
            if rem_polls is None:
                rem_polls = self.faults.eeprom_nrc23_polls
            if rem_polls > 0:
                self._eeprom_pending_polls[addr] = rem_polls - 1
                self._nrc(0x23, 0x23)
                return
            self._eeprom_pending_polls.pop(addr, None)
        off = addr - self.eeprom_virtual_base
        self._enqueue_response(b"\x63" + bytes(self.eeprom[off : off + length]))

    def _handle_app_27(self, sub: int) -> None:
        if (sub == 0x81 and self.session == 0x85) or (sub == 0xFA and self.session == 0xFA):
            if self.faults.reject_27_preconditions:
                self._nrc(0x27, 0x22)
                return
            # Handoff via trapa #62 to low-ROM bootloader!
            self.in_bootloader = True
            self.pending_seed_sub = sub
            self._enqueue_response(bytes((0x67, sub)) + self.seed_fixed)
            return
        self._nrc(0x27, 0x12)

    def _handle_app_diag_service(self, sid: int, pdu: bytes) -> bool:
        if sid == 0x2C:
            self._handle_app_2c(pdu)
        elif sid == 0x30:
            self._handle_app_30(pdu)
        elif sid == 0x31:
            self._handle_app_31(pdu)
        elif sid == 0x32:
            self._handle_app_32(pdu)
        elif sid == 0x3B:
            self._handle_app_3b(pdu)
        else:
            return False
        return True

    def _handle_app_pdu(self, pdu: bytes) -> None:
        sid = pdu[0]
        if sid == 0x10 and len(pdu) == 2:
            self._handle_app_session(pdu[1])
        elif sid == 0x3E:
            self._enqueue_response(b"\x7e")
        elif sid == 0x21 and len(pdu) == 2:
            self._handle_app_21(pdu[1])
        elif sid == 0x22 and len(pdu) == 3:
            self._handle_app_22((pdu[1] << 8) | pdu[2])
        elif sid == 0x23 and len(pdu) == 7:
            self._handle_app_23(pdu)
        elif sid == 0x27 and len(pdu) == 2:
            self._handle_app_27(pdu[1])
        elif not self._handle_app_diag_service(sid, pdu):
            self._nrc(sid, 0x11)


__all__ = [
    "EepKernelSimulator",
    "FaultScript",
    "HitachiEcuSimulator",
    "HitachiEepHandoffBus",
    "build_synthetic_rom",
    "recalc_dual_sum16",
]
