"""Hitachi SH7058/SH7059 Native CAN and Nissan RE5R05A MPC555 TCM FlashProviders.

Built purely against ``nulz.sdk`` and the bundled ``hitachi_flasher`` package
with zero dependencies on repository-internal dashboard modules.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import struct
import threading
import time
from typing import Any, Callable, Iterable, Iterator
import weakref

from nulz.sdk import (
    ChecksumDomainStatus,
    ChecksumReport,
    FlashCapabilities,
    FlashEcuIdentity,
    FlashResult,
    IsoTpRequestClient,
    NegativeResponseError,
    ProtocolError,
    TransportConfig,
    TransportConnection,
    TransportError,
)
from nulz.transport.isotp import IsoTpError, IsoTpTimeoutError


_FLASHER_BRIDGE_LOCK = threading.Lock()
_NULZ_FLASHER_LOGGER_NAME = "nulz.flasher"
_HITACHI_LOGGER_NAME = "hitachi_flasher"


class _NulzFlasherBridgeHandler(logging.Handler):
    """Forward ``hitachi_flasher`` wire logs into host ``nulz.flasher`` (``flasher.log``) without duplicates."""

    _is_nulz_flasher_bridge = True

    def emit(self, record: logging.LogRecord) -> None:
        target = logging.getLogger(_NULZ_FLASHER_LOGGER_NAME)
        if not target.isEnabledFor(record.levelno):
            return
        try:
            target.handle(record)
        except Exception:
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


def _import_hitachi_flasher() -> Any:
    """Resolve the bundled ``hitachi_flasher`` package cleanly in zip, dir, or repo mode."""
    try:
        from . import hitachi_flasher as hf  # type: ignore[attr-defined]

        return hf
    except ImportError:
        pass
    try:
        import hitachi_flasher as hf  # type: ignore[import-not-found]

        return hf
    except ImportError:
        pass
    try:
        from tools import hitachi_flasher as hf  # type: ignore[import-not-found]

        return hf
    except ImportError as exc:
        raise RuntimeError(
            "hitachi_flasher package is not bundled or installed; rebuild the nulz.vq plugin archive"
        ) from exc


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
_LOW_ROM_BLOCK_INDICES = frozenset(range(0, 8))
_EXPLICIT_CAL_BLOCK_INDICES = frozenset({8})
_AUTO_CAL_BLOCK_INDICES = frozenset(range(8, 32))


class _NulzIsoTpAdapter:
    """Adapt ``nulz`` ``IsoTpRequestClient`` to ``hitachi_flasher.PduTransport``."""

    def __init__(self, client: IsoTpRequestClient, hf: Any) -> None:
        self._client = client
        self._hf = hf

    def request(self, pdu: bytes, *, timeout_s: float = 2.0) -> bytes:
        hf = self._hf
        try:
            return self._client.request(pdu, timeout_s=timeout_s)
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
            except Exception:
                pass

    def sniff_can_frame(self, can_id: int, timeout_s: float) -> bytes | None:
        """Flush stale RX frames (when supported) and sniff briefly for a passive broadcast frame (e.g. 0x180 RPM)."""
        conn = getattr(self._client, "connection", None)
        recv_fn = getattr(conn, "recv_frame", None)
        if not callable(recv_fn):
            return None
        hf = self._hf
        if getattr(conn, "supports_nonblocking_flush", True):
            flush_fn = getattr(conn, "flush", None)
            if callable(flush_fn):
                try:
                    flush_fn()
                except (NotImplementedError, AttributeError):
                    pass
                except (hf.TransportDisconnectedError, hf.TransportError):
                    raise
                except TransportError as exc:
                    if "requires j2534 can protocol" in str(exc).lower():
                        return None
                    raise hf.TransportDisconnectedError(str(exc)) from exc
        clock = getattr(self._client, "_clock", time.monotonic)
        now = clock()
        deadline = now + max(0.0, float(timeout_s))
        empty_reads = 0
        for _ in range(2048):
            rem = deadline - now
            if rem <= 0.0:
                break
            t_before = now
            try:
                frame = recv_fn(timeout_s=min(rem, 0.02))
            except (NotImplementedError, AttributeError):
                return None
            except (hf.TransportDisconnectedError, hf.TransportError):
                raise
            except TransportError as exc:
                if "requires j2534 can protocol" in str(exc).lower():
                    return None
                raise hf.TransportDisconnectedError(str(exc)) from exc
            now = clock()
            if frame is None:
                if now <= t_before:
                    break
                empty_reads += 1
                if empty_reads >= 4:
                    break
                continue
            empty_reads = 0
            if (
                getattr(frame, "arbitration_id", None) == can_id
                and not bool(getattr(frame, "is_extended_id", False))
                and not bool(getattr(frame, "is_remote_frame", False))
                and not bool(getattr(frame, "is_error_frame", False))
            ):
                return bytes(frame.data)
        return None


@dataclass(frozen=True)
class HitachiCanPluginConfig:
    """Configuration for ``HitachiCanFlashProvider``."""

    tx_id: int = 0x7E0
    rx_id: int = 0x7E8
    mcu: str = "auto"  # "auto" (SH7058 + SH7059), "SH7058", or "SH7059"
    hardware_qualified: bool = True
    flasher: Any = None


class HitachiCanFlashProvider:
    """``FlashProvider`` wrapping ``hitachi_flasher`` for SH7058/SH7059 CAN ECUs."""

    provider_id = HITACHI_CAN_PROVIDER_ID
    display_name = "Hitachi SH7058/SH7059 Native CAN Flasher"
    supported_ecus = (
        "Hitachi SH7058 CAN (1 MB)",
        "Hitachi SH7059 CAN (1.5 MB)",
    )

    def __init__(
        self,
        config: HitachiCanPluginConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config if config is not None else HitachiCanPluginConfig()
        self._clock = clock
        self._sleep = sleep
        self._last_read: tuple[weakref.ReferenceType[Any], bytes] | None = None
        self._active_flasher: Any = None
        self._last_battery_voltage: float | None = None

    @property
    def last_battery_voltage(self) -> float | None:
        """Return the most recent ECU/adapter battery voltage observed by this provider."""
        active = self._active_flasher
        if active is not None:
            v = getattr(active, "last_battery_voltage_v", None)
            if isinstance(v, (int, float)):
                self._last_battery_voltage = float(v)
        return self._last_battery_voltage

    def _mcu_mode(self) -> str:
        val = self.config.mcu.strip().upper()
        if val in ("SH7058", "SH7059"):
            return val
        return "AUTO"

    def capabilities(self) -> FlashCapabilities:
        mode = self._mcu_mode()
        if mode == "SH7058":
            erase_blocks = SH7058_ERASE_BLOCKS
            expected_sizes: tuple[int, ...] = (SH7058_ROM_SIZE,)
            block_size = SH705X_BLOCK_SIZE
        elif mode == "SH7059":
            erase_blocks = SH7059_ERASE_BLOCKS
            expected_sizes = (SH7059_ROM_SIZE,)
            block_size = SH705X_BLOCK_SIZE
        else:
            erase_blocks = ()
            expected_sizes = (SH7058_ROM_SIZE, SH7059_ROM_SIZE)
            block_size = _AUTO_BLOCK_SIZE
        return FlashCapabilities(
            supports_read=True,
            supports_verify=True,
            supports_write=True,
            supports_block_write=True,
            supports_recovery=True,
            write_hardware_qualified=bool(self.config.hardware_qualified),
            read_only_default=False,
            supported_transports=("python-can", "j2534"),
            expected_rom_sizes=expected_sizes,
            block_size=block_size,
            erase_blocks=erase_blocks,
            protected_prefix_bytes=HITACHI_CAL_START,
            protected_region_label="Hitachi SH7058/SH7059 Bootloader (0x0000..0x81FF)",
            cal_region_range=(HITACHI_CAL_START, HITACHI_CODE_START),
            ecu_part_prefixes=HITACHI_ECU_PART_PREFIXES,
            self_verifying_write=True,
            supports_eeprom=True,
            eeprom_size=HITACHI_EEP_SIZE,
            eeprom_description="4 KB ST M95320 Serial EEPROM (10 FA RAM-kernel)",
            supports_reboot=True,
            notes=(
                "Native Hitachi CAN protocol (10 FA fast RAM-kernel ROM/EEPROM read + 10 FB / 0x23 fallback, "
                "10 85 / 34 81-82 write & low-ROM recovery)."
                if self.config.hardware_qualified
                else "Native Hitachi CAN protocol (read-only by default; hardware qualification required for live write)."
            ),
        )

    def _flasher_config(self, hf: Any) -> Any:
        return self.config.flasher if self.config.flasher is not None else hf.HitachiFlasherConfig()

    def _build_flasher(self, connection: Any, hf: Any) -> Any:
        if isinstance(connection, hf.HitachiCanFlasher):
            return connection
        voltage_reader: Callable[[], float | None] | None = None
        if isinstance(connection, hf.PduTransport):
            transport = connection
        elif isinstance(connection, IsoTpRequestClient):
            transport = _NulzIsoTpAdapter(connection, hf)
            read_vbatt = getattr(getattr(connection, "connection", None), "read_battery_voltage", None)
            if callable(read_vbatt):
                voltage_reader = read_vbatt
        elif isinstance(connection, TransportConnection):
            client = IsoTpRequestClient(
                connection,
                tx_id=int(self.config.tx_id),
                rx_id=int(self.config.rx_id),
                clock=self._clock,
                sleep=self._sleep,
            )
            transport = _NulzIsoTpAdapter(client, hf)
            read_vbatt = getattr(connection, "read_battery_voltage", None)
            if callable(read_vbatt):
                voltage_reader = read_vbatt
        elif isinstance(connection, hf.RawCanBus):
            transport = hf.IsoTpTransport(
                connection,
                tx_id=int(self.config.tx_id),
                rx_id=int(self.config.rx_id),
                clock=self._clock,
                sleep=self._sleep,
            )
        else:
            raise ProtocolError(
                f"Hitachi CAN flasher requires TransportConnection, IsoTpRequestClient, "
                f"PduTransport, or RawCanBus, got {type(connection).__name__}"
            )
        return hf.HitachiCanFlasher(
            transport,
            config=self._flasher_config(hf),
            clock=self._clock,
            sleep=self._sleep,
            voltage_reader=voltage_reader,
        )

    def _try_borrow_candlelight_isotp(self, connection: Any, hf: Any) -> tuple[Any, Any] | None:
        base_conn = getattr(connection, "connection", connection)
        if getattr(getattr(base_conn, "config", None), "listen_only", False):
            return None
        bus = getattr(base_conn, "bus", None)
        if bus is None:
            return None
        usb_dev = hf.extract_gs_usb_device_from_python_can(bus)
        if usb_dev is None:
            return None
        raw_ch = getattr(bus, "channel", 0)
        bus_ch = raw_ch if isinstance(raw_ch, int) and raw_ch >= 0 else 0
        info = hf.probe_candlelight_isotp(usb_dev, channel=bus_ch)
        if info is None:
            return None
        tx_id = int(getattr(connection, "tx_id", self.config.tx_id))
        rx_id = int(getattr(connection, "rx_id", self.config.rx_id))
        is_ext = bool(getattr(connection, "is_extended_id", False))
        hw_transport = hf.CandleLightIsoTpTransport(
            usb_dev,
            info=info,
            channel=bus_ch,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_ext,
            manage_bus=False,
            clock=self._clock,
        )
        voltage_reader = getattr(base_conn, "read_battery_voltage", None)
        return hw_transport, (voltage_reader if callable(voltage_reader) else None)

    @contextmanager
    def _open_flasher(self, connection: Any) -> Iterator[tuple[Any, Any]]:
        ensure_hitachi_flasher_log_bridge()
        hf = _import_hitachi_flasher()
        borrowed = self._try_borrow_candlelight_isotp(connection, hf)
        if borrowed is not None:
            hw_transport, voltage_reader = borrowed
            flasher = hf.HitachiCanFlasher(
                hw_transport,
                config=self._flasher_config(hf),
                clock=self._clock,
                sleep=self._sleep,
                voltage_reader=voltage_reader,
            )
            self._active_flasher = flasher
            try:
                yield flasher, hf
            finally:
                v = getattr(flasher, "last_battery_voltage_v", None)
                if isinstance(v, (int, float)):
                    self._last_battery_voltage = float(v)
                self._active_flasher = None
                hw_transport.close()
            return
        flasher = self._build_flasher(connection, hf)
        self._active_flasher = flasher
        try:
            yield flasher, hf
        finally:
            v = getattr(flasher, "last_battery_voltage_v", None)
            if isinstance(v, (int, float)):
                self._last_battery_voltage = float(v)
            self._active_flasher = None

    @staticmethod
    def _wrap_progress(
        on_progress: Callable[[int, int], None] | None,
        *,
        skip_erase_polls: bool = False,
    ) -> Callable[[int, int, str], None] | None:
        if on_progress is None:
            return None

        def _cb(done: int, total: int, _msg: str) -> None:
            if skip_erase_polls and done == 0 and total <= 1:
                return
            on_progress(done, total)

        return _cb

    @staticmethod
    def _compose_progress_cb(
        on_progress: Callable[[int, int], None] | None,
        on_status: Callable[[int, int, str], None] | None,
    ) -> Callable[[int, int, str], None] | None:
        if on_progress is None and on_status is None:
            return None

        def _cb(done: int, total: int, msg: str) -> None:
            if on_status is not None:
                on_status(done, total, msg)
            if on_progress is not None:
                on_progress(done, total)

        return _cb

    def identify_ecu(self, connection: Any) -> FlashEcuIdentity:
        with self._open_flasher(connection) as (flasher, _hf):
            ident = flasher.identify()
        extra: dict[str, str] = {}
        if ident.cal_id:
            extra["cal_id"] = ident.cal_id
        if ident.hw_id:
            extra["hw_id"] = ident.hw_id
        if ident.key32_5fe0 is not None:
            extra["key32_5fe0"] = f"0x{ident.key32_5fe0:08X}"
        if ident.sec27_c_ners is not None:
            extra["sec27_c_ners"] = f"0x{ident.sec27_c_ners:04X}"
        mode = self._mcu_mode()
        fallback_mcu = "" if mode == "AUTO" else mode
        return FlashEcuIdentity(
            ecu_id=ident.part_number or ident.rom_id,
            rom_id=ident.rom_id,
            mcu=ident.mcu or fallback_mcu,
            rom_size=ident.rom_size,
            protocol="hitachi-can-native",
            battery_voltage=ident.battery_voltage_v,
            in_bootloader=ident.in_bootloader,
            extra=extra,
        )

    def read_rom(
        self,
        connection: Any,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> bytes:
        with self._open_flasher(connection) as (flasher, _hf):
            data = flasher.read_rom(on_progress=self._wrap_progress(on_progress))
        try:
            self._last_read = (weakref.ref(connection), data)
        except TypeError:
            self._last_read = None
        return data

    def _matching_reference(self, connection: Any, image_len: int) -> bytes | None:
        if self._last_read is None:
            return None
        conn_ref, data = self._last_read
        if conn_ref() is connection and len(data) == image_len:
            return data
        return None

    def prime_reference(self, connection: Any, reference_image: bytes | bytearray) -> None:
        try:
            self._last_read = (weakref.ref(connection), bytes(reference_image))
        except TypeError:
            self._last_read = None

    def read_eeprom(
        self,
        connection: Any,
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
                return rep.data
            return flasher.read_eeprom(on_progress=cb, cancel_check=cancel_check)

    def write_eeprom(
        self,
        connection: Any,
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
                detail=f"Hitachi CAN EEPROM write rejected: image must be {HITACHI_EEP_SIZE} bytes, got {len(target)}.",
                ecu_modified=False,
            )
        if backup_path is not None:
            bkp = Path(backup_path)
            if bkp.exists() or bkp.is_symlink():
                return FlashResult(
                    ok=False,
                    detail=f"Hitachi CAN EEPROM write rejected: backup path already exists ({bkp}).",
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
        except Exception as exc:
            return FlashResult(ok=False, detail=str(exc))

    def reboot_ecu(
        self,
        connection: Any,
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
                return FlashResult(
                    ok=True,
                    detail=f"ECU rebooted into {mode} via {method_label} ({ident.rom_id or ident.part_number}).",
                    ecu_modified=False,
                )
            return FlashResult(
                ok=True,
                detail=f"ECU reboot command sent via {method_label}.",
                ecu_modified=False,
            )
        except Exception as exc:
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

    def verify_rom(
        self,
        connection: Any,
        image: bytes,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> FlashResult:
        if not image:
            return FlashResult(ok=False, detail="Hitachi CAN ROM verify rejected: image is empty.")
        img = bytes(image)
        ecu_bytes = self.read_rom(connection, on_progress=on_progress)
        ecu_sha = hashlib.sha256(ecu_bytes).hexdigest()
        img_sha = hashlib.sha256(img).hexdigest()
        if ecu_bytes == img:
            return FlashResult(
                ok=True,
                bytes_transferred=len(ecu_bytes),
                sha256=ecu_sha,
                detail=f"Hitachi CAN ROM verified (SHA-256: {ecu_sha[:12]}).",
            )
        if (
            len(ecu_bytes) == len(img)
            and len(img) > HITACHI_CAL_START
            and ecu_bytes[HITACHI_CAL_START:] == img[HITACHI_CAL_START:]
        ):
            writable_sha = hashlib.sha256(ecu_bytes[HITACHI_CAL_START:]).hexdigest()
            return FlashResult(
                ok=True,
                bytes_transferred=len(ecu_bytes),
                sha256=ecu_sha,
                detail=(
                    f"Hitachi CAN writable flash [0x{HITACHI_CAL_START:X}..end] verified "
                    f"(SHA-256: {writable_sha[:12]}; immutable low-ROM < 0x{HITACHI_CAL_START:X} differs)."
                ),
            )
        return FlashResult(
            ok=False,
            bytes_transferred=len(ecu_bytes),
            sha256=ecu_sha,
            detail=f"Hitachi CAN ROM mismatch: ecu={ecu_sha[:12]} image={img_sha[:12]}",
        )

    def write_rom(
        self,
        connection: Any,
        image: bytes,
        *,
        confirmed: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
        auto_cal_only: bool = False,
        baseline_image: bytes | bytearray | None = None,
        rom_checksum_layout: Any = None,
    ) -> FlashResult:
        if not confirmed:
            return FlashResult(
                ok=False,
                detail="Hitachi CAN write rejected: confirmed=True required.",
                ecu_modified=False,
            )
        ref = self._matching_reference(connection, len(image))
        wrote_ok = False
        try:
            with self._open_flasher(connection) as (flasher, _hf):
                rep = flasher.write_rom(
                    image,
                    reference_image=ref,
                    auto_cal_only=bool(auto_cal_only),
                    baseline_image=baseline_image,
                    rom_checksum_layout=rom_checksum_layout,
                    on_progress=self._wrap_progress(on_progress, skip_erase_polls=True),
                )
            wrote_ok = bool(rep.ok)
            return FlashResult(
                ok=rep.ok,
                bytes_transferred=rep.bytes_written,
                sha256=rep.sha256,
                detail=rep.detail,
                ecu_modified=True if rep.bytes_written > 0 else False,
            )
        except Exception as exc:
            interrupted_bytes = getattr(exc, "bytes_written", 0)
            if isinstance(interrupted_bytes, int) and interrupted_bytes > 0:
                return FlashResult(
                    ok=False,
                    bytes_transferred=interrupted_bytes,
                    detail=str(exc),
                    ecu_modified=True,
                )
            return FlashResult(ok=False, detail=str(exc), ecu_modified=False)
        finally:
            if wrote_ok:
                self.prime_reference(connection, image)
            else:
                self._last_read = None

    def write_blocks(
        self,
        connection: Any,
        image: bytes,
        blocks: Iterable[int],
        *,
        confirmed: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> FlashResult:
        if not confirmed:
            return FlashResult(
                ok=False,
                detail="Hitachi CAN block write rejected: confirmed=True required.",
                ecu_modified=False,
            )
        if not image:
            return FlashResult(
                ok=False,
                detail="Hitachi CAN block write rejected: image is empty.",
                ecu_modified=False,
            )
        block_set = {int(b) for b in blocks}
        if not block_set:
            return FlashResult(
                ok=True,
                bytes_transferred=0,
                sha256=hashlib.sha256(image).hexdigest(),
                detail="No differing erase blocks to write.",
                ecu_modified=False,
            )
        caps = self.capabilities()
        total_blocks = len(caps.erase_blocks) if caps.erase_blocks else (len(image) // _AUTO_BLOCK_SIZE)
        if total_blocks <= 0 or any(b < 0 or b >= total_blocks for b in block_set):
            return FlashResult(
                ok=False,
                detail="Hitachi CAN block write rejected: block indices out of range.",
                ecu_modified=False,
            )
        if block_set & _LOW_ROM_BLOCK_INDICES:
            return FlashResult(
                ok=False,
                detail=(
                    f"Hitachi CAN block write rejected: blocks {sorted(block_set & _LOW_ROM_BLOCK_INDICES)} "
                    "overlap protected low-ROM [0x0000..0x7FFF]."
                ),
                ecu_modified=False,
            )
        ref = self._matching_reference(connection, len(image))
        cal_blocks = (
            _AUTO_CAL_BLOCK_INDICES
            if self._mcu_mode() == "AUTO"
            else _EXPLICIT_CAL_BLOCK_INDICES
        )
        wrote_ok = False
        try:
            with self._open_flasher(connection) as (flasher, _hf):
                if block_set <= cal_blocks and ref is not None:
                    rep = flasher.write_calibrations(
                        image,
                        reference_image=ref,
                        on_progress=self._wrap_progress(on_progress, skip_erase_polls=True),
                    )
                else:
                    rep = flasher.write_rom(
                        image,
                        reference_image=ref,
                        on_progress=self._wrap_progress(on_progress, skip_erase_polls=True),
                    )
            wrote_ok = bool(rep.ok)
            return FlashResult(
                ok=rep.ok,
                bytes_transferred=rep.bytes_written,
                sha256=rep.sha256,
                detail=rep.detail,
                ecu_modified=True if rep.bytes_written > 0 else False,
            )
        except Exception as exc:
            interrupted_bytes = getattr(exc, "bytes_written", 0)
            if isinstance(interrupted_bytes, int) and interrupted_bytes > 0:
                return FlashResult(
                    ok=False,
                    bytes_transferred=interrupted_bytes,
                    detail=str(exc),
                    ecu_modified=True,
                )
            return FlashResult(ok=False, detail=str(exc), ecu_modified=False)
        finally:
            if wrote_ok:
                self.prime_reference(connection, image)
            else:
                self._last_read = None

    def recover_ecu(
        self,
        connection: Any,
        backup_image: bytes,
        *,
        confirmed: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> FlashResult:
        if not confirmed:
            return FlashResult(
                ok=False,
                detail="Hitachi CAN recovery rejected: confirmed=True required.",
                ecu_modified=False,
            )
        wrote_ok = False
        try:
            with self._open_flasher(connection) as (flasher, _hf):
                rep = flasher.recover_ecu(
                    backup_image,
                    on_progress=self._wrap_progress(on_progress, skip_erase_polls=True),
                )
            wrote_ok = bool(rep.ok)
            return FlashResult(
                ok=rep.ok,
                bytes_transferred=rep.bytes_written,
                sha256=rep.sha256,
                detail=rep.detail,
                ecu_modified=True if rep.bytes_written > 0 else False,
            )
        except Exception as exc:
            interrupted_bytes = getattr(exc, "bytes_written", 0)
            if isinstance(interrupted_bytes, int) and interrupted_bytes > 0:
                return FlashResult(
                    ok=False,
                    bytes_transferred=interrupted_bytes,
                    detail=str(exc),
                    ecu_modified=True,
                )
            return FlashResult(ok=False, detail=str(exc), ecu_modified=False)
        finally:
            if wrote_ok:
                self.prime_reference(connection, backup_image)
            else:
                self._last_read = None


# ---------------------------------------------------------------------------
# Nissan RE5R05A Bosch MPC555 5AT TCM K-Line KWP2000 Read-Only FlashProvider
# ---------------------------------------------------------------------------

NISSAN_TCM_MPC555_PROVIDER_ID = "nissan.tcm.re5r05a_mpc555"

KWP_INIT_BAUDRATE = 10_400
KWP_SID_START_SESSION = 0x10
KWP_SID_READ_ECU_ID = 0x1A
KWP_SID_READ_MEM_BY_ADDR = 0x23
KWP_SID_TESTER_PRESENT = 0x3E
KWP_SID_NEGATIVE_RESPONSE = 0x7F
KWP_SID_START_COMM = 0x81
KWP_SID_STOP_COMM = 0x82
KWP_SID_ACCESS_TIMING = 0x83
KWP_NRC_RESPONSE_PENDING = 0x78

MPC555_ROM_SIZE = 0x70000  # 448 KiB
MPC555_BOOT_SIZE = 0x10000  # 64 KiB
MPC555_APP_START = 0x010000
MPC555_CAL_START = 0x060000
MPC555_MAX_READ_CHUNK = 0x3F
MPC555_DEFAULT_READ_CHUNK = 62

MPC555_ERASE_BLOCKS: tuple[tuple[int, int], ...] = (
    (0x000000, 0x010000),
    (0x010000, 0x060000),
    (0x060000, 0x070000),
)

KWP_TCM_TARGET_ADDR = 0x18
KWP_TESTER_SOURCE_ADDR = 0xF1
KWP_SESSION_DEFAULT = 0x81

MPC555_BAUD_IDS: dict[int, int] = {
    9_600: 0x01,
    19_200: 0x02,
    38_400: 0x03,
    57_600: 0x04,
    115_200: 0x05,
}
MPC555_READ_BAUD_OPTIONS: tuple[tuple[str, int], ...] = (
    ("10 400 bps (default, safest)", 10_400),
    ("38 400 bps (fast, ~4 min)", 38_400),
    ("57 600 bps (faster, ~3 min)", 57_600),
    ("115 200 bps (max, ~2 min)", 115_200),
)

_AT_IK2_TIMING_SET_PDU = bytes((KWP_SID_ACCESS_TIMING, 0x03, 0x00, 0xC8, 0x02, 0x14, 0x00))

MPC555_BLOCK_DESCRIPTOR_OFFSETS: tuple[tuple[str, int], ...] = (
    ("code_start", 0x0107DC),
    ("code_end", 0x05FF6C),
    ("cal_start", 0x060080),
    ("cal_end", 0x06FFEC),
)


@dataclass(frozen=True)
class KwpFrame:
    target: int | None
    source: int | None
    payload: bytes


def _kwp_checksum(frame_no_cs: bytes) -> int:
    return sum(frame_no_cs) & 0xFF


def _encode_kwp2000_frame(
    payload: bytes,
    *,
    target: int,
    source: int,
    include_checksum: bool = True,
) -> bytes:
    n = len(payload)
    if n == 0 or n > 255:
        raise ProtocolError(f"KWP2000 payload length must be in 1..255, got {n}")
    header = (
        bytes((0x80 | n, target & 0xFF, source & 0xFF))
        if n <= 63
        else bytes((0x80, target & 0xFF, source & 0xFF, n))
    )
    body = header + bytes(payload)
    return (body + bytes((_kwp_checksum(body),))) if include_checksum else body


def _decode_kwp2000_frame(raw: bytes, *, has_checksum: bool) -> KwpFrame:
    if len(raw) < 2:
        raise ProtocolError(f"KWP2000 frame too short ({len(raw)} B)")
    fmt = raw[0]
    fmt_mode = fmt & 0xC0
    if fmt_mode == 0x40:
        raise ProtocolError(f"Unsupported CARB format byte 0x{fmt:02X}")
    idx = 1
    target: int | None = None
    source: int | None = None
    if fmt_mode in (0x80, 0xC0):
        if len(raw) < 4:
            raise ProtocolError("Truncated KWP2000 addressed header")
        target = raw[1]
        source = raw[2]
        idx += 2
    length = fmt & 0x3F
    if length == 0:
        if idx >= len(raw):
            raise ProtocolError("Truncated KWP2000 extended length byte")
        length = raw[idx]
        idx += 1
    if length == 0:
        raise ProtocolError("KWP2000 frame declared zero payload length")
    payload_end = idx + length
    if has_checksum:
        if len(raw) != payload_end + 1:
            raise ProtocolError(f"KWP2000 length mismatch: expected {payload_end + 1} B, got {len(raw)} B")
        expected_cs = _kwp_checksum(raw[:payload_end])
        if raw[payload_end] != expected_cs:
            raise ProtocolError(f"KWP2000 checksum mismatch: got 0x{raw[payload_end]:02X}, expected 0x{expected_cs:02X}")
        return KwpFrame(target=target, source=source, payload=bytes(raw[idx:payload_end]))
    if len(raw) == payload_end:
        return KwpFrame(target=target, source=source, payload=bytes(raw[idx:payload_end]))
    if len(raw) == payload_end + 1 and raw[payload_end] == _kwp_checksum(raw[:payload_end]):
        return KwpFrame(target=target, source=source, payload=bytes(raw[idx:payload_end]))
    raise ProtocolError(f"KWP2000 message length mismatch: expected {payload_end} B, got {len(raw)} B")


class Kwp2000KlineClient:
    """Self-contained ISO 14230-2/3 KWP2000 K-Line client for Bosch MPC555 TCM."""

    def __init__(
        self,
        connection: Any,
        *,
        target_addr: int,
        source_addr: int,
        init_baudrate: int = KWP_INIT_BAUDRATE,
        timeout_s: float = 1.5,
        idle_before_init_s: float = 0.35,
        post_baud_delay_s: float = 0.05,
        session_timeout_s: float = 5.2,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._conn = connection
        self.target_addr = int(target_addr) & 0xFF
        self.source_addr = int(source_addr) & 0xFF
        self.init_baudrate = int(init_baudrate)
        self.timeout_s = float(timeout_s)
        self.idle_before_init_s = float(idle_before_init_s)
        self.post_baud_delay_s = float(post_baud_delay_s)
        self.session_timeout_s = float(session_timeout_s)
        self._clock = clock
        self._sleep = sleep
        self._active_baud = int(init_baudrate)
        self._comm_started = False

    @property
    def active_baudrate(self) -> int:
        return self._active_baud

    @property
    def _has_hw_checksum(self) -> bool:
        return bool(getattr(self._conn, "has_hardware_checksum", False))

    def _read_exact_stream(self, nbytes: int, *, deadline: float) -> bytes:
        buf = bytearray()
        while len(buf) < nbytes:
            rem = deadline - self._clock()
            if rem <= 0:
                raise ProtocolError(f"K-Line timeout waiting for {nbytes} byte(s)")
            chunk = self._conn.read_bytes(nbytes - len(buf), timeout_s=min(0.25, rem))
            if chunk:
                buf.extend(chunk)
        return bytes(buf)

    def _recv_raw_frame(self, *, deadline: float) -> KwpFrame:
        rem = deadline - self._clock()
        if rem <= 0:
            raise ProtocolError("K-Line timeout waiting for KWP2000 response")
        read_msg_fn = getattr(self._conn, "read_kline_message", None)
        if callable(read_msg_fn):
            raw = read_msg_fn(timeout_s=rem)
            if not raw:
                raise ProtocolError("K-Line timeout waiting for KWP2000 response")
            return _decode_kwp2000_frame(bytes(raw), has_checksum=not self._has_hw_checksum)
        raw_buf = bytearray(self._read_exact_stream(1, deadline=deadline))
        fmt = raw_buf[0]
        if (fmt & 0xC0) in (0x80, 0xC0):
            raw_buf.extend(self._read_exact_stream(2, deadline=deadline))
        length = fmt & 0x3F
        if length == 0:
            lb = self._read_exact_stream(1, deadline=deadline)
            raw_buf.extend(lb)
            length = lb[0]
        raw_buf.extend(self._read_exact_stream(length + 1, deadline=deadline))
        return _decode_kwp2000_frame(bytes(raw_buf), has_checksum=True)

    def _is_tx_echo_or_foreign(self, frame: KwpFrame) -> bool:
        if frame.target is None or frame.source is None:
            return False
        if frame.target == self.target_addr and frame.source == self.source_addr:
            return True
        return frame.source != self.target_addr

    def _recv_ecu_payload(self, *, req_sid: int, timeout_s: float) -> bytes:
        deadline = self._clock() + max(0.05, float(timeout_s))
        pending_count = 0
        for _ in range(32):
            frame = self._recv_raw_frame(deadline=deadline)
            if self._is_tx_echo_or_foreign(frame):
                continue
            resp = frame.payload
            if (
                len(resp) >= 3
                and resp[0] == KWP_SID_NEGATIVE_RESPONSE
                and resp[1] == req_sid
                and resp[2] == KWP_NRC_RESPONSE_PENDING
            ):
                pending_count += 1
                if pending_count >= 8:
                    raise ProtocolError(f"KWP2000 SID 0x{req_sid:02X} exceeded NRC 0x78 limit")
                deadline = self._clock() + max(0.05, float(timeout_s))
                continue
            return resp
        raise ProtocolError(f"KWP2000 SID 0x{req_sid:02X} received only ignored/echo frames")

    def request(self, payload: bytes, *, timeout_s: float | None = None) -> bytes:
        eff_timeout = float(self.timeout_s if timeout_s is None else timeout_s)
        frame = _encode_kwp2000_frame(
            payload,
            target=self.target_addr,
            source=self.source_addr,
            include_checksum=not self._has_hw_checksum,
        )
        self._conn.write_bytes(frame)
        return self._recv_ecu_payload(req_sid=payload[0], timeout_s=eff_timeout)

    def flush(self) -> None:
        flush_fn = getattr(self._conn, "flush", None)
        if callable(flush_fn):
            try:
                flush_fn()
            except Exception:
                pass

    def set_timings(
        self,
        *,
        p3_min_ms: float | None = None,
        p4_min_ms: float | None = None,
        loopback: int | None = None,
    ) -> None:
        set_fn = getattr(self._conn, "set_kline_timings", None)
        if not callable(set_fn):
            return
        kwargs: dict[str, int] = {}
        if p3_min_ms is not None:
            kwargs["p3_min"] = max(0, int(round(float(p3_min_ms) * 2.0)))
        if p4_min_ms is not None:
            kwargs["p4_min"] = max(0, int(round(float(p4_min_ms) * 2.0)))
        if loopback is not None:
            kwargs["loopback"] = int(loopback)
        if kwargs:
            try:
                set_fn(**kwargs)
            except Exception:
                pass

    def _restore_init_baud(self) -> None:
        if self._active_baud != self.init_baudrate:
            set_baud = getattr(self._conn, "set_baudrate", None)
            if callable(set_baud):
                try:
                    set_baud(self.init_baudrate)
                except Exception:
                    pass
            self._active_baud = self.init_baudrate

    def start_communication(self, *, attempts: int = 2) -> tuple[int, int]:
        self.set_timings(loopback=0)
        self._restore_init_baud()
        start_frame = _encode_kwp2000_frame(
            bytes((KWP_SID_START_COMM,)),
            target=self.target_addr,
            source=self.source_addr,
            include_checksum=not self._has_hw_checksum,
        )
        fast_init_fn = getattr(self._conn, "fast_init", None)
        last_err: Exception | None = None
        for attempt in range(max(1, int(attempts))):
            self.flush()
            if self.idle_before_init_s > 0:
                self._sleep(self.idle_before_init_s)
            try:
                resp_payload: bytes | None = None
                if callable(fast_init_fn):
                    raw_rx = fast_init_fn(start_frame)
                    if raw_rx:
                        parsed = _decode_kwp2000_frame(
                            bytes(raw_rx), has_checksum=not self._has_hw_checksum
                        )
                        if not self._is_tx_echo_or_foreign(parsed):
                            resp_payload = parsed.payload
                    if resp_payload is None:
                        resp_payload = self._recv_ecu_payload(
                            req_sid=KWP_SID_START_COMM, timeout_s=self.timeout_s
                        )
                else:
                    resp_payload = self.request(bytes((KWP_SID_START_COMM,)))
                if not resp_payload or resp_payload[0] != (KWP_SID_START_COMM + 0x40):
                    raise ProtocolError("StartCommunication (0x81) failed")
                self._comm_started = True
                return (
                    resp_payload[1] if len(resp_payload) > 1 else 0,
                    resp_payload[2] if len(resp_payload) > 2 else 0,
                )
            except (ProtocolError, TransportError) as exc:
                last_err = exc
                if attempt + 1 >= max(1, int(attempts)):
                    raise
        raise ProtocolError(f"StartCommunication (0x81) failed: {last_err}")

    def stop_communication(self) -> bool:
        acked = False
        if self._comm_started:
            try:
                resp = self.request(bytes((KWP_SID_STOP_COMM,)), timeout_s=0.4)
                acked = bool(resp) and resp[0] == (KWP_SID_STOP_COMM + 0x40)
            except Exception:
                acked = False
            self._comm_started = False
        self._restore_init_baud()
        return acked

    def recover_to_init_baud(self) -> tuple[int, int]:
        was_elevated = self._active_baud != self.init_baudrate
        acked = self.stop_communication()
        if was_elevated and not acked and self.session_timeout_s > 0:
            self._sleep(self.session_timeout_s)
        return self.start_communication()

    def tester_present(self) -> bool:
        try:
            resp = self.request(bytes((KWP_SID_TESTER_PRESENT,)), timeout_s=0.8)
            return bool(resp) and resp[0] == (KWP_SID_TESTER_PRESENT + 0x40)
        except Exception:
            return False

    def switch_baudrate(
        self,
        *,
        session_id: int,
        baud_id: int,
        target_baud: int,
        timing_payload: bytes | None = None,
    ) -> bool:
        baud = int(target_baud)
        if baud == self._active_baud:
            return True
        set_baud = getattr(self._conn, "set_baudrate", None)
        if not callable(set_baud):
            return False
        try:
            resp = self.request(bytes((KWP_SID_START_SESSION, session_id & 0xFF, baud_id & 0xFF)))
            if not resp or resp[0] != (KWP_SID_START_SESSION + 0x40):
                return False
            if self.post_baud_delay_s > 0:
                self._sleep(self.post_baud_delay_s)
            set_baud(baud)
            self._active_baud = baud
            self.flush()
            if self.post_baud_delay_s > 0:
                self._sleep(self.post_baud_delay_s)
            if not self.tester_present():
                raise ProtocolError(f"TesterPresent failed after switching to {baud} bps")
            if timing_payload:
                try:
                    t_resp = self.request(timing_payload, timeout_s=0.6)
                    if t_resp and t_resp[0] == (KWP_SID_ACCESS_TIMING + 0x40):
                        self.set_timings(p3_min_ms=5.0, p4_min_ms=1.0)
                except Exception:
                    pass
            return True
        except Exception:
            self.recover_to_init_baud()
            return False


def crc16_xmodem(data: bytes | bytearray, *, init: int = 0x0000) -> int:
    crc = init & 0xFFFF
    for byte in data:
        crc ^= (byte & 0xFF) << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) if (crc & 0x8000) else (crc << 1)) & 0xFFFF
    return crc


def verify_mpc555_image_checksums(image: bytes | bytearray) -> ChecksumReport:
    raw = bytes(image)
    if len(raw) != MPC555_ROM_SIZE:
        return ChecksumReport(
            layout_key="bosch_mpc555_re5r05a",
            provider_id="bosch-mpc555",
            domains=(
                ChecksumDomainStatus(
                    key="image_size",
                    kind="size",
                    field=0,
                    stored=len(raw),
                    calculated=MPC555_ROM_SIZE,
                ),
            ),
        )
    domains = tuple(
        ChecksumDomainStatus(
            key=key,
            kind="crc16_xmodem",
            field=offset + 14,
            stored=struct.unpack_from(">H", raw, offset + 14)[0],
            calculated=crc16_xmodem(raw[offset : offset + 14]),
        )
        for key, offset in MPC555_BLOCK_DESCRIPTOR_OFFSETS
    )
    return ChecksumReport(
        layout_key="bosch_mpc555_re5r05a",
        provider_id="bosch-mpc555",
        domains=domains,
    )


def _extract_ascii_tag(raw: bytes) -> str:
    return "".join(chr(b) for b in raw if 0x20 <= b <= 0x7E).strip()


def _parse_sid1a_text(resp: bytes, subfn: int) -> str:
    if len(resp) < 2 or resp[0] != (KWP_SID_READ_ECU_ID + 0x40):
        return ""
    body = resp[1:]
    if len(body) > 2 and body[0] == (subfn & 0xFF):
        body = body[1:]
    return _extract_ascii_tag(body)


def _read_mpc555_chunk(client: Kwp2000KlineClient, address: int, length: int) -> bytes:
    addr = int(address)
    size = int(length)
    req = bytes(
        (
            KWP_SID_READ_MEM_BY_ADDR,
            (addr >> 16) & 0xFF,
            (addr >> 8) & 0xFF,
            addr & 0xFF,
            size & 0xFF,
        )
    )
    resp = client.request(req)
    if not resp or resp[0] != (KWP_SID_READ_MEM_BY_ADDR + 0x40):
        raise ProtocolError(f"SID 0x23 failed at 0x{addr:06X}")
    data = resp[1:]
    if len(data) != size:
        raise ProtocolError(f"SID 0x23 length mismatch at 0x{addr:06X}: expected {size}, got {len(data)}")
    return bytes(data)


@dataclass(frozen=True)
class NissanTcmMpc555Config:
    target_addr: int = KWP_TCM_TARGET_ADDR
    source_addr: int = KWP_TESTER_SOURCE_ADDR
    init_baudrate: int = KWP_INIT_BAUDRATE
    read_baudrate: int = KWP_INIT_BAUDRATE
    read_chunk_size: int = MPC555_DEFAULT_READ_CHUNK
    rom_size: int = MPC555_ROM_SIZE
    tighten_timings: bool = True
    timeout_s: float = 1.5
    max_retries: int = 3
    idle_before_init_s: float = 0.35
    post_baud_delay_s: float = 0.05
    session_timeout_s: float = 5.2


class NissanTcmFlashProvider:
    """Read-only ``FlashProvider`` for Nissan RE5R05A Bosch MPC555 5AT TCM over K-Line."""

    provider_id = NISSAN_TCM_MPC555_PROVIDER_ID
    display_name = "Nissan TCM: RE5R05A (Bosch MPC555 K-Line)"
    supported_ecus = (
        "RE5R05A Bosch MPC555 5AT TCM (448 KB)",
        "Nissan AT_IK2_SC005 (K-Line KWP2000)",
    )

    def __init__(
        self,
        config: NissanTcmMpc555Config | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config if config is not None else NissanTcmMpc555Config()
        self._baud_lock = threading.Lock()
        self._read_baudrate = int(self._config.read_baudrate)
        self._clock = clock
        self._sleep = sleep

    @property
    def read_baudrate(self) -> int:
        with self._baud_lock:
            return self._read_baudrate

    def read_baud_options(self) -> tuple[tuple[str, int], ...]:
        return MPC555_READ_BAUD_OPTIONS

    def set_read_baudrate(self, baudrate: int) -> None:
        baud = int(baudrate)
        if baud != self._config.init_baudrate and baud not in MPC555_BAUD_IDS:
            raise ValueError(f"unsupported read_baudrate {baud}")
        with self._baud_lock:
            self._read_baudrate = baud

    def preferred_transport_config(self, transport_id: str, channel: str) -> TransportConfig | None:
        tid = transport_id.strip().lower()
        ch = channel.strip()
        if tid == "j2534":
            return TransportConfig(
                provider_id="j2534",
                channel=ch,
                interface="iso14230",
                protocol="iso14230",
                bitrate=int(self._config.init_baudrate),
                listen_only=False,
            )
        if tid == "serial-kline":
            return TransportConfig(
                provider_id="serial-kline",
                channel=ch,
                interface="kline",
                protocol="kline",
                bitrate=int(self._config.init_baudrate),
                listen_only=False,
            )
        return None

    def capabilities(self) -> FlashCapabilities:
        return FlashCapabilities(
            supports_read=True,
            supports_verify=True,
            supports_write=False,
            supports_block_write=False,
            supports_recovery=False,
            write_hardware_qualified=False,
            read_only_default=True,
            supported_transports=("j2534", "serial-kline"),
            expected_rom_sizes=(int(self._config.rom_size),),
            block_size=MPC555_BOOT_SIZE,
            erase_blocks=MPC555_ERASE_BLOCKS,
            protected_prefix_bytes=MPC555_BOOT_SIZE,
            protected_region_label="Bosch MPC555 Resident Bootloader (0x00000..0x0FFFF)",
            notes=(
                "Read-only RE5R05A Bosch MPC555 K-Line KWP2000 dumper "
                "(Fast Init 0x18/0xF1 -> SID 0x23 across full 448 KiB flash)."
            ),
        )

    def _make_client(self, connection: Any) -> Kwp2000KlineClient:
        return Kwp2000KlineClient(
            connection,
            target_addr=self._config.target_addr,
            source_addr=self._config.source_addr,
            init_baudrate=self._config.init_baudrate,
            timeout_s=self._config.timeout_s,
            idle_before_init_s=self._config.idle_before_init_s,
            post_baud_delay_s=self._config.post_baud_delay_s,
            session_timeout_s=self._config.session_timeout_s,
            clock=self._clock,
            sleep=self._sleep,
        )

    def verify_image_checksums(self, image: bytes | bytearray) -> ChecksumReport:
        return verify_mpc555_image_checksums(image)

    def identify_ecu(self, connection: Any) -> FlashEcuIdentity:
        client = self._make_client(connection)
        vbat = None
        reader = getattr(connection, "read_battery_voltage", None)
        if callable(reader):
            try:
                val = reader()
                vbat = float(val) if val is not None else None
            except Exception:
                vbat = None
        extra: dict[str, str] = {}
        sw_id = ""
        cal_suffix = ""
        cal_tag = ""
        try:
            kb1, kb2 = client.start_communication()
            extra["kwp_keybytes"] = f"0x{kb1:02X} 0x{kb2:02X}"
            for subfn, key in ((0x81, "hw_id"), (0x84, "cal_id")):
                try:
                    resp = client.request(bytes((KWP_SID_READ_ECU_ID, subfn)), timeout_s=0.8)
                    txt = _parse_sid1a_text(resp, subfn)
                    if txt:
                        extra[key] = txt
                        if subfn == 0x81:
                            sw_id = txt
                        elif subfn == 0x84:
                            cal_suffix = txt
                except Exception:
                    pass
            try:
                cal_hdr = _read_mpc555_chunk(client, 0x060080, 16)
                cal_tag = _extract_ascii_tag(cal_hdr[:8])
                if cal_tag:
                    extra["cal_header"] = cal_tag
            except Exception:
                pass
        finally:
            client.stop_communication()
        ecu_id = sw_id or cal_tag or "MPC555_TCM"
        rom_id = f"{sw_id}_{cal_suffix}" if (sw_id and cal_suffix) else ecu_id
        return FlashEcuIdentity(
            ecu_id=ecu_id,
            rom_id=rom_id,
            mcu="MPC555",
            rom_size=int(self._config.rom_size),
            protocol="kwp2000-kline-mpc555",
            battery_voltage=vbat,
            in_bootloader=False,
            extra=extra,
        )

    def _read_chunk_with_retries(
        self,
        client: Kwp2000KlineClient,
        offset: int,
        want: int,
        *,
        max_retries: int,
    ) -> bytes:
        last_exc: Exception | None = None
        for attempt in range(max_retries):
            try:
                return _read_mpc555_chunk(client, offset, want)
            except (ProtocolError, TransportError) as exc:
                last_exc = exc
                client.flush()
                if attempt + 1 < max_retries and self._config.post_baud_delay_s > 0:
                    self._sleep(float(self._config.post_baud_delay_s))
        raise ProtocolError(f"Failed to read TCM flash at 0x{offset:06X}: {last_exc}")

    def read_rom(
        self,
        connection: Any,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> bytes:
        total = int(self._config.rom_size)
        chunk_max = int(self._config.read_chunk_size)
        max_retries = max(1, int(self._config.max_retries))
        target_baud = self.read_baudrate
        client = self._make_client(connection)
        out = bytearray()
        if on_progress is not None:
            on_progress(0, total)
        try:
            client.start_communication()
            if target_baud != self._config.init_baudrate:
                baud_id = MPC555_BAUD_IDS.get(target_baud)
                if baud_id is not None:
                    client.switch_baudrate(
                        session_id=KWP_SESSION_DEFAULT,
                        baud_id=baud_id,
                        target_baud=target_baud,
                        timing_payload=_AT_IK2_TIMING_SET_PDU if self._config.tighten_timings else None,
                    )
            offset = 0
            while offset < total:
                want = min(chunk_max, total - offset)
                try:
                    chunk = self._read_chunk_with_retries(client, offset, want, max_retries=max_retries)
                except ProtocolError:
                    if client.active_baudrate == self._config.init_baudrate:
                        raise
                    client.recover_to_init_baud()
                    chunk = self._read_chunk_with_retries(client, offset, want, max_retries=max_retries)
                out.extend(chunk)
                offset += len(chunk)
                if on_progress is not None:
                    on_progress(offset, total)
        finally:
            client.stop_communication()
        return bytes(out)

    def write_rom(
        self,
        connection: Any,
        image: bytes,
        *,
        confirmed: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> FlashResult:
        del connection, image, confirmed, on_progress
        return FlashResult(
            ok=False,
            detail="Nissan RE5R05A Bosch MPC555 TCM provider is strictly read-only.",
            ecu_modified=False,
        )

    def verify_rom(
        self,
        connection: Any,
        image: bytes,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> FlashResult:
        expected = bytes(image)
        if len(expected) != int(self._config.rom_size):
            return FlashResult(
                ok=False,
                detail=f"Expected image size {len(expected)} B != MPC555 flash size {self._config.rom_size} B",
            )
        actual = self.read_rom(connection, on_progress=on_progress)
        sha_actual = hashlib.sha256(actual).hexdigest()
        sha_expected = hashlib.sha256(expected).hexdigest()
        if actual == expected:
            return FlashResult(
                ok=True,
                bytes_transferred=len(actual),
                sha256=sha_actual,
                detail=f"Verified {len(actual)} B (SHA-256 {sha_actual[:12]})",
            )
        return FlashResult(
            ok=False,
            bytes_transferred=len(actual),
            sha256=sha_actual,
            detail=f"TCM ROM mismatch (ECU {sha_actual[:12]} vs expected {sha_expected[:12]})",
        )


__all__ = [
    "HITACHI_CAL_START",
    "HITACHI_CAN_PROVIDER_ID",
    "HITACHI_CODE_START",
    "HITACHI_ECU_PART_PREFIXES",
    "HITACHI_EEP_SIZE",
    "HitachiCanFlashProvider",
    "HitachiCanPluginConfig",
    "Kwp2000KlineClient",
    "MPC555_ERASE_BLOCKS",
    "MPC555_ROM_SIZE",
    "NISSAN_TCM_MPC555_PROVIDER_ID",
    "NissanTcmFlashProvider",
    "NissanTcmMpc555Config",
    "SH7058_ERASE_BLOCKS",
    "SH7058_ROM_SIZE",
    "SH7059_ERASE_BLOCKS",
    "SH7059_ROM_SIZE",
    "crc16_xmodem",
    "ensure_hitachi_flasher_log_bridge",
    "verify_mpc555_image_checksums",
]
