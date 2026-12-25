"""Hitachi SH7058/SH7059 flasher bridge, geometry, ISO-TP adapter, and EEPROM/checksum mixin."""

from __future__ import annotations

import contextlib
import importlib
import logging
import sys
import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nulz.sdk import (  # ty: ignore[import-not-found]
    ChecksumDomainStatus,
    ChecksumReport,
    FlashResult,
    IsoTpRequestClient,
    NegativeResponseError,
    ProtocolError,
    TransportError,
)
from nulz.transport.isotp import IsoTpError, IsoTpTimeoutError  # ty: ignore[import-not-found]

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from contextlib import AbstractContextManager
    from types import ModuleType

_LOG = logging.getLogger(__name__)
_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
)

_FLASHER_BRIDGE_LOCK = threading.Lock()
_NULZ_FLASHER_LOGGER_NAME = "nulz.flasher"
_HITACHI_LOGGER_NAME = "hitachi_flasher"


class _NulzFlasherBridgeHandler(logging.Handler):
    """Forward ``hitachi_flasher`` wire logs into host ``nulz.flasher`` without duplicates."""

    _is_nulz_flasher_bridge = True

    def emit(self, record: logging.LogRecord) -> None:
        target = logging.getLogger(_NULZ_FLASHER_LOGGER_NAME)
        if not target.isEnabledFor(record.levelno):
            return
        try:
            target.handle(record)
        except Exception:  # noqa: BLE001
            self.handleError(record)


def ensure_hitachi_flasher_log_bridge() -> logging.Logger:
    """Attach the idempotent ``hitachi_flasher`` -> ``nulz.flasher`` log bridge once."""
    with _FLASHER_BRIDGE_LOCK:
        hf_log = logging.getLogger(_HITACHI_LOGGER_NAME)
        nulz_log = logging.getLogger(_NULZ_FLASHER_LOGGER_NAME)
        if not any(getattr(h, "_is_nulz_flasher_bridge", False) for h in hf_log.handlers):
            hf_log.addHandler(_NulzFlasherBridgeHandler())
        target_level = logging.DEBUG if nulz_log.isEnabledFor(logging.DEBUG) else logging.INFO
        if hf_log.level == logging.NOTSET or hf_log.level > target_level:
            hf_log.setLevel(target_level)
        return hf_log


def _import_hitachi_flasher() -> ModuleType:
    """Resolve the bundled ``hitachi_flasher`` package cleanly in zip, dir, or repo mode."""
    pkg = __package__
    if pkg is not None and pkg:
        if pkg.startswith("tools."):
            candidates: tuple[str, ...] = (
                f"{pkg}.hitachi_flasher",
                "tools.hitachi_flasher",
                "hitachi_flasher",
            )
        else:
            candidates = (f"{pkg}.hitachi_flasher", "hitachi_flasher", "tools.hitachi_flasher")
    else:
        candidates = ("hitachi_flasher", "tools.hitachi_flasher")
    for mod_name in candidates:
        try:
            return importlib.import_module(mod_name)
        except ImportError:
            continue
    raise RuntimeError(
        "hitachi_flasher package is not bundled or installed; rebuild the nulz.vq plugin archive"
    )


# ---------------------------------------------------------------------------
# Renesas SH7058 / SH7059 flash geometry
# ---------------------------------------------------------------------------

SH7058_ROM_SIZE = 0x100000  # 1 MB
SH7059_ROM_SIZE = 0x180000  # 1.5 MB
SH705X_BLOCK_SIZE = 0x10000
HITACHI_CAL_START = 0x00008200
HITACHI_CODE_START = 0x00020000
HITACHI_EEP_SIZE = 4096

SH7058_ERASE_BLOCKS: tuple[tuple[int, int], ...] = (
    (0x000000, 0x001000),
    (0x001000, 0x002000),
    (0x002000, 0x003000),
    (0x003000, 0x004000),
    (0x004000, 0x005000),
    (0x005000, 0x006000),
    (0x006000, 0x007000),
    (0x007000, 0x008000),
    (0x008000, 0x020000),
    (0x020000, 0x040000),
    (0x040000, 0x060000),
    (0x060000, 0x080000),
    (0x080000, 0x0A0000),
    (0x0A0000, 0x0C0000),
    (0x0C0000, 0x0E0000),
    (0x0E0000, 0x100000),
)

