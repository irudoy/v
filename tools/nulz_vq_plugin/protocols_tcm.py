"""Nissan RE5R05A Bosch MPC555 5AT TCM K-Line KWP2000 diagnostic protocol."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from nulz.sdk import (
    DtcEntry,
    EcuInfo,
    NegativeResponseError,
    ProtocolCapabilities,
    ProtocolError,
    ProtocolParameter,
    ProtocolProvider,
    ProtocolSample,
    ProtocolSession,
    TransportConnection,
)

from .protocols_ncs import NissanNcsSession, _clean_ascii

_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
)

NISSAN_TCM_KLINE_PROTOCOL_ID = "nissan-tcm-kline"


class NissanTcmKlineSession(ProtocolSession):
    """ISO 14230-2/3 KWP2000 K-Line diagnostic session for Nissan RE5R05A Bosch MPC555 TCM."""

    protocol_id = NISSAN_TCM_KLINE_PROTOCOL_ID

    def __init__(
        self,
        connection: TransportConnection,
        *,
        target_addr: int = 0x18,
        source_addr: int = 0xF1,
        init_baudrate: int = 10_400,
        session_type: int = 0x81,
        timeout_s: float = 1.5,
        idle_before_init_s: float = 0.35,
        post_baud_delay_s: float = 0.05,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(connection)
        self.target_addr = int(target_addr) & 0xFF
        self.source_addr = int(source_addr) & 0xFF
        self.init_baudrate = int(init_baudrate)
        self.session_type = int(session_type) & 0xFF
        self.timeout_s = float(timeout_s)
        self._idle_before_init_s = float(idle_before_init_s)
        self._post_baud_delay_s = float(post_baud_delay_s)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.RLock()
        self._client: Any = None
        self._comm_started = False

    def open(self) -> None:
        with self._lock:
            from .flashers import Kwp2000KlineClient

            self._client = Kwp2000KlineClient(
                self.connection,
                target_addr=self.target_addr,
                source_addr=self.source_addr,
                init_baudrate=self.init_baudrate,
                timeout_s=self.timeout_s,
                idle_before_init_s=self._idle_before_init_s,
                post_baud_delay_s=self._post_baud_delay_s,
                clock=self._clock,
                sleep=self._sleep,
            )
            self._comm_started = False
            self._open = True

    def _is_listen_only(self) -> bool:
        cfg = getattr(self.connection, "config", None)
        return True if cfg is None else bool(getattr(cfg, "listen_only", True))

    def close(self) -> None:
        with self._lock:
            client = self._client
            was_started = self._comm_started
            self._comm_started = False
            self._client = None
            self._open = False
            if (
                client is not None
                and was_started
                and getattr(self.connection, "is_open", False)
                and not self._is_listen_only()
            ):
                try:
                    client.stop_communication()
                except Exception:
                    pass

    def _require_open_tx(self, action: str) -> Any:
        if not self._open or self._client is None:
            raise ProtocolError(f"Nissan TCM K-Line session is closed ({action})")
        if self._is_listen_only():
            raise ProtocolError(f"cannot {action} in listen-only mode")
        if not getattr(self.connection, "is_open", False):
            raise ProtocolError(f"K-Line transport connection is not open ({action})")
        return self._client

    def _ensure_started(self, *, timeout_s: float) -> Any:
        client = self._require_open_tx("communicate with TCM")
        if not self._comm_started:
            client.start_communication()
            self._comm_started = True
            # StartCommunication (0x81) already enters default session 0x81 on RE5R05A;
            # only issue 0x10 when an explicit non-default session type was requested.
            if self.session_type != 0x81:
                try:
                    client.request(
                        bytes((0x10, self.session_type)),
                        timeout_s=min(float(timeout_s), 1.0),
                    )
                except Exception:
                    pass
        return client

    def _kwp_request(self, sid: int, data: bytes = b"", *, timeout_s: float) -> bytes:
        client = self._ensure_started(timeout_s=timeout_s)
        req = bytes((sid & 0xFF,)) + bytes(data)
        resp = client.request(req, timeout_s=timeout_s)
        if not resp:
            raise ProtocolError(f"empty KWP2000 response for SID 0x{sid:02X}")
        if resp[0] == 0x7F:
            err_sid = resp[1] if len(resp) >= 2 else sid
            nrc = resp[2] if len(resp) >= 3 else 0x00
            raise NegativeResponseError(err_sid, nrc)
        expected = (sid + 0x40) & 0xFF
        if resp[0] != expected:
            raise ProtocolError(
                f"unexpected KWP2000 response SID 0x{resp[0]:02X} for request 0x{sid:02X}"
            )
        return bytes(resp[1:])

    def available_parameters(self) -> tuple[ProtocolParameter, ...]:
        return ()

    def poll_once(
        self,
        *,
        timeout_s: float = 1.0,
    ) -> ProtocolSample:
        del timeout_s
        return ProtocolSample(
            protocol_id=self.protocol_id,
            timestamp=self._clock(),
            values={},
        )

    def read_dtcs(
        self,
        *,
        status_mask: int = 0x00,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 1.5,
    ) -> list[DtcEntry]:
        with self._lock:
            self._require_open_tx("read TCM DTCs")
            group_bytes = (int(group_of_dtc) & 0xFFFF).to_bytes(2, "big")
            fallback_nrcs = (0x11, 0x12, 0x13, 0x31, 0x7E, 0x7F)
            masks = [int(status_mask) & 0xFF]
            if masks[0] == 0x00:
                masks.append(0x02)
            for mask in masks:
                try:
                    body = self._kwp_request(
                        0x18, bytes((mask,)) + group_bytes, timeout_s=timeout_s
                    )
                    return NissanNcsSession._decode_kwp_dtc_records(body)
                except NegativeResponseError as exc:
                    if exc.nrc in (0x11, 0x7F):
                        break
                    if exc.nrc not in fallback_nrcs:
                        raise
            body = self._kwp_request(0x17, group_bytes, timeout_s=timeout_s)
            return NissanNcsSession._decode_kwp_dtc_records(body)

    def clear_dtcs(
        self,
        *,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 2.0,
    ) -> bool:
        with self._lock:
            self._require_open_tx("clear TCM DTCs")
            grp = int(group_of_dtc)
            req = grp.to_bytes(2 if grp <= 0xFFFF else 3, "big")
            try:
                self._kwp_request(0x14, req, timeout_s=timeout_s)
                return True
            except NegativeResponseError as exc:
                if grp <= 0xFFFF and exc.nrc in (0x13, 0x31):
                    self._kwp_request(0x14, b"\xff\xff\xff", timeout_s=timeout_s)
                    return True
                raise

    def read_ecu_info(self, *, timeout_s: float = 1.5) -> EcuInfo:
        with self._lock:
            self._require_open_tx("read TCM ECU info")
            self._ensure_started(timeout_s=timeout_s)
            part_number = ""
            extra: dict[str, str] = {}
            for label, sid, sub in (
                ("part_number", 0x1A, 0x80),
                ("hw_id", 0x1A, 0x81),
                ("cal_id", 0x1A, 0x84),
                ("nissan_id", 0x21, 0x83),
            ):
                try:
                    body = self._kwp_request(sid, bytes((sub,)), timeout_s=timeout_s)
                    payload = body[1:] if (body and body[0] == sub) else body
                    text = _clean_ascii(payload)
                    if not text:
                        continue
                    if not part_number:
                        part_number = text
                    else:
                        extra[label] = text
                except NegativeResponseError:
                    continue
                except ProtocolError:
                    continue
            return EcuInfo(
                protocol_id=self.protocol_id,
                ecu_id=part_number,
                part_number=part_number,
                extra=extra,
            )


class NissanTcmKlineProtocol(ProtocolProvider):
    """ProtocolProvider for Nissan RE5R05A 5AT TCM K-Line KWP2000 diagnostics (target 0x18)."""

    protocol_id = NISSAN_TCM_KLINE_PROTOCOL_ID
    display_name = "Nissan RE5R05A TCM K-Line KWP2000 (0x18)"
    capabilities = ProtocolCapabilities(
        read_dtc=True,
        clear_dtc=True,
        read_ecu_info=True,
        supported_transports=("kline", "iso14230"),
    )

    def create_session(
        self,
        connection: TransportConnection,
        **options: Any,
    ) -> NissanTcmKlineSession:
        return NissanTcmKlineSession(
            connection,
            target_addr=int(options.get("target_addr", 0x18)),
            source_addr=int(options.get("source_addr", 0xF1)),
            init_baudrate=int(options.get("init_baudrate", 10_400)),
            session_type=int(options.get("session_type", 0x81)),
            timeout_s=float(options.get("timeout_s", 1.5)),
        )
