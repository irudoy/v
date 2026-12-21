"""Host CAN client and CLI for the SH7058/SH7059 Serial EEPROM RAM-kernel (`10 FA`).

Uploads the verified ``0xFFFF8500`` ST M95320 RAM-kernel via the native low-ROM
CAN loader (``10 FA -> 27 FA/FB -> 34 80 -> 31 82``) using ``HitachiCanFlasher``
and communicates over standard ISO 15765-2 Single-Frame PDUs (1..7 bytes on
``0x7E0`` -> ``0x7E8``) via any ``PduTransport`` (hardware ``candlelight-isotp``
when available, with transparent fallback to software ``IsoTpTransport`` on
stock ``gs_usb``, ``pcan``, ``socketcan``, or ``J2534``).

Defaults to read-only operation. Writing requires explicit ``--allow-write`` and
captures a verified pre-write backup of the target ECU's current EEPROM first.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import struct
import sys
import time
from typing import Callable, Iterator

log = logging.getLogger("hitachi_flasher.eep_kernel")

from tools.hitachi_flasher.crypto import (
    crc16_ccitt_reflected,
    extract_rom_security_params,
    verify_ram_kernel_image,
)
from tools.hitachi_flasher.eep_kernel_payload import (
    EEP_KERNEL_10FA_BYTES,
    EEP_KERNEL_10FA_ENTRY,
    EEP_KERNEL_10FA_SHA256,
)
from tools.hitachi_flasher.isotp import (
    PduTransport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
    open_python_can_transport,
)
from tools.hitachi_flasher.protocol import (
    EcuIdentity,
    FlashCancelledError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    HitachiCanFlasher,
    HitachiFlasherConfig,
    save_atomic_backup,
)

EEP_TOTAL_SIZE = 4096
EEP_PAGE_SIZE = 32
EEP_ISOTP_SF_MAX_LEN = 7
EEP_READ_CHUNK_MAX = 5
EEP_STAGE_CHUNK_MAX = 4
EEP_MEM_READ_MAX = 496
EEP_MEM_SW_CHUNK_DEFAULT = 256
EEP_MEM_MAX_END = 0x00180000

EEP_CMD_PING = 0xA0
EEP_CMD_READ_SR = 0xA1
EEP_CMD_READ_CHUNK = 0xA2
EEP_CMD_CRC16_RANGE = 0xA3
EEP_CMD_ARM_WRITE = 0xA4
EEP_CMD_STAGE_PAGE = 0xA5
EEP_CMD_COMMIT_PAGE = 0xA6
EEP_CMD_REBOOT = 0xA7
EEP_CMD_READ_MEM = 0xA8
EEP_CMD_CRC16_MEM = 0xA9

EEP_RESP_OFFSET = 0x40
EEP_RESP_NRC = 0x7F

EEP_FLAG_WRITE_ARMED = 0x01
EEP_FLAG_SCI2_READY = 0x02
EEP_FLAG_MEM_READ_MF = 0x04

EEP_ERR_NAMES: dict[int, str] = {
    0x00: "OK",
    0x01: "UNKNOWN_CMD",
    0x02: "RANGE",
    0x03: "LOCKED",
    0x04: "AUTH",
    0x05: "NOT_STAGED",
    0x06: "CRC",
    0x07: "BUSY",
    0x08: "PROTECTED",
    0x09: "WEL",
    0x0A: "WIP_TIMEOUT",
    0x0B: "WRDI",
    0x0C: "VERIFY",
    0x0D: "SPI_TIMEOUT",
    0x0E: "SPI_ORER",
    0x0F: "SPI_TEND",
}

ProgressCallback = Callable[[int, int, str], None]


class EepKernelError(RuntimeError):
    """Base error raised by ``EepKernelClient``."""


class RamKernelUnavailableError(EepKernelError):
    """Raised when ``10 FA`` RAM-kernel entry is rejected before launch (safe to fall back to ``0x23``)."""

    def __init__(self, message: str, *, needs_reset_delay: bool = False) -> None:
        super().__init__(message)
        self.needs_reset_delay = bool(needs_reset_delay)


class EepKernelNrcError(EepKernelError):
    """Raised when the RAM-kernel replies with ``0x7F <cmd> <err>``."""

    def __init__(self, cmd: int, err_code: int, raw: bytes) -> None:
        self.cmd = int(cmd)
        self.err_code = int(err_code)
        self.raw = bytes(raw)
        name = EEP_ERR_NAMES.get(self.err_code, f"0x{self.err_code:02X}")
        super().__init__(
            f"EEPROM kernel error for cmd 0x{self.cmd:02X}: {name} (0x{self.err_code:02X}, pdu={self.raw.hex()})"
        )


@dataclass(frozen=True)
class EepKernelInfo:
    ver_major: int
    ver_minor: int
    write_armed: bool
    sci2_ready: bool
    flags: int
    mem_read_mf: bool = False


@dataclass(frozen=True)
class EepStatusReg:
    sr: int
    wip: bool
    wel: bool
    bp: int
    pcdr: int
    ssr2: int


@dataclass(frozen=True)
class EepReadReport:
    data: bytes
    sha256: str
    crc16_host: int
    crc16_ecu: int
    elapsed_s: float


@dataclass(frozen=True)
class FlashReadReport:
    data: bytes
    sha256: str
    crc16_host: int
    crc16_ecu: int
    elapsed_s: float
    chunk_size: int


@dataclass(frozen=True)
class EepWriteReport:
    pages_written: int
    pages_skipped: int
    bytes_written: int
    sha256: str
    crc16_ecu: int
    elapsed_s: float


def compute_commit_crc16(addr: int, data: bytes | bytearray) -> int:
    """Compute the exact CRC-16-CCITT checked by ``COMMIT_PAGE`` (``0xA6``)."""
    payload = bytes(((addr >> 8) & 0xFF, addr & 0xFF, len(data) & 0xFF)) + bytes(data)
    return crc16_ccitt_reflected(payload)


class EepKernelClient:
    """Transport-agnostic ISO-TP Single-Frame client for the ST M95320 RAM-kernel.

    Operates over any ``PduTransport``: patched ``candlelight-isotp`` hardware
    ISO-TP, software ``IsoTpTransport`` (``pcan``, stock ``gs_usb``,
    ``socketcan``), or ``J2534`` adapters.
    """

    def __init__(
        self,
        transport: PduTransport,
        *,
        timeout_s: float = 1.5,
        max_retries: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transport = transport
        self.timeout_s = float(timeout_s)
        self.max_retries = max(0, int(max_retries))
        self._clock = clock

    def flush(self) -> None:
        self.transport.flush()

    def request(self, pdu: bytes, *, timeout_s: float | None = None) -> bytes:
        raw = bytes(pdu)
        if not (1 <= len(raw) <= EEP_ISOTP_SF_MAX_LEN):
            raise ValueError(
                f"EEPROM kernel SF PDU must be 1..{EEP_ISOTP_SF_MAX_LEN} bytes, got {len(raw)}"
            )
        cmd = raw[0]
        pos_id = (cmd | EEP_RESP_OFFSET) & 0xFF
        wait_s = self.timeout_s if timeout_s is None else float(timeout_s)

        resp = bytes(self.transport.request(raw, timeout_s=wait_s))
        if len(resp) >= 3 and resp[0] == EEP_RESP_NRC:
            err = EepKernelNrcError(resp[1], resp[2], resp)
            log.warning("%s", err)
            raise err
        if not resp or resp[0] != pos_id:
            raise EepKernelError(
                f"unexpected response for cmd 0x{cmd:02X}: expected 0x{pos_id:02X}, got {resp.hex()}"
            )
        return resp

    def ping(self, *, timeout_s: float | None = None) -> EepKernelInfo:
        resp = self.request(bytes((EEP_CMD_PING,)), timeout_s=timeout_s)
        if len(resp) < 7 or resp[1] != 0 or resp[2:5] != b"EEP":
            raise EepKernelError(f"unexpected PING response: {resp.hex()}")
        ver = resp[5]
        flags = resp[6]
        return EepKernelInfo(
            ver_major=(ver >> 4) & 0x0F,
            ver_minor=ver & 0x0F,
            write_armed=bool(flags & EEP_FLAG_WRITE_ARMED),
            sci2_ready=bool(flags & EEP_FLAG_SCI2_READY),
            flags=flags,
            mem_read_mf=bool(flags & EEP_FLAG_MEM_READ_MF),
        )

    def read_status_register(self) -> EepStatusReg:
        resp = self.request(bytes((EEP_CMD_READ_SR,)))
        if len(resp) < 6 or resp[1] != 0:
            raise EepKernelError(f"unexpected READ_SR response: {resp.hex()}")
        sr = resp[2]
        pcdr = (resp[3] << 8) | resp[4]
        return EepStatusReg(
            sr=sr,
            wip=bool(sr & 0x01),
            wel=bool(sr & 0x02),
            bp=(sr >> 2) & 0x03,
            pcdr=pcdr,
            ssr2=resp[5],
        )

    def read_chunk(self, addr: int, length: int) -> bytes:
        if not (1 <= length <= EEP_READ_CHUNK_MAX):
            raise ValueError(f"read chunk length must be 1..{EEP_READ_CHUNK_MAX}, got {length}")
        if addr < 0 or addr + length > EEP_TOTAL_SIZE:
            raise ValueError(f"read range [0x{addr:04X}, 0x{addr + length:04X}) exceeds {EEP_TOTAL_SIZE}")
        req = struct.pack(">BBH", EEP_CMD_READ_CHUNK, length, addr)
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.request(req)
                if len(resp) < 2 + length or resp[1] != length:
                    raise EepKernelError(f"malformed READ_CHUNK response at 0x{addr:04X}: {resp.hex()}")
                return resp[2 : 2 + length]
            except TransportTimeoutError as exc:
                last_err = exc
                if attempt >= self.max_retries:
                    break
                log.warning("EEPROM READ_CHUNK timeout retry %d/%d at 0x%04X", attempt + 1, self.max_retries, addr)
                self.flush()
        raise EepKernelError(f"READ_CHUNK failed at 0x{addr:04X}: {last_err}") from last_err

    def crc16_range(self, addr: int = 0, length: int = EEP_TOTAL_SIZE) -> int:
        if length < 1 or addr < 0 or addr + length > EEP_TOTAL_SIZE:
            raise ValueError(f"invalid CRC16 range [0x{addr:04X}, 0x{addr + length:04X})")
        req = struct.pack(">BHH", EEP_CMD_CRC16_RANGE, addr, length)
        resp = self.request(req, timeout_s=max(self.timeout_s, 3.0))
        if len(resp) < 4 or resp[1] != 0:
            raise EepKernelError(f"malformed CRC16_RANGE response: {resp.hex()}")
        return (resp[2] << 8) | resp[3]

    def default_mem_chunk_size(self) -> int:
        """Select the optimal ``0xA8 READ_MEM`` chunk size for the active transport."""
        info = getattr(self.transport, "info", None)
        max_pdu = getattr(info, "max_pdu_size", None)
        if isinstance(max_pdu, int) and max_pdu >= 8:
            return max(1, min(EEP_MEM_READ_MAX, max_pdu - 2))
        return EEP_MEM_SW_CHUNK_DEFAULT

    def read_mem_chunk(self, addr: int, length: int) -> bytes:
        """Read ``1..496`` bytes of internal ROM via ``0xA8 READ_MEM`` (SF or ISO-TP MF)."""
        if not (1 <= length <= EEP_MEM_READ_MAX):
            raise ValueError(f"READ_MEM chunk length must be 1..{EEP_MEM_READ_MAX}, got {length}")
        if addr < 0 or addr + length > EEP_MEM_MAX_END:
            raise ValueError(
                f"READ_MEM range [0x{addr:06X}, 0x{addr + length:06X}) exceeds 0x{EEP_MEM_MAX_END:06X}"
            )
        req = bytes(
            (
                EEP_CMD_READ_MEM,
                (addr >> 16) & 0xFF,
                (addr >> 8) & 0xFF,
                addr & 0xFF,
                (length >> 8) & 0xFF,
                length & 0xFF,
            )
        )
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.request(req)
                if len(resp) != 2 + length or resp[1] != 0:
                    raise EepKernelError(
                        f"malformed READ_MEM response at 0x{addr:06X} (got {len(resp)} B, expected {2 + length} B)"
                    )
                return resp[2:]
            except TransportDisconnectedError:
                raise
            except (TransportTimeoutError, TransportError) as exc:
                last_err = exc
                if attempt >= self.max_retries:
                    break
                log.warning(
                    "ROM READ_MEM retry %d/%d at 0x%06X (%d B): %s",
                    attempt + 1,
                    self.max_retries,
                    addr,
                    length,
                    exc,
                )
                self.flush()
        raise EepKernelError(f"READ_MEM failed at 0x{addr:06X}: {last_err}") from last_err

    def crc16_mem(self, addr: int, length: int) -> int:
        """Compute reflected CRC-16-CCITT over internal ROM ``[addr, addr + length)`` via ``0xA9``."""
        if length < 1 or addr < 0 or addr + length > EEP_MEM_MAX_END:
            raise ValueError(f"invalid CRC16_MEM range [0x{addr:06X}, 0x{addr + length:06X})")
        req = bytes(
            (
                EEP_CMD_CRC16_MEM,
                (addr >> 16) & 0xFF,
                (addr >> 8) & 0xFF,
                addr & 0xFF,
                (length >> 16) & 0xFF,
                (length >> 8) & 0xFF,
                length & 0xFF,
            )
        )
        # 1.5 MiB CRC-16 at 80 MHz takes ~1.5-2.0 s on SH7059; give ample timeout slack.
        resp = self.request(req, timeout_s=max(self.timeout_s, 10.0))
        if len(resp) < 4 or resp[1] != 0:
            raise EepKernelError(f"malformed CRC16_MEM response: {resp.hex()}")
        return (resp[2] << 8) | resp[3]

    def read_flash(
        self,
        rom_size: int,
        *,
        start_addr: int = 0,
        chunk_size: int | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> FlashReadReport:
        """Read ``rom_size`` bytes of internal ROM via ISO-TP MF ``0xA8`` and verify full CRC-16 via ``0xA9``."""
        if rom_size < 1 or start_addr < 0 or start_addr + rom_size > EEP_MEM_MAX_END:
            raise ValueError(
                f"invalid ROM read range [0x{start_addr:06X}, 0x{start_addr + rom_size:06X})"
            )
        eff_chunk = self.default_mem_chunk_size() if chunk_size is None else int(chunk_size)
        if not (1 <= eff_chunk <= EEP_MEM_READ_MAX):
            raise ValueError(f"chunk_size must be 1..{EEP_MEM_READ_MAX}, got {eff_chunk}")
        info = getattr(self.transport, "info", None)
        max_pdu = getattr(info, "max_pdu_size", None)
        if isinstance(max_pdu, int) and max_pdu >= 8:
            eff_chunk = min(eff_chunk, max_pdu - 2)

        t0 = self._clock()
        log.info(
            "Starting fast RAM-kernel ROM read: 0x%06X..0x%06X (%d B, chunk=%d B)",
            start_addr,
            start_addr + rom_size,
            rom_size,
            eff_chunk,
        )
        out = bytearray(rom_size)
        done = 0
        while done < rom_size:
            if cancel_check is not None and cancel_check():
                raise FlashCancelledError(f"ROM read cancelled at 0x{start_addr + done:06X}")
            step = min(eff_chunk, rom_size - done)
            addr = start_addr + done
            out[done : done + step] = self.read_mem_chunk(addr, step)
            done += step
            if on_progress is not None:
                on_progress(done, rom_size, f"Reading ROM 0x{addr:06X}")

        data = bytes(out)
        if on_progress is not None:
            on_progress(rom_size, rom_size, "Verifying ROM CRC-16...")
        crc_host = crc16_ccitt_reflected(data)
        crc_ecu = self.crc16_mem(start_addr, rom_size)
        if crc_host != crc_ecu:
            log.error("RAM-kernel ROM read CRC-16 mismatch: host=0x%04X ecu=0x%04X", crc_host, crc_ecu)
            raise EepKernelError(
                f"RAM-kernel ROM read CRC-16 mismatch: host=0x{crc_host:04X} != ecu=0x{crc_ecu:04X}"
            )
        elapsed_s = max(0.0, self._clock() - t0)
        sha = hashlib.sha256(data).hexdigest()
        rate_kib = (rom_size / 1024.0) / max(elapsed_s, 1e-6)
        log.info(
            "RAM-kernel ROM read complete: %d B, CRC16=0x%04X, sha256=%s (%.2fs, %.1f KiB/s)",
            len(data),
            crc_ecu,
            sha[:12],
            elapsed_s,
            rate_kib,
        )
        return FlashReadReport(
            data=data,
            sha256=sha,
            crc16_host=crc_host,
            crc16_ecu=crc_ecu,
            elapsed_s=elapsed_s,
            chunk_size=eff_chunk,
        )

    def read_all(
        self,
        *,
        on_progress: ProgressCallback | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> EepReadReport:
        t0 = self._clock()
        log.info("Starting EEPROM read (%d B)", EEP_TOTAL_SIZE)
        out = bytearray()
        addr = 0
        while addr < EEP_TOTAL_SIZE:
            if cancel_check is not None and cancel_check():
                raise FlashCancelledError(f"EEPROM read cancelled at 0x{addr:04X}")
            step = min(EEP_READ_CHUNK_MAX, EEP_TOTAL_SIZE - addr)
            out.extend(self.read_chunk(addr, step))
            addr += step
            log.debug("EEPROM read 0x%04X/%04X", addr, EEP_TOTAL_SIZE)
            if on_progress is not None:
                on_progress(addr, EEP_TOTAL_SIZE, f"Reading EEPROM 0x{addr:04X}/{EEP_TOTAL_SIZE:04X}")
        data = bytes(out)
        crc_host = crc16_ccitt_reflected(data)
        crc_ecu = self.crc16_range(0, EEP_TOTAL_SIZE)
        if crc_host != crc_ecu:
            log.error("EEPROM read CRC-16 mismatch: host=0x%04X ecu=0x%04X", crc_host, crc_ecu)
            raise EepKernelError(
                f"EEPROM read CRC-16 mismatch: host=0x{crc_host:04X} != ecu=0x{crc_ecu:04X}"
            )
        elapsed_s = max(0.0, self._clock() - t0)
        sha = hashlib.sha256(data).hexdigest()
        log.info(
            "EEPROM read complete: %d B, CRC16=0x%04X, sha256=%s (%.2fs)",
            len(data),
            crc_ecu,
            sha[:12],
            elapsed_s,
        )
        return EepReadReport(
            data=data,
            sha256=sha,
            crc16_host=crc_host,
            crc16_ecu=crc_ecu,
            elapsed_s=elapsed_s,
        )

    def arm_write(self, *, enable: bool) -> bool:
        if enable:
            req = bytes((EEP_CMD_ARM_WRITE, 0x01, ord("W"), ord("R"), ord("E"), ord("N"), 0x5A))
        else:
            req = bytes((EEP_CMD_ARM_WRITE, 0x00))
        resp = self.request(req)
        if len(resp) < 3 or resp[1] != 0:
            raise EepKernelError(f"malformed ARM_WRITE response: {resp.hex()}")
        return bool(resp[2])

    def stage_page(self, data: bytes | bytearray) -> None:
        raw = bytes(data)
        if not (1 <= len(raw) <= EEP_PAGE_SIZE):
            raise ValueError(f"page length must be 1..{EEP_PAGE_SIZE}, got {len(raw)}")
        off = 0
        while off < len(raw):
            step = min(EEP_STAGE_CHUNK_MAX, len(raw) - off)
            chunk = raw[off : off + step]
            req = bytes((EEP_CMD_STAGE_PAGE, off, step)) + chunk
            last_err: Exception | None = None
            for attempt in range(self.max_retries + 1):
                try:
                    resp = self.request(req)
                    if len(resp) < 4 or resp[1] != 0 or resp[2] != off or resp[3] != step:
                        raise EepKernelError(f"malformed STAGE_PAGE response at off={off}: {resp.hex()}")
                    last_err = None
                    break
                except TransportTimeoutError as exc:
                    last_err = exc
                    if attempt >= self.max_retries:
                        break
                    self.flush()
            if last_err is not None:
                raise EepKernelError(f"STAGE_PAGE failed at off={off}: {last_err}") from last_err
            off += step

    def commit_page(self, addr: int, data: bytes | bytearray) -> int:
        raw = bytes(data)
        length = len(raw)
        if not (1 <= length <= EEP_PAGE_SIZE):
            raise ValueError(f"commit length must be 1..{EEP_PAGE_SIZE}, got {length}")
        if addr < 0 or addr + length > EEP_TOTAL_SIZE or (addr & (EEP_PAGE_SIZE - 1)) + length > EEP_PAGE_SIZE:
            raise ValueError(f"commit [0x{addr:04X}, +0x{length:X}) violates 32-byte page boundary")
        crc = compute_commit_crc16(addr, raw)
        req = struct.pack(">BBHH", EEP_CMD_COMMIT_PAGE, length, addr, crc)
        resp = self.request(req, timeout_s=max(self.timeout_s, 3.0))
        if (
            len(resp) < 6
            or resp[1] != 0
            or ((resp[2] << 8) | resp[3]) != addr
            or resp[4] != length
        ):
            raise EepKernelError(f"malformed COMMIT_PAGE response at 0x{addr:04X}: {resp.hex()}")
        return resp[5]

    def write_image(
        self,
        image: bytes | bytearray,
        *,
        current_image: bytes | bytearray | None = None,
        only_changed_pages: bool = True,
        on_progress: ProgressCallback | None = None,
    ) -> EepWriteReport:
        """Write a 4096-byte EEPROM image page-by-page with immediate read-back and full CRC-16 verify."""
        target = bytes(image)
        if len(target) != EEP_TOTAL_SIZE:
            raise ValueError(f"EEPROM image must be exactly {EEP_TOTAL_SIZE} bytes, got {len(target)}")
        t0 = self._clock()
        baseline: bytes | None = None
        if current_image is not None:
            baseline = bytes(current_image)
            if len(baseline) != EEP_TOTAL_SIZE:
                raise ValueError(f"current_image must be {EEP_TOTAL_SIZE} bytes, got {len(baseline)}")
        elif only_changed_pages:
            baseline = self.read_all().data

        pages_written = 0
        pages_skipped = 0
        bytes_written = 0
        log.info("Starting EEPROM write (%d B, only_changed=%s)", EEP_TOTAL_SIZE, only_changed_pages)

        armed = self.arm_write(enable=True)
        if not armed:
            raise EepKernelError("failed to arm EEPROM write gate")
        try:
            for page_addr in range(0, EEP_TOTAL_SIZE, EEP_PAGE_SIZE):
                page = target[page_addr : page_addr + EEP_PAGE_SIZE]
                if only_changed_pages and baseline is not None:
                    if baseline[page_addr : page_addr + EEP_PAGE_SIZE] == page:
                        pages_skipped += 1
                        if on_progress is not None:
                            on_progress(
                                page_addr + EEP_PAGE_SIZE,
                                EEP_TOTAL_SIZE,
                                f"Skipping unchanged page 0x{page_addr:04X}",
                            )
                        continue
                self.stage_page(page)
                self.commit_page(page_addr, page)
                pages_written += 1
                bytes_written += EEP_PAGE_SIZE
                log.debug("EEPROM committed & verified page 0x%04X", page_addr)
                if on_progress is not None:
                    on_progress(
                        page_addr + EEP_PAGE_SIZE,
                        EEP_TOTAL_SIZE,
                        f"Wrote & verified page 0x{page_addr:04X}",
                    )
        finally:
            try:
                self.arm_write(enable=False)
            except (EepKernelError, TransportError):
                pass

        want_crc = crc16_ccitt_reflected(target)
        got_crc = self.crc16_range(0, EEP_TOTAL_SIZE)
        if got_crc != want_crc:
            log.error("Post-write EEPROM CRC-16 mismatch: ecu=0x%04X want=0x%04X", got_crc, want_crc)
            raise EepKernelError(
                f"post-write full EEPROM CRC-16 mismatch: ecu=0x{got_crc:04X} != expected=0x{want_crc:04X}"
            )
        elapsed_s = max(0.0, self._clock() - t0)
        sha = hashlib.sha256(target).hexdigest()
        log.info(
            "EEPROM write complete: %d page(s) written, %d skipped, %d B, CRC16=0x%04X, sha256=%s (%.2fs)",
            pages_written,
            pages_skipped,
            bytes_written,
            got_crc,
            sha[:12],
            elapsed_s,
        )
        return EepWriteReport(
            pages_written=pages_written,
            pages_skipped=pages_skipped,
            bytes_written=bytes_written,
            sha256=sha,
            crc16_ecu=got_crc,
            elapsed_s=elapsed_s,
        )

    def reboot(self) -> None:
        log.info("Sending EEPROM RAM-kernel WDT reboot (0xA7)")
        resp = self.request(bytes((EEP_CMD_REBOOT, 0x5A, 0xA5)))
        if len(resp) < 2 or resp[1] != 0:
            raise EepKernelError(f"malformed REBOOT response: {resp.hex()}")


def load_default_eep_kernel_image() -> bytes:
    """Return the built-in sh-elf-run verified 0xFFFF8500 Serial EEPROM RAM-kernel image."""
    raw = bytes(EEP_KERNEL_10FA_BYTES)
    ok, entry = verify_ram_kernel_image(raw)
    if not ok or entry != EEP_KERNEL_10FA_ENTRY or hashlib.sha256(raw).hexdigest() != EEP_KERNEL_10FA_SHA256:
        raise EepKernelError("built-in EEPROM RAM-kernel payload failed integrity verification")
    return raw


def _load_kernel_binary(path: Path | None) -> bytes:
    if path is None:
        return load_default_eep_kernel_image()
    raw = path.read_bytes()
    ok, _ = verify_ram_kernel_image(raw)
    if not ok:
        raise EepKernelError(f"RAM-kernel image {path} failed length/RIPEMD-160 verification")
    return raw


@contextmanager
def _open_eep_kernel_session(
    flasher: HitachiCanFlasher,
    *,
    kernel_image: bytes | bytearray | None = None,
    a_val: int | None = None,
    c_val: int | None = None,
    ident: EcuIdentity | None = None,
    _engine_checked: bool = False,
    check_write_voltage: bool = False,
    progress_total: int = EEP_TOTAL_SIZE,
    read_sr_on_open: bool = True,
    on_progress: ProgressCallback | None = None,
    on_reboot_stage: Callable[[], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    auto_reboot: bool = True,
    reboot_on_cancel: bool = False,
    reboot_on_error: bool = False,
    verify_reboot: bool = True,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Iterator[tuple[EepKernelClient, EepKernelInfo, EepStatusReg | None, EcuIdentity | None]]:
    """Attach to or upload the 10 FA RAM-kernel, yield an active client, and optionally reboot.

    WDT reboot (``0xA7``) is never issued on errors so the RAM-kernel remains active
    for inspection, retry, or rollback.
    """
    kernel = bytes(kernel_image) if kernel_image is not None else load_default_eep_kernel_image()
    ok, _ = verify_ram_kernel_image(kernel)
    if not ok:
        raise EepKernelError("EEPROM RAM-kernel image failed length/RIPEMD-160 verification")
    if cancel_check is not None and cancel_check():
        raise FlashCancelledError("RAM-kernel operation cancelled before ECU identification")

    eff_clock = clock if clock is not None else flasher._clock
    eff_sleep = sleep if sleep is not None else flasher._sleep
    pre_ident: EcuIdentity | None = ident

    # Check passive CAN 0x180 ONCE before PING/identify so flush/10 FB -> 0x23 are
    # never entered on a running engine.
    if not _engine_checked:
        flasher._check_engine_off(check_passive=True, query_sid22=False)

    # Reuse an already-running RAM-kernel only when the caller did not already
    # identify an active CAN Application / bootloader session.
    active_info: EepKernelInfo | None = None
    if pre_ident is None:
        probe_client = EepKernelClient(
            flasher.transport, timeout_s=0.15, max_retries=1, clock=eff_clock
        )
        probe_client.flush()
        try:
            cand = probe_client.ping(timeout_s=0.15)
            if cand.sci2_ready:
                active_info = cand
        except (EepKernelError, TransportError):
            active_info = None

    if active_info is not None:
        log.info("Reusing active RAM-kernel v%d.%d", active_info.ver_major, active_info.ver_minor)
        if on_progress is not None:
            on_progress(
                0,
                progress_total,
                f"Reusing active RAM-kernel v{active_info.ver_major}.{active_info.ver_minor}...",
            )
        client = EepKernelClient(flasher.transport, clock=eff_clock)
        info = active_info
    else:
        if a_val is None or c_val is None:
            if pre_ident is None:
                if on_progress is not None:
                    on_progress(0, progress_total, "Identifying ECU for 10 FA RAM-kernel...")
                pre_ident = flasher.identify(
                    abort_if_engine_running=flasher.config.check_engine_off,
                )
            if check_write_voltage:
                flasher._check_battery_voltage_for_write(pre_ident.battery_voltage_v)
            eff_a = pre_ident.sec27_a_6f2e if pre_ident.sec27_a_6f2e is not None else 0xFFFF
            eff_c = pre_ident.sec27_c_fa if pre_ident.sec27_c_fa is not None else 0xFFFF
        else:
            if not _engine_checked:
                flasher._check_engine_off(check_passive=False, query_sid22=True)
            eff_a = int(a_val) & 0xFFFF
            eff_c = int(c_val) & 0xFFFF

        if cancel_check is not None and cancel_check():
            raise FlashCancelledError("RAM-kernel operation cancelled before upload")
        if on_progress is not None:
            on_progress(0, progress_total, "Uploading RAM-kernel (10 FA)...")
        try:
            flasher.upload_ram_kernel(
                kernel,
                a_val=eff_a,
                c_val=eff_c,
                on_progress=(
                    (lambda d, t, msg: on_progress(0, progress_total, f"{msg} ({d}/{t} B)"))
                    if on_progress is not None
                    else None
                ),
                cancel_check=cancel_check,
                ident=pre_ident,
                _engine_checked=True,
            )
        except (FlashCancelledError, FlashSafetyViolationError, TransportDisconnectedError):
            raise
        except (FlashProtocolError, TransportError) as exc:
            # Guard against an ambiguous failure after 31 82 actually launched the
            # RAM-kernel (e.g. dropped 71 82 02 frame): probe PING briefly and reboot
            # cleanly if the kernel is running so the ECU is never stranded.
            if not (isinstance(exc, FlashNegativeResponseError) and exc.sid in (0x10, 0x27, 0x34)):
                probe = EepKernelClient(flasher.transport, timeout_s=0.15, max_retries=0, clock=eff_clock)
                probe.flush()
                try:
                    probe.ping(timeout_s=0.15)
                except (EepKernelError, TransportError):
                    pass
                else:
                    try:
                        probe.reboot()
                    except Exception:
                        pass
                    raise EepKernelError(
                        f"10 FA RAM-kernel launched despite upload error ({exc}); rebooted ECU via WDT"
                    ) from exc
            raise RamKernelUnavailableError(
                f"10 FA RAM-kernel upload/entry unavailable: {exc}",
                needs_reset_delay=True,
            ) from exc

        eff_sleep(0.05)
        client = EepKernelClient(flasher.transport, clock=eff_clock)
        client.flush()
        info = client.ping()
        if not info.sci2_ready:
            raise EepKernelError("RAM-kernel reported sci2_ready=False")

    completed_ok = False
    cancelled_cleanly = False
    reboot_on_unavailable = False
    disconnected = False
    try:
        sr = client.read_status_register() if read_sr_on_open else None
        yield client, info, sr, pre_ident
        completed_ok = True
    except FlashCancelledError:
        cancelled_cleanly = True
        raise
    except RamKernelUnavailableError:
        reboot_on_unavailable = True
        raise
    except TransportDisconnectedError:
        disconnected = True
        raise
    finally:
        should_reboot = auto_reboot and not disconnected and (
            completed_ok
            or (cancelled_cleanly and reboot_on_cancel)
            or reboot_on_unavailable
            or (reboot_on_error and not completed_ok and not cancelled_cleanly)
        )
        if should_reboot:
            if on_reboot_stage is not None:
                on_reboot_stage()
            if on_progress is not None:
                on_progress(progress_total, progress_total, "Rebooting ECU via WDT (0xA7)...")
            try:
                client.reboot()
            except Exception:
                pass

    if completed_ok and auto_reboot and verify_reboot:
        eff_sleep(max(0.0, float(flasher.config.post_reset_delay_s)))
        flasher.transport.flush()
        post = flasher.identify()
        was_in_bootloader = bool(pre_ident is not None and pre_ident.in_bootloader)
        if post.in_bootloader and not was_in_bootloader:
            raise EepKernelError("ECU reported in_bootloader=True after RAM-kernel reboot")


def reboot_eeprom_kernel(
    flasher: HitachiCanFlasher,
    *,
    verify_reboot: bool = True,
    on_progress: ProgressCallback | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[str, EcuIdentity | None]:
    """Send WDT reboot to an active EEPROM RAM-kernel (0xA7) or exit bootloader (10 81).

    Returns ``(method, post_identity)`` where ``method`` is ``"ram_kernel_wdt"`` or
    ``"session_1081"``.
    """
    eff_clock = clock if clock is not None else flasher._clock
    eff_sleep = sleep if sleep is not None else flasher._sleep
    probe = EepKernelClient(flasher.transport, timeout_s=0.25, max_retries=1, clock=eff_clock)
    probe.flush()
    in_kernel = False
    try:
        probe.ping(timeout_s=0.25)
        in_kernel = True
    except (EepKernelError, TransportError):
        in_kernel = False

    if in_kernel:
        if on_progress is not None:
            on_progress(0, 1, "Sending WDT reboot (0xA7) to EEPROM RAM-kernel...")
        client = EepKernelClient(flasher.transport, clock=eff_clock)
        client.reboot()
        method = "ram_kernel_wdt"
    else:
        if on_progress is not None:
            on_progress(0, 1, "Sending default session / ECU reset (10 81)...")
        flasher._enter_session(0x81)
        method = "session_1081"

    post: EcuIdentity | None = None
    if verify_reboot:
        eff_sleep(max(0.0, float(flasher.config.post_reset_delay_s)))
        flasher.transport.flush()
        post = flasher.identify()
    if on_progress is not None:
        on_progress(1, 1, "ECU reboot complete.")
    return method, post


def run_eeprom_kernel_read(
    flasher: HitachiCanFlasher,
    *,
    kernel_image: bytes | bytearray | None = None,
    a_val: int | None = None,
    c_val: int | None = None,
    on_progress: ProgressCallback | None = None,
    cancel_check: Callable[[], bool] | None = None,
    auto_reboot: bool = True,
    verify_reboot: bool = True,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> EepReadReport:
    """Attach/upload the 10 FA EEPROM RAM-kernel, read & CRC-verify all 4 KiB, and optionally reboot."""
    with _open_eep_kernel_session(
        flasher,
        kernel_image=kernel_image,
        a_val=a_val,
        c_val=c_val,
        on_progress=on_progress,
        cancel_check=cancel_check,
        auto_reboot=auto_reboot,
        reboot_on_cancel=True,
        reboot_on_error=True,
        verify_reboot=verify_reboot,
        clock=clock,
        sleep=sleep,
    ) as (client, _info, _sr, _ident):
        return client.read_all(on_progress=on_progress, cancel_check=cancel_check)


def run_flash_kernel_read(
    flasher: HitachiCanFlasher,
    *,
    rom_size: int | None = None,
    kernel_image: bytes | bytearray | None = None,
    a_val: int | None = None,
    c_val: int | None = None,
    ident: EcuIdentity | None = None,
    _engine_checked: bool = False,
    chunk_size: int | None = None,
    on_progress: ProgressCallback | None = None,
    cancel_check: Callable[[], bool] | None = None,
    auto_reboot: bool = True,
    verify_reboot: bool = True,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> FlashReadReport:
    """Attach/upload the 10 FA RAM-kernel v1.1, fast-read & CRC-verify internal ROM, and reboot."""
    eff_total = rom_size if (rom_size is not None and rom_size > 0) else (
        ident.rom_size if (ident is not None and ident.rom_size > 0) else 0x100000
    )
    with _open_eep_kernel_session(
        flasher,
        kernel_image=kernel_image,
        a_val=a_val,
        c_val=c_val,
        ident=ident,
        _engine_checked=_engine_checked,
        progress_total=eff_total,
        read_sr_on_open=False,
        on_progress=on_progress,
        cancel_check=cancel_check,
        auto_reboot=auto_reboot,
        reboot_on_cancel=True,
        reboot_on_error=True,
        verify_reboot=verify_reboot,
        clock=clock,
        sleep=sleep,
    ) as (client, info, _sr, pre_ident):
        if not info.mem_read_mf:
            raise RamKernelUnavailableError(
                f"RAM-kernel v{info.ver_major}.{info.ver_minor} does not advertise fast ROM read (flags=0x{info.flags:02X})",
                needs_reset_delay=True,
            )
        target_size = rom_size
        if target_size is None or target_size <= 0:
            if pre_ident is not None and pre_ident.rom_size > 0:
                target_size = pre_ident.rom_size
            else:
                raise EepKernelError(
                    "rom_size could not be determined for RAM-kernel flash read"
                )
        return client.read_flash(
            target_size,
            chunk_size=chunk_size,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )


def run_eeprom_kernel_write(
    flasher: HitachiCanFlasher,
    target_image: bytes | bytearray,
    *,
    kernel_image: bytes | bytearray | None = None,
    backup_path: Path | str | None = None,
    a_val: int | None = None,
    c_val: int | None = None,
    only_changed_pages: bool = True,
    on_progress: ProgressCallback | None = None,
    on_stage: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    auto_reboot: bool = True,
    verify_reboot: bool = True,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[EepWriteReport, EepReadReport, Path | None]:
    """Fail-closed 4 KiB Serial EEPROM write via 10 FA RAM-kernel with mandatory pre-write backup.

    Returns ``(write_report, pre_write_backup_report, saved_backup_path)``.
    WDT reboot is never triggered if an error occurs during write.
    """
    target = bytes(target_image)
    if len(target) != EEP_TOTAL_SIZE:
        raise ValueError(f"EEPROM image must be exactly {EEP_TOTAL_SIZE} bytes, got {len(target)}")
    bkp_dest = Path(backup_path) if backup_path is not None else None
    if bkp_dest is not None and (bkp_dest.exists() or bkp_dest.is_symlink()):
        raise FileExistsError(f"backup destination already exists: {bkp_dest}")

    if on_stage is not None:
        on_stage("preflight")
    with _open_eep_kernel_session(
        flasher,
        kernel_image=kernel_image,
        a_val=a_val,
        c_val=c_val,
        check_write_voltage=True,
        on_progress=on_progress,
        on_reboot_stage=(lambda: on_stage("verifying")) if on_stage is not None else None,
        cancel_check=cancel_check,
        auto_reboot=auto_reboot,
        reboot_on_cancel=True,
        reboot_on_error=False,
        verify_reboot=verify_reboot,
        clock=clock,
        sleep=sleep,
    ) as (client, _info, sr, _ident):
        if sr is not None and sr.wip:
            raise EepKernelError(f"M95320 EEPROM busy before write (SR=0x{sr.sr:02X})")

        if on_stage is not None:
            on_stage("backup")
        cur_report = client.read_all(
            on_progress=(
                (lambda d, t, msg: on_progress(d, t, f"Backing up current EEPROM ({d}/{t} B)"))
                if on_progress is not None
                else None
            ),
            cancel_check=cancel_check,
        )
        saved_backup: Path | None = None
        if bkp_dest is not None:
            saved_backup, _ = save_atomic_backup(cur_report.data, bkp_dest, overwrite=False)

        if cancel_check is not None and cancel_check():
            raise FlashCancelledError("EEPROM write cancelled after backup before modifying EEPROM")

        if on_stage is not None:
            on_stage("writing")
        write_report = client.write_image(
            target,
            current_image=cur_report.data,
            only_changed_pages=only_changed_pages,
            on_progress=on_progress,
        )
        return write_report, cur_report, saved_backup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--interface",
        default="gs_usb",
        help="CAN interface: gs_usb (auto hw ISO-TP + sw fallback), candlelight-isotp, pcan, socketcan",
    )
    parser.add_argument("--channel", default="0", help="CAN channel (e.g. 0 for gs_usb, PCAN_USBBUS1 for pcan)")
    parser.add_argument("--bitrate", type=int, default=500_000, help="CAN bitrate (default: 500000)")
    parser.add_argument(
        "--no-hw-isotp",
        action="store_true",
        help="Disable candleLight hardware ISO-TP auto-detection and force software ISO-TP",
    )
    parser.add_argument(
        "--kernel",
        type=Path,
        default=None,
        help="Optional override path to framed 0xFFFF8500 RAM-kernel binary (default: built-in verified image)",
    )
    parser.add_argument(
        "--reference-rom",
        type=Path,
        default=None,
        help="Optional local stock ROM to extract 27 FA/FB security params without pre-identify",
    )
    parser.add_argument("--no-verify-reboot", action="store_true", help="Skip post-reboot ident check")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("probe", help="Read-only launch, PING, READ_SR, full CRC-16, and clean reboot")
    sub.add_parser("reboot", help="Send 0xA7 REBOOT directly to an already-running EEPROM RAM-kernel")

    p_read = sub.add_parser("read", help="Read-only full 4 KiB EEPROM dump via RAM-kernel")
    p_read.add_argument("-o", "--output", type=Path, required=True, help="Output 4 KiB EEPROM dump path")
    p_read.add_argument(
        "--compare",
        type=Path,
        default=None,
        help="Optional reference 4 KiB EEPROM dump (e.g. from 10 FB -> 0x23) for byte-for-byte parity check",
    )

    p_write = sub.add_parser("write", help="Write-gated 4 KiB EEPROM restore via RAM-kernel")
    p_write.add_argument("input", type=Path, help="Input 4 KiB EEPROM image to write")
    p_write.add_argument("--backup", type=Path, required=True, help="Path to save pre-write backup of current EEPROM")
    p_write.add_argument("--allow-write", action="store_true", help="Explicitly confirm EEPROM write")
    p_write.add_argument("--force-all-pages", action="store_true", help="Write all 128 pages even if unchanged")

    args = parser.parse_args(argv)

    # Local fail-closed preflight checks before touching the CAN bus or ECU.
    kernel_bytes: bytes | None = None
    ref_sec27: tuple[int, int] | None = None
    compare_bytes: bytes | None = None
    target_bytes: bytes | None = None

    if args.command == "write":
        if not args.allow_write:
            print("Refusing EEPROM write without --allow-write.", file=sys.stderr)
            return 2
        if not args.input.is_file():
            print(f"Input file not found: {args.input}", file=sys.stderr)
            return 2
        target_bytes = args.input.read_bytes()
        if len(target_bytes) != EEP_TOTAL_SIZE:
            print(f"Input {args.input} must be {EEP_TOTAL_SIZE} bytes, got {len(target_bytes)}", file=sys.stderr)
            return 2
        if args.backup.exists() or args.backup.is_symlink():
            print(f"Refusing to overwrite existing backup path: {args.backup}", file=sys.stderr)
            return 2

    if args.command == "read" and args.compare is not None:
        if not args.compare.is_file():
            print(f"Compare file not found: {args.compare}", file=sys.stderr)
            return 2
        compare_bytes = args.compare.read_bytes()
        if len(compare_bytes) != EEP_TOTAL_SIZE:
            print(f"Compare file {args.compare} must be {EEP_TOTAL_SIZE} bytes, got {len(compare_bytes)}", file=sys.stderr)
            return 2

    if args.command != "reboot":
        if args.kernel is not None and not args.kernel.is_file():
            print(f"RAM-kernel file not found: {args.kernel}", file=sys.stderr)
            return 2
        kernel_bytes = _load_kernel_binary(args.kernel)
        if args.reference_rom is not None:
            if not args.reference_rom.is_file():
                print(f"Reference ROM file not found: {args.reference_rom}", file=sys.stderr)
                return 2
            _, a_val, c_fa, _ = extract_rom_security_params(args.reference_rom.read_bytes())
            ref_sec27 = (a_val, c_fa)

    # Auto-detect hardware ISO-TP on gs_usb (falling back seamlessly to software ISO-TP).
    transport, owner = open_python_can_transport(
        interface=args.interface,
        channel=args.channel,
        bitrate=args.bitrate,
        auto_hw_isotp=not args.no_hw_isotp,
    )
    try:
        transport_kind = type(transport).__name__
        flasher = HitachiCanFlasher(transport, config=HitachiFlasherConfig())

        if args.command == "reboot":
            client = EepKernelClient(transport)
            client.flush()
            print(f"Transport={transport_kind} | Sending 0xA7 REBOOT to running RAM-kernel...")
            client.reboot()
            if not args.no_verify_reboot:
                time.sleep(0.6)
                transport.flush()
                post = flasher.identify()
                print(
                    f"Post-reboot ECU online: rom_id={post.rom_id!r} mcu={post.mcu!r} "
                    f"in_bootloader={post.in_bootloader} vbat={post.battery_voltage_v}"
                )
                if post.in_bootloader:
                    print("WARNING: ECU reported in_bootloader=True after reboot", file=sys.stderr)
                    return 1
            return 0

        assert kernel_bytes is not None
        a_arg = ref_sec27[0] if ref_sec27 is not None else None
        c_arg = ref_sec27[1] if ref_sec27 is not None else None
        print(f"Transport={transport_kind} | Launching 10 FA RAM-kernel ({len(kernel_bytes)} bytes)...")
        with _open_eep_kernel_session(
            flasher,
            kernel_image=kernel_bytes,
            a_val=a_arg,
            c_val=c_arg,
            check_write_voltage=(args.command == "write"),
            verify_reboot=not args.no_verify_reboot,
        ) as (client, info, sr, _pre_ident):
            print(
                f"Kernel PING OK: v{info.ver_major}.{info.ver_minor} "
                f"sci2_ready={info.sci2_ready} write_armed={info.write_armed} | "
                f"M95320 SR=0x{sr.sr:02X} (wip={sr.wip} wel={sr.wel} bp={sr.bp}) "
                f"PCDR=0x{sr.pcdr:04X} SSR2=0x{sr.ssr2:02X}"
            )
            if args.command == "probe":
                crc = client.crc16_range(0, EEP_TOTAL_SIZE)
                print(f"Full 4 KiB EEPROM CRC-16 = 0x{crc:04X}")

            elif args.command == "read":
                rep = client.read_all()
                saved_path, sha = save_atomic_backup(rep.data, args.output, overwrite=True)
                print(
                    f"Read 4096 bytes in {rep.elapsed_s:.2f}s -> {saved_path} "
                    f"(sha256={sha}, crc16=0x{rep.crc16_ecu:04X})"
                )
                if compare_bytes is not None:
                    if compare_bytes != rep.data:
                        diffs = [i for i in range(EEP_TOTAL_SIZE) if compare_bytes[i] != rep.data[i]]
                        print(
                            f"PARITY MISMATCH vs {args.compare}: "
                            f"{len(diffs)} differing bytes (first offsets: {diffs[:10]})",
                            file=sys.stderr,
                        )
                        return 1
                    print(f"PARITY MATCH: byte-for-byte identical to {args.compare} (sha256={sha})")

            elif args.command == "write":
                assert target_bytes is not None
                if sr.wip:
                    raise EepKernelError(f"M95320 EEPROM busy before write (SR=0x{sr.sr:02X})")
                cur = client.read_all()
                bkp_path, bkp_sha = save_atomic_backup(cur.data, args.backup, overwrite=False)
                print(f"Saved pre-write backup -> {bkp_path} (sha256={bkp_sha}, crc16=0x{cur.crc16_ecu:04X})")
                wrep = client.write_image(
                    target_bytes,
                    current_image=cur.data,
                    only_changed_pages=not args.force_all_pages,
                )
                print(
                    f"EEPROM write complete in {wrep.elapsed_s:.2f}s: "
                    f"pages_written={wrep.pages_written} pages_skipped={wrep.pages_skipped} "
                    f"sha256={wrep.sha256} crc16=0x{wrep.crc16_ecu:04X}"
                )
        return 0
    finally:
        close = getattr(owner, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    raise SystemExit(main())
