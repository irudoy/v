"""Host CAN client and CLI for the SH7058/SH7059 Serial EEPROM RAM-kernel (`10 FA`).

Uploads the verified ``0xFFFF8500`` ST M95320 RAM-kernel via the native low-ROM
CAN loader (``10 FA -> 27 FA/FB -> 34 80 -> 31 82``) using ``HitachiCanFlasher``
and communicates over raw 8-byte CAN frames (``0x7E0`` -> ``0x7E8``) using
commands ``0xA0..0xA7`` (see ``tools/hitachi_flasher/eep_kernel/README.md``).

Defaults to read-only operation. Writing requires explicit ``--allow-write`` and
captures a verified pre-write backup of the target ECU's current EEPROM first.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
import sys
import time
from typing import Callable

from tools.hitachi_flasher.crypto import (
    crc16_ccitt_reflected,
    extract_rom_security_params,
    verify_ram_kernel_image,
)
from tools.hitachi_flasher.isotp import (
    CanFrame,
    DEFAULT_RX_ID,
    DEFAULT_TX_ID,
    RawCanBus,
    TransportError,
    TransportTimeoutError,
    open_python_can_transport,
)
from tools.hitachi_flasher.protocol import (
    HitachiCanFlasher,
    HitachiFlasherConfig,
    save_atomic_backup,
)

EEP_TOTAL_SIZE = 4096
EEP_PAGE_SIZE = 32
EEP_READ_CHUNK_MAX = 6
EEP_STAGE_CHUNK_MAX = 4

EEP_CMD_PING = 0xA0
EEP_CMD_READ_SR = 0xA1
EEP_CMD_READ_CHUNK = 0xA2
EEP_CMD_CRC16_RANGE = 0xA3
EEP_CMD_ARM_WRITE = 0xA4
EEP_CMD_STAGE_PAGE = 0xA5
EEP_CMD_COMMIT_PAGE = 0xA6
EEP_CMD_REBOOT = 0xA7

EEP_RESP_OFFSET = 0x40
EEP_RESP_NRC = 0x7F

EEP_FLAG_WRITE_ARMED = 0x01
EEP_FLAG_SCI2_READY = 0x02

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


class EepKernelNrcError(EepKernelError):
    """Raised when the RAM-kernel replies with ``0x7F <cmd> <err>``."""

    def __init__(self, cmd: int, err_code: int, raw: bytes) -> None:
        self.cmd = int(cmd)
        self.err_code = int(err_code)
        self.raw = bytes(raw)
        name = EEP_ERR_NAMES.get(self.err_code, f"0x{self.err_code:02X}")
        super().__init__(
            f"EEPROM kernel error for cmd 0x{self.cmd:02X}: {name} (0x{self.err_code:02X}, frame={self.raw.hex()})"
        )


@dataclass(frozen=True)
class EepKernelInfo:
    ver_major: int
    ver_minor: int
    write_armed: bool
    sci2_ready: bool
    flags: int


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
    """Raw 8-byte CAN client for the ST M95320 RAM-kernel (``0x7E0`` -> ``0x7E8``)."""

    def __init__(
        self,
        bus: RawCanBus,
        *,
        tx_id: int = DEFAULT_TX_ID,
        rx_id: int = DEFAULT_RX_ID,
        timeout_s: float = 1.5,
        max_retries: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bus = bus
        self.tx_id = int(tx_id)
        self.rx_id = int(rx_id)
        self.timeout_s = float(timeout_s)
        self.max_retries = max(0, int(max_retries))
        self._clock = clock

    def flush(self, *, max_frames: int = 1024) -> None:
        for _ in range(max_frames):
            if self.bus.recv(0.0) is None:
                break

    def exchange(self, frame_data: bytes, *, timeout_s: float | None = None) -> bytes:
        raw = bytes(frame_data)
        if len(raw) != 8:
            raise ValueError(f"EEPROM kernel frame must be exactly 8 bytes, got {len(raw)}")
        cmd = raw[0]
        pos_id = (cmd | EEP_RESP_OFFSET) & 0xFF
        wait_s = self.timeout_s if timeout_s is None else float(timeout_s)

        self.bus.send(CanFrame(arbitration_id=self.tx_id, data=raw, is_extended_id=False))
        deadline = self._clock() + max(0.0, wait_s)
        while True:
            rem = deadline - self._clock()
            if rem <= 0.0:
                raise TransportTimeoutError(
                    f"EEPROM kernel timeout after {wait_s:.3f}s waiting for reply to cmd 0x{cmd:02X}"
                )
            rx = self.bus.recv(min(rem, 0.05))
            if rx is None:
                if self._clock() >= deadline:
                    raise TransportTimeoutError(
                        f"EEPROM kernel timeout after {wait_s:.3f}s waiting for reply to cmd 0x{cmd:02X}"
                    )
                continue
            if rx.arbitration_id != self.rx_id or rx.is_extended_id or len(rx.data) < 3:
                continue
            if rx.data[0] == EEP_RESP_NRC and rx.data[1] == cmd:
                raise EepKernelNrcError(cmd, rx.data[2], rx.data)
            if rx.data[0] == pos_id:
                return bytes(rx.data)

    def ping(self, *, timeout_s: float | None = None) -> EepKernelInfo:
        resp = self.exchange(bytes((EEP_CMD_PING, 0, 0, 0, 0, 0, 0, 0)), timeout_s=timeout_s)
        if len(resp) < 8 or resp[1] != 0 or resp[2:5] != b"EEP":
            raise EepKernelError(f"unexpected PING response: {resp.hex()}")
        flags = resp[7]
        return EepKernelInfo(
            ver_major=resp[5],
            ver_minor=resp[6],
            write_armed=bool(flags & EEP_FLAG_WRITE_ARMED),
            sci2_ready=bool(flags & EEP_FLAG_SCI2_READY),
            flags=flags,
        )

    def read_status_register(self) -> EepStatusReg:
        resp = self.exchange(bytes((EEP_CMD_READ_SR, 0, 0, 0, 0, 0, 0, 0)))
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
        req = bytes((EEP_CMD_READ_CHUNK, length, (addr >> 8) & 0xFF, addr & 0xFF, 0, 0, 0, 0))
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.exchange(req)
                if len(resp) < 2 + length or resp[1] != length:
                    raise EepKernelError(f"malformed READ_CHUNK response at 0x{addr:04X}: {resp.hex()}")
                return resp[2 : 2 + length]
            except TransportTimeoutError as exc:
                last_err = exc
                if attempt >= self.max_retries:
                    break
                self.flush()
        raise EepKernelError(f"READ_CHUNK failed at 0x{addr:04X}: {last_err}") from last_err

    def crc16_range(self, addr: int = 0, length: int = EEP_TOTAL_SIZE) -> int:
        if length < 1 or addr < 0 or addr + length > EEP_TOTAL_SIZE:
            raise ValueError(f"invalid CRC16 range [0x{addr:04X}, 0x{addr + length:04X})")
        req = struct.pack(">BBHHBB", EEP_CMD_CRC16_RANGE, 0, addr, length, 0, 0)
        resp = self.exchange(req, timeout_s=max(self.timeout_s, 3.0))
        if len(resp) < 8 or resp[1] != 0:
            raise EepKernelError(f"malformed CRC16_RANGE response: {resp.hex()}")
        return (resp[2] << 8) | resp[3]

    def read_all(self, *, on_progress: ProgressCallback | None = None) -> EepReadReport:
        t0 = self._clock()
        out = bytearray()
        addr = 0
        while addr < EEP_TOTAL_SIZE:
            step = min(EEP_READ_CHUNK_MAX, EEP_TOTAL_SIZE - addr)
            out.extend(self.read_chunk(addr, step))
            addr += step
            if on_progress is not None:
                on_progress(addr, EEP_TOTAL_SIZE, f"Reading EEPROM 0x{addr:04X}/{EEP_TOTAL_SIZE:04X}")
        data = bytes(out)
        crc_host = crc16_ccitt_reflected(data)
        crc_ecu = self.crc16_range(0, EEP_TOTAL_SIZE)
        if crc_host != crc_ecu:
            raise EepKernelError(
                f"EEPROM read CRC-16 mismatch: host=0x{crc_host:04X} != ecu=0x{crc_ecu:04X}"
            )
        return EepReadReport(
            data=data,
            sha256=hashlib.sha256(data).hexdigest(),
            crc16_host=crc_host,
            crc16_ecu=crc_ecu,
            elapsed_s=max(0.0, self._clock() - t0),
        )

    def arm_write(self, *, enable: bool) -> bool:
        if enable:
            req = bytes((EEP_CMD_ARM_WRITE, 0x01, ord("W"), ord("R"), ord("E"), ord("N"), 0xA5, 0x5A))
        else:
            req = bytes((EEP_CMD_ARM_WRITE, 0x00, 0, 0, 0, 0, 0, 0))
        resp = self.exchange(req)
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
            req = bytes((EEP_CMD_STAGE_PAGE, off, step)) + chunk + bytes(5 - step)
            resp = self.exchange(req)
            if len(resp) < 4 or resp[1] != 0 or resp[2] != off or resp[3] != step:
                raise EepKernelError(f"malformed STAGE_PAGE response at off={off}: {resp.hex()}")
            off += step

    def commit_page(self, addr: int, data: bytes | bytearray) -> int:
        raw = bytes(data)
        length = len(raw)
        if not (1 <= length <= EEP_PAGE_SIZE):
            raise ValueError(f"commit length must be 1..{EEP_PAGE_SIZE}, got {length}")
        if addr < 0 or addr + length > EEP_TOTAL_SIZE or (addr & (EEP_PAGE_SIZE - 1)) + length > EEP_PAGE_SIZE:
            raise ValueError(f"commit [0x{addr:04X}, +0x{length:X}) violates 32-byte page boundary")
        crc = compute_commit_crc16(addr, raw)
        req = struct.pack(">BBHHBB", EEP_CMD_COMMIT_PAGE, length, addr, crc, 0, 0)
        resp = self.exchange(req, timeout_s=max(self.timeout_s, 3.0))
        if len(resp) < 6 or resp[1] != 0 or resp[4] != length:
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
            raise EepKernelError(
                f"post-write full EEPROM CRC-16 mismatch: ecu=0x{got_crc:04X} != expected=0x{want_crc:04X}"
            )
        return EepWriteReport(
            pages_written=pages_written,
            pages_skipped=pages_skipped,
            bytes_written=bytes_written,
            sha256=hashlib.sha256(target).hexdigest(),
            crc16_ecu=got_crc,
            elapsed_s=max(0.0, self._clock() - t0),
        )

    def reboot(self) -> None:
        resp = self.exchange(bytes((EEP_CMD_REBOOT, 0x5A, 0xA5, 0, 0, 0, 0, 0)))
        if len(resp) < 2 or resp[1] != 0:
            raise EepKernelError(f"malformed REBOOT response: {resp.hex()}")


def _load_kernel_binary(path: Path) -> bytes:
    raw = path.read_bytes()
    ok, entry = verify_ram_kernel_image(raw)
    if not ok:
        raise EepKernelError(f"RAM-kernel image {path} failed length/RIPEMD-160 verification")
    return raw


def _resolve_sec27_params(
    flasher: HitachiCanFlasher,
    *,
    reference_rom: Path | None,
) -> tuple[int, int]:
    if reference_rom is not None:
        _, a_val, c_fa, _ = extract_rom_security_params(reference_rom.read_bytes())
        return a_val, c_fa
    ident = flasher.identify()
    a_val = ident.sec27_a_6f2e if ident.sec27_a_6f2e is not None else 0xFFFF
    c_fa = ident.sec27_c_fa if ident.sec27_c_fa is not None else 0xFFFF
    return a_val, c_fa


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interface", default="pcan", help="python-can interface (default: pcan)")
    parser.add_argument("--channel", default="PCAN_USBBUS1", help="CAN channel (default: PCAN_USBBUS1)")
    parser.add_argument("--bitrate", type=int, default=500_000, help="CAN bitrate (default: 500000)")
    parser.add_argument("--kernel", type=Path, required=True, help="Path to framed 0xFFFF8500 RAM-kernel binary")
    parser.add_argument(
        "--reference-rom",
        type=Path,
        default=None,
        help="Optional local stock ROM to extract 27 FA/FB security params without pre-identify",
    )
    parser.add_argument("--no-verify-reboot", action="store_true", help="Skip post-reboot ident check")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("probe", help="Read-only launch, PING, READ_SR, full CRC-16, and clean reboot")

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
    if args.command == "write" and not args.allow_write:
        print("Refusing EEPROM write without --allow-write.", file=sys.stderr)
        return 2

    kernel_bytes = _load_kernel_binary(args.kernel)

    # Disable hardware ISO-TP offload so we retain raw 8-byte CAN access after 31 82 01.
    transport, adapter = open_python_can_transport(
        interface=args.interface,
        channel=args.channel,
        bitrate=args.bitrate,
        auto_hw_isotp=False,
    )
    try:
        flasher = HitachiCanFlasher(transport, config=HitachiFlasherConfig())
        a_val, c_fa = _resolve_sec27_params(flasher, reference_rom=args.reference_rom)
        print(
            f"Uploading RAM-kernel ({len(kernel_bytes)} bytes, 27 FA a=0x{a_val:04X} c=0x{c_fa:04X})..."
        )
        t_up = time.monotonic()
        entry = flasher.upload_ram_kernel(kernel_bytes, a_val=a_val, c_val=c_fa)
        print(f"RAM-kernel launched via 31 82 01 (entry=0x{entry:08X}) in {time.monotonic() - t_up:.2f}s")

        time.sleep(0.05)
        client = EepKernelClient(adapter)
        client.flush()
        try:
            info = client.ping()
            sr = client.read_status_register()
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
                if args.compare is not None:
                    ref = args.compare.read_bytes()
                    if ref != rep.data:
                        diffs = [i for i in range(min(len(ref), len(rep.data))) if ref[i] != rep.data[i]]
                        print(
                            f"PARITY MISMATCH vs {args.compare}: len {len(rep.data)} vs {len(ref)}, "
                            f"{len(diffs)} differing bytes (first offsets: {diffs[:10]})",
                            file=sys.stderr,
                        )
                        return 1
                    print(f"PARITY MATCH: byte-for-byte identical to {args.compare} (sha256={sha})")

            elif args.command == "write":
                target = args.input.read_bytes()
                if len(target) != EEP_TOTAL_SIZE:
                    print(f"Input {args.input} must be 4096 bytes, got {len(target)}", file=sys.stderr)
                    return 2
                cur = client.read_all()
                bkp_path, bkp_sha = save_atomic_backup(cur.data, args.backup, overwrite=False)
                print(f"Saved pre-write backup -> {bkp_path} (sha256={bkp_sha}, crc16=0x{cur.crc16_ecu:04X})")
                wrep = client.write_image(
                    target,
                    current_image=cur.data,
                    only_changed_pages=not args.force_all_pages,
                )
                print(
                    f"EEPROM write complete in {wrep.elapsed_s:.2f}s: "
                    f"pages_written={wrep.pages_written} pages_skipped={wrep.pages_skipped} "
                    f"sha256={wrep.sha256} crc16=0x{wrep.crc16_ecu:04X}"
                )
        finally:
            print("Requesting clean WDT reboot (0xA7)...")
            try:
                client.reboot()
            except Exception as exc:
                print(f"Warning: REBOOT command error: {exc}", file=sys.stderr)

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
    finally:
        close = getattr(adapter, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    raise SystemExit(main())
