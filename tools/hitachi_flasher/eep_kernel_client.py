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
from pathlib import Path
import sys
import time

from tools.hitachi_flasher.crypto import extract_rom_security_params
from tools.hitachi_flasher.eep_kernel_ops import (
    _load_kernel_binary,
    _open_eep_kernel_session,
    load_default_eep_kernel_image,
    reboot_eeprom_kernel,
    run_eeprom_kernel_read,
    run_eeprom_kernel_write,
    run_flash_kernel_read,
)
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
    EEP_ERR_NAMES,
    EEP_FLAG_MEM_READ_MF,
    EEP_FLAG_SCI2_READY,
    EEP_FLAG_WRITE_ARMED,
    EEP_ISOTP_SF_MAX_LEN,
    EEP_MEM_MAX_END,
    EEP_MEM_READ_MAX,
    EEP_MEM_SW_CHUNK_DEFAULT,
    EEP_PAGE_SIZE,
    EEP_READ_CHUNK_MAX,
    EEP_RESP_NRC,
    EEP_RESP_OFFSET,
    EEP_STAGE_CHUNK_MAX,
    EEP_TOTAL_SIZE,
    EepKernelClient,
    EepKernelError,
    EepKernelInfo,
    EepKernelNrcError,
    EepReadReport,
    EepStatusReg,
    EepWriteReport,
    FlashReadReport,
    ProgressCallback,
    RamKernelUnavailableError,
    compute_commit_crc16,
    log,
)
from tools.hitachi_flasher.isotp import open_python_can_transport
from tools.hitachi_flasher.protocol import (
    HitachiCanFlasher,
    HitachiFlasherConfig,
    save_atomic_backup,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--interface",
        default="gs_usb",
        help="CAN interface: gs_usb (auto hw ISO-TP + sw fallback), candlelight-isotp, pcan, socketcan",
    )
    parser.add_argument(
        "--channel", default="0", help="CAN channel (e.g. 0 for gs_usb, PCAN_USBBUS1 for pcan)"
    )
    parser.add_argument(
        "--bitrate", type=int, default=500_000, help="CAN bitrate (default: 500000)"
    )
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
    parser.add_argument(
        "--no-verify-reboot", action="store_true", help="Skip post-reboot ident check"
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("probe", help="Read-only launch, PING, READ_SR, full CRC-16, and clean reboot")
    sub.add_parser(
        "reboot", help="Send 0xA7 REBOOT directly to an already-running EEPROM RAM-kernel"
    )

    p_read = sub.add_parser("read", help="Read-only full 4 KiB EEPROM dump via RAM-kernel")
    p_read.add_argument(
        "-o", "--output", type=Path, required=True, help="Output 4 KiB EEPROM dump path"
    )
    p_read.add_argument(
        "--compare",
        type=Path,
        default=None,
        help="Optional reference 4 KiB EEPROM dump (e.g. from 10 FB -> 0x23) for byte-for-byte parity check",
    )

    p_write = sub.add_parser("write", help="Write-gated 4 KiB EEPROM restore via RAM-kernel")
    p_write.add_argument("input", type=Path, help="Input 4 KiB EEPROM image to write")
    p_write.add_argument(
        "--backup", type=Path, required=True, help="Path to save pre-write backup of current EEPROM"
    )
    p_write.add_argument(
        "--allow-write", action="store_true", help="Explicitly confirm EEPROM write"
    )
    p_write.add_argument(
        "--force-all-pages", action="store_true", help="Write all 128 pages even if unchanged"
    )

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
            print(
                f"Input {args.input} must be {EEP_TOTAL_SIZE} bytes, got {len(target_bytes)}",
                file=sys.stderr,
            )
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
            print(
                f"Compare file {args.compare} must be {EEP_TOTAL_SIZE} bytes, got {len(compare_bytes)}",
                file=sys.stderr,
            )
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
        print(
            f"Transport={transport_kind} | Launching 10 FA RAM-kernel ({len(kernel_bytes)} bytes)..."
        )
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
                        diffs = [
                            i for i in range(EEP_TOTAL_SIZE) if compare_bytes[i] != rep.data[i]
                        ]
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
                print(
                    f"Saved pre-write backup -> {bkp_path} (sha256={bkp_sha}, crc16=0x{cur.crc16_ecu:04X})"
                )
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
