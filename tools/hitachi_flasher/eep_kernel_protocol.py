"""Wire protocol, data types, and transport-agnostic client for SH7058/SH7059 EEPROM RAM-kernel."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass

from tools.hitachi_flasher.crypto import crc16_ccitt_reflected
from tools.hitachi_flasher.isotp import (
    PduTransport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
)
from tools.hitachi_flasher.protocol import FlashCancelledError

log = logging.getLogger("hitachi_flasher.eep_kernel")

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
    """Raised when ``10 FA`` RAM-kernel entry is rejected before launch (fall back to ``0x23``)."""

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
            f"EEPROM kernel error for cmd 0x{self.cmd:02X}: "
            f"{name} (0x{self.err_code:02X}, pdu={self.raw.hex()})"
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
                f"unexpected response for cmd 0x{cmd:02X}: "
                f"expected 0x{pos_id:02X}, got {resp.hex()}"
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
            raise ValueError(
                f"read range [0x{addr:04X}, 0x{addr + length:04X}) exceeds {EEP_TOTAL_SIZE}"
            )
        req = struct.pack(">BBH", EEP_CMD_READ_CHUNK, length, addr)
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.request(req)
                if len(resp) < 2 + length or resp[1] != length:
                    raise EepKernelError(
                        f"malformed READ_CHUNK response at 0x{addr:04X}: {resp.hex()}"
                    )
                return resp[2 : 2 + length]
            except TransportTimeoutError as exc:
                last_err = exc
                if attempt >= self.max_retries:
                    break
                log.warning(
                    "EEPROM READ_CHUNK timeout retry %d/%d at 0x%04X",
                    attempt + 1,
                    self.max_retries,
                    addr,
                )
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
                f"READ_MEM range [0x{addr:06X}, 0x{addr + length:06X}) "
                f"exceeds 0x{EEP_MEM_MAX_END:06X}"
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
                        f"malformed READ_MEM response at 0x{addr:06X} "
                        f"(got {len(resp)} B, expected {2 + length} B)"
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
        """Compute reflected CRC-16-CCITT over ROM ``[addr, addr + length)`` via ``0xA9``."""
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
        """Read ``rom_size`` bytes of ROM via ISO-TP MF ``0xA8`` and verify CRC-16 via ``0xA9``."""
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
        bulk_session_fn = getattr(self.transport, "bulk_transfer_session", None)
        bulk_ctx = bulk_session_fn() if callable(bulk_session_fn) else contextlib.nullcontext()
        with bulk_ctx:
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
            log.error(
                "RAM-kernel ROM read CRC-16 mismatch: host=0x%04X ecu=0x%04X", crc_host, crc_ecu
            )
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
        bulk_session_fn = getattr(self.transport, "bulk_transfer_session", None)
        bulk_ctx = bulk_session_fn() if callable(bulk_session_fn) else contextlib.nullcontext()
        with bulk_ctx:
            while addr < EEP_TOTAL_SIZE:
                if cancel_check is not None and cancel_check():
                    raise FlashCancelledError(f"EEPROM read cancelled at 0x{addr:04X}")
                step = min(EEP_READ_CHUNK_MAX, EEP_TOTAL_SIZE - addr)
                out.extend(self.read_chunk(addr, step))
                addr += step
                log.debug("EEPROM read 0x%04X/%04X", addr, EEP_TOTAL_SIZE)
                if on_progress is not None:
                    on_progress(
                        addr, EEP_TOTAL_SIZE, f"Reading EEPROM 0x{addr:04X}/{EEP_TOTAL_SIZE:04X}"
                    )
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
                        raise EepKernelError(
                            f"malformed STAGE_PAGE response at off={off}: {resp.hex()}"
                        )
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
        if (
            addr < 0
            or addr + length > EEP_TOTAL_SIZE
            or (addr & (EEP_PAGE_SIZE - 1)) + length > EEP_PAGE_SIZE
        ):
            raise ValueError(f"commit [0x{addr:04X}, +0x{length:X}) violates 32-byte page boundary")
        crc = compute_commit_crc16(addr, raw)
        req = struct.pack(">BBHH", EEP_CMD_COMMIT_PAGE, length, addr, crc)
        resp = self.request(req, timeout_s=max(self.timeout_s, 3.0))
        if len(resp) < 6 or resp[1] != 0 or ((resp[2] << 8) | resp[3]) != addr or resp[4] != length:
            raise EepKernelError(f"malformed COMMIT_PAGE response at 0x{addr:04X}: {resp.hex()}")
        return resp[5]

    def _resolve_write_baseline(
        self,
        current_image: bytes | bytearray | None,
        *,
        only_changed_pages: bool,
    ) -> bytes | None:
        if current_image is not None:
            baseline = bytes(current_image)
            if len(baseline) != EEP_TOTAL_SIZE:
                raise ValueError(
                    f"current_image must be {EEP_TOTAL_SIZE} bytes, got {len(baseline)}"
                )
            return baseline
        if only_changed_pages:
            return self.read_all().data
        return None

    def write_image(
        self,
        image: bytes | bytearray,
        *,
        current_image: bytes | bytearray | None = None,
        only_changed_pages: bool = True,
        on_progress: ProgressCallback | None = None,
    ) -> EepWriteReport:
        """Write 4096-byte EEPROM image page-by-page with read-back and full CRC-16 verify."""
        target = bytes(image)
        if len(target) != EEP_TOTAL_SIZE:
            raise ValueError(
                f"EEPROM image must be exactly {EEP_TOTAL_SIZE} bytes, got {len(target)}"
            )
        t0 = self._clock()
        baseline = self._resolve_write_baseline(
            current_image, only_changed_pages=only_changed_pages
        )

        pages_written = 0
        pages_skipped = 0
        bytes_written = 0
        log.info(
            "Starting EEPROM write (%d B, only_changed=%s)", EEP_TOTAL_SIZE, only_changed_pages
        )

        armed = self.arm_write(enable=True)
        if not armed:
            raise EepKernelError("failed to arm EEPROM write gate")
        bulk_session_fn = getattr(self.transport, "bulk_transfer_session", None)
        bulk_ctx = bulk_session_fn() if callable(bulk_session_fn) else contextlib.nullcontext()
        try:
            with bulk_ctx:
                for page_addr in range(0, EEP_TOTAL_SIZE, EEP_PAGE_SIZE):
                    page = target[page_addr : page_addr + EEP_PAGE_SIZE]
                    if (
                        only_changed_pages
                        and baseline is not None
                        and baseline[page_addr : page_addr + EEP_PAGE_SIZE] == page
                    ):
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
            with contextlib.suppress(EepKernelError, TransportError):
                self.arm_write(enable=False)

        want_crc = crc16_ccitt_reflected(target)
        got_crc = self.crc16_range(0, EEP_TOTAL_SIZE)
        if got_crc != want_crc:
            log.error(
                "Post-write EEPROM CRC-16 mismatch: ecu=0x%04X want=0x%04X", got_crc, want_crc
            )
            raise EepKernelError(
                f"post-write full EEPROM CRC-16 mismatch: "
                f"ecu=0x{got_crc:04X} != expected=0x{want_crc:04X}"
            )
        elapsed_s = max(0.0, self._clock() - t0)
        sha = hashlib.sha256(target).hexdigest()
        log.info(
            "EEPROM write complete: %d page(s) written, %d skipped, %d B, "
            "CRC16=0x%04X, sha256=%s (%.2fs)",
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
