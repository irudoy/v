"""Standalone fail-closed CLI for ``tools.hitachi_flasher``."""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from tools.hitachi_flasher.isotp import (
    DEFAULT_RX_ID,
    DEFAULT_TX_ID,
    IsoTpTransport,
    TransportError,
    open_python_can_transport,
)
from tools.hitachi_flasher.protocol import (
    FlashProtocolError,
    FlashSafetyViolationError,
    FlashWriteInterruptedError,
    HitachiCanFlasher,
    HitachiFlasherConfig,
    save_atomic_backup,
    validate_write_image,
)
from tools.hitachi_flasher.simulator import HitachiEcuSimulator, build_synthetic_rom

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

log = logging.getLogger("hitachi_flasher.cli")


@dataclass(frozen=True)
class _CliLocalInputs:
    target_bytes: bytes | None = None
    ref_bytes: bytes | None = None
    backup_path: Path | None = None


def _make_progress_printer(
    label: str,
    *,
    get_voltage: Callable[[], float | None] | None = None,
) -> Callable[[int, int, str], None]:
    last_pct = [-1]
    last_msg = [""]
    t_start = time.monotonic()

    def _vbat_tag() -> str:
        if get_voltage is None:
            return ""
        v = get_voltage()
        return f", VBAT {v:.2f}V" if v is not None else ""

    def _cb(done: int, total: int, msg: str) -> None:
        if total <= 0:
            return
        pct = int((done * 100) // total)
        # Always emit erase-poll updates (total == 1, done == 0) when message changes,
        # and emit every 1% during data transfer.
        is_erase_poll = done == 0 and total <= 1
        if is_erase_poll:
            if msg == last_msg[0]:
                return
            last_msg[0] = msg
            elapsed = time.monotonic() - t_start
            print(
                f"\r[{label}] {msg} ({elapsed:.1f}s{_vbat_tag()})",
                end="",
                file=sys.stderr,
                flush=True,
            )
            return
        if pct != last_pct[0]:
            last_pct[0] = pct
            elapsed = max(1e-6, time.monotonic() - t_start)
            rate_kib = (done / 1024.0) / elapsed
            eta_s = (total - done) / (done / elapsed) if done > 0 and done < total else 0.0
            eta_str = f" ETA {eta_s:.0f}s" if done > 0 and done < total else ""
            print(
                f"\r[{label}] {pct:3d}% ({done}/{total} B, {rate_kib:.2f} KiB/s"
                f"{eta_str}{_vbat_tag()}) {msg}",
                end="",
                file=sys.stderr,
                flush=True,
            )
            if pct == 100:
                print(file=sys.stderr)

    return _cb


def _make_voltage_watcher(warn_v: float) -> Callable[[float, str], None]:
    warned_low = [False]

    def _on_v(voltage: float, stage: str) -> None:
        if voltage < warn_v and not warned_low[0]:
            warned_low[0] = True
            print(
                f"\n[WARN] ECU battery voltage {voltage:.2f}V is below recommended "
                f"{warn_v:.2f}V (stage={stage})",
                file=sys.stderr,
                flush=True,
            )
        elif voltage >= warn_v + 0.15:
            warned_low[0] = False

    return _on_v


def _open_flasher(args: argparse.Namespace) -> tuple[HitachiCanFlasher, Callable[[], None]]:
    raw_min_v = getattr(args, "min_voltage", None)
    raw_max_v = getattr(args, "max_voltage", None)
    min_v = (
        None
        if (raw_min_v is not None and raw_min_v <= 0.0)
        else (
            float(raw_min_v)
            if raw_min_v is not None
            else HitachiFlasherConfig.min_battery_voltage_v
        )
    )
    max_v = (
        None
        if (raw_max_v is not None and raw_max_v <= 0.0)
        else (
            float(raw_max_v)
            if raw_max_v is not None
            else HitachiFlasherConfig.max_battery_voltage_v
        )
    )
    on_voltage = _make_voltage_watcher(HitachiFlasherConfig.warn_battery_voltage_v)

    if args.simulate:
        if args.sim_rom:
            rom = Path(args.sim_rom).read_bytes()
        else:
            rom = build_synthetic_rom(rom_size=0x180000 if args.sim_mcu == "sh7059" else 0x100000)
        sim = HitachiEcuSimulator(rom)
        if args.sim_stuck_bootloader:
            sim.flash[0x8200:] = b"\xff" * (len(sim.flash) - 0x8200)
            sim.power_on_reset()
        tick = [0.0]

        def _sim_clock() -> float:
            tick[0] += 0.01
            return tick[0]

        transport = IsoTpTransport(
            sim,
            tx_id=args.tx_id,
            rx_id=args.rx_id,
            clock=_sim_clock,
            sleep=lambda _s: None,
        )
        cfg = HitachiFlasherConfig(
            erase_poll_interval_s=0.0,
            verify_poll_interval_s=0.0,
            post_reset_delay_s=0.0,
            min_battery_voltage_v=min_v,
            max_battery_voltage_v=max_v,
        )
        return (
            HitachiCanFlasher(
                transport,
                config=cfg,
                clock=_sim_clock,
                sleep=lambda _s: None,
                on_voltage=on_voltage,
            ),
            lambda: None,
        )

    channel = args.channel
    if channel is None:
        iface_norm = str(args.interface).strip().lower()
        if iface_norm in ("gs_usb", "candlelight-isotp", "candlelight_isotp"):
            channel = "0"
        elif iface_norm == "socketcan":
            channel = "can0"
        else:
            channel = "PCAN_USBBUS1"

    transport, adapter = open_python_can_transport(
        interface=args.interface,
        channel=channel,
        bitrate=args.bitrate,
        tx_id=args.tx_id,
        rx_id=args.rx_id,
    )
    info = getattr(transport, "info", None)
    if info is not None and hasattr(info, "max_pdu_size"):
        print(
            f"[INFO] candleLight hardware ISO-TP v{info.version} active "
            f"(max_pdu={info.max_pdu_size} B, usb_mps={info.usb_mps} B)",
            file=sys.stderr,
        )
    cfg = HitachiFlasherConfig(
        min_battery_voltage_v=min_v,
        max_battery_voltage_v=max_v,
    )
    return HitachiCanFlasher(transport, config=cfg, on_voltage=on_voltage), adapter.close


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.hitachi_flasher",
        description=(
            "Hitachi SH7058/SH7059 Native CAN Flasher "
            "(10 FB / 0x23 read, 10 85 / 34 81-82 write & recovery)"
        ),
    )
    parser.add_argument(
        "--interface",
        default="pcan",
        help="CAN interface (pcan, gs_usb [auto HW ISO-TP], candlelight-isotp, socketcan, slcan)",
    )
    parser.add_argument(
        "--channel",
        default=None,
        help=(
            "python-can channel (default: 0 for gs_usb/candlelight-isotp, "
            "can0 for socketcan, PCAN_USBBUS1 for pcan)"
        ),
    )
    parser.add_argument(
        "--bitrate", type=int, default=500_000, help="CAN bitrate (default: 500000)"
    )
    parser.add_argument(
        "--tx-id",
        type=lambda v: int(v, 0),
        default=DEFAULT_TX_ID,
        help="Tester TX CAN ID (default: 0x7E0)",
    )
    parser.add_argument(
        "--rx-id",
        type=lambda v: int(v, 0),
        default=DEFAULT_RX_ID,
        help="ECU RX CAN ID (default: 0x7E8)",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Run against in-memory silicon-faithful ECU simulator",
    )
    parser.add_argument(
        "--sim-mcu", choices=("sh7058", "sh7059"), default="sh7058", help="Simulated MCU size"
    )
    parser.add_argument("--sim-rom", help="Optional ROM file to preload into simulator")
    parser.add_argument(
        "--sim-stuck-bootloader",
        action="store_true",
        help="Start simulator stuck in low-ROM bootloader",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ident", help="Identify ECU, ROM size, low-ROM key32, and bootloader state")

    p_read = sub.add_parser(
        "read",
        help="Read full ROM (fast 10 FA RAM-kernel by default; --legacy-read for 10 FB -> 0x23)",
    )
    p_read.add_argument("-o", "--output", required=True, help="Output ROM .bin path")
    p_read.add_argument(
        "--rom-size", type=lambda v: int(v, 0), default=None, help="Explicit ROM size in bytes"
    )
    p_read.add_argument(
        "--legacy-read",
        action="store_true",
        help="Force legacy 10 FB -> SID 0x23 ROM read instead of fast 10 FA RAM-kernel",
    )

    p_eep = sub.add_parser(
        "read-eeprom", help="Read 4 KiB Serial EEPROM mirror (0xFFFE0000..0xFFFE0FFF)"
    )
    p_eep.add_argument("-o", "--output", required=True, help="Output EEPROM .bin path")

    p_ver = sub.add_parser("verify", help="Compare ECU flash contents against a local ROM file")
    p_ver.add_argument("image", help="Local ROM .bin file to compare")

    p_write = sub.add_parser(
        "write", help="Flash ROM via native low-ROM 10 85 -> 34 82 (or --cal-only 34 81)"
    )
    p_write.add_argument("image", help="Target ROM .bin file")
    p_write.add_argument(
        "--allow-write", action="store_true", help="Required explicit opt-in to enable erase/write"
    )
    p_write.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate image and ECU identity without erasing or writing",
    )
    p_write.add_argument(
        "--cal-only",
        action="store_true",
        help="Write calibrations only [0x8200..0x1FFFF] via 34 81",
    )
    p_write.add_argument("--backup", help="Path to save mandatory pre-flash atomic readback backup")
    p_write.add_argument(
        "--overwrite-backup",
        action="store_true",
        help="Allow overwriting existing --backup file (disabled by default to keep stock dumps)",
    )
    p_write.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip pre-flash full readback backup (not recommended)",
    )
    p_write.add_argument(
        "--reference",
        help=(
            "Existing local ECU dump used as reference for --cal-only / low-ROM check "
            "when --skip-backup is set"
        ),
    )
    p_write.add_argument(
        "--min-voltage",
        type=float,
        default=HitachiFlasherConfig.min_battery_voltage_v,
        help="Minimum ECU battery voltage (V) before erase/write (0 disables; default: 11.0)",
    )
    p_write.add_argument(
        "--max-voltage",
        type=float,
        default=HitachiFlasherConfig.max_battery_voltage_v,
        help="Maximum ECU battery voltage (V) before erase/write (0 disables; default: 15.5)",
    )

    p_rec = sub.add_parser(
        "recover", help="Recover an ECU stuck in low-ROM bootloader using a known-good backup image"
    )
    p_rec.add_argument("backup_image", help="Known-good ROM image matching the ECU low-ROM")
    p_rec.add_argument(
        "--allow-write",
        action="store_true",
        help="Required explicit opt-in to execute recovery write",
    )
    p_rec.add_argument(
        "--min-voltage",
        type=float,
        default=HitachiFlasherConfig.min_battery_voltage_v,
        help="Minimum ECU battery voltage (V) when measurable (0 disables; default: 11.0)",
    )
    p_rec.add_argument(
        "--max-voltage",
        type=float,
        default=HitachiFlasherConfig.max_battery_voltage_v,
        help="Maximum ECU battery voltage (V) when measurable (0 disables; default: 15.5)",
    )

    return parser


