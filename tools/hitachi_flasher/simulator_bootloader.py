"""Low-ROM CAN bootloader PDU dispatch mixin for ``HitachiEcuSimulator``."""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from tools.hitachi_flasher.crypto import (
    CAL_END,
    FEISTEL_KEY_OFFSET,
    LOW_ROM_END,
    RAM_KERNEL_BASE,
    RAM_KERNEL_END,
    SEC27_A_OFFSET,
    SEC27_FA_SLOT_OFFSET,
    TRANSFER_BLOCK_SIZE,
    derive_key_27,
    extract_ners_slot_c,
    feistel_decrypt,
    verify_crc16_f0b8,
    verify_dual_sum16,
    verify_ram_kernel_image,
)
from tools.hitachi_flasher.eep_kernel_payload import EEP_KERNEL_10FA_BYTES
from tools.hitachi_flasher.simulator_eep import EepKernelSimulator

if TYPE_CHECKING:
    from collections import deque

    from tools.hitachi_flasher.isotp import CanFrame
    from tools.hitachi_flasher.simulator import FaultScript


class _HitachiBootloaderMixin:
    """Low-ROM bootloader service handlers (10/21/27/31/34/3E) for ``HitachiEcuSimulator``."""

    if TYPE_CHECKING:
        flash: bytearray
        rom_size: int
        eeprom: bytearray
        ram_kernel: bytearray
        seed_fixed: bytes
        faults: FaultScript
        tx_id: int
        rx_id: int
        _rx_queue: deque[CanFrame]
        session: int
        sec_unlocked_ners: bool
        sec_unlocked_fa: bool
        pending_seed_sub: int | None
        erase_mode: int | None
        erase_polls_left: int
        erase_poll_count: int
        erase_complete_mask: int
        last_write_addr: int | None
        sum16_verified: bool
        sum16_status: int
        verify_poll_count: int
        ram_kernel_status: int
        launched_ram_kernel_entry: int | None
        history_writes: list[bytes]
        blocks_programmed_count: int
        _wdt_silence_remaining: int
        _active_kernel: EepKernelSimulator | None

        def power_on_reset(self) -> None: ...

        def disconnect_bus(self) -> None: ...

        def _enqueue_response(self, pdu: bytes) -> None: ...

        def _nrc(self, sid: int, nrc: int) -> None: ...

    def _handle_bl_session(self, sub: int) -> None:
        if sub not in (0x81, 0x85, 0xC0, 0xFA, 0xFB):
            self._nrc(0x10, 0x12)
            return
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

    def _handle_bl_security(self, pdu: bytes) -> None:
        if len(pdu) == 2 and pdu[1] in (0x81, 0xFA):
            req_session = 0x85 if pdu[1] == 0x81 else 0xFA
            if self.session != req_session:
                self._nrc(0x27, 0x12)
                return
            self.pending_seed_sub = pdu[1]
            self._enqueue_response(bytes((0x67, pdu[1])) + self.seed_fixed)
            return
        if len(pdu) != 6 or pdu[1] not in (0x82, 0xFB):
            self._nrc(0x27, 0x12)
            return
        sub = pdu[1]
        req_session = 0x85 if sub == 0x82 else 0xFA
        if self.session != req_session:
            self._nrc(0x27, 0x12)
            return
        expected_seed_sub = 0x81 if sub == 0x82 else 0xFA
        if self.pending_seed_sub != expected_seed_sub:
            self._nrc(0x27, 0x24)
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
                self._nrc(0x27, 0x35)
                return
        if sub == 0x82:
            self.sec_unlocked_ners = True
        else:
            self.sec_unlocked_fa = True
        self._enqueue_response(bytes((0x67, sub)))

    def _handle_bl_31_ram_kernel(self, sub: int) -> bool:
        if sub == 0x00:
            ok, entry = verify_ram_kernel_image(self.ram_kernel)
            self.ram_kernel_status = 0x02 if ok else 0x08
            self.launched_ram_kernel_entry = entry if ok else None
            self._enqueue_response(b"\x71\x82\x01")
            return True
        if sub == 0x01:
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
            return True
        return False

    def _handle_bl_31_erase(self, pdu: bytes) -> None:
        if len(pdu) == 5 and pdu[2] in (0x81, 0x82) and pdu[3:5] == b"\xf0\x5a":
            if not self.sec_unlocked_ners:
                self._nrc(0x31, 0x33)
                return
            self.erase_mode = pdu[2]
            self.erase_polls_left = max(0, int(self.faults.erase_polls_needed))
            self.erase_poll_count = 0
            self.last_write_addr = None
            self.sum16_verified = False
            # Actually erase flash region to 0xFF (leaving low-ROM 0x0000..0x81FF intact!).
            erase_end = CAL_END if self.erase_mode == 0x81 else self.rom_size
            self.flash[LOW_ROM_END:erase_end] = b"\xff" * (erase_end - LOW_ROM_END)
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
        self._nrc(0x31, 0x12)

    def _handle_bl_31_sum16(self, sub: int) -> bool:
        if sub == 0x00:
            if self.faults.corrupt_flash_byte_on_verify is not None:
                off, mask = self.faults.corrupt_flash_byte_on_verify
                self.faults.corrupt_flash_byte_on_verify = None
                self.flash[off] ^= mask
            rep = verify_dual_sum16(self.flash)
            self.sum16_status = rep.status_byte
            self.verify_poll_count = 0
            self._enqueue_response(b"\x71\x82\x01")
            return True
        if sub == 0x01:
            self.verify_poll_count += 1
            if self.verify_poll_count in self.faults.drop_verify_poll_numbers:
                self.faults.drop_verify_poll_numbers.remove(self.verify_poll_count)
                return True
            if self.sum16_status == 0x02:
                self.sum16_verified = True
            self._enqueue_response(bytes((0x71, 0x82, self.sum16_status or 0x08)))
            return True
        return False

    def _handle_bl_routine(self, pdu: bytes) -> None:
        if self.session == 0xFA and pdu[1] == 0x82 and self._handle_bl_31_ram_kernel(pdu[2]):
            return
        if pdu[1] == 0x81:
            self._handle_bl_31_erase(pdu)
            return
        if pdu[1] == 0x82 and self._handle_bl_31_sum16(pdu[2]):
            return
        self._nrc(0x31, 0x12)

    def _handle_bl_34_ram_kernel(self, pdu: bytes) -> None:
        if not self.sec_unlocked_fa:
            self._nrc(0x34, 0x33)
            return
        if not verify_crc16_f0b8(pdu):
            self._enqueue_response(b"\x74\x0a")
            return
        addr = 0xFF000000 | (pdu[2] << 16) | (pdu[3] << 8) | pdu[4]
        dlen = pdu[5]
        if len(pdu) != 6 + dlen + 2 or addr < RAM_KERNEL_BASE or addr + dlen > RAM_KERNEL_END:
            self._nrc(0x34, 0x12)
            return
        off = addr - RAM_KERNEL_BASE
        self.ram_kernel[off : off + dlen] = pdu[6 : 6 + dlen]
        self._enqueue_response(b"\x74\x02")

    def _inject_bl_flash_write_faults(self, addr: int) -> bool:
        if self.faults.bus_disconnect_at_write_address == addr:
            self.faults.bus_disconnect_at_write_address = None
            self.disconnect_bus()
            return True
        if self.faults.power_loss_at_write_address == addr:
            self.faults.power_loss_at_write_address = None
            self.power_on_reset()
            self.disconnect_bus()
            return True
        rem_crc = self.faults.crc_error_74_0a_addresses.get(addr, 0)
        if rem_crc > 0:
            self.faults.crc_error_74_0a_addresses[addr] = rem_crc - 1
            self._enqueue_response(b"\x74\x0a")
            return True
        if self.faults.write_error_74_04_address == addr:
            self.faults.write_error_74_04_address = None
            self._enqueue_response(b"\x74\x04")
            return True
        return False

    def _check_bl_34_flash_sequence(self, addr: int) -> bool:
        if self.last_write_addr is None:
            if (addr & 0xFF) not in (0x00, 0x80):
                self._nrc(0x34, 0x12)
                return False
            return True
        if addr - self.last_write_addr != TRANSFER_BLOCK_SIZE:
            self._nrc(0x34, 0x12)
            return False
        return True

    def _handle_bl_34_flash(self, sub: int, addr: int, dlen: int, payload: bytes) -> None:
        req_mask = 0x10 if sub == 0x81 else 0x08
        if not (self.erase_complete_mask & req_mask):
            self._nrc(0x34, 0x22)
            return
        max_end = CAL_END if sub == 0x81 else self.rom_size
        if dlen != TRANSFER_BLOCK_SIZE or addr < LOW_ROM_END or addr + dlen > max_end:
            self._nrc(0x34, 0x12)
            return
        if self._inject_bl_flash_write_faults(addr):
            return

        # Exact low-ROM address sequencing rule (0x0000178A..0x000017DC):
        # Idempotent re-send of exact previous address -> immediate 74 02 (no double write).
        if self.last_write_addr is not None and addr == self.last_write_addr:
            rem_drop = self.faults.drop_74_02_after_write_addresses.get(addr, 0)
            if rem_drop > 0:
                self.faults.drop_74_02_after_write_addresses[addr] = rem_drop - 1
            else:
                self._enqueue_response(b"\x74\x02")
            return
        if not self._check_bl_34_flash_sequence(addr):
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
        else:
            self._enqueue_response(b"\x74\x02")

    def _handle_bl_34_history(self, addr: int, dlen: int, payload: bytes) -> None:
        if not self.sum16_verified or addr != 0 or dlen != 48:
            self._nrc(0x34, 0x22)
            return
        if self.faults.crc_error_34_83_count > 0:
            self.faults.crc_error_34_83_count -= 1
            self._enqueue_response(b"\x74\x0a")
            return
        self.history_writes.append(payload)
        self._enqueue_response(b"\x74\x02")

    def _parse_bl_34_ners(self, pdu: bytes) -> tuple[int, int, bytes] | None:
        if not self.sec_unlocked_ners:
            self._nrc(0x34, 0x33)
            return None
        if not verify_crc16_f0b8(pdu):
            self._enqueue_response(b"\x74\x0a")
            return None
        addr = (pdu[2] << 16) | (pdu[3] << 8) | pdu[4]
        dlen = pdu[5]
        if len(pdu) != 6 + dlen + 2:
            self._nrc(0x34, 0x12)
            return None
        return addr, dlen, pdu[6 : 6 + dlen]

    def _handle_bl_download(self, pdu: bytes) -> bool:
        sub = pdu[1]
        if self.session == 0xFA and sub == 0x80:
            self._handle_bl_34_ram_kernel(pdu)
            return True

        parsed = self._parse_bl_34_ners(pdu)
        if parsed is None:
            return True
        addr, dlen, payload = parsed
        if sub == 0x83:
            self._handle_bl_34_history(addr, dlen, payload)
            return True
        if sub in (0x81, 0x82):
            self._handle_bl_34_flash(sub, addr, dlen, payload)
            return True
        return False

    def _handle_bootloader_pdu(self, pdu: bytes) -> None:
        sid = pdu[0]
        if sid == 0x10 and len(pdu) == 2:
            self._handle_bl_session(pdu[1])
        elif sid == 0x3E:
            self._enqueue_response(b"\x7e")
        elif sid == 0x21 and len(pdu) == 2:
            lid = pdu[1]
            if lid in (0xF1, 0xFF):
                self._enqueue_response(bytes((0x61, lid)) + bytes(self.flash[0x6F18 : 0x6F18 + 24]))
            else:
                self._nrc(sid, 0x12)
        elif sid == 0x27:
            self._handle_bl_security(pdu)
        elif sid == 0x31 and len(pdu) >= 3:
            self._handle_bl_routine(pdu)
        elif sid == 0x34 and len(pdu) >= 8 and self._handle_bl_download(pdu):
            return
        else:
            # Note: SID 0x23 is NOT in low-ROM service table -> returns NRC 0x11!
            self._nrc(sid, 0x11)
