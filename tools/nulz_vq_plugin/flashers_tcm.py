"""Nissan RE5R05A Bosch MPC555 5AT TCM K-Line KWP2000 Read-Only FlashProvider."""

from __future__ import annotations

import hashlib
import logging
import struct
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nulz.sdk import (  # ty: ignore[import-not-found]
    ChecksumDomainStatus,
    ChecksumReport,
    FlashCapabilities,
    FlashEcuIdentity,
    FlashResult,
    ProtocolError,
    TransportConfig,
    TransportError,
)

from .kwp2000_kline import (
    KWP_INIT_BAUDRATE,
    KWP_SESSION_DEFAULT,
    KWP_SID_ACCESS_TIMING,
    KWP_SID_READ_ECU_ID,
    KWP_SID_READ_MEM_BY_ADDR,
    KWP_TCM_TARGET_ADDR,
    KWP_TESTER_SOURCE_ADDR,
    Kwp2000KlineClient,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .kwp2000_kline import _KlineConnection

_LOG = logging.getLogger(__name__)

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
)

NISSAN_TCM_MPC555_PROVIDER_ID = "nissan.tcm.re5r05a_mpc555"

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
        raise ProtocolError(
            f"SID 0x23 length mismatch at 0x{addr:06X}: expected {size}, got {len(data)}"
        )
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
        self._last_ecu_identity: FlashEcuIdentity | None = None

    @property
    def last_ecu_identity(self) -> FlashEcuIdentity | None:
        """Return the most recent TCM identity observed by this provider without bus I/O."""
        return self._last_ecu_identity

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
        if tid in ("j2534", "sm2"):
            return TransportConfig(
                provider_id=tid,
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
            supported_transports=("j2534", "sm2", "serial-kline"),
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

    def _make_client(self, connection: _KlineConnection) -> Kwp2000KlineClient:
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

    def identify_ecu(self, connection: _KlineConnection) -> FlashEcuIdentity:
        client = self._make_client(connection)
        vbat = None
        reader = getattr(connection, "read_battery_voltage", None)
        if callable(reader):
            try:
                val = reader()
                vbat = float(val) if isinstance(val, (int, float)) else None
            except Exception:  # noqa: BLE001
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
                        else:
                            cal_suffix = txt
                except (ProtocolError, TransportError, OSError, ValueError) as exc:
                    _LOG.debug("Optional TCM SID 0x1A subfn 0x%02X failed: %s", subfn, exc)
            try:
                cal_hdr = _read_mpc555_chunk(client, 0x060080, 16)
                cal_tag = _extract_ascii_tag(cal_hdr[:8])
                if cal_tag:
                    extra["cal_header"] = cal_tag
            except (ProtocolError, TransportError, OSError, ValueError) as exc:
                _LOG.debug("Optional TCM cal header read failed: %s", exc)
        finally:
            client.stop_communication()
        ecu_id = sw_id or cal_tag or "MPC555_TCM"
        rom_id = f"{sw_id}_{cal_suffix}" if (sw_id and cal_suffix) else ecu_id
        ident = FlashEcuIdentity(
            ecu_id=ecu_id,
            rom_id=rom_id,
            mcu="MPC555",
            rom_size=int(self._config.rom_size),
            protocol="kwp2000-kline-mpc555",
            battery_voltage=vbat,
            in_bootloader=False,
            extra=extra,
        )
        self._last_ecu_identity = ident
        return ident

    def _read_chunk_with_retries(
        self,
        client: Kwp2000KlineClient,
        offset: int,
        want: int,
        *,
        max_retries: int,
    ) -> bytes:
        last_err_text = ""
        for attempt in range(max_retries):
            try:
                return _read_mpc555_chunk(client, offset, want)
            except (ProtocolError, TransportError) as exc:
                last_err_text = str(exc)
                client.flush()
                if attempt + 1 < max_retries and self._config.post_baud_delay_s > 0:
                    self._sleep(float(self._config.post_baud_delay_s))
        raise ProtocolError(f"Failed to read TCM flash at 0x{offset:06X}: {last_err_text}")

    def read_rom(
        self,
        connection: _KlineConnection,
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
                        timing_payload=_AT_IK2_TIMING_SET_PDU
                        if self._config.tighten_timings
                        else None,
                    )
            offset = 0
            while offset < total:
                want = min(chunk_max, total - offset)
                try:
                    chunk = self._read_chunk_with_retries(
                        client, offset, want, max_retries=max_retries
                    )
                except ProtocolError:
                    if client.active_baudrate == self._config.init_baudrate:
                        raise
                    client.recover_to_init_baud()
                    chunk = self._read_chunk_with_retries(
                        client, offset, want, max_retries=max_retries
                    )
                out.extend(chunk)
                offset += len(chunk)
                if on_progress is not None:
                    on_progress(offset, total)
        finally:
            client.stop_communication()
        return bytes(out)

    def write_rom(
        self,
        connection: _KlineConnection,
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
        connection: _KlineConnection,
        image: bytes,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> FlashResult:
        expected = bytes(image)
        if len(expected) != int(self._config.rom_size):
            return FlashResult(
                ok=False,
                detail=(
                    f"Expected image size {len(expected)} B != "
                    f"MPC555 flash size {self._config.rom_size} B"
                ),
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