SH7059_ERASE_BLOCKS: tuple[tuple[int, int], ...] = (
    (0x000000, 0x001000),
    (0x001000, 0x002000),
    (0x002000, 0x003000),
    (0x003000, 0x004000),
    (0x004000, 0x005000),
    (0x005000, 0x006000),
    (0x006000, 0x007000),
    (0x007000, 0x008000),
    (0x008000, 0x020000),
    (0x020000, 0x040000),
    (0x040000, 0x060000),
    (0x060000, 0x080000),
    (0x080000, 0x0C0000),
    (0x0C0000, 0x100000),
    (0x100000, 0x140000),
    (0x140000, 0x180000),
)

HITACHI_CAN_PROVIDER_ID = "hitachi.can_native"
HITACHI_ECU_PART_PREFIXES: tuple[str, ...] = ("23710", "2371M", "23703", "2371A", "2371B")

_AUTO_BLOCK_SIZE = 0x1000
_LOW_ROM_BLOCK_INDICES = frozenset(range(8))
_EXPLICIT_CAL_BLOCK_INDICES = frozenset({8})
_AUTO_CAL_BLOCK_INDICES = frozenset(range(8, 32))


def _matches_standard_can_frame(frame: object, can_id: int) -> bool:
    return bool(
        getattr(frame, "arbitration_id", None) == can_id
        and not bool(getattr(frame, "is_extended_id", False))
        and not bool(getattr(frame, "is_remote_frame", False))
        and not bool(getattr(frame, "is_error_frame", False))
    )


class _NulzIsoTpAdapter:
    """Adapt ``nulz`` ``IsoTpRequestClient`` to ``hitachi_flasher.PduTransport``."""

    def __init__(self, client: IsoTpRequestClient, hf: ModuleType) -> None:
        self._client = client
        self._hf: Any = hf
        max_pdu = getattr(client, "hardware_isotp_max_pdu_size", None)
        self.info: Any = (
            types.SimpleNamespace(max_pdu_size=max_pdu)
            if isinstance(max_pdu, int) and max_pdu >= 8
            else None
        )

    def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        hf = self._hf
        try:
            return bytes(self._client.request(pdu, timeout_s=timeout_s))
        except IsoTpTimeoutError as exc:
            raise hf.TransportTimeoutError(str(exc)) from exc
        except NegativeResponseError as exc:
            raise hf.TransportTimeoutError(str(exc)) from exc
        except ProtocolError as exc:
            cause = exc.__cause__
            if isinstance(cause, IsoTpTimeoutError) or "timeout" in str(exc).lower():
                raise hf.TransportTimeoutError(str(exc)) from exc
            if isinstance(cause, TransportError):
                raise hf.TransportDisconnectedError(str(exc)) from exc
            raise hf.TransportError(str(exc)) from exc
        except IsoTpError as exc:
            raise hf.TransportError(str(exc)) from exc

    def flush(self) -> None:
        conn = getattr(self._client, "connection", None)
        flush_fn = getattr(conn, "flush", None)
        if callable(flush_fn):
            try:
                flush_fn()
            except Exception as exc:  # noqa: BLE001
                _LOG.debug("Ignoring flush error on ISO-TP connection: %s", exc)

    @contextlib.contextmanager
    def bulk_transfer_session(self) -> Generator[None]:
        """Delegate NRC-0x78-free bulk ISO-TP transfer mode to ``IsoTpRequestClient``."""
        fn = getattr(self._client, "bulk_transfer_session", None)
        ctx = fn() if callable(fn) else contextlib.nullcontext()
        with ctx:
            yield

    def _flush_before_sniff(self, conn: object) -> bool:
        if not getattr(conn, "supports_nonblocking_flush", True):
            return True
        flush_fn = getattr(conn, "flush", None)
        if not callable(flush_fn):
            return True
        hf = self._hf
        try:
            flush_fn()
        except (NotImplementedError, AttributeError):
            return True
        except (hf.TransportDisconnectedError, hf.TransportError):
            raise
        except TransportError as exc:
            if "requires j2534 can protocol" in str(exc).lower():
                return False
            raise hf.TransportDisconnectedError(str(exc)) from exc
        return True

    def _recv_sniff_frame(
        self, recv_fn: Callable[..., object], rem: float
    ) -> tuple[bool, object | None]:
        hf = self._hf
        try:
            return True, recv_fn(timeout_s=min(rem, 0.02))
        except (NotImplementedError, AttributeError):
            return False, None
        except (hf.TransportDisconnectedError, hf.TransportError):
            raise
        except TransportError as exc:
            if "requires j2534 can protocol" in str(exc).lower():
                return False, None
            raise hf.TransportDisconnectedError(str(exc)) from exc

    def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
        """Flush stale RX frames and sniff briefly for a passive broadcast frame (e.g. 0x180)."""
        conn = getattr(self._client, "connection", None)
        recv_fn = getattr(conn, "recv_frame", None)
        if not callable(recv_fn) or not self._flush_before_sniff(conn):
            return None
        clock = getattr(self._client, "_clock", time.monotonic)
        now = float(clock())
        deadline = now + max(0.0, float(timeout_s))
        empty_reads = 0
        for _ in range(2048):
            rem = deadline - now
            if rem <= 0.0:
                break
            t_before = now
            supported, frame = self._recv_sniff_frame(recv_fn, rem)
            if not supported:
                return None
            now = float(clock())
            if frame is None:
                if now <= t_before or empty_reads + 1 >= 4:
                    break
                empty_reads += 1
                continue
            empty_reads = 0
            if _matches_standard_can_frame(frame, can_id):
                return bytes(getattr(frame, "data", b""))
        return None