def _preflight_write_cli(args: argparse.Namespace) -> tuple[int, _CliLocalInputs]:
    backup_path: Path | None = None
    if not args.dry_run:
        if not args.allow_write:
            print(
                "Refusing live write without --allow-write (use --dry-run to validate only).",
                file=sys.stderr,
            )
            return 3, _CliLocalInputs()
        if not args.skip_backup and not args.backup:
            print(
                "Refusing live write without --backup <path> "
                "(pass --skip-backup to explicitly bypass).",
                file=sys.stderr,
            )
            return 3, _CliLocalInputs()
        if args.backup and not args.skip_backup:
            backup_path = Path(args.backup)
            if not args.overwrite_backup and (backup_path.exists() or backup_path.is_symlink()):
                print(
                    f"Refusing to overwrite existing backup file {backup_path} "
                    "(choose a new path or pass --overwrite-backup).",
                    file=sys.stderr,
                )
                return 3, _CliLocalInputs()
    target_bytes = Path(args.image).read_bytes()
    ref_bytes = Path(args.reference).read_bytes() if args.reference else None
    mode = "cal_only" if args.cal_only else "full"
    pre_mode = mode if (ref_bytes is not None or args.dry_run) else "full"
    validate_write_image(target_bytes, expected_size=None, mode=pre_mode, reference_image=ref_bytes)
    return 0, _CliLocalInputs(
        target_bytes=target_bytes, ref_bytes=ref_bytes, backup_path=backup_path
    )


