"""High-level session orchestration for SH7058/SH7059 ``10 FA`` RAM-kernel read/write/reboot."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from tools.hitachi_flasher.crypto import verify_ram_kernel_image
from tools.hitachi_flasher.eep_kernel_payload import (
    EEP_KERNEL_10FA_BYTES,
    EEP_KERNEL_10FA_ENTRY,
    EEP_KERNEL_10FA_SHA256,
)
from tools.hitachi_flasher.eep_kernel_protocol import (
    EEP_TOTAL_SIZE,
    EepKernelClient,
    EepKernelError,
    EepKernelInfo,
    EepReadReport,
    EepStatusReg,
    EepWriteReport,
    FlashReadReport,
    ProgressCallback,
    RamKernelUnavailableError,
)
from tools.hitachi_flasher.isotp import TransportDisconnectedError, TransportError
from tools.hitachi_flasher.protocol import (
    EcuIdentity,
    FlashCancelledError,
    FlashNegativeResponseError,
    FlashProtocolError,
    FlashSafetyViolationError,
    HitachiCanFlasher,
    save_atomic_backup,
)

log = logging.getLogger("hitachi_flasher.eep_kernel")


def load_default_eep_kernel_image() -> bytes:
    """Return the built-in sh-elf-run verified 0xFFFF8500 Serial EEPROM RAM-kernel image."""
    raw = bytes(EEP_KERNEL_10FA_BYTES)
    ok, entry = verify_ram_kernel_image(raw)
    if (
        not ok
        or entry != EEP_KERNEL_10FA_ENTRY
        or hashlib.sha256(raw).hexdigest() != EEP_KERNEL_10FA_SHA256
    ):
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
                probe = EepKernelClient(
                    flasher.transport, timeout_s=0.15, max_retries=0, clock=eff_clock
                )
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
        should_reboot = (
            auto_reboot
            and not disconnected
            and (
                completed_ok
                or (cancelled_cleanly and reboot_on_cancel)
                or reboot_on_unavailable
                or (reboot_on_error and not completed_ok and not cancelled_cleanly)
            )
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
    eff_total = (
        rom_size
        if (rom_size is not None and rom_size > 0)
        else (ident.rom_size if (ident is not None and ident.rom_size > 0) else 0x100000)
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
                raise EepKernelError("rom_size could not be determined for RAM-kernel flash read")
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