@dataclass(frozen=True)
class HitachiCanPluginConfig:
    """Configuration for ``HitachiCanFlashProvider``."""

    tx_id: int = 0x7E0
    rx_id: int = 0x7E8
    mcu: str = "auto"  # "auto" (SH7058 + SH7059), "SH7058", or "SH7059"
    hardware_qualified: bool = True
    flasher: Any = None


class _HitachiEepromChecksumMixin:
    """EEPROM read/write, ECU reboot, and dual-SUM16 checksum methods for Hitachi flasher."""

    if TYPE_CHECKING:
        _clock: Callable[[], float]
        _sleep: Callable[[float], None]

        @staticmethod
        def _compose_progress_cb(
            on_progress: Callable[[int, int], None] | None,
            on_status: Callable[[int, int, str], None] | None,
        ) -> Callable[[int, int, str], None] | None: ...

        def _open_flasher(self, connection: object) -> AbstractContextManager[tuple[Any, Any]]: ...

    def read_eeprom(  # noqa: PLR0913
        self,
        connection: object,
        *,
        on_progress: Callable[[int, int], None] | None = None,
        on_status: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        use_ram_kernel: bool = True,
        auto_reboot: bool = True,
    ) -> bytes:
        cb = self._compose_progress_cb(on_progress, on_status)
        with self._open_flasher(connection) as (flasher, hf):
            if use_ram_kernel:
                rep = hf.run_eeprom_kernel_read(
                    flasher,
                    on_progress=cb,
                    cancel_check=cancel_check,
                    clock=self._clock,
                    sleep=self._sleep,
                    auto_reboot=auto_reboot,
                )
                return bytes(rep.data)
            return bytes(flasher.read_eeprom(on_progress=cb, cancel_check=cancel_check))

    def write_eeprom(  # noqa: PLR0913
        self,
        connection: object,
        image: bytes | bytearray,
        *,
        confirmed: bool = False,
        backup_path: Path | str | None = None,
        only_changed_pages: bool = True,
        auto_reboot: bool = False,
        on_status: Callable[[int, int, str], None] | None = None,
        on_stage: Callable[[str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> FlashResult:
        if not confirmed:
            return FlashResult(
                ok=False,
                detail="Hitachi CAN EEPROM write rejected: confirmed=True required.",
                ecu_modified=False,
            )
        target = bytes(image)
        if len(target) != HITACHI_EEP_SIZE:
            return FlashResult(
                ok=False,
                detail=(
                    f"Hitachi CAN EEPROM write rejected: image must be {HITACHI_EEP_SIZE} bytes, "
                    f"got {len(target)}."
                ),
                ecu_modified=False,
            )
        if backup_path is not None:
            bkp = Path(backup_path)
            if bkp.exists() or bkp.is_symlink():
                return FlashResult(
                    ok=False,
                    detail=(
                        f"Hitachi CAN EEPROM write rejected: backup path already exists ({bkp})."
                    ),
                    ecu_modified=False,
                )
        try:
            with self._open_flasher(connection) as (flasher, hf):
                wrep, cur_rep, saved_bkp = hf.run_eeprom_kernel_write(
                    flasher,
                    target,
                    backup_path=backup_path,
                    only_changed_pages=only_changed_pages,
                    on_progress=on_status,
                    on_stage=on_stage,
                    cancel_check=cancel_check,
                    clock=self._clock,
                    sleep=self._sleep,
                    auto_reboot=auto_reboot,
                )
            bkp_note = (
                f"; pre-write backup saved to {saved_bkp} (SHA-256: {cur_rep.sha256[:12]})"
                if saved_bkp is not None
                else f"; pre-write EEPROM SHA-256: {cur_rep.sha256[:12]}"
            )
            reboot_note = (
                "; ECU rebooted via WDT"
                if auto_reboot
                else "; RAM-kernel kept active (use Reboot ECU when finished)"
            )
            return FlashResult(
                ok=True,
                bytes_transferred=wrep.bytes_written,
                sha256=wrep.sha256,
                detail=(
                    f"Hitachi CAN EEPROM write complete ({wrep.pages_written} page(s) written, "
                    f"{wrep.pages_skipped} skipped, CRC-16: 0x{wrep.crc16_ecu:04X}, "
                    f"SHA-256: {wrep.sha256[:12]}, {wrep.elapsed_s:.2f}s{bkp_note}{reboot_note})."
                ),
                ecu_modified=wrep.pages_written > 0,
            )
        except Exception as exc:  # noqa: BLE001
            return FlashResult(ok=False, detail=str(exc))

    def reboot_ecu(
        self,
        connection: object,
        *,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> FlashResult:
        try:
            with self._open_flasher(connection) as (flasher, hf):
                method, ident = hf.reboot_eeprom_kernel(
                    flasher,
                    on_progress=on_progress,
                    clock=self._clock,
                    sleep=self._sleep,
                )
            method_label = "WDT 0xA7" if method == "ram_kernel_wdt" else "session 10 81"
            if ident is not None:
                mode = "bootloader" if ident.in_bootloader else "application"
                ident_label = ident.rom_id or ident.part_number
                return FlashResult(
                    ok=True,
                    detail=f"ECU rebooted into {mode} via {method_label} ({ident_label}).",
                    ecu_modified=False,
                )
            return FlashResult(
                ok=True,
                detail=f"ECU reboot command sent via {method_label}.",
                ecu_modified=False,
            )
        except Exception as exc:  # noqa: BLE001
            return FlashResult(ok=False, detail=str(exc), ecu_modified=False)

    def verify_image_checksums(self, image: bytes | bytearray) -> ChecksumReport | None:
        raw = bytes(image)
        if len(raw) <= HITACHI_CODE_START + 2 or len(raw) % 2 != 0:
            return None
        hf = _import_hitachi_flasher()
        rep = hf.verify_dual_sum16(raw)
        return ChecksumReport(
            layout_key="hitachi_dual_sum16",
            provider_id="hitachi-sh705x",
            domains=(
                ChecksumDomainStatus(
                    key="sum16_a",
                    kind="sum16",
                    field=HITACHI_CAL_START,
                    stored=rep.cal_stored,
                    calculated=rep.cal_calculated,
                ),
                ChecksumDomainStatus(
                    key="sum16_b",
                    kind="sum16",
                    field=HITACHI_CODE_START,
                    stored=rep.code_stored,
                    calculated=rep.code_calculated,
                ),
            ),
        )

    def recalculate_image_checksums(self, image: bytes | bytearray) -> bytes:
        hf = _import_hitachi_flasher()
        ba = bytearray(image)
        hf.recalc_dual_sum16(ba)
        return bytes(ba)