def _preflight_local_inputs(args: argparse.Namespace) -> tuple[int, _CliLocalInputs]:
    try:
        if args.command == "verify":
            return 0, _CliLocalInputs(target_bytes=Path(args.image).read_bytes())
        if args.command == "write":
            return _preflight_write_cli(args)
        if args.command == "recover":
            if not args.allow_write:
                print("Refusing live recovery write without --allow-write.", file=sys.stderr)
                return 3, _CliLocalInputs()
            target_bytes = Path(args.backup_image).read_bytes()
            validate_write_image(target_bytes, expected_size=None, mode="recovery")
            return 0, _CliLocalInputs(target_bytes=target_bytes)
    except (FlashProtocolError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1, _CliLocalInputs()
    return 0, _CliLocalInputs()


def _cmd_ident(flasher: HitachiCanFlasher) -> int:
    ident = flasher.identify()
    print(f"Part Number : {ident.part_number or '(unavailable)'}")
    print(f"ROM ID      : {ident.rom_id or '(unknown)'}")
    print(f"Cal ID      : {ident.cal_id or '(unavailable)'}")
    print(f"HW ID       : {ident.hw_id or '(unavailable)'}")
    print(f"MCU / Size  : {ident.mcu or '?'} (0x{ident.rom_size:X})")
    bl_status = (
        "YES (stuck in low-ROM - recovery needed)" if ident.in_bootloader else "NO (application)"
    )
    print(f"Bootloader  : {bl_status}")
    if ident.battery_voltage_v is not None:
        low_note = (
            f" [LOW < {flasher.config.warn_battery_voltage_v:.2f} V]"
            if ident.battery_voltage_v < flasher.config.warn_battery_voltage_v
            else ""
        )
        print(f"Battery     : {ident.battery_voltage_v:.2f} V{low_note}")
    if ident.key32_5fe0 is not None:
        print(f"Key32 @5FE0 : 0x{ident.key32_5fe0:08X}")
    if ident.sec27_a_6f2e is not None:
        print(f"Sec27 a     : 0x{ident.sec27_a_6f2e:04X}")
    if ident.sec27_c_ners is not None:
        print(f"Sec27 c NERS: 0x{ident.sec27_c_ners:04X}")
    return 0


def _cmd_verify(
    flasher: HitachiCanFlasher,
    target_bytes: bytes,
    get_v: Callable[[], float | None],
) -> int:
    ident = flasher.identify()
    if ident.in_bootloader:
        raise FlashSafetyViolationError(
            "ECU is in low-ROM bootloader mode where SID 0x23 verify is unavailable; use recover"
        )
    if ident.rom_size > 0 and ident.rom_size != len(target_bytes):
        raise FlashSafetyViolationError(
            f"image size 0x{len(target_bytes):X} does not match ECU ROM size 0x{ident.rom_size:X}"
        )
    ecu = flasher.read_rom(
        rom_size=ident.rom_size or len(target_bytes),
        on_progress=_make_progress_printer("VERIFY", get_voltage=get_v),
    )
    if ecu == target_bytes:
        digest = hashlib.sha256(target_bytes).hexdigest()
        print(f"MATCH: {len(target_bytes)} bytes identical (sha256={digest})")
        return 0
    diffs = sum(1 for a, b in zip(ecu, target_bytes, strict=False) if a != b) + abs(
        len(ecu) - len(target_bytes)
    )
    print(f"MISMATCH: {diffs} differing byte(s)", file=sys.stderr)
    return 2


def _cmd_write(
    flasher: HitachiCanFlasher,
    args: argparse.Namespace,
    inputs: _CliLocalInputs,
    get_v: Callable[[], float | None],
) -> int:
    if inputs.target_bytes is None:
        raise FlashProtocolError("target image missing for write command")
    target_bytes = inputs.target_bytes
    mode = "cal_only" if args.cal_only else "full"
    ident = flasher.identify()
    if ident.in_bootloader:
        raise FlashSafetyViolationError(
            "ECU is in low-ROM bootloader mode (previous flash likely interrupted); "
            "use the 'recover' command with a known-good backup image"
        )
    expected = ident.rom_size if ident.rom_size > 0 else None
    pre_mode = mode if (inputs.ref_bytes is not None or args.dry_run) else "full"
    sha, key32, _, _ = validate_write_image(
        target_bytes, expected_size=expected, mode=pre_mode, reference_image=inputs.ref_bytes
    )
    if ident.key32_5fe0 is not None and ident.key32_5fe0 != key32:
        raise FlashSafetyViolationError(
            f"key32 mismatch: image=0x{key32:08X} != ecu=0x{ident.key32_5fe0:08X}"
        )
    flasher.check_battery_voltage_for_write(ident.battery_voltage_v)
    if args.dry_run:
        v_tag = (
            f" vbat={ident.battery_voltage_v:.2f}V" if ident.battery_voltage_v is not None else ""
        )
        print(
            f"DRY-RUN OK ({mode}): size=0x{len(target_bytes):X} "
            f"key32=0x{key32:08X}{v_tag} sha256={sha}"
        )
        return 0

    reference: bytes | None = inputs.ref_bytes
    if not args.skip_backup or (args.cal_only and reference is None):
        reference = flasher.read_rom(
            rom_size=ident.rom_size or len(target_bytes),
            on_progress=_make_progress_printer("BACKUP", get_voltage=get_v),
        )
        if inputs.backup_path is not None:
            bpath, bsha = save_atomic_backup(
                reference,
                inputs.backup_path,
                overwrite=bool(args.overwrite_backup),
            )
            print(f"Backup saved to {bpath} (sha256={bsha})")

    if args.cal_only:
        if reference is None:
            raise FlashSafetyViolationError("calibration-only write requires a reference image")
        report = flasher.write_calibrations(
            target_bytes,
            reference_image=reference,
            on_progress=_make_progress_printer("WRITE-CAL", get_voltage=get_v),
        )
    else:
        report = flasher.write_rom(
            target_bytes,
            reference_image=reference,
            on_progress=_make_progress_printer("WRITE", get_voltage=get_v),
        )
    print(report.detail)
    return 0


def _cmd_read(
    flasher: HitachiCanFlasher,
    args: argparse.Namespace,
    get_v: Callable[[], float | None],
) -> int:
    data = flasher.read_rom(
        rom_size=args.rom_size,
        on_progress=_make_progress_printer("READ", get_voltage=get_v),
        use_ram_kernel=not bool(args.legacy_read),
    )
    out_path, sha = save_atomic_backup(data, Path(args.output))
    print(f"Saved {len(data)} bytes to {out_path} (sha256={sha})")
    return 0


def _cmd_read_eeprom(
    flasher: HitachiCanFlasher,
    args: argparse.Namespace,
    get_v: Callable[[], float | None],
) -> int:
    data = flasher.read_eeprom(on_progress=_make_progress_printer("EEPROM", get_voltage=get_v))
    out_path, sha = save_atomic_backup(data, Path(args.output))
    print(f"Saved {len(data)} bytes EEPROM mirror to {out_path} (sha256={sha})")
    return 0


def _dispatch_command(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    flasher: HitachiCanFlasher,
    inputs: _CliLocalInputs,
) -> int:
    def _get_v() -> float | None:
        return flasher.last_battery_voltage_v

    rc = 2
    if args.command == "ident":
        rc = _cmd_ident(flasher)
    elif args.command == "read":
        rc = _cmd_read(flasher, args, _get_v)
    elif args.command == "read-eeprom":
        rc = _cmd_read_eeprom(flasher, args, _get_v)
    elif args.command == "verify":
        if inputs.target_bytes is None:
            raise FlashProtocolError("target image missing for verify command")
        rc = _cmd_verify(flasher, inputs.target_bytes, _get_v)
    elif args.command == "write":
        rc = _cmd_write(flasher, args, inputs, _get_v)
    elif args.command == "recover":
        if inputs.target_bytes is None:
            raise FlashProtocolError("backup image missing for recover command")
        report = flasher.recover_ecu(
            inputs.target_bytes,
            on_progress=_make_progress_printer("RECOVER", get_voltage=_get_v),
        )
        print(report.detail)
        rc = 0
    else:
        parser.error(f"unknown command: {args.command}")
    return rc


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # Validate CLI flags and local files BEFORE opening the CAN interface.
    rc, inputs = _preflight_local_inputs(args)
    if rc != 0:
        return rc

    close_fn: Callable[[], None] | None = None
    try:
        flasher, close_fn = _open_flasher(args)
        result = _dispatch_command(parser, args, flasher, inputs)
    except FlashWriteInterruptedError as exc:
        print(
            f"WRITE INTERRUPTED during {exc.phase} (bytes_written={exc.bytes_written}, "
            f"last_addr=0x{exc.last_address:06X}, "
            f"ecu_in_bootloader={exc.ecu_in_bootloader}): {exc}",
            file=sys.stderr,
        )
        return 4
    except FlashProtocolError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nABORTED: interrupted by user", file=sys.stderr)
        return 130
    except (TransportError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    else:
        return result
    finally:
        if close_fn is not None:
            try:
                close_fn()
            except Exception as exc:  # noqa: BLE001
                log.debug("transport close failed: %s", exc)


if __name__ == "__main__":
    raise SystemExit(main())
