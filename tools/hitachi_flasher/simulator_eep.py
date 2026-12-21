"""In-memory EEPROM RAM-kernel simulator and low-ROM handoff bridge."""

from __future__ import annotations

import struct
from collections import deque
from typing import TYPE_CHECKING

from tools.hitachi_flasher.crypto import crc16_ccitt_reflected
from tools.hitachi_flasher.eep_kernel_protocol import (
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
from tools.hitachi_flasher.isotp import (
    DEFAULT_RX_ID,
    DEFAULT_TX_ID,
    FS_CTS,
    FS_OVERFLOW,
    PCI_CF,
    PCI_FF,
    CanFrame,
    pad_frame,
)

if TYPE_CHECKING:
    from tools.hitachi_flasher.simulator import HitachiEcuSimulator


class EepKernelSimulator:
    """In-memory mock of the running SH-2E ISO-TP SF/MF RAM-kernel on 0x7E0 <-> 0x7E8."""

    def __init__(
        self,
        initial: bytes | bytearray | None = None,
        *,
        flash: bytearray | bytes | None = None,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
    ) -> None:
        self.eeprom = bytearray(
            initial
            if initial is not None
            else bytes((i * 19 + 7) & 0xFF for i in range(EEP_TOTAL_SIZE))
        )
        if len(self.eeprom) != EEP_TOTAL_SIZE:
            raise ValueError(
                f"simulated EEPROM must be {EEP_TOTAL_SIZE} bytes, got {len(self.eeprom)}"
            )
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

    @property
    def has_pending_rx(self) -> bool:
        return bool(self._rx)

    def _reply_sf(self, pdu: bytes) -> None:
        if not (1 <= len(pdu) <= 7):
            raise ValueError(f"SF reply length must be in 1..7, got {len(pdu)}")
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

    def _handle_fc(self, frame: CanFrame) -> None:
        fs = frame.data[0] & 0x0F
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

    def _cmd_ping(self, cmd: int) -> None:
        flags = 0x02 | (0x01 if self.write_armed else 0x00)
        if self.advertise_mem_read_mf:
            flags |= EEP_FLAG_MEM_READ_MF
        ver = 0x11 if self.advertise_mem_read_mf else 0x10
        self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, ord("E"), ord("E"), ord("P"), ver, flags)))

    def _cmd_read_chunk(self, cmd: int, d: bytes) -> None:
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

    def _cmd_crc16_range(self, cmd: int, d: bytes) -> None:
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

    def _cmd_arm_write(self, cmd: int, d: bytes) -> None:
        if len(d) < 2:
            self.write_armed = False
            self._nrc(cmd, 0x04)
            return
        if d[1] == 0:
            self.write_armed = False
            self.staged = [False] * EEP_PAGE_SIZE
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, 0)))
            return
        if d[1] == 1 and len(d) == 7 and d[2:7] == b"WREN\x5a":
            self.write_armed = True
            self.staged = [False] * EEP_PAGE_SIZE
            self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, 1)))
            return
        self.write_armed = False
        self._nrc(cmd, 0x04)

    def _cmd_stage_page(self, cmd: int, d: bytes) -> None:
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

    def _cmd_commit_page(self, cmd: int, d: bytes) -> None:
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

    def _cmd_read_mem(self, cmd: int, d: bytes) -> None:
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

    def _cmd_crc16_mem(self, cmd: int, d: bytes) -> None:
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

    def _cmd_read_sr(self, cmd: int, _d: bytes) -> None:
        sr = (self.bp & 3) << 2
        self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0, sr, 0x00, 0x15, 0x84)))

    def _cmd_reboot(self, cmd: int, d: bytes) -> None:
        if len(d) < 3 or d[1:3] != b"\x5a\xa5":
            self._nrc(cmd, 0x04)
            return
        self.write_armed = False
        self._mf_pending_cfs.clear()
        self.rebooted = True
        self._reply_sf(bytes((cmd | EEP_RESP_OFFSET, 0)))

    def _dispatch_cmd(self, d: bytes) -> None:
        cmd = d[0]
        if cmd == EEP_CMD_PING:
            self._cmd_ping(cmd)
            return
        handlers = {
            EEP_CMD_READ_SR: self._cmd_read_sr,
            EEP_CMD_READ_CHUNK: self._cmd_read_chunk,
            EEP_CMD_CRC16_RANGE: self._cmd_crc16_range,
            EEP_CMD_ARM_WRITE: self._cmd_arm_write,
            EEP_CMD_STAGE_PAGE: self._cmd_stage_page,
            EEP_CMD_COMMIT_PAGE: self._cmd_commit_page,
            EEP_CMD_REBOOT: self._cmd_reboot,
            EEP_CMD_READ_MEM: self._cmd_read_mem,
            EEP_CMD_CRC16_MEM: self._cmd_crc16_mem,
        }
        handler = handlers.get(cmd)
        if handler is None:
            self._nrc(cmd, 0x01)
            return
        handler(cmd, d)

    def send(self, frame: CanFrame) -> None:
        if frame.arbitration_id != self.tx_id or len(frame.data) != 8:
            return
        pci = frame.data[0]
        if (pci & 0xF0) == 0x30:
            self._handle_fc(frame)
            return
        if (pci & 0xF0) != 0 or pci == 0 or pci > 7:
            self._mf_pending_cfs.clear()
            self._nrc(0x00, 0x02)
            return
        # Fresh SF preempts any in-flight Multi-Frame TX (mirrors eep_kernel.c).
        self._mf_pending_cfs.clear()
        self._dispatch_cmd(frame.data[1 : 1 + pci])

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
        if self.ecu.has_pending_rx:
            return self.ecu.recv(timeout_s)
        if self.kernel_bus is not None:
            reply = self.kernel_bus.recv(timeout_s)
            if self.kernel_bus.rebooted and not self.kernel_bus.has_pending_rx:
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
